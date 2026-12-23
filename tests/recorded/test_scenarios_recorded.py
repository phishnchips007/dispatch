"""Recorded: the four failure scenarios of the live session of 2026-12-23, read through the demo's own API.

The figures are what Atlas recorded on 2 x g6.xlarge (1 NVIDIA L4 each); these tests keep the code able to read them, and
the docs from claiming more than they show.
"""

import pytest
from fastapi.testclient import TestClient

from atlas.api.demo import RECORDINGS, app

pytestmark = pytest.mark.recorded
client = TestClient(app)


def read(recording, view):
    response = client.get(f"/{recording}/api/{view}")
    assert response.status_code == 200, response.text
    return response.json()


def the_action(recording):
    (action,) = read(recording, "actions")
    return action, read(recording, "activity")


def test_every_recording_is_offered_and_none_accepts_a_change():
    offered = [r["id"] for r in client.get("/api/recordings").json()]
    assert offered == [b.name for b in RECORDINGS.values()]
    for recording in offered:
        assert "NVIDIA L4" in read(recording, "meta")["source_label"]
        assert client.post(f"/{recording}/api/actions", json={}).status_code == 409


def test_scenario_4_latency_fell_after_the_approved_scale_out():
    action, _ = the_action("4-latency-under-load")
    assert (action["state"], action["change"]["replicas"]) == ("verified", 2)
    (rec,) = read("4-latency-under-load", "recommendations")
    assert rec["finding"]["rule"] == "R2-out" and rec["cleared_at"]
    before = next(
        float(e["value"]["value"][1])
        for e in rec["finding"]["evidence"]
        if "time_to_first_token" in e["source"].get("prometheus", "")
    )
    (server,) = read("4-latency-under-load", "serving")
    assert before == pytest.approx(17.8, abs=0.05)
    assert server["ttft_p95"]["value"] == pytest.approx(0.753, abs=0.001)
    assert server["requests_waiting"]["value"] == 0


def test_scenario_8_an_unverified_scale_out_was_rolled_back():
    action, activity = the_action("8-failed-scale-out")
    assert action["state"] == "rolled_back"
    assert next(e for e in activity if e["event"] == "rolled_back")["detail"] == (
        "not verified in time: 1 of 2 available; {'replicas': 1} in place"
    )
    (server,) = read("8-failed-scale-out", "serving")
    assert server["desired_replicas"]["value"] == 1


def test_scenario_5_an_idle_gpu_gets_advice_and_no_change():
    (rec,) = read("5-idle-gpu", "recommendations")
    finding = rec["finding"]
    assert (finding["rule"], finding["target"]) == ("R1", "job/forgotten-notebook")
    assert finding["change"] is None and finding["evidence"][0]["value"]["value"][1] == "0"


def test_scenario_1_the_quota_move_was_verified():
    action, _ = the_action("1-repeated-evictions")
    assert action["state"] == "verified"
    assert (action["observed"]["before"], action["change"]["batch"]) == (
        {"serving": 1, "batch": 1},
        2,
    )
