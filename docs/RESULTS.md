# Batch results

Aggregate calibration findings from the first batch of replay-eval tasks,
mined from the commit history of [Orca](https://github.com/stablyai/orca)
(the first case study for this pipeline).

This report is deliberately aggregate-only. The tasks, their instructions,
solutions, verifiers, and per-task results stay in a private repository:
published, they would stop measuring anything. What can be shared without
burning the evaluation is what the batch taught us about the method.

## What was run

- **6 tasks**, each replaying a real historical change: the agent starts
  from the parent commit of the original fix, receives a symptom-style
  instruction, and is graded by hidden tests derived from that change.
- Every task passed the validation battery before any agent was measured:
  doing nothing scores 0, the original solution scores 1, a second correct
  solution written a different way scores 1, and a set of plausible-but-wrong
  "alternative" patches and shortcut attacks are all rejected.
- Calibration ran a small number of attempts per agent setup on each task,
  in offline Docker environments, graded automatically by the hidden
  verifier.

## What we found

### Most tasks were too easy

The calibration target was a discriminating band: neither 0% nor 100%
pooled pass rate across both agent setups (per-agent counts reported
alongside; the full definition, thresholds, and early-stopping risk
are the [calibration guards](METHODOLOGY.md#calibration-guards)), so
a task can actually separate a good agent setup from a very good
one. **Only 1 of the 6 tasks landed in that band.** The other five were
solved consistently by the frontier agent setups tested.

That is a selection problem, not a wording problem. Making instructions
vaguer does not create difficulty; it mostly hides requirements the tests
check for, which makes the task unfair rather than hard. Difficulty has to
come from choosing harder candidate commits in the first place.

### Few attempts means signal, not ranking

With only a handful of attempts per agent per task, these numbers cannot
rank models or harnesses, and we do not present them as if they could.
What a batch this size *can* do is prove the method end to end — mining,
scaffolding, validation, calibration, grading — and surface qualitative
failure modes worth investigating.

### Easy tasks are not wasted

A task every strong setup passes still earns its keep as a smoke and
regression test: re-run the suite after changing model, system prompt,
tools, or repository instructions, and a pass-rate drop on a previously
green task flags a real regression in your agent setup. The first batch
is better understood as one discriminating task plus five regression
tasks than as a benchmark.

### Failure analysis was the highest-value output

The most useful findings came from reading *how* attempts failed, not
from the pass rates. A recurring pattern: an agent tests a situation
similar to the one requested, the test passes, and the final message
claims the hard case was handled — asserting a case that was never
actually tested. That kind of finding feeds directly into better
instructions, tooling, and review habits, and it is invisible to a
pass/fail number alone.

### The pipeline is the scalable asset

Six tasks are far too few to train on, and training on them would burn
them as evaluation. The durable asset is the pipeline that generates
validated tasks from history: mining candidates, scoring them, scaffolding,
running the anti-cheat validation battery, calibrating, and reporting.
If a larger task set is ever needed — for a sharper benchmark or as an RL
reward signal — it comes from running that pipeline over more history,
not from hand-writing tasks.

## What the next batch needs

- **Harder candidate selection.** Prefer commits where the obvious fix
  looks right but is subtly wrong, where reproduction is non-trivial, and
  where the symptom undersells the underlying cause.
- **More attempts per task** before drawing any comparative conclusion
  between agent setups.
- **Keep the aggregate-only reporting rule.** Results are published in
  aggregate; tasks, solutions, and verifiers stay private so the
  evaluation keeps measuring what it claims to measure.

## Honest summary

The first batch proves the method and the pipeline end to end, yields one
genuinely discriminating task and five useful regression tasks, and
produced failure-analysis findings that changed how we review agent work.
It does not rank frontier models, and five-sixths of it is too easy for
that purpose. The next batch lives or dies on candidate selection.

## Second batch: built and locally gated, not yet calibrated

*Status as of 2026-12-30; this section is the dated home for
second-batch progress (the README links here instead of carrying a
status paragraph that goes stale).*

The follow-up to the first batch's lesson — difficulty from commit
selection — is built. This is a progress report, not a calibration
result: no agent has been measured on the second batch yet, so the
success criterion (materially more than 1 of 6 tasks in the
neither-0%-nor-100% pooled band, as defined by the
[calibration guards](METHODOLOGY.md#calibration-guards) — including
that an early-stopped round can only undercount the band, never
inflate it) is still unmeasured. Aggregate numbers only,
as before; the tasks stay private.

### Selection funnel

- Newest 3,000 commits of the case-study repository mined with the
  pipeline's candidate filter: **384 candidates**.
- Harder filter on top (fix commits, 2–5 source files, 40–500 changed
  source lines, at least 40 changed test lines): **74 candidates**.
- Hand triage for the first batch's signal — a case named in the
  instruction, hard to reproduce, where the obvious solution looks
  right — across state machines and races, identity/epoch aliasing,
  fail-safe deletion, filesystem identity, and safety refusals where
  the obvious fix is wrong in one direction: **6 tasks**.

### Harder profile than batch 1

- Oracle patch size: 158–383 lines, against 39–209 in batch 1.
- Source files per task: 3–5 (mean 4.3).
- Hidden suites: 117 expected tests in total, 28 of which fail on the
  parent commit — the discriminating core each task is graded on,
  surrounded by pre-existing tests that guard the behaviour that must
  not change.

### Validation gates (local, no container)

No Docker was available on the authoring machine, so the hidden suites
were run directly on sparse parent checkouts instead of in the Harbor
container. In aggregate:

- Doing nothing fails exactly the 28 discriminating tests: 6 of 6.
- The original solution passes every expected test: 6 of 6.
- An alternative solution passes every expected test: 6 of 6. This
  alternative is weaker than batch 1's — the oracle behaviour with
  internal names restructured, not a from-scratch second solution — so
  it proves only that the verifier does not demand the oracle patch
  byte for byte.
- 16 of 16 task-specific shortcut attacks are blocked (15 by the
  suites, 1 by a structure check the suites cannot see). The generic
  attacks rely on the grader's sources-only intake as in batch 1 and
  were not re-run in a container.
- Three suite tests are excluded from the expected lists because they
  could not be verified in the local environment (root user, older
  Git, no container); they are to be re-checked during container
  validation. There are no behavioural probes yet, also weaker than
  batch 1.

Machine time, in aggregate: about 6 minutes to mine and score, about
3.5 minutes to install dependencies once, and about 20 minutes of suite
runs across all gates. The whole build, mining to merged private
batch, took about 50 minutes of wall time.

### What is pending, and the decision it needs

Two steps remain before any discrimination claim can be made:

1. Container validation on the Docker bench (the full battery:
   do-nothing and oracle repeated, alternative, lint, generic and
   task-specific attacks), including re-checking the three excluded
   tests and adding behavioural probes.
2. Calibration with more than one agent setup, which spends prepaid
   model quota and runs on the same bench over SSH. The spend guard
   covers only the prepaid-quota agent: it stops starting its runs
   when recorded spend plus the largest previous run would cross
   US$5, but a run already started can take the total past that, and
   the subscription agent is not subject to the guard. US$5 is a
   stopping threshold, not a hard cap.

Both were deliberately not run without the owner's explicit go-ahead
for the quota spend and the bench use. Until calibration runs, the
honest statement is: a materially harder-looking batch exists and
passes its local gates; whether it lands more tasks in the
discriminating band is unknown. What these steps cost in minutes and
dollars, in aggregate, is budgeted in [`COSTS.md`](COSTS.md).
