# 0004 — Kueue for quotas, priority and admission

Status: Accepted (2026-12-19)

**Context.** Shared GPU clusters need team quotas, priorities, preemption and an answer to "why is this pending?".

**Decision.** Kueue (pinned release) with one ResourceFlavor per GPU type, a ClusterQueue with an `nvidia.com/gpu` quota,
LocalQueues per namespace and two WorkloadPriorityClasses (`serving-high`, `batch-low`). Dispatch submits Jobs labelled with
a LocalQueue and reads Kueue `Workload` objects; it never admits or schedules itself.

**Alternatives.** Plain ResourceQuota (rejects pods instead of queueing them; no priorities across queues). Volcano or
YuniKorn (replace or extend the scheduler; heavier, less standard on EKS). Custom scheduling in Dispatch (redundant).

**Trade-offs.** Kueue's API is still `v1beta*`; field names can change between releases.

**Failure modes.** Quota admits a workload that no node can fit → pod stays `Pending` with `FailedScheduling`; Dispatch
must distinguish this (capacity/placement) from Kueue quota pending. Kueue controller down → new workloads never admitted;
Dispatch shows the controller's health.

**Verification.** Contract tests over recorded Kueue objects for each pending category; live scenario tests 1–2 in TESTING.md.
