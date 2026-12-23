# 0006 — Prometheus for metrics; Postgres for state and evidence

Status: Accepted (2026-12-19)

**Context.** Dispatch needs time series (GPU, serving, scheduling) and durable records (submissions, benchmarks,
recommendations, approvals, audit).

**Decision.** A single in-cluster Prometheus scrapes DCGM Exporter, vLLM, kube-state-metrics and Kueue. Dispatch queries it
with PromQL and never copies time series wholesale. Postgres holds Dispatch's own state; when a recommendation or verification
depends on metrics, the exact query, range and returned values are stored with it as an evidence snapshot.

**Alternatives.** Amazon Managed Prometheus / CloudWatch Container Insights (cost, AWS lock-in, extra IAM). Storing all
metrics in Postgres/Timescale (duplicates Prometheus). Grafana as the UI (cannot recommend, approve or audit).

**Trade-offs.** Prometheus lives in the ephemeral cluster, so history disappears at teardown unless recorded.

**Failure modes.** Scrape gaps → views show "no data" with the gap; rules do not fire on missing data. Prometheus restart → short gaps.

**Verification.** Integration test asserting each expected series exists after bring-up; unit tests for the missing-data
paths of every rule.

**Amendment (2026-12-20).** Kueue's own metrics endpoint is not scraped: it serves HTTPS with
authentication and adds setup for little gain, because Dispatch reads Kueue state (Workloads, queues, conditions)
from the Kubernetes API. Revisit if queue-depth history is needed beyond what the recorder captures.

**Amendment (2026-12-20, first live session; evidence in `evidence/2026-12-20T202244Z-live-spike/`).**
- DCGM Exporter 4.7.0-4.9.0 (shipped by GPU Operator v26.7.3) names series with unit suffixes:
  `DCGM_FI_DEV_GPU_UTIL_RATIO`, `DCGM_FI_DEV_FB_USED_BYTES`, `DCGM_FI_DEV_GPU_TEMP_CELSIUS`,
  `DCGM_FI_DEV_BOARD_POWER_WATTS`, not the 3.x names (`DCGM_FI_DEV_GPU_UTIL`, `DCGM_FI_DEV_FB_USED`). The
  source adapters must use the recorded names. `_RATIO` values are 0–1, checked
  under load on 2026-12-21 (`evidence/2026-12-21T040435Z-live-serving/`).
- The exporter is scraped twice: by the explicit `dcgm-exporter` job and by the chart's
  `kubernetes-service-endpoints` job, because the operator annotates the exporter's Service. Every DCGM
  query therefore pins `job="dcgm-exporter"`.
- On EKS the control plane may reach nodes only on 443, 10250 and webhook ports, so the API server's
  service proxy cannot reach Prometheus (9090) or vLLM (8000). Dispatch and its scripts reach them through
  `kubectl port-forward` (via the kubelet), as `deploy/connect.sh` already does.

**Amendment (2026-12-22, single user, single executor).** Dispatch's own state is **SQLite** (Python's built-in
`sqlite3`, one file under `.atlas/`), not Postgres: one user and one executor need no database server, and the
simplicity rule asks for no extra service without a measured need. Evidence snapshots and the append-only activity
log are unchanged in intent. The API and the executor are two
local processes writing one file; SQLite's write lock serialises them. Postgres returns if they must run on different
machines or pods without a shared volume.
