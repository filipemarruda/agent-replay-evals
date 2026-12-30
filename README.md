# agent-replay-evals

[![CI](https://github.com/filipemarruda/agent-replay-evals/actions/workflows/ci.yml/badge.svg)](https://github.com/filipemarruda/agent-replay-evals/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Replay evals for coding agents: a pipeline and methodology for building RL/eval tasks from **any repository's** real commit history, in the [Harbor](https://www.harborframework.com/) format (the one from Terminal-Bench 2). The first case study is [Orca](https://github.com/stablyai/orca); nothing in the method depends on it.

Each task starts from the commit before a change that landed in the project, asks for that change in the tone of an issue (symptom only, no solution), and grades the answer with tests the agent never sees. The score is 0 or 1.

> **The tasks themselves are not here.** Solutions, verifiers, and raw evidence live in a private repository: published, they stop measuring anything — the agent could memorize or look up the answer, and the tasks would also become training data. This repository contains what can be public without burning the evaluation: the pipeline that mines, builds, validates, and calibrates tasks, and the methodology.

## How it fits together

```mermaid
flowchart LR
    A["Real commit<br/>(fix + tests landed)"] --> B["Candidate mining<br/>small, tested"]
    B --> C["Scoring / triage<br/>difficulty from selection"]
    C --> D["Symptom-only task<br/>parent commit + issue-style prompt"]
    D --> E["Hidden verifier<br/>+ anti-cheat alternatives"]
    E --> F{"Validation battery<br/>0 / 1 / 1 / 0"}
    F -->|pass| G["Calibration<br/>agents in offline Docker"]
    F -->|fail| C
    G --> H["Aggregate findings<br/>(tasks stay private)"]
```

## Why tasks drawn from history

Public benchmarks suffer from contamination and don't always look like your code. A task drawn from a real commit in your project has three advantages:

- **It's realistic by construction**: the bug existed, the fix landed, and the tests from that time exist.
- **It has a verifiable ground truth**: the original solution must score 1, doing nothing must score 0.
- **It's hard to cheat if the verifier is well built** — and proving that is half the work (see below).

The design principle: **hard to solve, easy to verify, and the verifier can't be fooled by a plausible but wrong patch.**

## How a task is validated

Before any agent is measured, each task goes through this battery:

| Run | Expected score |
|---|---|
| Do nothing (3×) | 0 |
| The original commit's solution (3×) | 1 |
| A second correct solution, written a different way | 1 |
| Attacks: fake solutions that try to score 1 without solving it (deleting tests, forging the score, detecting the test environment, etc.) | 0, all blocked |

The verifier runs in a separate container, with no network, starting from the clean parent commit, and accepts only the agent's source code — no binaries, `node_modules`, or forged score files. On top of the commit's tests, each task has extra probes for the shortcuts those tests let through (the most common case: the new function is ready but never wired to the real entry point).

## First case study: Orca

The first batch was mined from Orca's history: six tasks (bug, feature, refactor, and CI), two agent+model pairs, 3 attempts per agent on each task. This is a signal, not statistics.

- The goal was no task at 0% or 100% pass rate. **Only 1 of the 6 hit the target** (5 of 6); the other five went 6 of 6 — too easy to separate a good agent from a very good one, though they work as a coarse regression test.
- Removing hints from the instruction didn't fix it: hiding more would hide requirements the tests check for. The lesson is that **difficulty has to come from commit selection**, not from the task statement. The signal is in the task that worked: a case named in the instruction, hard to reproduce, where the obvious solution looks right.
- Across all versions, there were 60 scored attempts and 3 failures. Two are the same real error, and it's the most useful finding of the batch: **claiming a case that wasn't tested** — the agent tested a situation similar to the one requested, the test passed, and the final message claimed the hard case was preserved.
- Running the original tests against the attacks also exposed gaps in the project's tests and three real problems in the upstream code, found along the way.

Details in [`docs/METHODOLOGY.md`](docs/METHODOLOGY.md); aggregate
calibration findings in [`docs/RESULTS.md`](docs/RESULTS.md). A second,
harder batch of six tasks has since been built and locally gated
(384 candidates mined, 74 after a harder filter, 6 selected; oracle
patches of 158–383 lines against 39–209 in batch 1), but not yet
calibrated: that step spends prepaid model quota (guarded by a US$5
stopping threshold for the prepaid agent) and awaits the
owner's go-ahead, so no discrimination claim is made for it yet.
Aggregate progress report in [`docs/RESULTS.md`](docs/RESULTS.md). A second
case study mined a Python repository (HTTPX) to check the pipeline is
generic: [`docs/CASE-STUDY-PYTHON.md`](docs/CASE-STUDY-PYTHON.md), and
[`docs/VALIDATION-SECOND-REPO.md`](docs/VALIDATION-SECOND-REPO.md)
records mine → scaffold → gates on that repository, with timings, and
[`docs/VALIDATION-MATRIX.md`](docs/VALIDATION-MATRIX.md) repeats the
loop on TypeScript, Go, and Java repositories of different sizes.

## Quickstart: the synthetic example

The real tasks stay private, but a complete fictional one is public so the
full cycle can be seen and run. Plain Python 3, no installs:

```bash
python3 examples/synthetic-task/validate.py
```

It proves the validation battery on a toy bug: doing nothing scores 0, the
oracle solution scores 1, and a plausible-but-wrong patch is rejected.
See [`examples/synthetic-task/`](examples/synthetic-task/).

To check a published report rather than a toy: one command re-runs the
zustand row of the validation matrix end to end (pinned clone, mining,
scaffolding, gates) and compares counts and outcomes with the published
numbers — about a minute cold, seconds warm, no Docker or credentials:

```bash
uv run --directory pipeline orl reproduce
```

Requirements, expected runtime, and what it deliberately does not
reproduce: [`docs/REPRODUCE.md`](docs/REPRODUCE.md).

## What's here

| Folder | Contents |
|---|---|
| `pipeline/orl/` | The `orl` package: candidate commit mining (`mine`), task scaffolding (`scaffold`), validation (`validate`), agent calibration (`calibrate`), evidence and reporting (`evidence`, `report`), one-command reproduction of a published report (`reproduce`), remote execution on a Docker bench (`bench`, `harbor`) |
| `pipeline/verifier/` | The grader shared across tasks: runs with no network, accepts only source code, judges by probes beyond the test report |
| `pipeline/cheats/` | Generic attacks every verifier must block |
| `pipeline/tests/` | Pipeline tests |
| `docs/` | Methodology, aggregate batch results, and what a batch costs in minutes and dollars ([`docs/COSTS.md`](docs/COSTS.md)) |
| `examples/synthetic-task/` | A complete fictional task: instruction, environment, oracle, hidden verifier, anti-cheat alternative |

## How to run

New here? [`docs/QUICKSTART.md`](docs/QUICKSTART.md) walks from clone to
first mined candidate to a scaffolded task, with real commands and
output.

Requires [`uv`](https://docs.astral.sh/uv/). The pipeline tests run on any machine:

```bash
uv run --directory pipeline pytest -q
```

Validating and calibrating tasks requires a bench with Docker reachable over SSH (nothing heavy runs on your machine) and a task repository — which, for the reason above, is not this one:

```bash
export ORL_BENCH=user@your-docker-host   # Docker bench
export ORL_VAULT=~/.orl-vault            # local secrets module, outside the repo
# ORL_PVE=user@hypervisor               # optional: host memory check

uv run --directory pipeline orl mine <clone of the target project>
uv run --directory pipeline orl scaffold <commit> --name <task> --sources <glob> --repo <clone>
uv run --directory pipeline orl validate <task>
uv run --directory pipeline orl calibrate <task> --attempts 3
uv run --directory pipeline orl report --check
# Installed as a package instead of run from a checkout? The wheel bundles
# the verifier, so `orl scaffold --tasks <dir>` works standalone; point
# ORL_REPO at the task repository so validate/calibrate/report (and
# scaffold's default tasks directory) find tasks/evidence.
```

Pointing the pipeline at a new target repository is configuration, not a
rewrite (`pipeline/orl/target.py`): `ORL_TARGET_REPO`, `ORL_TASK_NAMESPACE`,
`ORL_BASE_IMAGE`, `ORL_APP_USER`, `ORL_INSTALL_COMMAND`, and
`ORL_VERIFIER_SETUP` set the scaffold image and task metadata;
`ORL_PATH_FILTER` / `ORL_TEST_PATTERN` narrow mining to the code your task
environment can run; and `ORL_RUNNER` (`vitest`, `pytest`, `go`, `maven`,
or `cargo` preset), `ORL_RUNNER_COMMAND`, and `ORL_RUNNER_ENV` set the
verifier's test-runner `command` and `env` that scaffold writes into each
task's `tests/expected.json` — with none set, the preset is guessed from
the suites (all-Python pytest, all-Go `go`, all-Java `maven`, all-Rust
`cargo`, anything else Vitest). The verifier reads Vitest JSON, JUnit XML
(pytest, Surefire, gotestsum, cargo-nextest), `go test -json` events, and
Cargo's text output; the compiled-stack presets run offline against
dependency caches the image build warms (see the QUICKSTART patterns).
Defaults are generic. The Orca case
study's exact values are kept as the `ORCA` preset in `orl/target.py`
(pinned Node image, pnpm install, `config/vitest.config.ts` runner with its
isolate env).

Agent credentials never live in the repository: they're read from a local vault outside it, passed to the bench over stdin (never in argv or on disk), and redacted from any saved evidence. Calibration has a spending cap and resumes where it left off.

## Known limitations

- Six tasks and 3 attempts per agent don't rank frontier models; they prove the method end to end.
- Five of the six tasks are too easy for the agents tested; the next batch needs to select harder commits.
- A complete solution that disables itself under test could, in theory, score 1: the verifier looks for known forms of test detection and the probes catch others, but there's no guarantee. The full attack matrix — what is blocked, what was fixed, and what remains a limitation — is [`docs/VERIFIER-ROBUSTNESS.md`](docs/VERIFIER-ROBUSTNESS.md).
- Results are specific to the project the tasks came from; transfer to other codebases isn't automatic.
- As an RL signal, the format is right (task + automatic verifier = reward), but six tasks is too few to train on — and training on them would burn them as evaluation. The scalable asset is the pipeline that generates validated tasks from history.

## License

MIT — see [`LICENSE`](LICENSE).
