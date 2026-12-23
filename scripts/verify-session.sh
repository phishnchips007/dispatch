#!/usr/bin/env bash
# Verify a session cluster end to end and record the evidence:
#   1. GPU nodes are Ready and advertise nvidia.com/gpu
#   2. GPU Operator components are ready (device plugin, DCGM Exporter, ClusterPolicy)
#   3. the GPU smoke Job is admitted by Kueue, placed on a GPU node, and nvidia-smi answers
#   4. DCGM series exist in Prometheus, one per GPU
#   5. vllm-hello serves: /health, /v1/models, one completion, and vllm:* series in Prometheus
# Everything is written to evidence/<UTC time>-<level>-spike/ with a README naming the evidence
# level (live on EKS, kind on the local cluster). Values are single snapshots, not benchmarks.
# Exits 1 if any check fails. Read-only towards AWS; it creates the smoke Job and applies vllm-hello.
#
#   scripts/verify-session.sh                               # EKS session (context "atlas")
#   KUBE_CONTEXT=kind-atlas scripts/verify-session.sh       # kind: FAKE GPUs, GPU checks fail or skip
#
# Options: VERIFY_VLLM=0|1 (default 1 on live, 0 on kind: the image is ~10 GB and needs a GPU),
#          SMOKE_TIMEOUT=600, VLLM_TIMEOUT=25m, EVIDENCE_DIR=<path>.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)

context=${KUBE_CONTEXT:-atlas}
case "$context" in
  atlas) level=live ;;
  kind-*) level=kind ;;
  *) echo "Refusing context '$context': only 'atlas' or a kind-* context." >&2; exit 1 ;;
esac
if [[ $level == live ]]; then verify_vllm=${VERIFY_VLLM:-1}; else verify_vllm=${VERIFY_VLLM:-0}; fi
smoke_timeout=${SMOKE_TIMEOUT:-600}
vllm_timeout=${VLLM_TIMEOUT:-25m}

started=$(date -u +%Y-%m-%dT%H:%M:%SZ)
out=${EVIDENCE_DIR:-$repo/evidence/$(date -u +%Y-%m-%dT%H%M%SZ)-$level-spike}
mkdir -p "$out"
checks=$out/checks.tsv
: >"$checks"

k() { kubectl --context "$context" "$@"; }
record() { # result id detail
  printf '%s\t%s\t%s\n' "$2" "$1" "$3" >>"$checks"
  printf '  %-5s %-22s %s\n' "$1" "$2" "$3"
}
pass() { record PASS "$1" "$2"; }
fail() { record FAIL "$1" "$2"; }
skip() { record SKIP "$1" "$2"; }

# Prometheus and vLLM are reached with kubectl port-forward (via the kubelet), not the API server's
# service proxy: on EKS the control plane may only reach nodes on 443, 10250 and webhook ports, so a
# proxied request to Prometheus (9090) or vLLM (8000) times out.
tunnels=$(mktemp -d)
pids=
# shellcheck disable=SC2154 # p is the loop variable inside the trap string
trap 'for p in $pids; do kill "$p" 2>/dev/null || true; done; rm -rf "$tunnels"' EXIT
forward() { # namespace service local-port remote-port -> returns once the tunnel answers
  k -n "$1" port-forward --address 127.0.0.1 "svc/$2" "$3:$4" >"$tunnels/$2.log" 2>&1 &
  pids="$pids $!"
  disown "$!" # no "Terminated" message when the exit trap closes it
  for _ in $(seq 1 30); do
    curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$3/" && return 0
    sleep 1
  done
  echo "port-forward to $1/$2 did not come up" >&2
  return 1
}
prom_url=http://127.0.0.1:19090/api/v1/query
prom() { # file query -> writes the raw response; prints the number of series, or -1 if the query failed
  if curl -fsS --max-time 20 --get --data-urlencode "query=$2" "$prom_url" >"$out/$1" 2>/dev/null &&
    [[ $(jq -r .status "$out/$1" 2>/dev/null) == success ]]; then
    jq '.data.result | length' "$out/$1"
  else
    echo '{"status":"error","error":"query failed or timed out"}' >"$out/$1"
    echo -1
  fi
}
series() { # count from prom -> human detail
  if (($1 < 0)); then echo "Prometheus query failed"; else echo "$1"; fi
}
prom_wait() { # file query min seconds -> waits until at least min series exist, prints the count
  local n=0 deadline=$((SECONDS + $4))
  while :; do
    n=$(prom "$1" "$2")
    ((n >= $3 || SECONDS >= deadline)) && break
    sleep 10
  done
  echo "$n"
}

k get nodes >/dev/null # fails fast if the cluster is unreachable
echo "Verifying context '$context' (evidence level: $level) -> ${out#"$repo"/}"

