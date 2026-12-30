# First-batch results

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

The calibration target was a discriminating band: neither 0% nor 100% pass
rate, so a task can actually separate a good agent setup from a very good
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
