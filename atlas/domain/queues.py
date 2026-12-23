"""Kueue ClusterQueues: GPU quota and what is using it.

Kueue's own numbers, as reported. A field Kueue has not filled in is `missing`, never 0.
"""

from datetime import datetime

from atlas.domain.measured import Measured, kubernetes, measure
from atlas.domain.pods import GPU
from atlas.domain.schemas import Queue


def gpu_sum(flavors: list[dict], field: str) -> float | None:
    """Sum one field of the GPU resource across flavors; None if no flavor sets it."""
    values = [
        float(r[field]) for f in flavors for r in f["resources"] if r["name"] == GPU and field in r
    ]
    return sum(values) if values else None


def gpus(name: str, flavors: list[dict], path: str, field: str, now: datetime) -> Measured:
    """Total GPUs in one field across flavors, with the ClusterQueue field it came from."""
    return measure(
        gpu_sum(flavors, field),
        "gpus",
        kubernetes(f"ClusterQueue/{name}", f"{path}.{field}"),
        now,
        now,
    )


def count(name: str, status: dict, field: str, now: datetime) -> Measured:
    return measure(
        status.get(field),
        "workloads",
        kubernetes(f"ClusterQueue/{name}", f"status.{field}"),
        now,
        now,
    )


def build_queue(cq: dict, now: datetime) -> Queue:
    name, spec, status = cq["metadata"]["name"], cq["spec"], cq.get("status", {})
    quota = [f for group in spec.get("resourceGroups", []) for f in group["flavors"]]
    quota_path = "spec.resourceGroups.flavors"
    has_limit = gpu_sum(quota, "borrowingLimit") is not None
    return Queue(
        name=name,
        cohort=spec.get("cohortName"),
        nominal_gpus=gpus(name, quota, quota_path, "nominalQuota", now),
        borrowing_limit_gpus=gpus(name, quota, quota_path, "borrowingLimit", now)
        if has_limit
        else None,
        gpus_in_use=gpus(name, status.get("flavorsUsage", []), "status.flavorsUsage", "total", now),
        admitted=count(name, status, "admittedWorkloads", now),
        pending=count(name, status, "pendingWorkloads", now),
    )


def build_queues(cluster_queues: list[dict], now: datetime) -> list[Queue]:
    return [build_queue(cq, now) for cq in cluster_queues]
