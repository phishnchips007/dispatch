"""Kind: each action end to end on a real API server and Kueue, FAKE GPUs.

    scripts/kind-up.sh; KUBE_CONTEXT=kind-atlas deploy/connect.sh      # in another terminal
    set -a; . deploy/.session.env; set +a; uv run pytest -m kind tests/kind

The executor acts with the atlas-executor token only. The test sets the scene (placeholder server and Jobs that sleep)
with the admin context, and refuses any context but kind-atlas.
"""

import os
import subprocess
import time
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from atlas.domain.actions import ScaleServing, SetQueueGpuQuota, SetWorkloadPriority, State
from atlas.executor import catalogue
from atlas.executor.run import Executor, utcnow
from atlas.sources.live import kube_client
from atlas.store import actions as store

pytestmark = [
    pytest.mark.kind,
    pytest.mark.skipif(
        os.environ.get("ATLAS_CLUSTER") != "kind-atlas",
        reason="source deploy/.session.env from KUBE_CONTEXT=kind-atlas deploy/connect.sh",
    ),
]

SERVER = "executor-test"
LABEL = "atlas.dev/executor-test=true"
ORIGINAL_QUOTA = SetQueueGpuQuota(serving=1, batch=1)


def kubectl(*args, stdin=None):
    return subprocess.run(
        ["kubectl", "--context", "kind-atlas", *args],
        input=stdin, capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip


def workload(kind, name, team, priority, spec, template_labels):
    labels = {
        "kueue.x-k8s.io/queue-name": team,
        catalogue.PRIORITY_LABEL: priority,
        "atlas.dev/executor-test": "true",
    }
    amounts = {"cpu": "10m", "memory": "16Mi", catalogue.GPU: 1}
    pod = {
        "terminationGracePeriodSeconds": 1,
        "containers": [
            {
                "name": "sleep",
                "image": "busybox:1.37",
                "command": ["sleep", "3600"],
                "resources": {"requests": amounts, "limits": amounts},
            }
        ],
    }
    if kind == "Job":
        pod["restartPolicy"] = "Never"
    template = {"metadata": {"labels": template_labels}, "spec": pod}
    kubectl(
        "create", "-f", "-",
        stdin=yaml.safe_dump(
            {
                "apiVersion": "batch/v1" if kind == "Job" else "apps/v1",
                "kind": kind,
                "metadata": {"name": name, "namespace": team, "labels": labels},
                "spec": {**spec, "template": template},
            }
        ),
    )  # fmt: skip


def job(name):
    workload("Job", name, "batch", "batch-low", {"suspend": True, "backoffLimit": 0}, {})


def server(replicas):
    labels = {"app.kubernetes.io/name": SERVER}
    spec = {"replicas": replicas, "selector": {"matchLabels": labels}}
    workload("Deployment", SERVER, "serving", "serving-high", spec, labels)


def wait_until(check, seconds=30):
    for _ in range(seconds * 2):
        if check():
            return
        time.sleep(0.5)
    raise AssertionError("the scene did not settle")


def reserved(queue):
    status = yaml.safe_load(kubectl("get", "clusterqueue", queue, "-o", "yaml"))
    return catalogue._gpus_reserved(status)


@pytest.fixture(scope="module")
def kube():
    return kube_client(Path(os.environ["ATLAS_EXECUTOR_KUBECONFIG"]))


@pytest.fixture(autouse=True)
def clean(kube):
    def reset():
        kubectl("-n", "serving", "delete", "deploy", "-l", LABEL, "--wait=true")
        kubectl("-n", "batch", "delete", "jobs", "-l", LABEL, "--wait=true")
        wait_until(lambda: reserved("serving") == reserved("batch") == 0)
        before = catalogue.observe(kube, ORIGINAL_QUOTA).before
        catalogue.write(kube, ORIGINAL_QUOTA, before, catalogue.after(ORIGINAL_QUOTA))

    reset()
    yield
    reset()


@pytest.fixture
def approve(kube, tmp_path):
    """Propose and approve a change; returns (connection, run), where run() carries it out."""
    conn = store.connect(tmp_path / "atlas.db")
    windows = dict.fromkeys(catalogue.WINDOWS, timedelta(seconds=15))

    def prepare(change, client=kube):
        action = store.propose(conn, change, catalogue.observe(kube, change), "tester", utcnow())
        store.approve(conn, action.id, action.digest, "tester", utcnow())
        executor = Executor(conn, client, windows, sleep=lambda s: time.sleep(min(s, 1)))
        return lambda: (executor.run_next().state, store.list_activity(conn)[0].detail)

    yield prepare
    conn.close()


def replicas():
    return int(kubectl("-n", "serving", "get", "deploy", SERVER, "-o", "jsonpath={.spec.replicas}"))


def test_scale_from_zero_is_verified(approve):
    server(0)
    assert approve(ScaleServing(deployment=SERVER, replicas=1))() == (
        State.VERIFIED,
        "1 of 1 available",
    )


def test_scale_out_without_a_free_gpu_rolls_back(approve):
    """Scenario 8, rehearsed: batch holds the second GPU inside its own quota, so the new replica stays pending."""
    server(1)
    job("holds-the-gpu")
    wait_until(lambda: reserved("serving") == reserved("batch") == 1)
    state, seen = approve(ScaleServing(deployment=SERVER, replicas=2))()
    assert state is State.ROLLED_BACK, seen
    assert "1 of 2 available" in seen
    assert replicas() == 1


def test_quota_moves_although_the_queue_status_changed_after_approval(approve):
    run = approve(SetQueueGpuQuota(serving=0, batch=2))
    job("first")
    job("second")
    wait_until(lambda: reserved("batch") == 2)
    state, seen = run()
    assert state is State.VERIFIED, seen
    state, seen = approve(ORIGINAL_QUOTA)()
    assert state is State.FAILED and "batch is using 2 GPUs" in seen


def test_priority_reaches_a_queued_workload(approve, kube):
    job("first")
    job("second")
    wait_until(lambda: reserved("batch") == 2)
    job("waiting")
    wait_until(lambda: "waiting" in kubectl("-n", "batch", "get", "workloads"))
    state, seen = approve(SetWorkloadPriority(job="waiting", priority_class="serving-high"))()
    assert state is State.VERIFIED, seen
    lower = SetWorkloadPriority(job="waiting", priority_class="batch-low")
    state, seen = approve(lower)()
    assert state is State.VERIFIED, seen


def test_a_target_scaled_by_hand_after_approval_is_left_alone(approve):
    server(0)
    run = approve(ScaleServing(deployment=SERVER, replicas=2))
    kubectl("-n", "serving", "scale", "deploy", SERVER, "--replicas=1")
    state, seen = run()
    assert state is State.FAILED and "changed since" in seen
    assert replicas() == 1


def test_the_reader_token_cannot_carry_out_an_action(approve):
    server(0)
    reader = kube_client(Path(os.environ["ATLAS_KUBECONFIG"]))
    state, seen = approve(ScaleServing(deployment=SERVER, replicas=1), reader)()
    assert state is State.FAILED and "forbidden" in seen
    assert replicas() == 0
