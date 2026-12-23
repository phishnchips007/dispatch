"""Mocked: API routes, source selection and error mapping, on stub sources. No cluster."""

import json
import threading
from datetime import UTC, datetime

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient
from test_executor import START, Cluster

from atlas.api.app import create_app
from atlas.config import Mode, Settings
from atlas.sources.base import KubernetesUnavailable, PrometheusUnavailable
from atlas.sources.live import LiveSource
from atlas.sources.replay import ReplaySource

REPLAY = Settings(mode=Mode.REPLAY)


class Stub:
    captured_at = datetime(2026, 12, 21, tzinfo=UTC)  # replay sources carry their capture time

    def __init__(self, objects=None, error=None):
        self.objects, self.error = objects or {}, error

    def list(self, kind, namespace=None):
        if self.error:
            raise self.error
        return self.objects.get(kind, [])

    def query(self, promql):  # part of the DataSource contract; no endpoint queries yet
        return []


def test_the_only_writes_are_proposing_and_deciding():
    app = create_app(REPLAY, Stub())
    writes = {r.path for r in app.routes if getattr(r, "methods", set()) - {"GET", "HEAD"}}
    assert writes == {
        "/api/actions",
        "/api/actions/{action_id}/approve",
        "/api/actions/{action_id}/reject",
    }


@pytest.mark.parametrize("path", ["/api/workloads", "/api/queues"])
def test_without_a_source_data_endpoints_say_what_to_set(path):
    response = TestClient(create_app(REPLAY)).get(path)
    assert response.status_code == 503
    assert "ATLAS_REPLAY_BUNDLE" in response.json()["detail"]


def test_kubernetes_outage_is_a_503_with_the_fix():
    error = KubernetesUnavailable("reader token expired or invalid: run deploy/connect.sh")
    response = TestClient(create_app(REPLAY, Stub(error=error))).get("/api/workloads")
    assert (response.status_code, response.json()) == (503, {"detail": str(error)})


def test_queue_without_status_is_missing_not_zero():
    cq = {"metadata": {"name": "new"}, "spec": {"resourceGroups": []}}
    queue = (
        TestClient(create_app(REPLAY, Stub({"clusterqueues": [cq]}))).get("/api/queues").json()[0]
    )
    for field in ("nominal_gpus", "gpus_in_use", "admitted", "pending"):
        assert (queue[field]["value"], queue[field]["status"]) == (None, "missing")


class Down(Stub):
    def query(self, promql):
        raise PrometheusUnavailable("Prometheus unreachable: is deploy/connect.sh running?")


LIVE = Settings(mode=Mode.LIVE, cluster="atlas")


def test_fleet_with_prometheus_down_still_lists_nodes():
    node = {"metadata": {"name": "n"}, "status": {"allocatable": {"nvidia.com/gpu": "1"}}}
    body = TestClient(create_app(LIVE, Down({"nodes": [node]}))).get("/api/fleet").json()
    assert (body[0]["name"], body[0]["gpus_allocatable"]["value"], body[0]["gpus"]) == (
        "n",
        1.0,
        [],
    )


@pytest.mark.parametrize(("stub", "expected"), [(Stub(), "reachable"), (Down(), "unreachable")])
def test_live_meta_reports_prometheus(stub, expected):
    body = TestClient(create_app(LIVE, stub)).get("/api/meta").json()
    assert (body["mode"], body["source_label"], body["prometheus"]) == (
        "live",
        "Live · atlas",
        expected,
    )


def test_replay_meta_names_the_recording():
    stub = Stub()
    stub.manifest = {"hardware": "2 x g6.xlarge"}
    body = TestClient(create_app(REPLAY, stub)).get("/api/meta").json()
    assert (body["source_label"], body["prometheus"]) == (
        "Recorded 2026-12-21 on 2 x g6.xlarge",
        "recorded",
    )


