"""The action catalogue and its state machine (ADR-0008). Pure: no I/O.

An action is one of three typed changes. Its digest covers the change and the state it was proposed against, so an
approval names exactly what the engineer saw.
"""

import hashlib
import json
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

APPROVAL_TTL = timedelta(minutes=15)

# A Kubernetes object name.
Name = Annotated[str, Field(pattern=r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")]
# The upper bound (GPUs in the flavor) needs the cluster, so the executor checks it.
Count = Annotated[int, Field(ge=0, strict=True)]


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ScaleServing(Params):
    kind: Literal["scale_serving"] = "scale_serving"
    deployment: Name
    replicas: Count

    @property
    def target(self) -> str:
        return f"deployment/{self.deployment}"


class SetQueueGpuQuota(Params):
    """Both queues' nominal GPU quota: they share one cohort, so moving a GPU changes the two together."""

    kind: Literal["set_queue_gpu_quota"] = "set_queue_gpu_quota"
    serving: Count
    batch: Count

    @property
    def target(self) -> str:
        return "clusterqueues"


class SetWorkloadPriority(Params):
    kind: Literal["set_workload_priority"] = "set_workload_priority"
    job: Name
    priority_class: Literal["serving-high", "batch-low"]

    @property
    def target(self) -> str:
        return f"job/{self.job}"


Change = Annotated[
    ScaleServing | SetQueueGpuQuota | SetWorkloadPriority, Field(discriminator="kind")
]


class State(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    VERIFIED = "verified"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"
    REJECTED = "rejected"
    EXPIRED = "expired"


TRANSITIONS: dict[State, set[State]] = {
    State.PROPOSED: {State.APPROVED, State.REJECTED, State.EXPIRED},
    State.APPROVED: {State.EXECUTING, State.REJECTED, State.EXPIRED},
    State.EXECUTING: {State.VERIFYING, State.FAILED},
    State.VERIFYING: {State.VERIFIED, State.ROLLED_BACK, State.FAILED},
}  # every other state is final


class Observed(BaseModel):
    """The target as read when the action was proposed: what a rollback restores, and what must not have changed."""

    before: dict[str, int | str | None]
    # Object -> uid, with the spec generation where only people edit the spec.
    versions: dict[str, str]


class Action(BaseModel):
    id: int
    state: State
    change: Change
    observed: Observed
    digest: str
    proposed_by: str  # engineer name or "rule:<id>"
    proposed_at: datetime
    approved_by: str | None
    approved_at: datetime | None
    started_at: datetime | None  # claimed by the executor; the verification window runs from here
    recommendation_id: int | None


class Activity(BaseModel):
    id: int
    at: datetime
    actor: str  # engineer name, "rule:<id>" or "executor"
    event: str
    subject: str
    action_id: int | None
    detail: str | None


def digest(change: Change, observed: Observed) -> str:
    content = {"change": change.model_dump(), "observed": observed.model_dump()}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def is_engineer(actor: str) -> bool:
    return bool(actor.strip()) and actor != "executor" and not actor.startswith("rule:")
