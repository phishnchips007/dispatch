"""Request and response shapes of the API. Live and replay return exactly these.

Every observed number is a `Measured`. Names (queue, priority class, model) stay plain strings.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from atlas.config import Mode
from atlas.domain.actions import Change
from atlas.domain.measured import Measured


class Meta(BaseModel):
    mode: Mode
    source_label: str  # "Live · <cluster>" or "Recorded <date> on <hardware>"
    captured_at: datetime | None  # replay only
    prometheus: Literal["reachable", "unreachable", "recorded"]
    actor: str | None  # who approves here; None: nobody can


class Gpu(BaseModel):
    """One GPU as DCGM reports it. A GPU DCGM does not report is not listed; its node's counts still are."""

    uuid: str
    model: str
    vram_total: Measured  # usable framebuffer: used + free, excluding what the driver reserves
    utilization: Measured
    memory_used: Measured
    temperature: Measured
    power: Measured
    pods: list[str]  # "<namespace>/<name>" of pods using this GPU


class Node(BaseModel):
    name: str
    pool: str | None
    instance_type: str | None
    ready: bool
    gpus_allocatable: Measured  # from Kubernetes, so shown even when DCGM is not
    gpus_requested: Measured  # by pods on this node that have not finished
    gpus: list[Gpu]


class Queue(BaseModel):
    name: str
    cohort: str | None
    nominal_gpus: Measured
    borrowing_limit_gpus: Measured | None  # None: the queue sets no limit (not missing data)
    gpus_in_use: Measured
    admitted: Measured
    pending: Measured


class PendingCause(BaseModel):
    category: Literal["quota", "capacity", "placement", "other"]
    reason: str
    evidence: list[str]  # raw Kueue and scheduler messages, verbatim


class Workload(BaseModel):
    name: str
    namespace: str
    owner: str  # "<Kind>/<name>", e.g. "Job/gpu-smoke"
    queue: str
    priority_class: str | None
    state: Literal["pending", "admitted", "running", "finished", "evicted"]
    cause: PendingCause | None  # set only when state is pending


class Proposal(BaseModel):
    """One change from the catalogue; nothing free-form."""

    model_config = ConfigDict(extra="forbid")
    change: Change
    recommendation_id: int | None = None


class Decision(BaseModel):
    digest: str  # of the action as it was shown to the engineer


class Serving(BaseModel):
    name: str
    namespace: str
    endpoint: str | None  # Service DNS name and port
    ready_replicas: Measured
    desired_replicas: Measured
    gpus: Measured
    ttft_p50: Measured
    ttft_p95: Measured
    inter_token_p50: Measured
    inter_token_p95: Measured
    generation_tokens_per_s: Measured
    requests_waiting: Measured
    kv_cache_usage: Measured


class Spread(BaseModel):
    """One figure across a configuration's completed repeats. cv: sample standard deviation / mean."""

    n: int
    mean: float
    min: float
    max: float
    cv: float | None  # None with fewer than two values


class BenchmarkRun(BaseModel):
    """One `vllm bench serve` run. Client figures come from its result.json, GPU figures from Prometheus."""

    id: str
    repeat: int
    completed: int | None  # requests; None when the run left no result
    failed: int | None
    window_seconds: int | None  # the measured window the GPU and client-CPU figures cover
    figures: dict[str, Measured]
    manifest: dict  # as written by scripts/run-benchmarks.py


class BenchmarkConfig(BaseModel):
    """Runs whose setups match exactly; only repeats of one configuration are pooled."""

    precision: str
    concurrency: int
    setup: dict[str, object]  # flattened manifest without the run fields
    runs: list[BenchmarkRun]
    spread: dict[str, Spread | None]
    flags: list[str]  # shown with the results, never used to drop them
