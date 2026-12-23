"""Mocked: the capture command on a stub source: round trip through replay, scrubbing, refusals. No cluster."""

import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.config import Mode, Settings
from atlas.domain import fleet, serving
from atlas.domain.actions import Observed, ScaleServing
from atlas.recorder.__main__ import main
from atlas.recorder.capture import capture
from atlas.rules import engine
from atlas.sources.base import KubernetesUnavailable
from atlas.sources.replay import ReplaySource
from atlas.store import actions as store

ACCOUNT = "123456789012"
DIGEST = (
    "sha256:" + "0" * 20 + "123456789012" + "0" * 32
)  # 12 digits inside a digest are not an account ID
APP = {"app.kubernetes.io/name": "vllm-hello"}
HW = {"hardware": "test hardware"}


@pytest.fixture
def live(tmp_path_factory):
    state = tmp_path_factory.mktemp("state") / "atlas.db"
    return Settings(mode=Mode.LIVE, cluster="atlas", state=state)


class Stub:
    """Answers like a live source: no capture time of its own."""

    captured_at = None

    def __init__(self, objects, queries=None, error=None):
        self.objects, self.queries, self.error = objects, queries or {}, error

    def list(self, kind, namespace=None):
        if self.error:
            raise self.error
        items = self.objects.get(kind, [])
        return [o for o in items if namespace in (None, o["metadata"].get("namespace"))]

    def query(self, promql):
        return self.queries.get(promql, [])


def cluster():
    gpu_pod = {
        "metadata": {
            "name": "vllm-hello-abc",
            "namespace": "serving",
            "labels": APP,
            "managedFields": [{"manager": "kubectl"}],
            "annotations": {
                "eks.amazonaws.com/role-arn": f"arn:aws:iam::{ACCOUNT}:role/atlas-vllm"
            },
        },
        "spec": {
            "nodeName": "ip-10-42-22-125.ec2.internal",
            "containers": [
                {
                    "image": f"{ACCOUNT}.dkr.ecr.us-east-1.amazonaws.com/vllm@{DIGEST}",
                    "env": [
                        {"name": "HF_TOKEN", "value": "hf_secret"},
                        {"name": "X", "valueFrom": {}},
                    ],
                    "resources": {"requests": {"nvidia.com/gpu": "1"}},
                }
            ],
        },
        "status": {"phase": "Running"},
    }
    node = {
        "metadata": {
            "name": "ip-10-42-22-125.ec2.internal",
            "labels": {"atlas.dev/owner": "999999999999"},
        },
        "status": {
            "allocatable": {"nvidia.com/gpu": "1"},
            "conditions": [{"type": "Ready", "status": "True"}],
        },
    }
    deployment = {
        "metadata": {"name": "vllm-hello", "namespace": "serving"},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": APP},
            "template": {"metadata": {"labels": APP}},
        },
        "status": {"observedGeneration": 1, "readyReplicas": 1},
    }
    cq = {
        "metadata": {"name": "serving"},
        "spec": {"cohort": "atlas", "resourceGroups": []},
        "status": {"admittedWorkloads": 1, "pendingWorkloads": 0},
    }
    objects = {
        "nodes": [node],
        "pods": [gpu_pod],
        "deployments": [deployment],
        "clusterqueues": [cq],
    }
    now = datetime.now(UTC).timestamp()
    gpu = {"UUID": "GPU-1", "gpu": "0", "modelName": "NVIDIA L4", "node": node["metadata"]["name"]}
    app = {"namespace": "serving", "app_kubernetes_io_name": "vllm-hello"}
    queries = {
        fleet.METRICS["temperature"].promql: [{"metric": gpu, "value": [now, "41"]}],
        fleet.FRESHNESS: [{"metric": gpu, "value": [now, str(now - 5)]}],
        serving.METRICS["requests_waiting"].promql: [{"metric": app, "value": [now, "2"]}],
        serving.FRESHNESS: [{"metric": app, "value": [now, str(now - 5)]}],
    }
    return objects, queries


