"""Recorded: the classifier and views on objects captured from real Kueue and scheduler runs.

Every `tests/fixtures/<level>/<date>-pending/` run is checked: kind (FAKE GPUs: shows Atlas reads real Kueue v0.21.2
objects correctly, not GPU behaviour) and, once recorded in a paid session, live (real GPUs on EKS).
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.config import Mode, Settings
from atlas.domain.workloads import build_workloads
from atlas.sources.replay import ReplaySource

pytestmark = pytest.mark.recorded

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "kind"
RUNS = sorted(FIXTURES.parent.glob("*/*-pending"))
PENDING = FIXTURES / "2026-12-21-pending"  # the kind run other tests here use
by_run = pytest.mark.parametrize("run", RUNS, ids=lambda p: f"{p.parent.name}/{p.name}")


def workloads_of(scenario: str, run: Path = PENDING):
    source = ReplaySource(run / scenario)
    return {w.owner: w for w in build_workloads(source.list("workloads"), source.list("pods"))}


@pytest.mark.parametrize(
    ("scenario", "owner", "category"),
    [
        ("quota", "Job/quota-3", "quota"),
        ("capacity", "Job/capacity-2", "capacity"),
        ("placement-node", "Job/placement-node-1", "placement"),
        ("placement-flavor", "Job/placement-flavor-1", "placement"),
    ],
)
@by_run
def test_each_recorded_scenario_gets_its_category(run, scenario, owner, category):
    cause = workloads_of(scenario, run)[owner].cause
    assert cause.category == category
    assert cause.evidence, "the verdict must carry the raw messages"


@pytest.mark.parametrize(
    ("scenario", "running"),
    [("quota", ["Job/quota-1", "Job/quota-2"]), ("capacity", ["Job/capacity-1"])],
)
@by_run
def test_the_others_in_each_scenario_are_running_with_no_cause(run, scenario, running):
    found = workloads_of(scenario, run)
    for owner in running:
        assert (found[owner].state, found[owner].cause) == ("running", None)


@by_run
def test_capacity_evidence_is_the_scheduler_message_verbatim(run):
    evidence = workloads_of("capacity", run)["Job/capacity-2"].cause.evidence
    assert evidence[0].startswith("0/") and "Insufficient nvidia.com/gpu" in evidence[0]


def test_preempted_then_requeued_is_quota_with_preemption_as_evidence():
    """2026-12-20 cohort-reclaim fixture (kubectl List files): batch lost its borrowed GPU to serving."""
    workloads = json.loads((FIXTURES / "2026-12-20-cohort-reclaim" / "workloads.json").read_text())[
        "items"
    ]
    found = {w.owner: w for w in build_workloads(workloads, [])}
    cause = found["Job/gpu-smoke-nzlr4"].cause
    assert cause.category == "quota"
    assert any("reclamation within the cohort" in e for e in cause.evidence)


def test_queues_endpoint_on_the_capacity_recording():
    """batch borrowed serving's idle GPU: 2 in use against a nominal 1."""
    source = ReplaySource(PENDING / "capacity")
    client = TestClient(create_app(Settings(mode=Mode.REPLAY), source))
    queues = {q["name"]: q for q in client.get("/api/queues").json()}
    batch = queues["batch"]
    assert (batch["nominal_gpus"]["value"], batch["gpus_in_use"]["value"]) == (1.0, 2.0)
    assert batch["cohort"] == "atlas"
    assert batch["borrowing_limit_gpus"] is None
    assert {batch["gpus_in_use"]["status"], batch["admitted"]["status"]} == {"ok"}
    captured = source.captured_at
    assert datetime.fromisoformat(batch["gpus_in_use"]["observed_at"]) == captured.astimezone(UTC)
