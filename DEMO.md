# Dispatch in five minutes

A guided walk through problems that Dispatch handled on real GPUs, played back from recordings.

**[Open the demo in your browser](https://phishnchips007.github.io/dispatch/)**, no setup needed. To run it on your own computer instead:

```bash
uv sync
uv run uvicorn atlas.api.demo:app --port 8000
```

and open http://127.0.0.1:8000. A wide window works best. One main button leads from each screen to the next. To start over, click the
**Dispatch** name at the top left. Drag the picture to turn it.

## The walk

### 0:00 The idea

**On screen:** a dark surface with two GPUs on it, and requests flowing into the first one.

**Say:** "Every answer from an AI model runs on a GPU, and GPUs are scarce and expensive. Dispatch keeps a shared set of
them running well. This surface is the cluster. It rises where requests wait, and it sinks under the memory each workload
uses. When something goes wrong, Dispatch shows where, suggests a fix and asks a person first."

**Click:** See what went wrong.

### 0:30 An overcrowded GPU

**On screen:** a mountain of waiting requests builds up in front of GPU 1. GPU 2 is empty.

**Say:** "One model server is taking 40 requests at a time. 1 request in 20 waits 17.8 seconds or longer for its first
word. The white ring is the target: one second."

**Click:** All readings and their sources.

**Say:** "Every figure carries its source, here the exact Prometheus query."

**Click:** Show me what to do, then Approve this change.

**Say:** "It suggests a second copy on the empty GPU. I approve it, the copy moves in, and GPU 2 sinks under the model's
memory. Dispatch does not call this a success when the copy starts, only when the overload has ended. That took 12
minutes, and the wait came down to 0.75 seconds."

### 1:45 A fix that failed

**Click:** Next: a fix that failed. Then See what happens, and Approve this change.

**Say:** "This is the one I care about most. Another program is on GPU 2, so the second copy cannot get in. After 20
minutes Dispatch gives up and puts everything back by itself. The copy that was already running was not touched."

### 2:45 A GPU doing nothing

**Click:** Next: a GPU doing nothing. Then Show me what to do.

**Say:** "A forgotten notebook held a GPU for ten minutes and used none of it. You can see it: the surface under it is
flat. Dispatch says who to ask, and stops there. It has no way to end somebody's work, on purpose."

### 3:15 A job sent away twice

**Click:** Next: a job sent away twice. Then Show me what to do, and Approve this change.

**Say:** "This job runs on a GPU borrowed from another team, so it loses its place whenever they want it back. The fix is
to change who owns the GPU. The screen also states the cost: the other team may have to wait."

### 4:00 A job that has to wait

**Click:** Next: a job that has to wait. Then Show me what to do.

**Say:** "Sometimes the right answer is to do nothing. Both GPUs are taken, and changing who owns them would not help, so
Dispatch says so."

### 4:20 The record, and the limits

**Click:** Open the logbook, then Capacity.

**Say:** "Everything is written down, including what was put back. And this is how much one GPU can carry: 4 requests at a
time within the one-second target, or 8 with a smaller version of the same model. The glass sheet is the target, and the
ramps break through it. I measured that; it is not a vendor figure."

## Results

Recorded on 2026-12-23 on Amazon EKS, 2 × `g6.xlarge` with one NVIDIA L4 each, serving Qwen3-8B with vLLM.

| Story | Before | After | Recording |
|---|---|---|---|
| Overcrowded GPU | P95 time to first token 17.8 s, at least 5 requests waiting, at most 264 tokens/s | 0.753 s, 0 waiting, 399 tokens/s; verified 12 min after approval | [4-latency-under-load](evidence/2026-12-23T030020Z-live-scenarios/4-latency-under-load) |
| Fix that failed | 1 copy, 2 requested, no free GPU | Rolled back to 1 copy after its 20-minute window | [8-failed-scale-out](evidence/2026-12-23T030020Z-live-scenarios/8-failed-scale-out) |
| GPU doing nothing | 0% used for 10 minutes | Advice only; nothing changed | [5-idle-gpu](evidence/2026-12-23T030020Z-live-scenarios/5-idle-gpu) |
| Job sent away twice | GPU quota: serving 1, batch 1 | Serving 0, batch 2; verified | [1-repeated-evictions](evidence/2026-12-23T030020Z-live-scenarios/1-repeated-evictions) |
| Job that has to wait | Both GPUs taken | Cause explained; nothing changed (recorded 2026-12-21) | [capacity](tests/fixtures/live/2026-12-21-pending/capacity) |

Capacity comes from 36 benchmark runs on 2026-12-22: [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

### What these results do not show

- Each story ran once, with one model and one shape of request. They show that it worked, not how often it would.
- A test script caused the problems, and proposed and approved the changes in place of a person. The detection, the
  change, the checks and the rollback were Dispatch's own.
- In the failed fix, the script asked for the second copy; no rule suggested it.
- The jobs in the eviction story were placeholders without a model.
- The rule for GPU memory pressure and the job priority change have not run on real GPUs.
- The demo plays recordings, so approving plays back the original approval.
- Heights, depths, figures and times are the recorded ones. Positions, the shape of the mountain, the number of light
  streaks and the speed of motion are illustration.
- Depth is GPU memory in use, read once at the end of each recording. The model server reserves most of its memory up
  front, so depth shows memory held, not how busy the GPU is.

## Questions that come up

**Is AI making the decisions?** No. Four fixed rules do, so every suggestion can be traced to its readings. The AI is the
workload being managed.

**What stops it from doing damage?** It can make three typed changes and nothing else: no shell and no free-form
manifests. The web app can only read the cluster. A separate executor with its own narrow permissions makes the change,
and only if the approval matches the state the person saw.

**Why not just use an autoscaler?** An autoscaler adds copies when a number is high. Here the GPUs are fixed and shared,
so the question is who gives one up. Dispatch states that cost, asks a person, checks the outcome and undoes it.

**What does it build on?** Kueue decides which job runs, vLLM serves the model, Prometheus stores the readings, and
NVIDIA's DCGM reports on the GPUs. Dispatch reads them, explains what is going on and acts.

**What would it need for a larger cluster?** The page draws two GPUs, so it needs another picture for many. The
store is SQLite on one machine, and there is no sign-in: it takes the engineer's name from a setting.
