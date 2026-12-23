"""vLLM Deployments in the `serving` namespace.

Prometheus scrapes vLLM through the chart's `kubernetes-pods` job, which copies each pod's labels onto its series.
A Deployment's series are found by its pod label `app.kubernetes.io/name` (set on every Atlas serving manifest);
a Deployment without that label shows every metric as `missing`.
"""

from datetime import UTC, datetime

from atlas.domain.measured import Measured, Metric, kubernetes, measure, prometheus, sample_value
from atlas.domain.pods import GPU, gpu_requests, holds_resources
from atlas.domain.schemas import Serving

NAMESPACE = "serving"
NAME_LABEL = "app.kubernetes.io/name"
JOB = 'job="kubernetes-pods"'
BY = "namespace, app_kubernetes_io_name"  # the pod label, as Prometheus names it


def quantile(q: float, histogram: str) -> str:
    return (
        f"histogram_quantile({q}, sum by ({BY}, le) (rate(vllm:{histogram}_bucket{{{JOB}}}[5m])))"
    )


# Serving field -> Metric. Names and buckets recorded from vLLM v0.35.0, 2026-12-20.
METRICS = {
    "ttft_p50": Metric(quantile(0.5, "time_to_first_token_seconds"), "seconds", 2560.0),
    "ttft_p95": Metric(quantile(0.95, "time_to_first_token_seconds"), "seconds", 2560.0),
    "inter_token_p50": Metric(quantile(0.5, "inter_token_latency_seconds"), "seconds", 80.0),
    "inter_token_p95": Metric(quantile(0.95, "inter_token_latency_seconds"), "seconds", 80.0),
    "generation_tokens_per_s": Metric(
        f"sum by ({BY}) (rate(vllm:generation_tokens_total{{{JOB}}}[5m]))", "tokens/s"
    ),
    "requests_waiting": Metric(f"sum by ({BY}) (vllm:num_requests_waiting{{{JOB}}})", "requests"),
    # vLLM's HELP text: "1 means 100 percent usage". The busiest replica is shown.
    "kv_cache_usage": Metric(f"max by ({BY}) (vllm:kv_cache_usage_perc{{{JOB}}})", "ratio"),
}
FRESHNESS = f"max by ({BY}) (timestamp(vllm:num_requests_waiting{{{JOB}}}))"
QUERIES = [m.promql for m in METRICS.values()] + [FRESHNESS]


def by_app(result: list[dict]) -> dict[tuple[str, str], dict]:
    return {
        (s["metric"].get("namespace"), s["metric"].get("app_kubernetes_io_name")): s
        for s in result
        if s["metric"].get("app_kubernetes_io_name")
    }


def matches(selector: dict[str, str], labels: dict[str, str]) -> bool:
    return bool(selector) and selector.items() <= labels.items()


def endpoint(deployment: dict, services: list[dict]) -> str | None:
    template_labels = deployment["spec"]["template"]["metadata"].get("labels", {})
    for svc in services:
        if matches(svc["spec"].get("selector", {}), template_labels):
            port = svc["spec"]["ports"][0]["port"]
            return f"{svc['metadata']['name']}.{svc['metadata']['namespace']}.svc:{port}"
    return None


def build_one(
    dep: dict, pods: list[dict], services: list[dict], samples: dict, scraped: dict, now: datetime
) -> Serving:
    meta, spec, status = dep["metadata"], dep["spec"], dep.get("status", {})
    obj = f"Deployment/{meta['name']}"
    selector = spec.get("selector", {}).get("matchLabels", {})
    own = [
        p for p in pods if matches(selector, p["metadata"].get("labels", {})) and holds_resources(p)
    ]
    # Kubernetes omits readyReplicas when it is 0; once the controller has reported, absent means 0.
    ready = status.get("readyReplicas", 0) if "observedGeneration" in status else None
    key = (meta["namespace"], spec["template"]["metadata"].get("labels", {}).get(NAME_LABEL))

    def from_prometheus(field: str) -> Measured:
        m = METRICS[field]
        return measure(
            sample_value(samples[field].get(key)),
            m.unit,
            prometheus(m.promql),
            scraped.get(key),
            now,
            m.top_bucket,
        )

    return Serving(
        name=meta["name"],
        namespace=meta["namespace"],
        endpoint=endpoint(dep, services),
        ready_replicas=measure(
            ready, "replicas", kubernetes(obj, "status.readyReplicas"), now, now
        ),
        desired_replicas=measure(
            spec.get("replicas", 1), "replicas", kubernetes(obj, "spec.replicas"), now, now
        ),
        gpus=measure(
            sum(gpu_requests(p) for p in own),
            "gpus",
            kubernetes(f"Pods of {obj}", f"spec.containers.resources.requests.{GPU}"),
            now,
            now,
        ),
        **{field: from_prometheus(field) for field in METRICS},
    )


def build_serving(
    deployments: list[dict],
    pods: list[dict],
    services: list[dict],
    results: dict[str, list[dict]],
    now: datetime,
) -> list[Serving]:
    """Pods and Services are from the same namespace as the Deployments (the API lists `serving` only)."""
    samples = {field: by_app(results.get(m.promql, [])) for field, m in METRICS.items()}
    scraped = {
        key: datetime.fromtimestamp(sample_value(s), UTC)
        for key, s in by_app(results.get(FRESHNESS, [])).items()
    }
    return [build_one(dep, pods, services, samples, scraped, now) for dep in deployments]