# --- Provenance: which code and versions produced this evidence -----------------------------
git -C "$repo" rev-parse HEAD >"$out/git-commit.txt"
git -C "$repo" status --porcelain >"$out/git-dirty.txt"
cp "$repo/deploy/platform/versions.env" "$out/versions.env"
k version -o json | jq '{server: .serverVersion.gitVersion}' >"$out/kubernetes-version.json"
helm --kube-context "$context" list -A -o json |
  jq '[.[] | {name, namespace, chart, app_version, status}]' >"$out/helm-releases.json"

# --- 1. GPU nodes ---------------------------------------------------------------------------
k get nodes -o json | jq '[.items[] | {
    name: .metadata.name,
    pool: .metadata.labels["atlas.dev/pool"],
    instance_type: .metadata.labels["node.kubernetes.io/instance-type"],
    fake_gpu: (.metadata.labels["atlas.dev/fake-gpu"] == "true"),
    gpu_product: .metadata.labels["nvidia.com/gpu.product"],
    gpu_allocatable: (.status.allocatable["nvidia.com/gpu"] // "0" | tonumber),
    ready: ([.status.conditions[] | select(.type == "Ready")][0].status == "True"),
    kubelet: .status.nodeInfo.kubeletVersion,
    os_image: .status.nodeInfo.osImage,
    kernel: .status.nodeInfo.kernelVersion,
    container_runtime: .status.nodeInfo.containerRuntimeVersion }]' >"$out/nodes.json"
gpu_nodes=$(jq '[.[] | select(.pool == "gpu" and .ready and .gpu_allocatable > 0)] | length' "$out/nodes.json")
expected_gpus=$(jq '[.[] | select(.pool == "gpu" and .ready) | .gpu_allocatable] | add // 0' "$out/nodes.json")
fake=$(jq '[.[] | select(.fake_gpu)] | length' "$out/nodes.json")
if ((gpu_nodes > 0)); then
  pass gpu-nodes "$gpu_nodes Ready GPU node(s), $expected_gpus nvidia.com/gpu allocatable$( ((fake > 0)) && echo ' (FAKE capacity)')"
else
  fail gpu-nodes "no Ready node with atlas.dev/pool=gpu and allocatable nvidia.com/gpu"
fi
products=$(jq -r '[.[] | select(.pool == "gpu") | .gpu_product // empty] | unique | join(", ")' "$out/nodes.json")
if [[ $products == *L4* ]]; then
  pass gpu-product "$products (GPU Feature Discovery label)"
elif ((fake > 0)); then
  skip gpu-product "fake GPU node has no GPU Feature Discovery label"
else
  fail gpu-product "expected NVIDIA L4, got '${products:-no label}'"
fi

