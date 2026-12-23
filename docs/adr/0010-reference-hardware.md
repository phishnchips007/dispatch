# 0010 — g6.xlarge (NVIDIA L4) on-demand as reference hardware

Status: Accepted (2026-12-19)

**Context.** Benchmarks and scenarios need a fixed, affordable, current-generation GPU.

**Decision.** GPU node group of 2 × g6.xlarge (1 × L4 24 GB, 4 vCPU, 16 GiB), on-demand, us-east-1. Prices on 2026-12-19
from the AWS Price List API: $0.8048/h on-demand; spot minimum $0.6794/h. Reference model: an Apache-2.0 7–8B instruct
model in BF16, plus FP8 for the precision comparison (L4 supports FP8); a 0.5–1.5B model for cheap contention scenarios.

**Alternatives.** g4dn.xlarge (T4, $0.526/h; no BF16/FP8, 16 GB). g5.xlarge (A10G, $1.006/h; more expensive for the same VRAM).
g6e.xlarge (L40S 48 GB, $1.861/h). g6.12xlarge (4 × L4, $4.60/h; needed only for tensor parallelism, a stretch goal).
Spot (~15% cheaper now; interruptions corrupt benchmark runs).

**Trade-offs.** 24 GB limits model size and context length; 4 vCPU / 16 GiB RAM limits CPU-side tokenization and model loading speed.

**Failure modes.** Capacity shortage → second AZ / fallback region. Price change → COST.md re-checked before each phase.

**Verification.** Every benchmark manifest records instance type, GPU, driver and AMI ID.
