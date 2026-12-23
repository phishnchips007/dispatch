"""The four optimization rules (ADR-0009). Pure: the caller reads, the rules conclude.

A sustained condition is a PromQL range, not state kept here. Missing data never fires a rule: it returns an `unknown`
finding that names what is missing.
"""

import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from atlas.domain.actions import ScaleServing, SetQueueGpuQuota
from atlas.domain.benchmarks import PRICE_PER_HOUR
from atlas.domain.fleet import dcgm
from atlas.domain.measured import kubernetes, prometheus, sample_value
from atlas.domain.pods import GPU, gpu_requests, holds_resources
from atlas.domain.queues import gpu_sum
from atlas.domain.recommendations import Evidence, Finding
from atlas.domain.schemas import BenchmarkConfig
from atlas.domain.serving import BY, JOB, METRICS, NAME_LABEL, NAMESPACE, by_app, matches
from atlas.domain.workloads import condition, is_true

THRESHOLDS = tomllib.loads(Path(__file__).with_name("thresholds.toml").read_text())
KINDS = ("pods", "deployments", "workloads", "localqueues", "clusterqueues")

SAMPLES_PER_MINUTE = 4  # Prometheus scrapes every 15 s
MIN_COVERAGE = (
    0.9  # of a window's samples; fewer means a new series or a gap, so the window proves nothing
)


def window(rule: str) -> timedelta:
    return timedelta(minutes=THRESHOLDS[rule]["window_minutes"])


def over(function: str, expression: str, rule: str) -> str:
    return f"{function}_over_time(({expression})[{THRESHOLDS[rule]['window_minutes']}m:15s])"


WAITING, TTFT = METRICS["requests_waiting"].promql, METRICS["ttft_p95"].promql
TOKENS, KV_USAGE = METRICS["generation_tokens_per_s"].promql, METRICS["kv_cache_usage"].promql
UTILIZATION = dcgm("GPU_UTIL_RATIO")
_R1, _R3 = (f"[{THRESHOLDS[r]['window_minutes']}m]" for r in ("R1", "R3"))

# Per GPU and pod.
IDLE_PEAK = f"max_over_time({UTILIZATION}{_R1})"
IDLE_SAMPLES = f"count_over_time({UTILIZATION}{_R1})"
# Per model server.
WAITING_MIN = over("min", WAITING, "R2-out")
WAITING_SAMPLES = over("count", WAITING, "R2-out")
TTFT_MIN = over("min", TTFT, "R2-out")
TOKENS_PEAK = over("max", TOKENS, "R2-in")
TOKENS_SAMPLES = over("count", TOKENS, "R2-in")
KV_MIN = over("min", KV_USAGE, "R3")
KV_SAMPLES = over("count", KV_USAGE, "R3")
PREEMPTIONS = f"sum by ({BY}) (increase(vllm:num_preemptions_total{{{JOB}}}{_R3}))"
RUNNING_PEAK = f"max by ({BY}) (max_over_time(vllm:num_requests_running{{{JOB}}}{_R3}))"
# The capacity is a label, not the value: 1 per server.
KV_CAPACITY = f"max by ({BY}, kv_cache_size_tokens) (vllm:cache_config_info{{{JOB}}})"
VRAM_USED = f"max by ({BY}) ({dcgm('FB_USED_BYTES')})"

QUERIES = [
    IDLE_PEAK, IDLE_SAMPLES, WAITING_MIN, WAITING_SAMPLES, TTFT_MIN, TOKENS_PEAK, TOKENS_SAMPLES,
    KV_MIN, KV_SAMPLES, PREEMPTIONS, RUNNING_PEAK, KV_CAPACITY, VRAM_USED,
]  # fmt: skip


@dataclass(frozen=True)
class Snapshot:
    objects: dict[str, list[dict]]  # every kind in KINDS
    results: dict[str, list[dict]]  # every query in QUERIES; empty when Prometheus is unreachable
    benchmarks: list[BenchmarkConfig]
    now: datetime


