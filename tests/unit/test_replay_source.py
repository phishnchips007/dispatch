"""Mocked: the replay source reads a bundle built here in a temp folder. The objects are made up."""

import json
import socket

import pytest

from atlas.sources.replay import SCHEMA_VERSION, BundleError, ReplaySource

MANIFEST = {
    "schema_version": SCHEMA_VERSION,
    "captured_at": "2026-12-20T20:22:50Z",
    "cluster": "atlas",
    "hardware": "2 x g6.xlarge (NVIDIA L4)",
    "versions": {"kueue": "v0.21.2"},
}
PODS = [
    {"metadata": {"name": "vllm-0", "namespace": "serving"}},
    {"metadata": {"name": "smoke-0", "namespace": "batch"}},
]
UTIL = 'DCGM_FI_DEV_GPU_UTIL_RATIO{job="dcgm-exporter"}'
UTIL_RESULT = [{"metric": {"gpu": "0"}, "value": [1798834970.0, "0.42"]}]


def write_bundle(root, manifest=MANIFEST):
    (root / "objects").mkdir()
    (root / "manifest.json").write_text(json.dumps(manifest))
    (root / "objects" / "pods.json").write_text(json.dumps(PODS))
    (root / "queries.json").write_text(json.dumps({UTIL: UTIL_RESULT}))
    return root


@pytest.fixture
def source(tmp_path):
    return ReplaySource(write_bundle(tmp_path))


def test_lists_objects_and_filters_by_namespace(source):
    assert source.list("pods") == PODS
    assert [p["metadata"]["name"] for p in source.list("pods", "batch")] == ["smoke-0"]


def test_kind_not_recorded_is_empty(source):
    assert source.list("nodes") == []


def test_unknown_kind_is_refused(source):
    with pytest.raises(ValueError, match="unknown kind"):
        source.list("../manifest")


def test_recorded_query_returns_the_raw_result(source):
    assert source.query(UTIL) == UTIL_RESULT


def test_query_not_in_bundle_has_no_samples(source):
    assert source.query("DCGM_FI_DEV_GPU_TEMP_CELSIUS") == []


def test_exposes_manifest(source):
    assert source.manifest["hardware"] == "2 x g6.xlarge (NVIDIA L4)"


def test_refuses_folder_without_manifest(tmp_path):
    with pytest.raises(BundleError, match="no manifest.json"):
        ReplaySource(tmp_path)


def test_refuses_incomplete_manifest(tmp_path):
    manifest = {k: v for k, v in MANIFEST.items() if k != "captured_at"}
    with pytest.raises(BundleError, match="captured_at"):
        ReplaySource(write_bundle(tmp_path, manifest))


def test_refuses_newer_schema_naming_both_versions(tmp_path):
    with pytest.raises(
        BundleError, match=f"version {SCHEMA_VERSION + 1} .* version {SCHEMA_VERSION}"
    ):
        ReplaySource(write_bundle(tmp_path, {**MANIFEST, "schema_version": SCHEMA_VERSION + 1}))


def test_makes_no_network_calls(tmp_path, monkeypatch):
    """Replay must work with networking disabled."""

    def refuse(*args, **kwargs):
        raise AssertionError("replay opened a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    source = ReplaySource(write_bundle(tmp_path))
    source.list("pods")
    source.query(UTIL)
