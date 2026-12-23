"""Benchmark results, from run files that atlas.sources.benchmarks reads.

A run is its directory's files as dicts: `manifest`, the tool's own `result` (or `result_failed` when no request
completed) and `window` (GPU and client-CPU figures over the measured window). Runs whose manifests match apart from
the run itself form a configuration; its spread is computed across the repeats.
"""

import json
import statistics
from datetime import datetime

from atlas.domain.measured import Measured
from atlas.domain.schemas import BenchmarkConfig, BenchmarkRun, Spread

# Figure -> (result.json field, scale to the unit, unit). Latencies become seconds, as everywhere else in Atlas.
RESULT_FIGURES = {
    **{
        f"{metric}_{p}": (f"{p}_{metric}_ms", 0.001, "seconds")
        for metric in ("ttft", "itl", "e2el")
        for p in ("p50", "p95", "p99")
    },
    "output_tokens_per_s": ("output_throughput", 1.0, "tokens/s"),
    "requests_per_s": ("request_throughput", 1.0, "requests/s"),
}
WINDOW_FIGURES = {  # window.json key -> unit
    "gpu_utilization_mean": "ratio",
    "gpu_utilization_max": "ratio",
    "gpu_memory_used_max": "bytes",
    "client_cpu_cores": "cores",
}
# g6.xlarge on-demand, us-east-1, from the AWS Price List API on 2026-12-19 (ADR-0010).
PRICE_PER_HOUR = 0.8048
COST_LABEL = (
    "g6.xlarge on-demand price only (ADR-0010, 2026-12-19), at the measured throughput, as if the GPU did nothing "
    "else; excludes the EKS control plane, the system node and storage"
)
CV_LIMIT = 0.10
CV_FIGURES = ("output_tokens_per_s", "ttft_p95")
CLIENT_CPU_LIMIT = 1.8  # 90 % of the t3.large's 2 vCPU
REPEATS = 3
# Fields that identify one run, not its setup: never part of a comparison.
RUN_FIELDS = ("run.", "hardware.node")
# Fields allowed to differ when comparing across one variable.
VARIES_WITH = {
    "precision": {
        "model.name",
        "model.revision",
        "model.served_name",
        "model.precision",
        "model.server_args.--revision",
        "model.server_args.--served-model-name",
    },
    "concurrency": {"workload.concurrency", "workload.prompts"},
}


def flatten(manifest: dict) -> dict[str, object]:
    """Dotted field -> value. Server arguments become one field per flag; the positional model is model.name."""
    out: dict[str, object] = {}
    for section, values in manifest.items():
        for key, value in values.items():
            if key == "server_args":
                for arg in value:
                    if arg.startswith("--"):
                        flag, _, setting = arg.partition("=")
                        out[f"{section}.server_args.{flag}"] = setting
            else:
                out[f"{section}.{key}"] = value
    return out


def setup(manifest: dict) -> dict[str, object]:
    return {k: v for k, v in flatten(manifest).items() if not k.startswith(RUN_FIELDS)}


def compare(a: dict, b: dict) -> list[str]:
    """Setup fields whose values differ between two manifests, sorted."""
    sa, sb = setup(a), setup(b)
    return sorted(k for k in sa.keys() | sb.keys() if sa.get(k) != sb.get(k))


def comparable(a: dict, b: dict, variable: str) -> tuple[bool, list[str]]:
    """Whether two runs may be compared on `variable`, and the differing fields that forbid it."""
    extra = [field for field in compare(a, b) if field not in VARIES_WITH[variable]]
    return not extra, extra


def measured(
    value: float | None, unit: str, source: dict[str, str], at: datetime | None
) -> Measured:
    if value is None or at is None:
        return Measured(value=None, unit=unit, source=source, observed_at=at, status="missing")
    return Measured(value=value, unit=unit, source=source, observed_at=at, status="ok")


