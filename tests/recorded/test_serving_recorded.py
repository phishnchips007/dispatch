"""Recorded: the serving queries against vLLM v0.35.0's own /metrics text, captured live on 2026-12-20
(evidence/2026-12-20T202244Z-live-spike/vllm-metrics.txt). Catches a renamed metric or changed buckets."""

import re
from pathlib import Path

import pytest

from atlas.domain.serving import METRICS, QUERIES

pytestmark = pytest.mark.recorded

TEXT = (
    Path(__file__).resolve().parents[2] / "evidence/2026-12-20T202244Z-live-spike/vllm-metrics.txt"
).read_text()


def test_every_vllm_metric_queried_exists_in_the_recording():
    recorded = set(re.findall(r"^(vllm:\w+)", TEXT, re.MULTILINE))
    for promql in QUERIES:
        for name in re.findall(r"vllm:\w+", promql):
            assert name in recorded, f"{name} not exposed by vLLM v0.35.0"


@pytest.mark.parametrize("field", [f for f, m in METRICS.items() if m.top_bucket])
def test_top_bucket_matches_the_recorded_histogram(field):
    histogram = re.search(r"vllm:(\w+)_bucket", METRICS[field].promql).group(1)
    bounds = re.findall(rf'^vllm:{histogram}_bucket{{[^}}]*le="([^"]+)"', TEXT, re.MULTILINE)
    assert max(float(b) for b in bounds if b != "+Inf") == METRICS[field].top_bucket
