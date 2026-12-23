# Dispatch

Dispatch helps an engineer run a small, shared set of NVIDIA GPUs. It spots what is going wrong, explains it in one
sentence and suggests a fix. Nothing changes until a person approves it. Afterwards Dispatch checks whether the fix
worked, and undoes it if it did not.

**[▶️ Try the recorded demo in your browser](https://phishnchips007.github.io/dispatch/)**, no setup needed.

[![Dispatch: a surface that rises where requests wait and sinks under the memory in use on each GPU](docs/design/shots/dispatch.png)](https://phishnchips007.github.io/dispatch/)

The surface is the cluster. It rises where requests wait and sinks under the memory in use on each GPU, so a choke point
is something you see. Heights, depths and figures are measured; positions and motion are illustration.

## Try it

**In your browser, no setup:** [phishnchips007.github.io/dispatch](https://phishnchips007.github.io/dispatch/) plays back sessions recorded on two NVIDIA L4
GPUs on Amazon EKS, and says so on every screen. [DEMO.md](DEMO.md) is a five-minute guided walk.

**On your own computer:** you need [uv](https://docs.astral.sh/uv/getting-started/installation/), but no cluster, GPU or AWS
account.

```bash
git clone https://github.com/phishnchips007/dispatch.git
cd dispatch
uv sync
uv run uvicorn atlas.api.demo:app --port 8000
```

While that is running, the demo is at `http://127.0.0.1:8000` on that computer only.

## What it did on real GPUs

| Problem | What Dispatch did | Result |
|---|---|---|
| One Qwen3-8B server overloaded by 40 requests at a time | Suggested a second copy, then checked that the overload had ended | P95 time to first token fell from 17.8 s to 0.75 s |
| A second copy that no GPU had room for | Gave up after its 20-minute window | Put back to one copy by itself |
| A job holding a GPU without using it for 10 minutes | Named the job and its queue | Advice only, nothing changed |
| A job evicted twice from a borrowed GPU | Moved GPU quota to the job's queue | Verified, with no further eviction |

Each ran once. A test script caused the problems, and proposed and approved the changes in place of a person. The
[evidence](evidence/2026-12-23T030020Z-live-scenarios/README.md) has the figures, the method and the limits, and the
[benchmarks](docs/BENCHMARKS.md) compare two versions of the model over 36 runs. Two parts have not run on real GPUs: the
GPU memory rule (tested on mocked data) and the job priority change (tested on a local cluster).

## How it works

```
cluster readings ──► rules ──► suggestion ──► a person approves
                                                      │
           keep or undo ◄── check ◄── executor ◄──────┘
```

- **Fixed rules, not a chatbot.** Four rules make the recommendations, and each one stores the readings it was based on.
- **Two identities.** The web app can only read the cluster. A separate executor makes the approved change, and its
  permissions cover three kinds of change and nothing else: no shell, no free-form manifests.
- **Approval of an exact change.** If the cluster has moved on since the proposal, the change is refused.
- **Live and replay share one code path.** A recording is served through the same API as a live cluster.

| Concern | Built on |
|---|---|
| Cluster | Amazon EKS and Terraform, created for a session and destroyed after it |
| GPUs | 2 × `g6.xlarge` (NVIDIA L4, 24 GB), NVIDIA GPU Operator, DCGM Exporter |
| Scheduling | Kueue |
| Model serving | vLLM |
| Metrics | Prometheus |
| Dispatch | Python, FastAPI, SQLite and one HTML page |

In the code, commands and cloud resources, Dispatch goes by its working name, `atlas`.

## Documentation

| Document | What it covers |
|---|---|
| [DEMO.md](DEMO.md) | Five-minute walk, results and their limits |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, data flow, permissions |
| [docs/adr/](docs/adr/) | Ten design decisions and their trade-offs |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Speed and price of BF16 and FP8 weights on one L4 |
| [docs/DESIGN.md](docs/DESIGN.md) | How the page is designed and why |
| [docs/PRD.md](docs/PRD.md) | Requirements |
| [docs/TESTING.md](docs/TESTING.md) | What each kind of test proves, and what it does not |
| [docs/COST.md](docs/COST.md) | Prices, cost controls, sessions |
| [SECURITY.md](SECURITY.md) | Threat model and controls |

## Tests

```bash
uv run pytest               # logic, on mocked data
uv run pytest -m recorded   # rules and parsers, on data recorded from real sessions
uv run ruff check . && uv run ruff format --check .
```

## License

MIT
