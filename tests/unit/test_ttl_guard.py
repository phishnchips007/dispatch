"""Session TTL guard (deploy/terraform/base/ttl_guard). Mocked: no AWS calls."""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest

HANDLER = Path(__file__).resolve().parents[2] / "deploy/terraform/base/ttl_guard/handler.py"
spec = importlib.util.spec_from_file_location("ttl_guard", HANDLER)
ttl_guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ttl_guard)

NOW = 1_800_000_000.0
HOUR = 3600


class Paginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kwargs):
        return self.pages(**kwargs)


class FakeEKS:
    def __init__(self, clusters):
        # clusters: name -> {"tags": {...}, "created": epoch, "nodegroups": {name: desired}}
        self.clusters = clusters
        self.updates = []

    def get_paginator(self, op):
        if op == "list_clusters":
            return Paginator(lambda: [{"clusters": list(self.clusters)}])
        return Paginator(
            lambda clusterName: [{"nodegroups": list(self.clusters[clusterName]["nodegroups"])}]
        )

    def describe_cluster(self, name):
        c = self.clusters[name]
        return {
            "cluster": {"tags": c["tags"], "createdAt": datetime.fromtimestamp(c["created"], UTC)}
        }

    def describe_nodegroup(self, clusterName, nodegroupName):
        desired = self.clusters[clusterName]["nodegroups"][nodegroupName]
        return {
            "nodegroup": {"scalingConfig": {"minSize": 0, "maxSize": 2, "desiredSize": desired}}
        }

    def update_nodegroup_config(self, clusterName, nodegroupName, scalingConfig):
        self.updates.append((clusterName, nodegroupName, scalingConfig))


@pytest.mark.parametrize(
    ("tags", "created", "expired"),
    [
        ({"atlas-session-expires": str(NOW - 1)}, NOW, True),
        ({"atlas-session-expires": str(NOW + HOUR)}, NOW - 100 * HOUR, False),  # tag wins over age
        ({}, NOW - 7 * HOUR, True),  # no tag: 6 h default
        ({}, NOW - 5 * HOUR, False),
        (
            {"atlas-session-expires": "garbage"},
            NOW - 7 * HOUR,
            True,
        ),  # malformed tag falls back to age
    ],
)
def test_is_expired(tags, created, expired):
    assert ttl_guard.is_expired(tags, created, NOW, default_ttl_hours=6) is expired


def test_scales_only_expired_atlas_node_groups():
    eks = FakeEKS(
        {
            "atlas": {
                "tags": {"project": "atlas", "atlas-session-expires": str(NOW - 1)},
                "created": NOW - HOUR,
                "nodegroups": {"gpu-1": 2, "system-1": 1, "already-zero": 0},
            },
            "other": {
                "tags": {"project": "other"},
                "created": NOW - 100 * HOUR,
                "nodegroups": {"w": 2},
            },
            "untagged": {"tags": {}, "created": NOW - 100 * HOUR, "nodegroups": {"w": 2}},
        }
    )
    result = ttl_guard.handler({}, None, eks=eks, now=NOW)

    assert sorted(result["scaled"]) == ["atlas/gpu-1", "atlas/system-1"]
    assert all(cfg == {"minSize": 0, "maxSize": 2, "desiredSize": 0} for _, _, cfg in eks.updates)


def test_leaves_active_session_alone():
    eks = FakeEKS(
        {
            "atlas": {
                "tags": {"project": "atlas", "atlas-session-expires": str(NOW + HOUR)},
                "created": NOW - HOUR,
                "nodegroups": {"gpu-1": 2},
            }
        }
    )
    assert ttl_guard.handler({}, None, eks=eks, now=NOW) == {"scaled": []}
    assert eks.updates == []
