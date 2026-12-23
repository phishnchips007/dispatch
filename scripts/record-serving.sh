#!/usr/bin/env bash
# Records the serving half of a paid session: vllm-hello under a short load, the GPU
# utilization unit read under that load (acceptance 4), vLLM's /metrics after load (open question 3: error counters),
# a capture bundle, /api/fleet latency over HTTP (acceptance 8) and the live contract tests.
#
# Needs deploy/connect.sh running and its settings sourced:  set -a; . deploy/.session.env; set +a
#
#   scripts/record-serving.sh        # writes evidence/<UTC time>-<level>-serving/
#
# The load is a fixed request mix to make the histograms and GPU utilization non-zero. Its timings are client-side,
# through a kubectl port-forward: they are not a benchmark (see run-benchmarks.py).
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

[[ ${ATLAS_MODE:-} == live && -n ${ATLAS_PROMETHEUS_URL:-} ]] || { echo "source deploy/.session.env first" >&2; exit 1; }
case ${ATLAS_CLUSTER:-} in
  kind-*) level=kind; hardware="kind, FAKE GPUs (2 advertised on one node)"; account=() ;;
  atlas)
    level=live; hardware="EKS, 2 x g6.xlarge (1 NVIDIA L4 each)"
    account=(--account-id "$(aws sts get-caller-identity --query Account --output text)") ;;
  *) echo "unknown ATLAS_CLUSTER '${ATLAS_CLUSTER:-}'" >&2; exit 1 ;;
esac
stamp=$(date -u +%Y-%m-%dT%H%M%SZ)
out=evidence/$stamp-$level-serving
mkdir -p "$out"
requests=${REQUESTS:-600}
concurrency=${CONCURRENCY:-8}
vllm=${ATLAS_VLLM_URL:-http://127.0.0.1:8001}
prom() { curl -fsS --get --data-urlencode "query=$1" "$ATLAS_PROMETHEUS_URL/api/v1/query"; }
note() { echo "$1" | tee -a "$out/summary.txt"; }

# --- 1. Load ---------------------------------------------------------------------------------------------
if curl -fsS --max-time 5 -o /dev/null "$vllm/health"; then
  jq -n '{model: "qwen3-0.6b", prompt: "Write a short paragraph about mountains.", max_tokens: 128, temperature: 0.7}' \
    >"$out/load-request.json"
  start=$(date +%s)
  # One line per request: HTTP status and client-side seconds.
  seq "$requests" | xargs -P "$concurrency" -I{} curl -s -o /dev/null -w '%{http_code} %{time_total}\n' \
    --max-time 120 -H 'Content-Type: application/json' -d @"$out/load-request.json" "$vllm/v1/completions" \
    >"$out/load-requests.txt"
  seconds=$(($(date +%s) - start))
  ok=$(grep -c '^200 ' "$out/load-requests.txt")
  note "load: $requests requests, concurrency $concurrency, max_tokens 128: $ok returned 200 in ${seconds}s (client-side)"
  sleep 20 # one more Prometheus scrape (15 s) so the peak and capture queries include the end of the load
  curl -fsS --max-time 10 "$vllm/metrics" >"$out/vllm-metrics-after-load.txt"
  window="$((seconds + 30))s"
else
  [[ $level == live ]] && { echo "vllm-hello not reachable at $vllm" >&2; exit 1; }
  note "load: skipped, no vLLM on $level"
  window=2m
fi

# --- 2. GPU utilization unit (acceptance 4) --------------------------------------------------------------
for metric in DCGM_FI_DEV_GPU_UTIL_RATIO DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO; do
  prom "max_over_time(${metric}{job=\"dcgm-exporter\"}[$window])" >"$out/peak-$metric.json"
  note "peak $metric over $window: $(jq -c '[.data.result[] | {node: .metric.node, value: .value[1]}]' "$out/peak-$metric.json")"
done

# --- 3. Capture bundle (scrubbed) -----------------------------------------------------------------------
uv run python -m atlas.recorder capture "$out/bundle" --hardware "$hardware" --scenario serving-under-load \
  --version vllm=v0.35.0 ${account[@]+"${account[@]}"} | tee -a "$out/summary.txt"

# --- 4. /api/fleet over HTTP (acceptance 8) ---------------------------------------------------------------
uv run uvicorn atlas.api.app:app --host 127.0.0.1 --port 18080 >/dev/null 2>&1 &
api=$!
for _ in $(seq 30); do curl -sf -o /dev/null http://127.0.0.1:18080/healthz && break; sleep 1; done
for _ in $(seq 10); do curl -s -o /dev/null -w '%{http_code} %{time_total}\n' http://127.0.0.1:18080/api/fleet; done \
  >"$out/fleet-latency.txt"
kill "$api"
note "/api/fleet over HTTP, 10 calls (status seconds): $(tr '\n' ' ' <"$out/fleet-latency.txt")"

# --- 5. Contract tests -------------------------------------------------------------------------------------
uv run pytest -m "$level" -s -q tests/live >"$out/contract-tests.txt" 2>&1
note "contract tests: $(tail -1 "$out/contract-tests.txt")"

cat >"$out/README.md" <<EOF
# Evidence: serving under load ($level)

Level: **$level** ($hardware). Recorded by \`scripts/record-serving.sh\` at $stamp.

$(cat "$out/summary.txt")

Files: \`load-requests.txt\` (status and client-side seconds per request, through a port-forward; not a benchmark),
\`vllm-metrics-after-load.txt\`, \`peak-*.json\` (raw Prometheus results), \`bundle/\` (replay bundle, scrubbed),
\`fleet-latency.txt\`, \`contract-tests.txt\`.
EOF
echo "done: $out"
