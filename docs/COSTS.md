# What a batch costs: tokens, minutes, and dollars

Aggregate cost and time for building and calibrating replay-eval tasks,
so a batch can be budgeted before it is run. Every figure below is
traceable to a published report in this repository or to a measurement
cited with its date and method. Derived figures are labelled as
derived, with the arithmetic shown; quantities nobody has measured are
marked **not measured** rather than estimated silently.

As everywhere in this repository, this is aggregate-only: no task
names, instructions, solutions, verifiers, or per-task results. The
second batch calibrated on 2026-12-31
([#31](https://github.com/filipemarruda/agent-replay-evals/issues/31));
its measured calibration cost and wall time are included below, from
aggregate evidence. Nothing here guesses numbers that were not
measured.

## The short version

| Cost | Per task | Per batch of 6 | Basis |
|---|---:|---:|---|
| Mining + scaffolding (machine) | seconds | seconds to ~6 min | measured, see below |
| Environment setup + gates (machine) | ~1 min typical; minutes on JVM/cold caches | ~20 min of suite runs (batch 2) | measured |
| Cold image build + cache warmup (setup, prewarm) | ~5.5 min cold; seconds when cached | batch 2 measured: 213 s wall (310 s build/warmup, 10 built + 2 cached), off the attempts' clock | measured (batch-2 calibration prewarm) |
| Human authoring + calibration, end to end | order of 1 hour (batch 1) | order of 6 hours (derived: 6 × ~1 h) | reported for batch 1 |
| Calibration attempts | 6 scored planned (2 agents × 3); 4 scored with adaptive stopping at the 2+2 guard point | 36 scored planned; batch 2 measured 24 scored + 12 skipped (all 6 tasks stopped early) | by design; batch 2 measured |
| Calibration dollars | prepaid mean US$0.101/scored attempt (batch 2) | batch 2 prepaid US$1.21 for the round (US$1.28 with pilot); cumulative recorded prepaid incl. batch 1 US$2.23 under the US$5 guard; subscription nominal US$10.89 scored (flat subscription pays) | measured 2026-12-31, see below |

Calibration spend is measured in **tokens first** — total with
uncached in parentheses (total = input + output; uncached = input not
served from cache, plus output) — because that is the real spend on
every route. Dollar figures are detail: prepaid is charged per
attempt, subscription figures are nominal estimates, not charges.

| Row (scored attempts) | Resolved | Passes | Tokens (uncached) |
|---|---:|---:|---:|
| Batch 2 · Claude Code + Sonnet (12) | 2/6 | 4/12 | 21.69M (1.72M uncached) |
| Batch 2 · Pi + DeepSeek (12) | 1/6 | 2/12 | 101.35M (4.03M uncached) |
| Batch 2 corrected · Pi + Sonnet · clean surface (12) | 4/6 | 8/12 | 17.28M (1.78M uncached) |
| Batch 2 corrected · Pi + DeepSeek · clean surface (12) | 1/6 | 2/12 | 94.78M (3.28M uncached) |

The machinery is cheap. The budget is human judgment — candidate
triage, the symptom-only instruction, the second correct solution,
task-specific anti-cheat alternatives, probes — plus agent time and
quota during calibration. Anyone budgeting a batch should budget
those, not mining. That sentence is the finding of both the
[second-repository validation](VALIDATION-SECOND-REPO.md) and the
[validation matrix](VALIDATION-MATRIX.md); this report puts the
numbers behind it in one place.

## Machine time per stage

Single-machine, mostly single-run timings from the published reports:
orders of magnitude for budgeting, not benchmarks. Cold means empty
dependency caches; warm means a rerun with caches populated.

### Mining and scaffolding: seconds

| Stage | Measured | Source |
|---|---|---|
| Mine 800 commits | ~0.1 s (zustand, gin, gson) to ~0.2 s (HTTPX) | [matrix](VALIDATION-MATRIX.md), [second repo](VALIDATION-SECOND-REPO.md) |
| Candidates from those 800 | 31 (zustand), 21→73 (gin, before/after root-package support), 113 (gson, configured), 132 (HTTPX, configured) | matrix, second repo |
| Scaffold one candidate | ~0.2 s (HTTPX, gin root package), ~0.3 s (zustand, gin), ~0.4 s (gson); 0.2–0.8 s on reproduction | matrix, second repo, [reproduce](REPRODUCE.md) |
| Mine + score a harder batch funnel | ~6 min for 3,000 commits → 384 candidates → 74 after a harder filter → 6 selected (batch 2) | [results](RESULTS.md) |

Mining is a batch-level cost, not a per-task one: one pass over a
commit window produces the candidate pool the whole batch is triaged
from. The batch-2 funnel is the expensive version — a wider window
(3,000 commits) plus scoring — and it is still minutes.

### Environment setup: the ecosystem's install time

| Stack | Cold setup | Warm | Source |
|---|---:|---:|---|
| Python (venv + editable install + test deps) | ~7–27 s | not measured | second repo |
| TypeScript (pnpm install) | 48 s (47.7 s reproduced) | 3.0 s | matrix, reproduce |
| Go (`go mod download`) | 34 s | not measured | matrix |
| Java (Maven) | not measured on a normal network — the matrix run needed an ~11 min offline prefetch because the sandbox could not reach Maven Central; that says nothing about the pipeline | — | matrix |

Setup is paid once per environment/stack and then amortized across
gates and tasks that reuse it (batch 2: about 3.5 minutes to install
dependencies once for the whole batch, per [results](RESULTS.md) —
derived, that is ~0.6 min per task).

### Image builds and prewarm: ~5.5 min cold per task, paid as setup

Per-task container image builds on the Docker bench — environment
image plus verifier image, the latter including the transform-cache
warmup baked in since [#78](https://github.com/filipemarruda/agent-replay-evals/issues/78) —
measure **≈5.5 min per task cold** (batch-2 validation, recorded in
[#83](https://github.com/filipemarruda/agent-replay-evals/issues/83);
not yet in a published aggregate report). Derived for a batch of six
cold tasks: **≈33 min of build/warmup**. Since #83 that cost is paid
up front by `orl prewarm` / `orl calibrate --prewarm` and reported as
setup, separately from attempt time (see
[VALIDATE-CALIBRATE.md](VALIDATE-CALIBRATE.md)): at the default
`--parallel 2` the wall time is ideally about half the 33 min if the
bench is not saturated — that halving is derived arithmetic, not a
measurement, and parallel builds are not capped by the tasks'
container limits, so a saturated bench gives some of it back. An
unchanged task digest is a cached no-op check (seconds, expected;
not separately measured), and a changed `environment/`/`tests/`
rebuilds and rewarms only that image. A failed build stops the round
before any attempt or quota, so prewarm is also the pre-flight.

Disk is the other side of keeping a round warm: two prewarm tags per
task plus Harbor's tags over the same layers (tags are cheap; layers
are the footprint), the two images sharing base and install layers,
the verifier adding its `tests/` copy and baked cache. No per-task
GB figure is measured; leave tens of GB free, watch
`docker system df`, and prune between batches — old `orl-prewarm/*`
tags, then `docker image prune` — never mid-round, which would
re-cold the next attempt. `docker image prune -a` starts the bench
fully clean at the price of full cold builds and base pulls next
round.

### Gates: seconds, except cold compiled stacks

One gate is one run of the hidden suites against one variant
(do-nothing must fail, oracle must pass, plausible-but-wrong must be
rejected):

| Stack | nop | oracle | plausible-but-wrong | Source |
|---|---:|---:|---:|---|
| Python (HTTPX) | ~0.7–0.9 s each gate | | | second repo |
| TypeScript (zustand) | 4.1 s (3.0–3.1 s reproduced, whole suite file) | 1.9 s (1.6–1.8 s reproduced) | 1.6 s | matrix, reproduce |
| Go (gin) | 96 s first build; 3.4 s warm root package | 2.8 s; 2.7 s warm | 1.4 s (2.6 s warm cheat check) | matrix |
| Java (gson) | 56 s | 73 s (~72 s per gate through the preset) | 68 s | matrix |

The Java and cold-Go numbers are build-tool lifecycle time around
tests that themselves run in ~0.1 s, not pipeline overhead.

Derived totals for one candidate, mine → gates green, summing the
published stage times above:

- HTTPX: **under 1 minute** (published as such, not derived).
- zustand: **about 1 minute cold, about 15 s warm** wall time
  (published by the reproduction report; measured warm wall 16 s).
- gin: ~0.1 + 0.3 + 34 + 96 + 2.8 + 1.4 ≈ **2.2 min cold**, dominated
  by the first build; the warm root-package gates alone sum to
  3.4 + 2.7 + 2.6 ≈ 8.7 s.
- gson: gates alone sum to 56 + 73 + 68 = 197 s ≈ **3.3 min**,
  excluding the sandbox-only prefetch artifact above.

For a full batch, batch 2 is the measured reference: about
**20 minutes of suite runs across all gates for 6 tasks**
([results](RESULTS.md)) — derived, ~3.3 min of gate time per task,
on a large TypeScript repository. The full container validation
battery (do-nothing/oracle, alternative, lint, generic and
task-specific attacks, in Docker) then ran for batch 2 and gated 6/6
tasks with 48/48 generic attacks rejected ([results](RESULTS.md));
its total wall time across the interrupted, optimized, and resumed
legs is **not measured** as one figure. Its run count is
arithmetic, though: `2 × repeat + 1 + attacks` container runs per task.
Since [#75](https://github.com/filipemarruda/agent-replay-evals/issues/75)
the default `repeat` is 1 (was 3), saving 4 runs per task per battery,
checks already proven for the same task digest are not re-run at all,
images are reused across variants (Harbor content-addressed tags), and
runner workers are capped at container CPUs so parallel checks stop
oversubscribing the bench. The battery prints runs/hour so the wall-time
effect was measured on the resumed batch-2 battery: median trial
7.28 → 5.32 min and median verifier phase 5.05 → 3.94 min at parallel
3 with capped workers, warm throughput about 30 runs/hour.
Since [#78](https://github.com/filipemarruda/agent-replay-evals/issues/78)
the verifier image also bakes a warmed, read-only transform cache
(suites run once at image build; see
[VALIDATE-CALIBRATE.md](VALIDATE-CALIBRATE.md)): on the reference bench
the verifier phase measured ≈ 5 min of a ≈ 7.4 min trial with only
≈ 1.5 min of reported test time, so the expected saving is up to
≈ 3.5 min per trial — 30–45% of a validation trial, ≈ 2.1 h on a
sequential 36-attempt calibration round — at the cost of one suite run
per verifier-image build. The resumed batch-2 battery measured the
combined effect with the orchestration changes above (verifier median
5.05 → 3.94 min); the cache's isolated share was not separated.
Since [#82](https://github.com/filipemarruda/agent-replay-evals/issues/82)
the ≈ 90 s agent→verifier gap inside that trial (agent finished to
first test process, ≈ 54 min over a sequential 36-attempt round) is
recorded segment by segment in evidence — Harbor's per-phase
`TimingInfo` plus the verifier's own markers — so the next bench
round reports a median breakdown (`collect_and_stop` /
`verifier_env_start` / `grade_setup`) instead of one aggregate. The
segment breakdown is recorded in evidence; in the batch-2 calibration
round the median agent→verifier gap was 0.99 min across 25 started
attempts. From the pinned
Harbor 0.32.0 source, most of the gap is its sequential
collect → stop → create-verifier-environment path, which exposes no
pre-start hook to the CLI this pipeline invokes, so no saving is
claimed here beyond the bench job-poll cap dropping from 10 s to 4 s
(≈ 3 s less dead time between trials on average). Method and the
upstream change that would be needed:
[VALIDATE-CALIBRATE.md](VALIDATE-CALIBRATE.md).

As a floor for the battery shape itself: the public synthetic
example's whole validation (nop, oracle, anti-cheat) ran in a median
**0.31 s** over 5 runs (min 0.23 s, max 0.40 s), measured 2026-12-30
on the authoring VM with Python 3.12.3,
`python3 examples/synthetic-task/validate.py`. That is a toy task
with 11 verifier cases; it prices the harness, not a real task.

## Human time: the dominant cost

Authoring judgment is where the hours go: triaging candidates for
difficulty (a case named in the instruction, hard to reproduce, where
the obvious solution looks right), writing the symptom-only
instruction, writing a second correct solution a different way,
writing task-specific anti-cheat alternatives, and adding probes for
the shortcuts the commit's tests let through.

What is actually on record:

- **Batch 1: on the order of an hour per task, end to end** —
  authoring plus calibration attempts, almost none of it machine time
  ([second repo](VALIDATION-SECOND-REPO.md)). Derived for a batch of
  six: on the order of **6 hours**. The split between authoring alone
  and calibration supervision inside that hour was not recorded, so
  authoring-only time is **not measured**.
- **Batch 2: about 50 minutes of wall time** from mining to the
  merged private batch of six ([results](RESULTS.md)), of which the
  listed machine stages (mine/score ~6 min, install ~3.5 min, suite
  runs ~20 min) sum to ~29.5 min. Derived average: ~8.3 min of wall
  time per task. This is **not** comparable to batch 1's hour: batch
  2's alternative solution is weaker (restructured oracle behaviour,
  not from-scratch) and it has no behavioural probes yet. Container
  validation and calibration have since run (below), and the
  Same-Wall Check quarantined 3 of the 6 tasks — the shallower pass
  bought exactly the validation hole the missing from-scratch
  alternative would have caught. Human time for validation
  supervision, calibration supervision, and the Same-Wall reading was
  not separately recorded, so it is **not measured**.

Budgeting guidance, stated plainly: plan on the batch-1 order of
magnitude (~1 h/task end to end) for a fully authored, probed,
calibrated task, and treat anything faster as buying less validation
until a batch with from-scratch alternatives and probes records its
human time separately.

## Calibration: attempts, dollars, and the US$5 guard

### Attempts

Calibration runs two agent setups, 3 attempts per agent per task, one
attempt at a time on an idle Docker bench
([methodology](METHODOLOGY.md)):

| | Per task | Per batch of 6 |
|---|---:|---:|
| Scored attempts | 6 | 36 |
| …on the prepaid-quota agent | 3 | 18 |
| …on the subscription agent | 3 | 18 |

Infrastructure failures (the model never answered, the sandbox never
came up) are dropped and retried, so started runs can exceed scored
attempts; within one calibrator invocation, the round stops after
more than 2 infrastructure failures on one task/agent pair — but that
counter is per invocation, so restarting the round resets it and
retries across restarts are not bounded by it. Iterating also multiplies attempts:
batch 1 recorded **60 scored attempts across all task versions**
(README), against the 36 a single final pass needs — derived ratio
~1.7×, the price of hardening tasks that calibrated too easy. Budget
for more than one pass if the first pass misses the discriminating
band.

### Adaptive stopping: fewer attempts, less comparable numbers

With `--adaptive` (opt-in; guards and mechanism in
[`METHODOLOGY.md`](METHODOLOGY.md#calibration-guards) and
[`VALIDATE-CALIBRATE.md`](VALIDATE-CALIBRATE.md)), a fresh round stops
each task at the 2+2 guard point — 4 scored attempts instead of 6 —
once its band classification is decided, too easy for the pair, or an
out-of-band-hard candidate. Per batch of 6 that is 24 scored attempts
against 36 fixed, saving 12 attempts (a third of the round), provided
the round starts fresh: evidence already past 2+2 runs to the full 6,
so a resumed round saves only on tasks that had not passed the point.

On the batch-1 shape (5 of 6 tasks solved on every attempt by both
agents, 1 in band), a simulation over synthetic scored sequences
(`orl.calibrate.simulate_adaptive`, exercised in the test suite)
reports exactly that: 36 fixed attempts, 24 adaptive, reasons
5 × `too-easy-threshold` + 1 × `decided-in-band`. The original
estimate counted only the too-easy stops — 5 tasks × 2 attempts =
**10 attempts saved ≈ 2.5 h at ~15 min/attempt, ≈1.7 h at the
optimized ~10 min/attempt** — and the in-band task decided at the
floor saves 2 more (≈2–3 h total at those rates). Batch 2 then ran
adaptive for real: all 6 tasks stopped at the guard point, 24 scored
attempts and 12 skipped, plus 1 infrastructure retry. At the round's
measured mean scored attempt time (about 17.7 min pooled), the 12
skipped attempts are roughly 3.5 hours of bench time not spent —
derived arithmetic, since skipped attempts' durations are by
definition unmeasured. Prepaid dollars saved are likewise derived
(6 skipped prepaid attempts at the measured mean would be about
US$0.61) and minor against the US$5 guard, which adaptive stopping
does not change; the saving is bench wall time.

What the saving costs is comparability, and it is not optional to
disclose: pass@1 from a stopped round is truncated and biased
(too-easy tasks frozen at 100%, hard tasks at 0%), resolved counts
are lower bounds, the band count is a conservative lower bound only,
and mean cost/wall time per scored attempt reweights tasks (stopped
tasks contribute fewer attempts), so neither means nor totals compare
directly with a full round. Leaderboard rows from a stopped round
must disclose the early-stopped tasks and attempts actually scored
([`LEADERBOARD.md`](LEADERBOARD.md)). A round whose purpose is
comparing pass@1 should pay the full 36.

### Dollars: batch 2 measured, and what the guard does

Batch 2's calibration (2026-12-31, aggregate evidence) is the first
measured dollar record. Prepaid-quota side: **US$1.212340116 for 12
scored attempts, mean US$0.101028343 per scored attempt**; the
one-attempt-per-agent pilot before the round cost US$0.068938968
prepaid, for US$1.281279084 pilot-plus-round. Cumulative recorded
prepaid spend in evidence after the round, including batch 1, was
**US$2.226755544** — under the US$5 guard, which never bound. The
subscription side reported a nominal US$10.8901655 for its 12 scored
attempts (US$11.3228228 including one dropped infrastructure attempt,
US$11.7819514 including the pilot); that is nominal only, because a
flat subscription pays and the scarce resource is quota/time, whose
consumption per attempt remains **not measured**.

The corrected-batch recalibration (2027-01-01, two clean-surface Pi
rows staged at 2 scored attempts per task, 12 scored and 6 skipped
per row, early-stopped figures) added the second measured record.
Prepaid side (Pi + DeepSeek, re-measured fresh on the corrected
batch): **US$1.07600724 for 12 scored attempts, mean US$0.08966727
per scored attempt**, under the US$1.21 estimate derived from the
earlier row's mean. Cumulative recorded prepaid spend in evidence is
now **US$3.302762784** — still under the US$5 guard, which has never
bound; about US$1.70 of guard headroom remains, and only the prepaid
pair consumes it. Subscription side (Pi + Sonnet): nominal reported
cost **US$8.431393 for 12 scored attempts, mean US$0.70261608** —
nominal only, flat subscription, not charged against the guard, and
not comparable to the prepaid figure as a price. Its one-attempt
pilot before the row recorded a nominal US$0.3106 and is not counted
in the row. Corrected tasks ran longer than the pilot suggested: the
Sonnet row overshot its pre-row nominal estimate, while the DeepSeek
row came in under its prepaid estimate — per-attempt cost follows
task difficulty and model behaviour, not the batch label.

The spend guard's semantics are in the code
(`pipeline/orl/calibrate.py`, `LIMIT_USD = 5.0`) and summarized in
[results](RESULTS.md):

- The guard covers **every prepaid pair, from one pool** — in batch
  2 that was the Radius pair alone, and it still is: the Pi + Sonnet
  pair added in #110 runs on an Anthropic subscription OAuth
  credential (#116), so its reported cost is nominal like the
  Claude Code pair's and is not charged against the guard. Both
  subscription pairs report a cost, but a subscription pays for it;
  their marginal dollar cost is the flat subscription, and their
  real cost is quota/time, **not measured** here beyond the nominal
  figures (the Pi + Sonnet pilot recorded a nominal US$0.31 for its
  single attempt). The arithmetic below is batch 2's Radius rate
  and does not transfer to the subscription pairs. A three-pair
  batch still plans 18 prepaid attempts (one prepaid pair × 18),
  12 with adaptive stopping at the floor, so the US$5 pool covers
  the same share of a batch as the table below suggests for batch
  2's shape.
- The guard is **cumulative over all recorded evidence**, not per
  task or per batch: before starting each prepaid run, if recorded
  spend plus the largest previous charged run would cross US$5, it
  stops instead of starting. A second batch therefore starts from
  wherever the first batch's recorded spend left off, unless the
  limit is raised.
- US$5 is a **stopping threshold, not a hard cap**: a run already
  started can take the total past it. Runs that never reached the
  model are not charged; a charged run with no recorded cost stops
  the round rather than being guessed at.
- The guard assumes **one calibrator process at a time** (the
  sequential, idle-bench design above). It reads recorded spend
  before each run and reserves nothing, so two concurrent calibrator
  processes could both pass the check before either run is recorded
  and overshoot by more than one run.

What US$5 covers depends entirely on the per-run charge. Batch 2
measured that charge at a mean of about US$0.10 per scored prepaid
attempt (individual attempts ranged roughly US$0.05–0.18), so the
guard is roughly fifty prepaid attempts of headroom at that rate —
but harder tasks charged more, and the mean is an early-stopped,
task-reweighted figure. Labelled illustrative arithmetic — if every
prepaid run charged a uniform `c`, the guard lets a run start only
while `spent + c ≤ US$5`, so at most `5 / c` prepaid runs start:

| Hypothetical charge per prepaid run | Prepaid runs the guard would start | Against one batch's 18 prepaid runs |
|---:|---:|---|
| US$0.10 | 50 | ~2.8 batches |
| US$0.25 | 20 | ~1.1 batches |
| US$0.50 | 10 | ~0.6 of a batch |
| US$1.00 | 5 | ~0.3 of a batch |

Equivalently, under that same uniform-charge assumption, one
batch's 18 prepaid runs all start only if
`c ≤ US$5 / 18 ≈ US$0.28 per run`. That is an illustration, not a
bound the guard enforces on real charges: with varying charges the
last run can overshoot, so all 18 can complete with an actual
average above US$0.28 (17 runs at US$0.25 pass the check for an 18th,
which could then charge US$1 and finish at US$5.25), and the
largest-previous-run term can also stop a batch whose average is
below US$0.28 if one early run was expensive. Per task, the prepaid
side is 3 runs, i.e. `3c` dollars under the uniform-charge
assumption.
Reality sat in the first row of that table for batch 2. Treat US$5
as "a guardrail that stops a runaway round" that also happens to
price several batches at the measured rate — re-measure when the
model or task difficulty changes.

### Calibration wall time: batch 2 measured; timeout ceiling

Batch 2 measured it (2026-12-31, sequential attempts, prewarm paid as
setup): round span about **7 h 41 min** from first scored attempt
start to last finish, for 24 scored attempts plus 1 infrastructure
retry. Mean scored attempt wall time was **981.2 s (16.4 min)** for
the subscription pair and **1147.7 s (19.1 min)** for the prepaid pair
(medians 792.2 s and 965.7 s); pooled mean about 17.7 min, median
about 14.6 min. Median agent execution was 10.09 min, median
agent→verifier gap 0.99 min, and median verifier phase 2.56 min
across the 25 started attempts. These are early-stopped figures:
every task stopped at 2+2, so the means reweight tasks and do not
price a full 36-attempt round directly — derived, a full round at
the pooled mean would be roughly 10.6 hours. The pilot before the
round took about 21 min for its two attempts. Prewarm was 213 s wall
(310 s build/warmup; 10 images built, 2 cached).

The corrected-batch rows (2027-01-01, sequential, prewarm as setup,
early-stopped at 2 scored attempts per task) measured: Pi + Sonnet
mean **903.1 s (15.1 min)** per scored attempt, round span about
3 h 10 min for 12 attempts plus 212 s prewarm (2 images built, 10
cached); Pi + DeepSeek mean **1116.7 s (18.6 min)** per scored
attempt, round span about 3 h 52 min for 12 attempts plus 10 s
prewarm (all 12 images cached), including two agent timeouts at the
30 min cap counted as fails. Same early-stopped caveat: these means
reweight tasks and do not price a full 18-attempt row directly.

Attempts run sequentially, so batch wall time is the sum of attempt
times. The hard ceiling numbers are the
scaffolded timeouts (`pipeline/orl/scaffold.py`): 1,800 s (30 min)
for the agent and 1,500 s (25 min) for the verifier per attempt,
plus environment builds (1,800 s build timeout). Derived ceiling,
if every attempt timed out on both agent and verifier: 55 min per
attempt, 5.5 hours per task (6 attempts), 33 hours per batch of six
(36 attempts), excluding builds and infrastructure retries. That is
a worst-case bound for scheduling, not an expectation — batch 2's
real attempts averaged about 17.7 min, far under the ceiling, with
two agent timeouts at the 30 min cap. Cold builds sit outside that
clock when
the round starts with `--prewarm`: batch 2 measured 213 s wall for
six tasks with two images already cached, reported separately, so
attempt timings
carry no cold-build time. Without prewarm the same builds land
inside the first attempt of each task instead — same machine time,
worse measurement.

## How it scales: marginal cost of one more task

| Stage | Marginal cost of task N+1 | Why |
|---|---|---|
| Mining | ~0 | One pass over the window yields the pool (0.1–0.2 s per 800 commits; ~6 min for batch 2's 3,000-commit scored funnel) |
| Candidate triage | Human minutes, unmeasured separately | The pool is finite: 384 → 74 → 6 in batch 2; a bigger batch needs a wider window or a looser filter, which costs triage quality or time |
| Scaffold | ~0.2–0.4 s machine | Measured across stacks |
| Environment setup | ~0 once the stack's install is warm; cold install 7–48 s by stack | Amortized; batch 2 paid ~3.5 min once for six tasks |
| Image build + warmup (prewarm) | ~5.5 min cold; ~0 (cached no-op) for an unchanged digest | Linear in distinct environment/tests folders; paid as setup before the round, parallelizable (`--parallel`, default 2) |
| Gates | ~3.3 min/task derived from batch 2 (20 min / 6); seconds on small repos | Linear in tasks and in hidden-suite size; JVM/cold builds dominate where they apply |
| Human authoring | The dominant term: batch-1 order ~1 h/task end to end including calibration | Linear, and not compressible by the pipeline; weaker alternatives/probes buy speed at validation depth (batch 2) |
| Calibration attempts | 6 scored attempts planned (3 prepaid + 3 subscription); 4 scored per task when adaptive stopping fires at 2+2 (batch 2: all 6 tasks), plus retries and hardening passes (~1.7× observed in batch 1) | Linear in tasks × agents × attempts |
| Calibration dollars | `3c` prepaid per task planned (`2c` when adaptive stopping fires), `c` measured at mean ≈US$0.101/scored attempt in batch 2; guard is cumulative, so later batches share the same US$5 pool | At the measured rate the guard prices several batches; re-measure `c` when model or difficulty changes |

In one line: the pipeline's marginal machine cost per task is
minutes at most and usually seconds; the marginal human and quota
cost is the batch budget, and it scales linearly with tasks, agents,
and attempts. Doubling attempts per agent for tighter statistics
doubles calibration cost and buys nothing on authoring; doubling
tasks doubles authoring too.

## Not measured / pending

Explicitly open, so nobody budgets on a guess:

- Container validation battery wall time as one figure (batch 2 ran
  in interrupted, optimized, and resumed legs; per-leg throughput is
  reported above, the total is not a single measurement). The cached
  prewarm no-op time and the per-task disk footprint are not measured
  yet.
- Human supervision time for container validation, calibration, and
  the Same-Wall Check, split from authoring.
- Authoring-only human time, split from calibration supervision and
  triage.
- Subscription-agent quota consumption per attempt (its dollar cost
  is a flat subscription; the scarce resource is quota/time).
- Bench hardware/electricity cost — treated as sunk; no figure
  exists.

## Sources

- [`RESULTS.md`](RESULTS.md) — batch 1 and batch 2 aggregate
  findings, funnel, calibration and Same-Wall outcomes.
- [`LEADERBOARD.md`](LEADERBOARD.md) — batch 2 per-pair aggregates
  (pass counts, mean cost and wall time per scored attempt).
- [`VALIDATION-SECOND-REPO.md`](VALIDATION-SECOND-REPO.md) — HTTPX
  stage timings; batch 1's ~1 h/task end to end.
- [`VALIDATION-MATRIX.md`](VALIDATION-MATRIX.md) — zustand/gin/gson
  stage timings, cold/warm and preset re-gates.
- [`REPRODUCE.md`](REPRODUCE.md) — reproduced zustand timings,
  cold/warm wall time.
- [`METHODOLOGY.md`](METHODOLOGY.md) — calibration design (attempts,
  sequential bench, infrastructure-failure handling).
- `pipeline/orl/calibrate.py` — `LIMIT_USD`, guard condition, charged
  runs; `pipeline/orl/scaffold.py` — agent/verifier/build timeouts.
- Synthetic battery timing: measured 2026-12-30 for this report,
  method and figures in the gates section above.