def evaluate(s: Snapshot) -> list[Finding]:
    return [f for rule in (idle_gpu, replica_fit, memory_headroom, reclaims) for f in rule(s)]


# R1: a GPU is held but idle


def idle_gpu(s: Snapshot) -> Iterator[Finding]:
    peaks, samples = by_pod(s.results.get(IDLE_PEAK, [])), by_pod(s.results.get(IDLE_SAMPLES, []))
    t = THRESHOLDS["R1"]
    idle: dict[str, list[tuple[dict, dict]]] = {}
    for pod in s.objects["pods"]:
        ready = condition(pod, "Ready")
        # A pod still pulling its image or loading a model is not idle: the window starts at Ready.
        if not (gpu_requests(pod) and holds_resources(pod) and is_true(pod, "Ready")):
            continue
        if s.now - datetime.fromisoformat(ready["lastTransitionTime"]) < window("R1"):
            continue
        name, target = pod_name(pod), target_of(pod, s)
        if name not in peaks or not covered(samples.get(name), "R1"):
            yield unknown("R1", target, f"DCGM utilization of pod {name} over the whole window")
        elif sample_value(peaks[name]) < t["utilization_below"]:
            idle.setdefault(target, []).append((pod, peaks[name]))

    for target, held in idle.items():
        gpus = sum(gpu_requests(pod) for pod, _ in held)
        names = ", ".join(pod_name(pod) for pod, _ in held)
        change = advice = None
        risks = []
        if target.startswith("deployment/"):
            replicas = deployment_named(target, s)["spec"].get("replicas", 1)
            change = ScaleServing(deployment=target.split("/")[1], replicas=max(replicas - 1, 0))
            if replicas == 1:
                risks = [
                    "This is the only replica: the model stops answering until scaled up again"
                ]
        else:
            queue = queue_of_job(target, s)
            advice = f"Ask the owner of {target} (queue {queue or 'unknown'}) whether it still needs the GPU"
        yield firing(
            "R1",
            target,
            f"{names} held {gpus:g} GPU for {t['window_minutes']} min without using it",
            [from_prometheus(IDLE_PEAK, sample) for _, sample in held],
            change=change,
            advice=advice,
            benefit=f"Frees {gpus if change is None else gpu_requests(held[0][0]):g} GPU for other work. A g6.xlarge"
            f" costs ${PRICE_PER_HOUR} per hour (ADR-0010) for as long as the node runs, used or not",
            risks=risks,
        )


# R2: replicas against load


def replica_fit(s: Snapshot) -> Iterator[Finding]:
    for dep in s.objects["deployments"]:
        replicas = dep["spec"].get("replicas", 1)
        if dep["metadata"]["namespace"] != NAMESPACE or not replicas or not server_container(dep):
            continue
        target = f"deployment/{dep['metadata']['name']}"
        if dep.get("status", {}).get("availableReplicas", 0) != replicas:
            for rule in ("R2-out", "R2-in"):
                yield unknown(rule, target, "a settled server: replicas are starting or stopping")
            continue
        for finding in (scale_out(dep, replicas, target, s), scale_in(dep, replicas, target, s)):
            if finding:
                yield finding


