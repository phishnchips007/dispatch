"""Mocked: each rule fires, stays quiet, and says when it cannot tell. The query results
are invented; tests/kind/test_rules_kind.py runs the same PromQL through Prometheus."""

from datetime import UTC, datetime, timedelta

import pytest

from atlas.domain.actions import ScaleServing, SetQueueGpuQuota
from atlas.domain.pods import GPU
from atlas.domain.schemas import BenchmarkConfig, Spread
from atlas.rules import engine

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
ARGS = ["Qwen/Qwen3-8B-FP8", "--max-model-len=4096"]
APP = {"namespace": "serving", "app_kubernetes_io_name": "llm"}


def ago(minutes):
    return (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def pod(name="llm-1", namespace="serving", ready_for=30, owner=None, **status):
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {"app.kubernetes.io/name": "llm"} if namespace == "serving" else {},
            "ownerReferences": [owner] if owner else [],
        },
        "spec": {
            "nodeName": "gpu-1",
            "containers": [{"resources": {"requests": {GPU: "1"}}}],
        },
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True", "lastTransitionTime": ago(ready_for)}],
            **status,
        },
    }  # fmt: skip


def deployment(replicas=1, available=None, args=ARGS):
    labels = {"app.kubernetes.io/name": "llm"}
    container = {"image": "vllm:1", "args": args, "resources": {"requests": {GPU: "1"}}}
    return {
        "metadata": {
            "name": "llm",
            "namespace": "serving",
            "labels": {"kueue.x-k8s.io/queue-name": "serving"},
        },
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": labels},
            "template": {"metadata": {"labels": labels}, "spec": {"containers": [container]}},
        },
        "status": {"availableReplicas": replicas if available is None else available},
    }


def queue(name, nominal, reserved):
    gpu = {"name": GPU}
    return {
        "metadata": {"name": name},
        "spec": {
            "resourceGroups": [{"flavors": [{"resources": [gpu | {"nominalQuota": str(nominal)}]}]}]
        },
        "status": {"flavorsReservation": [{"resources": [gpu | {"total": str(reserved)}]}]},
    }


def benchmark(concurrency, tokens, ttft, args=ARGS):
    def spread(mean):
        return Spread(n=3, mean=mean, min=mean, max=mean, cv=0)

    setup = {"model.name": args[0], "software.image": "vllm:1"}
    setup |= {f"model.server_args.{a.split('=')[0]}": a.split("=")[1] for a in args[1:]}
    return BenchmarkConfig(
        precision="fp8",
        concurrency=concurrency,
        setup=setup,
        runs=[],
        spread={"output_tokens_per_s": spread(tokens), "ttft_p95": spread(ttft)},
        flags=[],
    )


BENCHMARKS = [benchmark(4, 110, 0.2), benchmark(8, 200, 0.3), benchmark(16, 300, 2.7)]


def app(value, **labels):
    return [{"metric": APP | labels, "value": [0, str(value)]}]


def run(rule, results=None, benchmarks=BENCHMARKS, serving=(1, 1), batch=(1, 0), **objects):
    everything = {
        "pods": [],
        "deployments": [],
        "workloads": [],
        "localqueues": [
            {"metadata": {"name": n, "namespace": n}, "spec": {"clusterQueue": n}}
            for n in ("serving", "batch")
        ],
        "clusterqueues": [queue("serving", *serving), queue("batch", *batch)],
    } | objects
    snapshot = engine.Snapshot(everything, results or {}, benchmarks, NOW)
    return [f for f in engine.evaluate(snapshot) if f.rule == rule]


def one(findings, status="firing"):
    assert [f.status for f in findings] == [status], findings
    return findings[0]


# R1


def dcgm(peak, samples=40, name="llm-1", namespace="serving"):
    metric = {"namespace": namespace, "pod": name, "UUID": "GPU-1"}
    return {
        engine.IDLE_PEAK: [{"metric": metric, "value": [0, str(peak)]}],
        engine.IDLE_SAMPLES: [{"metric": metric, "value": [0, str(samples)]}],
    }


def test_idle_server_is_offered_one_replica_fewer():
    f = one(run("R1", dcgm(0.01), pods=[pod()], deployments=[deployment()]))
    assert f.target == "deployment/llm"
    assert f.change == ScaleServing(deployment="llm", replicas=0)
    assert "only replica" in f.risks[0]
    assert f.thresholds == engine.THRESHOLDS["R1"]
    assert f.evidence[0].source == {"prometheus": engine.IDLE_PEAK}
    assert "$0.8048" in f.benefit


