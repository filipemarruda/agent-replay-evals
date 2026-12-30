# Quickstart: mine your own repository

From clone to first candidate, then to a scaffolded task. Commands below
were verified against the current CLI; the worked example uses
[HTTPX](https://github.com/encode/httpx) (see
[`CASE-STUDY-PYTHON.md`](CASE-STUDY-PYTHON.md) for why), but any git
repository works.

The path: configure a target (§1, a few environment variables) →
mine candidate commits (§2, under a second on the example) → scaffold
one candidate into a task skeleton (§3, seconds) → finish the task by
hand and validate/calibrate it (§4, needs a Docker bench; the
hand-finishing is the real authoring work; in the first batch,
authoring plus calibration together were on the order of an hour
per task, authoring alone not measured separately — see
[`COSTS.md`](COSTS.md)). Steps
§1–§3 need no Docker and no credentials. New to the vocabulary?
The README's "Start here" defines candidate, scaffold, oracle,
verifier, calibration, and bench.

## 0. Prerequisites

- [`uv`](https://docs.astral.sh/uv/), git, and Python 3.12+ (if your
  system Python is older or missing, `uv` downloads a managed one on
  first use).
- Network access for the two clones and for the first `uv run`, which
  creates `pipeline/.venv` and installs the test dependencies into it.
  After that, mining and scaffolding run locally and only read git
  history.
- A clone of this repository and a clone of the target repository, side
  by side as below — the relative paths in the later commands assume
  exactly this layout. (The package is not yet on PyPI; after the first
  publication, `pip install agent-replay-evals` will provide the `orl`
  command without a clone — see [`PUBLISHING.md`](PUBLISHING.md). The
  commands below run it from the checkout.)
- Validating and calibrating tasks additionally need a Docker bench
  reachable over SSH (`ORL_BENCH`) and, for calibration, agent
  credentials in a local vault — setup, requirements, and
  troubleshooting in [`VALIDATE-CALIBRATE.md`](VALIDATE-CALIBRATE.md).
  Everything up to scaffolding works without one.

```bash
git clone https://github.com/filipemarruda/agent-replay-evals
git clone https://github.com/encode/httpx   # your target repository
cd agent-replay-evals
uv run --directory pipeline pytest -q      # sanity: pipeline tests pass
```

The sanity run is optional — it checks this pipeline, not your
target — and it is the slowest step here: ~660 tests, about a minute
(the first run also downloads the test dependencies). Skip it and go
straight to §1 if you just want to see candidates; everything after
it is sub-second to a few seconds until validation.

## 1. Configure the target

Target-specific settings are environment variables, not code edits:

| Variable | Meaning | Example |
|---|---|---|
| `ORL_TARGET_REPO` | Clone URL baked into task images | `https://github.com/encode/httpx` |
| `ORL_TASK_NAMESPACE` | Task name prefix | `httpx` |
| `ORL_BASE_IMAGE` | Docker base image for task environments (must contain git — see below) | `python:3.12` |
| `ORL_APP_USER` | User inside the task image | `root` |
| `ORL_INSTALL_COMMAND` | Dependency install inside the image | `pip install -r requirements.txt` |
| `ORL_RUNNER` | Test-runner preset written into `expected.json` (`vitest`, `pytest`, `go`, `maven`, `gradle`, or `cargo`) | `pytest` |
| `ORL_RUNNER_COMMAND` | Custom runner command, shell-split; needs `{files}` (and `{report}` unless the preset reads results from stdout or Surefire/Gradle XML) | (preset) |
| `ORL_RUNNER_ENV` | Runner env as a JSON object of strings, replacing the preset's (written into the task files: configuration only, never credentials) | (preset) |
| `ORL_PATH_FILTER` | Regex: which paths count as runnable source | `^httpx/.*\.py$` |
| `ORL_TEST_PATTERN` | Regex: which files count as tests | (default covers `test_*.py`) |
| `ORL_SUBJECT_PATTERN` | Regex for commit subjects; last group = PR number when it captures digits, no capture group = no PR | `^.*?(?:\(#([0-9]+)\))?$` |
| `ORL_VERIFIER_SETUP` | Extra setup run in the verifier image (e.g. installing `python3` on a non-Python base) | (scratch dir only) |

