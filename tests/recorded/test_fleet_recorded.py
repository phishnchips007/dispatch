"""Recorded: the fleet view on real captured data.

- DCGM series from the live session of 2026-12-20 (evidence/2026-12-20T202244Z-live-spike/, 2 x NVIDIA L4).
  That run did not record the freshness query, so values are `missing` here by design; this checks GPU discovery,
  node mapping, model and pod labels on real exporter output.
- Node and pod objects from kind (FAKE GPUs, tests/fixtures/kind/2026-12-21-pending/capacity).
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from atlas.domain.fleet import METRICS, build_fleet, build_gpus
from atlas.sources.replay import ReplaySource

pytestmark = pytest.mark.recorded

ROOT = Path(__file__).resolve().parents[2]
LIVE = ROOT / "evidence" / "2026-12-20T202244Z-live-spike"
RECORDED = {  # METRICS field -> evidence file holding that exact query's result
    "utilization": "dcgm-gpu-util.json",
    "memory_used": "dcgm-DCGM_FI_DEV_FB_USED_BYTES.json",
    "temperature": "dcgm-DCGM_FI_DEV_GPU_TEMP_CELSIUS.json",
    "power": "dcgm-DCGM_FI_DEV_BOARD_POWER_WATTS.json",
}
NOW = datetime(2026, 12, 20, 20, 22, 56, tzinfo=UTC)


def live_gpus():
    results = {
        METRICS[f].promql: json.loads((LIVE / name).read_text())["data"]["result"]
        for f, name in RECORDED.items()
    }
    return build_gpus(results, NOW)


def test_live_recording_finds_one_l4_per_node_with_the_vllm_pod():
    gpus = live_gpus()
    assert {node: [g.model for g in found] for node, found in gpus.items()} == {
        "ip-10-42-15-43.ec2.internal": ["NVIDIA L4"],
        "ip-10-42-22-125.ec2.internal": ["NVIDIA L4"],
    }
    (vllm_gpu,) = gpus["ip-10-42-22-125.ec2.internal"]
    assert vllm_gpu.pods == ["serving/vllm-hello-5c67979777-rhtz8"]
    assert gpus["ip-10-42-15-43.ec2.internal"][0].pods == []
    # No freshness query was recorded, so values are missing rather than presented as fresh.
    assert vllm_gpu.memory_used.status == "missing"


def test_kind_capacity_recording_counts_requests_on_the_gpu_node():
    """capacity-1 and the blocker pod each hold one of the node's 2 fake GPUs; capacity-2 was never placed."""
    source = ReplaySource(ROOT / "tests" / "fixtures" / "kind" / "2026-12-21-pending" / "capacity")
    nodes = {
        n.name: n
        for n in build_fleet(source.list("nodes"), source.list("pods"), {}, source.captured_at)
    }
    gpu_node = nodes["atlas-worker2"]
    assert (gpu_node.pool, gpu_node.gpus_allocatable.value, gpu_node.gpus_requested.value) == (
        "gpu",
        2.0,
        2.0,
    )
    assert gpu_node.gpus == []  # kind has no DCGM
    assert nodes["atlas-worker"].gpus_allocatable.value == 0.0
