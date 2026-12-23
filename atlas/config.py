"""Runtime settings, read once from the environment."""

import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

DEFAULT_STATE = Path(".atlas/atlas.db")


class Mode(StrEnum):
    """Live reads a real cluster; replay reads recorded bundles and never touches a cluster (ADR-0007)."""

    LIVE = "live"
    REPLAY = "replay"


@dataclass(frozen=True)
class Settings:
    mode: Mode
    # Live only. Deliberately no executor kubeconfig: the API reads as atlas-reader and nothing else.
    kubeconfig: Path | None = None
    prometheus_url: str | None = None
    cluster: str | None = None  # for the live source label; deploy/connect.sh writes it
    state: Path | None = None  # actions, approvals and activity, shared with the executor
    actor: str | None = None  # the engineer proposing and approving (ATLAS_ACTOR)
    # Replay only. Without one, data endpoints answer 503 naming this setting.
    replay_bundle: Path | None = None
    # Benchmark results: ATLAS_BENCHMARKS_DIR in live mode, `benchmarks/` in a replay bundle.
    benchmarks_dir: Path | None = None


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """Replay is the default so that nothing reaches a cluster unless live mode is asked for explicitly."""
    env = os.environ if env is None else env
    raw = env.get("ATLAS_MODE", Mode.REPLAY.value).strip().lower()
    try:
        mode = Mode(raw)
    except ValueError:
        raise ValueError(f"ATLAS_MODE must be 'live' or 'replay', got {raw!r}") from None
    if mode is Mode.REPLAY:
        bundle = env.get("ATLAS_REPLAY_BUNDLE")
        if not bundle:
            return Settings(mode)
        return Settings(
            mode, replay_bundle=Path(bundle), benchmarks_dir=Path(bundle) / "benchmarks"
        )
    missing = [k for k in ("ATLAS_KUBECONFIG", "ATLAS_PROMETHEUS_URL") if not env.get(k)]
    if missing:
        raise ValueError(f"live mode needs {', '.join(missing)}: source deploy/.session.env")
    benchmarks = env.get("ATLAS_BENCHMARKS_DIR")
    return Settings(
        mode,
        Path(env["ATLAS_KUBECONFIG"]),
        env["ATLAS_PROMETHEUS_URL"],
        env.get("ATLAS_CLUSTER"),
        benchmarks_dir=Path(benchmarks) if benchmarks else None,
        state=Path(env.get("ATLAS_STATE", DEFAULT_STATE)),
        actor=env.get("ATLAS_ACTOR"),
    )
