# Calibration parallelism: evaluation and decision

Calibration runs one attempt at a time on an idle bench today. This page
records the evaluation of parallelizing it (issue #84) and the decision
that came out of it:

> **Decision: do not implement calibration parallelism yet.** The only
> overlap that is safe on paper — one attempt's agent phase beside
> another attempt's verifier phase — cannot be scheduled with the
> current Harbor job model, and the overlap that can be scheduled
> (whole trials side by side) puts two verifier phases, or an agent
> phase and a verifier phase, in uncontrolled contention on a bench
> that cannot honestly hold two attempts plus its neighbours. The
> sequential default stays. Parallelism becomes implementable after
> the pilot measurement described at the end, on the reference bench,
> shows bounded distortion — not before.

Nothing here is a new measurement. The numbers are the ones already
published for validation throughput and the reference bench shape;
where a number would have to come from a pilot that has not run, this
page says so instead of estimating it into existence.

> **Correction (2026-12-31).** Host-side measurements supersede parts
> of the bench description below: the reference bench is a container,
> not a VM; there is no CPU steal; CPU queueing is minimal (under
> 4 cores 99% of 40 h, peak 5.9/12); and the load averages quoted
> here (≈42, ≈109) are whole-host load, not bench load. Heavy trial
> containers spend much of their life not using CPU (solo mean
> ≈0.86 cores), so what trials wait on is an open measurement
> question (issue #107), and solo-vs-parallel timing comparisons may
> be contaminated by concurrent CI. The decision above is unchanged —
> sequential calibration, validation at parallel 3, no bench resource
> increase — but it now rests on the scheduling argument and the
> unmeasured distortion, not on claimed host CPU contention.

## The five questions

### 1. What can overlap?

An attempt is one Harbor job with two phases inside it: the agent
works in its container (mostly waiting on a remote model, with bursts
of local tool execution), then the verifier grades the submission in a
separate no-network container (CPU-heavy local test execution). The
pipeline starts the job and collects it; it has no hook between the
phases.

That shapes every candidate overlap:

- **Agent phase of one attempt × verifier phase of another** is the
  natural overlap — remote waiting beside local CPU work. It is also
  the one the current job model cannot schedule: phases are internal
  to a Harbor trial, so from outside you can only start whole trials
  and let their phases land where they land. Two trials started
  together drift; sooner or later both are in verifier phase, or an
  agent's local tool burst lands inside the other attempt's verifier
  run. The safe overlap exists only as an average, never as a
  guarantee.
- **Verifier × verifier** is what validation already does, measured:
  sequential ≈ 8 runs/hour, `--parallel 2` ≈ 12/hour, `--parallel 3`
  with runner workers capped at container CPUs ≈ 27/hour at load
  ≈ 42, and uncapped workers ≈ 18/hour at load ≈ 109 — faster than
  sequential, but flake-prone and slower than the capped setting:
  most of the extra concurrency bought contention. Validation can afford this because a gate is pass/fail
  against a known answer and its wall time is not a reported
  measurement of an agent. Calibration's verifier time *is* reported
  per attempt, and a timing-sensitive test has already flaked once
  under contention during validation — in calibration, that flake
  moves a task across the band edge and is indistinguishable from an
  agent failure.
- **Agent × agent** (different agents, same or different tasks) looks
  cheap because both mostly wait on remote models. But "mostly" is
  doing the work: each agent container also runs local tools, builds,
  and test suites of its own choosing, uncapped. Two agents' local
  bursts colliding distort both attempts' wall times, and neither
  attempt's record would show why.
- **Same agent, different tasks** has the same problem plus a
  reporting one: per-agent aggregates would mix contended and
  uncontended attempts.

### 2. What must stay exclusive?

Anything whose timing is reported per attempt must not be distorted by
a neighbour, or the distortion must be measured and bounded. Per
attempt, calibration reports wall time and cost:

- **Cost** (prepaid agent) is billed by the provider per run and is
  unaffected by local contention. Parallelism does not contaminate
  it — except through the stopping guard, below.
- **Wall time** is entirely local and entirely contaminable. Agent
  phase time, verifier phase time, and their sum are only comparable
  to sequential rounds if nothing else was competing for the bench.
- **Reward** is contaminable at the margin: a verifier under CPU
  contention runs timing-sensitive tests slower, and an agent under
  contention burns its timeout budget on local work. Both failure
  modes look like agent behaviour in the evidence.

So the exclusive set is: the verifier phase of any scored attempt,
and the local-execution parts of its agent phase — which, without a
phase hook, means the whole trial.

### 3. Resource budget

Reference bench: a container with 12 vCPU and 12 GB RAM on a
shared host whose other load is not ours to spend. Attempt containers are 4 CPU / 5 GB.

| Concurrency | CPU claim | RAM claim | Headroom |
| --- | ---: | ---: | --- |
| 1 (today) | 4 / 12 | 5 / 12 GB | 8 vCPU, 7 GB for host, Docker, neighbours |
| 2 | 8 / 12 | 10 / 12 GB | 4 vCPU, 2 GB — host and Docker alone can eat this |
| 3 | 12 / 12 | 15 / 12 GB | RAM overcommitted before neighbours |

Two concurrent attempts fit on paper and leave almost nothing: the
runner-worker cap that made validation parallelism work (workers =
container CPUs) means two verifier phases legitimately want 8 cores,
and the remaining 4 cover the host, Docker, the second agent's local
bursts, and any neighbour. Validation's `--parallel 3` ≈ 27 runs/hour
was measured on gates whose containers are the same shape — it worked
because validation tolerates that regime (whole-host load ≈ 42);
calibration timing
does not. Three concurrent attempts claim more RAM than the bench
has and are out regardless.

Honest concurrency on this bench, for scored attempts, is therefore
**1**, with 2 as the candidate a pilot would have to vindicate.

### 4. When parallelism invalidates comparison

If a parallel mode is ever offered, its numbers split into two
classes, and reports must not mix them:

- **Comparable to sequential rounds:** provider-billed cost per
  attempt. Band classification and pass/fail counts are comparable
  only to the extent contention did not flip an outcome — a verifier
  flake under load records reward 0 with no exception, which
  classification counts as an agent `fail`, not `infra`, so a
  contended round's band is a claim with an unmeasured error term
  until the pilot bounds it.
- **Not comparable:** per-attempt and mean wall time, agent-phase and
  verifier-phase durations, and any leaderboard column derived from
  them. A parallel round's timing column must be marked as such or
  left unmeasured, the same way early-stopped rounds mark truncated
  pass@1 (see the calibration guards in
  [`METHODOLOGY.md`](METHODOLOGY.md)).

Evidence from a parallel round would have to record the concurrency
and what else was running, so a later reader can tell contended
attempts from clean ones. Without that record, parallel evidence
silently poisons sequential comparisons.

### 5. Guard, lock, and resume semantics under concurrency

Today's code assumes one attempt at a time in four places; each would
need a stated behaviour before concurrency is safe:

- **Exclusive bench lock.** Attempts hold the bench alone
  (`measure` mode) and calibration refuses to start if any container
  is running. A parallel mode replaces "idle bench" with "bench
  running only this round's attempts" — a weaker claim that must
  still exclude validation jobs and neighbours' containers it cannot
  see.
- **US$5 prepaid stopping guard.** The guard is a stopping threshold,
  not a cap: before each prepaid attempt it checks
  `spent + max(recorded costs) > limit` and refuses to start. With
  two prepaid attempts in flight, both pass the check against the
  same recorded spend, so the overshoot bound grows by one whole
  attempt's cost beyond today's. In terms of the largest previously
  recorded cost the guard reasons with, the exposure grows from
  roughly `limit + max(cost)` to `limit + 2 × max(cost)` at
  concurrency 2 (in general `limit + concurrency × max(cost)`) —
  and even that is not a hard bound, because a single attempt can
  charge more than any previously recorded run; the guard has never
  capped an attempt's actual charge.
  Fixing this means reserving an estimated cost per in-flight prepaid
  attempt against the guard — doable, but it is new guard semantics,
  not a flag flip.
- **Infra retry counting.** More than 2 infra failures for one
  task/agent pair stops the round. Under contention, infra failures
  (environment start timeouts, verifier flakes) become more likely
  and correlated; counting them per pair as today could stop a round
  for what is really a scheduling problem, or retry into the same
  contention.
- **Resume and digest counting.** Attempts are counted from saved
  evidence for the task digest; a cut round adopts jobs left on the
  bench. Concurrent attempts multiply the adoption cases (two jobs
  left, one collected), and two writers appending evidence need the
  counting to stay exact — the local round lock already serializes
  invocations, but in-round concurrency would need its own care.

The required behaviour, stated now so an implementation cannot
improvise it later: infra failures under concurrency still never
count as scored attempts, but the per-pair stop threshold must be
re-derived for correlated failures rather than reused; resume must
adopt or discard every job the round left on the bench exactly once,
with evidence counting serialized through the round lock; and a
second orchestration host sharing the bench or evidence tree is out
of scope — one invocation per bench remains the rule, parallel or
not.

None of these is insoluble. All of them are semantics that must be
designed and tested, which is only worth doing once the pilot shows
the prize is real.

## What the prize would be, honestly

A 36-attempt round at the optimized sequential pace is an estimated
5.5–6 hours. Perfect 2-way overlap would halve that; validation's
measured `--parallel 2` gain was ≈ 8 → 12 runs/hour (1.5×, not 2×),
and that was verifier-only work with no agent phase and no timing
comparability to protect. Validation's 1.5× does not bound calibration's gain — calibration
also waits on remote models, and those waits overlap more cheaply
than verifier CPU work, so the true gain could be larger; it is
simply unmeasured, and this page does not guess it. What is known is
the price: non-comparable timings, a weaker guard bound, and flake
risk at the band edge. Adaptive stopping and pre-warming attack the
same wall time first — pre-warming without touching measurement at
all, adaptive stopping with a documented, bounded statistical cost
(see the guards in [`METHODOLOGY.md`](METHODOLOGY.md)) rather than
an unmeasured contention term.

## The pilot that would change this decision

Before any parallel mode is offered for scored rounds, measure
distortion on the reference bench with throwaway pilot attempts,
which spend no scored evidence. Note the pilot itself needs a small
concurrent runner: today's calibration path is sequential, refuses a
busy bench, and holds the bench exclusively, so `--phase pilot`
alone cannot produce concurrency-2 attempts. Building that pilot
harness (pilot-only, never scored) is the first implementation step,
and it is also where per-phase timing fields have to exist — today
evidence records whole-trial start/finish only, so phase durations
must come from Harbor's trial records or new instrumentation before
distortion can be measured at all:

1. Pick one task and one agent; run several pilot attempts
   sequentially on an idle bench. Record agent-phase duration,
   verifier-phase duration, reward, and bench load.
2. Run the same pilot attempts at concurrency 2 (whole trials side
   by side, runner workers capped at container CPUs), same records,
   plus what the neighbouring trial was doing.
3. Compare distributions, not single runs: median and spread of
   phase durations, any reward flips, any infra failures that
   sequential runs did not produce.
4. Pre-register the acceptance bar before running — for example:
   median verifier-phase distortion under 5%, no reward flips, no
   new infra failures — and publish the result either way.

If the pilot clears its bar, implement the smallest safe step:
opt-in concurrency capped at 2, default sequential, guard reserving
in-flight prepaid cost, evidence recording concurrency, reports
marking parallel timings non-comparable. If it does not clear the
bar, this page is the record of why calibration stays sequential, and
the question reopens only when the bench shape or Harbor's phase
hooks change.
