# Security

Dispatch is a proof of concept. It has run against isolated, short-lived demo clusters and has no production users.

## Threat model (summary)

| Asset | Threat | Control |
|---|---|---|
| AWS account | App or CI gets broad credentials | Dispatch never holds AWS credentials. CI uses GitHub OIDC with an ECR-push-only role scoped to this repository's `main` branch; CI never runs `terraform apply` |
| Cluster | Arbitrary command or manifest execution through Dispatch | No shell, `exec` or free-form manifest endpoints. Changes only via the typed action catalogue (ADR-0008), bounded and re-validated at execution |
| Cluster | Over-privileged identities | `atlas-reader` is read-only; `atlas-executor` can patch only catalogued resources; RBAC verified with a `can-i` test matrix |
| Change integrity | Unapproved or replayed changes | Every execution references an approval (actor, time, exact diff); approvals expire; resource-version checks stop stale changes |
| LLM (optional, later) | Prompt injection leading to actions | The model has no credentials or tool access; it only receives an evidence bundle and returns text |
| Public demo | Leaking account IDs, ARNs, tokens | Replay is static; the recorder scrubs identifiers and a test scans every bundle |
| Secrets | Committed credentials | `.env`, `deploy/.session.env`, kubeconfigs, `*.tfvars` and state files are git-ignored; secret values are never printed or logged |
| Local API | Exposure on the network | The development API binds to `127.0.0.1` only |

## Reporting

Please open a private security advisory on the GitHub repository rather than a public issue.
