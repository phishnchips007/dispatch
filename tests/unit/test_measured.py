"""Mocked: status rules of Measured. No cluster, no real metrics."""

from datetime import UTC, datetime, timedelta

import pytest

from atlas.domain.measured import kubernetes, measure, prometheus

NOW = datetime(2026, 12, 20, 20, 22, 50, tzinfo=UTC)
SRC = prometheus('DCGM_FI_DEV_GPU_UTIL_RATIO{job="dcgm-exporter"}')


@pytest.mark.parametrize(("age_s", "status"), [(10, "ok"), (30, "ok"), (31, "stale")])
def test_status_by_sample_age_keeps_the_value(age_s, status):
    m = measure(0.42, "ratio", SRC, NOW - timedelta(seconds=age_s), NOW)
    assert (m.value, m.status) == (0.42, status)


@pytest.mark.parametrize(
    ("value", "observed_at"),
    [(None, None), (None, NOW), (float("nan"), NOW), (0.42, None)],
    ids=["no-sample", "no-value", "nan-from-histogram-quantile", "no-timestamp"],
)
def test_missing_is_null_never_zero(value, observed_at):
    m = measure(value, "ratio", SRC, observed_at, NOW)
    assert m.status == "missing"
    assert m.value is None


def test_zero_is_a_real_value():
    assert measure(0.0, "ratio", SRC, NOW, NOW).status == "ok"


def test_serialises_with_its_source():
    src = kubernetes("Node/ip-10-42-15-43", "status.allocatable.nvidia.com/gpu")
    body = measure(1, "gpus", src, NOW, NOW).model_dump(mode="json")
    assert body == {
        "value": 1.0,
        "unit": "gpus",
        "source": {
            "kubernetes": "Node/ip-10-42-15-43",
            "field": "status.allocatable.nvidia.com/gpu",
        },
        "observed_at": "2026-12-20T20:22:50Z",
        "status": "ok",
    }


def test_infinite_percentile_becomes_the_top_bucket_as_a_lower_limit():
    m = measure(float("inf"), "seconds", SRC, NOW, NOW, top_bucket=2560.0)
    assert (m.value, m.status) == (2560.0, "above_range")


def test_infinite_without_a_known_bound_is_missing():
    assert measure(float("inf"), "seconds", SRC, NOW, NOW).status == "missing"


def test_stale_infinite_keeps_the_bound_and_says_stale():
    m = measure(float("inf"), "seconds", SRC, NOW - timedelta(minutes=1), NOW, top_bucket=80.0)
    assert (m.value, m.status) == (80.0, "stale")
