"""Runs the benchmark sweep and stores each run with its manifest.

Dry-run by default: prints the plan and the first rendered Job. With --execute it needs a session
(`deploy/connect.sh`, then `set -a; . deploy/.session.env`) and both servers from
deploy/platform/workloads/bench-servers.yaml ready. Runs already holding a result.json are skipped, so a second
session resumes with --out pointing at the same directory.

  uv run python scripts/run-benchmarks.py                         # plan only
  uv run python scripts/run-benchmarks.py --execute --out evidence/<stamp>-live-benchmarks
"""

import argparse
import json
import math
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "deploy/platform/workloads/bench-job.yaml"
NAMESPACE = "serving"
SERVERS = {  # precision -> (Deployment and Service, model, revision, served name)
    "bf16": ("bench-bf16", "Qwen/Qwen3-8B", "b968826d9c46dd6066d109eabc6255188de91218", "qwen3-8b"),
    "fp8": (
        "bench-fp8",
        "Qwen/Qwen3-8B-FP8",
        "220b46e3b2180893580a4454f21f22d3ebb187d3",
        "qwen3-8b-fp8",
    ),
}
CONCURRENCY = (1, 2, 4, 8, 16, 32)
REPEATS = 3
WORKLOAD = {
    "dataset": "random",
    "input_len": 512,
    "output_len": 128,
    "ignore_eos": True,
    "seed": 0,
    "warmups": 10,
}
MARKER = "=== atlas result.json ==="


def prompts(concurrency: int) -> int:
    return max(100, 10 * concurrency)


def plan() -> list[dict]:
    """All runs, interleaved so drift over time affects both precisions alike."""
    return [
        {
            "id": f"r{r}-{p}-c{c:02d}",
            "repeat": r,
            "precision": p,
            "concurrency": c,
            "prompts": prompts(c),
        }
        for r in range(1, REPEATS + 1)
        for c in CONCURRENCY
        for p in SERVERS
    ]


def render(run: dict) -> str:
    server, model, revision, served = SERVERS[run["precision"]]
    values = {
        "__NAME__": f"bench-{run['id']}",
        "__SERVER__": server,
        "__MODEL__": model,
        "__REVISION__": revision,
        "__SERVED__": served,
        "__SEED__": str(WORKLOAD["seed"]),
        "__CONCURRENCY__": str(run["concurrency"]),
        "__PROMPTS__": str(run["prompts"]),
    }
    text = TEMPLATE.read_text()
    for key, value in values.items():
        text = text.replace(key, value)
    return text


def sh(*args: str, stdin: str | None = None) -> str:
    return subprocess.run(args, input=stdin, capture_output=True, text=True, check=True).stdout


def kubectl(context: str, *args: str, stdin: str | None = None) -> str:
    return sh("kubectl", "--context", context, "-n", NAMESPACE, *args, stdin=stdin)


def prom(query: str, at: float) -> list[dict]:
    url = (
        os.environ["ATLAS_PROMETHEUS_URL"]
        + "/api/v1/query?"
        + urllib.parse.urlencode({"query": query, "time": at})
    )
    with urllib.request.urlopen(url, timeout=10) as response:
        return json.load(response)["data"]["result"]


def server_facts(context: str, precision: str) -> dict:
    """What the server runs on and with, read from the cluster, EC2 and DCGM."""
    name = SERVERS[precision][0]
    deployment = json.loads(kubectl(context, "get", "deployment", name, "-o", "json"))
    (pod,) = json.loads(
        kubectl(context, "get", "pods", "-l", f"app.kubernetes.io/name={name}", "-o", "json")
    )["items"]
    node = json.loads(
        sh("kubectl", "--context", context, "get", "node", pod["spec"]["nodeName"], "-o", "json")
    )
    instance_id = node["spec"]["providerID"].rsplit("/", 1)[-1]
    ami = sh("aws", "ec2", "describe-instances", "--instance-ids", instance_id,
             "--query", "Reservations[0].Instances[0].ImageId", "--output", "text").strip()  # fmt: skip
    (dcgm,) = prom(
        f'DCGM_FI_DEV_GPU_TEMP_CELSIUS{{job="dcgm-exporter",node="{node["metadata"]["name"]}"}}',
        time.time(),
    )
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    return {
        "hardware": {
            "node": node["metadata"]["name"],
            "instance_type": node["metadata"]["labels"].get("node.kubernetes.io/instance-type"),
            "ami_id": ami,
            "gpu": dcgm["metric"].get("modelName"),
            "gpu_driver": dcgm["metric"].get("DCGM_FI_SYSTEM_DRIVER_VERSION"),
        },
        "software": {
            "kubernetes": node["status"]["nodeInfo"]["kubeletVersion"],
            "image": container["image"],
            "image_id": pod["status"]["containerStatuses"][0]["imageID"],
            "benchmark_tool": "vllm bench serve (same image)",
        },
        "model": {
            "name": SERVERS[precision][1],
            "revision": SERVERS[precision][2],
            "served_name": SERVERS[precision][3],
            "precision": precision,
            "server_args": container["args"],
        },
    }


def commit() -> str:
    dirty = sh("git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=no").strip()
    return sh("git", "-C", str(ROOT), "rev-parse", "HEAD").strip() + ("-dirty" if dirty else "")


