# Dispatch — Architecture

**What this document is for:** how Dispatch is built and how data moves through it. Each significant decision has an ADR in
[adr/](adr/); this document summarises them and must not contradict them.

## 1. System context

```
 Terraform + deploy/*.sh (engineer's machine, AWS credentials)      ← Provision: outside Dispatch
                │
 ┌──────────────▼─────────── EKS cluster "atlas" (us-east-1) ───────────────────────────┐
 │ system node group                    gpu node group (2 × g6.xlarge, NVIDIA L4 24 GB)  │
 │  Prometheus, kube-state-metrics       AL2023 NVIDIA AMI (driver + container toolkit)  │
 │  Kueue controller                     GPU Operator: device plugin, GFD, DCGM Exporter  │
 │                                       vLLM Deployments, batch Jobs, benchmark Jobs     │
 └──────────────────────────────────────────────────────────────────────────────────────────┘
          ▲ K8s watch / PromQL (read-only identity)         ▲ patch catalogued resources only
          │                                                  │ (executor identity)
     Dispatch API (FastAPI) ─── SQLite ───── Dispatch executor ────┘
          │
     Demo page ◄── same contracts ──  Replay bundles
```

The API, executor and the SQLite file live on the engineer's machine and reach the cluster through scoped kubeconfigs and
port-forwards (`deploy/connect.sh`).

## 2. Components

| Component | Responsibility | Does not |
|---|---|---|
| **Kubernetes + Kueue** | Scheduling, quotas, priorities, preemption, workload lifecycle | — Dispatch never re-implements these (ADR-0004) |
| **GPU Operator + DCGM Exporter** | Expose `nvidia.com/gpu`, label GPUs, export GPU telemetry (ADR-0003) | Install drivers (the AMI does) |
| **vLLM** | Model serving and serving metrics (ADR-0005) | — |
| **Prometheus** | Time-series source of truth (ADR-0006) | — |
| **Dispatch API** | Read models for fleet, workloads, serving, benchmarks; rule engine; recommendations; approvals; audit | Change cluster state |
| **Dispatch executor** | Execute approved, catalogued actions; verify; roll back (ADR-0008) | Accept free-form commands or manifests |
| **SQLite** (one file, ADR-0006 amendment) | Dispatch's own state: recommendations + evidence snapshots, approvals, audit | Store metric time series |
| **Recorder / replay** | Export a live snapshot into a versioned bundle; serve it through the same contracts (ADR-0007) | Talk to a cluster in replay mode |
| **UI** | One HTML page served by the API, no build step; designed in [DESIGN.md](DESIGN.md) | — |

## 3. Code layout (backend)

A modular monolith (ADR-0001). Modules talk through explicit interfaces; only `sources/` touches external systems.

```
atlas/
  api/            FastAPI routers, response schemas (the data contracts)
  domain/         pure types and logic: fleet, workloads, serving, benchmarks, recommendations, actions
  rules/          deterministic optimization rules (pure functions over evidence)
  sources/        DataSource protocol: live (kubernetes + prometheus) and replay implementations
  executor/       action catalogue, precondition checks, apply, verify, rollback
  store/          SQLite schema and plain-SQL functions
  recorder/       live → replay bundle export
```

`domain/` and `rules/` have no I/O, so most logic is unit-testable on a laptop without a cluster.

## 4. Data and state flows

**Telemetry read** — UI → API → `DataSource` → PromQL / K8s API → domain model → response. In replay mode the same
`DataSource` interface reads a bundle.

**Pending explanation** — Kueue `Workload` conditions (`QuotaReserved`, `Admitted`, message) + Pod `PodScheduled`
condition and `FailedScheduling` events → classifier in `domain/workloads` → category + raw evidence.

**Recommendation → change**

1. Rule engine evaluates rules on a schedule against current evidence.
2. A firing rule stores a recommendation **with an evidence snapshot** (the query, time range and returned values), so
   evidence outlives Prometheus retention.
3. Engineer approves in the UI → `approval` row with actor, time and the exact intended diff.
4. Executor claims the approval, re-checks preconditions (resource version, still-firing condition, bounds), stores the
   previous spec, applies the patch.
5. Verification runs its criteria for a bounded window → `verified`, or automatic rollback to the stored spec → `rolled_back`.
6. Every step appends an audit event.

## 5. Identities and permissions

| Identity | Where | Permissions |
|---|---|---|
| Engineer (AWS) | Their machine only | Terraform, EKS admin. Never given to Dispatch |
| `atlas-reader` ServiceAccount | API | `get/list/watch` on nodes, pods, events, jobs, deployments, Kueue objects |
| `atlas-executor` ServiceAccount | Executor | `patch` on `deployments/scale` in the serving namespace, `clusterqueues` named in config, Kueue workload priority; nothing else |
| GitHub Actions | CI | OIDC role, ECR push only; never applies Terraform |
| LLM (optional, later) | API | None. Receives a pre-built evidence bundle, returns text |

## 6. Key decisions

| ADR | Decision |
|---|---|
| [0001](adr/0001-modular-monolith-with-separate-executor.md) | Modular monolith; executor as a separate process and identity |
| [0002](adr/0002-eks-ephemeral-cluster.md) | EKS with managed node groups; long-lived `base` + ephemeral `cluster` Terraform stacks |
| [0003](adr/0003-gpu-stack.md) | AL2023 NVIDIA AMI + GPU Operator with driver/toolkit disabled; DRA deferred |
| [0004](adr/0004-kueue-admission.md) | Kueue for quotas, priority and admission |
| [0005](adr/0005-vllm-serving-and-benchmarks.md) | vLLM for serving; `vllm bench serve` for benchmarks; both pinned |
| [0006](adr/0006-telemetry-and-state.md) | Prometheus for metrics; SQLite (amended 2026-12-22, was Postgres) for Dispatch state and evidence snapshots |
| [0007](adr/0007-live-and-replay-modes.md) | Live and replay share one `DataSource` contract |
| [0008](adr/0008-safe-action-workflow.md) | Typed action catalogue with approve/verify/rollback |
| [0009](adr/0009-deterministic-rules-first.md) | Deterministic rules first; LLM optional and credential-less |
| [0010](adr/0010-reference-hardware.md) | g6.xlarge (L4) on-demand as reference hardware |
