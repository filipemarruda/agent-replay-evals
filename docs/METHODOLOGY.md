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

The calibration goal is no task at 0% or 100% pass rate. In the first batch, only 1 of 6 landed in range; the other five were solved on every attempt by both agents.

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

## 6. Read the failures

The most valuable part isn't the score, it's where the agent went wrong. In the first batch, the repeated error was **claiming a case that wasn't tested**: testing a situation similar to the one requested, seeing it pass, and declaring the hard case preserved. That became a proposed rule for the project's `AGENTS.md`: test the case the request names, reproduce the exact state, check that the test fails without the fix, and in the final message claim only the cases actually run.

Other rules that came from test gaps, not agent failures:

- a change that adds a function or parameter needs a test through the real entry point (dispatcher, CLI, caller), not just through the new function;
- a test that injects a system probe (process, owner, clock) needs a sibling with the real probe;
- when replacing duplicated logic with a shared function, search for the other copies across the whole repository.

## 7. What stays private, and why

Tasks, instructions, solutions, verifiers, task-specific attacks, and raw evidence stay out of this repository. Publishing any of them burns the evaluation: the agent can memorize the answer, look it up during the attempt if it has network in another context, and the material enters training data. It's the same reason serious benchmarks keep their test set closed.

What can be public at no cost: the pipeline, the generic verifier, the generic attacks, the methodology, and aggregate results. If a task is ever retired, it can be published as an example — truly retired, out of any future measurement.
