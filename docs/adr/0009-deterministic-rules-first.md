# 0009 — Deterministic rules first; LLM optional and credential-less

Status: Accepted (2026-12-19)

**Context.** Optimization advice has to be useful without turning Dispatch into a chatbot. Thresholds over metrics
are more reliable, testable and explainable than model output.

**Decision.** MVP recommendations come only from deterministic rules: allocated-but-idle GPU, serving replica fit
(throughput vs. measured capacity from benchmarks, queue depth, KV-cache usage), GPU memory pressure, queue contention.
Thresholds live in versioned config and every rule has unit tests including missing-data cases. An LLM explainer may be added
later, off by default: it receives only an evidence bundle, returns text shown as "AI explanation", and has no credentials
or action access. It ships only if an evaluation shows it adds value over the rule's own explanation.

**Alternatives.** LLM-first analysis (non-deterministic, hard to test). Multi-agent investigation (no evidence it improves outcomes here).

**Trade-offs.** Rules catch only what we anticipated.

**Failure modes.** Flapping recommendations → each rule requires a sustained window and hysteresis. Wrong threshold → recommendation
shows the threshold and the observed value so a human can judge.

**Verification.** Rule tests over recorded telemetry from real sessions; each live failure scenario must trigger its rule.
