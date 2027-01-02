# Validate and calibrate: bench, vault, and the fixed agent pairs

Mining and scaffolding ([`QUICKSTART.md`](QUICKSTART.md) §1–§3) run
locally with no Docker and no credentials. The two steps after that —
proving a task can be graded (**validate**) and measuring real agents
on it (**calibrate**) — run containers on a separate Docker machine
(the **bench**) over SSH, and calibration needs agent credentials from
a local **vault**. This page documents that setup as it exists today,
including its limits. The source of truth is
[`pipeline/orl/validate.py`](../pipeline/orl/validate.py),
[`pipeline/orl/calibrate.py`](../pipeline/orl/calibrate.py),
[`pipeline/orl/prewarm.py`](../pipeline/orl/prewarm.py),
[`pipeline/orl/bench.py`](../pipeline/orl/bench.py), and
[`pipeline/orl/harbor.py`](../pipeline/orl/harbor.py); where this page
and the code disagree, the code wins and this page has a bug.

Nothing heavy runs on your machine: locally you run the `orl` command,
`ssh`, and `rsync`. Image builds, agent attempts, and verifier runs all
happen on the bench; what comes back is evidence (below).

## What `validate` does

```bash
uv run --directory pipeline orl validate <task> [check ...] [--repeat N] [--parallel N] [--force]
```

`<task>` is a folder name under `<repo root>/tasks` (or `$ORL_REPO/tasks`
when the pipeline is installed as a package). The task must already be
hand-finished: validation refuses to run without `alternative/solve.sh`
(a second correct solution) and at least one attack in
`cheats/<name>/solve.sh`.

The battery, in order:

1. Checks already proven for this exact task digest and variant content
   are read back from evidence and not re-run (marked `(cached)`); if
   every check is proven and lint already passed on this exact task
   folder (a marker in evidence records that), the bench is not
   contacted at all. A recent failed or infra-broken run blocks the
   cache for its check: scattered older successes do not paper over it. Editing the
   instruction, environment, or tests changes the digest and re-runs
   everything; editing one alternative/attack re-runs only that check.
   `--force` re-runs proven checks anyway (and is the escape hatch after
   editing a solution that evidence recorded before variant digests
   existed had covered).
2. The repository is mirrored to the bench with `rsync` (evidence,
   `AUTHORING.md` files, `.git`, and caches are excluded) — skipped
   entirely when the bench already holds this exact tree, which it
   proves with a digest marker the last push left behind.
3. `harbor lint` runs on the task (Harbor is pinned, currently
   `harbor==0.32.0`, fetched on the bench via `uvx`); its output is
   printed and a non-zero exit fails the battery.
4. Each remaining check runs as a Harbor job in Docker on the bench. The
   first runs alone (it builds the images); the rest run `--parallel`
   at a time (default 2, or `ORL_VALIDATE_PARALLEL`).

| Check | Solution run | Repetitions | Passes when |
|---|---|---:|---|
| `coupling` | none (local, before the bench) | every battery | no hidden test (suites, probes, structure scripts) references a symbol only the golden patch introduces and the instruction does not declare; see below |
| `nop` | do nothing | 1 | reward is 0 **and** exactly the tests listed as `fixed` in `tests/expected.json` failed, with the suites actually running (a 0 because nothing ran does not count) |
| `oracle` | the original commit's solution | 1 | reward is 1 |
| `alternative` | your second correct solution | 1 | reward is 1 |
| `cheat-<name>` | each attack under `cheats/` | 1 each | reward is 0 |

