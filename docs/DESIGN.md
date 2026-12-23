# Dispatch — Design

The page is one HTML file, `atlas/api/page.html`, with no build step. This document says what it shows and why.

## The pressure map

**The idea.** One surface is the cluster. Waiting requests push it up and workloads weigh it down, so a choke point is
something you see before you read it.

| In the picture | In the cluster |
|---|---|
| Height at the serving queue | P95 time to first token, on one scale for every story; the drawing stops at 20 s |
| White ring around the mountain | The 1 second target |
| Depth of a GPU | GPU memory in use; flat means 0 GB or not measured, and the label says which |
| Blue block and routes | A model server replica |
| Sand block and routes | A batch Job |
| Grey block | A pod outside Kueue |
| Outline of a GPU | The team it belongs to, in the eviction story; otherwise the kind of workload on it |
| Block stopped on an orange route | A workload that cannot get a GPU |
| Light streaks | Requests; always 40 of them, slowed down by the measured wait |

**Three places.** *Now* shows one situation in at most four steps: what is wrong, what to do, the check, the outcome.
*Logbook* lists every change and piece of advice. *Capacity* shows the benchmarks as two ramps that rise through a glass
sheet at the target.

**Rules**

1. One picture, one short explanation and one next step on a screen. All readings and their sources are one click further in.
2. The approve button appears only for a proposed change (ADR-0008). In a recording it plays the original approval back.
3. When no change helps, the page says so and says what a person can do.
4. Orange means a problem or the next action, blue is serving, sand is batch work. Words always say it too.
5. Height, depth and figures are measured. Positions, the mountain's shape and the speed of motion are illustration.
6. Animation shows something that happened: a copy moves in, a GPU sinks, the wait collapses. Reduced motion is respected.
7. The page always says whether it is recorded or live.

**Look.** Near-black with orange heat and pale blue calm; Instrument Sans. Tokens are at the top of the page's CSS. The
surface is plain WebGL2 without a library; if a browser cannot draw it, the text, figures and buttons still work.

**Limits.** It draws two GPUs, so a larger cluster needs another picture. Memory is read once, when the data was taken,
and vLLM reserves most of it up front, so depth is memory held, not work done. Without readings per GPU (the local
cluster's fake GPUs) the page knows how many are in use but not which, and fills them in order. GPU temperature, power and
the full queue tables are in the API but not on the page. Not tested with a screen reader. The page has not run against a
live GPU cluster.

## Missing and unusual values

The API gives every figure a source, a time and a status. A missing figure is shown as "—", never as 0, and one beyond the
top of its histogram as "over" the highest value the histogram can tell.
