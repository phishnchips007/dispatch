"""Recommendations in SQLite: what the rules currently say, kept while it holds."""

import json
import sqlite3
from datetime import datetime, timedelta

from atlas.domain.recommendations import Finding, Recommendation
from atlas.store.actions import log, transaction, utc_text

# The evaluator runs every 30 s; older than this, nobody is watching the condition.
FRESH = timedelta(minutes=2)


def record(
    conn: sqlite3.Connection, findings: list[Finding], windows: dict[str, timedelta], now: datetime
) -> None:
    """Store one evaluation of every rule. A condition must stay false for its rule's window before it clears; while
    it cannot be evaluated, nothing opens and the clearing time starts again."""
    by_key = {(f.rule, f.target): f for f in findings}
    at = utc_text(now)
    with transaction(conn):
        open_rows = conn.execute(
            "SELECT * FROM recommendations WHERE cleared_at IS NULL"
        ).fetchall()
        for row in open_rows:
            finding = by_key.pop((row["rule"], row["target"]), None)
            if finding is None:
                since = row["clear_since"] or at
                cleared = now - datetime.fromisoformat(since) >= windows[row["rule"]]
                conn.execute(
                    "UPDATE recommendations SET checked_at = ?, clear_since = ?, cleared_at = ? WHERE id = ?",
                    (at, since, at if cleared else None, row["id"]),
                )
                if cleared:
                    log(conn, now, f"rule:{row['rule']}", "recommendation cleared", row["target"])
            elif finding.status == "unknown":
                conn.execute(
                    "UPDATE recommendations SET clear_since = NULL WHERE id = ?", (row["id"],)
                )
            else:
                conn.execute(
                    "UPDATE recommendations SET finding = ?, checked_at = ?, clear_since = NULL WHERE id = ?",
                    (finding.model_dump_json(), at, row["id"]),
                )
        for finding in by_key.values():
            if finding.status == "firing":
                conn.execute(
                    "INSERT INTO recommendations (rule, target, finding, opened_at, checked_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (finding.rule, finding.target, finding.model_dump_json(), at, at),
                )
                log(
                    conn,
                    now,
                    f"rule:{finding.rule}",
                    "recommendation opened",
                    finding.target,
                    detail=finding.problem,
                )


def list_recommendations(conn: sqlite3.Connection) -> list[Recommendation]:
    """Open ones first, then newest first."""
    rows = conn.execute("SELECT * FROM recommendations ORDER BY cleared_at IS NOT NULL, id DESC")
    return [_recommendation(r) for r in rows]


def get(conn: sqlite3.Connection, recommendation_id: int) -> Recommendation:
    row = conn.execute(
        "SELECT * FROM recommendations WHERE id = ?", (recommendation_id,)
    ).fetchone()
    if row is None:
        raise LookupError(f"no recommendation {recommendation_id}")
    return _recommendation(row)


def holds(rec: Recommendation, now: datetime) -> bool | None:
    """Whether its condition is true now. None: not evaluated recently, so nobody knows."""
    if rec.cleared_at:
        return False
    if now - rec.checked_at > FRESH:
        return None
    return rec.clear_since is None


def _recommendation(row: sqlite3.Row) -> Recommendation:
    fields = {k: row[k] for k in row.keys() if k not in ("rule", "target")}  # noqa: SIM118
    return Recommendation(**fields | {"finding": json.loads(row["finding"])})
