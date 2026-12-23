"""Kind: R4 from real Kueue evictions to a verified quota move, and the rules' PromQL in a real Prometheus.

Run as tests/kind/test_executor_kind.py says. FAKE GPUs and invented series: nothing here shows GPU or vLLM behaviour.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from test_executor_kind import (  # noqa: F401  (fixtures)
    SERVER,
    clean,
    job,
    kube,
    kubectl,
    pytestmark,
    reserved,
    server,
    wait_until,
)

from atlas import evaluator
from atlas.domain.actions import SetQueueGpuQuota, State
from atlas.executor import catalogue
from atlas.executor.run import Executor, utcnow
from atlas.rules import engine
from atlas.sources.base import query_all
from atlas.sources.live import connect
from atlas.store import actions, recommendations

APP = 'job="kubernetes-pods",namespace="serving",app_kubernetes_io_name="llm"'
GPU = (
    'job="dcgm-exporter",namespace="serving",pod="llm-1",UUID="GPU-1",app_kubernetes_io_name="llm"'
)
OUT = '{namespace="serving", app_kubernetes_io_name="llm"}'


@pytest.fixture
def source():
    return connect(Path(os.environ["ATLAS_KUBECONFIG"]), os.environ["ATLAS_PROMETHEUS_URL"])


def test_repeated_reclaims_lead_to_a_verified_quota_move(source, kube, tmp_path):  # noqa: F811
    server(0)
    job("one")
    job("two")
    wait_until(lambda: reserved("batch") == 2)
    for _ in range(2):  # serving comes back for its GPU, then leaves again
        kubectl("-n", "serving", "scale", "deploy", SERVER, "--replicas=1")
        wait_until(lambda: reserved("serving") == 1)
        kubectl("-n", "serving", "scale", "deploy", SERVER, "--replicas=0")
        wait_until(lambda: reserved("batch") == 2)

    conn = actions.connect(tmp_path / "atlas.db")
    evaluator.evaluate(source, conn, [], utcnow())
    [rec] = [r for r in recommendations.list_recommendations(conn) if r.finding.rule == "R4"]
    change = rec.finding.change
    assert change == SetQueueGpuQuota(serving=0, batch=2)

    observed = catalogue.observe(source.kube, change)  # the reader may look, never write
    action = actions.propose(conn, change, observed, "rule:R4", utcnow(), rec.id)
    actions.approve(conn, action.id, action.digest, "tester", utcnow())
    assert Executor(conn, kube).run_next().state is State.VERIFIED

    evaluator.evaluate(source, conn, [], utcnow())
    assert recommendations.get(conn, rec.id).clear_since is not None


def test_the_real_prometheus_accepts_every_query(source):
    assert query_all(source, engine.QUERIES).keys() == set(engine.QUERIES)


def test_the_queries_compute_what_the_rules_expect():
    """promtool feeds invented series to Prometheus's own engine: 20 minutes, one sample every 15 s."""
    series = {
        f"DCGM_FI_DEV_GPU_UTIL_RATIO{{{GPU}}}": "0.9 0.02x79",  # the busy sample is older than the window
        f"DCGM_FI_DEV_FB_USED_BYTES{{{GPU}}}": "7x80",
        f"vllm:num_requests_waiting{{{APP},pod='llm-1'}}": "2x80",
        f"vllm:num_requests_waiting{{{APP},pod='llm-2'}}": "1x80",
        f'vllm:time_to_first_token_seconds_bucket{{{APP},le="1.0"}}': "0x80",
        f'vllm:time_to_first_token_seconds_bucket{{{APP},le="3.0"}}': "0+15x80",
        f'vllm:time_to_first_token_seconds_bucket{{{APP},le="+Inf"}}': "0+15x80",
        f"vllm:generation_tokens_total{{{APP}}}": "0+1500x80",
        f"vllm:kv_cache_usage_perc{{{APP}}}": "0.97x80",
        f"vllm:num_preemptions_total{{{APP}}}": "0+1x80",
        f"vllm:num_requests_running{{{APP}}}": "8x80",
        f'vllm:cache_config_info{{{APP},kv_cache_size_tokens="18944"}}': "1x80",
    }
    per_gpu = f"{{{GPU}}}"
    with_size = OUT[:-1] + ', kv_cache_size_tokens="18944"}'
    expected = {
        engine.IDLE_PEAK: (per_gpu, 0.02),
        engine.IDLE_SAMPLES: (per_gpu, 40),
        engine.WAITING_MIN: (OUT, 3),
        engine.WAITING_SAMPLES: (OUT, 20),
        engine.TTFT_MIN: (OUT, 2.9),
        engine.TOKENS_PEAK: (OUT, 100),
        engine.TOKENS_SAMPLES: (OUT, 60),
        engine.KV_MIN: (OUT, 0.97),
        engine.KV_SAMPLES: (OUT, 20),
        engine.PREEMPTIONS: (OUT, 20),
        engine.RUNNING_PEAK: (OUT, 8),
        engine.KV_CAPACITY: (with_size, 1),
        engine.VRAM_USED: (OUT, 7),
    }
    assert expected.keys() == set(engine.QUERIES)
    test = {
        "rule_files": [],
        "fuzzy_compare": True,
        "tests": [
            {
                "interval": "15s",
                "input_series": [{"series": s, "values": v} for s, v in series.items()],
                "promql_expr_test": [
                    {
                        "expr": q,
                        "eval_time": "20m",
                        "exp_samples": [{"labels": labels, "value": value}],
                    }
                    for q, (labels, value) in expected.items()
                ],
            }
        ],
    }
    result = subprocess.run(
        ["kubectl", "--context", "kind-atlas", "-n", "monitoring", "exec", "-i",
         "deploy/prometheus-server", "-c", "prometheus-server", "--",
         "env", "TMPDIR=/dev/shm", "promtool", "test", "rules", "/dev/stdin"],
        input=yaml.safe_dump(test), capture_output=True, text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
