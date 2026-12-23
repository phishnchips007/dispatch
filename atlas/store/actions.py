"""Actions and the append-only activity log in SQLite (ADR-0006 amendment).

The API and the executor are separate processes on one file: every write takes SQLite's write lock first, so a state
is read and changed in one step. The caller passes the time, in UTC.
"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from atlas.domain.actions import (
    APPROVAL_TTL,
    TRANSITIONS,
    Action,
    Activity,
    Change,
    Observed,
    State,
    digest,
    is_engineer,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule TEXT NOT NULL,
    target TEXT NOT NULL,
    finding TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    clear_since TEXT,
    cleared_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_recommendation ON recommendations (rule, target)
    WHERE cleared_at IS NULL;

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    state TEXT NOT NULL,
    target TEXT NOT NULL,
    change TEXT NOT NULL,
    observed TEXT NOT NULL,
    digest TEXT NOT NULL,
    proposed_by TEXT NOT NULL,
    proposed_at TEXT NOT NULL,
    approved_by TEXT,
    approved_at TEXT,
    started_at TEXT,
    recommendation_id INTEGER REFERENCES recommendations (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_action_per_target ON actions (target)
    WHERE state IN ('proposed', 'approved', 'executing', 'verifying');
CREATE TRIGGER IF NOT EXISTS action_content_is_fixed
    BEFORE UPDATE OF id, target, change, observed, digest, proposed_by, proposed_at,
        recommendation_id ON actions
    BEGIN SELECT RAISE(ABORT, 'a proposed action cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS actions_are_kept BEFORE DELETE ON actions
    BEGIN SELECT RAISE(ABORT, 'actions cannot be deleted'); END;

CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    event TEXT NOT NULL,
    subject TEXT NOT NULL,
    action_id INTEGER REFERENCES actions (id),
    detail TEXT
);
CREATE TRIGGER IF NOT EXISTS activity_no_update BEFORE UPDATE ON activity
    BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END;
CREATE TRIGGER IF NOT EXISTS activity_no_delete BEFORE DELETE ON activity
    BEGIN SELECT RAISE(ABORT, 'activity is append-only'); END;
"""


class NotFound(LookupError):
    pass


class Refused(Exception):
    """The request breaks a rule of the workflow. Nothing changed; a refused transition is in the activity log."""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5, autocommit=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(
        "PRAGMA recursive_triggers = ON"
    )  # so INSERT OR REPLACE cannot bypass the triggers
    conn.executescript(SCHEMA)
    return conn


def propose(
    conn: sqlite3.Connection,
    change: Change,
    observed: Observed,
    actor: str,
    now: datetime,
    recommendation_id: int | None = None,
) -> Action:
    """With a recommendation, the change must be the one it currently proposes."""
    with transaction(conn):
        if recommendation_id is not None:
            row = conn.execute(
                "SELECT finding FROM recommendations WHERE id = ? AND cleared_at IS NULL",
                (recommendation_id,),
            ).fetchone()
            if row is None or json.loads(row["finding"])["change"] != change.model_dump():
                raise Refused(
                    f"recommendation {recommendation_id} does not propose this change now"
                )
        blocking = conn.execute(
            "SELECT id FROM actions WHERE target = ? AND state IN (?, ?, ?, ?)",
            (change.target, *TRANSITIONS),
        ).fetchone()
        if blocking:
            raise Refused(f"action {blocking['id']} is already open on {change.target}")
        action_id = conn.execute(
            "INSERT INTO actions (state, target, change, observed, digest, proposed_by, proposed_at,"
            " recommendation_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                State.PROPOSED,
                change.target,
                change.model_dump_json(),
                observed.model_dump_json(),
                digest(change, observed),
                actor,
                utc_text(now),
                recommendation_id,
            ),
        ).lastrowid
        log(conn, now, actor, State.PROPOSED, change.target, action_id)
    return get(conn, action_id)


def approve(
    conn: sqlite3.Connection, action_id: int, seen_digest: str, actor: str, now: datetime
) -> Action:
    """`seen_digest` is the digest shown to the engineer; approving anything else is refused."""
    return _move(conn, action_id, State.APPROVED, actor, now, seen_digest=seen_digest)


def reject(
    conn: sqlite3.Connection, action_id: int, seen_digest: str, actor: str, now: datetime
) -> Action:
    return _move(conn, action_id, State.REJECTED, actor, now, seen_digest=seen_digest)


