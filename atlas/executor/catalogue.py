"""What each catalogued action reads, writes and checks on the cluster (ADR-0008).

Every action sets a few named values, each in one place on one object: a `Slot`. Reading, writing and undoing are the
same code for all three actions; only the slots, the preconditions and the verification differ.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx2 as httpx

from atlas.domain.actions import (
    Action,
    Change,
    Observed,
    ScaleServing,
    SetQueueGpuQuota,
    SetWorkloadPriority,
)

KUEUE = "/apis/kueue.x-k8s.io/v1beta2"
PRIORITY_LABEL = "kueue.x-k8s.io/priority-class"
GPU = "nvidia.com/gpu"

# How long each action has to show it worked, from when it was claimed.
WINDOWS = {
    "scale_serving": timedelta(minutes=20),  # the 8B server took ~11 min to start
    "set_queue_gpu_quota": timedelta(minutes=5),
    "set_workload_priority": timedelta(minutes=2),
}
RETRY_S = 5
WRITE_ATTEMPTS = 60  # about 5 minutes of an unreachable API


class ClusterError(Exception):
    """The cluster refused, or someone else changed the target. The message is shown to the engineer."""


class Unreachable(ClusterError):
    """No usable answer: worth asking again."""


@dataclass(frozen=True)
class Slot:
    object: str
    path: str  # what to PATCH
    pointer: str  # JSON pointer to the value
    value: int | str | None
    encode: Callable[[int | str], int | str]
    identity: str  # changes when the object is replaced or its spec is edited
    resource_version: str


def request(kube: httpx.Client, method: str, path: str, body: list | None = None) -> dict:
    headers = {"Content-Type": "application/json-patch+json"} if body else None
    try:
        response = kube.request(method, path, json=body, headers=headers)
    except httpx.TransportError as e:  # the full text would name the cluster's endpoint
        raise Unreachable(f"Kubernetes API unreachable ({type(e).__name__})") from None
    if response.status_code >= 500 or response.status_code in (409, 429):
        raise Unreachable(f"Kubernetes API returned {response.status_code}")
    if response.status_code == 401:
        raise ClusterError("token expired or invalid: run deploy/connect.sh")
    if response.status_code != 200:
        raise ClusterError(response.json().get("message", f"returned {response.status_code}"))
    return response.json()


def slots(kube: httpx.Client, change: Change) -> dict[str, Slot]:
    match change:
        case ScaleServing():
            path = f"/apis/apps/v1/namespaces/serving/deployments/{change.deployment}"
            obj = request(kube, "GET", path)
            return {
                "replicas": _slot(
                    obj, change.target, f"{path}/scale", "/spec/replicas", obj["spec"]["replicas"]
                )
            }
        case SetQueueGpuQuota():
            return {name: _quota_slot(kube, name) for name in ("serving", "batch")}
        case SetWorkloadPriority():
            path = f"/apis/batch/v1/namespaces/batch/jobs/{change.job}"
            obj = request(kube, "GET", path)
            pointer = f"/metadata/labels/{PRIORITY_LABEL.replace('/', '~1')}"
            value = obj["metadata"].get("labels", {}).get(PRIORITY_LABEL)
            # Kueue suspends and resumes Jobs, which edits their spec: only the uid identifies one.
            return {
                "priority_class": _slot(obj, change.target, path, pointer, value, spec_edits=False)
            }


def _quota_slot(kube: httpx.Client, queue: str) -> Slot:
    path = f"{KUEUE}/clusterqueues/{queue}"
    obj = request(kube, "GET", path)
    found = [
        (f"/spec/resourceGroups/{g}/flavors/{f}/resources/{r}/nominalQuota", res["nominalQuota"])
        for g, group in enumerate(obj["spec"]["resourceGroups"])
        for f, flavor in enumerate(group["flavors"])
        for r, res in enumerate(flavor["resources"])
        if res["name"] == GPU
    ]
    if len(found) != 1:
        raise ClusterError(f"ClusterQueue {queue} has {len(found)} GPU quotas, expected one")
    pointer, quota = found[0]
    return _slot(obj, f"clusterqueue/{queue}", path, pointer, int(quota), encode=str)


def _slot(obj, name, path, pointer, value, encode=lambda v: v, spec_edits=True) -> Slot:
    meta = obj["metadata"]
    identity = f"{meta['uid']}/{meta['generation']}" if spec_edits else meta["uid"]
    return Slot(name, path, pointer, value, encode, identity, meta["resourceVersion"])


def observe(kube: httpx.Client, change: Change) -> Observed:
    found = slots(kube, change)
    return Observed(
        before={name: s.value for name, s in found.items()},
        versions={s.object: s.identity for s in found.values()},
    )


def after(change: Change) -> dict[str, int | str]:
    return change.model_dump(exclude={"kind", "deployment", "job"})


def precondition_problem(
    kube: httpx.Client, change: Change, approved_against: Observed
) -> str | None:
    """Why the action must not run now, or None."""
    now = observe(kube, change)
    if now != approved_against:
        return f"the target changed since the action was proposed: {approved_against.before} then, {now.before} now"
    if after(change) == now.before:
        return "nothing to change"
    match change:
        case ScaleServing():
            return _scale_problem(kube, change)
        case SetQueueGpuQuota():
            return _quota_problem(kube, change, now.before)
        case SetWorkloadPriority():
            if now.before["priority_class"] is None:
                return "the Job has no priority class, and Kueue would refuse to remove one again"
    return None


def _scale_problem(kube: httpx.Client, change: ScaleServing) -> str | None:
    deployment = request(
        kube, "GET", f"/apis/apps/v1/namespaces/serving/deployments/{change.deployment}"
    )
    containers = deployment["spec"]["template"]["spec"]["containers"]
    per_replica = sum(int(c["resources"].get("limits", {}).get(GPU, 0)) for c in containers)
    total = sum(_quota_slot(kube, name).value for name in ("serving", "batch"))
    needed = change.replicas * per_replica
    return f"{needed} GPUs needed, the queues hold {total}" if needed > total else None


def _quota_problem(kube: httpx.Client, change: SetQueueGpuQuota, before: dict) -> str | None:
    if change.serving + change.batch != before["serving"] + before["batch"]:
        return "the two quotas must add up to the same total as before"
    for name, quota in after(change).items():
        in_use = _gpus_reserved(request(kube, "GET", f"{KUEUE}/clusterqueues/{name}"))
        if quota < before[name] and in_use > quota:
            return f"{name} is using {in_use} GPUs: a quota of {quota} would let its workloads be evicted"
    return None


def write(
    kube: httpx.Client,
    change: Change,
    old: dict,
    new: dict,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Set every value to `new`, provided it is still `old`. Lowering comes first, so quotas never exceed the GPUs.

    Never a blind retry: each attempt reads first, and the patch names the version just read, so another writer in
    between makes it fail and be read again.
    """
    for name in sorted(new, key=lambda n: _rises(old[n], new[n])):
        for attempt in range(WRITE_ATTEMPTS):
            if attempt:
                sleep(RETRY_S)
            try:
                slot = slots(kube, change)[name]
                if slot.value == new[name]:
                    break
                if slot.value != old[name]:
                    raise ClusterError(
                        f"{slot.object} was changed by someone else: {name} is {slot.value}, expected {old[name]}"
                    )
                version = {"path": "/metadata/resourceVersion", "value": slot.resource_version}
                value = {"path": slot.pointer, "value": slot.encode(new[name])}
                request(
                    kube, "PATCH", slot.path, [{"op": "replace", **version}, {"op": "add", **value}]
                )
                break
            except Unreachable as e:
                problem = e
        else:
            raise problem


