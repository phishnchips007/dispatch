"""FastAPI application entry point. It reads the cluster and records proposals and approvals; only the executor,
another process with another identity, changes the cluster (ADR-0001)."""

import logging
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from atlas import __version__, evaluator
from atlas.config import Mode, Settings, load_settings
from atlas.domain import fleet, serving
from atlas.domain.actions import Action, Activity, is_engineer
from atlas.domain.benchmarks import build_benchmarks
from atlas.domain.queues import build_queues
from atlas.domain.recommendations import Recommendation
from atlas.domain.schemas import (
    BenchmarkConfig,
    Decision,
    Meta,
    Node,
    Proposal,
    Queue,
    Serving,
    Workload,
)
from atlas.domain.workloads import build_workloads
from atlas.executor import catalogue
from atlas.sources.base import DataSource, KubernetesUnavailable, query_all
from atlas.sources.benchmarks import read_runs
from atlas.sources.live import connect
from atlas.sources.replay import ReplaySource
from atlas.store import actions as store
from atlas.store import recommendations

PAGE = Path(__file__).with_name("page.html")
EVALUATE_EVERY_S = 30


def open_source(settings: Settings) -> DataSource | None:
    if settings.mode is Mode.LIVE:
        return connect(settings.kubeconfig, settings.prometheus_url)
    return ReplaySource(settings.replay_bundle) if settings.replay_bundle else None


def create_app(settings: Settings | None = None, source: DataSource | None = None) -> FastAPI:
    settings = settings or load_settings()
    source = source or open_source(settings)

    def evaluate_rules(stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                with closing(store.connect(settings.state)) as conn:
                    evaluator.evaluate(source, conn, benchmarks(), now())
            except Exception:  # keep trying; meanwhile the executor refuses what nobody has checked
                logging.exception("rules not evaluated")
            stop.wait(EVALUATE_EVERY_S)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = threading.Event()
        if settings.mode is Mode.LIVE:
            threading.Thread(target=evaluate_rules, args=(stop,), daemon=True).start()
        yield
        stop.set()

    app = FastAPI(title="Atlas", version=__version__, lifespan=lifespan)

    def need_source() -> DataSource:
        if source is None:
            raise HTTPException(503, "no data: set ATLAS_REPLAY_BUNDLE, or ATLAS_MODE=live")
        return source

    def now() -> datetime:
        """A snapshot (a replay bundle, or a capture in progress) is judged at its capture time, so recorded values are
        not all reported stale and a capture answers exactly as its replay will."""
        return source.captured_at or datetime.now(UTC)

    @app.exception_handler(KubernetesUnavailable)
    def kubernetes_unavailable(request: Request, exc: KubernetesUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(store.Refused)
    @app.exception_handler(catalogue.ClusterError)
    def refused(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(store.NotFound)
    def not_found(request: Request, exc: store.NotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    def saved(name: str, read: Callable) -> Any:
        """From the store, or in replay what the store held when the bundle was recorded."""
        if settings.mode is Mode.LIVE:
            with closing(store.connect(settings.state)) as conn:
                return read(conn)
        recorded = need_source().state(name)
        if recorded is None:
            raise HTTPException(404, f"this recording holds no {name}")
        return recorded

    def engineer() -> str:
        if settings.mode is Mode.REPLAY:
            raise HTTPException(409, "replay: no changes")
        if not is_engineer(settings.actor or ""):
            raise HTTPException(403, "set ATLAS_ACTOR to your name to propose or approve")
        return settings.actor

    Engineer = Annotated[str, Depends(engineer)]

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(PAGE)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "mode": settings.mode.value, "version": __version__}

    @app.get("/api/meta")
    def meta() -> Meta:
        s = need_source()
        if settings.mode is Mode.REPLAY:  # replay sources carry their manifest and capture time
            label = f"Recorded {s.captured_at:%Y-%m-%d} on {s.manifest['hardware']}"
            return Meta(
                mode=settings.mode,
                source_label=label,
                captured_at=s.captured_at,
                prometheus="recorded",
                actor=None,
            )
        prometheus = "reachable" if query_all(s, ["vector(1)"]) else "unreachable"
        return Meta(
            mode=settings.mode,
            source_label=f"Live · {settings.cluster or 'cluster'}",
            captured_at=None,
            prometheus=prometheus,
            actor=settings.actor,
        )

    @app.get("/api/fleet")
    def fleet_view() -> list[Node]:
        s = need_source()
        nodes, pods = s.list("nodes"), s.list("pods")
        return fleet.build_fleet(nodes, pods, query_all(s, fleet.QUERIES), now())

    @app.get("/api/serving")
    def serving_view() -> list[Serving]:
        s, ns = need_source(), serving.NAMESPACE
        objects = s.list("deployments", ns), s.list("pods", ns), s.list("services", ns)
        return serving.build_serving(*objects, query_all(s, serving.QUERIES), now())

    @app.get("/api/workloads")
    def workloads() -> list[Workload]:
        s = need_source()
        return build_workloads(s.list("workloads"), s.list("pods"))

    @app.get("/api/queues")
    def queues() -> list[Queue]:
        return build_queues(need_source().list("clusterqueues"), now())

    @app.get("/api/benchmarks")
    def benchmarks() -> list[BenchmarkConfig]:
        """Recorded benchmark runs; Atlas never starts one. No results directory: an empty list."""
        return build_benchmarks(read_runs(settings.benchmarks_dir))

    @app.get("/api/recommendations")
    def list_recommendations() -> list[Recommendation]:
        return saved("recommendations", recommendations.list_recommendations)

    @app.get("/api/actions")
    def list_actions() -> list[Action]:
        return saved("actions", store.list_actions)

    @app.get("/api/activity")
    def list_activity() -> list[Activity]:
        return saved("activity", store.list_activity)

    @app.post("/api/actions", status_code=201)
    def propose(proposal: Proposal, actor: Engineer) -> Action:
        """Reads the target as atlas-reader, so the approval covers its state as well as the change."""
        change, kube = proposal.change, need_source().kube
        observed = catalogue.observe(kube, change)
        if problem := catalogue.precondition_problem(kube, change, observed):
            raise store.Refused(problem)
        with closing(store.connect(settings.state)) as conn:
            return store.propose(conn, change, observed, actor, now(), proposal.recommendation_id)

    @app.post("/api/actions/{action_id}/approve")
    def approve(action_id: int, decision: Decision, actor: Engineer) -> Action:
        with closing(store.connect(settings.state)) as conn:
            return store.approve(conn, action_id, decision.digest, actor, now())

    @app.post("/api/actions/{action_id}/reject")
    def reject(action_id: int, decision: Decision, actor: Engineer) -> Action:
        with closing(store.connect(settings.state)) as conn:
            return store.reject(conn, action_id, decision.digest, actor, now())

    return app


app = create_app()
