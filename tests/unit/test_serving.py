"""Mocked: serving view on hand-made objects and results. Labels follow the kubernetes-pods job (read from the
rendered Prometheus config on kind, 2026-12-21) and deploy/platform/workloads/vllm-hello.yaml; values are made up."""

import re
from datetime import UTC, datetime, timedelta

import pytest

from atlas.domain.serving import FRESHNESS, METRICS, QUERIES, build_serving

NOW = datetime(2026, 12, 20, 20, 22, 50, tzinfo=UTC)
APP = {"app.kubernetes.io/name": "vllm-hello"}
SERIES = {"namespace": "serving", "app_kubernetes_io_name": "vllm-hello"}


def deployment(replicas=1, status=None):
    return {
        "metadata": {"name": "vllm-hello", "namespace": "serving"},
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": APP},
            "template": {"metadata": {"labels": APP}},
        },
        "status": {"observedGeneration": 1, "readyReplicas": 1} if status is None else status,
    }


def pod(phase="Running", node="ip-10-42-22-125.ec2.internal", labels=APP):
    return {
        "metadata": {"name": "vllm-hello-abc", "namespace": "serving", "labels": labels},
        "spec": {
            "nodeName": node,
            "containers": [{"resources": {"requests": {"nvidia.com/gpu": "1"}}}],
        },
        "status": {"phase": phase},
    }


SERVICE = {
    "metadata": {"name": "vllm-hello", "namespace": "serving"},
    "spec": {"selector": APP, "ports": [{"port": 8000}]},
}


def results(scraped_at=NOW, **values):
    out = {
        METRICS[f].promql: [{"metric": SERIES, "value": [NOW.timestamp(), str(v)]}]
        for f, v in values.items()
    }
    if scraped_at:
        out[FRESHNESS] = [
            {"metric": SERIES, "value": [NOW.timestamp(), str(scraped_at.timestamp())]}
        ]
    return out


def one(**kwargs):
    defaults = {
        "deployments": [deployment()],
        "pods": [pod()],
        "services": [SERVICE],
        "results": results(),
    }
    (s,) = build_serving(**(defaults | kwargs), now=NOW)
    return s


def test_every_query_reads_the_vllm_scrape_job_and_groups_by_deployment_label():
    for promql in QUERIES:
        names = re.findall(r"vllm:\w+", promql)
        assert names and len(names) == promql.count('{job="kubernetes-pods"}'), promql
        assert "app_kubernetes_io_name" in promql


def test_kubernetes_fields():
    s = one()
    assert s.endpoint == "vllm-hello.serving.svc:8000"
    assert s.ready_replicas.value == s.desired_replicas.value == s.gpus.value == 1.0


def test_zero_ready_is_zero_once_the_controller_has_reported():
    """Kubernetes omits readyReplicas when it is 0."""
    assert (
        one(deployments=[deployment(status={"observedGeneration": 1})]).ready_replicas.value == 0.0
    )
    assert one(deployments=[deployment(status={})]).ready_replicas.status == "missing"


def test_gpus_count_only_placed_unfinished_pods_of_this_deployment():
    pods = [
        pod(),
        pod(phase="Succeeded"),
        pod(node=None),
        pod(labels={"app.kubernetes.io/name": "other"}),
    ]
    assert one(pods=pods).gpus.value == 1.0


def test_metrics_with_traffic():
    values = {
        "ttft_p50": 0.04,
        "ttft_p95": 0.09,
        "inter_token_p50": 0.008,
        "inter_token_p95": 0.012,
        "generation_tokens_per_s": 512.5,
        "requests_waiting": 3,
        "kv_cache_usage": 0.25,
    }
    s = one(results=results(**values))
    for field, v in values.items():
        m = getattr(s, field)
        assert (m.value, m.status) == (v, "ok")


def test_no_traffic_latency_is_missing_and_throughput_is_a_real_zero():
    """histogram_quantile over an idle window returns NaN; rate() of an idle counter is a measured 0."""
    s = one(results=results(ttft_p95="NaN", generation_tokens_per_s=0, requests_waiting=0))
    assert (s.ttft_p95.value, s.ttft_p95.status) == (None, "missing")
    assert (s.generation_tokens_per_s.value, s.generation_tokens_per_s.status) == (0.0, "ok")


@pytest.mark.parametrize(("field", "bound"), [("ttft_p95", 2560.0), ("inter_token_p95", 80.0)])
def test_percentile_above_the_top_bucket_is_shown_as_a_lower_limit(field, bound):
    m = getattr(one(results=results(**{field: "+Inf"})), field)
    assert (m.value, m.status) == (bound, "above_range")


def test_stale_scrape():
    s = one(results=results(scraped_at=NOW - timedelta(minutes=2), requests_waiting=1))
    assert s.requests_waiting.status == "stale"


def test_deployment_without_the_name_label_has_missing_metrics_but_kubernetes_fields():
    dep = deployment()
    dep["spec"]["template"]["metadata"]["labels"] = {"app": "x"}
    s = one(deployments=[dep], results=results(requests_waiting=1))
    assert s.requests_waiting.status == "missing"
    assert s.desired_replicas.status == "ok"
    assert s.endpoint is None
