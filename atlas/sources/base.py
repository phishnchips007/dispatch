"""The one contract every view reads through (ADR-0007).

Live and replay implement the same two calls, so a view never knows which mode it runs in.
"""

from datetime import datetime
from typing import Protocol

# Kubernetes object kinds Atlas reads -> (API group path, namespaced). The kind is also the file name in a
# replay bundle's objects/ folder. Every entry must stay within the atlas-reader ClusterRole.
KINDS = {
    "nodes": ("/api/v1", False),
    "pods": ("/api/v1", True),
    "events": ("/api/v1", True),
    "services": ("/api/v1", True),
    "deployments": ("/apis/apps/v1", True),
    "workloads": ("/apis/kueue.x-k8s.io/v1beta2", True),
    "localqueues": ("/apis/kueue.x-k8s.io/v1beta2", True),
    "clusterqueues": ("/apis/kueue.x-k8s.io/v1beta2", False),
}


def check_kind(kind: str) -> tuple[str, bool]:
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    return KINDS[kind]


# Both messages name the cause and the fix, for the API to show as-is.
class KubernetesUnavailable(RuntimeError):
    """The API answers 503: without Kubernetes there is nothing to show."""


class PrometheusUnavailable(RuntimeError):
    """Views show metrics as `missing` and still serve Kubernetes fields."""


# A Prometheus instant query's `data.result`, unchanged: [{"metric": {...}, "value": [<unix ts>, "<number>"]}].
# An empty list means no sample: views turn it into `missing`.
# The sample's <unix ts> is when the query ran, not when the value was scraped: freshness comes from a
# separate timestamp(...) query.
QueryResult = list[dict]


class DataSource(Protocol):
    # A snapshot's capture time (replay, or a capture in progress); None for a live source. Views judge freshness at it.
    captured_at: datetime | None

    def list(self, kind: str, namespace: str | None = None) -> list[dict]:
        """Kubernetes objects of one kind, as the API returns them, optionally in one namespace."""

    def query(self, promql: str) -> QueryResult:
        """One Prometheus instant query."""


def query_all(source: DataSource, queries: list[str]) -> dict[str, QueryResult]:
    """All or nothing: with Prometheus down every metric is `missing`, while Kubernetes fields still show."""
    try:
        return {promql: source.query(promql) for promql in queries}
    except PrometheusUnavailable:
        return {}
