"""Contract tests against a running cluster, through the same app the API serves.

    set -a; . deploy/.session.env; set +a     # written by deploy/connect.sh
    uv run pytest -m kind                     # kind context: FAKE GPUs, no DCGM; checks shape and plumbing only
    uv run pytest -m live                     # atlas context, approved paid session: real GPUs and vLLM

Reads as atlas-reader only. Skipped unless ATLAS_MODE=live.
"""

import os
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from atlas.api.app import create_app
from atlas.config import load_settings

pytestmark = [
    pytest.mark.kind,
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("ATLAS_MODE") != "live", reason="source deploy/.session.env first"
    ),
]

FLEET_BUDGET_S = 2.0  # PRD performance target, spec acceptance 8


@pytest.fixture(scope="module")
def settings():
    return load_settings()


@pytest.fixture(scope="module")
def client(settings):
    return TestClient(create_app(settings))


@pytest.fixture(scope="module")
def on_gpus(settings):
    return not (settings.cluster or "").startswith("kind")


def api_routes():
    """Every /api route with the schema it declares, so a new endpoint is checked without editing this file."""
    app = create_app(load_settings({"ATLAS_MODE": "replay"}))
    return {
        r.path: r.response_model
        for r in app.routes
        if getattr(r, "path", "").startswith("/api/") and "GET" in r.methods
    }


@pytest.mark.parametrize(("route", "schema"), api_routes().items())
def test_endpoint_matches_its_schema(client, route, schema):
    response = client.get(route)
    assert response.status_code == 200, response.text
    TypeAdapter(schema).validate_python(response.json())


def test_prometheus_is_reachable(client):
    assert client.get("/api/meta").json()["prometheus"] == "reachable"


def test_fleet_within_budget(client):
    """Acceptance 8, in process: all 5 calls of the full read path (Kubernetes + Prometheus) within budget.
    scripts/record-serving.sh records the same over HTTP."""
    timings = []
    for _ in range(5):
        start = time.perf_counter()
        assert client.get("/api/fleet").status_code == 200
        timings.append(time.perf_counter() - start)
    print(f"/api/fleet seconds: {', '.join(f'{t:.3f}' for t in timings)}")
    assert max(timings) < FLEET_BUDGET_S


def test_every_gpu_node_reports_dcgm(client, on_gpus):
    if not on_gpus:
        pytest.skip("kind has fake GPUs and no DCGM Exporter")
    gpu_nodes = [
        n for n in client.get("/api/fleet").json() if (n["gpus_allocatable"]["value"] or 0) > 0
    ]
    assert gpu_nodes, "no node advertises nvidia.com/gpu"
    for node in gpu_nodes:
        assert len(node["gpus"]) == node["gpus_allocatable"]["value"], node["name"]
        for gpu in node["gpus"]:
            for field in ("utilization", "memory_used", "vram_total", "temperature", "power"):
                assert gpu[field]["status"] == "ok", (node["name"], field, gpu[field])


def test_vllm_reports_its_metrics(client, on_gpus):
    if not on_gpus:
        pytest.skip("kind runs no vLLM")
    serving = {s["name"]: s for s in client.get("/api/serving").json()}
    if "vllm-hello" not in serving:
        pytest.skip("vllm-hello is not deployed")
    s = serving["vllm-hello"]
    assert s["ready_replicas"]["value"] == 1 and s["gpus"]["value"] == 1
    for field in ("requests_waiting", "kv_cache_usage", "generation_tokens_per_s"):
        assert s[field]["status"] == "ok", (field, s[field])
