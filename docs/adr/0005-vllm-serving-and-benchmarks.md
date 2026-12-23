# 0005 — vLLM for serving; `vllm bench serve` for benchmarks

Status: Accepted (2026-12-19)

**Context.** Dispatch needs a real open-source inference engine with production-grade metrics, and benchmarks whose numbers
mean the same thing as the server's metrics.

**Decision.** vLLM (exact image tag pinned, mirrored to ECR) as a plain Kubernetes Deployment + Service per catalogue entry.
Benchmarks run `vllm bench serve` from the same pinned version as a Kubernetes Job in the cluster. Every number in Dispatch is
labelled with its source (server Prometheus histogram vs. client-side benchmark), because vLLM documents that the two
compute per-token latency differently.

**Alternatives.** SGLang (strong, smaller operational footprint in the field). TGI (in maintenance mode). TensorRT-LLM/Triton
(fastest on NVIDIA, heavy build pipeline). KServe/llm-d wrappers (extra layer with no demo value at this scale).
GuideLLM / NVIDIA AIPerf as benchmark clients (kept as alternatives).

**Trade-offs.** One engine means no engine comparison in the MVP. Large image (~10 GB) increases cold start.

**Failure modes.** Metric names change between versions → `/metrics` contract test per pinned version. OOM at startup from
`--max-model-len`/`--gpu-memory-utilization` → scenario 3, caught by health checks. Benchmark client co-located with
contention → client pinned to the system node.

**Verification.** Benchmark reproducibility check: ≥3 repeats per configuration, spread reported; manifest diff required
before any comparison is shown.
