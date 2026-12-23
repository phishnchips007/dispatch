"""Kueue Workloads, their state, and why a pending one is waiting.

The verdict comes with the raw Kueue and scheduler messages as evidence, so an engineer can check it.
The scheduler's message is read from the pod's PodScheduled condition, not from Events: it is the same
text, it does not expire after an hour, and it cannot belong to a deleted pod of the same name
(both seen on kind, 2026-12-21).
"""

import re

from atlas.domain.schemas import PendingCause, Workload

WORKLOAD_ANNOTATION = "kueue.x-k8s.io/workload"  # set by Kueue on every pod it manages


def condition(obj: dict, kind: str) -> dict | None:
    return next((c for c in obj.get("status", {}).get("conditions", []) if c["type"] == kind), None)


def is_true(obj: dict, kind: str) -> bool:
    c = condition(obj, kind)
    return c is not None and c["status"] == "True"


def unschedulable_messages(pods: list[dict]) -> list[str]:
    messages = []
    for pod in pods:
        c = condition(pod, "PodScheduled")
        if c and c["status"] == "False" and c.get("reason") == "Unschedulable":
            messages.append(c["message"])
    return messages


def state(workload: dict, pods: list[dict]) -> str:
    """`pending` covers both waiting for Kueue and admitted-but-unplaceable: either way nothing runs."""
    if is_true(workload, "Finished"):
        return "finished"
    if is_true(workload, "Evicted") and is_true(workload, "QuotaReserved"):
        return "evicted"  # being torn down, still holding quota
    if not is_true(workload, "Admitted") or unschedulable_messages(pods):
        return "pending"
    return "running" if is_true(workload, "PodsReady") else "admitted"


# One clause per group of nodes in "0/3 nodes are available: 1 Insufficient nvidia.com/gpu, 2 node(s) ...".
INSUFFICIENT = re.compile(r"^\d+ Insufficient (\S+)$")
NOT_ELIGIBLE = re.compile(
    r"^\d+ node\(s\) (had untolerated taint|didn't match Pod's node affinity/selector)"
)


def node_clauses(message: str) -> list[str]:
    head = message.split(". ", 1)[0]  # the rest is the preemption summary
    return [c.strip() for c in head.split(": ", 1)[-1].split(",")]


# Kueue's QuotaReserved=False reasons that Atlas recognises (recorded on kind, 2026-12-21).
KUEUE_VERDICTS = {
    "WaitingForQuota": ("quota", "Not enough unused quota in the queue or its cohort"),
    "NoMatchingFlavor": (
        "placement",
        "No resource flavor matches the pod's node selector or affinity",
    ),
}


def classify(workload: dict, pods: list[dict]) -> PendingCause:
    """First match wins. Anything unrecognised is `other`, never a guess."""
    quota = condition(workload, "QuotaReserved")
    waiting = quota if quota and quota["status"] == "False" else None
    preemption = [
        c
        for k in ("Evicted", "Preempted")
        if (c := condition(workload, k)) and c["status"] == "True"
    ]
    unschedulable = unschedulable_messages(pods)
    evidence = [c["message"] for c in [waiting, *preemption] if c] + unschedulable

    clauses = [c for m in unschedulable for c in node_clauses(m)]
    short = sorted({m.group(1) for c in clauses if (m := INSUFFICIENT.match(c))})
    admitted = is_true(workload, "Admitted")

    category, reason = "other", "Pending for a reason Atlas does not classify"
    if waiting and waiting.get("reason") in KUEUE_VERDICTS:
        category, reason = KUEUE_VERDICTS[waiting["reason"]]
    elif admitted and short:
        category, reason = (
            "capacity",
            f"Admitted by Kueue, but no eligible node has a free {', '.join(short)}",
        )
    elif admitted and clauses and all(NOT_ELIGIBLE.match(c) for c in clauses):
        category, reason = (
            "placement",
            "Admitted by Kueue, but no node matches the pod's selector, affinity or tolerations",
        )
    return PendingCause(category=category, reason=reason, evidence=evidence)


def build_workloads(workloads: list[dict], pods: list[dict]) -> list[Workload]:
    by_workload: dict[tuple[str, str], list[dict]] = {}
    for pod in pods:
        name = pod["metadata"].get("annotations", {}).get(WORKLOAD_ANNOTATION)
        if name:
            by_workload.setdefault((pod["metadata"]["namespace"], name), []).append(pod)

    result = []
    for wl in workloads:
        meta, spec = wl["metadata"], wl["spec"]
        own = by_workload.get((meta["namespace"], meta["name"]), [])
        owner = (meta.get("ownerReferences") or [{"kind": "?", "name": "?"}])[0]
        current = state(wl, own)
        result.append(
            Workload(
                name=meta["name"],
                namespace=meta["namespace"],
                owner=f"{owner['kind']}/{owner['name']}",
                queue=spec.get("queueName", ""),
                priority_class=(spec.get("priorityClassRef") or {}).get("name"),
                state=current,
                cause=classify(wl, own) if current == "pending" else None,
            )
        )
    return result
