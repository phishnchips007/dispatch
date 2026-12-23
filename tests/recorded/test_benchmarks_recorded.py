"""Recorded: the benchmark domain and /api/benchmarks on the live sweep of 2026-12-22
(evidence/2026-12-22T010622Z-live-benchmarks/, EKS, 2 x g6.xlarge, 1 NVIDIA L4 each)."""

import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.config import load_settings
from atlas.domain.benchmarks import CV_FIGURES, build_benchmarks, comparable
from atlas.domain.schemas import BenchmarkConfig
from atlas.sources.benchmarks import read_runs

pytestmark = pytest.mark.recorded

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "evidence/2026-12-22T010622Z-live-benchmarks/bundle"
CONFIGS = build_benchmarks(read_runs(BUNDLE / "benchmarks"))
MANIFESTS = {c.precision + str(c.concurrency): c.runs[0].manifest for c in CONFIGS}


def test_the_sweep_is_complete():
    assert [(c.precision, c.concurrency) for c in CONFIGS] == [
        (p, c) for p in ("bf16", "fp8") for c in (1, 2, 4, 8, 16, 32)
    ]
    for config in CONFIGS:
        assert [r.repeat for r in config.runs] == [1, 2, 3]
        assert all(r.completed and r.failed == 0 for r in config.runs)


@pytest.mark.parametrize("config", CONFIGS, ids=lambda c: f"{c.precision}-c{c.concurrency}")
def test_every_configuration_reports_spread(config):
    for figure in (*CV_FIGURES, "usd_per_1m_output_tokens", "gpu_utilization_mean"):
        s = config.spread[figure]
        assert s.n == 3 and s.min <= s.mean <= s.max and s.cv is not None


def test_flags_are_the_recorded_ones():
    flagged = {f"{c.precision}-c{c.concurrency}": c.flags for c in CONFIGS if c.flags}
    assert flagged == {"fp8-c2": ["ttft_p95 varies by 15% across repeats (limit 10%)"]}


@pytest.mark.parametrize("config", CONFIGS, ids=lambda c: f"{c.precision}-c{c.concurrency}")
def test_every_client_figure_traces_to_its_file(config):
    for run in config.runs:
        for figure in run.figures.values():
            if (
                "field" not in figure.source
            ):  # GPU and CPU figures name their Prometheus query instead
                continue
            data = json.loads((BUNDLE / "benchmarks" / figure.source["file"]).read_text())
            raw = data[figure.source["field"]]
            assert figure.value == pytest.approx(raw * (0.001 if figure.unit == "seconds" else 1))


def test_compare_allows_only_the_one_variable():
    bf16, fp8 = MANIFESTS["bf162"], MANIFESTS["fp82"]
    assert comparable(bf16, fp8, "precision")[0]
    assert comparable(bf16, MANIFESTS["bf1632"], "concurrency")[0]
    ok, extra = comparable(bf16, MANIFESTS["fp832"], "precision")
    assert not ok and "workload.concurrency" in extra
    ok, extra = comparable(bf16, fp8, "concurrency")
    assert not ok and "model.name" in extra


def test_api_serves_the_bundle(monkeypatch):
    monkeypatch.setenv("ATLAS_MODE", "replay")
    monkeypatch.setenv("ATLAS_REPLAY_BUNDLE", str(BUNDLE))
    app = create_app(load_settings())
    response = TestClient(app).get("/api/benchmarks")
    assert response.status_code == 200
    served = [BenchmarkConfig.model_validate(c) for c in response.json()]
    assert [(c.precision, c.concurrency, len(c.runs)) for c in served] == [
        (c.precision, c.concurrency, 3) for c in CONFIGS
    ]


def test_benchmarks_doc_is_generated_from_the_bundle():
    spec = importlib.util.spec_from_file_location("report", ROOT / "scripts/benchmarks-report.py")
    report = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(report)
    assert (ROOT / "docs/BENCHMARKS.md").read_text() == report.report(BUNDLE), (
        "docs/BENCHMARKS.md is stale: run `uv run python scripts/benchmarks-report.py`"
    )
