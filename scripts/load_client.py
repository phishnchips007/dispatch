"""Keeps a fixed number of requests in flight against a vLLM server until it is stopped (scenario 4).

Standard library only: scripts/scenarios.py runs this text in a plain Python container. `vllm bench serve` is not used
because it reuses its connections, so a replica added later would never get any of them. Here every request opens
a new one, which the Service sends to any ready replica. Prompt shape as in docs/BENCHMARKS.md: 512 random tokens in,
128 out. Atlas judges the result by the server's own metrics, not by this client.
"""

import json
import random
import sys
import threading
import time
import urllib.request


def ask(url: str, model: str) -> None:
    body = {
        "model": model,
        "prompt": [random.randrange(1000, 100_000) for _ in range(512)],
        "max_tokens": 128,
        "ignore_eos": True,
        "temperature": 0,
    }
    request = urllib.request.Request(
        f"{url}/v1/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=300) as response:
        response.read()


def worker(url: str, model: str) -> None:
    while True:
        try:
            ask(url, model)
        except OSError as e:
            print(f"request failed: {e}", flush=True)
            time.sleep(1)


if __name__ == "__main__":
    url, model, in_flight = sys.argv[1:]
    for _ in range(int(in_flight)):
        threading.Thread(target=worker, args=(url, model), daemon=True).start()
    threading.Event().wait()