def scale_out(dep: dict, replicas: int, target: str, s: Snapshot) -> Finding | None:
    t = THRESHOLDS["R2-out"]
    waiting, ttft = series(WAITING_MIN, dep, s), series(TTFT_MIN, dep, s)
    if waiting is None or not covered(series(WAITING_SAMPLES, dep, s), "R2-out"):
        return unknown("R2-out", target, "vllm:num_requests_waiting over the whole window")
    if sample_value(waiting) <= 0:
        return None
    if ttft is None:
        return unknown("R2-out", target, "P95 time to first token")
    if not sample_value(ttft) > t["ttft_p95_target_s"]:  # NaN: no request got a first token
        return None

    needed = gpu_requests({"spec": dep["spec"]["template"]["spec"]})
    queues = gpu_quotas(s)
    own = cluster_queue(dep, s)
    if own not in queues:
        return unknown("R2-out", target, "the Kueue queue that admits this server")
    total, used = (sum(q[i] for q in queues.values()) for i in (0, 1))
    # Free in the cohort, or lent to another queue and Kueue would take it back.
    available = max(total - used, queues[own][0] - queues[own][1])
    evidence = [
        from_prometheus(WAITING_MIN, waiting),
        from_prometheus(TTFT_MIN, ttft),
        *(
            from_prometheus(q, sample)
            for q in (KV_MIN, TOKENS_PEAK)
            if (sample := series(q, dep, s))
        ),
        quota_evidence(queues),
    ]
    measured = capacity(dep, s.benchmarks, t["ttft_p95_target_s"])
    benefit = "No benchmark matches this model and its server arguments, so the gain is not known"
    if measured:
        evidence.append(measured[1])
        benefit = (
            f"Measured capacity goes from {replicas * measured[0]:.0f} to {(replicas + 1) * measured[0]:.0f} output"
            f" tokens/s, at the benchmark's prompt shape (docs/BENCHMARKS.md)"
        )
    fits = available >= needed
    return firing(
        "R2-out",
        target,
        f"Requests waited and P95 time to first token stayed above {t['ttft_p95_target_s']:g} s for"
        f" {t['window_minutes']} min",
        evidence,
        change=ScaleServing(deployment=dep["metadata"]["name"], replicas=replicas + 1)
        if fits
        else None,
        advice=None
        if fits
        else "No GPU is free or can be reclaimed for another replica: free one, or reduce the load",
        benefit=benefit if fits else None,
        risks=["The new replica takes a GPU that a job in another queue may be borrowing"]
        if fits
        else [],
    )


def scale_in(dep: dict, replicas: int, target: str, s: Snapshot) -> Finding | None:
    if replicas < 2:
        return None
    t = THRESHOLDS["R2-in"]
    tokens = series(TOKENS_PEAK, dep, s)
    if tokens is None or not covered(series(TOKENS_SAMPLES, dep, s), "R2-in"):
        return unknown("R2-in", target, "vllm:generation_tokens_total over the whole window")
    measured = capacity(dep, s.benchmarks, t["ttft_p95_target_s"])
    if measured is None:
        return unknown("R2-in", target, "a benchmark of this model with the same server arguments")
    used = sample_value(tokens) / (replicas * measured[0])
    if not used < t["capacity_used_below"]:
        return None
    return firing(
        "R2-in",
        target,
        f"{replicas} replicas used at most {used:.0%} of their measured capacity for {t['window_minutes']} min",
        [from_prometheus(TOKENS_PEAK, tokens), measured[1]],
        change=ScaleServing(deployment=dep["metadata"]["name"], replicas=replicas - 1),
        benefit=f"Frees {gpu_requests({'spec': dep['spec']['template']['spec']}):g} GPU for other work",
        risks=["If load returns, a new replica needs a free GPU and time to load the model"],
    )


# R3: a model server is short of GPU memory

MEMORY_ERROR = re.compile(r"CUDA out of memory|OutOfMemoryError|KV cache", re.IGNORECASE)
ESTIMATED_MAX = re.compile(r"estimated maximum model length is (\d+)")


def memory_headroom(s: Snapshot) -> Iterator[Finding]:
    for dep in s.objects["deployments"]:
        if dep["metadata"]["namespace"] != NAMESPACE or not dep["spec"].get("replicas", 1):
            continue
        if server_container(dep) and (finding := crash(dep, s) or cache_pressure(dep, s)):
            yield finding


