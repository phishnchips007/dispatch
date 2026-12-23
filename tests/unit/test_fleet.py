"""Mocked: fleet view on hand-made results. Labels are copied from the live recording of 2026-12-20; values are made up."""

import re
from datetime import UTC, datetime, timedelta

import pytest

from atlas.domain.fleet import FRESHNESS, METRICS, QUERIES, build_fleet

NOW = datetime(2026, 12, 20, 20, 22, 50, tzinfo=UTC)
NODE = "ip-10-42-22-125.ec2.internal"
UUID = "GPU-a6531808-d61a-4a94-a690-03376dda7edb"
LABELS = {
    "UUID": UUID,
    "gpu": "0",
    "modelName": "NVIDIA L4",
    "node": NODE,
    "job": "dcgm-exporter",
    "namespace": "serving",
    "pod": "vllm-hello-5c67979777-rhtz8",
}


def sample(value, labels=LABELS):
    return [{"metric": labels, "value": [NOW.timestamp(), str(value)]}]


def results(scraped_at=NOW, **values):
    out = {METRICS[field].promql: sample(v) for field, v in values.items()}
    if scraped_at is not None:
        out[FRESHNESS] = sample(scraped_at.timestamp())
    return out


def node(name=NODE, gpus="1", ready="True"):
    return {
        "metadata": {
            "name": name,
            "labels": {"atlas.dev/pool": "gpu", "node.kubernetes.io/instance-type": "g6.xlarge"},
        },
        "status": {
            "allocatable": {"nvidia.com/gpu": gpus} if gpus else {},
            "conditions": [{"type": "Ready", "status": ready}],
        },
    }


def pod(phase="Running", gpus="1", on=NODE):
    return {
        "spec": {
            "nodeName": on,
            "containers": [{"resources": {"requests": {"nvidia.com/gpu": gpus}}}],
        },
        "status": {"phase": phase},
    }


ALL = {
    "utilization": 0.5,
    "memory_used": 19769851904,
    "vram_total": 23659151360,
    "temperature": 53,
    "power": 35.12,
}


def test_every_dcgm_query_pins_the_explicit_job():
    """The exporter is scraped twice, so an unpinned query double-counts every GPU."""
    for promql in QUERIES:
        names = re.findall(r"DCGM_\w+", promql)
        assert names and len(names) == len(
            re.findall(r'DCGM_\w+\{job="dcgm-exporter"\}', promql)
        ), promql


def test_fresh_gpu_has_every_value_with_its_query_and_pod():
    (n,) = build_fleet([node()], [pod()], results(**ALL), NOW)
    (gpu,) = n.gpus
    assert (gpu.uuid, gpu.model, gpu.pods) == (
        UUID,
        "NVIDIA L4",
        ["serving/vllm-hello-5c67979777-rhtz8"],
    )
    for field, value in ALL.items():
        m = getattr(gpu, field)
        assert (m.value, m.status, m.source) == (value, "ok", {"prometheus": METRICS[field].promql})


def test_gpu_not_scraped_for_over_30s_is_stale():
    (n,) = build_fleet([node()], [], results(scraped_at=NOW - timedelta(seconds=45), **ALL), NOW)
    assert n.gpus[0].temperature.status == "stale"


def test_without_a_scrape_time_values_are_missing_not_guessed_fresh():
    (n,) = build_fleet([node()], [], results(scraped_at=None, **ALL), NOW)
    assert {getattr(n.gpus[0], f).status for f in ALL} == {"missing"}


def test_one_metric_absent_is_missing_others_still_shown():
    values = {k: v for k, v in ALL.items() if k != "power"}
    gpu = build_fleet([node()], [], results(**values), NOW)[0].gpus[0]
    assert (gpu.power.value, gpu.power.status, gpu.temperature.status) == (None, "missing", "ok")


def test_prometheus_down_keeps_node_and_allocation():
    """No DCGM data, but Kubernetes still says how many GPUs the node has and how many are requested."""
    (n,) = build_fleet([node(gpus="2")], [pod(), pod(phase="Succeeded"), pod(on="other")], {}, NOW)
    assert n.gpus == []
    assert (n.gpus_allocatable.value, n.gpus_requested.value) == (2.0, 1.0)
    assert (n.pool, n.instance_type, n.ready) == ("gpu", "g6.xlarge", True)


def test_node_without_device_plugin_has_zero_gpus():
    (n,) = build_fleet([node(name="system", gpus=None)], [], {}, NOW)
    assert (n.gpus_allocatable.value, n.gpus_allocatable.status) == (0.0, "ok")


@pytest.mark.parametrize("ready", ["False", "Unknown"])
def test_not_ready_node(ready):
    assert build_fleet([node(ready=ready)], [], {}, NOW)[0].ready is False
