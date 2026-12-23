"""Mocked: the action workflow and activity log on a temporary SQLite file."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import TypeAdapter, ValidationError

from atlas.domain.actions import (
    APPROVAL_TTL,
    TRANSITIONS,
    Change,
    Observed,
    ScaleServing,
    SetQueueGpuQuota,
    SetWorkloadPriority,
    State,
    digest,
)
from atlas.store import actions as store

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
SCALE = ScaleServing(deployment="bench-fp8", replicas=2)
SEEN = Observed(before={"replicas": 1}, versions={"deployment/bench-fp8": "100"})

# How to reach each state from `proposed`, through the public functions only.
PATHS = {
    State.PROPOSED: [],
    State.APPROVED: ["approve"],
    State.REJECTED: ["reject"],
    State.EXPIRED: [State.EXPIRED],
    State.EXECUTING: ["approve", "claim"],
    State.VERIFYING: ["approve", "claim", State.VERIFYING],
    State.VERIFIED: ["approve", "claim", State.VERIFYING, State.VERIFIED],
    State.ROLLED_BACK: ["approve", "claim", State.VERIFYING, State.ROLLED_BACK],
    State.FAILED: ["approve", "claim", State.FAILED],
}


@pytest.fixture
def conn(tmp_path):
    conn = store.connect(tmp_path / "state" / "atlas.db")
    yield conn
    conn.close()


def propose(conn, change=SCALE, actor="rule:R2"):
    return store.propose(conn, change, SEEN, actor, NOW)


def step(conn, action, name):
    if name == "approve":
        return store.approve(conn, action.id, action.digest, "ali", NOW)
    if name == "reject":
        return store.reject(conn, action.id, action.digest, "ali", NOW)
    if name == "claim":
        return store.claim(conn, NOW)
    return store.advance(conn, action.id, name, NOW)


def in_state(conn, state):
    action = propose(conn)
    for name in PATHS[state]:
        action = step(conn, action, name)
    assert action.state is state
    return action


def test_state_machine_is_the_one_in_the_adr():
    allowed = {(a.value, b.value) for a, targets in TRANSITIONS.items() for b in targets}
    assert allowed == {
        ("proposed", "approved"),
        ("proposed", "rejected"),
        ("proposed", "expired"),
        ("approved", "executing"),
        ("approved", "rejected"),
        ("approved", "expired"),
        ("executing", "verifying"),
        ("executing", "failed"),
        ("verifying", "verified"),
        ("verifying", "rolled_back"),
        ("verifying", "failed"),
    }


@pytest.mark.parametrize(
    ("start", "to"),
    [
        (a, b)
        for a in State
        for b in State
        if b not in TRANSITIONS.get(a, set()) and b not in (State.PROPOSED, State.EXECUTING)
    ],
)
def test_every_illegal_transition_is_refused_and_logged(conn, start, to):
    action = in_state(conn, start)
    name = {State.APPROVED: "approve", State.REJECTED: "reject"}.get(to, to)
    with pytest.raises(store.Refused, match=f"cannot go from {start} to {to}"):
        step(conn, action, name)
    assert store.get(conn, action.id) == action
    assert store.list_activity(conn)[0].event == "refused"


@pytest.mark.parametrize("state", [s for s in State if s is not State.APPROVED])
def test_only_an_approved_action_can_be_claimed(conn, state):
    in_state(conn, state)
    assert store.claim(conn, NOW) is None


def test_activity_names_who_did_what(conn):
    in_state(conn, State.ROLLED_BACK)
    log = [(a.actor, a.event, a.subject, a.action_id) for a in reversed(store.list_activity(conn))]
    assert log == [
        ("rule:R2", "proposed", "deployment/bench-fp8", 1),
        ("ali", "approved", "deployment/bench-fp8", 1),
        ("executor", "executing", "deployment/bench-fp8", 1),
        ("executor", "verifying", "deployment/bench-fp8", 1),
        ("executor", "rolled_back", "deployment/bench-fp8", 1),
    ]


def test_approval_must_name_the_stored_change(conn):
    action = propose(conn)
    other = digest(ScaleServing(deployment="bench-fp8", replicas=0), SEEN)
    with pytest.raises(store.Refused, match="not the action stored"):
        store.approve(conn, action.id, other, "ali", NOW)
    assert store.get(conn, action.id).state is State.PROPOSED


@pytest.mark.parametrize("actor", ["", "  ", "executor", "rule:R2"])
def test_only_an_engineer_approves(conn, actor):
    action = propose(conn)
    with pytest.raises(store.Refused, match="only an engineer"):
        store.approve(conn, action.id, action.digest, actor, NOW)


def test_digest_covers_the_change_and_the_observed_state():
    base = digest(SCALE, SEEN)
    assert base == digest(SCALE.model_copy(), SEEN.model_copy())
    assert base != digest(ScaleServing(deployment="bench-fp8", replicas=1), SEEN)
    assert base != digest(SCALE, SEEN.model_copy(update={"before": {"replicas": 0}}))
    assert base != digest(SCALE, SEEN.model_copy(update={"versions": {}}))


def test_approval_expires_unexecuted(conn):
    action = in_state(conn, State.APPROVED)
    assert store.claim(conn, NOW + APPROVAL_TTL) is None
    assert store.get(conn, action.id).state is State.EXPIRED


def test_approval_is_valid_until_it_expires(conn):
    in_state(conn, State.APPROVED)
    claimed = store.claim(conn, NOW + APPROVAL_TTL - timedelta(seconds=1))
    assert claimed.state is State.EXECUTING and claimed.approved_by == "ali"


def test_one_open_action_per_target(conn):
    first = propose(conn)
    with pytest.raises(store.Refused, match="action 1 is already open"):
        propose(conn, ScaleServing(deployment="bench-fp8", replicas=0))
    step(conn, first, "reject")
    assert propose(conn).id == 2


def test_one_action_runs_at_a_time(conn):
    first = in_state(conn, State.APPROVED)
    second = propose(conn, SetWorkloadPriority(job="train", priority_class="serving-high"))
    step(conn, second, "approve")
    assert store.claim(conn, NOW).id == first.id
    assert store.claim(conn, NOW) is None
    store.advance(conn, first.id, State.FAILED, NOW, "conflict")
    assert store.claim(conn, NOW).id == second.id


def test_two_processes_cannot_claim_the_same_action(conn, tmp_path):
    in_state(conn, State.APPROVED)

    def claim(_):
        other = store.connect(tmp_path / "state" / "atlas.db")
        try:
            return store.claim(other, NOW)
        finally:
            other.close()

    with ThreadPoolExecutor(8) as pool:
        claimed = [a for a in pool.map(claim, range(8)) if a]
    assert len(claimed) == 1


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE activity SET actor = 'someone else'",
        "DELETE FROM activity",
        "INSERT OR REPLACE INTO activity (id, at, actor, event, subject) VALUES (1, '', '', '', '')",
        "UPDATE actions SET change = '{}'",
        "UPDATE actions SET observed = '{}'",
        "UPDATE actions SET digest = ''",
        "DELETE FROM actions",
    ],
)
def test_history_cannot_be_rewritten(conn, statement):
    action = propose(conn)
    log = store.list_activity(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(statement)
    assert store.get(conn, action.id) == action
    assert store.list_activity(conn) == log


def test_state_survives_a_restart(conn, tmp_path):
    action = in_state(conn, State.VERIFYING)
    again = store.connect(tmp_path / "state" / "atlas.db")
    assert store.get(again, action.id) == action
    again.close()


def test_unknown_action(conn):
    with pytest.raises(LookupError):
        store.get(conn, 99)


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "delete_job", "job": "train"},
        {"kind": "scale_serving", "deployment": "bench-fp8", "replicas": -1},
        {"kind": "scale_serving", "deployment": "bench-fp8", "replicas": "2"},
        {"kind": "scale_serving", "deployment": "../secrets", "replicas": 1},
        {"kind": "scale_serving", "deployment": "bench-fp8", "replicas": 1, "image": "x"},
        {"kind": "set_queue_gpu_quota", "serving": 2},
        {"kind": "set_workload_priority", "job": "train", "priority_class": "system-critical"},
    ],
)
def test_nothing_outside_the_catalogue_validates(change):
    with pytest.raises(ValidationError):
        TypeAdapter(Change).validate_python(change)


@pytest.mark.parametrize(
    "change",
    [
        SCALE,
        SetQueueGpuQuota(serving=0, batch=2),
        SetWorkloadPriority(job="train", priority_class="batch-low"),
    ],
)
def test_every_catalogued_change_round_trips(conn, change):
    assert propose(conn, change).change == change