def crash(dep: dict, s: Snapshot) -> Finding | None:
    target, t = f"deployment/{dep['metadata']['name']}", THRESHOLDS["R3"]
    for pod in pods_of(dep, s):
        for status in pod.get("status", {}).get("containerStatuses", []):
            ended = status.get("lastState", {}).get("terminated")
            if status.get("ready") or status["restartCount"] < t["restarts_at_least"] or not ended:
                continue
            if ended.get("exitCode") == 0:
                continue
            message = ended.get("message")
            if not message:
                return unknown(
                    "R3",
                    target,
                    f"the termination message of {pod_name(pod)} (set terminationMessagePolicy:"
                    " FallbackToLogsOnError)",
                )
            if not MEMORY_ERROR.search(message):
                continue  # crashing, but not for memory
            estimate = ESTIMATED_MAX.search(message)
            return firing(
                "R3",
                target,
                f"{pod_name(pod)} crashed {status['restartCount']} times with a GPU memory error",
                [
                    Evidence(
                        source=kubernetes(
                            f"Pod/{pod_name(pod)}",
                            "status.containerStatuses.lastState.terminated.message",
                        ),
                        value=message,
                    )
                ],
                advice=f"Set --max-model-len to {estimate[1]} or less (vLLM's own estimate)"
                if estimate
                else "Lower --max-model-len; the message gives no safe value",
            )
    return None


def cache_pressure(dep: dict, s: Snapshot) -> Finding | None:
    target, t = f"deployment/{dep['metadata']['name']}", THRESHOLDS["R3"]
    usage, preemptions = series(KV_MIN, dep, s), series(PREEMPTIONS, dep, s)
    if usage is None or preemptions is None or not covered(series(KV_SAMPLES, dep, s), "R3"):
        return unknown("R3", target, "KV-cache usage and preemptions over the whole window")
    if not (sample_value(usage) > t["kv_cache_above"] and sample_value(preemptions) > 0):
        return None
    size, running = series(KV_CAPACITY, dep, s), series(RUNNING_PEAK, dep, s)
    evidence = [
        from_prometheus(q, sample)
        for q in (KV_MIN, PREEMPTIONS, KV_CAPACITY, RUNNING_PEAK, VRAM_USED)
        if (sample := series(q, dep, s))
    ]
    advice = (
        "Lower --max-model-len; the server's KV-cache size is missing, so no safe value is given"
    )
    if size and running and sample_value(running) > 0:
        tokens, requests = int(size["metric"]["kv_cache_size_tokens"]), int(sample_value(running))
        advice = (
            f"Set --max-model-len to {tokens // requests} or less: {tokens} tokens of KV cache shared by the"
            f" {requests} requests that ran at once"
        )
    return firing(
        "R3",
        target,
        f"The KV cache stayed above {t['kv_cache_above']:.0%} for {t['window_minutes']} min and requests were preempted",
        evidence,
        advice=advice,
    )


# R4: a borrowed GPU keeps being taken back

RECLAIMED = "reclamation within the cohort"  # Kueue v0.21.2's words, kept after the job runs again


