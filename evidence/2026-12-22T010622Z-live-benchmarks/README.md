# Evidence: benchmark sweep (live)

Level: **live** (EKS, 2 x g6.xlarge, 1 NVIDIA L4 each, us-east-1c and us-east-1d). Recorded by
`scripts/run-benchmarks.py --execute` on 2026-12-22, 01:38–04:43 UTC, at commit 8eab7a4 (every run's
`manifest.json` records it).

- Two servers, one per GPU node: `Qwen/Qwen3-8B` (BF16) and `Qwen/Qwen3-8B-FP8`, vLLM v0.35.0 pinned by digest,
  `--max-model-len 4096`, `--gpu-memory-utilization 0.90` (`deploy/platform/workloads/bench-servers.yaml`).
- Client: `vllm bench serve` in a Job on the system node (t3.large), random dataset, 512 input and 128 output tokens,
  `--ignore-eos`, temperature 0, seed 0, 10 warm-ups; concurrency 1, 2, 4, 8, 16 and 32; 3 interleaved repeats.
- 36 runs, 36 with `result.json`, none all-failed. One configuration is flagged: FP8 at concurrency 2, P95 TTFT varies by
  more than 10 % across repeats. Read the figures, spread and flags through `GET /api/benchmarks` on this bundle:

      ATLAS_MODE=replay ATLAS_REPLAY_BUNDLE=evidence/2026-12-22T010622Z-live-benchmarks/bundle \
        uv run uvicorn atlas.api.app:app --host 127.0.0.1 --port 8000

- The $ per 1M output tokens is derived from the g6.xlarge on-demand price only (it excludes the control plane, the
  system node, storage and idle time).
- Not here: per-request arrays (not saved), any quality or accuracy comparison of BF16 and FP8 (not measured).

Files: `bundle/benchmarks/runs/<id>/` (`manifest.json` written before the run, `job.log`, `result.json`, `window.json`
with the Prometheus queries and their raw results), `bundle/benchmarks/servers/*.log` (server logs), and the rest of
`bundle/` (replay capture of the cluster at the end of the sweep, scrubbed).
