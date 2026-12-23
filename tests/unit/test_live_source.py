"""Mocked: the live source against fake HTTP responses. Shows request paths and error handling, not cluster behaviour."""

import json
from pathlib import Path

import httpx2 as httpx
import pytest

from atlas.sources.base import KubernetesUnavailable, PrometheusUnavailable
from atlas.sources.live import LiveSource, read_kubeconfig

VECTOR = [{"metric": {"gpu": "0"}, "value": [1798834970.0, "0.42"]}]


def source(handler) -> tuple[LiveSource, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request):
        seen.append(request)
        return handler(request)

    transport = httpx.MockTransport(record)
    kube = httpx.Client(base_url="https://kube.test", transport=transport)
    prom = httpx.Client(base_url="http://prom.test", transport=transport)
    return LiveSource(kube, prom), seen


def prom(result, result_type="vector") -> dict:
    return {"status": "success", "data": {"resultType": result_type, "result": result}}


def items(request):
    return httpx.Response(200, json={"items": [{"metadata": {"name": "x"}}]})


@pytest.mark.parametrize(
    ("kind", "namespace", "path"),
    [
        ("nodes", None, "/api/v1/nodes"),
        ("pods", "serving", "/api/v1/namespaces/serving/pods"),
        ("deployments", "serving", "/apis/apps/v1/namespaces/serving/deployments"),
        ("workloads", None, "/apis/kueue.x-k8s.io/v1beta2/workloads"),
        ("clusterqueues", None, "/apis/kueue.x-k8s.io/v1beta2/clusterqueues"),
    ],
)
def test_list_requests_the_right_path(kind, namespace, path):
    live, seen = source(items)
    assert live.list(kind, namespace) == [{"metadata": {"name": "x"}}]
    assert (seen[0].method, seen[0].url.path) == ("GET", path)


def test_cluster_scoped_kind_refuses_a_namespace():
    live, seen = source(items)
    with pytest.raises(ValueError, match="not namespaced"):
        live.list("nodes", "serving")
    assert seen == []


def test_unknown_kind_is_refused_before_any_request():
    live, seen = source(items)
    with pytest.raises(ValueError, match="unknown kind"):
        live.list("secrets")
    assert seen == []


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "token expired or invalid: run deploy/connect.sh"),
        (403, "may not list pods"),
        (500, "returned 500 for pods"),
    ],
)
def test_kubernetes_errors_name_the_cause(status, message):
    live, _ = source(lambda r: httpx.Response(status))
    with pytest.raises(KubernetesUnavailable, match=message):
        live.list("pods")


def test_unreachable_kubernetes_hides_the_endpoint():
    def down(request):
        raise httpx.ConnectError("cannot reach https://ABC.gr7.us-east-1.eks.amazonaws.com")

    live, _ = source(down)
    with pytest.raises(KubernetesUnavailable) as caught:
        live.list("pods")
    assert "eks.amazonaws.com" not in str(caught.value)
    assert caught.value.__cause__ is None


def test_query_sends_promql_and_returns_the_vector():
    promql = 'DCGM_FI_DEV_GPU_UTIL_RATIO{job="dcgm-exporter"}'
    live, seen = source(lambda r: httpx.Response(200, json=prom(VECTOR)))
    assert live.query(promql) == VECTOR
    assert seen[0].url.path == "/api/v1/query"
    assert seen[0].url.params["query"] == promql


def test_empty_result_is_passed_through_for_views_to_mark_missing():
    live, _ = source(lambda r: httpx.Response(200, json=prom([])))
    assert live.query("up") == []


def test_prometheus_down_is_unavailable_not_empty():
    def down(request):
        raise httpx.ConnectError("refused")

    live, _ = source(down)
    with pytest.raises(PrometheusUnavailable, match="deploy/connect.sh"):
        live.query("up")


def test_rejected_query_is_a_bug_not_an_outage():
    body = {"status": "error", "errorType": "bad_data", "error": "parse error"}
    live, _ = source(lambda r: httpx.Response(400, json=body))
    with pytest.raises(ValueError, match="parse error"):
        live.query("up{")


def test_non_vector_result_is_refused():
    live, _ = source(lambda r: httpx.Response(200, json=prom([1, "2"], "scalar")))
    with pytest.raises(ValueError, match="scalar"):
        live.query("time()")


def kubeconfig(tmp_path, user: dict) -> Path:
    """The shape deploy/connect.sh writes. JSON is valid YAML."""
    config = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [
            {
                "name": "c",
                "cluster": {"server": "https://k.test", "certificate-authority-data": "Q0E="},
            }
        ],
        "users": [{"name": "atlas-reader", "user": user}],
        "contexts": [{"name": "atlas-reader", "context": {"cluster": "c", "user": "atlas-reader"}}],
        "current-context": "atlas-reader",
    }
    path = tmp_path / "reader"
    path.write_text(json.dumps(config))
    return path


def test_reads_server_ca_and_token(tmp_path):
    assert read_kubeconfig(kubeconfig(tmp_path, {"token": "t0k"})) == (
        "https://k.test",
        "Q0E=",
        "t0k",
    )


@pytest.mark.parametrize(
    "user",
    [
        {"exec": {"command": "aws", "args": ["eks", "get-token"]}},  # EKS admin context
        {"client-certificate-data": "x", "client-key-data": "y"},  # kind admin context
    ],
    ids=["eks-admin", "kind-admin"],
)
def test_admin_kubeconfigs_are_refused(tmp_path, user):
    with pytest.raises(ValueError, match="no token"):
        read_kubeconfig(kubeconfig(tmp_path, user))
