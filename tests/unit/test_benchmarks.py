"""Benchmark results. Mocked.

Result files here use the field names of the pinned `vllm bench serve` (taken from the real kind output in
tests/fixtures/kind/2026-12-21-bench-client) with synthetic round values. They test arithmetic and rules only and
say nothing about GPU or serving performance.
"""

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.config import Mode, Settings
from atlas.domain.benchmarks import build_benchmarks, comparable, compare
from atlas.sources.benchmarks import read_runs

KIND_RESULT = json.loads(
    (
        Path(__file__).resolve().parents[1] / "fixtures/kind/2026-12-21-bench-client/result.json"
    ).read_text()
)


def manifest(precision="bf16", concurrency=1, repeat=1, node="ip-10-0-0-1.ec2.internal", **args):
    model = {"bf16": ("Qwen/Qwen3-8B", "b968826"), "fp8": ("Qwen/Qwen3-8B-FP8", "220b46e")}[
        precision
    ]
    server_args = {"--max-model-len": "4096", "--gpu-memory-utilization": "0.90"} | args
    return {
        "hardware": {"node": node, "instance_type": "g6.xlarge", "ami_id": "ami-0example", "gpu": "NVIDIA L4"},
        "software": {"kubernetes": "v1.36.7", "image": "vllm/vllm-openai:v0.35.0@sha256:626d"},
        "model": {
            "name": model[0],
            "revision": model[1],
            "served_name": f"served-{precision}",
            "precision": precision,
            "server_args": [model[0], f"--revision={model[1]}", f"--served-model-name=served-{precision}"]
            + [f"{k}={v}" for k, v in server_args.items()],
        },
        "workload": {"input_len": 512, "output_len": 128, "seed": 0, "concurrency": concurrency, "prompts": 100},
        "run": {"id": f"r{repeat}-{precision}-c{concurrency:02d}", "repeat": repeat,
                "finished": "2026-12-22T10:00:00+00:00"},
    }  # fmt: skip


def result(tps=1000.0, ttft_p95_ms=50.0, completed=100, failed=0):
    r = copy.deepcopy(KIND_RESULT)
    r.update(
        completed=completed, failed=failed, output_throughput=tps, request_throughput=tps / 128
    )
    r.update({f"{p}_{m}_ms": 10.0 for m in ("ttft", "itl", "e2el") for p in ("p50", "p95", "p99")})
    r["p95_ttft_ms"] = ttft_p95_ms
    return r


def window(cpu=0.5, seconds=120):
    sample = lambda v: [{"metric": {}, "value": [0, str(v)]}]  # noqa: E731
    return {
        "window": {"seconds": seconds},
        "results": {
            "gpu_utilization_mean": {"query": "avg_over_time(...)", "result": sample(0.9)},
            "gpu_utilization_max": {"query": "max_over_time(...)", "result": sample(1)},
            "gpu_memory_used_max": {"query": "max_over_time(...)", "result": sample(2e10)},
            "client_cpu_cores": {"query": "sum(rate(...))", "result": sample(cpu)},
        },
    }


def run(m, r=None, w=None, failed=None):
    return {
        "path": f"runs/{m['run']['id']}",
        "manifest": m,
        "result": r,
        "result_failed": failed,
        "window": w,
    }


def three(precision="bf16", concurrency=1, tps=(1000.0, 1000.0, 1000.0), **kw):
    return [
        run(manifest(precision, concurrency, i + 1), result(tps=t), window(**kw))
        for i, t in enumerate(tps)
    ]


def test_figures_carry_their_file_and_field_and_latencies_are_seconds():
    (config,) = build_benchmarks(three())
    figure = config.runs[0].figures["ttft_p95"]
    assert figure.status == "ok" and figure.unit == "seconds"
    assert figure.value == pytest.approx(0.05)
    assert figure.source == {"file": "runs/r1-bf16-c01/result.json", "field": "p95_ttft_ms"}


def test_cost_per_million_output_tokens_is_derived_and_labelled():
    (config,) = build_benchmarks(three())
    cost = config.runs[0].figures["usd_per_1m_output_tokens"]
    assert cost.value == pytest.approx(0.8048 / 3600 / 1000 * 1e6)
    assert "price only" in cost.source["label"] and "derived" in cost.source