def test_idle_job_has_no_action_but_names_its_queue():
    owner = {"kind": "Job", "name": "sleeper"}
    workload = {
        "metadata": {"name": "w", "namespace": "batch", "ownerReferences": [owner]},
        "spec": {"queueName": "batch"},
        "status": {},
    }
    f = one(
        run(
            "R1",
            dcgm(0, name="j", namespace="batch"),
            pods=[pod("j", "batch", owner=owner)],
            workloads=[workload],
        )
    )
    assert (f.target, f.change) == ("job/sleeper", None)
    assert "queue batch" in f.advice


@pytest.mark.parametrize(
    ("peak", "ready_for"), [(0.05, 30), (1, 30), (0, 9)], ids=["at-limit", "busy", "just-started"]
)
def test_busy_or_starting_gpu_is_not_idle(peak, ready_for):
    assert run("R1", dcgm(peak), pods=[pod(ready_for=ready_for)], deployments=[deployment()]) == []


@pytest.mark.parametrize("results", [{}, dcgm(0, samples=35)], ids=["no-dcgm", "gap"])
def test_idle_needs_the_whole_window(results):
    f = one(run("R1", results, pods=[pod()], deployments=[deployment()]), "unknown")
    assert "DCGM" in f.problem


# R2


def load(waiting=3, ttft=2.5, samples=20):
    results = {engine.WAITING_MIN: app(waiting), engine.WAITING_SAMPLES: app(samples)}
    return results | ({engine.TTFT_MIN: app(ttft)} if ttft is not None else {})


def test_overload_with_a_free_gpu_offers_one_more_replica():
    f = one(run("R2-out", load(), deployments=[deployment()]))
    assert f.change == ScaleServing(deployment="llm", replicas=2)
    # 200, not 300: the 300 tokens/s run missed the TTFT target.
    assert "from 200 to 400 output tokens/s" in f.benefit


def test_overload_counts_a_gpu_serving_can_reclaim():
    """batch borrows serving's second GPU: nothing is free, but Kueue gives it back."""
    f = one(run("R2-out", load(), deployments=[deployment()], serving=(2, 1), batch=(0, 1)))
    assert f.change is not None


def test_overload_without_a_gpu_still_shows_but_offers_nothing():
    f = one(run("R2-out", load(), deployments=[deployment()], batch=(1, 1)))
    assert (f.change, f.benefit) == (None, None)
    assert "No GPU is free" in f.advice


def test_overload_without_a_benchmark_claims_no_gain():
    f = one(run("R2-out", load(), benchmarks=[], deployments=[deployment()]))
    assert "not known" in f.benefit


@pytest.mark.parametrize(
    "results",
    [load(waiting=0), load(waiting=0, ttft=None), load(ttft=1.0), load(ttft="NaN")],
    ids=["no-queue", "no-traffic", "at-target", "nan"],
)
def test_no_overload(results):
    assert run("R2-out", results, deployments=[deployment()]) == []


def test_latency_beyond_the_histogram_counts_as_slow():
    one(run("R2-out", load(ttft="+Inf"), deployments=[deployment()]))


@pytest.mark.parametrize(
    ("results", "dep"),
    [
        ({}, deployment()),
        (load(samples=17), deployment()),
        (load(ttft=None), deployment()),
        (load(), deployment(2, available=1)),
    ],
    ids=["no-metrics", "gap", "no-ttft", "replica-starting"],
)
def test_overload_cannot_be_judged(results, dep):
    one(run("R2-out", results, deployments=[dep]), "unknown")


def tokens(rate, samples=60):
    return {engine.TOKENS_PEAK: app(rate), engine.TOKENS_SAMPLES: app(samples)}


def test_underused_replicas_are_offered_one_fewer():
    f = one(run("R2-in", tokens(119), deployments=[deployment(2)]))
    assert f.change == ScaleServing(deployment="llm", replicas=1)
    assert "30%" in f.problem


@pytest.mark.parametrize(("rate", "replicas"), [(120, 2), (0, 1)], ids=["at-limit", "one-replica"])
def test_replicas_are_kept(rate, replicas):
    assert run("R2-in", tokens(rate), deployments=[deployment(replicas)]) == []


@pytest.mark.parametrize(
    "case",
    [
        {"results": {}},
        {"results": tokens(0, samples=50)},
        {"results": tokens(0), "benchmarks": []},
        # Same model, other server arguments: not the setup that was measured.
        {"results": tokens(0), "benchmarks": [benchmark(8, 200, 0.3, [ARGS[0], "--x=1"])]},
    ],
    ids=["no-metrics", "gap", "no-benchmark", "other-arguments"],
)
def test_underuse_cannot_be_judged(case):
    one(run("R2-in", deployments=[deployment(2)], **case), "unknown")


# R3


