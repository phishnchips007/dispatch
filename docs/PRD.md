# Dispatch — Product requirements

**What this document is for:** *what* Dispatch must do and how we know it does it. How it is built lives in
[ARCHITECTURE.md](ARCHITECTURE.md).

## 1. Problem

An engineer responsible for a shared GPU cluster has to answer, quickly and with evidence:

1. Which GPUs are available, and which are allocated but idle?
2. Which workloads consume the most GPU resources?
3. Why is this workload pending: quota, physical capacity or placement constraints?
4. Is there enough GPU memory for another deployment?
5. Why is inference latency increasing?
6. How much compute is being wasted, and what does it cost?
7. Can efficiency improve without hurting availability, and how do we prove it did?

The raw signals exist (DCGM, Kubernetes, Kueue, vLLM metrics) but they live in different places, use different
vocabularies and say nothing about what to do next. Dispatch joins them into one control plane.

## 2. User

A single role: **GPU platform engineer** running a small shared cluster for inference and batch jobs.
Comfortable with Kubernetes and PromQL; wants evidence, not summaries, and wants control over every change.

## 3. Lifecycle

`Provision → Monitor → Schedule → Deploy → Benchmark → Optimize → Verify`

**Provision** is done by Terraform and session scripts outside Dispatch (see ADR-0002). Dispatch never holds AWS credentials.
It shows the provisioned inventory and the infrastructure-as-code version that created it.

## 4. Operating modes

| Mode | Data source | May change infrastructure | Labelling |
|---|---|---|---|
| **Live** | Real EKS cluster: Kubernetes API + Prometheus | Yes, only through the approval workflow (FR-6) | "Live · <cluster> · <region>" |
| **Replay** | Versioned bundles recorded from live sessions | Never | Persistent "Recorded <date> on <hardware>" banner on every page |

Both modes use the same API contracts and UI components (ADR-0007). Replay never presents a recorded operation as live.

## 5. Functional requirements (MVP)

| ID | Requirement | Key acceptance criteria |
|---|---|---|
| FR-1 Fleet | Nodes and GPUs with model, VRAM, utilization, memory used, temperature, power, health, and assigned pods | Every value traces to a named Prometheus series or Kubernetes field; stale or missing data is shown as missing, never as zero |
| FR-2 Workloads & queues | Show the lifecycle, priority and admission of GPU Jobs in Kueue | A pending workload names its cause category (**quota**, **capacity**, **placement**, **other**) with the raw Kueue/scheduler message as evidence |
| FR-3 Serving | Show model servers running on vLLM; scale them through FR-6 | Health, endpoint, GPU allocation, TTFT, inter-token latency, tokens/s, queue depth, KV-cache usage and error rate per deployment |
| FR-4 Benchmarks | Run reproducible inference benchmarks as Kubernetes Jobs | Each run stores a manifest: instance type, GPU, driver, AMI, Kubernetes, vLLM and benchmark tool versions, model + revision, precision, server args, workload shape, concurrency, seed. Results report P50/P95/P99 TTFT and ITL, end-to-end latency, tokens/s, requests/s, GPU utilization and memory, and $ per 1M output tokens. Comparisons with differing manifests are flagged |
| FR-5 Optimization | Deterministic rules detect: allocated-but-idle GPUs, over/under-replicated serving, GPU memory pressure, queue contention | Each recommendation contains evidence (stored snapshot), problem, proposed action, expected benefit, risks, verification criteria and rollback |
| FR-6 Safe actions | Approve → execute → verify → roll back if needed | Only catalogued actions (MVP: scale serving replicas, change ClusterQueue GPU quota, change workload priority). Preconditions are re-checked at execution. Failed verification triggers automatic rollback |
| FR-7 Activity | Audit timeline of recommendations, approvals, executions, verifications, rollbacks and failures | Append-only; every infrastructure change links to its approval and actor |
| FR-8 Overview | One-screen answer to "is the fleet healthy and is it being used well?" | Every figure links to its detail view and evidence |
| FR-9 Replay | Record a live snapshot, with Dispatch's own activity log, and play it back | A bundle round-trips through the same API contracts (schema test); replay cannot reach a cluster |

## 6. Non-functional requirements

| Area | Requirement |
|---|---|
| Honesty | No fabricated numbers. Every metric shows its source. Mocked, recorded and live test evidence are labelled as such |
| Security | Least privilege: read-only API identity; executor limited to catalogued patches; no shell or arbitrary manifest execution; no AWS credentials in the app ([SECURITY.md](../SECURITY.md)) |
| Cost | Paid infrastructure only in approved, time-boxed sessions with teardown ([COST.md](COST.md)) |
| Reproducibility | A reader can recreate the cluster and rerun a benchmark from the repository alone |
| Performance | Overview loads in < 2 s against the reference cluster; telemetry views no older than one scrape interval plus 15 s |

## 7. Out of scope (MVP)

Multi-cluster, multi-tenant auth/SSO, training workloads, cluster autoscaling, MIG/time-slicing, tensor-parallel serving,
arbitrary model upload, cloud provisioning from the UI, an LLM chat interface.

## 8. Definition of done

A five-minute replay, run from the repository, backed by recorded live runs on real NVIDIA GPUs, that walks the full lifecycle, including at least
one pending-workload explanation, one measured benchmark comparison, one approved change that passes verification and one
that is rolled back.
