# Fixture: cohort reclaim on fake GPUs (kind)

Evidence level: **kind, FAKE GPUs** (TESTING.md). Captured 2026-12-20 from `scripts/kind-up.sh`
(Kueue v0.21.2, `deploy/platform/manifests/kueue-queues.yaml`). No real GPU was involved.

Sequence:
1. batch submitted 3 one-GPU Jobs (busybox stand-ins for `gpu-smoke.yaml`): 2 admitted — batch's
   nominal GPU plus one borrowed from serving — and 1 `WaitingForQuota`
   ("insufficient unused quota for nvidia.com/gpu in flavor l4, 1 more needed").
2. serving created a one-GPU Deployment (priority `serving-high`): Kueue preempted the borrowing
   batch Job ("reclamation within the cohort") and admitted serving.
3. For ~30 s the admitted serving pod was `Pending` with `FailedScheduling: Insufficient nvidia.com/gpu`
   while the preempted pod terminated — admitted by quota, blocked by physical capacity.

Use: pending-cause classifier tests (quota vs capacity), preemption timeline.
