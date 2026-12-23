"""A number together with where it came from and how fresh it is."""

import math
from datetime import datetime, timedelta
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict

# Prometheus scrapes every 15 s; a sample older than one scrape plus 15 s of slack means the exporter stopped.
STALE_AFTER = timedelta(seconds=30)

# above_range: a percentile beyond the histogram's top bucket. The value is that bucket's bound, a lower limit.
Status = Literal["ok", "stale", "missing", "above_range"]


class Measured(BaseModel):
    model_config = ConfigDict(frozen=True)

    value: float | None
    unit: str
    # {"prometheus": "<promql>"} or {"kubernetes": "<Kind>/<name>", "field": "<path>"}
    source: dict[str, str]
    observed_at: datetime | None
    status: Status


def measure(
    value: float | None,
    unit: str,
    source: dict[str, str],
    observed_at: datetime | None,
    now: datetime,
    top_bucket: float | None = None,
) -> Measured:
    """No sample (or NaN, which histogram_quantile returns with no traffic) is `missing` with value None, never 0.

    histogram_quantile returns +Inf when the percentile lies above the top bucket; JSON cannot carry that, so the
    value becomes `top_bucket` with status `above_range` (or `missing` when no bound is known).
    """
    status: Status
    beyond = value is not None and math.isinf(value)
    if beyond:
        value = top_bucket
    if value is None or math.isnan(value) or observed_at is None:
        value, status = None, "missing"
    elif now - observed_at > STALE_AFTER:
        status = "stale"
    else:
        status = "above_range" if beyond else "ok"
    return Measured(value=value, unit=unit, source=source, observed_at=observed_at, status=status)


def prometheus(promql: str) -> dict[str, str]:
    return {"prometheus": promql}


def kubernetes(obj: str, field: str) -> dict[str, str]:
    return {"kubernetes": obj, "field": field}


class Metric(NamedTuple):
    """One value a view reads from Prometheus."""

    promql: str
    unit: str
    top_bucket: float | None = None  # histograms only: the largest finite bucket bound


def sample_value(sample: dict | None) -> float | None:
    """The number in one instant-query sample, [<unix ts>, "<number>"]; None when there is no sample."""
    return float(sample["value"][1]) if sample else None
