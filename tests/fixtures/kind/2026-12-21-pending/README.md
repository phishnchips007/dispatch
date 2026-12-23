# Fixture: pending causes on fake GPUs (kind)

Evidence level: **kind, FAKE GPUs** (TESTING.md). Recorded 2026-12-21 by `scripts/record-pending.sh`
(Kueue v0.21.2, `deploy/platform/manifests/kueue-queues.yaml`). No real GPU was involved. Each folder is a
replay bundle holding one point-in-time snapshot, written by `python -m atlas.recorder capture`
reading as atlas-reader (scrubbed); see the script for how each was made.
Regenerate by running the script; do not edit by hand.
