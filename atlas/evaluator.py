"""One evaluation: read the cluster, run every rule, store what they found.

If Kubernetes cannot be read this raises and nothing is stored. If Prometheus cannot, its rules report `unknown`.
"""

import sqlite3
from datetime import datetime

from atlas.domain.recommendations import Finding
from atlas.domain.schemas import BenchmarkConfig
from atlas.rules import engine
from atlas.sources.base import DataSource, query_all
from atlas.store.recommendations import record

WINDOWS = {rule: engine.window(rule) for rule in engine.THRESHOLDS}


def read(source: DataSource, benchmarks: list[BenchmarkConfig], now: datetime) -> engine.Snapshot:
    return engine.Snapshot(
        objects={kind: source.list(kind) for kind in engine.KINDS},
        results=query_all(source, engine.QUERIES),
        benchmarks=benchmarks,
        now=now,
    )


def evaluate(
    source: DataSource, conn: sqlite3.Connection, benchmarks: list[BenchmarkConfig], now: datetime
) -> list[Finding]:
    findings = engine.evaluate(read(source, benchmarks, now))
    record(conn, findings, WINDOWS, now)
    return findings
