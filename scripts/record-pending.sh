#!/usr/bin/env bash
# Records the pending-cause scenarios as replay bundles, for classifier tests.
#
# On kind (FAKE GPUs, scripts/kind-up.sh) this exercises Kueue admission and Kubernetes placement only. On the
# `atlas` EKS context it records the same scenarios on real GPUs during an approved paid session; run it before
# vllm-hello is deployed, so both GPUs are free as on kind. Each scenario creates busybox Jobs in `batch`, waits for
# Kueue and the scheduler to settle, saves a point-in-time snapshot, then deletes what it created.
#
#   quota            3 one-GPU Jobs; the cohort holds 2 GPUs, so one waits for quota
#   capacity         a pod outside Kueue holds 1 of the 2 GPUs; Kueue admits 2 Jobs, one cannot be placed
#   placement-node   admitted, but the pod's node selector matches no node
#   placement-flavor the pod asks for an instance type the l4 flavor does not have, so Kueue cannot assign it
#
# Each snapshot is taken by `python -m atlas.recorder capture` reading as atlas-reader through deploy/connect.sh,
# so there is one bundle writer and one scrubber.
#
#   scripts/record-pending.sh                       # kind: tests/fixtures/kind/<date>-pending/<scenario>/
#   KUBE_CONTEXT=atlas scripts/record-pending.sh    # paid session: tests/fixtures/live/<date>-pending/<scenario>/
set -euo pipefail
cd "$(dirname "$0")/.."

context=${KUBE_CONTEXT:-kind-atlas}
case "$context" in
  kind-*)
    level=kind; hardware="kind, FAKE GPUs (2 advertised on one node)"; account=() ;;
  atlas)
    level=live; hardware="EKS, 2 x g6.xlarge (1 NVIDIA L4 each)"
    # The recorder holds no AWS credentials; the account ID to scrub comes from this (admin) shell.
    account=(--account-id "$(aws sts get-caller-identity --query Account --output text)") ;;
  *) echo "Refusing context '$context': this creates and deletes Jobs, so kind-* or atlas only." >&2; exit 1 ;;
esac
k() { kubectl --context "$context" "$@"; }
k get nodes >/dev/null || { echo "cluster '$context' is not reachable" >&2; exit 1; }
if [[ -n $(k -n serving get pods -o name 2>/dev/null) ]]; then
  echo "Pods are running in 'serving'; the scenarios assume both GPUs are free. Run this before vllm-hello." >&2
  exit 1
fi

out=tests/fixtures/$level/$(date -u +%F)-pending
kueue=$(k -n kueue-system get deploy kueue-controller-manager -o jsonpath='{.spec.template.spec.containers[0].image}')
kueue=${kueue##*:}
settle=${SETTLE_SECONDS:-20}

job() { # name [nodeSelector key=value]
  local selector=""
  [[ -n "${2:-}" ]] && selector="nodeSelector: {${2%%=*}: ${2#*=}}"
  k create -f - >/dev/null <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: $1
  namespace: batch
  labels: {kueue.x-k8s.io/queue-name: batch, kueue.x-k8s.io/priority-class: batch-low, atlas.dev/scenario: "true"}
spec:
  suspend: true
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      $selector
      containers:
        - name: sleep
          image: busybox:1.37
          command: [sleep, "3600"]
          resources:
            requests: {cpu: 10m, memory: 16Mi, nvidia.com/gpu: 1}
            limits: {memory: 16Mi, nvidia.com/gpu: 1}
EOF
}

blocker() { # a pod Kueue does not manage (no queue label), holding one GPU on the GPU node
  k create -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata: {name: gpu-blocker, namespace: default, labels: {atlas.dev/scenario: "true"}}
spec:
  nodeSelector: {atlas.dev/pool: gpu}
  tolerations: [{key: nvidia.com/gpu, operator: Exists, effect: NoSchedule}]
  containers:
    - name: sleep
      image: busybox:1.37
      command: [sleep, "3600"]
      resources:
        requests: {cpu: 10m, memory: 16Mi, nvidia.com/gpu: 1}
        limits: {memory: 16Mi, nvidia.com/gpu: 1}
EOF
  k -n default wait --for=condition=Ready pod/gpu-blocker --timeout=120s >/dev/null
}

cleanup() {
  k -n batch delete jobs -l atlas.dev/scenario=true --wait=true >/dev/null 2>&1 || true
  k -n batch delete pods -l batch.kubernetes.io/controller-uid --wait=true >/dev/null 2>&1 || true
  k -n default delete pod gpu-blocker --ignore-not-found --wait=true >/dev/null 2>&1 || true
}

record() { # scenario
  rm -rf "${out:?}/$1"
  uv run python -m atlas.recorder capture "$out/$1" --scenario "$1" --version "kueue=$kueue" \
    --hardware "$hardware" ${account[@]+"${account[@]}"}
}

settled() { sleep "$settle"; record "$1"; cleanup; }

# Credentials and the Prometheus tunnel, in their own process group (connect.sh ends with `trap 'kill 0'`).
log=$(mktemp)
set -m
KUBE_CONTEXT=$context TOKEN_HOURS=1 deploy/connect.sh >"$log" 2>&1 &
connect=$!
set +m
trap 'cleanup; kill -- -$connect 2>/dev/null || true; rm -f "$log"' EXIT
for _ in $(seq 60); do
  grep -q "Session settings written" "$log" && curl -sf -o /dev/null http://127.0.0.1:9090/-/ready && break
  kill -0 "$connect" 2>/dev/null || { cat "$log" >&2; exit 1; }
  sleep 1
done
set -a
# shellcheck disable=SC1091 # written by deploy/connect.sh at run time, git-ignored
. deploy/.session.env
set +a
cleanup

for n in 1 2 3; do job "quota-$n"; done
settled quota

blocker
job capacity-1; job capacity-2
settled capacity

job placement-node-1 atlas.dev/zone=nowhere
settled placement-node

job placement-flavor-1 node.kubernetes.io/instance-type=g6.2xlarge
settled placement-flavor

if [[ $level == kind ]]; then
  title="pending causes on fake GPUs (kind)"
  what="**kind, FAKE GPUs** (TESTING.md). No real GPU was involved."
else
  title="pending causes on real GPUs (live EKS session)"
  what="**live**: EKS, 2 x g6.xlarge with one NVIDIA L4 each, during an approved paid session."
fi
cat >"$out/README.md" <<EOF
# Fixture: $title

Evidence level: $what Recorded $(date -u +%F) by \`scripts/record-pending.sh\` (Kueue $kueue,
\`deploy/platform/manifests/kueue-queues.yaml\`). Each folder is a replay bundle holding one
point-in-time snapshot, written by \`python -m atlas.recorder capture\` reading as atlas-reader (scrubbed); see the
script for how each was made. Regenerate by running the script; do not edit by hand.
EOF
echo "done: $out"
