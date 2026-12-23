#!/usr/bin/env bash
# Install the platform layer into the Atlas cluster: GPU Operator, Prometheus, Kueue, queues.
# Idempotent (helm upgrade --install, kubectl apply). Run after deploy/up.sh. Takes ~5 minutes.
#
#   deploy/platform.sh                                         # the EKS cluster (context "atlas")
#   KUBE_CONTEXT=kind-atlas SKIP_GPU_OPERATOR=1 deploy/platform.sh   # local kind validation, no GPUs
#
# Workloads are separate, so the platform can be checked before anything uses a GPU:
#   kubectl --context atlas create -f deploy/platform/workloads/gpu-smoke.yaml
#   kubectl --context atlas apply  -f deploy/platform/workloads/vllm-hello.yaml
set -euo pipefail
cd "$(dirname "$0")/platform"
# shellcheck source=platform/versions.env
# shellcheck disable=SC1091 # deploy/platform/versions.env, sourced after cd
source versions.env

context=${KUBE_CONTEXT:-atlas}
case "$context" in
  atlas | kind-*) ;;
  *) echo "Refusing to install into context '$context': only 'atlas' or a kind-* context." >&2; exit 1 ;;
esac
k() { kubectl --context "$context" "$@"; }
h() { helm --kube-context "$context" "$@"; }

k get nodes >/dev/null # fails fast if the cluster is unreachable
echo "Installing the Atlas platform into context '$context'"

helm repo add nvidia https://helm.ngc.nvidia.com/nvidia >/dev/null 2>&1 || true
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo update nvidia prometheus-community >/dev/null

if [[ "${SKIP_GPU_OPERATOR:-}" != "1" ]]; then
  echo "== GPU Operator $GPU_OPERATOR_VERSION"
  h upgrade --install gpu-operator nvidia/gpu-operator --version "$GPU_OPERATOR_VERSION" \
    --namespace gpu-operator --create-namespace -f values/gpu-operator.yaml --wait --timeout 10m
else
  echo "== GPU Operator skipped (SKIP_GPU_OPERATOR=1)"
fi

echo "== Prometheus chart $PROMETHEUS_CHART_VERSION"
h upgrade --install prometheus prometheus-community/prometheus --version "$PROMETHEUS_CHART_VERSION" \
  --namespace monitoring --create-namespace -f values/prometheus.yaml --wait --timeout 10m

echo "== Kueue $KUEUE_VERSION"
h upgrade --install kueue oci://registry.k8s.io/kueue/charts/kueue --version "$KUEUE_VERSION" \
  --namespace kueue-system --create-namespace --wait --timeout 10m
# The webhook must answer before Kueue objects can be created.
k -n kueue-system rollout status deploy/kueue-controller-manager --timeout=5m
for _ in $(seq 1 30); do
  k apply --dry-run=server -f manifests/kueue-queues.yaml >/dev/null 2>&1 && break
  sleep 5
done

echo "== Namespaces, queues and Atlas identities"
k apply -f manifests/namespaces.yaml
k apply -f manifests/kueue-queues.yaml
k apply -f manifests/atlas-rbac.yaml

echo
k get clusterqueues,localqueues -A
if [[ "${SKIP_GPU_OPERATOR:-}" != "1" ]]; then
  echo
  echo "GPU nodes (allocatable nvidia.com/gpu, GPU product label):"
  k get nodes -l atlas.dev/pool=gpu \
    -o custom-columns='NODE:.metadata.name,GPUS:.status.allocatable.nvidia\.com/gpu,PRODUCT:.metadata.labels.nvidia\.com/gpu\.product'
fi