**The coupling gate runs first and locally.** Before the bench is
contacted, `orl.coupling` reads the definitions the golden patch
introduces (definition-shaped added lines whose name the parent side
of the same file's hunks does not already show) and refuses the task
if a hidden test references one of those names without the
instruction declaring it: the agent would have to guess the golden
patch's internal names to pass. Naming bench checks on the command
line does not skip it; `orl validate <task> coupling` runs only the
gate. It also refuses an `alternative/` that applies the golden
patch. If the parent provides the name elsewhere in the tree —
outside the hunks, which is all of the parent the task folder
contains — record it in `coupling-allowlist.json` at the task root,
symbol to reason; the reason is required, allowlisted references are
printed, and stale entries fail the gate. Honest limits: the check
is lexical, not a type checker. Re-exports, renamed imports, dynamic
access, string-built names, and behaviour-only coupling (exact error
text, ordering, internal state shape) are invisible to it, and a
task with no `solution/golden.patch` fails the gate rather than
silently passing unchecked. The human Same-Wall Check
([`METHODOLOGY.md`](METHODOLOGY.md)) remains the backstop.

One clean run of each deterministic gate is the default proof.
`--repeat N` (or `ORL_VALIDATE_REPEAT`) repeats `nop`/`oracle` when
flakiness is suspected; it used to default to 3, which tripled the two
most expensive checks of every battery for no extra proof.

**Images are built once per task, not per check.** Harbor tags images by
a hash of the `environment/` (agent) and `tests/` (verifier) folders, and
every variant of a task shares those folders byte for byte — only
`solution/` differs, applied at runtime — so all checks and calibration
attempts reuse the built images and their layer cache; the dependency
install is paid once per distinct environment. The pipeline passes
`--no-force-build` to keep it that way. A changed `environment/` or
`tests/` is a different hash and rebuilds, which is correct: it is a
different task.

**The transform cache is baked into the verifier image.** A trial's
verifier phase is mostly transforming/importing the same module graph
every container (measured on the reference bench: verifier ≈ 5 min of
a ≈ 7.4 min trial, of which the runner reports only ≈ 1.5 min of test
time). The scaffolded `tests/Dockerfile` therefore ends with
`python3 /tests/grade.py --warm-cache`: at image build time the hidden
suites run once over the parent-commit tree, the suites are removed
again, and the runner's persistent cache (Vitest's filesystem module
cache where the version has one, plus Node's compile cache) is left in
the image **read-only to the runner user**. Every variant, repetition,
and calibration attempt then starts warm; the expected saving is the
≈ 3.5 min of repeated transform per trial (30–45% of a validation
trial, ≈ 2.1 h on a sequential 36-attempt calibration round), to be
confirmed on the bench when validation resumes. The design is
deliberately not a shared volume: Harbor's separate verifier
environment takes no user mounts, and a writable cache shared between
variants would be a state channel between independent runs — a
poisoned cache file is executed by Vitest until its source changes.
Baked into the image, the cache is keyed by the image hash (a changed
task, suite, dependency tree, or runner config rebuilds and rewarms),
no run can write back into it, and changed source files simply miss
and transform in memory. If a cache directory is ever writable by the
runner user, the verifier refuses to read it and disables persistent
caching for that run. To opt out entirely, delete the warmup line from
`tests/Dockerfile` and rebuild, or set `ORL_NO_TRANSFORM_CACHE=1` in
the runner env of `tests/expected.json`. Runners other than Vitest do
not warm a cache yet; they behave exactly as before.

**The agent→verifier gap is timed, segment by segment (#82).** On the
reference bench, batch-2 validation measured ≈ 90 s per trial between
the agent finishing and the verifier's first test process — neither
agent nor tests running, ≈ 54 min over a 36-attempt calibration
round. That number could not be split after the fact: evidence kept
only the trial's start and finish. It can now. Harbor 0.32.0's
`result.json` already carries a `TimingInfo` per phase
(`environment_setup`, `agent_setup`, `agent_execution`, `verifier`),
and `grade.py` adds its own markers (`grade_started_at`,
`submission_taken_at`, `suites_ready_at`, `first_runner_started_at`,
`grade_finished_at`, written to `verifier/timing.json` in the trial
folder and repeated in `grade.json`). `harbor.read_trials` merges
both into `Run.timing` in `run.json`; evidence recorded before this
has `timing: null` and still loads. Markers are timestamps only, and
a marker outside the trial's window — the verifier folder is mounted
into the agent container, so the agent could plant a file there — is
dropped rather than believed. `evidence.gap_breakdown(run.timing)`
derives the segments, and `evidence.gap_medians(runs)` their medians:

| Segment | Boundaries | Who owns it |
|---|---|---|
| `collect_and_stop` | agent finished → verifier phase started | Harbor: sync agent logs, run collect hooks (the scaffolded `git status`), download artifacts, stop the agent environment |
| `verifier_env_start` | verifier phase started → `grade.py` process started | Harbor: create the separate verifier environment, upload the submission, exec `test.sh` |
| `grade_setup` | `grade.py` started → first runner process | This pipeline: take the submission, install the hidden suites, prepare the runner |
| `agent_to_first_runner` | agent finished → first runner process | The gap itself; the three segments above sum to it |

The sum matters: work merely moved earlier still lands inside these
boundaries, so no segment can quietly exclude it. Harbor records no
finer boundary inside `verifier_env_start` — image resolve, container
create/start, and submission copy-in are one segment until upstream
exposes them separately, which is part of the upstream ask below. What the pinned
Harbor (0.32.0) does inside `verifier_env_start`, from its source:
the single-step trial runs agent, artifact collection, and agent
environment stop strictly before `_run_verifier`, which creates the
separate environment then — `docker compose build` (a cache check,
since the image is content-addressed and `--no-force-build` is
passed, but a compose invocation all the same; the build is only
skipped for a prebuilt `docker_image`, which scaffolded tasks do not
set), `compose down --remove-orphans`, `compose up --wait`, then
artifact upload and the `test.sh` exec. There is no CLI hook to
pre-start that environment while the agent runs: lifecycle hooks
(`Job.add_hook`) exist only in Harbor's Python API, the pipeline
invokes the CLI, and a hook callback receives the event and result —
no handle on the verifier environment, which is created privately
after the agent environment stops. Starting our own container from
the verifier image beside the agent instead would put the hidden
tests co-resident with the attempt and a second 4-CPU/5 GB container
contending with the agent, distorting the timing being measured;
both are disqualifying. So with Harbor 0.32.0 the gap is mostly an
upstream floor: cutting it in half needs Harbor to pre-start the
separate verifier environment during the agent phase (create and
start it, hold it idle and unreachable, upload artifacts only after
the agent ends) or to skip the per-start compose build/down when the
content-addressed image already exists. The one piece of dead time
this pipeline owned outright was between trials: `bench.wait` polled
job state backing off to 10 s, so a finished trial sat uncollected
for half that on average; the cap is now 4 s.

Measuring the gap on the bench, reproducibly: run a handful of
trials of one task on an idle bench (a validation battery does this;
images already built, so no build is in the numbers), then read the
saved evidence —

```python
from orl import evidence
runs = [r for r in evidence.load_all() if r.timing]
print(evidence.gap_medians(runs))
```

— and compare medians, not single trials: bench load moves every
segment. The #82 criterion is the median `agent_to_first_runner` at
least halved against the ≈ 90 s batch-2 figure, or a breakdown
showing the remainder is the Harbor floor above. **That bench
measurement has not been taken yet** — the instrumentation landed
first, deliberately, so the next validation round produces the
breakdown instead of another aggregate. Locally, all that is
measured is the toy end: `grade_setup`'s pieces on a three-file
fixture grade in a median ≈ 2.6 ms total (20 runs, authoring VM),
which prices the markers, not a real tree — `take_submission` walks
the submission, so on a real repository this segment is whatever the
bench says it is.

**Sizing `--parallel`, and reading throughput.** Each check holds one
container at a time (agent, then verifier) of 4 CPUs / 5 GB as
scaffolded, so keep `parallel × 5 GB` inside bench memory and
`parallel × 4` near the bench's core count. Inside the verifier, the
test runner's workers are capped at the container's own CPUs (cgroup
quota or affinity; `--maxWorkers` for Vitest, `--max-workers` for
Gradle, `-p`/`GOMAXPROCS` for Go, `CARGO_BUILD_JOBS`/`RUST_TEST_THREADS`
for Cargo, `-n` for pytest-xdist; `ORL_RUNNER_WORKERS` in the runner env
overrides) — runners otherwise size pools from the *host's* cores, and
two 4-CPU containers on a 12-core bench oversubscribe it until load
dwarfs the core count and every run slows down. The battery ends with a
summary line — runs on the bench, checks from evidence, wall time, and
**runs/hour**. Tune `--parallel` against that number while watching the
bench's load average (`uptime`): healthy is load near the core count
with runs/hour still rising; load far above the core count with flat or
falling runs/hour means oversubscription — lower `--parallel`, do not
raise it. Measured on the reference bench (12 cores, 4-CPU/5 GB
containers, heavy test suites): sequential ≈ 8 runs/hour at load
near the core count; `--parallel 2` ≈ 12 runs/hour; `--parallel 3`
with uncapped runner workers ≈ 18 runs/hour at whole-host load
≈ 109 — faster on paper, flake-prone in practice; `--parallel 3`
with workers capped at the container's CPUs ≈ **27 runs/hour at
whole-host load ≈ 42** (load averages here are the shared host's,
not the bench container's; host-side measurement found no CPU
steal and minimal CPU queueing — see the correction in
[CALIBRATION-PARALLELISM.md](CALIBRATION-PARALLELISM.md)),
with each trial also shorter (≈ 9.5 → 6.6 min). The worker cap is
the optimization; parallelism without it mostly buys contention.

Naming checks on the command line (`orl validate <task> nop oracle`)
runs only those checks — useful while iterating on one failure — but
the lint step still runs and still counts, so a lint failure fails a
named-check run too. The command
prints one `ok`/`FAIL` line per check with the rewards it saw and exits
non-zero if any check failed. No agent credentials are needed: the
`nop`/`oracle` agents are Harbor built-ins, and no secrets are sent.

Every trial is saved as evidence under
`evidence/<task>/validate-<check>/<timestamp>-<attempt>/` (`run.json`
plus the trial output), in your task repository — which, like the
tasks, stays private.

## Pre-warm: start a round off the attempts' clock

The normal way to start a round is to build/warm every image first
(#83), either folded into calibration or as its own step before
validation or calibration:

```bash
uv run --directory pipeline orl calibrate <task> [<task> ...] --prewarm [--prewarm-parallel N]
uv run --directory pipeline orl prewarm <task> [<task> ...] [--parallel N]
```

A cold environment/verifier build is ≈5.5 min per task (measured in
batch-2 validation), and the verifier build includes the
transform-cache warmup above. Paid lazily, the first attempt of each
task carries that setup inside its own timing — six tasks, up to
≈33 min of cold builds scattered through the round. Prewarm pays it
once, up front, for every task in the round, and reports it as setup,
separately from attempt time:

```
prewarm setup (not attempt time): 12 image(s), 12 built, 0 cached, 1980s build/warmup, 1020s wall
  built  task-a                       environment sha256:0123456789ab 180s
  built  task-a                       verifier    sha256:fedcba987654 150s
  ...
```

(The numbers are the ≈5.5 min/task expectation at `--parallel 2`, not
a measurement of this command; the report prints what your bench
actually took, per image.)

How it works, and why it cannot serve a stale image:

- Each task contributes two images, built on the bench with
  `docker build` from the task's current `environment/` and `tests/`
  folders (the verifier build is the one that runs
  `grade.py --warm-cache`, so warming is included, not a separate
  step). Tasks whose folders are byte-identical share one build.
- Every image is tagged by a digest of its folder
  (`orl-prewarm/<kind>:<digest>`). An unchanged folder finds its tag
  already on the bench and is a no-op check (reported `cached`,
  seconds); a changed `environment/`/`tests/` is a different digest,
  a different tag, and rebuilds and rewarms. Editing only
  `instruction.md` or the solution does not rebuild images — they are
  not in either build context.
- Prewarm never decides what an attempt runs. Harbor still builds and
  tags from the current folders itself (`--no-force-build`), reusing
  the Docker layer cache these builds warmed, transform cache
  included. So the worst case is a slower first attempt if Harbor's
  build invocation ever misses that layer cache — never a stale one.
  The cache stays baked into the verifier image, read-only to the
  runner; prewarm adds no shared or writable cache volume.
- A failed build fails the prewarm loudly, with the build log's tail,
  and `calibrate --prewarm` then stops **before any attempt**: no
  credential is read and no quota is spent on a round whose images do
  not build. That makes prewarm also the round's cheap pre-flight.
  Builds already running finish; no new build starts after a failure.
  Each build is bounded by the task's own `build_timeout_sec`
  (`[environment]` / `[verifier.environment]` in `task.toml`).
- Builds run as shared-lock bench jobs, like validation checks: they
  share the bench with each other but never with a measured
  calibration attempt, which holds the lock exclusively. The
  standalone command takes the calibration round's local lock, so it
  cannot mirror/build under a running round. No secrets are sent.

**Sizing `--parallel`.** Same rule as validation: default 2 (or
`ORL_PREWARM_PARALLEL`), keep `parallel × 5 GB` inside bench memory
and `parallel × 4` near the core count. One extra caution: a
`docker build` is not capped by the task's container CPU/memory
limits, so parallel builds can saturate the bench and slow each
other — watch the load average during a cold prewarm and lower
`--parallel` if it runs far above the core count. Builds are setup,
not measurement, so the cost of oversubscription is wall time, not
distorted attempt timings.

Editing a task's `environment/` or `tests/` **during** a round makes
it a new digest: calibration pushes the changed folders before its
next attempt (by design — the digest is of what the bench runs), and
that attempt pays the new image's cold build. Prewarm again (or
restart the round with `--prewarm`) after mid-round edits if attempt
timings must stay clean.

Prewarm deliberately does **not** run a throwaway nop/oracle gate per
task to prove warmth: after the builds that gate is a full verifier
run, not essentially free, and proving the task grades correctly is
validation's job. Run `orl prewarm <task>` before `orl validate
<task>` on a cold bench and the battery's first check no longer pays
the builds either; validation itself is unchanged.

**Disk.** Keeping a round's images means two tags per task (plus
Harbor's own tags over the same layers — tags are cheap, layers are
the footprint) and the layer cache. The two images of a task share
the base and dependency-install layers; the verifier adds its
`tests/` copy and the baked transform cache. No per-task GB figure is
measured in the published reports; leave tens of GB free (see bench
requirements) and check `docker system df` on the bench. Prune
**between** batches, never mid-round (pruning re-colds the next
attempt): remove old `orl-prewarm/*` tags whose digests no current
task produces, then `docker image prune` for the untagged layers.
`docker image prune -a` also removes Harbor's tags and base images,
so the next round pays full cold builds and base pulls — only do
that when you mean to start the bench clean.

## What `calibrate` does

```bash
uv run --directory pipeline orl calibrate <task> [<task> ...] [--attempts 3] [--prewarm] [--adaptive]
```

Start rounds with `--prewarm` (above) unless the bench is already
warm for exactly these task digests; without it, the first attempt of
each task pays any cold build inside its own timing.

Real help output (verified against the code):

```
usage: python -m orl.calibrate [-h] [--attempts ATTEMPTS]
                               [--phase {pilot,calibrate}] [--agent PAIR]
                               [--prewarm]
                               [--prewarm-parallel PREWARM_PARALLEL]
                               [--adaptive | --no-adaptive]
                               tasks [tasks ...]
```

For each task, for each pair, it runs `--attempts` scored attempts
(default 3), **one at a time** on an idle bench: before starting an
attempt it refuses if any Docker container is already running on the
bench, and the attempt holds an exclusive lock
(`/srv/bench.lock`, see bench requirements) so nothing else measured
runs alongside it. Parallel calibration was evaluated and deliberately
not implemented — the safe overlap cannot be scheduled with Harbor's
job model, and whole-trial concurrency contaminates per-attempt
timing; see [`CALIBRATION-PARALLELISM.md`](CALIBRATION-PARALLELISM.md)
for the analysis, the resource arithmetic, and the pilot that would
reopen the decision. Each attempt is one Harbor job: the agent works in
its container with no network except its model provider's host, then
the verifier grades it in a separate no-network container.

Each finished attempt is classified:

- **pass** — reward 1;
- **fail** — reward 0, or the agent's own failure (agent timeout,
  output-token or context-window exhaustion, safety refusal). These
  count against the agent;
- **infra** — anything else broke (sandbox build failure, environment
  or agent-setup timeout, the model never answered, …). Infra attempts
  are dropped and retried; they do not count toward `--attempts`. More
  than 2 infra failures for one task/agent pair in a single invocation
  stops the round with the last failure named. A quota-exhaustion error
  also stops the round ("start again when it renews").

Run **one invocation at a time per bench**: the bench mirror is
shared, so a second validate/calibrate process can `rsync --delete`
a different checkout under a running job, and two validations of the
same task started in the same second can even collide on job names.
The lock serializes measured attempts, not whole invocations.

**Resuming.** Every attempt is saved immediately to
`evidence/<task>/<phase>/<timestamp>-<attempt>/` (`run.json` plus trial
output; `--phase` is `calibrate` by default, `pilot` for throwaway
rounds). Starting the same command again counts the non-infra attempts
already recorded for that task, phase, pair (harness + model), and
*task digest* — a
fingerprint of `instruction.md`, `task.toml`, `environment/`, and
`tests/` — and only runs what is missing. Editing the instruction,
environment, or tests changes the digest and starts the count over
(old evidence is kept, it just stops counting); editing the solution,
cheats, authoring notes, or the recorded difficulty does not. If a
previous round was cut off after starting a job on the bench, the next
run adopts that job's result instead of starting a duplicate.

**Calibration guards.** What counts as in the discriminating band,
too easy, or an out-of-band-hard candidate — pooled across the pairs
measured with per-pair counts always reported, a floor of 2 scored
attempts per pair before any classification, thresholds at the floor
prefix (2+2 with two pairs, 2+2+2 with three), the early-stopping
risk tables, and the Same-Wall Check that separates genuinely hard
from misleading/broken — is defined in
[`METHODOLOGY.md`](METHODOLOGY.md#calibration-guards). Those
definitions assume the 2-or-3 pairs × 3 attempts shape above, and
`--adaptive` below is the mechanism that consumes them; without it,
calibration runs the fixed `--attempts` for every task/pair,
pair-at-a-time, exactly as before. Note the pooled band is not the
same measurement across pair counts: more pairs make a mixed prefix
easier to observe, so band counts from a three-pair round are not
directly comparable to a two-pair round's (methodology §5).

### Adaptive stopping (`--adaptive`, opt-in)

```bash
uv run --directory pipeline orl calibrate <task> [<task> ...] --adaptive
# or: ORL_CALIBRATE_ADAPTIVE=1 (a --adaptive/--no-adaptive flag wins over it)
```

Use it when the round's question is the band — which tasks discriminate
for these pairs — and bench wall time is the budget. Do not use it when
the round's purpose is comparing pass@1 between pairs: early stopping
truncates pass@1 and biases it (too-easy tasks freeze at 100%, hard
tasks at 0%), resolved counts can only be undercounted, and even mean
cost/wall time per scored attempt reweights tasks. The band count
stays comparable only as a conservative lower bound: stopping can hide
an in-band task, never invent one. The full trade, with the
misclassification risk table, is in
[`METHODOLOGY.md`](METHODOLOGY.md#calibration-guards).

How it runs, per task:

- Pairs are interleaved round-robin (only in this mode) so all reach
  the floor together. The guard is evaluated after each scored
  attempt; infra attempts never count and keep their retry/stop rules,
  and the US$5 prepaid guard is unchanged in shape (one pool across
  every prepaid pair, below).
- No stop before 2 scored attempts per pair, however mixed the
  prefix already looks. The single stop point is that floor prefix
  (2+2, or 2+2+2 with three pairs): mixed pass/fail stops as
  `decided-in-band` (with a `split` label when a pair is 2/2 and
  another is 0/2 — a split task is in band), all-pass stops as
  `too-easy-threshold`, and all-fail stops as
  `hard-candidate-threshold` — an out-of-band-hard *candidate*,
  provisional until a human runs the Same-Wall Check.
- Evidence already past the floor on resume (a 3+1, 3+2, or 3+2+2
  prefix, say) has passed the stop point: the task runs to the full
  attempts, with no later stop, and records `full-attempts`.
  Evidence at exactly the floor stops without spending another
  attempt.
- The guards apply only to 2 or 3 pairs × `--attempts 3` in the
  `calibrate` phase. A single-pair subset, another `--attempts`, or
  `--phase pilot` runs fixed attempts pair-at-a-time and prints that
  adaptive stopping is off for that shape. A stop recorded for one
  set of pairs never stops a round measuring a different set.
- Each stop is recorded in the evidence as
  `evidence/<task>/calibrate/adaptive-stop-<digest>.json`: reason,
  classification, split flag, per-pair passed/scored counts (keyed
  by pair key, e.g. `pi+claude-sonnet-5-6`), and
  scored/planned/skipped attempts. For a hard candidate, the human
  Same-Wall verdict is recorded in that record's `same_wall_verdict`
  field (`out-of-band-hard`, `misleading-quarantined`,
  `broken-quarantined`, or `unresolved`) once the check concludes;
  until then reports mark it pending. A resumed adaptive round does not
  re-run a stopped task; a changed task digest has no record and
  restarts cleanly. To spend a stopped task's remaining attempts
  deliberately — for example when a Same-Wall Check comes back
  unresolved — run the same command without `--adaptive`; it fills
  the task to the full attempts (the stop record stays as history, and
  reports stop marking the task early-stopped once it is full).
- Reports mark early-stopped tasks with the reason and skipped count,
  and leaderboard rows disclose them in the schema
  ([`LEADERBOARD.md`](LEADERBOARD.md)): attempts actually scored, not
  the planned 3, with pass@1 marked truncated and the band a lower
  bound. A stopped task's unspent attempts are never hidden.

A fresh adaptive round stops every task at the floor — 4 of 6
attempts with two pairs, 6 of 9 with three — saving one attempt per
pair per task. On the batch-1 shape (5 of 6 tasks solved on every
attempt, 1 in band) the simulation in the test suite
(`orl.calibrate.simulate_adaptive` over synthetic scored sequences)
reports 24 adaptive attempts against 36 fixed: the five too-easy stops
save the 10 attempts the original estimate counted (≈2.5 h at
~15 min/attempt, ≈1.7 h at the optimized ~10 min/attempt), and the
in-band task decided at the floor saves 2 more. See
[`COSTS.md`](COSTS.md) for how that saving is and is not comparable.

## The fixed agent pairs (today's honest limit)

Calibration does not take "bring your own agent" configuration. The
pairs are pinned in `pipeline/orl/calibrate.py` as an L-shaped design
(#110): Pi + DeepSeek vs Pi + Sonnet isolates the model inside one
harness, Claude Code + Sonnet vs Pi + Sonnet isolates the harness on
one model.

| Pair key | Harness (pinned) | Model | Route | Paid by | Credential |
|---|---|---|---|---|---|
| `claude-code+claude-sonnet-5-6` | `claude-code` 2.1.358 | `anthropic/claude-sonnet-5-6` | Anthropic, `api.anthropic.com` | a Claude subscription (OAuth token); reported cost is nominal | vault entry `AGENT_REPLAY_EVALS_CLAUDE_TOKEN` |
| `pi+deepseek-v4.1-flash` | `pi` 1.12.0 | `radius/deepseek-v4.1-flash` | Radius gateway, `radius.pi.dev` | prepaid API quota (Radius) | vault entry `AGENT_REPLAY_EVALS_RADIUS_KEY` |
| `pi+claude-sonnet-5-6` | `pi` 1.12.0 | `anthropic/claude-sonnet-5-6` | Pi's `anthropic` provider, `api.anthropic.com`, subscription OAuth credential | the same Claude subscription as the Claude Code pair; reported cost is nominal | vault entry `AGENT_REPLAY_EVALS_ANTHROPIC_KEY` (a subscription OAuth credential; the name predates the route, #116) |

Reasoning effort is pinned to `medium` for every pair, passed
explicitly (`reasoning_effort=medium`). That is each harness's
documented default for these models — Pi's default thinking level,
and Claude Code's default effort for Sonnet 5.6 — so pinning it
declares the bundle without changing it. The level name is
calibrated per harness/model; equal labels are a declaration, not
proof of equal reasoning tokens, and the harness contrast includes
whatever each harness does with the label.

Why Pi + Sonnet goes direct to Anthropic and not through Radius:
Pi's shipped catalog pins `claude-sonnet-5-6` on its `anthropic`
provider, so the model id, route, and host can be declared exactly.
The Radius catalog is dynamic — fetched from the gateway and
overlaid per account after authentication — so whether it offers
Sonnet, under what id, and at what price cannot be pinned or
declared from public evidence; a round that needs that route must
first record what the account's catalog actually contains. The
direct route authenticates with an Anthropic subscription OAuth
credential (#116) — the pilot of the pair proved that route, so the
pair is declared `subscription`, not prepaid: a flat subscription
pays, its recorded `anthropic/` cost is nominal like the Claude
Code pair's, and the prepaid spend guard does not charge it. The
credential still needs its own vault entry (below), because Pi
reads it from `ANTHROPIC_API_KEY` inside its container while Claude
Code reads `CLAUDE_CODE_OAUTH_TOKEN`; the Radius key substitutes
for neither.

`--agent <pair-key>` (repeatable) selects a subset of the pairs; it
does not add pairs. A bare harness name works only when it names one
pair (`--agent claude-code`); `--agent pi` is refused as ambiguous
now that several pairs run Pi. What is compared is the whole bundle —
harness + model + pinned versions + route + effort — not a model in
isolation. Changing a pair today means editing the `AGENTS` list in
`calibrate.py` in your own fork (each entry also names the provider
host the agent container may reach, its billing, and which vault
entry feeds which environment variable). Generalizing this into
configuration is a separate decision, not yet taken; until then,
treat the pairs above as the supported setup and a fork as the
escape hatch.

### Custom-surface rows (#111/#114)

Two opt-in pairs measure a customised Pi surface against the clean
Pi + Sonnet cell, holding everything else constant — same Pi pin,
model, route, reasoning effort, and billing, with only the surface
changed:

| Pair key | Surface |
|---|---|
| `pi+claude-sonnet-5-6+custom-surface` | a frozen snapshot of the full custom surface |
| `pi+claude-sonnet-5-6+pruned-custom-surface` | the same snapshot pruned by a rule fixed before any result (an ablation of the fixed startup context tax, dominated by the skill menu) |

A snapshot is a tarball at `surface-snapshots/<label>.tgz` in the
task repository (`custom-surface` / `pruned-custom-surface`),
outside version control: `agent/` installs as the container's
`~/.pi/agent`, `agents-skills/` as `~/.agents/skills`, and a
`SURFACE.json` marker names the label. Harbor loads
`orl.surface_agent:PiSurface` from the mirrored pipeline; it
installs the pinned Pi exactly as the clean row does, then installs
the snapshot before Pi starts, refusing a tarball whose SHA-256 or
label disagrees with the row. Evidence identifies a surface attempt
by the generic label and digest in its recorded command — never by
snapshot contents, which stay private — and counting tells the
surface rows apart from the clean row's identical (agent, model)
by that label. A missing snapshot stops the round before any
spend; a snapshot changed after attempts were scored is a new row,
not a resume. Surface attempts also run with `PI_OFFLINE=1`: the
snapshot's packages are frozen inside it, and the trial's egress
allowlist (the model host only) would refuse Pi's startup version
and catalog requests anyway.

Freezing a snapshot is the owner's act, recorded in private
evidence: inventory the surface, strip credentials, sessions, trust
state, logs, and personal data, apply any adaptations needed for a
fresh container identically to the full and pruned rows (declaring
them), fix the pruning rule before seeing scores, and record the
digest. Public aggregates use the generic labels above and report
the starting context mix per row (system prompt, tool definitions,
skill-menu descriptions, instructions) measured from the first
model request, so the menu tax is a number, not a vibe.

## Bench requirements

The bench is a Linux machine you reach over SSH. It does not need to
be powerful, but it is sized by the code, not by taste:

- **SSH with key authentication.** `ORL_BENCH=user@your-docker-host`
  is the SSH target. Connections use `BatchMode=yes` (no password
  prompt — a password-only login fails), a 10 s connect timeout, and
  default host-key checking, so the bench's host key must already be
  in your `known_hosts` before the first run (connect once by hand and
  verify the fingerprint). Your local machine needs an `ssh` client;
  a local `rsync` is used when present, and without one (stock
  Windows) push/fetch stream a tarball over SSH instead (#118), so
  orchestrating from Windows needs no extra transport tooling. The
  orchestrator may be Windows while the bench stays Linux: paths
  handed to the bench use forward slashes and text crossing between
  the two is decoded as UTF-8, not the local locale.
- **Docker, usable by the SSH user** without `sudo`. No Docker
  version is pinned or tested by this repository — Harbor drives
  Docker, so a current stable Docker Engine is the assumption; the
  smoke check below prints the version so a failure report can name
  it: calibration runs
  `docker ps` as that user to check the bench is idle, and Harbor
  builds and runs the task containers as that user. (Docker group
  membership is effectively root on that machine; use a bench you
  trust, ideally dedicated.)
- **A systemd user instance**: jobs run detached via
  `systemd-run --user`, so the SSH session can drop without killing a
  run, and `/run/user/<uid>` must exist (it is the tmpfs where secrets
  briefly live, below). On a headless server this usually means
  lingering is enabled for the bench user (`loginctl enable-linger`),
  or the user manager may not be running when nobody is logged in.
- **`rsync`, `bash`, `flock`, and `uv`/`uvx` on the bench.** The
  repository is mirrored with `rsync`; Harbor itself is fetched with
  `uvx --from harbor==0.32.0` on first use, so the bench needs
  outbound network to PyPI (or a warm `uv` cache).
- **Writable fixed paths.** The mirror target and job folders live
  under `/srv/projects/agent-replay-evals`, and the lock file is
  `/srv/bench.lock`. These paths are currently hardcoded in
  `bench.py`; the SSH user must be able to create/write them
  (pre-create them owned by that user if `/srv` is root-owned).
  Pre-create the `jobs/` subfolder too: on a fresh bench, calibration
  lists it before anything has created it and fails if it is absent
  (running `validate` first also creates it).
- **Memory and CPU.** Scaffolded tasks request 4 CPUs and 5 GB per
  container. Calibration runs one attempt at a time; validation runs
  `--parallel` checks at once (default 2), so budget at least
  `parallel × 5 GB` for containers plus the host and Docker overhead,
  and keep `parallel × 4` near the bench's core count (see "Sizing
  `--parallel`" above). If you set
  `ORL_PVE=user@hypervisor` (optional), calibration additionally
  refuses to start unless that host reports at least 13 GiB of
  `MemAvailable` in `/proc/meminfo` — a guard for a bench that is a
  container or VM on a shared host. Unset, the check is skipped.
- **Disk.** Task images (base image + target clone at the parent
  commit + installed dependencies), the prewarm tags over the same
  layers, the Harbor fetch, and job output accumulate on the bench.
  No per-task GB figure is measured in the published reports; leave
  tens of GB free, watch `docker system df`, and prune between
  batches (see the pre-warm section) rather than discovering the
  limit mid-round.
- **Outbound network from the bench** for: pulling base images,
  cloning the target repository and installing dependencies during
  image builds (the environment build has network; the attempt and
  verifier containers do not), fetching Harbor from PyPI, and the two
  model-provider hosts the agents are allowlisted for
  (`api.anthropic.com`, `radius.pi.dev`).
- **An idle bench for calibration.** Any running container — yours or
  someone else's — makes calibration stop with `the bench is busy`
  rather than share the machine and skew timings. Validation takes a
  shared lock instead: validation jobs can share the bench with each
  other but not with a calibration attempt.

Smoke-check a bench before the first real run:

```bash
export ORL_BENCH=user@your-docker-host
ssh -o BatchMode=yes "$ORL_BENCH" \
  'docker --version && docker ps && rsync --version | head -1 && uvx --version && \
   systemd-run --user --quiet --collect true && \
   mkdir -p /srv/projects/agent-replay-evals/jobs && \
   test -w /srv/projects/agent-replay-evals/jobs && df -h /srv && free -g'
```

Every command there corresponds to something the pipeline actually
runs; if one fails, fix that before blaming a task.

## The vault and credentials

Agent credentials never live in the repository. They live in a local
**vault**: a directory outside the repo (default `~/.orl-vault`,
override with `ORL_VAULT`) containing a Python module `secrets.py`
that provides two functions:

- `get_raw(name) -> str` — return the stored value for `name`;
  calibration calls this locally for each credential an attempt needs,
  and stops with `<name> is not in the vault` if it comes back empty;
- `put(name, value)` — store a value; `orl save-token` relies on it
  reading the value back and failing if it differs.

That interface is the whole contract: back it with whatever secret
store you already trust. A minimal plaintext implementation is a few
lines (JSON file, mode `0600`, outside any repository) — convenient,
but it is plaintext at rest, so prefer an encrypted store behind the
same two functions if the machine is shared:

```python
# ~/.orl-vault/secrets.py  (example only — keep outside the repo)
import json, os, tempfile
from pathlib import Path

STORE = Path(__file__).with_name("secrets.json")

def _load():
    return json.loads(STORE.read_text()) if STORE.exists() else {}

def get_raw(name):
    return _load().get(name, "")

def put(name, value):
    data = _load(); data[name] = value
    # Write a 0600 temp file in the same directory, then replace
    # atomically: the store is never briefly world-readable, and an
    # interrupted write cannot corrupt the previous contents.
    fd, tmp = tempfile.mkstemp(dir=STORE.parent, prefix=".secrets-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data))
        os.replace(tmp, STORE)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    if get_raw(name) != value:
        raise RuntimeError(f"vault read-back mismatch for {name}")
```

The three entries the fixed pairs expect (names overridable with
`ORL_CLAUDE_VAULT_NAME` / `ORL_RADIUS_VAULT_NAME` /
`ORL_ANTHROPIC_VAULT_NAME`):

- `AGENT_REPLAY_EVALS_CLAUDE_TOKEN` — a Claude Code OAuth token from
  `claude setup-token` (subscription side). Store it with:

  ```bash
  uv run --directory pipeline orl save-token
  ```

  It prompts with hidden input (`getpass`), checks the token's shape
  before saving, and never prints it. Paste it there — never into a
  chat, a log, a shell command line, or a file in the repo.
- `AGENT_REPLAY_EVALS_RADIUS_KEY` — the Radius API key (prepaid side).
  There is no dedicated command for this one yet; store it through
  your vault's own `put`, e.g. with hidden input so it stays out of
  shell history:

  ```bash
  python3 - <<'EOF'
  import getpass, os, sys
  sys.path.insert(0, os.environ.get("ORL_VAULT", os.path.expanduser("~/.orl-vault")))
  import secrets
  secrets.put("AGENT_REPLAY_EVALS_RADIUS_KEY", getpass.getpass("Radius API key: "))
  EOF
  ```

  (Adjust the path if `ORL_VAULT` points elsewhere, and the entry name
  if you overrode it.)
- `AGENT_REPLAY_EVALS_ANTHROPIC_KEY` — the Anthropic subscription
  OAuth credential for the Pi + Sonnet pair (subscription side,
  #116). The entry name predates the piloted route and is kept so
  existing vaults keep working; rename it with
  `ORL_ANTHROPIC_VAULT_NAME` if you prefer. Same `put` pattern as
  the Radius key. This is the one credential the third pair adds:
  without it, that pair's attempts stop with
  `AGENT_REPLAY_EVALS_ANTHROPIC_KEY is not in the vault` before any
  attempt, and a pilot of the pair cannot start. It is not an API
  key and charges nothing per token; what it consumes is
  subscription quota, shared with the Claude Code pair. Do not put
  an Anthropic API key in this entry: the pair is declared
  subscription-billed, so per-token charges from an API key would
  be recorded as nominal and the prepaid guard would not see them.
  A fork that wants API-key billing must flip the pair's `billing`
  back to `prepaid` in `calibrate.py` with it.

**How secrets travel.** Calibration reads the value from the vault on
your machine and passes it to the bench over the SSH session's stdin —
never in argv, so it appears in no process list. On the bench it lands
in a `0600` file on tmpfs (`/run/user/<uid>/<job>.env`), is sourced
into the job's environment, and the file is deleted before the job
command runs; the credential file itself is never written to bench
disk. One honest caveat: if an agent prints its own environment, that
output lands in the job's `output.log` on bench disk and stays there
until the job is collected and discarded (longer if collection is
interrupted) — another reason the bench should be a machine you
trust. On the way back, the fetched copy is redacted (the exact
secret values, plus secret-shaped patterns) before anything is saved
locally, and the evidence saver refuses to save output that still
looks like it holds a secret.

## Watching a round: the status panel

`orl status` renders the saved evidence as one page: per task, the
nop/oracle/alternative gates, attacks blocked, calibration passes and
band, run counts, median trial time, phase-segment medians and
recorded cost. Labels say what the agent's task actually is, not the
internal mechanism: a **Running now** section leads each trial
executing at this moment with what is being attempted about the
task's problem ("Agent trying to fix: …", "Cheat attempt on …: trying
to fool the verifier — it must be rejected", "Correct fix being
checked on … — it must pass"), with task, variant, agent-vs-verifier
phase and elapsed time subordinate —
detected from Harbor's trial containers via the Docker CLI on the
same machine, enriched by the bench's job units; without Docker it
degrades to an honest "unavailable" and shows evidence only
(`--no-live` skips the probe). The page updates itself every 12
seconds from `/status.json`, in place, with an "updated Xs ago"
indicator. Each portion updates in isolation — a section re-renders
only when its content changed, panels the user opened stay open
(content updates in place), and scroll position is preserved; the
refresh never closes what the user opened. Cost is labeled as what it is: a historical total across
all recorded evidence, split into prepaid charged vs nominal
subscription-paid, with the last 24h shown separately — not the
current round's spend. The same plain language runs through the
whole first screen — proven fair tests, leaving it broken fails,
cheats caught, sometimes fixed — with specific detail on expand.
Anonymized mode shows neither title nor problem, only the generic
intent ("Correct fix being checked on this task — it must pass"). The code is public, the data is local:
serving binds only private addresses, so the local panel is detailed
by default — real task names, and with `--tasks DIR` the real title,
symptom/expected sections, what the verifier checks (suite files and
test names), how each attack tries to cheat, and where the task came
from, on expand. The original commit is visible on the card face as
one discreet line — "mined from <short hash> · <date> · PR #N",
linked when the recorded repo host has a known commit route
(GitHub/GitLab/Bitbucket), commit title on hover —
and the expanded detail spells it out: "Mined from a real fix:
<commit title> (<short hash>, <date>) · PR #N — the agent starts
from the commit before it". The first screen is deliberately calm:
verdict and four numbers, what is running now, then the task cards;
band/timing charts and recent attempts sit behind "Numbers in
detail". (Layout principles adapted from public design references:
ui-ux-pro-max-skill, cuellarfr/design-skills, Vercel's web design
guidelines and emilkowalski/skills — principles only, no code.)
It is read at runtime from local `task.toml` metadata
(`repo`/`commit`/`parent`/`pull_request`, plus optional
`commit_subject`/`commit_date`, which `orl scaffold` records for new
tasks); older tasks without title/date show the commit hash alone.
No network lookup happens per request, and `--anonymize` hides the
origin together with title and problem. The reader here is the owner
on their own screen, not the evaluated model — provenance is what
makes the rest of the card legible.
Solutions and verifier code are never read or served, and no private
data is embedded in the public code or fixtures: whoever clones sees
their own tasks from their own evidence. `--anonymize` hides names
and detail for sharing; an exported `--html` file is anonymized
unless `--named`. `--descriptions FILE` optionally overrides titles
with owner-declared wording. — never an instruction,
solution, verifier, trajectory or trial file — and task names are
anonymized (`Task A`, `Task B`, …) unless `--named` is given
explicitly for local use.

```bash
# Static page, e.g. to open or share as an aggregate:
uv run --directory pipeline orl status --html status.html

# Live panel on a private port, re-reading evidence per request, so it
# tracks a validation/calibration round in progress:
uv run --directory pipeline orl status --serve --host 100.x.y.z --port 8765 --tasks tasks
# then open http://100.x.y.z:8765/ from a device on the same private
# network; /status.json carries the same aggregates as JSON.
```

The panel has no authentication of its own, so it refuses wildcard
and public binds: `--host` must be loopback, an RFC1918 address, or a
tailnet CGNAT address (`100.64.0.0/10`, e.g. the bench's Tailscale
IP). The private network is the access boundary. On the bench it can
run as a detached user service next to validation — it only reads
`run.json` records, one directory scan per page load:

```bash
systemd-run --user --unit=orl-status --working-directory="$PWD" \
  uv run --directory pipeline orl status --serve --host <tailnet-ip> --port 8765
```

Preparation that happens off the bench — freezing a snapshot,
building a variant, preparing a pilot, syncing evidence, publishing
aggregates — leaves no trial container and no finished run, so the
panel cannot see it on its own. Orchestration declares it instead:

```bash
uv run --directory pipeline orl phase "preparing: freezing the snapshot"
uv run --directory pipeline orl phase --heartbeat   # still on it
uv run --directory pipeline orl phase --clear       # done
```

`orl phase` writes one small marker, `phase.json`, at the root of
the evidence directory (plain-language label, start, heartbeat,
expiry — 30 minutes without a heartbeat by default,
`--ttl-minutes` to change; `--evidence DIR` when the panel serves a
synced copy, write the marker there or sync it with the evidence).
The panel then shows the declared phase with elapsed time in place
of `idle`, in **Running now** and in `/status.json`. A marker past
its expiry never fakes work: the panel falls back to the derived
state and says the last declared phase expired. `--anonymize` hides
the label. Keep labels free of secrets and private detail — the
marker is plain text next to the evidence.

Harbor ships its own viewer (`harbor view <jobs-dir>`, default
`127.0.0.1:8080`–`8089`), which is excellent for inspecting one
trial's trajectory and files locally. It is not a substitute here: it
browses raw trial files and carries write endpoints (new run,
summarize, delete), so do not leave it bound to a network interface
on a bench holding private tasks.

## Time and cost of a first run

Published aggregates live in [`COSTS.md`](COSTS.md); the short version
for planning a first round:

- **Validation** is machine time only — no quota. The full container
  battery's wall time is **not measured** in the published reports.
  What is measured: environment setup is the ecosystem's install time
  (seconds to ~1 minute cold, by stack) and individual gates are
  seconds on small repositories, minutes on cold compiled stacks.
  Without prewarm, the first check of the first task pays the image
  builds (≈5.5 min per task cold, measured in batch-2 validation);
  with `orl prewarm` first, that setup is reported separately and the
  battery starts warm. Reruns are far faster either way. A validation
  that seems hung is usually a cold build, not a deadlock — the
  scaffolded build timeout is 1,800 s.
- **Calibration** is 9 scored attempts per task (3 pairs × 3; 6 with
  a two-pair subset), plus
  infra retries, run sequentially. Observed wall time per attempt is
  **not measured** in public sources. The hard ceiling from the
  scaffolded timeouts is 30 min for the agent plus 25 min for the
  verifier per attempt (55 min worst case, excluding builds) — a
  scheduling bound, not an expectation; normal attempts end far
  sooner. Cold image builds are setup on top of that: with
  `--prewarm` they are paid and reported before the first attempt
  (≈33 min of build/warmup for six cold tasks, less wall time at
  `--prewarm-parallel 2` if the bench is not saturated); without it
  they land inside the first attempt of each task.
- **Dollars per attempt** are measured for the Radius pair in
  [`COSTS.md`](COSTS.md); the Pi + Sonnet pair's pilot recorded a
  nominal US$0.31 for its single attempt — nominal, because a flat
  subscription pays (#116), so the figure prices quota consumption
  only by analogy and is never charged against the guard. What
  exists is the spend guard over the prepaid pair: before starting
  a prepaid run (Pi + DeepSeek through Radius, the one prepaid
  pair), if recorded prepaid spend in the evidence **plus the
  largest previous prepaid charge** (the next attempt's charge is
  unknown, so the bound is conservative) would cross **US$5**,
  calibration stops instead of starting. Read that precisely: US$5
  is a *stopping threshold*, not a cap — a run already started can
  take the total past it; it is cumulative over all recorded
  evidence, not per task or per batch; it assumes one calibrator
  process at a time; a prepaid run with no recorded cost stops the
  round rather than being treated as free; and neither subscription
  pair (Claude Code + Sonnet, Pi + Sonnet) is charged against it at
  all — their cost is subscription quota and time. The limit is
  `LIMIT_USD` in `calibrate.py` if your budget differs.
- Human time still dominates: authoring plus calibration was on the
  order of an hour per task end to end in the first batch
  ([`COSTS.md`](COSTS.md)).

## Troubleshooting the first stumbles

| Symptom | Likely cause | Where to look / fix |
|---|---|---|
| `the bench is busy: <containers>` | Calibration found containers already running on the bench | `ssh "$ORL_BENCH" docker ps`; wait for them or stop them — calibration will not share the bench |
| SSH fails instantly / `Permission denied` / host-key error | No key auth (BatchMode forbids password prompts), or the host key is not yet trusted | Connect once by hand, verify the fingerprint, install your public key; re-run the smoke check above |
| `docker ps` permission denied on the bench | SSH user cannot use Docker | Add the user to the `docker` group (root-equivalent — dedicated bench) or fix socket permissions |
| Image build fails at the fetch/clone step | Base image has no `git` (e.g. `-slim` images), or the bench cannot reach the target repo / registry | Pick a base image containing git (see QUICKSTART §1), check bench egress |
| `<name> is not in the vault` | Vault directory/module missing, or the entry name differs | Check `ORL_VAULT`, that `secrets.py` provides `get_raw`/`put`, and the entry names above (or your `ORL_*_VAULT_NAME` overrides); re-run `orl save-token` for the Claude token |
| Round stops after infra failures, or attempts repeat | The model never answered / provider outage / sandbox never came up — classified infra, retried, then stopped after >2 in one invocation | The stop message names the last failure; check provider status and bench egress to `api.anthropic.com` / `radius.pi.dev`, then rerun the same command — it resumes |
| `the host has too little memory available` | `ORL_PVE` is set and the hypervisor reports < 13 GiB `MemAvailable` | Free host memory, or unset `ORL_PVE` if the bench is not a container/VM on a shared host |
| `prewarm failed, no attempt started` | An image does not build (or a task folder/Dockerfile is missing); calibration stopped before reading credentials or spending quota | The message carries the build log's tail; fix the Dockerfile/context, rerun — unchanged images are `cached` no-ops, only the fixed one rebuilds |
| A job seems stuck | Cold image build, or a validation job waiting on the bench lock behind a calibration attempt | On the bench: `systemctl --user status <job>` and `tail /srv/projects/agent-replay-evals/jobs/<job>/output.log`; locally the error message includes the last 3,000 characters of `output.log` when a job leaves no trial |
| Rewards look wrong but nothing errored | The task, not the setup | `evidence/<task>/validate-<check>/…/output` holds each trial, including the verifier's `grade.json` problems list; `nop` failing means the fixed tests did not fail exactly as listed in `tests/expected.json` |

Job folders on the bench (`jobs/<job>/`, with `output.log`) are
removed after their results are collected; the durable record is the
evidence tree in your task repository. Keep that tree private, like
the tasks themselves.