def advance(
    conn: sqlite3.Connection, action_id: int, to: State, now: datetime, detail: str | None = None
) -> Action:
    """Every step that is not an engineer's decision or a claim: verifying, verified, rolled_back, failed, expired."""
    if to in (State.APPROVED, State.REJECTED, State.EXECUTING):
        raise ValueError(f"{to} is not an executor step: use approve, reject or claim")
    return _move(conn, action_id, to, "executor", now, detail)


def claim(conn: sqlite3.Connection, now: datetime) -> Action | None:
    """Expire old approvals, then take the oldest approved action. None while another is still in progress."""
    with transaction(conn):
        cutoff = utc_text(now - APPROVAL_TTL)
        for row in conn.execute(
            "SELECT * FROM actions WHERE state = ? AND approved_at <= ?", (State.APPROVED, cutoff)
        ).fetchall():
            _set_state(conn, row, State.EXPIRED, "executor", now, "approval not executed in time")
        busy = conn.execute(
            "SELECT 1 FROM actions WHERE state IN (?, ?)", (State.EXECUTING, State.VERIFYING)
        ).fetchone()
        row = conn.execute(
            "SELECT * FROM actions WHERE state = ? ORDER BY approved_at, id LIMIT 1",
            (State.APPROVED,),
        ).fetchone()
        if busy or row is None:
            return None
        _set_state(conn, row, State.EXECUTING, "executor", now, f"approved by {row['approved_by']}")
    return get(conn, row["id"])


def get(conn: sqlite3.Connection, action_id: int) -> Action:
    return _action(_row(conn, action_id))


def list_actions(conn: sqlite3.Connection) -> list[Action]:
    """Newest first."""
    return [_action(r) for r in conn.execute("SELECT * FROM actions ORDER BY id DESC")]


def list_activity(conn: sqlite3.Connection) -> list[Activity]:
    """Newest first."""
    return [Activity(**r) for r in conn.execute("SELECT * FROM activity ORDER BY id DESC")]


def log(
    conn: sqlite3.Connection,
    at: datetime,
    actor: str,
    event: str,
    subject: str,
    action_id: int | None = None,
    detail: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO activity (at, actor, event, subject, action_id, detail) VALUES (?, ?, ?, ?, ?, ?)",
        (utc_text(at), actor, event, subject, action_id, detail),
    )


def _move(
    conn: sqlite3.Connection,
    action_id: int,
    to: State,
    actor: str,
    now: datetime,
    detail: str | None = None,
    seen_digest: str | None = None,
) -> Action:
    with transaction(conn):
        row = _row(conn, action_id)
        problem = None
        if to not in TRANSITIONS.get(State(row["state"]), set()):
            problem = f"cannot go from {row['state']} to {to}"
        elif to in (State.APPROVED, State.REJECTED):
            if not is_engineer(actor):
                problem = f"{actor!r} cannot decide on an action: only an engineer can"
            elif seen_digest != row["digest"]:
                problem = "the action shown is not the action stored: reload it and decide again"
        if problem:
            log(conn, now, actor, "refused", row["target"], action_id, problem)
        else:
            _set_state(conn, row, to, actor, now, detail)
    if problem:  # raised after the commit, so the refusal stays in the log
        raise Refused(f"action {action_id}: {problem}")
    return get(conn, action_id)


def _set_state(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    to: State,
    actor: str,
    now: datetime,
    detail: str | None,
) -> None:
    conn.execute("UPDATE actions SET state = ? WHERE id = ?", (to, row["id"]))
    if to is State.APPROVED:
        conn.execute(
            "UPDATE actions SET approved_by = ?, approved_at = ? WHERE id = ?",
            (actor, utc_text(now), row["id"]),
        )
    if to is State.EXECUTING:
        conn.execute("UPDATE actions SET started_at = ? WHERE id = ?", (utc_text(now), row["id"]))
    log(conn, now, actor, to, row["target"], row["id"], detail)


def _row(conn: sqlite3.Connection, action_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone()
    if row is None:
        raise NotFound(f"no action {action_id}")
    return row


def _action(row: sqlite3.Row) -> Action:
    fields = dict(row)
    del fields["target"]
    fields["change"] = json.loads(fields["change"])
    fields["observed"] = json.loads(fields["observed"])
    return Action(**fields)


def utc_text(at: datetime) -> str:
    """Fixed-width UTC, so that text order is time order."""
    return at.astimezone(UTC).isoformat(timespec="microseconds")


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
