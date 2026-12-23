"""Carries out approved actions: check, write, verify, and undo if verification fails."""

import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx2 as httpx

from atlas.domain.actions import Action, State
from atlas.executor.catalogue import (
    RETRY_S,
    WINDOWS,
    ClusterError,
    Unreachable,
    after,
    precondition_problem,
    verify,
    write,
)
from atlas.store import actions as store
from atlas.store import recommendations

# A scale-out asked for by a rule must also end the overload, within this long after its replicas had to be up.
RELIEF = timedelta(minutes=10)


def utcnow() -> datetime:
    return datetime.now(UTC)


class Executor:
    def __init__(
        self,
        conn: sqlite3.Connection,
        kube: httpx.Client,
        windows: dict[str, timedelta] = WINDOWS,
        now: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.conn, self.kube, self.windows, self.now, self.sleep = conn, kube, windows, now, sleep

    def resume(self) -> None:
        """After a restart, finish what was in progress. A change that is not fully in place is undone."""
        for action in store.list_actions(self.conn):
            if action.state is State.EXECUTING:
                action = self._advance(action, State.VERIFYING, "executor restarted")
            if action.state is State.VERIFYING:
                self._watch(action)

    def run_next(self) -> Action | None:
        """Carry out the oldest approved action, if there is one, to its final state."""
        action = store.claim(self.conn, self.now())
        if action is None:
            return None
        before, new = action.observed.before, after(action.change)
        try:
            problem = self._recommendation_problem(action) or precondition_problem(
                self.kube, action.change, action.observed
            )
        except ClusterError as e:
            problem = str(e)
        if problem:
            return self._advance(action, State.FAILED, f"nothing changed: {problem}")
        try:
            write(self.kube, action.change, before, new, self.sleep)
        except ClusterError as e:
            return self._undo(action, str(e), State.FAILED)
        return self._watch(self._advance(action, State.VERIFYING, f"{before} -> {new}"))

    def _watch(self, action: Action) -> Action:
        deadline = action.started_at + self.windows[action.change.kind]
        while True:
            try:
                worked, seen = verify(self.kube, action)
            except Unreachable as e:
                worked, seen = False, str(e)
            except ClusterError as e:
                return self._undo(action, str(e), State.ROLLED_BACK)
            if worked and self._overload_remains(action):
                worked, seen = False, f"{seen}, but the overload it was meant to end is still there"
                deadline = action.started_at + self.windows[action.change.kind] + RELIEF
            if worked:
                return self._advance(action, State.VERIFIED, seen)
            if self.now() >= deadline:
                return self._undo(action, f"not verified in time: {seen}", State.ROLLED_BACK)
            self.sleep(RETRY_S)

    def _recommendation_problem(self, action: Action) -> str | None:
        if action.recommendation_id is None:
            return None
        rec = recommendations.get(self.conn, action.recommendation_id)
        holds = recommendations.holds(rec, self.now())
        if holds is None:
            return f"nobody has checked rule {rec.finding.rule} since {rec.checked_at:%H:%M:%S} UTC"
        return None if holds else f"rule {rec.finding.rule} no longer fires"

    def _overload_remains(self, action: Action) -> bool:
        if action.recommendation_id is None:
            return False
        rec = recommendations.get(self.conn, action.recommendation_id)
        # Not checked lately counts as remaining: an unproven result is rolled back at the end.
        return rec.finding.rule == "R2-out" and recommendations.holds(rec, self.now()) is not False

    def _undo(self, action: Action, why: str, end: State) -> Action:
        before = action.observed.before
        try:
            write(self.kube, action.change, after(action.change), before, self.sleep)
        except ClusterError as e:
            return self._advance(
                action, State.FAILED, f"{why}; undo failed, check the target by hand: {e}"
            )
        return self._advance(action, end, f"{why}; {before} in place")

    def _advance(self, action: Action, to: State, detail: str) -> Action:
        return store.advance(self.conn, action.id, to, self.now(), detail)
