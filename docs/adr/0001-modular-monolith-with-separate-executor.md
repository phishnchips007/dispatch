# 0001 — Modular monolith with a separate executor

Status: Accepted (2026-12-19)

**Context.** One engineer builds and operates Dispatch. It needs clear internal boundaries and one hard privilege boundary:
reading the cluster vs. changing it.

**Decision.** A single Python codebase (FastAPI) with modules `api`, `domain`, `rules`, `sources`, `executor`, `store`,
`recorder`. The executor runs as its own process with its own Kubernetes identity. API and executor share one database (SQLite since the ADR-0006 amendment of 2026-12-22); the
API writes approvals, the executor claims them.

**Alternatives.** Microservices per capability (operational cost with no independent scaling need). A Go Kubernetes
operator (new language; Kueue and vLLM already own reconciliation). Executor inside the API process (no privilege boundary).

**Trade-offs.** Module boundaries are enforced by convention and tests, not by the network. Two processes to run locally.

**Failure modes.** Executor down → approvals queue up and show as "waiting for executor"; nothing executes silently later
than its approval's expiry. Module leakage → import-boundary test fails.

**Verification.** Unit test that `domain/` and `rules/` import nothing from `sources/`, `store/` or `executor/`. RBAC test
that the API identity cannot patch anything (`kubectl auth can-i` in the live integration suite).