The defaults assume a `src/`-layout project with conventional-commit
subjects. If your repository differs, the mining dry-run in the next step
tells you immediately: zero candidates almost always means a filter
mismatch, not a lack of history.

```bash
export ORL_TARGET_REPO=https://github.com/encode/httpx
export ORL_TASK_NAMESPACE=httpx
export ORL_BASE_IMAGE=python:3.12
export ORL_APP_USER=root
export ORL_INSTALL_COMMAND='pip install -r requirements.txt'
export ORL_RUNNER=pytest
export ORL_PATH_FILTER='^httpx/.*\.py$'
export ORL_SUBJECT_PATTERN='^.*\(#([0-9]+)\)$'
```

Two HTTPX specifics worth copying as a pattern, not as values: it has no
`test` extra, so the install command takes its `requirements.txt` (the
project's own dev/test environment — pytest, async and certificate test
support, a test server) instead of an extras install that would leave the
image without pytest; and the base image matches the candidate's era
(3.12 for a February 2024 commit), because that file's pins predate 3.13.
In general: install whatever makes the target's own test suite runnable,
on a Python the target supported at the candidate commit.

One base-image requirement applies to every stack: the scaffolded
Dockerfile fetches the parent commit with git inside the image, before
the install command runs, so **the base image must already contain
git**. That rules out the `-slim` Python images (`python:3.12-slim` has
no git and the image build fails at the fetch step); the full
`python:3.12` works. The verifier image additionally needs `python3`
— present on Python bases, an `ORL_VERIFIER_SETUP` install on the
compiled stacks below.

### Compiled stacks (Go, Java/Maven, Java/Gradle, Rust)

Skip this subsection unless your target is Go, Java, or Rust —
Python and TypeScript/JavaScript targets go straight to §2.

The `go`, `maven`, `gradle`, and `cargo` presets run offline in the
verifier (no network, tests execute as a user that owns nothing in
`/app`), so the
image build must warm a dependency cache the verifier user can read.
Every base image in the table below already contains git (the official
Go/Rust images build on buildpack-deps; the official Maven and Gradle
images install git explicitly), which the scaffolded Dockerfile needs
for its fetch step — a `-slim` or `-alpine` variant of any of them
would not, and the verifier setup cannot add it after the fact.
The presets point at fixed cache locations; the install command's job
is to populate them. `ORL_APP_USER=root` lets the install write under
`/opt`:

| Stack | `ORL_BASE_IMAGE` | `ORL_INSTALL_COMMAND` |
|---|---|---|
| Go | `golang:1.27-bookworm` | `GOMODCACHE=/opt/gomodcache go mod download && chmod -R a+rX /opt/gomodcache` |
| Java (Maven) | `maven:3.9.9-eclipse-temurin-21` | `mvn -B -Dmaven.repo.local=/opt/m2 -Dtest=NoSuchTest -Dsurefire.failIfNoSpecifiedTests=false test && chmod -R a+rX /opt/m2` |
| Java (Gradle) | `gradle:8.14.3-jdk21` | `printf 'allprojects { tasks.withType(org.gradle.api.tasks.testing.Test).configureEach { it.filter.failOnNoMatchingTests = false } }\n' > /tmp/orl-init.gradle && GRADLE_USER_HOME=/tmp/gradle-warm gradle --no-daemon -I /tmp/orl-init.gradle test --tests NoSuchTest && mkdir -p /opt/gradle-ro-cache && cp -r /tmp/gradle-warm/caches/modules-2 /opt/gradle-ro-cache/ && find /opt/gradle-ro-cache \( -name '*.lock' -o -name gc.properties \) -delete && chmod -R a+rX /opt/gradle-ro-cache` |
| Rust | `rust:1-bookworm` | `CARGO_HOME=/opt/cargo cargo fetch && chmod -R a+rX /opt/cargo` |

