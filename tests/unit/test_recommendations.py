"""Mocked: how a recommendation opens, clears and becomes an action."""

from datetime import UTC, datetime, timedelta

import pytest

from atlas import evaluator
from atlas.domain.actions import Observed, ScaleServing, State
from atlas.domain.recommendations import Finding
from atlas.sources.base import KubernetesUnavailable, PrometheusUnavailable
from atlas.store import actions
from atlas.store import recommendations as recs

START = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
OUT = ScaleServing(deployment="llm", replicas=2)
OBSERVED = Observed(before={"replicas": 1}, versions={"deployment/llm": "u/1"})
WINDOWS = {"R2-out": timedelta(minutes=5)}


def finding(status="firing", problem="slow", change=OUT):
    return Finding(
        rule="R2-out", target="deployment/llm", status=status, problem=problem, change=change
    )


@pytest.fixture
def conn(tmp_path):
    return actions.connect(tmp_path / "atlas.db")


def at(minutes):
    return START + timedelta(minutes=minutes)


def play(conn, steps):
    """steps: (minute, finding or None for 'condition false')."""
    for minute, f in steps:
        recs.record(conn, [f] if f else [], WINDOWS, at(minute))
    return recs.list_recommendations(conn)


def test_one_recommendation_stays_open_and_keeps_the_latest_evidence(conn):
    [rec] = play(conn, [(0, finding()), (1, finding(problem="slower"))])
    assert (rec.opened_at, rec.checked_at) == (at(0), at(1))
    assert rec.finding.problem == "slower"
    assert [a.event for a in actions.list_activity(conn)] == ["recommendation opened"]


def test_it_clears_only_after_the_condition_is_false_for_the_window(conn):
    assert play(conn, [(0, finding()), (1, None), (5.9, None)])[0].cleared_at is None
    assert play(conn, [(6, None)])[0].cleared_at == at(6)
    assert actions.list_activity(conn)[0].event == "recommendation cleared"


@pytest.mark.parametrize("interruption", [finding(), finding("unknown")])
def test_firing_or_missing_data_restarts_the_clearing_time(conn, interruption):
    steps = [(0, finding()), (1, None), (4, interruption), (5, None), (9, None)]
    assert play(conn, steps)[0].cleared_at is None
    assert play(conn, [(10, None)])[0].cleared_at == at(10)


def test_unknown_opens_nothing(conn):
    assert play(conn, [(0, finding("unknown"))]) == []


def test_it_opens_again_as_a_new_one(conn):
    result = play(conn, [(0, finding()), (1, None), (6, None), (7, finding())])
    assert [r.cleared_at for r in result] == [None, at(6)]


def test_whether_it_holds_needs_a_recent_check(conn):
    [rec] = play(conn, [(0, finding())])
    assert recs.holds(rec, at(1)) is True
    assert recs.holds(rec, at(3)) is None
    [rec] = play(conn, [(3, None)])
    assert recs.holds(rec, at(3)) is False


def test_an_action_must_match_what_the_recommendation_says_now(conn):
    [rec] = play(conn, [(0, finding())])
    action = actions.propose(conn, OUT, OBSERVED, "rule:R2-out", at(0), rec.id)
    assert action.recommendation_id == rec.id
    actions.reject(conn, action.id, action.digest, "ali", at(0))
    play(conn, [(1, finding(change=None))])
    with pytest.raises(actions.Refused):
        actions.propose(conn, OUT, OBSERVED, "rule:R2-out", at(1), rec.id)
    with pytest.raises(actions.Refused):
        actions.propose(conn, OUT, OBSERVED, "rule:R2-out", at(1), 99)
    assert [a.state for a in actions.list_actions(conn)] == [State.REJECTED]


class Source:
    captured_at = None

    def __init__(self, broken=None):
        self.broken = broken

    def list(self, kind, namespace=None):
        if self.broken == "kubernetes":
            raise KubernetesUnavailable("down")
        return []

    def query(self, promql):
        raise PrometheusUnavailable("down")


def test_an_unreadable_cluster_clears_nothing(conn):
    play(conn, [(0, finding())])
    with pytest.raises(KubernetesUnavailable):
        evaluator.evaluate(Source("kubernetes"), conn, [], at(9))
    assert recs.list_recommendations(conn)[0].clear_since is None


def test_every_rule_has_a_window():
    assert set(evaluator.WINDOWS) == {"R1", "R2-out", "R2-in", "R3", "R4"}
