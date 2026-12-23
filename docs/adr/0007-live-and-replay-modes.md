# 0007 — Live and replay modes share one DataSource contract

Status: Accepted (2026-12-19)

**Context.** The public demo cannot keep GPUs running, but must show real behaviour and must never pass recorded data off as live.

**Decision.** All reads go through a `DataSource` protocol with `LiveDataSource` (Kubernetes + Prometheus) and
`ReplayDataSource` (versioned bundle) implementations. The recorder exports a live time window — query results, Kubernetes
objects, events and Dispatch's own audit records — into a bundle with a schema version and a manifest (cluster, hardware,
versions, capture time). The public site is a static build in replay mode. Replay has no write paths: approve/execute
controls play back recorded outcomes.

**Alternatives.** A separate demo app with hand-made data (two products, fabricated risk). Always-on small cluster (cost).
Screen recordings only (not interactive, not inspectable).

**Trade-offs.** The recorder must capture everything a view needs, which shapes the API early.

**Failure modes.** Contract drift between modes → a shared schema test runs every API response in both modes.
Account IDs or ARNs leaking into bundles → recorder scrubs them and a test scans bundles.

**Verification.** Round-trip test: record from fixtures, replay, compare API responses. Bundle scrub test.
