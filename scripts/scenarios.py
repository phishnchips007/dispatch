"""Sets up a failure scenario, lets Atlas deal with it, and records the result as a replay bundle.

    KUBE_CONTEXT=kind-atlas deploy/connect.sh             # in another terminal
    set -a; . deploy/.session.env; set +a
    uv run python scripts/scenarios.py 1 8 --out <dir>

    1  jobs on a borrowed GPU keep being evicted   R4, quota move, verified
    4  latency under load                          R2, scale-out, verified      real GPUs only
    5  a GPU is held but idle                      R1, advice only              real GPUs only
    8  a scale-out that no GPU can host            verification fails, rolled back

The script causes the problem with the admin context, and it also presses the buttons: it proposes and approves through
Atlas's API as "scenario-script", so nobody is recorded as approving what they did not see. Everything between
approval and result is Atlas's own API and executor. In a paid session run 5 4 8 1: 4 and 8 share one model server.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONTEXT = os.environ.get("ATLAS_CLUSTER", "")
LIVE = CONTEXT == "atlas"
API = "http://127.0.0.1:18081"
ACTOR = "scenario-script"
BENCHMARKS = ROOT / "evidence/2026-12-22T010622Z-live-benchmarks/bundle/benchmarks"
GPU = "nvidia.com/gpu"
MARK = {"atlas.dev/scenario": "true"}  # everything created here, so cleanup finds it

# BF16 has room for about 29 of these requests (18,944 KV-cache tokens, 640 per request). 40 make a queue on one
# replica and fit on two.
SERVER, MODEL, IN_FLIGHT = "bench-bf16", "qwen3-8b", 40


def kubectl(*args: str, stdin: str | None = None) -> str:
    return subprocess.run(
        ["kubectl", "--context", CONTEXT, *args],
        input=stdin, stdout=subprocess.PIPE, text=True, check=True,
    ).stdout  # fmt: skip


def create(*objects: dict) -> None:
    kubectl("apply", "-f", "-", stdin=yaml.safe_dump_all(objects))


def wait_for(what: str, check, minutes: float):
    print(f"  waiting for {what} (at most {minutes:g} min)", flush=True)
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        try:
            if result := check():
                return result
        except subprocess.CalledProcessError:  # a network blip, as on 2026-12-21: ask again
            pass
        time.sleep(3)
    raise TimeoutError(f"{what}: not seen within {minutes:g} min")


# What the scenarios are made of


def sleeper(gpus: int = 1, labels: dict | None = None, **spec) -> dict:
    """A pod template that holds GPUs and does nothing."""
    amounts = {"cpu": "10m", "memory": "16Mi", GPU: gpus}
    container = {
        "name": "sleep",
        "image": "busybox:1.37",
        "command": ["sleep", "7200"],
        "resources": {"requests": amounts, "limits": amounts},
    }
    return {
        "metadata": {"labels": MARK | (labels or {})},
        "spec": {"terminationGracePeriodSeconds": 1, "containers": [container], **spec},
    }


def queued(queue: str, priority: str) -> dict:
    return MARK | {"kueue.x-k8s.io/queue-name": queue, "kueue.x-k8s.io/priority-class": priority}


def batch_job(name: str) -> dict:
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": "batch", "labels": queued("batch", "batch-low")},
        "spec": {"suspend": True, "backoffLimit": 0, "template": sleeper(restartPolicy="Never")},
    }


def placeholder_server(name: str, replicas: int) -> dict:
    app = {"app.kubernetes.io/name": name}
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": name,
            "namespace": "serving",
            "labels": queued("serving", "serving-high"),
        },
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": app},
            "template": sleeper(labels=app),
        },
    }


def model_server() -> list[dict]:
    """One replica of the benchmarked server. On kind, which has no GPU, a placeholder of the same name."""
    if not LIVE:
        return [placeholder_server(SERVER, 1)]
    manifests = yaml.safe_load_all(
        (ROOT / "deploy/platform/workloads/bench-servers.yaml").read_text()
    )
    found = [m for m in manifests if m["metadata"]["name"] == SERVER]
    for m in found:
        m["metadata"]["labels"] |= MARK
    return found


def load() -> dict:
    client = (ROOT / "scripts/load_client.py").read_text()
    amounts = {"cpu": "100m", "memory": "128Mi"}
    container = {
        "name": "load",
        "image": "python:3.13-alpine",
        "command": ["python", "-c", client, f"http://{SERVER}:8000", MODEL, str(IN_FLIGHT)],
        "resources": {"requests": amounts, "limits": {"memory": "256Mi"}},
    }
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "load", "namespace": "serving", "labels": MARK},
        "spec": {
            "nodeSelector": {"atlas.dev/pool": "system"},
            "terminationGracePeriodSeconds": 1,
            "containers": [container],
        },
    }


def gpu_blocker() -> dict:
    """Holds a GPU outside Kueue, so Kueue admits a replica that no node can host."""
    toleration = {"key": GPU, "operator": "Exists", "effect": "NoSchedule"}
    pod = sleeper(nodeSelector={"atlas.dev/pool": "gpu"}, tolerations=[toleration])
    names = {"name": "gpu-blocker", "namespace": "default"}
    return {"apiVersion": "v1", "kind": "Pod", **pod, "metadata": pod["metadata"] | names}


def scale(name: str, replicas: int) -> None:
    kubectl("-n", "serving", "scale", f"deploy/{name}", f"--replicas={replicas}")


def ready(name: str) -> None:
    kubectl("-n", "serving", "rollout", "status", f"deploy/{name}", "--timeout=30m")


def gpus_reserved(queue: str) -> int:
    status = json.loads(kubectl("get", "clusterqueue", queue, "-o", "json")).get("status", {})
    return sum(
        int(r["total"])
        for flavor in status.get("flavorsReservation", [])
        for r in flavor["resources"]
        if r["name"] == GPU
    )


def clean(keep_server: bool = False) -> None:
    kinds = "deployments,services,jobs,pods"
    keep = f",app.kubernetes.io/name!={SERVER}" if keep_server else ""
    for namespace in ("serving", "batch", "default"):
        kubectl("-n", namespace, "delete", kinds, "-l", "atlas.dev/scenario=true" + keep)
    if not keep_server:
        wait_for("both queues to be empty", lambda: not gpus_reserved("serving") + gpus_reserved("batch"), 3)  # fmt: skip
    kubectl("apply", "-f", str(ROOT / "deploy/platform/manifests/kueue-queues.yaml"))


# Atlas, over its API


def call(path: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(API + path, data, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        if body is None and e.code == 503:  # a source is briefly unreachable: the caller asks again
            return []
        raise RuntimeError(f"{path}: {e.code} {e.read().decode()}") from None


@contextmanager
def atlas(state: Path):
    """The API (which runs the rules) and the executor, with an empty history."""
    env = os.environ | {"ATLAS_STATE": str(state), "ATLAS_ACTOR": ACTOR, "ATLAS_BENCHMARKS_DIR": str(BENCHMARKS)}  # fmt: skip
    log = state.with_suffix(".log").open("w")
    commands = (
        ["uvicorn", "atlas.api.app:app", "--host", "127.0.0.1", "--port", API.rsplit(":", 1)[1]],
        ["atlas.executor"],
    )
    running = [
        subprocess.Popen([sys.executable, "-m", *c], cwd=ROOT, env=env, stdout=log, stderr=log)
        for c in commands
    ]

    def up():
        if any(p.poll() is not None for p in running):
            raise RuntimeError(f"Atlas did not start: see {log.name}")
        try:
            return call("/healthz")
        except OSError:
            return None

    try:
        wait_for("Atlas", up, 1)
        yield
    finally:
        for p in running:
            p.terminate()
            p.wait(10)
        log.close()


def recommendation(rule: str, minutes: float) -> dict:
    def fired():
        found = call("/api/recommendations")
        return next((r for r in found if r["finding"]["rule"] == rule and not r["cleared_at"]), None)  # fmt: skip

    rec = wait_for(f"rule {rule}", fired, minutes)
    print(f"  {rule}: {rec['finding']['problem']}", flush=True)
    return rec


def carry_out(change: dict, expected: str, minutes: float, rec: dict | None = None) -> None:
    body = {"change": change, "recommendation_id": rec and rec["id"]}
    action = call("/api/actions", body)
    call(f"/api/actions/{action['id']}/approve", {"digest": action["digest"]})

    def finished():
        now = next((a for a in call("/api/actions") if a["id"] == action["id"]), None)
        return now and now["state"] in ("verified", "rolled_back", "failed", "expired") and now

    state = wait_for(f"the action to be {expected}", finished, minutes)["state"]
    detail = call("/api/activity")[0]["detail"]
    print(f"  action {state}: {detail}", flush=True)
    if state != expected:
        raise RuntimeError(f"expected {expected}, got {state}: {detail}")


# The scenarios


def repeated_evictions() -> None:
    server = "placeholder-server"
    create(placeholder_server(server, 0), batch_job("train-1"), batch_job("train-2"))
    wait_for("both jobs to run, one on a borrowed GPU", lambda: gpus_reserved("batch") == 2, 3)
    for _ in range(2):  # serving takes its GPU back, then leaves again
        scale(server, 1)
        wait_for("serving to take its GPU back", lambda: gpus_reserved("serving") == 1, 3)
        scale(server, 0)
        wait_for("the evicted job to run again", lambda: gpus_reserved("batch") == 2, 3)
    rec = recommendation("R4", 3)
    carry_out(rec["finding"]["change"], "verified", 7, rec)


def latency_under_load() -> None:
    create(*model_server())
    ready(SERVER)
    create(load())
    rec = recommendation("R2-out", 15)
    if not rec["finding"]["change"]:
        raise RuntimeError(f"R2-out offers no scale-out: {rec['finding']['advice']}")
    carry_out(rec["finding"]["change"], "verified", 35, rec)
    if LIVE:
        print("  letting the 5-minute rates cover only the time with two replicas", flush=True)
        time.sleep(330)


def idle_gpu() -> None:
    create(batch_job("forgotten-notebook"))
    recommendation("R1", 20)


def failed_scale_out() -> None:
    create(*model_server())  # back to one replica after scenario 4
    ready(SERVER)
    wait_for("one replica", lambda: gpus_reserved("serving") == 1, 3)
    create(gpu_blocker())
    kubectl("-n", "default", "wait", "--for=condition=Ready", "pod/gpu-blocker", "--timeout=3m")
    change = {"kind": "scale_serving", "deployment": SERVER, "replicas": 2}
    carry_out(change, "rolled_back", 27)


SCENARIOS = {
    "1": ("repeated-evictions", repeated_evictions),
    "4": ("latency-under-load", latency_under_load),
    "5": ("idle-gpu", idle_gpu),
    "8": ("failed-scale-out", failed_scale_out),
}


def capture(name: str, state: Path, out: Path) -> None:
    hardware, extra = "kind, FAKE GPUs (2 advertised on one node)", []
    if LIVE:
        hardware = "EKS, 2 x g6.xlarge (1 NVIDIA L4 each)"
        account = subprocess.run(
            ["aws", "sts", "get-caller-identity", "--query", "Account", "--output", "text"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()  # fmt: skip
        extra = ["--account-id", account]
    subprocess.run(
        [sys.executable, "-m", "atlas.recorder", "capture", str(out), "--scenario", name, "--hardware", hardware, *extra],
        cwd=ROOT, check=True,
        env=os.environ | {"ATLAS_STATE": str(state), "ATLAS_BENCHMARKS_DIR": str(BENCHMARKS)},
    )  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    parser.add_argument("scenarios", nargs="+", choices=SCENARIOS)
    parser.add_argument("--out", type=Path, required=True, help="one bundle per scenario goes here")
    args = parser.parse_args()
    if not (LIVE or CONTEXT.startswith("kind-")):
        sys.exit(
            "source deploy/.session.env first; only the atlas and kind-* contexts are accepted"
        )
    if not LIVE and {"4", "5"} & set(args.scenarios):
        sys.exit("scenarios 4 and 5 need real GPU and vLLM metrics, which kind does not have")

    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="atlas-scenarios-"))
    print(f"Atlas's state and logs: {work}", flush=True)
    failed = []
    clean(keep_server=True)
    for position, number in enumerate(args.scenarios):
        name, run = SCENARIOS[number]
        out, state = args.out / f"{number}-{name}", work / f"{number}.db"
        print(f"scenario {number}: {name}", flush=True)
        try:
            with atlas(state):
                run()
                capture(name, state, out)
        except Exception as e:  # the next scenario can still be recorded in the same paid session
            failed.append(number)
            print(f"  FAILED: {type(e).__name__}: {e}", flush=True)
        clean(keep_server="8" in args.scenarios[position + 1 :])
    sys.exit(f"failed: {', '.join(failed)}" if failed else 0)


if __name__ == "__main__":
    main()
