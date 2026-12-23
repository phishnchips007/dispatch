"""Answers DataSource calls from a recorded bundle. Holds no HTTP client, so it cannot reach a cluster.

Bundle layout:

    manifest.json          {"schema_version", "captured_at", "cluster", "hardware", "versions"}
    objects/<kind>.json    list of Kubernetes objects, one file per kind in KINDS
    queries.json           {"<promql>": <QueryResult>}
    <name>.json            what /api/<name> answered, for each name in STATE

Files are read on each call: bundles are small and this keeps the source stateless.
"""

import json
from datetime import datetime
from pathlib import Path

from atlas.sources.base import QueryResult, check_kind

SCHEMA_VERSION = 1
MANIFEST, QUERIES = "manifest.json", "queries.json"
STATE = ("recommendations", "actions", "activity")
MANIFEST_KEYS = {"schema_version", "captured_at", "cluster", "hardware", "versions"}


class BundleError(ValueError):
    pass


class ReplaySource:
    def __init__(self, bundle: Path):
        self.bundle = Path(bundle)
        self.manifest = read_manifest(self.bundle)

    @property
    def captured_at(self) -> datetime:
        return datetime.fromisoformat(self.manifest["captured_at"])

    def state(self, name: str) -> list[dict] | None:
        """None: the bundle did not record it, which is not the same as nothing having happened."""
        path = self.bundle / f"{name}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def list(self, kind: str, namespace: str | None = None) -> list[dict]:
        check_kind(kind)
        path = self.bundle / objects_file(kind)
        objects = json.loads(path.read_text()) if path.exists() else []
        if namespace is None:
            return objects
        return [o for o in objects if o.get("metadata", {}).get("namespace") == namespace]

    def query(self, promql: str) -> QueryResult:
        """A query the bundle did not record returns no samples, which views show as `missing`."""
        path = self.bundle / QUERIES
        queries = json.loads(path.read_text()) if path.exists() else {}
        return queries.get(promql, [])


def objects_file(kind: str) -> str:
    return f"objects/{kind}.json"


def read_manifest(bundle: Path) -> dict:
    """Refuse a bundle this version cannot read, rather than show it wrongly."""
    path = bundle / MANIFEST
    if not path.exists():
        raise BundleError(f"{bundle} is not a replay bundle: no manifest.json")
    manifest = json.loads(path.read_text())
    if missing := MANIFEST_KEYS - manifest.keys():
        raise BundleError(f"{path} lacks {sorted(missing)}")
    if manifest["schema_version"] != SCHEMA_VERSION:
        raise BundleError(
            f"bundle schema version {manifest['schema_version']} is not supported "
            f"(this Atlas reads version {SCHEMA_VERSION})"
        )
    return manifest
