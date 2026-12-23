"""Nodes and their GPUs: Kubernetes says what is allocated, DCGM says what the GPU is doing."""

from collections import defaultdict
from datetime import UTC, datetime

from atlas.domain.measured import Measured, Metric, kubernetes, measure, prometheus, sample_value
from atlas.domain.pods import GPU, gpu_requests, holds_resources
from atlas.domain.schemas import Gpu, Node
from atlas.domain.workloads import is_true

# Each GPU is scraped twice (ADR-0006 amendment, 2026-12-20); only the explicit job is read.
JOB = '{job="dcgm-exporter"}'


def dcgm(metric: str) -> str:
    return f"DCGM_FI_DEV_{metric}{JOB}"


# Gpu field -> (PromQL, unit). Names recorded live with DCGM Exporter 4.7.0-4.9.0 on 2026-12-20.
METRICS = {
    # 0–1: peaked at 1 under load while DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO read 0.90 (live, 2026-12-21,
    # evidence/2026-12-21T040435Z-live-serving).
    "utilization": Metric(dcgm("GPU_UTIL_RATIO"), "ratio"),
    "memory_used": Metric(dcgm("FB_USED_BYTES"), "bytes"),
    "vram_total": Metric(f"{dcgm('FB_USED_BYTES')} + {dcgm('FB_FREE_BYTES')}", "bytes"),
    "temperature": Metric(dcgm("GPU_TEMP_CELSIUS"), "celsius"),
    "power": Metric(dcgm("BOARD_POWER_WATTS"), "watts"),
}
# When each GPU was last scraped. A result's own timestamp is when the query ran, so it cannot say this.
FRESHNESS = f"timestamp({dcgm('GPU_TEMP_CELSIUS')})"
QUERIES = [m.promql for m in METRICS.values()] + [FRESHNESS]


def by_uuid(result: list[dict]) -> dict[str, dict]:
    return {s["metric"]["UUID"]: s for s in result if "UUID" in s["metric"]}


def build_gpus(results: dict[str, list[dict]], now: datetime) -> dict[str | None, list[Gpu]]:
    """GPUs DCGM reports, by node name. `results` maps each PromQL in QUERIES to its result."""
    samples = {field: by_uuid(results.get(m.promql, [])) for field, m in METRICS.items()}
    freshness = by_uuid(results.get(FRESHNESS, []))
    scraped = {uuid: datetime.fromtimestamp(sample_value(s), UTC) for uuid, s in freshness.items()}

    labels: dict[str, dict] = {}
    for per_uuid in [*samples.values(), freshness]:
        for uuid, sample in per_uuid.items():
            labels.setdefault(uuid, sample["metric"])

    by_node: dict[str | None, list[Gpu]] = defaultdict(list)
    for uuid, lab in sorted(labels.items(), key=lambda item: int(item[1].get("gpu", 0))):
        values = {
            field: measure(
                sample_value(samples[field].get(uuid)),
                m.unit,
                prometheus(m.promql),
                scraped.get(uuid),
                now,
            )
            for field, m in METRICS.items()
        }
        pods = [f"{lab['namespace']}/{lab['pod']}"] if lab.get("pod") else []
        by_node[lab.get("node")].append(
            Gpu(uuid=uuid, model=lab.get("modelName", "unknown"), pods=pods, **values)
        )
    return by_node


def build_fleet(
    nodes: list[dict], pods: list[dict], results: dict[str, list[dict]], now: datetime
) -> list[Node]:
    gpus = build_gpus(results, now)
    requested: dict[str, float] = defaultdict(float)
    for pod in pods:
        if holds_resources(pod):
            requested[pod["spec"]["nodeName"]] += gpu_requests(pod)

    def gpu_count(count: float, obj: str, field: str) -> Measured:
        return measure(count, "gpus", kubernetes(obj, field), now, now)

    return [
        Node(
            name=(name := node["metadata"]["name"]),
            pool=node["metadata"].get("labels", {}).get("atlas.dev/pool"),
            instance_type=node["metadata"]
            .get("labels", {})
            .get("node.kubernetes.io/instance-type"),
            ready=is_true(node, "Ready"),
            # A node without the device plugin advertises no GPU resource: that is 0 GPUs, read from the node.
            gpus_allocatable=gpu_count(
                float(node["status"].get("allocatable", {}).get(GPU, 0)),
                f"Node/{name}",
                f"status.allocatable.{GPU}",
            ),
            gpus_requested=gpu_count(
                requested[name], f"Pods on Node/{name}", f"spec.containers.resources.requests.{GPU}"
            ),
            gpus=gpus.get(name, []),
        )
        for node in sorted(nodes, key=lambda n: n["metadata"]["name"])
    ]
