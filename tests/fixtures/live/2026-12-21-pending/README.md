# Fixture: pending causes on real GPUs (live EKS session)

Evidence level: **live**: EKS, 2 x g6.xlarge with one NVIDIA L4 each, during an approved paid session. Recorded 2026-12-21 by `scripts/record-pending.sh` (Kueue v0.21.2,
`deploy/platform/manifests/kueue-queues.yaml`). Each folder is a replay bundle holding one
point-in-time snapshot, written by `python -m atlas.recorder capture` reading as atlas-reader (scrubbed); see the
script for how each was made. Regenerate by running the script; do not edit by hand.
