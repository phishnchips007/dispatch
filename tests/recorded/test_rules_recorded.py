"""Recorded: the rules on objects from real clusters.

Only the scenario bundles of 2026-12-23 hold the rules' range queries. Two of them were captured with GPUs idle, so R1
fires on them again; scenarios 1 and 4 were captured after the fix, so R4 and R2-out must not.
"""

import copy
import json
from datetime import datetime
from pathlib import Path

import pytest

from atlas.domain.benchmarks import build_benchmarks
from atlas.rules import engine
from atlas.sources.base import query_all
from atlas.sources.benchmarks import read_runs
from atlas.sources.replay import ReplaySource

pytestmark = pytest.mark.recorded

ROOT = Path(__file__).resolve().parents[2]
BUNDLES = sorted(
    p.parent
    for folder in ("evidence", "tests/fixtures")
    for p in (ROOT / folder).rglob("manifest.json")
    if (p.parent / "queries.json").exists()
)
BENCHMARKED = ROOT / "evidence/2026-12-22T010622Z-live-benchmarks/bundle"
RECLAIM = ROOT / "tests/fixtures/kind/2026-12-20-cohort-reclaim"


def snapshot(bundle):
    source = ReplaySource(bundle)
    return engine.Snapshot(
        {kind: source.list(kind) for kind in engine.KINDS},
        query_all(source, engine.QUERIES),
        build_benchmarks(read_runs(bundle / "benchmarks")),
        source.captured_at,
    )


FIRING = {
    "5-idle-gpu": {("R1", "job/forgotten-notebook")},
    "8-failed-scale-out": {("R1", "pod/gpu-blocker"), ("R1", "deployment/bench-bf16")},
}


@pytest.mark.parametrize("bundle", BUNDLES, ids=lambda p: str(p.relative_to(ROOT)))
def test_rules_fire_only_where_the_recording_shows_the_problem(bundle):
    firing = {(f.rule, f.target) for f in engine.evaluate(snapshot(bundle)) if f.status == "firing"}
    assert firing == FIRING.get(bundle.name, set())


@pytest.mark.parametrize(
    ("name", "tokens", "at"), [("bench-fp8", 199.2, 8), ("bench-bf16", 57.7, 4)]
)
def test_capacity_is_the_fastest_run_within_the_latency_target(name, tokens, at):
    """The figures are those of docs/BENCHMARKS.md; the next concurrency up misses the 1 s target."""
    s = snapshot(BENCHMARKED)
    [dep] = [d for d in s.objects["deployments"] if d["metadata"]["name"] == name]
    measured, evidence = engine.capacity(dep, s.benchmarks, ttft_target=1.0)
    assert round(measured, 1) == tokens
    assert evidence.value["concurrency"] == at


def test_a_real_reclaim_is_recognised():
    """This job was evicted once, which is below the threshold; only its count is raised for the second check."""
    load = {
        k: json.loads((RECLAIM / f"{k}.json").read_text())["items"] for k in ("workloads", "queues")
    }
    objects = dict.fromkeys(engine.KINDS, []) | {
        "workloads": load["workloads"],
        "clusterqueues": [q for q in load["queues"] if q["kind"] == "ClusterQueue"],
        "localqueues": [q for q in load["queues"] if q["kind"] == "LocalQueue"]
        or [
            {"metadata": {"name": n, "namespace": n}, "spec": {"clusterQueue": n}}
            for n in ("serving", "batch")
        ],
    }
    now = datetime.fromisoformat("2026-12-20T15:44:00Z")
    assert engine.evaluate(engine.Snapshot(objects, {}, [], now)) == []

    objects = copy.deepcopy(objects)
    for w in objects["workloads"]:
        for e in w["status"].get("schedulingStats", {}).get("evictions", []):
            e["count"] = 2
    [found] = engine.evaluate(engine.Snapshot(objects, {}, [], now))
    assert (found.rule, found.target) == ("R4", "clusterqueue/batch")
    assert found.change is None  # serving is using its GPU at that moment
