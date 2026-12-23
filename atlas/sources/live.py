"""Reads a real cluster as atlas-reader, and Prometheus through the local tunnel. GET requests only.

Only token kubeconfigs are accepted: the ones deploy/connect.sh writes. The admin contexts (AWS `exec` on EKS, client
certificates on kind) are refused, so Atlas cannot be pointed at more power than the reader has by mistake.
"""

import base64
import ssl
from pathlib import Path

import httpx2 as httpx
import yaml

from atlas.sources.base import KubernetesUnavailable, PrometheusUnavailable, QueryResult, check_kind

# Fail fast: a source slower than the whole /api/fleet budget (2 s, PRD) is reported as unavailable.
TIMEOUT_S = 2


class LiveSource:
    captured_at = None  # live: views judge freshness at the current time

    def __init__(self, kube: httpx.Client, prometheus: httpx.Client):
        self.kube = kube
        self.prometheus = prometheus

    def list(self, kind: str, namespace: str | None = None) -> list[dict]:
        group, namespaced = check_kind(kind)
        if namespace and not namespaced:
            raise ValueError(f"{kind} are not namespaced")
        path = f"{group}/namespaces/{namespace}/{kind}" if namespace else f"{group}/{kind}"
        try:
            response = self.kube.get(path)
        except httpx.TransportError as e:
            # The error text would name the EKS endpoint, which stays out of responses (scrub rule).
            raise KubernetesUnavailable(
                f"Kubernetes API unreachable ({type(e).__name__})"
            ) from None
        if response.status_code == 401:
            raise KubernetesUnavailable("reader token expired or invalid: run deploy/connect.sh")
        if response.status_code == 403:
            raise KubernetesUnavailable(f"atlas-reader may not list {kind}: check atlas-rbac.yaml")
        if response.status_code != 200:
            raise KubernetesUnavailable(
                f"Kubernetes API returned {response.status_code} for {kind}"
            )
        return response.json()["items"]

    def query(self, promql: str) -> QueryResult:
        try:
            response = self.prometheus.get("/api/v1/query", params={"query": promql})
        except httpx.TransportError:
            raise PrometheusUnavailable(
                "Prometheus unreachable: is deploy/connect.sh running?"
            ) from None
        if response.status_code in (400, 422):  # a malformed query is Atlas's bug, not an outage
            raise ValueError(f"Prometheus rejected {promql!r}: {response.json().get('error')}")
        if response.status_code != 200:
            raise PrometheusUnavailable(f"Prometheus returned {response.status_code}")
        data = response.json()["data"]
        if data["resultType"] != "vector":
            raise ValueError(f"{promql!r} returned a {data['resultType']}, not a vector")
        return data["result"]


def connect(kubeconfig: Path, prometheus_url: str) -> LiveSource:
    return LiveSource(
        kube_client(kubeconfig), httpx.Client(base_url=prometheus_url, timeout=TIMEOUT_S)
    )


def kube_client(kubeconfig: Path) -> httpx.Client:
    server, ca, token = read_kubeconfig(kubeconfig)
    tls = ssl.create_default_context(cadata=base64.b64decode(ca).decode())
    return httpx.Client(
        base_url=server,
        headers={"Authorization": f"Bearer {token}"},
        verify=tls,
        timeout=TIMEOUT_S,
    )


def read_kubeconfig(path: Path) -> tuple[str, str, str]:
    """(server, base64 CA, token) of the current context."""
    config = yaml.safe_load(path.read_text())
    context = named(config["contexts"], config["current-context"])["context"]
    cluster = named(config["clusters"], context["cluster"])["cluster"]
    user = named(config["users"], context["user"])["user"]
    if "token" not in user:
        raise ValueError(f"{path} has no token: use a kubeconfig written by deploy/connect.sh")
    return cluster["server"], cluster["certificate-authority-data"], user["token"]


def named(entries: list[dict], name: str) -> dict:
    return next(e for e in entries if e["name"] == name)
