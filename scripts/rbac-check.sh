#!/usr/bin/env bash
# Asserts Atlas's RBAC matrix (deploy/platform/manifests/atlas-rbac.yaml) against the API server,
# using impersonation from an admin context. Read-only. Exits 1 on any mismatch.
#
#   scripts/rbac-check.sh                       # context "atlas"
#   KUBE_CONTEXT=kind-atlas scripts/rbac-check.sh
set -euo pipefail
context=${KUBE_CONTEXT:-atlas}
sa=system:serviceaccount:atlas-system
failures=0

# identity  expected  verb  resource[:subresource]  namespace(- = cluster scope)
# Subresources use ':' because kubectl reads 'deployments/scale' as a Deployment NAMED 'scale'.
matrix=$(cat <<'EOF'
reader   yes list   nodes                         -
reader   yes watch  pods                          serving
reader   yes list   workloads.kueue.x-k8s.io      batch
reader   yes get    clusterqueues.kueue.x-k8s.io  -
reader   yes list   events                        batch
reader   no  get    secrets                       serving
reader   no  get    secrets                       kube-system
reader   no  create pods:exec                     serving
reader   no  create pods:portforward              serving
reader   no  patch  deployments:scale             serving
reader   no  patch  clusterqueues.kueue.x-k8s.io  -
reader   no  create jobs                          batch
reader   no  delete pods                          serving
executor yes list   nodes                         -
executor yes patch  deployments:scale             serving
executor yes patch  jobs                          batch
executor no  patch  deployments                   serving
executor no  patch  deployments:scale             batch
executor no  patch  deployments:scale             kube-system
executor no  create deployments                   serving
executor no  delete deployments                   serving
executor no  delete pods                          serving
executor no  create pods                          serving
executor no  create pods:exec                     serving
executor no  get    secrets                       serving
executor no  patch  jobs                          serving
executor no  create jobs                          batch
executor no  delete jobs                          batch
executor no  patch  nodes                         -
executor no  create clusterqueues.kueue.x-k8s.io  -
executor no  delete clusterqueues.kueue.x-k8s.io  -
executor no  patch  resourceflavors.kueue.x-k8s.io -
executor no  create clusterrolebindings           -
EOF
)

check() { # identity expected verb resource[:subresource] namespace [resourceName]
  local flags=() target=${4%%:*}
  [[ "$4" == *:* ]] && flags+=(--subresource "${4#*:}")
  [[ "$5" != "-" ]] && flags+=(-n "$5")
  [[ -n "${6:-}" ]] && target="$target/$6"
  # A '/' in the resource would be read as a resource NAME, and an unknown type makes can-i answer
  # "no" for any restricted identity: both would make a "no" expectation pass vacuously.
  if [[ "$4" == */* ]]; then
    echo "MALFORMED $1 $3 $4: use resource:subresource, not resource/subresource"
    failures=$((failures + 1))
    return
  fi
  local got err
  err=$(mktemp)
  got=$(kubectl --context "$context" auth can-i "$3" "$target" ${flags[@]+"${flags[@]}"} --as="$sa:atlas-$1" 2>"$err" || true)
  if grep -q "doesn't have a resource type" "$err"; then
    echo "MALFORMED $1 $3 $4: unknown resource type"
    failures=$((failures + 1))
    rm -f "$err"
    return
  fi
  rm -f "$err"
  if [[ "$got" == "$2" ]]; then
    printf 'ok   %-8s %-3s %-6s %s %s\n' "$1" "$2" "$3" "$target" "$5"
  else
    printf 'FAIL %-8s expected %s, got %s: %s %s %s\n' "$1" "$2" "${got:-error}" "$3" "$target" "$5"
    failures=$((failures + 1))
  fi
}

while read -r identity expected verb resource namespace; do
  check "$identity" "$expected" "$verb" "$resource" "$namespace"
done <<<"$matrix"

# resourceNames: only the two named ClusterQueues may be patched.
check executor yes patch clusterqueues.kueue.x-k8s.io - serving
check executor yes patch clusterqueues.kueue.x-k8s.io - batch
check executor no patch clusterqueues.kueue.x-k8s.io - other-team

echo
if ((failures)); then
  echo "$failures RBAC expectation(s) failed."
  exit 1
fi
echo "RBAC matrix holds."
