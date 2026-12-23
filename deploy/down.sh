#!/usr/bin/env bash
# End a GPU session: remove the cluster stack, then check nothing billable is left behind.
# The base stack (ECR, S3 weights cache, budget, TTL guard) stays.
set -euo pipefail
cd "$(dirname "$0")"
export TF_PLUGIN_CACHE_DIR="$HOME/.terraform.d/plugin-cache"

# Load balancers and volumes created by Kubernetes are not in Terraform state. Remove them while the
# cluster still exists so they are not orphaned (an orphaned load balancer also blocks VPC removal).
if kubectl --context atlas get ns >/dev/null 2>&1; then
  kubectl --context atlas delete svc --all-namespaces --field-selector spec.type=LoadBalancer --wait=true || true
  kubectl --context atlas delete pvc --all-namespaces --all --wait=true || true
fi

terraform -chdir=terraform/cluster init -input=false >/dev/null
# admin_cidrs only matters when creating or updating; any valid value works here.
terraform -chdir=terraform/cluster destroy -input=false -auto-approve -var 'admin_cidrs=["127.0.0.1/32"]'
kubectl config delete-context atlas >/dev/null 2>&1 || true

../scripts/cost-check.sh
