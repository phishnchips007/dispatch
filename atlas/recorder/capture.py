"""Capture: record what the endpoints read from a live cluster as a replay bundle.

    uv run python -m atlas.recorder capture <dir> --hardware "2 x g6.xlarge (NVIDIA L4)" [--account-id <id>]

Reads as atlas-reader through the same settings as live mode (source deploy/.session.env). It calls each data endpoint
once through a recording wrapper, so the bundle holds exactly what those endpoints read, then scrubs it and refuses to
write a bundle in which an AWS identifier remains. A point-in-time snapshot.
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from atlas import __version__, evaluator
from atlas.api.app import create_app
from atlas.config import Settings
from atlas.sources.base import DataSource, QueryResult
from atlas.sources.replay import (
    MANIFEST,
    QUERIES,
    SCHEMA_VERSION,
    STATE,
    objects_file,
    read_manifest,
)

# The identifiers scripts/verify-session.sh removes: ARNs, EKS endpoints, the account ID. Account IDs are found where AWS
# writes them (ARNs, ECR hosts) or passed with --account-id; only 12-digit runs outside longer hex runs are replaced,
# since an image digest can contain the same digits.
ARN = re.compile(r'arn:aws[a-z-]*:[^" ,]*')
EKS_ENDPOINT = re.compile(r"[a-zA-Z0-9.-]+\.eks\.amazonaws\.com")
ACCOUNT_IN_AWS_NAME = re.compile(
    r"arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:(\d{12}):|(\d{12})\.dkr\.ecr\."
)
TWELVE_DIGITS = re.compile(r"(?<![0-9a-fA-F])\d{12}(?![0-9a-fA-F])")
LEAK = re.compile(
    r"arn:aws|[a-zA-Z0-9.-]+\.eks\.amazonaws\.com|\d{12}\.dkr\.ecr\."
)  # also scanned by a test


class Recording:
    """A DataSource that passes calls through and keeps every object and query result it returned."""

    def __init__(self, source: DataSource, captured_at: datetime):
        self.source, self.captured_at = source, captured_at
        self.objects: dict[str, dict[str, dict]] = {}
        self.queries: dict[str, QueryResult] = {}

    def list(self, kind: str, namespace: str | None = None) -> list[dict]:
        items = self.source.list(kind, namespace)
        kept = self.objects.setdefault(kind, {})
        for o in items:  # pods are read cluster-wide and per namespace: keep each once
            kept[f"{o['metadata'].get('namespace', '')}/{o['metadata']['name']}"] = o
        return items

    def query(self, promql: str) -> QueryResult:
        self.queries[promql] = result = self.source.query(promql)
        return result


def tidy(obj: dict) -> dict:
    """Drop what no view reads (bulk, and churn on every re-record), and container env values, which can hold
    credentials."""
    meta, spec, status = obj.get("metadata", {}), obj.get("spec", {}), obj.get("status", {})
    meta.pop("managedFields", None)
    meta.get("annotations", {}).pop("kubectl.kubernetes.io/last-applied-configuration", None)
    if "containers" in spec:  # a pod
        spec.pop("volumes", None)
        status.pop("initContainerStatuses", None)
        # What rule R3 reads: a crashed server's last words.
        for c in status.get("containerStatuses", []):
            for key in c.keys() - {"name", "ready", "restartCount", "lastState"}:
                del c[key]
    for c in spec.get("containers", []) + spec.get("initContainers", []):
        for e in c.get("env", []):
            if "value" in e:
                e["value"] = "<redacted>"
    return obj


def scrub(texts: dict[str, str], account_ids: set[str]) -> dict[str, str]:
    """Replace ARNs, EKS endpoints and account IDs; raise if any AWS identifier remains."""
    found = {
        a for t in texts.values() for m in ACCOUNT_IN_AWS_NAME.finditer(t) for a in m.groups() if a
    }
    found |= account_ids

    def clean(text: str) -> str:
        text = EKS_ENDPOINT.sub("<eks-endpoint>", ARN.sub("<arn>", text))
        return TWELVE_DIGITS.sub(lambda m: "<account-id>" if m[0] in found else m[0], text)

    out = {name: clean(text) for name, text in texts.items()}
    if leaks := [name for name, text in out.items() if LEAK.search(text)]:
        raise ValueError(f"AWS identifiers remain after scrubbing in {leaks}; bundle not written")
    return out


def capture(
    source: DataSource,
    settings: Settings,
    out: Path,
    manifest: dict,
    account_ids: set[str] = frozenset(),
) -> dict[str, list]:
    """Write a bundle of what every data endpoint read. `manifest` needs at least `hardware`, stated by the operator.
    Returns each endpoint's response, which a replay of the bundle must reproduce."""
    recording = Recording(source, datetime.now(UTC))
    app = create_app(settings, recording)
    client = TestClient(app)
    responses = {}
    for route in [
        r.path
        for r in app.routes
        if r.path.startswith("/api/") and r.path != "/api/meta" and "GET" in r.methods
    ]:
        response = client.get(route)
        responses[route] = body = response.json()
        if response.status_code != 200:
            raise RuntimeError(f"{route} returned {response.status_code}: {body.get('detail')}")
    evaluator.read(recording, [], recording.captured_at)  # so the rules can be rerun on the bundle

    manifest = manifest | {
        "schema_version": SCHEMA_VERSION,
        "captured_at": recording.captured_at.isoformat(),
        "cluster": settings.cluster or "unknown",
        "versions": {"atlas": __version__} | manifest.get("versions", {}),
    }
    files = {
        objects_file(kind): [tidy(o) for o in kept.values()]
        for kind, kept in recording.objects.items()
    }
    files |= {f"{name}.json": responses[f"/api/{name}"] for name in STATE}
    files |= {QUERIES: recording.queries, MANIFEST: manifest}
    texts = scrub(
        {name: json.dumps(data, indent=1, sort_keys=True) + "\n" for name, data in files.items()},
        account_ids,
    )

    (out / "objects").mkdir(parents=True, exist_ok=True)
    for name, text in texts.items():
        (out / name).write_text(text)
    read_manifest(out)  # the bundle must be one replay accepts
    return responses