def test_page_is_served_and_never_parses_cluster_data_as_html():
    response = TestClient(create_app(REPLAY)).get("/")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
    assert "innerHTML" not in response.text and "insertAdjacentHTML" not in response.text


SCALE = {"change": {"kind": "scale_serving", "deployment": "llm", "replicas": 2}}


@pytest.fixture
def cluster():
    return Cluster()


@pytest.fixture
def live(tmp_path, cluster):
    kube = httpx.Client(transport=httpx.MockTransport(cluster.handle), base_url="http://kube")
    settings = Settings(mode=Mode.LIVE, state=tmp_path / "atlas.db", actor="ali")
    return TestClient(create_app(settings, LiveSource(kube, kube)))


def test_propose_then_approve_the_change_that_was_shown(live, cluster):
    action = live.post("/api/actions", json=SCALE).json()
    assert (action["state"], action["observed"]["before"]) == ("proposed", {"replicas": 1})
    path = f"/api/actions/{action['id']}/approve"
    assert live.post(path, json={"digest": "something else"}).status_code == 409
    approved = live.post(path, json={"digest": action["digest"]}).json()
    assert (approved["state"], approved["approved_by"]) == ("approved", "ali")
    assert [a["event"] for a in live.get("/api/activity").json()] == [
        "approved",
        "refused",
        "proposed",
    ]
    assert cluster.patches == []  # only the executor changes the cluster


def test_reject(live):
    action = live.post("/api/actions", json=SCALE).json()
    live.post(f"/api/actions/{action['id']}/reject", json={"digest": action["digest"]})
    assert live.get("/api/actions").json()[0]["state"] == "rejected"
    assert live.post("/api/actions/99/reject", json={"digest": "x"}).status_code == 404


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"change": SCALE["change"] | {"replicas": 9}}, 409),  # more GPUs than there are
        ({"change": SCALE["change"] | {"image": "evil"}}, 422),
        ({"change": {"kind": "exec", "command": "sh"}}, 422),
        (SCALE | {"manifest": {}}, 422),
    ],
)
def test_a_proposal_outside_the_catalogue_or_its_bounds_is_refused(live, body, status):
    assert live.post("/api/actions", json=body).status_code == status
    assert live.get("/api/actions").json() == []


def test_a_page_on_another_site_cannot_post_without_asking_the_browser(live):
    """Browsers send cross-site JSON only after a CORS check, which Atlas never grants."""
    for headers in ({}, {"Content-Type": "text/plain"}):
        response = live.post("/api/actions", content=json.dumps(SCALE), headers=headers)
        assert response.status_code == 422


def test_deciding_needs_a_named_engineer(tmp_path):
    settings = Settings(mode=Mode.LIVE, state=tmp_path / "atlas.db")
    response = TestClient(create_app(settings, Stub())).post("/api/actions", json=SCALE)
    assert response.status_code == 403 and "ATLAS_ACTOR" in response.json()["detail"]


def test_replay_refuses_every_post_and_says_what_was_not_recorded(tmp_path):
    manifest = dict.fromkeys(("cluster", "hardware"), "x") | {
        "schema_version": 1,
        "captured_at": START.isoformat(),
        "versions": {},
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    client = TestClient(create_app(REPLAY, ReplaySource(tmp_path)))
    for path in ("/api/actions", "/api/actions/1/approve", "/api/actions/1/reject"):
        response = client.post(path, json={})
        assert (response.status_code, response.json()["detail"]) == (409, "replay: no changes")
    assert client.get("/api/actions").status_code == 404


def test_the_rules_run_while_the_live_app_is_up(tmp_path, monkeypatch):
    ran = threading.Event()
    monkeypatch.setattr("atlas.evaluator.evaluate", lambda *args: ran.set())
    with TestClient(create_app(Settings(mode=Mode.LIVE, state=tmp_path / "atlas.db"), Stub())):
        assert ran.wait(5)
