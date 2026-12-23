# Evidence: serving under load (live)

Level: **live** (EKS, 2 x g6.xlarge (1 NVIDIA L4 each)). Recorded by `scripts/record-serving.sh` at 2026-12-21T040435Z.

load: 600 requests, concurrency 8, max_tokens 128: 600 returned 200 in 71s (client-side)
peak DCGM_FI_DEV_GPU_UTIL_RATIO over 101s: [{"node":"ip-10-42-28-237.ec2.internal","value":"0"},{"node":"ip-10-42-8-112.ec2.internal","value":"1"}]
peak DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO over 101s: [{"node":"ip-10-42-28-237.ec2.internal","value":"0"},{"node":"ip-10-42-8-112.ec2.internal","value":"0.902834"}]
wrote evidence/2026-12-21T040435Z-live-serving/bundle
/api/fleet over HTTP, 10 calls (status seconds): 200 0.444452 200 0.239015 200 0.280132 200 0.222942 200 0.300408 200 0.240741 200 0.303355 200 0.226218 200 0.279431 200 0.218533 
contract tests: 9 passed in 3.21s

Files: `load-requests.txt` (status and client-side seconds per request, through a port-forward; not a benchmark),
`vllm-metrics-after-load.txt`, `peak-*.json` (raw Prometheus results), `bundle/` (replay bundle, scrubbed),
`fleet-latency.txt`, `contract-tests.txt`.
