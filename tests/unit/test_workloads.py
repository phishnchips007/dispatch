"""Mocked: classifier rule order and states on small hand-made objects.

The message strings are copied from the kind recordings (tests/fixtures/kind/); the objects around them are
made up. The recorded tests in tests/recorded/ run the classifier on the real captured objects.
"""

import pytest

from atlas.domain.workloads import build_workloads, classify, state

QUOTA_MSG = "couldn't assign flavors to pod set main: insufficient unused quota for nvidia.com/gpu in flavor l4, 1 more needed"
CAPACITY_MSG = (
    "0/3 nodes are available: 1 Insufficient nvidia.com/gpu, 1 node(s) didn't match Pod's node affinity/selector, "
    "1 node(s) had untolerated taint(s). no new claims to deallocate, preemption: 0/3 nodes are available: "
    "1 No preemption victims found for incoming pod, 2 Preemption is not helpful for scheduling."
)
PLACEMENT_MSG = (
    "0/3 nodes are available: 1 node(s) had untolerated taint(s), 2 node(s) didn't match Pod's node "
    "affinity/selector. no new claims to deallocate, preemption: 0/3 nodes are available: 3 Preemption is not "
    "helpful for scheduling."
)


def cond(kind, status, reason="", message=""):
    return {"type": kind, "status": status, "reason": reason, "message": message}


def workload(*conditions, name="wl", namespace="batch"):
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "ownerReferences": [{"kind": "Job", "name": "job"}],
        },
        "spec": {"queueName": "batch", "priorityClassRef": {"name": "batch-low"}},
        "status": {"conditions": list(conditions)},
    }


def pod(scheduled_message=None, workload_name="wl"):
    scheduled = (
        cond("PodScheduled", "False", "Unschedulable", scheduled_message)
        if scheduled_message
        else cond("PodScheduled", "True")
    )
    return {
        "metadata": {
            "name": "p",
            "namespace": "batch",
            "annotations": {"kueue.x-k8s.io/workload": workload_name},
        },
        "status": {"conditions": [scheduled]},
    }


ADMITTED = (cond("QuotaReserved", "True"), cond("Admitted", "True"))


@pytest.mark.parametrize(
    ("wl", "pods", "category", "reason_part"),
    [
        (
            workload(cond("QuotaReserved", "False", "WaitingForQuota", QUOTA_MSG)),
            [],
            "quota",
            "quota",
        ),
        (
            workload(
                cond(
                    "QuotaReserved",
                    "False",
                    "NoMatchingFlavor",
                    "flavor l4 doesn't match node affinity",
                )
            ),
            [],
            "placement",
            "flavor",
        ),
        # One node short of GPUs makes it capacity, though the other nodes never fit.
        (workload(*ADMITTED), [pod(CAPACITY_MSG)], "capacity", "nvidia.com/gpu"),
        (workload(*ADMITTED), [pod(PLACEMENT_MSG)], "placement", "selector"),
        (
            workload(cond("QuotaReserved", "False", "Inactive", "queue is stopped")),
            [],
            "other",
            "does not",
        ),
        (
            workload(*ADMITTED),
            [pod("0/3 nodes are available: 3 something new.")],
            "other",
            "does not",
        ),
        (
            workload(*ADMITTED),
            [
                pod(
                    "0/3 nodes are available: 2 node(s) didn't match Pod's node affinity/selector, 1 volume conflict."
                )
            ],
            "other",
            "does not",
        ),
    ],
    ids=[
        "quota",
        "no-flavor",
        "capacity",
        "node-placement",
        "unknown-kueue",
        "unknown-scheduler",
        "mixed-unknown",
    ],
)
def test_categories(wl, pods, category, reason_part):
    cause = classify(wl, pods)
    assert cause.category == category
    assert reason_part in cause.reason


def test_evidence_is_verbatim_and_keeps_preemption():
    preempted = "Preempted to accommodate a workload due to reclamation within the cohort"
    wl = workload(
        cond("QuotaReserved", "False", "WaitingForQuota", QUOTA_MSG),
        cond("Evicted", "True", "Preempted", preempted),
    )
    assert classify(wl, []).evidence == [QUOTA_MSG, preempted]


@pytest.mark.parametrize(
    ("conditions", "pods", "expected"),
    [
        ((cond("Finished", "True"),), [], "finished"),
        ((cond("Evicted", "True"), cond("QuotaReserved", "True")), [], "evicted"),
        (
            (cond("Evicted", "True"), cond("QuotaReserved", "False", "WaitingForQuota")),
            [],
            "pending",
        ),
        ((), [], "pending"),
        ((*ADMITTED, cond("PodsReady", "True")), [pod()], "running"),
        (ADMITTED, [pod()], "admitted"),
        (ADMITTED, [pod(CAPACITY_MSG)], "pending"),
    ],
    ids=["finished", "evicting", "requeued", "new", "running", "starting", "admitted-unplaceable"],
)
def test_states(conditions, pods, expected):
    assert state(workload(*conditions), pods) == expected


def test_build_links_pods_by_kueue_annotation_and_only_explains_pending():
    wls = [
        workload(*ADMITTED, name="a"),
        workload(cond("QuotaReserved", "False", "WaitingForQuota"), name="b"),
    ]
    pods = [pod(CAPACITY_MSG, workload_name="a"), pod(workload_name="unrelated")]
    a, b = build_workloads(wls, pods)
    assert (a.state, a.cause.category, a.owner, a.priority_class) == (
        "pending",
        "capacity",
        "Job/job",
        "batch-low",
    )
    assert (b.state, b.cause.category) == ("pending", "quota")
    running = build_workloads([workload(*ADMITTED, cond("PodsReady", "True"))], [pod()])[0]
    assert running.cause is None
