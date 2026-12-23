# Evidence: failure scenarios (live)

Level: **live** (EKS, 2 x g6.xlarge, 1 NVIDIA L4 each, us-east-1c and us-east-1d). Recorded by
`scripts/scenarios.py 5 4 8 1` on 2026-12-23, 03:24–04:21 UTC, at commit 264550e. One replay bundle per scenario, scrubbed.

Nobody watched: the script caused each problem with the admin context, and proposed and approved through Atlas's API as
`scenario-script`. The rules, the checks, the change, the verification and the rollback are Atlas's own.

| Bundle | Caused by the script | Done by Atlas |
|---|---|---|
| `5-idle-gpu` | A batch Job that holds a GPU and sleeps | R1 fired after 10 minutes at 0 % utilization; advice only, no change |
| `4-latency-under-load` | 40 requests kept in flight (512 tokens in, 128 out) against one BF16 replica of Qwen3-8B | R2-out fired; scale-out to 2 replicas approved 03:41:50, verified 03:54:06 when both were available and the overload had ended |
| `8-failed-scale-out` | A pod outside Kueue on the second GPU, then a scale-out proposed by the script, not by a rule | The second replica never became available; rolled back to 1 replica after the 20-minute window (04:00:14 to 04:20:18) |
| `1-repeated-evictions` | Two batch Jobs, one on a GPU borrowed from serving; serving took it back twice (placeholder pods, no model) | R4 fired; GPU quota moved from serving to batch, verified |

Scenario 4, same load throughout:

| Figure | One replica | Two replicas |
|---|---|---|
| P95 time to first token | 17.8 s (the lowest 5-minute P95 in the rule's 5-minute window) | 0.753 s (5-minute P95 at capture) |
| Requests waiting | at least 5 | 0 |
| Output | 264 tokens/s (highest in 15 minutes) | 399 tokens/s (5-minute rate) |

How to read these:

- One run of each scenario, one model, one prompt shape. The latency figures come from vLLM's histograms, so they are
  interpolated within a bucket.
- The "one replica" figures are the rule's evidence from the last time it fired, as the second replica became available;
  its windows cover the time before that. The two-replica figures were captured more than 5 minutes after verification.
- In `8-failed-scale-out` R1 also fired, correctly: the blocker pod and the model server without traffic were both idle.
- Not here: R3 and `set_workload_priority` (no live evidence).
