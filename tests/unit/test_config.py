from pathlib import Path

import pytest

from atlas.config import Mode, load_settings


def test_defaults_to_replay():
    assert load_settings({}).mode is Mode.REPLAY


LIVE_ENV = {"ATLAS_KUBECONFIG": "/k/reader", "ATLAS_PROMETHEUS_URL": "http://127.0.0.1:9090"}


@pytest.mark.parametrize("raw", ["live", "LIVE", " live "])
def test_accepts_live(raw):
    settings = load_settings({"ATLAS_MODE": raw, **LIVE_ENV})
    assert settings.mode is Mode.LIVE
    assert (str(settings.kubeconfig), settings.prometheus_url) == (
        "/k/reader",
        "http://127.0.0.1:9090",
    )


def test_live_needs_reader_kubeconfig_and_prometheus():
    with pytest.raises(ValueError, match="ATLAS_KUBECONFIG, ATLAS_PROMETHEUS_URL"):
        load_settings({"ATLAS_MODE": "live"})


def test_rejects_unknown_mode():
    with pytest.raises(ValueError, match="ATLAS_MODE"):
        load_settings({"ATLAS_MODE": "demo"})


def test_benchmarks_dir_comes_from_the_bundle_in_replay_and_from_the_environment_in_live():
    replay = load_settings({"ATLAS_REPLAY_BUNDLE": "/b"})
    assert replay.benchmarks_dir == Path("/b/benchmarks")
    assert load_settings({}).benchmarks_dir is None
    live = {"ATLAS_MODE": "live", "ATLAS_KUBECONFIG": "/k", "ATLAS_PROMETHEUS_URL": "http://p"}
    assert load_settings(live).benchmarks_dir is None
    assert load_settings(live | {"ATLAS_BENCHMARKS_DIR": "/r"}).benchmarks_dir == Path("/r")
