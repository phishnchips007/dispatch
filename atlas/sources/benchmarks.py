"""Reads benchmark run directories written by scripts/run-benchmarks.py.

Live reads ATLAS_BENCHMARKS_DIR; replay reads `benchmarks/` inside the bundle. Files are read, never changed.
"""

import json
from pathlib import Path

FILES = {"manifest": "manifest.json", "result": "result.json", "result_failed": "result-failed.json",
         "window": "window.json"}  # fmt: skip


def read_runs(root: Path | None) -> list[dict]:
    """One dict per run directory under `root/runs` that has a manifest. No directory, no runs."""
    if root is None or not (root / "runs").is_dir():
        return []
    runs = []
    for run_dir in sorted((root / "runs").iterdir()):
        if not (run_dir / FILES["manifest"]).exists():
            continue
        files = {key: run_dir / name for key, name in FILES.items()}
        runs.append(
            {"path": run_dir.relative_to(root).as_posix()}
            | {key: json.loads(p.read_text()) if p.exists() else None for key, p in files.items()}
        )
    return runs
