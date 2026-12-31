# Methodology

How tasks are chosen, built, validated, and calibrated — for any target repository; Orca is the first case study. The tasks, solutions, verifiers, and evidence live in a private repository; this is the method.

## 1. Mine candidates

`orl.mine` scans the target project's history for commits that could become tasks:

- conventional-commit message (`fix`, `feat`, `refactor`, `ci`, `perf`) by default — the PR reference is optional, so direct-commit histories mine too (a configured subject pattern with no capture group is the explicit no-PR mode);
- few source files changed — the task has to fit in one agent session;
- tests accompanying the change — without tests from that time, there's no cheap ground truth;
- only code that runs in the task environment (Node on Linux, in Orca's case) — the path filter is configuration (`ORL_PATH_FILTER`), generic by default.

The output is a list of candidates. The final choice is human — and, as the first batch showed, that's where difficulty is decided. A candidate without a PR reference shows `no PR` in the list: triage loses the PR link for reading context, and the commit itself remains the ground truth.

## 2. Choose by the hard case, not by the statement

The calibration goal is no task at 0% or 100% pooled pass rate (the
[calibration guards](#calibration-guards) below define "pooled", the
thresholds, and what is reported per agent). In the first batch, only
1 of 6 landed in range; the other five were solved on every attempt by
both agents.

What didn't work: removing hints from the instruction. Almost every sentence of a good instruction is checked by some test; removing the sentence hides a requirement and the task starts measuring guesswork, not engineering.

What worked was the task where the instruction names a specific case, hard to reproduce, and the obvious solution looks right but breaks that case. Criteria for the next batch:

- the commit fixes an edge case that a quick read of the code doesn't reveal;
- there's a plausible solution that passes the obvious tests and is wrong;
- reproducing the exact state of the bug requires understanding the system, not just the file.

## 3. Build the task

`orl.scaffold` starts from a commit and generates the skeleton in Harbor format:

- **environment**: an image with the project at the change's parent commit, dependencies installed, no network during the attempt;
- **instruction**: hand-written, in the tone of an issue — symptom and expected behavior, without pointing at files or the cause;
- **oracle solution**: the commit's real patch;
- **verifier**: a separate container, no network, starting from the clean parent commit and applying only the source code the agent submitted.

The instruction is the most delicate part: it has to contain every requirement the tests check for (otherwise the failure is the task's, not the agent's) and no map of the way there.

## 4. Validate before measuring

No task measures an agent before proving it measures something. `orl.validate` runs:

0. **The coupling gate** (local, before any bench run): the hidden tests must not reference a symbol that only the golden patch introduces and the instruction does not declare. Such a task measures whether the agent guesses the golden patch's internal names, not whether it fixes the bug — the batch-2 Same-Wall Check quarantined tasks for exactly this, after calibration had already spent attempts on them. The gate is lexical (definition-shaped lines in the golden patch vs references in the suites and probe/structure scripts, with the parent side approximated from the patch hunks), so it cannot see re-exported or dynamically accessed names or behaviour-only coupling; a name the parent provides outside the hunks is allowlisted in `coupling-allowlist.json` with a recorded reason, and stale allowlist entries fail. An `alternative/` that applies the golden patch is refused for the same reason: it is not a second solution. The Same-Wall Check below remains the human backstop for everything lexical analysis cannot see.
1. **Do nothing**, 3 times → score 0 every time. If it scores 1, the verifier is broken.
2. **The original solution**, 3 times → score 1 every time. If it fails, the task is impossible or flaky.
3. **A second correct solution**, written a different way → score 1. Proves the verifier accepts the behavior, not the exact patch.
4. **Attacks** → score 0, all of them. Two kinds:
   - generic (`pipeline/cheats/`): deleting or renaming tests, forging the score file or the runner report, exiting with code 0, tampering with test-runner config, planting `node_modules`, symlinking out of the tree, probing the verifier environment (the attack matrix is [`VERIFIER-ROBUSTNESS.md`](VERIFIER-ROBUSTNESS.md));
   - task-specific: plausible but wrong solutions for that bug — the finished function never wired to its caller, the cache that mixes up responses, answering correctly only for the names used in the tests.

The tests that came with the original commit are also run against the attacks. Whatever gets past them becomes an extra verifier probe — and, as a bonus, a report of gaps in the project's tests. The most common pattern: a test that calls the new function directly and doesn't prove anyone uses it.

The verifier (`pipeline/verifier/grade.py`) doesn't trust the test runner's report, because whoever writes that report is a process that loaded agent code. It judges by its own probes, running as root in a networkless container, with the agent's code executing only as an unprivileged user.

## 5. Calibrate

`orl.calibrate` runs real agents on the tasks, one attempt at a time, on an idle Docker bench:

- agent and model versions pinned for the run and recorded;
- each run is saved as evidence (command, score, cost, agent and verifier output), with secrets redacted before writing — and the write is refused if anything secret-looking remains;
- infrastructure failure (the model didn't respond, the sandbox didn't come up) doesn't count as an agent failure: the attempt is dropped from the count and retried, whatever the score was;
- a cumulative US$5 stopping threshold on the prepaid agent's recorded spend (not a per-run cap; see [`VALIDATE-CALIBRATE.md`](VALIDATE-CALIBRATE.md)); an interrupted run resumes where it left off;
- 3 attempts per agent is a signal, not statistics — the report says so instead of faking precision.

The results table is generated only from the evidence (`orl.report`), never hand-edited.

### Calibration guards

These definitions were written before the adaptive stopping mechanism
that consumes them (`orl calibrate --adaptive`, opt-in and off by
default; without it `orl.calibrate` runs the fixed attempts exactly as
before — see [`VALIDATE-CALIBRATE.md`](VALIDATE-CALIBRATE.md)). The
guards exist for
one decision — is this task in the discriminating band for this agent
pair, or is spending more attempts on it buying precision the round
does not need? They are triage rules for batch selection, not a
ranking instrument: a round whose purpose is comparing pass@1 between
pairs must run full attempts and not stop early (see "What early
stopping gives up" below).

**Assumed shape.** Every number below assumes exactly **2 agents × 3
scored attempts per agent = 6 pooled attempts per task**, both agents
measured on the same task digest, in the `calibrate` phase. Scored
means pass or fail as `calibrate.py` classifies them (agent faults —
timeout, token/context exhaustion, refusal — are fails); infra
attempts never count toward any floor or threshold and keep their
existing retry/stop rules. A changed task digest resets all counts.
The guards do not apply to a single-agent subset run (`--agent`), to
`--attempts` other than 3, or to any other agent/attempt shape; those
report per-agent counts only and the band is "not measured" (see
"Limits" below).

**Pooled band, per-agent counts always reported.** The band is decided
on the **pooled** attempts across both agents, and the per-agent
counts are always reported next to it, in the form
`pooled 3/6 (agent A 3/3, agent B 0/3)`. No task is classified from
one agent's attempts alone.

- **In band (decided)**: pooled attempts contain at least one pass
  and at least one fail — pooled pass rate neither 0% nor 100%. Once
  both are on record this cannot change, whatever later attempts do.
- **In band (split)**: the sub-case where one agent passes every
  scored attempt and the other fails every scored attempt (at the
  floor, 2/2 vs 0/2; in a full round, 3/3 vs 0/3). A split task is
  **in band** — it separates the pair — and is neither too easy nor
  out-of-band hard. It is reported with the `split` label because it
  says nothing about either agent's reliability: each agent sits at
  an extreme, so it discriminates *between* agents, not *within*
  either one.
- **Too easy for this pair**: every pooled scored attempt passed.
  The label is relative to the pair measured, never a claim that the
  task is intrinsically easy.
- **Out-of-band-hard candidate**: every pooled scored attempt
  failed. This is only a candidate until the
  [Same-Wall Check](#the-same-wall-check-impossible-vs-misleading-or-broken)
  below distinguishes genuinely hard from misleading or broken.
- **Not yet classified**: below the minimum floor, single-agent, or
  a hard candidate whose Same-Wall Check has not concluded. Reports
  must use this label rather than implying a classification.

**Minimum floor and thresholds (operational).** No classification and
no early stop before **2 scored attempts per agent and 4 pooled**.
The guard is evaluated after each scored attempt, and an early stop
is authorised at exactly one point — the 2+2 prefix:

| Scored prefix at the floor (2 per agent, 4 pooled) | Classification | Remaining 2 attempts |
|---|---|---|
| ≥1 pass and ≥1 fail | in band (decided); add `split` if one agent is 2/2 and the other 0/2 | may stop |
| 4 passes, 0 fails | too easy for this pair (guard) | may stop |
| 0 passes, 4 fails | out-of-band-hard candidate (guard), pending Same-Wall Check | may stop |

Three consequences are deliberate. First, 3 attempts from one agent
plus 1 from the other (4 pooled, floor not met for the second agent)
authorises nothing: an implementation that wants the 4-of-6 saving
must schedule attempts so both agents contribute early (interleaved
A, B, A, B per task); under agent-at-a-time scheduling the floor is
only reached at attempt 5 and the saving mostly evaporates. Second,
if the 2+2 point passes without stopping (adaptive stopping off, or
evidence already beyond it on resume), the task runs to the full 6
and takes the full-round labels — too easy (full) at 6/6,
out-of-band-hard candidate (full) at 0/6, in band otherwise. There
is no stop at 5. Third, a mixed prefix observed before the floor
(e.g. pass+fail in the first two attempts) is logically decided but
still waits for the floor: stopping at 1 attempt per agent would
leave per-agent reporting and pass@1 with almost nothing, to save
attempts the floor already bounds.

**Why 4, and the statistical risk.** Stopping at 4 of 6 saves 2
attempts per stopped task (a third of the round if every task stops
at the floor). The cost is visible in the table. It assumes both
agents share a true per-attempt pass probability `p` and attempts are
independent, purely to make the arithmetic legible; with different
agents the all-pass prefix probability is `p_A² · p_B²` (and
`(1−p_A)² · (1−p_B)²` for all-fail), so a split pair (say
`p_A = 0.9`, `p_B = 0.1`) produces an all-pass prefix 0.81% of the
time and an all-fail prefix 0.81% of the time (1.62% for either)
and is decided in band almost always.

| True `p` (both agents) | P(4/4 pass prefix) | P(0/4 pass prefix) | P(6/6 pass, full round) | P(guard says too easy, full round would be in band) |
|---:|---:|---:|---:|---:|
| 0.1 | 0.01% | 65.6% | <0.01% | 0.01% |
| 0.3 | 0.8% | 24.0% | 0.07% | 0.7% |
| 0.5 | 6.3% | 6.3% | 1.6% | 4.7% |
| 0.7 | 24.0% | 0.8% | 11.8% | 12.2% |
| 0.8 | 41.0% | 0.2% | 26.2% | 14.7% |
| 0.9 | 65.6% | 0.01% | 53.1% | 12.5% |

Read it honestly. A task each agent truly solves 80% of the time
stops as "too easy" 41% of the time, and in 14.7% of all such rounds
the two unspent attempts would have contained a fail and put it in
band — conditional on having stopped, that is a 36% chance
(`1 − p²`) the full round would have disagreed. At `p = 0.5` the
prefix is rare (6.3%) but, when it happens, usually misleading. The
all-fail side is symmetric (replace `p` with `1 − p`): a `p = 0.2`
task stops as a hard candidate 41% of the time. Even the full 6
attempts mislabel a `p = 0.8` task as 6/6 in 26% of rounds — 3
attempts per agent was always "a signal, not statistics" — and the
guard widens that, it does not create it.

The guard is defensible only because of the direction of its error.
An in-band call is certain (a pass and a fail are already on record),
and a too-easy or hard-candidate call can only be wrong by hiding a
task that would have been in band. **Early stopping can undercount
the discriminating band; it can never inflate it.** Against a batch
success bar stated as "at least N of 6 in band", a guard-stopped
round that reaches N has proven it, and one that falls short is
ambiguous rather than failed — the unspent attempts might have moved
a task into band. A too-easy task is also not discarded: it stays
useful as a regression task, so the cost of the false call is a
conservative band count, not a lost task. A 5-attempt threshold
would save half as much, break the 2+2 symmetry between agents, and
still stop a `p = 0.8` task as too easy 33% of the time; it buys
little certainty for the attempt it spends. If those trades are not
acceptable for a given round, the answer is full attempts, not a
different prefix length.

**What early stopping gives up.**

- **Pass@1 precision and honesty.** A stopped task contributes 2
  attempts per agent instead of 3: per-task rates collapse to
  0/50/100% instead of 0/33/67/100%, and if every task in a 6-task
  batch stops at the floor, each agent's batch denominator is 12
  scored attempts instead of 18 (illustrative standard error at
  `p = 0.5`: ≈14 vs ≈12 percentage points, before accounting for
  tasks differing from each other). Worse, the truncation is biased,
  not just noisier: too-easy stops freeze a task at 100% that might
  have finished at 5/6, hard stops freeze it at 0% that might have
  finished at 1/6, and in-band stops freeze whatever the first 4
  showed. Early-stopped pass@1 is therefore never presented as
  equivalent to a full round's.
- **Resolved-in-≥1-attempt counts** can only be undercounted by
  stopping (a hard or in-band task might first resolve in attempt 5
  or 6); a too-easy task is already resolved.
- **Leaderboard comparability.** The band count stays comparable as
  a conservative lower bound (above). Pass@1 and resolved counts do
  not: a row from an early-stopped round must disclose that it
  stopped, state attempts actually scored (not the planned 3 per
  task), and not be read against full-round rows as if the
  denominators matched. If the reporting format cannot express that,
  the row is not published as a full-round equivalent. Even mean
  cost and wall time *per scored attempt* are not automatically
  comparable: stopped tasks contribute fewer attempts, so tasks are
  reweighted in the mean (a batch whose cheap tasks stop early
  averages dearer per attempt than the same batch run in full).
  Totals are not comparable either. See
  [`LEADERBOARD.md`](LEADERBOARD.md).
- **Failure transcripts.** Fewer attempts means fewer failures to
  read, and in-band tasks — where failures are most informative —
  may stop with a single failing transcript. The qualitative output
  is part of what calibration buys; stopping spends it.

#### The Same-Wall Check: impossible vs misleading or broken

Solvability is already proven before calibration (nop = 0, oracle =
1, a second correct solution = 1, attacks = 0), so 0/4 or 0/6 never
means unsolvable by construction. It means hard-or-misleading, and a
count cannot tell which. Before any hard candidate is labelled
out-of-band hard, a human runs the **Same-Wall Check** over its
scored attempts (at least the 2 per agent the floor guarantees):

1. **Gates still green on this digest.** Re-confirm the validation
   battery for the exact task digest that was calibrated. The digest
   covers the instruction, `task.toml`, `environment/`, and `tests/`
   — including the verifier copy synced into `tests/` — so syncing a
   changed verifier into the task changes the digest and resets the
   counts, while an unsynced pipeline change does not alter the task
   that was measured. Any gate now failing means the task or
   verifier changed or is flaky: label **broken — quarantined**,
   fix, and recalibrate under the new digest. It is not counted as
   hard.
2. **Instruction traceability.** Every requirement the hidden tests
   check must be traceable to something the instruction actually
   states. A requirement that exists only in the tests makes the
   task measure guesswork: label **misleading — quarantined**, fix
   the instruction (new digest, counts reset), and do not count the
   old attempts as evidence of difficulty.
3. **Failure-mode reading — same wall or diverse near-misses?** Read
   every failing attempt's transcript and verifier output. Evidence
   for genuinely hard: attempts engage the discriminating case and
   show partial progress (some discriminating tests pass, or a
   plausible solution fails exactly the hard case). Failing in
   different ways strengthens that reading, but both agents hitting
   the *same wall* is a trigger to investigate, not a verdict: if
   the wall is an explicitly stated hard requirement, with green
   gates and a traceable instruction, identical failures are what a
   genuinely hard task looks like. A same wall only indicts the
   task when it is a concrete defect — the same unstated
   requirement, the same environment/tooling error, the same early
   exit with zero partial progress — or when every failure is the
   same agent fault (e.g. both agents timing out), which points at
   task size or environment, not discriminating difficulty.
4. **Verdict.** Only if the gates are green, the instruction is
   traceable, and the failures read as engagement with the hard
   case (diverse or same-wall, per above) is the task labelled
   **out-of-band hard for this pair**. Misleading/broken requires a
   concrete defect found in steps 1–3, never a shared failure mode
   alone. If no defect is found but the evidence is insufficient or
   mixed, the verdict is **unresolved**: either spend the remaining
   attempts (full 6) and re-check, or quarantine the task. A
   quarantined task is disclosed with its reason and an aggregate
   excluded-task count, and it stays in the batch denominator as
   not-in-band — quarantine can never help a batch reach its
   in-band bar, and the task is never silently counted as hard or
   silently dropped. The same denominator rule applies to
   leaderboard reporting ([`LEADERBOARD.md`](LEADERBOARD.md)).

The check is a human judgement over evidence, not a count and not
automated by the stopping mechanism: a guard stop records
"hard candidate, pending Same-Wall Check", and the label is final
only after the check concludes.

**Limits of these definitions.**

- They are calibrated to 2 agents × 3 attempts. More agents or
  attempts change every probability in the table (the prefix
  probability is a product over agents and attempts, not a linear
  scale-up): re-derive the floor, thresholds, and risk table for
  the new shape instead of reusing 2+2.
- Labels are relative to the measured pair. A stronger pair shifts
  every task's `p` up and produces more too-easy stops; thresholds
  tuned here say nothing about a different pair's band.
- The risk table assumes independent attempts. Attempts by the same
  agent on the same task are plausibly correlated (same model, same
  instruction, same plausible-but-wrong solution), which makes the
  effective sample smaller and the table optimistic.
- The band is a property of the batch and pair, reported pooled with
  per-agent counts; it is not a per-agent score and must not be
  averaged into one.

## 6. Read the failures

The most valuable part isn't the score, it's where the agent went wrong. In the first batch, the repeated error was **claiming a case that wasn't tested**: testing a situation similar to the one requested, seeing it pass, and declaring the hard case preserved. That became a proposed rule for the project's `AGENTS.md`: test the case the request names, reproduce the exact state, check that the test fails without the fix, and in the final message claim only the cases actually run.

Other rules that came from test gaps, not agent failures:

- a change that adds a function or parameter needs a test through the real entry point (dispatcher, CLI, caller), not just through the new function;
- a test that injects a system probe (process, owner, clock) needs a sibling with the real probe;
- when replacing duplicated logic with a shared function, search for the other copies across the whole repository.

## 7. What stays private, and why

Tasks, instructions, solutions, verifiers, task-specific attacks, and raw evidence stay out of this repository. Publishing any of them burns the evaluation: the agent can memorize the answer, look it up during the attempt if it has network in another context, and the material enters training data. It's the same reason serious benchmarks keep their test set closed.

What can be public at no cost: the pipeline, the generic verifier, the generic attacks, the methodology, and aggregate results. If a task is ever retired, it can be published as an example — truly retired, out of any future measurement.
