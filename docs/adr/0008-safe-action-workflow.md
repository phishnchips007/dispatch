# 0008 — Typed action catalogue with approve, verify and roll back

Status: Accepted (2026-12-19)

**Context.** Dispatch changes real infrastructure. Changes must be bounded, approved, auditable, verified and reversible, and
no component — least of all an LLM — may run arbitrary commands.

**Decision.** An action is a typed object from a closed catalogue. MVP catalogue:

| Action | Target | Bounds | Rollback |
|---|---|---|---|
| `scale_serving` | `deployments/scale` in `serving` | replicas 0..N where N = GPUs in the flavor | previous replica count |
| `set_queue_gpu_quota` | named ClusterQueue | 0..total GPUs | previous quota |
| `set_workload_priority` | `kueue.x-k8s.io/priority-class` label on batch Jobs | catalogued priority classes only | previous class |

State machine: `proposed → approved → executing → verifying → verified | rolled_back | failed`, with `rejected` and
`expired` from `proposed`/`approved`. Execution re-checks preconditions (resource version unchanged, bounds, condition still
true) and stores the previous spec first. Verification criteria are part of the action, evaluated for a bounded window.

**Alternatives.** GitOps PRs (strong practice, but adds a Git server/Argo to the demo loop; possible stretch).
Free-form kubectl or manifest apply (unsafe). Fully automatic remediation (removes the human from the loop).

**Trade-offs.** New capabilities need a new catalogued action with tests; deliberately slow to extend.

**Failure modes.** Concurrent change by someone else → resource-version conflict → `failed`, no retry. Verification never
conclusive → rollback after the window. Executor crash mid-action → on restart, actions in `executing` are reconciled
against the stored previous spec.

**Verification.** State-machine unit tests including every illegal transition; RBAC tests that the executor can do exactly
the catalogue and nothing else; a live scenario with a failed verification and rollback.

**Amendment (2026-12-20).** Executor grants are chosen so no permitted patch can change what code runs, because
RBAC cannot restrict patched fields: `deployments/scale` (never `deployments`) in `serving`, `patch` on Jobs in
`batch` (container specs are immutable after creation), and `patch` on the two named ClusterQueues. Whether Kueue
re-evaluates an already-queued Workload's priority when the Job label changes was checked
before `set_workload_priority` was added (next amendment).

**Amendment (2026-12-22, checked on kind with Kueue v0.21.2).**
- "Resource version unchanged" becomes: **the values to be changed, the object's uid and (Deployments, ClusterQueues) its
  spec `generation` are unchanged since the proposal**. A resourceVersion also changes on status updates: a ClusterQueue
  gets a new one whenever any workload is admitted, so valid approvals would fail. The resourceVersion still guards each
  write: the patch names the version read just before it. If that conflicts, the executor reads again, and
  writes only if the value is still the approved one; otherwise the action is `failed`.
- `set_workload_priority` works on queued Jobs: Kueue updated the Workload's priority within 2 s of the label change.
  **It can evict a running lower-priority workload** in the same queue (`withinClusterQueue: LowerPriority`), which a
  rollback does not undo. The approval must show this risk.
- Kueue refuses to remove a priority class, so a Job without one is refused: its change could not be rolled back.
