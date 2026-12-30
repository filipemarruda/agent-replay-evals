# End-to-end validation on a second repository (HTTPX)

Mining alone is not proof. This report records running the full loop —
mine, scaffold one real candidate, and the validation gates — on
[HTTPX](https://github.com/encode/httpx), a Python repository with
different conventions from the Orca case study. The generated task stays
out of this repository (eval integrity); only aggregate results and
timings are published here. No candidate details, instructions,
solutions, or verifier contents are included.

## What was run

1. **Mine** the most recent 800 non-merge commits with the target
   configuration from [`CASE-STUDY-PYTHON.md`](CASE-STUDY-PYTHON.md)
   (`ORL_PATH_FILTER`, `ORL_SUBJECT_PATTERN`): **132 candidates**.
2. **Scaffold** one small, tested candidate (one source file, unit tests,
   no server fixtures) into a full task skeleton: environment and
   verifier Dockerfiles pinned to the parent commit, golden patch,
   hidden test suites, `task.toml`, `expected.json`.
3. **Gates**, run locally against the parent tree with the candidate's
   hidden tests installed, in a fresh virtualenv:
   - **nop** (do nothing): the new tests fail — score 0. ✔
   - **oracle** (apply the golden patch): the new tests pass — score 1. ✔
   - **alternative** (a plausible-but-wrong patch that fixes the headline
     symptom only): the new tests fail — rejected. ✔
   - Anti-cheat templates are covered by the adversarial verifier suite
     in CI (`pipeline/tests/test_adversarial.py`); they were not re-run
     against this candidate's Docker image (see limitations).

## Timings (measured, this machine)

| Stage | Time |
|---|---:|
| Mine 800 commits → 132 candidates | ~0.2 s |
| Scaffold one candidate | ~0.2 s |
| Environment setup (venv + editable install + test deps) | ~7–27 s |
| Each gate (nop / oracle / alternative) | ~0.7–0.9 s |
| **Machine time, mine → gates green** | **under 1 minute** |

For comparison, the first Orca batch took on the order of an hour per
task end to end — but almost none of that was machine time. It was
authoring: writing the symptom-only instruction, the second correct
solution, task-specific anti-cheat alternatives, and probes, plus
calibration attempts on the bench. That is still true here: the pipeline
stages are seconds; the human judgment stages are the cost. Anyone
budgeting a batch should budget authoring and calibration, not mining.

## Manual adjustments needed

- **Subject/path filters** (`ORL_SUBJECT_PATTERN`, `ORL_PATH_FILTER`) —
  already documented in the Python case study; without them mining finds
  zero candidates.
- **Test dependencies are not in the install command by default.** The
  first gate runs failed before any test executed: the target's pytest
  configuration references test-only packages (async test support,
  certificate fixtures, a test server) that a plain editable install
  does not provide. `ORL_INSTALL_COMMAND` for a Python target must
  install the project's test extras, not just the package.
- **`expected.json` runner default is Node/Vitest** even for Python
  targets; it must be hand-replaced with a pytest runner today.
  Filed as a follow-up issue.
- **Scaffolding has no CLI subcommand** yet; it is a library call
  (`orl.scaffold.create`), unlike `mine`/`validate`/`calibrate`.
  Filed as a follow-up issue.

## Limitations of this validation

- Gates ran **locally**, not through Harbor on the Docker bench: no
  container isolation, no agent attempts, no calibration. This proves
  mine → scaffold → gate logic on a second repository; it does not
  prove the bench path for a Python target image.
- One candidate, chosen for unit-test simplicity. Server-fixture or
  network-adjacent candidates would exercise more of the environment
  and likely surface more setup gaps.
- The alternative patch was author-written for this report, as in real
  task authoring; its rejection shows the hidden tests discriminate,
  not that every plausible wrong patch is caught. That is what probes
  and the anti-cheat battery are for, per task.

## Verdict

The pipeline runs end to end on a repository it was not built for, in
under a minute of machine time, with two configuration overrides and
three documented gaps (two filed as issues, one — test dependencies in
the install command — a configuration note for the quickstart). The
expensive part remains what it was on Orca: authoring judgment and
calibration, not the machinery.