def test_replay_of_a_capture_answers_exactly_as_the_capture_did(tmp_path, live):
    """Capture -> replay returns equal responses (apart from /api/meta, not captured)."""
    conn = store.connect(live.state)
    scale = ScaleServing(deployment="vllm-hello", replicas=2)
    observed = Observed(before={"replicas": 1}, versions={})
    store.propose(conn, scale, observed, "ali", datetime.now(UTC))
    captured = capture(Stub(*cluster()), live, tmp_path, HW)
    replay = TestClient(create_app(Settings(mode=Mode.REPLAY), ReplaySource(tmp_path)))
    assert set(captured) == {
        "/api/fleet",
        "/api/serving",
        "/api/workloads",
        "/api/queues",
        "/api/benchmarks",
        "/api/recommendations",
        "/api/actions",
        "/api/activity",
    }
    assert {route: replay.get(route).json() for route in captured} == captured
    # the round trip carried real values, not just empty lists
    assert captured["/api/serving"][0]["requests_waiting"]["value"] == 2.0
    assert captured["/api/actions"][0]["change"]["replicas"] == 2
    assert captured["/api/fleet"][0]["gpus"][0]["temperature"]["status"] == "ok"


def test_bundle_holds_no_aws_identifier_or_credential(tmp_path, live):
    """Spec acceptance 7, with the account ID found in the ARN and the ECR host, and one passed in."""
    objects, queries = cluster()
    capture(Stub(objects, queries), live, tmp_path, HW, {"999999999999"})
    text = "".join(p.read_text() for p in tmp_path.rglob("*.json"))
    assert DIGEST in text  # left whole, though it contains the account's digits
    for leaked in (ACCOUNT, "999999999999", "arn:aws", "hf_secret", "managedFields"):
        assert leaked not in text.replace(DIGEST, "")
    assert "<arn>" in text and "<account-id>.dkr.ecr" in text


def test_a_bundle_holds_what_the_rules_read(tmp_path, live):
    objects, queries = cluster()
    ended = {"terminated": {"exitCode": 1, "message": "out of memory"}}
    objects["pods"][0]["status"]["containerStatuses"] = [
        {"name": "vllm", "ready": False, "restartCount": 3, "lastState": ended, "imageID": "x"}
    ]
    capture(Stub(objects, queries), live, tmp_path, HW)
    replay = ReplaySource(tmp_path)
    assert replay.list("pods")[0]["status"]["containerStatuses"] == [
        {"name": "vllm", "ready": False, "restartCount": 3, "lastState": ended}
    ]
    recorded = json.loads((tmp_path / "queries.json").read_text())
    assert set(engine.QUERIES) <= recorded.keys()


def test_eks_endpoint_is_scrubbed(tmp_path, live):
    objects, _ = cluster()
    objects["nodes"][0]["metadata"]["annotations"] = {
        "x": "https://ABCDEF.gr7.us-east-1.eks.amazonaws.com"
    }
    capture(Stub(objects), live, tmp_path, HW)
    assert "eks.amazonaws.com" not in (tmp_path / "objects" / "nodes.json").read_text()


def test_manifest_states_what_and_where(tmp_path, live):
    manifest = {
        "hardware": "2 x g6.xlarge (NVIDIA L4)",
        "versions": {"kueue": "v0.21.2"},
        "scenario": "quota",
    }
    capture(Stub({}), live, tmp_path, manifest)
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["cluster"] == "atlas"
    assert manifest["hardware"] == "2 x g6.xlarge (NVIDIA L4)"
    assert manifest["scenario"] == "quota"
    assert manifest["versions"]["kueue"] == "v0.21.2" and "atlas" in manifest["versions"]


def test_kubernetes_outage_writes_nothing(tmp_path, live):
    error = KubernetesUnavailable("reader token expired or invalid: run deploy/connect.sh")
    with pytest.raises(RuntimeError, match="reader token expired"):
        capture(Stub({}, error=error), live, tmp_path / "b", HW)
    assert not (tmp_path / "b").exists()


def test_cli_refuses_a_non_empty_directory(tmp_path, capsys):
    (tmp_path / "keep.txt").write_text("x")
    with pytest.raises(SystemExit):
        main(["capture", str(tmp_path), "--hardware", "x"])
    assert "not empty" in capsys.readouterr().err


def test_cli_without_live_settings_says_what_to_source(tmp_path, monkeypatch, capsys):
    for k in ("ATLAS_KUBECONFIG", "ATLAS_PROMETHEUS_URL"):
        monkeypatch.delenv(k, raising=False)
    assert main(["capture", str(tmp_path / "b"), "--hardware", "x"]) == 1
    assert "deploy/.session.env" in capsys.readouterr().err