Pin the base image to the candidate's era, as with Python. The
verifier itself is Python (`tests/test.sh` execs `python3`), which
these base images do not guarantee: set
`ORL_VERIFIER_SETUP='apt-get update && apt-get install -y python3 && install -d -m 1777 /tmp/task-temp'`
so the verifier image installs it. Notes per stack:

- **Go** (`go test -json`, results parsed from stdout): `{files}`
  translates to the suites' packages, and a package runs whole — every
  test in it must be green at the parent commit except the fixed ones.
  The build cache lives under the runner's `/tmp` home, so the first
  grade in a container pays the compile. A root-level package (gin,
  echo, cobra) works too: scaffold it with `--sources '*.go'` (see
  "Root-package layouts" below). The whole package still runs: if
  unrelated tests in it cannot pass as the verifier's unprivileged
  user in a read-only `/app` (gin's root package has tests that write
  into the working directory and bind unix sockets), scope the runner
  to the fixed tests with `ORL_RUNNER=go` plus
  `ORL_RUNNER_COMMAND='go test -json -count=1 -run ^TestName$ {files}'`,
  which keeps the preset's package translation and report parsing.
- **Java/Maven** (Surefire JUnit XML, collected by the verifier):
  `{files}` translates to fully-qualified class names from the
  `src/test/java/` layout, and a class runs whole. Maven runs from
  `/app`, so the build needs a root `pom.xml` (a reactor is fine —
  modules without the named classes are skipped); a single module in a
  subfolder needs `ORL_RUNNER_COMMAND` with `-f <module>/pom.xml`
  layered on the `maven` preset, which keeps its translation and
  report modes. Warm the whole reactor, not just the graded module: a
  sibling module whose plugins are missing from `/opt/m2` fails the
  build offline even though its tests never run.
- **Java/Gradle** (JUnit XML under each project's
  `build/test-results/test/`, collected by the verifier): `{files}`
  translates to repeated `--tests <class>` pairs (Gradle takes one
  class pattern per flag, no comma list), and a class runs whole.
  Java suites guess the `maven` preset — the suites alone cannot tell
  the two build tools apart — so select this one explicitly
  (`ORL_RUNNER=gradle` or `orl scaffold --runner gradle`). Gradle runs
  from `/app`, so the build needs its settings/build files there (a
  multi-project build is fine: the verifier writes an init script
  setting `failOnNoMatchingTests=false` and the preset passes it with
  `-I`, so projects containing none of the named classes pass their
  `test` task, while a class found in no project still fails grading;
  a build rooted in a subfolder needs `ORL_RUNNER_COMMAND` with
  `-p <dir>` layered on the preset, keeping the `-I` flag). Only the
  `test` task's reports are collected, so suites must run under it,
  not a custom `integrationTest` task. Offline dependencies come from
  the read-only cache in the table above: the install command warms a
  throwaway Gradle user home with a no-match test run (resolving every
  plugin and dependency without running a test) and copies its
  `modules-2` into `/opt/gradle-ro-cache`, which the preset points
  `GRADLE_RO_DEP_CACHE` at — that variable names the directory
  *containing* `modules-2`. `GRADLE_USER_HOME` itself is still written
  to (locks, caches) even offline, so the preset puts it under `/tmp`;
  a cache miss fails loudly instead of reaching for the network. The
  preset runs the base image's `gradle`, pinned to the candidate's
  era, not `./gradlew`: the wrapper would need its distribution
  already in the image to run offline. Warm the whole build, not just
  the graded project, for the same reason as Maven. The conventional
  layout is assumed: a custom build directory or JUnit XML output
  location is not collected, and build logic (included builds,
  `buildSrc`, version catalogs wherever the settings file points)
  must stay out of `--sources` — the verifier refuses the conventional
  locations, but a catalog inside the graded sources would be taken
  as source.
