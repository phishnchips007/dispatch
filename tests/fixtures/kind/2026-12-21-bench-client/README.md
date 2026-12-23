# kind: benchmark client with no server (2026-12-21)

Level: **kind**. Real output of `vllm bench serve` from the pinned image (`vllm/vllm-openai:v0.35.0`, arm64 build) run
as the benchmark Job on kind's system node, before `--ready-check-timeout-sec` was added. No server existed, so all 100
requests failed; the tool still exited 0 and reported every latency as 0.0 ms. It shows the result format, and the case
Atlas must report as missing rather than zero. It says nothing about GPU or serving performance.