def _rises(old: int | str | None, new: int | str) -> bool:
    return isinstance(old, int) and new > old


def verify(kube: httpx.Client, action: Action) -> tuple[bool, str]:
    """(worked, what was seen). Raises ClusterError when it can no longer work."""
    change = action.change
    current = {name: s.value for name, s in slots(kube, change).items()}
    if current != after(change):
        raise ClusterError(f"the change is not in place: {current}")
    match change:
        case ScaleServing():
            path = f"/apis/apps/v1/namespaces/serving/deployments/{change.deployment}"
            available = request(kube, "GET", path)["status"].get("availableReplicas", 0)
            return available == change.replicas, f"{available} of {change.replicas} available"
        case SetQueueGpuQuota():
            return _verify_quota(kube, change, action)
        case SetWorkloadPriority():
            return _verify_priority(kube, change)


def _verify_quota(kube: httpx.Client, change: SetQueueGpuQuota, action: Action) -> tuple[bool, str]:
    since = action.started_at.replace(microsecond=0)  # Kubernetes times are whole seconds
    for workload in request(kube, "GET", f"{KUEUE}/workloads")["items"]:
        for c in workload.get("status", {}).get("conditions", []):
            if c["type"] == "Evicted" and c["status"] == "True" and _time(c) >= since:
                raise ClusterError(f"{workload['metadata']['name']} was evicted: {c['message']}")
    receiver = "serving" if change.serving > action.observed.before["serving"] else "batch"
    queue = request(kube, "GET", f"{KUEUE}/clusterqueues/{receiver}")
    reserved, quota = _gpus_reserved(queue), after(change)[receiver]
    pending = queue["status"].get("pendingWorkloads", 0)
    seen = f"{receiver} uses {reserved} of {quota} GPUs, {pending} workloads pending"
    return reserved >= quota or pending == 0, seen


def _verify_priority(kube: httpx.Client, change: SetWorkloadPriority) -> tuple[bool, str]:
    job = request(kube, "GET", f"/apis/batch/v1/namespaces/batch/jobs/{change.job}")
    value = request(kube, "GET", f"{KUEUE}/workloadpriorityclasses/{change.priority_class}")[
        "value"
    ]
    for workload in request(kube, "GET", f"{KUEUE}/namespaces/batch/workloads")["items"]:
        owners = workload["metadata"].get("ownerReferences", [])
        if any(o["uid"] == job["metadata"]["uid"] for o in owners):
            priority = workload["spec"].get("priority")
            return priority == value, f"workload priority {priority}, class value {value}"
    return False, "Kueue has no workload for this Job"


def _gpus_reserved(queue: dict) -> int:
    return sum(
        int(resource["total"])
        for flavor in queue.get("status", {}).get("flavorsReservation", [])
        for resource in flavor["resources"]
        if resource["name"] == GPU
    )


def _time(condition: dict) -> datetime:
    return datetime.fromisoformat(condition["lastTransitionTime"])
