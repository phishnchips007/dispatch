# 0003 — GPU stack: AL2023 NVIDIA AMI + GPU Operator (driver and toolkit disabled)

Status: Accepted (2026-12-19), with an open check on DRA

**Context.** Pods must see GPUs, nodes must carry GPU labels, and GPU telemetry must reach Prometheus. AWS's EKS-optimized
AL2023 NVIDIA AMI already ships the driver (580 LTS branch) and container toolkit, but not the device plugin or DRA driver.
AWS recommends the NVIDIA DRA driver for new deployments on Kubernetes ≥ 1.34 and documents that the GPU Operator on these
AMIs must have its driver and toolkit installation disabled.

**Decision.** AL2023 NVIDIA AMI + NVIDIA GPU Operator (Helm, pinned) with `driver.enabled=false`, `toolkit.enabled=false`.
The operator supplies the device plugin (`nvidia.com/gpu` extended resource), GPU Feature Discovery labels and DCGM Exporter.

**Alternatives.** Device plugin + standalone DCGM Exporter Helm charts (fewer components, more hand assembly, no GFD
validation). NVIDIA DRA driver (AWS's forward-looking recommendation; deferred until Kueue's DRA support is confirmed
adequate for quota accounting). Bottlerocket (ships its own device plugin; less familiar for operators).

**Trade-offs.** The operator is a larger dependency. Extended-resource GPUs are whole-GPU only, which is fine on single-L4 nodes.

**Failure modes.** Double driver install / toolkit mismatch → pods fail to start with CUDA errors. DCGM Exporter not
scraped → Dispatch shows GPU telemetry as missing, not zero.

**Verification.** `nvidia-smi` in a pod requesting `nvidia.com/gpu: 1`; `DCGM_FI_DEV_GPU_UTIL` present in
Prometheus for every GPU; node labels include `nvidia.com/gpu.product`. Open item: evaluate Kueue + DRA, record result as a new ADR.
