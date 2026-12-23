"""The demo as plain files, for GitHub Pages: the page, and every answer its API gives for each recording.

uv run python -m atlas.api.static_site _site
"""

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from atlas.api.demo import RECORDINGS, app

PATHS = [
    "meta",
    "fleet",
    "workloads",
    "serving",
    "benchmarks",
    "recommendations",
    "actions",
    "activity",
]


def build(out: Path) -> None:
    client = TestClient(app)
    ids = [bundle.name for bundle in RECORDINGS.values()]
    files = {"api/recordings": "/api/recordings"}
    for name in ids:
        files[f"{name}/index.html"] = f"/{name}/"
        files |= {f"{name}/api/{path}": f"/{name}/api/{path}" for path in PATHS}
    for file, url in files.items():
        (out / file).parent.mkdir(parents=True, exist_ok=True)
        (out / file).write_bytes(client.get(url).content)  # an error keeps its message
    (out / "index.html").write_text(
        f'<!doctype html><title>Dispatch</title><meta http-equiv="refresh" content="0; url={ids[0]}/">'
        f'<a href="{ids[0]}/">Open Dispatch</a>\n'
    )


if __name__ == "__main__":
    build(Path(sys.argv[1]))