# --- 2. GPU Operator ------------------------------------------------------------------------
operator=no
if k get namespace gpu-operator >/dev/null 2>&1; then
  operator=yes
  k -n gpu-operator get daemonsets -o json | jq '[.items[] | {name: .metadata.name,
      desired: .status.desiredNumberScheduled, ready: .status.numberReady}]' >"$out/gpu-operator-daemonsets.json"
  k -n gpu-operator get pods -o json | jq '[.items[] | {name: .metadata.name, node: .spec.nodeName,
      phase: .status.phase, images: [.spec.containers[].image]}]' >"$out/gpu-operator-pods.json"
  policy=$(k get clusterpolicies.nvidia.com -o jsonpath='{.items[0].status.state}' 2>/dev/null || true)
  for ds in nvidia-device-plugin nvidia-dcgm-exporter; do
    state=$(jq -r --arg d "$ds" '[.[] | select(.name | startswith($d))][0] // empty |
        "\(.ready)/\(.desired)"' "$out/gpu-operator-daemonsets.json")
    if [[ -n $state && ${state%/*} == "${state#*/}" && ${state%/*} -gt 0 ]]; then
      pass "$ds" "$state pods ready"
    else
      fail "$ds" "daemonset ${state:-missing} ready"
    fi
  done
  if [[ $policy == ready ]]; then pass cluster-policy "ClusterPolicy state=ready"; else fail cluster-policy "ClusterPolicy state=${policy:-missing}"; fi
elif [[ $level == kind ]]; then
  skip gpu-operator "not installed on kind (SKIP_GPU_OPERATOR)"
else
  fail gpu-operator "namespace gpu-operator missing; run deploy/platform.sh"
fi

# --- 3. GPU smoke Job through Kueue ---------------------------------------------------------
echo "  ...   gpu-smoke              running (up to ${smoke_timeout}s)"
job=$(k create -f "$repo/deploy/platform/workloads/gpu-smoke.yaml" -o name)
job_name=${job#*/}
result=timeout deadline=$((SECONDS + smoke_timeout))
while ((SECONDS < deadline)); do
  status=$(k -n batch get "$job" -o json | jq -r '"\(.status.succeeded // 0) \(.status.failed // 0)"')
  if [[ ${status% *} -ge 1 ]]; then result=succeeded; break; fi
  if [[ ${status#* } -ge 1 ]]; then result=failed; break; fi
  sleep 5
done
k -n batch get workloads -o json | jq --arg n "$job_name" '[.items[]
    | select(any(.metadata.ownerReferences[]?; .name == $n))][0]
    | {name: .metadata.name, spec: (.spec | del(.podSets)), admission: .status.admission,
       conditions: [.status.conditions[]? | {type, status, reason, message}]}' \
  >"$out/smoke-workload.json"
cq=$(jq -r '.admission.clusterQueue // empty' "$out/smoke-workload.json")
flavor=$(jq -r '[.admission.podSetAssignments[]?.flavors[]?] | unique | join(",")' "$out/smoke-workload.json")
if [[ -n $cq ]]; then pass smoke-admitted "Kueue admitted to ClusterQueue $cq, flavor ${flavor:-?}"; else fail smoke-admitted "not admitted by Kueue"; fi
k -n batch logs "$job" >"$out/smoke-nvidia-smi.csv" 2>&1 || true
k -n batch describe pods -l "job-name=$job_name" >"$out/smoke-pod-describe.txt" 2>&1 || true
smi=$(head -n 1 "$out/smoke-nvidia-smi.csv")
if [[ $result == succeeded && $smi == *NVIDIA* ]]; then
  pass gpu-smoke "nvidia-smi: $smi"
else
  reason=$(grep -m1 -E '^ +Message:' "$out/smoke-pod-describe.txt" | sed -E 's/^ +Message: +//' || true)
  fail gpu-smoke "Job $result; ${reason:-see smoke-pod-describe.txt}"
fi
k -n batch delete "$job" --cascade=background --wait=false >/dev/null # logs already recorded

# --- 4. DCGM series in Prometheus -----------------------------------------------------------
# DCGM Exporter 4.x names series with unit suffixes (GPU_UTIL_RATIO, FB_USED_BYTES), not the 3.x
# names (GPU_UTIL, FB_USED). Recorded live 2026-12-20 with dcgm-exporter 4.7.0-4.9.0.
# Queries pin job="dcgm-exporter": the chart's kubernetes-service-endpoints job also scrapes the
# exporter (its Service is annotated), so unfiltered queries return each GPU twice.
forward monitoring prometheus-server 19090 80
if [[ $(prom prometheus-up.json 'up{job="prometheus"}') -lt 1 ]]; then
  fail prometheus "Prometheus did not answer a query through the tunnel"
fi
if [[ $operator == yes ]]; then
  n=$(prom_wait dcgm-gpu-util.json 'DCGM_FI_DEV_GPU_UTIL_RATIO{job="dcgm-exporter"}' "$expected_gpus" 180)
  prom dcgm-up.json 'up{job="dcgm-exporter"}' >/dev/null
  names=$(prom dcgm-metric-names.json 'group by (__name__) ({job="dcgm-exporter"})')
  for m in DCGM_FI_DEV_FB_USED_BYTES DCGM_FI_DEV_FB_FREE_BYTES DCGM_FI_DEV_GPU_TEMP_CELSIUS DCGM_FI_DEV_BOARD_POWER_WATTS; do
    prom "dcgm-$m.json" "$m{job=\"dcgm-exporter\"}" >/dev/null
  done
  if ((n == expected_gpus && n > 0)); then
    pass dcgm-series "$n DCGM_FI_DEV_GPU_UTIL_RATIO series for $expected_gpus GPU(s); $names metric names"
  else
    fail dcgm-series "$(series "$n") DCGM_FI_DEV_GPU_UTIL_RATIO series for $expected_gpus GPU(s) after 180s"
  fi
else
  skip dcgm-series "no GPU Operator, so no DCGM Exporter"
fi

# --- 5. vLLM serving ------------------------------------------------------------------------
if [[ $verify_vllm == 1 ]]; then
  echo "  ...   vllm                   deploying vllm-hello (up to $vllm_timeout: image + model download)"
  k apply -f "$repo/deploy/platform/workloads/vllm-hello.yaml" >/dev/null
  svc=http://127.0.0.1:18000
  if k -n serving rollout status deploy/vllm-hello --timeout="$vllm_timeout" >/dev/null 2>&1; then
    pass vllm-ready "Deployment vllm-hello available"
    forward serving vllm-hello 18000 8000 || true
    k -n serving get pods -l app.kubernetes.io/name=vllm-hello -o json | jq '[.items[] | {name: .metadata.name,
        node: .spec.nodeName, image: .status.containerStatuses[0].image,
        image_id: .status.containerStatuses[0].imageID, restarts: .status.containerStatuses[0].restartCount}]' \
      >"$out/vllm-pod.json"
    if curl -fsS --max-time 10 "$svc/health" >/dev/null 2>&1; then pass vllm-health "GET /health 200"; else fail vllm-health "GET /health failed"; fi
    curl -fsS --max-time 10 "$svc/v1/models" >"$out/vllm-models.json" 2>&1 || true
    model=$(jq -r '[.data[]?.id] | join(",")' "$out/vllm-models.json" 2>/dev/null || true)
    if [[ $model == *qwen3-0.6b* ]]; then pass vllm-models "serves $model"; else fail vllm-models "expected qwen3-0.6b, got '${model:-none}'"; fi
    jq -n '{model: "qwen3-0.6b", prompt: "The capital of France is", max_tokens: 16, temperature: 0}' \
      >"$out/vllm-completion-request.json"
    curl -fsS --max-time 60 -H 'Content-Type: application/json' -d @"$out/vllm-completion-request.json" \
      "$svc/v1/completions" >"$out/vllm-completion.json" 2>&1 || true
    tokens=$(jq -r '.usage.completion_tokens // 0' "$out/vllm-completion.json" 2>/dev/null || echo 0)
    if ((tokens > 0)); then pass vllm-completion "$tokens completion tokens returned"; else fail vllm-completion "no completion; see vllm-completion.json"; fi
    curl -fsS --max-time 10 "$svc/metrics" >"$out/vllm-metrics.txt" 2>&1 || true
    n=$(prom_wait vllm-metric-names.json 'group by (__name__) ({__name__=~"vllm:.*", namespace="serving"})' 1 90)
    if ((n > 0)); then pass vllm-series "$n vllm:* metric names in Prometheus"; else fail vllm-series "$(series "$n") vllm:* metric names in Prometheus after 90s"; fi
  else
    fail vllm-ready "not available within $vllm_timeout"
    k -n serving describe pods -l app.kubernetes.io/name=vllm-hello >"$out/vllm-pod-describe.txt" 2>&1 || true
    k -n serving logs deploy/vllm-hello --tail=200 >"$out/vllm-log-tail.txt" 2>&1 || true
  fi
else
  skip vllm "VERIFY_VLLM=0"
fi

# --- Kueue state at the end of the run ------------------------------------------------------
k get clusterqueues -o json | jq '[.items[] | {name: .metadata.name, cohort: .spec.cohortName,
    admitted: .status.admittedWorkloads, pending: .status.pendingWorkloads,
    usage: .status.flavorsUsage}]' >"$out/kueue-clusterqueues.json"

# --- Scrub: no account IDs, ARNs or cluster endpoints in evidence ----------------------------
account=
if [[ $level == live ]]; then
  account=$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)
  [[ -n $account ]] || fail scrub "could not read the AWS account ID to scrub; do not commit this evidence"
fi
for f in "$out"/*; do
  sed -i '' -E \
    -e 's#arn:aws[a-z-]*:[^" ,]*#<arn>#g' \
    -e 's#[a-zA-Z0-9.-]+\.eks\.amazonaws\.com#<eks-endpoint>#g' \
    ${account:+-e "s#$account#<account-id>#g"} "$f"
done
leaks=$(grep -rlE "arn:aws|eks\.amazonaws\.com${account:+|$account}" "$out" || true)
if [[ -n $leaks ]]; then fail scrub "identifiers remain in: $leaks"; else pass scrub "no account ID, ARN or EKS endpoint in evidence"; fi

# --- README ---------------------------------------------------------------------------------
failed=$(awk -F'\t' '$2 == "FAIL"' "$checks" | wc -l | tr -d ' ')
{
  echo "# Session verification — $started"
  echo
  echo "**Evidence level: $level.** Context \`$context\`. Generated by \`scripts/verify-session.sh\` at commit"
  echo "\`$(cut -c1-12 "$out/git-commit.txt")\`$([[ -s $out/git-dirty.txt ]] && echo ' (working tree had uncommitted changes)'). Do not edit by hand."
  echo
  if [[ $level == kind ]]; then
    echo "kind run: GPU capacity is **FAKE** (patched node status). Nothing here shows GPU, driver, DCGM or vLLM behaviour."
  else
    echo "Live run on the EKS session cluster. Values are single snapshots from one run, not benchmarks."
  fi
  echo
  echo "| Check | Result | Detail |"
  echo "|---|---|---|"
  awk -F'\t' '{ gsub(/\|/, "\\|", $3); printf "| %s | %s | %s |\n", $1, $2, $3 }' "$checks"
  echo
  echo "Raw outputs are in this directory: \`nodes.json\`, \`smoke-*\`, \`dcgm-*\`, \`vllm-*\`, \`kueue-*\`, \`helm-releases.json\`."
} >"$out/README.md"

echo
echo "$failed check(s) failed. Evidence: ${out#"$repo"/}/README.md"
((failed == 0))
