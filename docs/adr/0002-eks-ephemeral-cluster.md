# 0002 — EKS with an ephemeral cluster stack

Status: Accepted (2026-12-19)

**Context.** Real GPU time is the main cost. The cluster must be cheap to keep and quick to recreate identically.

**Decision.** Amazon EKS (Kubernetes 1.36, us-east-1) with managed node groups, built by Terraform in two stacks:
`deploy/terraform/base` (long-lived, near-free: ECR, S3 weights cache, GitHub OIDC role, budget, session-TTL guard) and
`deploy/terraform/cluster` (VPC with public subnets and no NAT, EKS, a small system node group, a GPU node group with
`desired=0` by default). `deploy/up.sh` / `down.sh` create and destroy the cluster each session. Dispatch never provisions.
The account's existing GitHub OIDC provider is looked up with a data source, not created.

**Alternatives.** Self-managed kubeadm/k3s on EC2 (saves $0.10/h, less representative, more toil). EKS Auto Mode (hides the
GPU stack we want to demonstrate; no time-slicing). A long-running cluster (cost).

**Trade-offs.** ~15 min bring-up per session. Public node IPs (acceptable for an isolated demo; security groups restrict
inbound). No cluster autoscaling in the MVP.

**Failure modes.** Forgotten session → budget alarm + TTL guard scales GPU nodes to zero + `scripts/cost-check.sh`.
L4 capacity unavailable in an AZ → node group spans ≥2 AZs; documented fallback region. The OIDC provider is
shared by the whole account → the stack only reads it and never destroys it.

**Verification.** `terraform validate`/`fmt` in CI. Each session log records bring-up time, teardown confirmation and the
cost-check output.