def window_metrics(node: str, job: str, start: float, end: float) -> dict:
    """GPU use on the server's node and the client's CPU, over the measured part of the run."""
    seconds = max(1, math.ceil(end - start))
    queries = {
        "gpu_utilization_mean": f'avg_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO{{job="dcgm-exporter",node="{node}"}}[{seconds}s])',
        "gpu_utilization_max": f'max_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO{{job="dcgm-exporter",node="{node}"}}[{seconds}s])',
        "gpu_memory_used_max": f'max_over_time(DCGM_FI_DEV_FB_USED_BYTES{{job="dcgm-exporter",node="{node}"}}[{seconds}s])',
        "client_cpu_cores": f'sum(rate(container_cpu_usage_seconds_total{{namespace="{NAMESPACE}",pod=~"{job}-.*",container="bench"}}[{seconds}s]))',
    }
    return {
        "window": {"start": start, "end": end, "seconds": seconds, "scrape_interval_s": 15},
        "results": {key: {"query": q, "result": prom(q, end)} for key, q in queries.items()},
    }


def wait_for(context: str, job: str) -> dict:
    """The Job's status once it has succeeded or failed (its activeDeadlineSeconds bounds the wait)."""
    errors = 0
    while True:
        try:
            status = json.loads(kubectl(context, "get", "job", job, "-o", "json"))["status"]
            errors = 0
        # Ride out a network blip on this machine (2026-12-21 23:49 UTC).
        except subprocess.CalledProcessError as exc:
            errors += 1
            if errors > 60:  # about 5 minutes unreachable: give up
                raise
            print(
                f"  {job}: status unreadable ({exc.stderr.strip()[:120]}), retrying",
                file=sys.stderr,
            )
            time.sleep(5)
            continue
        if status.get("succeeded") or status.get("failed"):
            return status
        time.sleep(5)


def run_one(context: str, run: dict, facts: dict, out: Path) -> None:
    run_dir = out / "runs" / run["id"]
    if (run_dir / "result.json").exists():
        print(f"skip {run['id']}: already has result.json")
        return
    run_dir.mkdir(parents=True, exist_ok=True)
    job = f"bench-{run['id']}"
    manifest = {
        **facts[run["precision"]],
        "workload": {**WORKLOAD, "concurrency": run["concurrency"], "prompts": run["prompts"]},
        "run": {
            "id": run["id"],
            "repeat": run["repeat"],
            "commit": commit(),
            "started": datetime.now(UTC).isoformat(),
        },
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print(f"run {run['id']}")
    kubectl(context, "create", "-f", "-", stdin=render(run))
    try:
        status = wait_for(context, job)
        log = kubectl(context, "logs", f"job/{job}")
    finally:
        kubectl(context, "delete", "job", job, "--wait=false")
    head, _, result = log.partition(MARKER)
    (run_dir / "job.log").write_text(head)
    if not result.strip():
        print(
            f"  {run['id']} produced no result (job status {status.get('conditions')}); kept job.log",
            file=sys.stderr,
        )
        return
    if (
        json.loads(result)["completed"] == 0
    ):  # the tool reports 0 ms, not missing, when every request failed
        (run_dir / "result-failed.json").write_text(result.strip() + "\n")
        print(
            f"  {run['id']}: no request completed; kept result-failed.json, resume retries it",
            file=sys.stderr,
        )
        return
    (run_dir / "result.json").write_text(result.strip() + "\n")
    finished = datetime.fromisoformat(status["completionTime"]).timestamp()  # set only on success
    duration = json.loads(result)["duration"]
    try:
        metrics = window_metrics(manifest["hardware"]["node"], job, finished - duration, finished)
    except (
        OSError
    ) as exc:  # Prometheus tunnel down: the run stands, its GPU and CPU figures are missing
        metrics = {
            "window": {"start": finished - duration, "end": finished},
            "results": {},
            "error": str(exc),
        }
        print(
            f"  {run['id']}: Prometheus unreachable ({exc}); window figures missing",
            file=sys.stderr,
        )
    (run_dir / "window.json").write_text(json.dumps(metrics, indent=1) + "\n")
    manifest["run"]["finished"] = datetime.fromtimestamp(finished, UTC).isoformat()
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--execute", action="store_true", help="run the sweep (default: print the plan)"
    )
    parser.add_argument("--out", type=Path, help="evidence directory (required with --execute)")
    parser.add_argument("--context", default=os.environ.get("KUBE_CONTEXT", "atlas"))
    parser.add_argument(
        "--limit", type=int, help="run only the first N runs of the plan (the rehearsal)"
    )
    args = parser.parse_args()

    runs = plan()
    if not args.execute:
        for run in runs:
            print(run["id"], f"concurrency={run['concurrency']}", f"prompts={run['prompts']}")
        print(f"\n{len(runs)} runs. First Job:\n\n{render(runs[0])}")
        print("Dry run: nothing was created. Add --execute --out <dir> in a session.")
        return
    if not args.out or "ATLAS_PROMETHEUS_URL" not in os.environ:
        sys.exit("--execute needs --out and the session settings (set -a; . deploy/.session.env)")

    servers = args.out / "servers"
    servers.mkdir(parents=True, exist_ok=True)
    facts = {}
    for precision, (name, *_) in SERVERS.items():
        kubectl(args.context, "rollout", "status", f"deployment/{name}", "--timeout=60s")
        facts[precision] = server_facts(args.context, precision)
        (servers / f"{precision}.log").write_text(
            kubectl(args.context, "logs", f"deployment/{name}")
        )
    for run in runs[: args.limit]:
        run_one(args.context, run, facts, args.out)
    print(f"done: {args.out}")


if __name__ == "__main__":
    main()
