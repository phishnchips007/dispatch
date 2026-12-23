"""The demo: committed recordings side by side, each the normal app in replay mode at its own address.

uv run uvicorn atlas.api.demo:app --port 8000
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from atlas.api.app import create_app
from atlas.config import Mode, Settings

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "evidence/2026-12-23T030020Z-live-scenarios"
RECORDINGS = {  # in the order DEMO.md walks through them
    "an overcrowded GPU": SCENARIOS / "4-latency-under-load",
    "a fix that failed": SCENARIOS / "8-failed-scale-out",
    "a GPU doing nothing": SCENARIOS / "5-idle-gpu",
    "a job sent away twice": SCENARIOS / "1-repeated-evictions",
    "a job that has to wait": ROOT / "tests/fixtures/live/2026-12-21-pending/capacity",
}
# The capacity that the scale-out recommendation cites was measured in this earlier session.
BENCHMARKS = ROOT / "evidence/2026-12-22T010622Z-live-benchmarks/bundle/benchmarks"

app = FastAPI(title="Atlas demo")


@app.get("/", include_in_schema=False)
def first() -> RedirectResponse:
    return RedirectResponse(f"/{next(iter(RECORDINGS.values())).name}/")


@app.get("/api/recordings")
def recordings() -> list[dict[str, str]]:
    return [{"id": bundle.name, "title": title} for title, bundle in RECORDINGS.items()]


for path in RECORDINGS.values():
    settings = Settings(Mode.REPLAY, replay_bundle=path, benchmarks_dir=BENCHMARKS)
    app.mount(f"/{path.name}", create_app(settings))