def crashed(message, restarts=3, code=1):
    ended = {"exitCode": code} | ({"message": message} if message else {})
    status = {"ready": False, "restartCount": restarts, "lastState": {"terminated": ended}}
    return pod(conditions=[], containerStatuses=[status])


def quiet_cache():
    return {engine.KV_MIN: app(0.1), engine.KV_SAMPLES: app(20), engine.PREEMPTIONS: app(0)}


@pytest.mark.parametrize(
    ("message", "advice"),
    [
        (
            "KV cache is needed, larger than available. the estimated maximum model length is 18944.",
            "--max-model-len to 18944",
        ),
        ("torch.OutOfMemoryError: CUDA out of memory. Tried to allocate", "gives no safe value"),
    ],
)
def test_crash_for_memory(message, advice):
    f = one(run("R3", quiet_cache(), pods=[crashed(message)], deployments=[deployment()]))
    assert advice in f.advice
    assert f.change is None
    assert f.evidence[0].value == message


@pytest.mark.parametrize(
    "p",
    [crashed("bad flag"), crashed("CUDA out of memory", restarts=1), crashed("KV cache", code=0)],
    ids=["other-crash", "one-restart", "clean-exit"],
)
def test_other_crashes_are_not_memory(p):
    assert run("R3", quiet_cache(), pods=[p], deployments=[deployment()]) == []


def test_crash_without_a_message_says_how_to_get_one():
    f = one(run("R3", quiet_cache(), pods=[crashed(None)], deployments=[deployment()]), "unknown")
    assert "FallbackToLogsOnError" in f.problem


def full_cache(usage=0.97, preempted=4, capacity=True):
    results = {engine.KV_MIN: app(usage), engine.KV_SAMPLES: app(20)}
    results |= {engine.PREEMPTIONS: app(preempted), engine.RUNNING_PEAK: app(8)}
    if capacity:
        results[engine.KV_CAPACITY] = app(1, kv_cache_size_tokens="18944")
    return results


def test_full_cache_gives_the_length_its_capacity_allows():
    f = one(run("R3", full_cache(), deployments=[deployment()]))
    assert "--max-model-len to 2368 or less" in f.advice


def test_full_cache_without_its_size_gives_no_number():
    f = one(run("R3", full_cache(capacity=False), deployments=[deployment()]))
    assert "no safe value" in f.advice


@pytest.mark.parametrize(("usage", "preempted"), [(0.95, 4), (0.99, 0)])
def test_cache_is_not_short(usage, preempted):
    assert run("R3", full_cache(usage, preempted), deployments=[deployment()]) == []


def test_cache_cannot_be_judged_without_metrics():
    one(run("R3", {}, deployments=[deployment()]), "unknown")


# R4

RECLAIM = "Preempted to accommodate a workload due to reclamation within the cohort; preemptor path"


def evicted(times=2, minutes=5, message=RECLAIM, **extra):
    last = {
        "type": "Preempted",
        "status": "False",
        "message": message,
        "lastTransitionTime": ago(minutes),
    }
    return {
        "metadata": {
            "name": "w",
            "namespace": "batch",
            "ownerReferences": [{"kind": "Job", "name": "train"}],
        },
        "spec": {"queueName": "batch"},
        "status": {
            "conditions": [last, *extra.get("conditions", [])],
            "schedulingStats": {"evictions": [{"reason": "Preempted", "count": times}]},
        },
    }


def test_repeated_reclaims_offer_the_quota():
    f = one(run("R4", workloads=[evicted()], serving=(1, 0), batch=(1, 2)))
    assert f.target == "clusterqueue/batch"
    assert f.change == SetQueueGpuQuota(serving=0, batch=2)
    assert "train (2 times)" in f.problem
    assert "serving has to wait" in f.risks[0]


def test_reclaims_show_but_offer_nothing_while_the_owner_uses_its_gpu():
    f = one(run("R4", workloads=[evicted()], serving=(1, 1), batch=(1, 1)))
    assert f.change is None
    assert "serving is using" in f.advice


@pytest.mark.parametrize(
    "case",
    [
        {"workloads": [evicted(times=1)]},
        {"workloads": [evicted(minutes=61)]},
        {"workloads": [evicted(message="Preempted due to prioritization in the ClusterQueue")]},
        {"workloads": [evicted(conditions=[{"type": "Finished", "status": "True"}])]},
        {"workloads": [evicted()], "serving": (0, 0), "batch": (2, 2)},
    ],
    ids=["once", "long-ago", "own-queue-priority", "finished", "quota-already-moved"],
)
def test_no_repeated_reclaims(case):
    assert run("R4", **case) == []


def test_reclaims_cannot_be_judged_without_the_queues():
    one(run("R4", workloads=[evicted()], clusterqueues=[]), "unknown")
