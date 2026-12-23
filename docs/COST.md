# Dispatch — Cost

GPU time is the main cost, so the cluster exists only during time-boxed sessions and is destroyed after each one.

## Prices (AWS Price List API, us-east-1, Linux on-demand, checked 2026-12-19)

| Item | Price |
|---|---|
| g6.xlarge (1 × NVIDIA L4, 24 GB) | $0.8048 / h |
| EKS control plane (standard support) | $0.10 / h |
| t3.large system node | ~$0.083 / h |
| Public IPv4 address | $0.005 / h each |
| gp3 EBS | ~$0.08 / GB-month |
| ECR storage | $0.10 / GB-month |

A 4-hour session with 2 GPU nodes costs about **$7.40**.

## Controls

| Control | Where |
|---|---|
| Monthly AWS budget with alerts at 50% and 80% actual and 100% forecast | `deploy/terraform/base` |
| No GPU nodes unless `up.sh` asks for them | `deploy/terraform/cluster` |
| Session limit: a scheduled Lambda scales every node group of an expired cluster to 0 | `deploy/terraform/base` |
| Before anything is created: GPU quota check, hourly estimate, typed confirmation | `deploy/up.sh` |
| Teardown removes load balancers and volumes, destroys the cluster, then runs the leftover check | `deploy/down.sh` |
| Read-only leftover check: clusters, GPU instances, volumes, load balancers, idle addresses | `scripts/cost-check.sh` |

## Sessions

Estimates from the prices above and each session's length, not billed amounts. Dates are UTC.

| Date | Length | Purpose | Estimate |
|---|---|---|---|
| 2026-12-20 | 1.2 h | First bring-up and verification | ~$2.20 |
| 2026-12-21 | 0.8 h | Pending workloads and serving under load, recorded | ~$1.40 |
| 2026-12-21 | 0.6 h | Benchmarks: no g6.xlarge capacity in two zones, torn down | ~$0.15 |
| 2026-12-21 | 0.9 h | Benchmarks: a rollout deadline was too short for the 8B model, torn down | ~$1.10 |
| 2026-12-21 | 1.2 h | Benchmarks: stopped by a network outage, torn down | ~$1.60 |
| 2026-12-22 | 3.9 h | Benchmarks: 36 of 36 runs | ~$6.40 |
| 2026-12-23 | 1.6 h | Four failure scenarios recorded | ~$2.40 |
| **Total** | **~10 h** | | **~$15** |
