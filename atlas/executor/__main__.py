"""The executor process: `python -m atlas.executor`, after deploy/connect.sh with deploy/.session.env sourced.

The only part of Atlas that can change the cluster, and only with the atlas-executor token (ADR-0001).
"""

import fcntl
import os
import sys
import time
from pathlib import Path

from atlas.config import DEFAULT_STATE
from atlas.executor.run import Executor
from atlas.sources.live import kube_client
from atlas.store.actions import connect

POLL_S = 2


def main() -> None:
    kubeconfig = os.environ.get("ATLAS_EXECUTOR_KUBECONFIG")
    if os.environ.get("ATLAS_MODE") != "live" or not kubeconfig:
        sys.exit("the executor runs in live mode only: source deploy/.session.env")
    path = Path(os.environ.get("ATLAS_STATE", DEFAULT_STATE))
    executor = Executor(connect(path), kube_client(Path(kubeconfig)))
    # A second executor would resume, and undo, what the first is still doing.
    with open(path.with_suffix(".executor.lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(f"another executor is already running on {path}")
        print(f"executor ready on {path}", flush=True)
        executor.resume()
        while True:
            action = executor.run_next()
            if action:
                print(f"action {action.id} on {action.change.target}: {action.state}", flush=True)
            else:
                time.sleep(POLL_S)


if __name__ == "__main__":
    main()
