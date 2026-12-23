#!/usr/bin/env bash
# Local, free test cluster for scheduling tests (TESTING.md level "kind").
#
# FAKE GPUs: the "gpu" worker advertises nvidia.com/gpu: 2 by patching node status. Nothing here
# has a real GPU, driver or DCGM. It exercises Kueue admission, quotas, priorities and preemption,
# and Kubernetes placement, only. Workloads that actually call the GPU will fail here, by design.
#
#   scripts/kind-up.sh          # create cluster kind-atlas and install the platform (no GPU Operator)
#   kind delete cluster --name atlas
set -euo pipefail
cd "$(dirname "$0")/.."

name=atlas
context=kind-$name

if ! grep -qx "$name" <<<"$(kind get clusters)"; then
  kind create cluster --name "$name" --wait 120s --config - <<'EOF'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
  - role: control-plane
  - role: worker
    labels:
      atlas.dev/pool: system
  - role: worker
    labels:
      atlas.dev/pool: gpu
      node.kubernetes.io/instance-type: g6.xlarge
EOF
fi

gpu_node=$(kubectl --context "$context" get nodes -l atlas.dev/pool=gpu -o jsonpath='{.items[0].metadata.name}')
kubectl --context "$context" taint node "$gpu_node" nvidia.com/gpu=true:NoSchedule --overwrite >/dev/null
kubectl --context "$context" label node "$gpu_node" atlas.dev/fake-gpu=true --overwrite >/dev/null
kubectl --context "$context" patch node "$gpu_node" --subresource=status --type=json \
  -p '[{"op":"add","path":"/status/capacity/nvidia.com~1gpu","value":"2"}]' >/dev/null
echo "Node $gpu_node advertises 2 FAKE nvidia.com/gpu."

KUBE_CONTEXT=$context SKIP_GPU_OPERATOR=1 deploy/platform.sh