def test_all_failed_run_is_missing_never_zero():
    """The real kind output: 100 requests failed and the tool reported 0 ms everywhere."""
    failed = run(manifest(), KIND_RESULT, None)
    (config,) = build_benchmarks([failed])
    (r,) = config.runs
    assert r.completed == 0 and r.failed == 100
    for name in (
        "ttft_p95",
        "output_tokens_per_s",
        "usd_per_1m_output_tokens",
        "gpu_utilization_mean",
    ):
        assert r.figures[name].status == "missing" and r.figures[name].value is None
    assert config.spread["ttft_p95"] is None
    assert "0 of 3 repeats completed" in config.flags and "some requests failed" in config.flags


def test_result_failed_file_counts_but_has_no_figures():
    (config,) = build_benchmarks([run(manifest(), None, None, failed=KIND_RESULT)])
    assert config.runs[0].failed == 100 and config.runs[0].figures["ttft_p95"].status == "missing"


def test_spread_and_cv_flag():
    (steady,) = build_benchmarks(three(tps=(1000.0, 1010.0, 990.0)))
    assert steady.spread["output_tokens_per_s"].n == 3
    assert steady.spread["output_tokens_per_s"].mean == pytest.approx(1000.0)
    assert steady.flags == []
    (noisy,) = build_benchmarks(three(tps=(1000.0, 1000.0, 1300.0)))
    assert noisy.spread["output_tokens_per_s"].cv > 0.10
    assert any(f.startswith("output_tokens_per_s varies") for f in noisy.flags)


def test_client_bound_and_short_window_flags():
    (config,) = build_benchmarks(three(cpu=1.9, seconds=20))
    assert any(f.startswith("client-bound") for f in config.flags)
    assert "GPU figures cover fewer than three scrapes" in config.flags


def test_repeats_on_different_nodes_are_one_configuration():
    runs = three()
    runs[1]["manifest"]["hardware"]["node"] = "ip-10-0-0-2.ec2.internal"
    (config,) = build_benchmarks(runs)
    assert len(config.runs) == 3 and "hardware.node" not in config.setup


def test_configurations_group_by_precision_and_concurrency():
    configs = build_benchmarks(three("fp8", 2) + three("bf16", 1) + three("bf16", 2))
    assert [(c.precision, c.concurrency) for c in configs] == [("bf16", 1), ("bf16", 2), ("fp8", 2)]


def test_comparisons_allow_only_the_variable_being_compared():
    bf16, fp8 = manifest("bf16", 8), manifest("fp8", 8)
    assert comparable(bf16, fp8, "precision") == (True, [])
    assert comparable(manifest("bf16", 1), manifest("bf16", 8), "concurrency") == (True, [])
    # A second difference blocks the comparison and is named.
    shorter = manifest("fp8", 8, **{"--max-model-len": "2048"})
    assert comparable(bf16, shorter, "precision") == (False, ["model.server_args.--max-model-len"])
    assert comparable(bf16, manifest("fp8", 16), "precision")[0] is False
    assert compare(bf16, bf16) == []


def test_read_runs_and_api(tmp_path):
    root = tmp_path / "bundle" / "benchmarks"
    for files in three():
        d = root / files["path"]
        d.mkdir(parents=True)
        for key, name in (
            ("manifest", "manifest.json"),
            ("result", "result.json"),
            ("window", "window.json"),
        ):
            (d / name).write_text(json.dumps(files[key]))
    (root / "runs" / "no-manifest").mkdir()
    assert len(read_runs(root)) == 3
    assert read_runs(None) == [] and read_runs(tmp_path / "absent") == []

    settings = Settings(Mode.REPLAY, replay_bundle=tmp_path / "bundle", benchmarks_dir=root)
    body = TestClient(create_app(settings, source=object())).get("/api/benchmarks").json()
    assert [(c["precision"], c["concurrency"], len(c["runs"])) for c in body] == [("bf16", 1, 3)]
    empty = Settings(Mode.REPLAY, replay_bundle=tmp_path, benchmarks_dir=tmp_path / "benchmarks")
    assert TestClient(create_app(empty, source=object())).get("/api/benchmarks").json() == []
