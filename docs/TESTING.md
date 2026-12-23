# Dispatch — Testing strategy

**What this document is for:** what each kind of test proves, and what it does not.

## Evidence levels

Every test and every claim in the README carries one of these levels. A lower level never stands in for a higher one.

| Level | Marker | Runs | Proves | Does **not** prove |
|---|---|---|---|---|
| **Mocked** | `pytest` default | Laptop + CI, free | Logic, contracts, state machines, bounds | Anything about GPUs, Kueue or vLLM behaviour |
| **Recorded** | `-m recorded` | Laptop + CI, free | Parsers, classifiers and rules behave correctly on data captured from real sessions | Current behaviour of a live cluster |
| **Local cluster** | `-m kind` | Laptop (kind + Kueue, fake `nvidia.com/gpu` capacity) | Kueue admission, quota, priority and preemption mechanics; RBAC | GPU telemetry, drivers, serving performance |
| **Live** | `-m live` | Approved AWS session only | Real GPU telemetry, scheduling, serving, benchmarks, actions, rollback | Behaviour on other hardware |

Fake GPU capacity in kind (`scripts/kind-up.sh` patches node status with `nvidia.com/gpu: 2` and labels the node `atlas.dev/fake-gpu=true`) is labelled as such everywhere it is used, including fixture READMEs under `tests/fixtures/kind/`. Fixtures recorded on real GPUs in an approved session live under `tests/fixtures/live/`, and their READMEs say so.

## Test types

| Type | Level | Examples |
|---|---|---|
| Unit | Mocked | Pending classifier, rules incl. missing data, action bounds, state-machine transitions, cost maths |
| API contract | Mocked + Recorded | Every response schema validated in live and replay modes; replay round-trip |
| Integration | Recorded / kind | Kueue objects → classifier; SQLite store (a temporary database file per test) |
| Infrastructure validation | CI + Live (kind cannot show network policy: the EKS security groups blocked the API server proxy that kind allowed) | `terraform fmt -check`, `validate`, `tflint`; post-`up.sh` checks via `scripts/verify-session.sh`: nodes Ready, GPU allocatable, GPU Operator ready, smoke Job admitted and `nvidia-smi` answers, DCGM series per GPU, vLLM serves and exports `vllm:*` series |
| GPU telemetry | Live | DCGM series exist per GPU; values move under load; missing exporter shows as missing |
| Scheduling | kind + Live | Quota pending, capacity pending, placement pending, priority preemption |
| Model serving | Live | Endpoint health, `/metrics` contract per pinned vLLM version |
| Benchmark reproducibility | Live | ≥3 repeats, coefficient of variation reported; manifest diff blocks unlike comparisons |
| Failure injection | Live | Repeated evictions, latency under load, an idle GPU and a scale-out no GPU can host (`scripts/scenarios.py`) |
| Security | Mocked + kind + Live | RBAC `can-i` matrix for each identity (`scripts/rbac-check.sh`; rejects malformed checks so a deny cannot pass vacuously); executor rejects uncatalogued actions and out-of-bounds values; no secrets in replay bundles |
| Approval workflow | Mocked + Live | Illegal transitions rejected; expired approvals not executed; target changed since the proposal → `failed` |
| Rollback | Live | Failed verification restores previous spec, verified by re-reading the resource |
| Demo page | By hand | Looked at in a browser in replay mode; no automated browser tests |

## Commands

- `uv run pytest` — mocked tests
- `uv run pytest -m recorded` — recorded-data tests
- `uv run pytest -m kind` — needs a running kind cluster and `deploy/.session.env`; `tests/kind/` changes the cluster (executor actions) and refuses any context but `kind-atlas`
- `uv run pytest -m live` — needs `deploy/.session.env` from an approved AWS session (tests in `tests/live/`; `-m kind` runs the same module on kind, where GPU checks skip)
- `scripts/record-pending.sh` — pending-cause scenarios as replay bundles (kind, or `KUBE_CONTEXT=atlas` in a paid session)
- `scripts/record-serving.sh` — paid session: vLLM under load, utilization unit, capture, `/api/fleet` latency over HTTP, contract tests, into `evidence/`
