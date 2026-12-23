# Evidence

Recorded output from committed scripts. Each run directory is named `<UTC time>-<level>-<kind of run>`
and starts with a README written by the script: the evidence level (see [docs/TESTING.md](../docs/TESTING.md)),
the git commit that produced it, and a table of checks. Raw files sit next to it.

- Nothing here is edited by hand. A wrong result is fixed by changing the script and running it again.
- Scripts scrub account IDs, ARNs and EKS endpoints before writing; review a run before committing it.
- Commit hashes in the evidence refer to the development repository, which is private.
- Values are single snapshots unless a run says otherwise; they are not benchmarks.
