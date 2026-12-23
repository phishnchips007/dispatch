#!/usr/bin/env bash
# Start a GPU session: create the EKS cluster, scale up GPU nodes, write the kubeconfig.
# AWS BILLING STARTS HERE (about $1.85/h with 2 × g6.xlarge). Takes ~15–20 minutes.
#
#   GPU_NODES=2 SESSION_HOURS=4 deploy/up.sh
#   GPU_ZONES=us-east-1c,us-east-1d GPU_NODES=2 deploy/up.sh   # other zones, if the defaults have no capacity
#
# SESSION_HOURS sets the `atlas-session-expires` tag: after it, the TTL guard (base stack) scales every
# node group to zero. End the session with deploy/down.sh either way.
set -euo pipefail
cd "$(dirname "$0")"
export TF_PLUGIN_CACHE_DIR="$HOME/.terraform.d/plugin-cache"
mkdir -p "$TF_PLUGIN_CACHE_DIR"

region=us-east-1
cluster=atlas
gpu_nodes=${GPU_NODES:-2}
session_hours=${SESSION_HOURS:-4}
tf="terraform -chdir=terraform/cluster"

# --- Preflight: free checks before anything is billed ---------------------------------------------
aws sts get-caller-identity --query Arn --output text >/dev/null
quota=$(aws service-quotas get-service-quota --region "$region" --service-code ec2 --quota-code L-DB2E81BA \
  --query 'Quota.Value' --output text)
needed=$((gpu_nodes * 4))
if (($(printf '%.0f' "$quota") < needed)); then
  echo "G/VT on-demand quota is $quota vCPU; $gpu_nodes × g6.xlarge needs $needed. Request an increase first." >&2
  exit 1
fi
if aws eks describe-cluster --region "$region" --name "$cluster" >/dev/null 2>&1; then existing=yes; else existing=no; fi

hourly=$(awk -v n="$gpu_nodes" 'BEGIN { printf "%.2f", 0.10 + 0.083 + n * 0.8048 }')
echo "About to start an Atlas GPU session in $region:"
echo "  cluster: $cluster (exists: $existing)   GPU nodes: $gpu_nodes × g6.xlarge   session: ${session_hours}h"
echo "  estimated cost: ~\$${hourly}/h"
if [[ "${ATLAS_CONFIRM:-}" != "yes" ]]; then
  read -r -p "Type 'yes' to start billing: " answer
  [[ "$answer" == "yes" ]] || { echo "Cancelled; nothing created."; exit 1; }
fi

# --- Cluster ---------------------------------------------------------------------------------------
my_ip=$(curl -fsS https://checkip.amazonaws.com | tr -d '[:space:]')
$tf init -input=false >/dev/null
zones=()
if [[ -n ${GPU_ZONES:-} ]]; then # e.g. GPU_ZONES=us-east-1c,us-east-1d when the default zones have no capacity
  zones=(-var "zones=[\"${GPU_ZONES//,/\",\"}\"]")
fi
$tf apply -input=false -auto-approve -var "admin_cidrs=[\"${my_ip}/32\"]" ${zones[@]+"${zones[@]}"}

cluster_arn=$(aws eks describe-cluster --region "$region" --name "$cluster" --query cluster.arn --output text)
expires=$(($(date +%s) + session_hours * 3600))
aws eks tag-resource --region "$region" --resource-arn "$cluster_arn" --tags "atlas-session-expires=$expires"
echo "Session expires $(date -r "$expires") (the TTL guard scales nodes to zero after this)."

aws eks update-kubeconfig --region "$region" --name "$cluster" --alias atlas >/dev/null

# --- GPU nodes -------------------------------------------------------------------------------------
gpu_group=$($tf output -raw gpu_node_group)
aws eks update-nodegroup-config --region "$region" --cluster-name "$cluster" --nodegroup-name "$gpu_group" \
  --scaling-config "minSize=0,maxSize=$gpu_nodes,desiredSize=$gpu_nodes" >/dev/null
echo "Waiting for $gpu_nodes GPU node(s)..."
aws eks wait nodegroup-active --region "$region" --cluster-name "$cluster" --nodegroup-name "$gpu_group"
ready=0
for _ in $(seq 1 60); do
  ready=$(kubectl --context atlas get nodes -l atlas.dev/pool=gpu --no-headers 2>/dev/null | grep -c ' Ready' || true)
  ((ready >= gpu_nodes)) && break
  sleep 10
done
kubectl --context atlas get nodes -L atlas.dev/pool,node.kubernetes.io/instance-type,topology.kubernetes.io/zone
if ((ready < gpu_nodes)); then
  echo "Only $ready of $gpu_nodes GPU nodes are Ready (capacity shortage?). Billing continues: fix or run deploy/down.sh." >&2
  exit 1
fi

echo
echo "Cluster ready. Platform components (GPU Operator, Kueue, Prometheus) are installed in the next step."
echo "End the session with: deploy/down.sh"