def reclaims(s: Snapshot) -> Iterator[Finding]:
    """Queues lend each other idle GPUs, so nothing waits while a GPU is unused: the cost of sharing is the evictions
    when the owner returns. Kueue counts them on the Workload (kind, 2026-12-22)."""
    t, queues = THRESHOLDS["R4"], gpu_quotas(s)
    hit: dict[str, list[tuple[dict, dict, int]]] = {}
    for workload in s.objects["workloads"]:
        last = condition(workload, "Preempted")
        stats = workload.get("status", {}).get("schedulingStats", {}).get("evictions", [])
        times = sum(e["count"] for e in stats if e["reason"] == "Preempted")
        if is_true(workload, "Finished") or not last or RECLAIMED not in last["message"]:
            continue
        age = s.now - datetime.fromisoformat(last["lastTransitionTime"])
        if times >= t["evictions_at_least"] and age <= timedelta(
            minutes=t["last_eviction_within_minutes"]
        ):
            hit.setdefault(cluster_queue(workload, s), []).append((workload, last, times))

    for name, evicted in hit.items():
        others = [q for q in queues if q != name]
        if name not in queues or len(others) != 1:
            yield unknown("R4", f"clusterqueue/{name}", "the two queues that share the GPUs")
            continue
        (nominal, _), other = queues[name], others[0]
        lent, lender_uses = queues[other]
        if lent < 1:  # nothing left to borrow, so nothing will be taken back
            continue
        movable = lent - 1 >= lender_uses
        quotas = {name: int(nominal) + 1, other: int(lent) - 1}
        jobs = ", ".join(
            f"{w['metadata'].get('ownerReferences', [w['metadata']])[0]['name']} ({n} times)"
            for w, _, n in evicted
        )
        yield firing(
            "R4",
            f"clusterqueue/{name}",
            f"Jobs on a GPU borrowed from {other} keep being evicted when {other} takes it back: {jobs}",
            [
                Evidence(
                    source=kubernetes(
                        f"Workload/{w['metadata']['namespace']}/{w['metadata']['name']}",
                        "status.conditions[Preempted], status.schedulingStats.evictions",
                    ),
                    # Kueue's count covers every preemption; only the last one's cause is recorded.
                    value={"last": last, "evictions": w["status"]["schedulingStats"]["evictions"]},
                )
                for w, last, _ in evicted
            ]
            + [quota_evidence(queues)],
            change=SetQueueGpuQuota(**quotas) if movable else None,
            advice=None
            if movable
            else f"{other} is using its GPUs now, so quota cannot move without evicting its work",
            benefit=f"{name} owns the GPU instead of borrowing it, so {other} can no longer take it back"
            if movable
            else None,
            risks=[f"{other} has to wait for that GPU when it needs it again"] if movable else [],
        )


# Shared helpers


def firing(rule: str, target: str, problem: str, evidence: list[Evidence], **more) -> Finding:
    return Finding(
        rule=rule,
        target=target,
        status="firing",
        problem=problem,
        thresholds=THRESHOLDS[rule],
        evidence=evidence,
        **more,
    )


def unknown(rule: str, target: str, missing: str) -> Finding:
    return Finding(
        rule=rule, target=target, status="unknown", problem=f"cannot evaluate: missing {missing}"
    )


def from_prometheus(promql: str, sample: dict) -> Evidence:
    return Evidence(source=prometheus(promql), value=sample)


def quota_evidence(queues: dict[str, tuple[float, float]]) -> Evidence:
    return Evidence(
        source=kubernetes("ClusterQueues", "nominalQuota, status.flavorsReservation (GPUs)"),
        value={name: {"nominal": n, "reserved": r} for name, (n, r) in queues.items()},
    )


def covered(count: dict | None, rule: str) -> bool:
    expected = THRESHOLDS[rule]["window_minutes"] * SAMPLES_PER_MINUTE
    return count is not None and sample_value(count) >= MIN_COVERAGE * expected


def by_pod(result: list[dict]) -> dict[str, dict]:
    """A pod's busiest GPU speaks for it."""
    out: dict[str, dict] = {}
    for sample in result:
        name = f"{sample['metric'].get('namespace')}/{sample['metric'].get('pod')}"
        if name not in out or sample_value(sample) > sample_value(out[name]):
            out[name] = sample
    return out


def series(promql: str, dep: dict, s: Snapshot) -> dict | None:
    labels = dep["spec"]["template"]["metadata"].get("labels", {})
    return by_app(s.results.get(promql, [])).get(
        (dep["metadata"]["namespace"], labels.get(NAME_LABEL))
    )


def pod_name(pod: dict) -> str:
    return f"{pod['metadata']['namespace']}/{pod['metadata']['name']}"


def pods_of(dep: dict, s: Snapshot) -> list[dict]:
    selector = dep["spec"]["selector"].get("matchLabels", {})
    return [
        p
        for p in s.objects["pods"]
        if p["metadata"]["namespace"] == dep["metadata"]["namespace"]
        and matches(selector, p["metadata"].get("labels", {}))
    ]