def read_run(files: dict) -> BenchmarkRun:
    """`files`: {"path": run directory relative to the results root, "manifest", "result", "result_failed",
    "window"}; absent files are None."""
    manifest, result, rel = files["manifest"], files["result"], files["path"]
    window = files["window"] or {"results": {}, "window": {}}
    finished = manifest["run"].get("finished")
    at = datetime.fromisoformat(finished) if finished else None
    # The tool reports 0 ms when no request completed (kind, 2026-12-21); those are not measurements.
    usable = result if result and result.get("completed") else None

    figures = {}
    for name, (field, scale, unit) in RESULT_FIGURES.items():
        raw = usable.get(field) if usable else None
        value = raw * scale if raw is not None else None
        figures[name] = measured(value, unit, {"file": f"{rel}/result.json", "field": field}, at)
    for name, unit in WINDOW_FIGURES.items():
        entry = window["results"].get(name, {})
        samples = entry.get("result") or []
        value = float(samples[0]["value"][1]) if samples else None
        source = {"prometheus": entry.get("query", ""), "file": f"{rel}/window.json"}
        figures[name] = measured(value, unit, source, at)
    tps = figures["output_tokens_per_s"].value
    cost = PRICE_PER_HOUR / 3600 / tps * 1e6 if tps else None
    figures["usd_per_1m_output_tokens"] = measured(
        cost,
        "USD per 1M output tokens",
        {"derived": "0.8048 / 3600 / output_tokens_per_s * 1e6", "label": COST_LABEL},
        at,
    )
    counts = result or files["result_failed"] or {}
    return BenchmarkRun(
        id=manifest["run"]["id"],
        repeat=manifest["run"]["repeat"],
        completed=counts.get("completed"),
        failed=counts.get("failed"),
        window_seconds=window["window"].get("seconds"),
        figures=figures,
        manifest=manifest,
    )


def spread(runs: list[BenchmarkRun], figure: str) -> Spread | None:
    values = [r.figures[figure].value for r in runs if r.figures[figure].status == "ok"]
    if not values:
        return None
    mean = statistics.fmean(values)
    cv = statistics.stdev(values) / mean if len(values) > 1 and mean else None
    return Spread(n=len(values), mean=mean, min=min(values), max=max(values), cv=cv)


def flags(runs: list[BenchmarkRun], spreads: dict[str, Spread | None]) -> list[str]:
    """Reasons to read a configuration with care. Flagged results are shown and kept, never dropped."""
    out = []
    completed = sum(1 for r in runs if r.completed)
    if completed < REPEATS:
        out.append(f"{completed} of {REPEATS} repeats completed")
    for figure in CV_FIGURES:
        s = spreads.get(figure)
        if s and s.cv is not None and s.cv > CV_LIMIT:
            out.append(f"{figure} varies by {s.cv:.0%} across repeats (limit {CV_LIMIT:.0%})")
    if any(r.failed for r in runs):
        out.append("some requests failed")
    cpu = [r.figures["client_cpu_cores"].value for r in runs]
    if any(c is not None and c > CLIENT_CPU_LIMIT for c in cpu):
        out.append(
            "client-bound: the benchmark client used more than 90 % of the system node's CPU"
        )
    if any(r.window_seconds is not None and r.window_seconds < 30 for r in runs):
        out.append("GPU figures cover fewer than three scrapes")
    return out


def build_benchmarks(run_files: list[dict]) -> list[BenchmarkConfig]:
    """Every configuration in `run_files`, ordered by precision then concurrency."""
    groups: dict[str, list[BenchmarkRun]] = {}
    for run in map(read_run, run_files):
        groups.setdefault(json.dumps(setup(run.manifest), sort_keys=True), []).append(run)
    configs = []
    for members in groups.values():
        members.sort(key=lambda r: r.repeat)
        spreads = {name: spread(members, name) for name in members[0].figures}
        first = members[0].manifest
        configs.append(
            BenchmarkConfig(
                precision=first["model"]["precision"],
                concurrency=first["workload"]["concurrency"],
                setup=setup(first),
                runs=members,
                spread=spreads,
                flags=flags(members, spreads),
            )
        )
    return sorted(configs, key=lambda c: (c.precision, c.concurrency))
