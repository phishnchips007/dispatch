#!/usr/bin/env bash
# Connect Atlas (running on this machine) to the cluster for a work session:
#   - checks the RBAC matrix (scripts/rbac-check.sh) before handing out any credential
#   - a read-only kubeconfig for the API (atlas-reader)
#   - a catalogue-only kubeconfig for the executor (atlas-executor)
#   - local tunnels to Prometheus and, if deployed, vllm-hello
# Writes the settings to deploy/.session.env (git-ignored). Ctrl-C closes the tunnels.
# Tokens are short-lived ServiceAccount tokens; nothing here touches AWS.
#
#   deploy/connect.sh
#   KUBE_CONTEXT=kind-atlas deploy/connect.sh      # local kind cluster (fake GPUs)
set -euo pipefail
cd "$(dirname "$0")"

context=${KUBE_CONTEXT:-atlas}
case "$context" in
  atlas | kind-*) ;;
  *) echo "Refusing context '$context': only 'atlas' or a kind-* context." >&2; exit 1 ;;
esac
token_hours=${TOKEN_HOURS:-8}
k() { kubectl --context "$context" "$@"; }

KUBE_CONTEXT=$context ../scripts/rbac-check.sh >/dev/null || {
  echo "RBAC matrix check failed; not issuing credentials. Run scripts/rbac-check.sh for details." >&2
  exit 1
}

cluster=$(kubectl config view -o jsonpath="{.contexts[?(@.name==\"$context\")].context.cluster}")
server=$(kubectl config view -o jsonpath="{.clusters[?(@.name==\"$cluster\")].cluster.server}")
ca=$(kubectl config view --raw -o jsonpath="{.clusters[?(@.name==\"$cluster\")].cluster.certificate-authority-data}")
[[ -n "$server" && -n "$ca" ]] || { echo "Could not read server/CA for context '$context'." >&2; exit 1; }

umask 077
kubeconfig_for() { # service account name -> path of a kubeconfig holding only its token
  local account=$1 file="$HOME/.kube/$context-$1" token
  token=$(k -n atlas-system create token "$account" --duration="${token_hours}h")
  cat >"$file" <<KUBE
apiVersion: v1
kind: Config
clusters: [{name: $context, cluster: {server: "$server", certificate-authority-data: "$ca"}}]
users: [{name: $account, user: {token: "$token"}}]
contexts: [{name: $account, context: {cluster: $context, user: $account}}]
current-context: $account
KUBE
  echo "$file"
}

reader=$(kubeconfig_for atlas-reader)
executor=$(kubeconfig_for atlas-executor)

# The reader kubeconfig must really be read-only, not just look like it.
if [[ "$(kubectl --kubeconfig "$reader" auth can-i patch deployments/scale -n serving 2>/dev/null || true)" != "no" ]]; then
  echo "Reader kubeconfig can patch; aborting." >&2
  exit 1
fi

cat >.session.env <<ENV
ATLAS_MODE=live
ATLAS_CLUSTER=$context
ATLAS_REGION=us-east-1
ATLAS_KUBECONFIG=$reader
ATLAS_EXECUTOR_KUBECONFIG=$executor
ATLAS_PROMETHEUS_URL=http://127.0.0.1:9090
ATLAS_STATE=$(cd .. && pwd)/.atlas/$context.db
ATLAS_VLLM_URL=http://127.0.0.1:8001
ATLAS_TOKEN_EXPIRES=$(($(date +%s) + token_hours * 3600))
ENV
echo "Session settings written to deploy/.session.env (tokens valid ${token_hours}h)"
echo "  reader:   $reader"
echo "  executor: $executor"

# A port-forward is pinned to one pod and dies when that pod is replaced, so each tunnel reconnects.
# Tunnels use the admin context: the reader deliberately cannot port-forward.
forward() { # namespace service local:remote
  while true; do
    if k -n "$1" get svc "$2" >/dev/null 2>&1; then
      k -n "$1" port-forward --address 127.0.0.1 "svc/$2" "$3" >/dev/null 2>&1 || true
    fi
    sleep 2
  done
}
forward monitoring prometheus-server 9090:80 &
forward serving vllm-hello 8001:8000 &
trap 'kill 0' EXIT
echo "Tunnels: Prometheus http://127.0.0.1:9090, vllm-hello http://127.0.0.1:8001 (when deployed). Ctrl-C to close."
wait