def target_of(pod: dict, s: Snapshot) -> str:
    """What an action or a person would act on: the model server, the Job, or else the pod itself."""
    if pod["metadata"]["namespace"] == NAMESPACE:
        for dep in s.objects["deployments"]:
            if any(p is pod for p in pods_of(dep, s)):
                return f"deployment/{dep['metadata']['name']}"
    for owner in pod["metadata"].get("ownerReferences", []):
        if owner["kind"] == "Job":
            return f"job/{owner['name']}"
    return f"pod/{pod['metadata']['name']}"


def deployment_named(target: str, s: Snapshot) -> dict:
    return next(
        d
        for d in s.objects["deployments"]
        if d["metadata"]["namespace"] == NAMESPACE
        and target == f"deployment/{d['metadata']['name']}"
    )


def cluster_queue(obj: dict, s: Snapshot) -> str | None:
    """Through the LocalQueue named on a Workload's spec, or on a Deployment's label."""
    name = obj["spec"].get("queueName") or obj["metadata"].get("labels", {}).get(
        "kueue.x-k8s.io/queue-name"
    )
    for queue in s.objects["localqueues"]:
        if (queue["metadata"]["namespace"], queue["metadata"]["name"]) == (
            obj["metadata"]["namespace"],
            name,
        ):
            return queue["spec"]["clusterQueue"]
    return None


def queue_of_job(target: str, s: Snapshot) -> str | None:
    for workload in s.objects["workloads"]:
        owners = workload["metadata"].get("ownerReferences", [])
        if any(target == f"job/{o['name']}" for o in owners):
            return workload["spec"].get("queueName")
    return None


def gpu_quotas(s: Snapshot) -> dict[str, tuple[float, float]]:
    """ClusterQueue -> (nominal GPUs, reserved GPUs). A queue Kueue has not reported on is left out."""
    out = {}
    for queue in s.objects["clusterqueues"]:
        flavors = [f for g in queue["spec"].get("resourceGroups", []) for f in g["flavors"]]
        nominal = gpu_sum(flavors, "nominalQuota")
        reserved = gpu_sum(queue.get("status", {}).get("flavorsReservation", []), "total")
        if nominal is not None and reserved is not None:
            out[queue["metadata"]["name"]] = (nominal, reserved)
    return out


def server_container(dep: dict) -> dict | None:
    return next(
        (
            c
            for c in dep["spec"]["template"]["spec"]["containers"]
            if float(c.get("resources", {}).get("requests", {}).get(GPU, 0))
        ),
        None,
    )


def capacity(
    dep: dict, configs: list[BenchmarkConfig], ttft_target: float
) -> tuple[float, Evidence] | None:
    """Output tokens/s one replica reached in a benchmark of exactly this server while P95 TTFT met the target."""
    container = server_container(dep)
    args = container.get("args") or [""]
    flags = dict(a.partition("=")[::2] for a in args[1:])
    best = None
    for config in configs:
        prefix = "model.server_args."
        benched = {
            k.removeprefix(prefix): v for k, v in config.setup.items() if k.startswith(prefix)
        }
        tokens, ttft = (config.spread.get(k) for k in ("output_tokens_per_s", "ttft_p95"))
        same = (args[0], flags, container["image"]) == (
            config.setup.get("model.name"),
            benched,
            config.setup.get("software.image"),
        )
        met = tokens and ttft and ttft.mean <= ttft_target
        if same and met and (best is None or tokens.mean > best[0]):
            source = {"file": "docs/BENCHMARKS.md", "field": "output_tokens_per_s (mean)"}
            value = {
                "precision": config.precision,
                "concurrency": config.concurrency,
                "output_tokens_per_s": tokens.mean,
                "ttft_p95_s": ttft.mean,
            }
            best = (tokens.mean, Evidence(source=source, value=value))
    return best