- **Rust** (`cargo test`, text output parsed and count-checked):
  `{files}` translates to `--manifest-path` for the suites' crate plus
  target selectors (`--test <stem>` for integration suites, `--lib`
  for unit suites — the whole library's unit tests). Suites spanning
  several crates are refused rather than silently running one crate,
  and integration test function names must be unique across the
  selected targets (Cargo's text sections do not name their target;
  a cargo-nextest JUnit report via a custom command avoids both
  limits). The preset sets `RUSTUP_HOME=/usr/local/rustup`, where the
  official `rust` image keeps the toolchain its cargo proxy needs;
  override it with `ORL_RUNNER_ENV` on a different image. Commit
  `Cargo.lock`: the verifier cannot write one into the read-only
  tree.

## 2. Mine candidates

```bash
uv run --directory pipeline orl mine ../../httpx
```

`uv run --directory pipeline` executes from `pipeline/`, so paths are
relative to there: `../../httpx` is the sibling clone from step 0 (one
`..` out of `pipeline/`, one out of this repository). Mining the full
HTTPX history takes well under a second and prints 207 candidates.

Each line is one candidate: a small (≤5 source files), tested change,
with a PR reference when the subject carries one and `no PR` when it
does not. Real output (first lines, HTTPX):

```text
7b19cd5f4b  change   #3389   2 sources, 2 tests  Move utility functions from _utils.py to _client.py (#3389)
5dda2aa306  change   #3376   1 sources, 1 tests  Just use default `safe=...` characters for `urlescape` (#3376)
ba2e51215e  change   #3373   2 sources, 1 tests  Review urlescape percent-safe set, and use + behavior for form spaces. (#3373)
d293374b66  change   #3371   1 sources, 1 tests  Review URL percent escaping sets, from whatwg. (#3371)
```

Reading the ranking: there is no score column — mining is a filter, not a
ranker. Triage by hand, preferring commits where the obvious fix looks
right but is subtly wrong, reproduction is non-trivial, and the symptom
undersells the cause (see [`RESULTS.md`](RESULTS.md) for why: difficulty
comes from candidate selection, not from hiding the instruction).

Got zero candidates? Check, in order: subject convention
(`ORL_SUBJECT_PATTERN`), source layout (`ORL_PATH_FILTER`), test layout
(`ORL_TEST_PATTERN`). The HTTPX case study walks through exactly this
funnel.

### Direct-commit histories (no PR reference)

The PR reference is optional (#39). The default pattern already mines
conventional-commit subjects without the `(#N)` suffix — the kind
(`fix`, `feat`, …) is the filter, and the suffix is captured when
present. For plain-sentence subjects, configure the pattern instead:

```bash
# Capture the PR number when the subject ends in (#N), mine without it otherwise:
export ORL_SUBJECT_PATTERN='^.*?(?:\(#([0-9]+)\))?$'
# Or the explicit no-PR mode: no capture group, every match has no PR:
export ORL_SUBJECT_PATTERN='^.*$'
```

Existing patterns that require and capture the suffix
(`^.*\(#([0-9]+)\)$`, as in the HTTPX example above) keep working
unchanged and still exclude direct commits. The first capture group,
when it captures non-digits, is the change kind; make a scope group
non-capturing (`(?:\([^)]*\))?`).

What changes in triage: a `no PR` candidate has no PR link to read for
context — the commit itself is the ground truth, and its subject and
diff are all the context there is. The yield difference is not subtle:
on the validation matrix's 800-commit spot checks, jsoup went from 9
candidates to 49 (40 without a PR) and testify from 20 to 196 (176
without), with the same path/test filters — the subject convention
was the filter, not the history
([`VALIDATION-MATRIX.md`](VALIDATION-MATRIX.md)). With no kind in the
subject either, every candidate's kind is `change`, so hand triage
carries more of the discrimination the subject used to do.

The default path filter counts the conventional folders (`src/`, `lib/`,
`app/`, `config/scripts/`) and root-level source files, so a
root-package project (gin's `context.go`) mines by default — but its
subpackages do not. For gin, widen the filter to the packages you are
willing to grade, e.g.
`ORL_PATH_FILTER='^[^/]+[.]go$|^(binding|render)/.*[.]go$'`, or simply
`'.*[.]go$'` to count every Go path and accept example/`cmd/` noise.
Root-level tool configuration (`vite.config.ts`, `conftest.py`,
`setup.py`, `build.rs`) never counts as a default source: the verifier
refuses those files, so such a candidate could not scaffold anyway.

## 3. Scaffold a candidate

Scaffolding turns a candidate commit into a task skeleton: environment
Dockerfiles pinned to the parent commit, the golden patch as the oracle
solution, the commit's test suites, and `task.toml`:

```bash
uv run --directory pipeline orl scaffold 6d852d319a \
  --name httpx-example \
  --sources 'httpx/*.py' \
  --repo ../../httpx
```

The positional argument is the candidate commit from mining; `--name` is
the task folder name, `--sources` a glob for the graded source files
(repeat it for several globs — quote it so the shell does not expand it),
and `--repo` the target clone (paths are relative to `pipeline/`, where
`uv run --directory` executes). The parent defaults to `<commit>^` —
where the agent starts; `--parent <rev>` overrides it. Tasks are created
under `<repo root>/tasks` by default; `--tasks <dir>` puts them
elsewhere — either way, keep that tree private. Note `validate` and
`calibrate` resolve task names under `<repo root>/tasks` (or
`$ORL_REPO/tasks` for an installed pipeline), so scaffold into a
directory named `tasks` and point `ORL_REPO` at its parent before
validating. Re-running `scaffold` for the same commit is safe and keeps
hand-finished files; a different commit under an existing `--name` is
refused. `task.toml` records `pull_request` as an integer when the
commit subject ends in `(#N)`; without one the key is omitted and a
comment records the absence — add the key by hand if the change came
from a PR the subject does not name. `--pull-request N` /
`--no-pull-request` record the mining result instead of deriving it
from the subject, so a candidate mined with a no-capture pattern does
not acquire a PR link scaffold inferred on its own. The test-runner preset
comes from `ORL_RUNNER` (above); `--runner <preset>` overrides it for
one scaffold, with `ORL_RUNNER_COMMAND` / `ORL_RUNNER_ENV` still
layering on top. `orl scaffold --help` lists every option.

### Root-package layouts

When the graded package sits at the repository root — gin, echo, cobra,
testify, zap all keep their core package there — pass a slash-free
glob: `--sources '*.go'`. It matches top-level files only, so the task
is scoped to the root package; add folder globs for subpackages the fix
may also touch (`--sources '*.go' --sources 'binding/*.go'`). A leading
`./` is accepted and normalized away (`./*.go`).

Under the hood the task's artifact root is `.`: the agent image links
`/submission` to `/app`, so Harbor collects the whole tree (minus the
artifact excludes: `.git`, `node_modules`, test files, build output),
and `tests/expected.json` records `"roots": ["."]`. Collection is not
acceptance — the verifier installs only files matching `--sources`
that are not on its never-take list, so a root submission cannot smuggle
`go.mod`, `package.json`, `pom.xml`, `Cargo.toml`, or a `Makefile` past
the filter, even if the author wrote `--sources '*'`. Everything else
the agent changed is listed as ignored in `grade.json`. Probes for a
root package pass folder `"."` to `grade.observe`, so the driver lands
beside the root sources where the runner collects it.

This writes `tasks/httpx-example/` with `environment/`, `solution/`,
`tests/`, and `task.toml` (in this checkout `tasks/` is gitignored, so
`git status` stays clean — treat the tree as private anyway). The rest
is finished by hand — this is the actual task-authoring work, and the
part that must stay private. Scaffold does not create
`instruction.md`, `alternative/`, or `cheats/`; you write those, and
`tests/expected.json` arrives with its `tests`/`fixed` lists empty:

- `instruction.md` — the symptom-only prompt, in the tone of an issue.
  No cause, no solution.
- `tests/expected.json` — which tests must flip from fail to pass, and
  extra probes for shortcuts the original tests let through. The
  test-runner command is scaffolded from the target configuration
  (`--runner`, else `ORL_RUNNER` / `ORL_RUNNER_COMMAND` /
  `ORL_RUNNER_ENV`, or `Target(runner=...)` in code); with none set,
  the preset is guessed from the suites — all-Python pytest, all-Go
  `go`, all-Java `maven` (Gradle targets select `--runner gradle`
  explicitly), all-Rust `cargo`, anything else Vitest — so check it
  matches your stack (see
  [`VALIDATION-MATRIX.md`](VALIDATION-MATRIX.md)). Name the tests the way
  your runner reports them: Vitest full names (`describe > test`); for
  pytest the nodeid without its file part (`test_plain`,
  `test_param[1]`, `TestThing::test_method`); for Go the test function
  (`TestAdd`, subtests `TestAdd/sub_case`); for Java the method
  (`adds`, nested classes `Nested::adds`; Gradle's XML writes
  `adds()`, which the verifier normalizes); for Rust the function
  (`api_adds`, unit tests by module path inside the file,
  `tests::adds`). The verifier reads Vitest JSON, JUnit XML (pytest,
  Surefire, Gradle, gotestsum, cargo-nextest), `go test -json` events, and
  Cargo's text output; a reported testcase it cannot map back to a
  suite file fails grading loudly instead of being dropped. The
  runner's `driver` entry names the throwaway test file probes run
  through it (`test_{id}.py`, `{id}.test.ts`, `probe_{id}_test.go`,
  `orl_probe_{id}_test.rs`, and for Java the fixed
  `OrlProbeDriverTest.java` — a public class must match its file name,
  so never name a real suite that), so probe drivers are written in
  the target's own test idiom.
- `alternative/solve.sh` — a second correct solution, written a different
  way than the golden patch. Validation refuses to run without it: it
  proves the verifier accepts correct answers it has never seen. (Not
  to confuse with the synthetic example's `alternative/`, which is a
  plausible-but-wrong patch that must score 0.)
- `cheats/<name>/solve.sh` — at least one attack that must score 0.
  `orl.scaffold.common_cheats(task, target, test)` generates the generic
  set — its templates branch on the target/test file extensions
  (Node/Vitest, Python, Go, Java, Rust spellings of the same attacks);
  add task-specific plausible-but-wrong patches on top.
- Every hand-written `solve.sh` needs its executable bit
  (`chmod +x alternative/solve.sh cheats/*/solve.sh`), or Harbor cannot
  run it and validation fails for the wrong reason.

## 4. Validate, then calibrate

With a Docker bench configured (`ORL_BENCH=user@your-docker-host`, agent
credentials in a local vault outside the repo — bench requirements,
vault setup including `orl save-token`, the fixed agent pair, and
first-run time/cost in [`VALIDATE-CALIBRATE.md`](VALIDATE-CALIBRATE.md)):

```bash
uv run --directory pipeline orl validate httpx-example
uv run --directory pipeline orl calibrate httpx-example --attempts 3
```

(`orl report` regenerates the results table of a private task repository
from its evidence and per-task `AUTHORING.md` files; it is not part of a
fresh public clone's workflow.)

Validation runs the battery from the README: do-nothing must score 0,
the oracle and a second correct solution must score 1, and every
attack must be rejected. Only then does calibration
against real agents mean anything. Calibration runs a fixed agent
pair today (Claude Code on a subscription token + Pi on prepaid
quota); what each step does, how attempts are classified and resumed,
and what a first round costs are in
[`VALIDATE-CALIBRATE.md`](VALIDATE-CALIBRATE.md). Mining and
scaffolding above need none of it.

## Rules that keep the evaluation honest

- **Tasks, solutions, verifiers, and evidence stay private.** Publish the
  pipeline and aggregate findings; never the answers.
- **Difficulty from selection, not obfuscation.** A vague instruction
  makes a task unfair, not hard.
- **Few attempts = signal, not ranking.** Do not present small-sample
  pass rates as model comparisons.
