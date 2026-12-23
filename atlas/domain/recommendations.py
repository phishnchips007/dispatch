"""What a rule concludes about one target, and the recommendation Atlas keeps while it holds."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from atlas.domain.actions import Change


class Evidence(BaseModel):
    source: dict[str, str]  # as in Measured: a PromQL query (its range is in the text) or an object
    value: Any  # exactly what was returned


class Finding(BaseModel):
    """A rule returns one per target that fires or cannot be evaluated. No finding means the condition is false."""

    rule: str
    target: str
    status: Literal["firing", "unknown"]
    problem: str  # when unknown: what is missing
    thresholds: dict[str, float] = {}
    evidence: list[Evidence] = []
    change: Change | None = None  # None: nothing in the catalogue fixes this, or not now
    advice: str | None = None  # what the engineer can do by hand
    benefit: str | None = None  # from observed or benchmarked values only, naming its source
    risks: list[str] = []


class Recommendation(BaseModel):
    id: int
    finding: Finding  # the latest time it fired
    opened_at: datetime
    checked_at: datetime  # the last evaluation that reached a conclusion
    clear_since: (
        datetime | None
    )  # the condition is false since then; it clears after the rule's window
    cleared_at: datetime | None
