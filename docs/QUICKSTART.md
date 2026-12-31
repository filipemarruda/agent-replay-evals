# Quickstart: mine your own repository

From clone to first candidate, then to a scaffolded task. Commands below
were verified against the current CLI; the worked example uses
[HTTPX](https://github.com/encode/httpx) (see
[`CASE-STUDY-PYTHON.md`](CASE-STUDY-PYTHON.md) for why), but any git
repository works.

The path: configure a target (§1, a few environment variables) →
mine candidate commits and triage them down to one (§2, under a second
to mine on the example; the triage is reading) → scaffold
that candidate into a task skeleton (§3, seconds) → finish the task by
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
compiled stacks ([`COMPILED-STACKS.md`](COMPILED-STACKS.md)).

### Compiled stacks (Go, Java/Maven, Java/Gradle, Rust)

Skip this unless your target is Go, Java, or Rust. Those presets run
offline in the verifier, so the image build must warm a dependency
cache the verifier user can read; the per-stack base images, install
commands, and caveats (whole-package/class runs, warming the whole
build, read-only caches) are in
[`COMPILED-STACKS.md`](COMPILED-STACKS.md).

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
9fd6f0ca66  change   #3367   1 sources, 6 tests  Ensure JSON representation is compact. #3363 (#3367)
49d74a2e7f  change   #3312   1 sources, 1 tests  Clarified error when header value is None (#3312)
a7092af2fd  change   #3187   1 sources, 1 tests  Resolve queryparam quoting (#3187)
6d852d319a  change   #3116   1 sources, 1 tests  Fix client.send() timeout new Request instance (#3116)
```

Reading the ranking: there is no score column — mining is a filter, not a
ranker. Triage by hand, preferring commits where the obvious fix looks
right but is subtly wrong, reproduction is non-trivial, and the symptom
undersells the cause (see [`RESULTS.md`](RESULTS.md) for why: difficulty
comes from candidate selection, not from hiding the instruction).

### Picking one: worked triage of the eight lines above

207 candidates is a reading list, not a task set. Here is the triage
applied to the eight shown, in order — the criteria are the ones
above, plus two practical ones: the instruction must be writable as a
symptom without dictating the answer, and a hidden test must actually
flip (fail on the parent commit, pass after) for the behavior the
symptom names.

- `7b19cd5f4b` *Move utility functions…* — **no.** A refactor: no
  symptom exists, so the instruction would have to dictate internal
  layout ("move these helpers to `_client.py`"), and the tests moved
  with the code instead of pinning new behavior. Nothing discriminates.
- `5dda2aa306`, `ba2e51215e`, `d293374b66` *urlescape / percent-escaping
  sets* — **no, not first.** These are specification-table changes
  (which characters stay unescaped, `+` for form spaces). A fair
  instruction must state the exact safe sets — then the task is
  transcription — or omit them and grade guessing a WHATWG table.
  They also arrive as a same-week series of three overlapping commits;
  at most one could be picked, and its parent already contains the
  previous step's table.
- `9fd6f0ca66` *Ensure JSON representation is compact* — **no.** Four
  changed source lines; the symptom ("JSON bodies have spaces after
  separators") practically spells the fix. Six test files change, but
  mostly expectation updates. This is the too-easy profile batch 1
  warns about: fine as a regression task, useless for separating
  agent setups.
- `49d74a2e7f` *Clarified error when header value is None* — **no.**
  Two source lines raising a `TypeError` whose exact message the new
  test matches. Either the instruction quotes the message (dictating
  the answer) or the verifier grades wording the agent cannot know.
- `a7092af2fd` *Resolve queryparam quoting* — **maybe, later.** Real
  behavior change with a symptom shape (params that already contain
  `%20` stop being passed through), but it is a design decision —
  "always escape, match browser form behavior" — that the instruction
  would have to legislate, and the commit bundles a second, unrelated
  change (percent-escaping in hosts). Bundled changes make muddy
  tasks: an agent can fix one half and fail for the other.
- `6d852d319a` *Fix client.send() timeout new Request instance* —
  **yes; this is the one §3 scaffolds.** The symptom is reportable
  without naming the cause: a client configured with a timeout does
  not enforce it when you hand `send()` a `Request` you built
  yourself, while `client.get(...)` times out as expected. The cause
  is elsewhere (the timeout is attached on the request-building path,
  which `send()` bypasses), so the symptom undersells it. Plausible
  wrong fixes exist and are catchable: patch only the sync `Client`
  and forget `AsyncClient`; overwrite a timeout the request already
  carries instead of only filling in a missing one; hardcode a
  default instead of using the client's configured value. The commit
  adds one discriminating test
  (`test_async_client_new_request_send_timeout`) that fails on the
  parent and passes after, surrounded by the existing timeout tests
  that must keep passing. Honest risk: at 13 added source lines in
  one file it may still be too easy to discriminate frontier setups —
  it is a good first task and regression test, and calibration, not
  hope, is what would tell. One practical catch to check while
  hand-finishing (§3): that suite's tests need HTTPX's `server`
  fixture, so the verifier environment must be able to provide it.

That is the whole method in miniature: most mined candidates are
rejected, for stated reasons, before any scaffolding happens.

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
solution, the commit's test suites, and `task.toml`. For the candidate
picked in §2:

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

That writes this tree (in this checkout `tasks/` is gitignored, so
`git status` stays clean — treat the tree as private anyway):

```text
tasks/httpx-example/
├── environment/Dockerfile        # agent image, pinned to the parent commit
├── solution/
│   ├── golden.patch              # the original commit's patch (oracle)
│   └── solve.sh                  # applies it; must score 1
├── tests/
│   ├── Dockerfile                # verifier image, separate, no network
│   ├── expected.json             # suites/runner scaffolded; test lists empty
│   ├── grade.py                  # the shared verifier
│   ├── suites/tests/test_timeouts.py   # the commit's test suite, hidden
│   └── test.sh
└── task.toml                     # name, commit/parent, pull_request = 3116
```

The rest is finished by hand — this is the actual task-authoring work,
and the part that must stay private for a real task. (This HTTPX
candidate is public example material, so its checklist is filled in
below; a task you intend to measure with gets the same checklist and
none of the publicity.) Scaffold does not create `instruction.md`,
`alternative/`, or `cheats/`; you write those, and
`tests/expected.json` arrives with its `tests`/`fixed` lists empty.
Filled in for `httpx-example`:

- `instruction.md` — symptom only, issue tone, no cause: *"A client
  configured with a timeout does not enforce it when sending a
  `Request` I built myself: `client.send(httpx.Request('GET', url))`
  waits for a slow response instead of raising a timeout, while
  `client.get(url)` times out as configured. The same happens with
  `AsyncClient`. A timeout set on the request itself should still win
  over the client's."* Note what it names (both clients, per-request
  precedence — behaviors the verifier will check) and what it withholds
  (where timeouts get attached, and that `send()` skips that path).
- `tests/expected.json` — `tests` lists every test that must pass,
  `fixed` the subset that must fail on the parent commit. Here the
  suite is `tests/test_timeouts.py`, so `tests` is its five tests
  (`test_read_timeout`, `test_write_timeout`, `test_connect_timeout`,
  `test_pool_timeout`, `test_async_client_new_request_send_timeout`)
  and `fixed` is just the last one — the discriminating test the
  commit added. Before trusting that, check the suite can run in the
  verifier image at all: these tests take HTTPX's `server` fixture
  (from its `tests/conftest.py`, not scaffolded), so the install
  command and image must provide what the fixture needs, or the
  behavior gets checked with probes instead. A suite that errors on
  setup grades nothing.
- Probes — for the shortcuts the one discriminating test lets through:
  the sync `Client.send()` path (the suite's new test is async-only),
  and a request carrying its own timeout, which must not be
  overwritten by the client's. Each probe is a small behavior check
  written for this task, run through the runner's `driver` file.
- `alternative/solve.sh` — a second correct solution, written a
  different way than the golden patch (for example, filling in the
  missing timeout inline in both `send()` methods instead of through
  a shared helper). Validation refuses to run without it: it proves
  the verifier accepts correct answers it has never seen. It must
  not apply the golden patch, and the hidden tests must not
  reference names only the golden patch introduces unless the
  instruction declares them — validation's local coupling gate
  refuses both before any bench run (see
  [`VALIDATE-CALIBRATE.md`](VALIDATE-CALIBRATE.md)).
- `cheats/<name>/solve.sh` — task-specific plausible-but-wrong
  patches that must score 0, on top of the generic set
  `orl.scaffold.common_cheats(task, target, test)` generates (its
  templates branch on the target/test file extensions — Node/Vitest,
  Python, Go, Java, Rust spellings of the same attacks). For this
  candidate: a sync-only fix (the async discriminating test catches
  it), an unconditional overwrite of the request's timeout (only the
  precedence probe catches it — which is why the probe exists), and a
  hardcoded tiny timeout (the keep-passing tests catch it).
- Every hand-written `solve.sh` needs its executable bit
  (`chmod +x alternative/solve.sh cheats/*/solve.sh`), or Harbor cannot
  run it and validation fails for the wrong reason.

Reference for `expected.json` on any stack: the test-runner command is scaffolded from the target configuration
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

## 4. Validate, then calibrate

With a Docker bench configured (`ORL_BENCH=user@your-docker-host`, agent
credentials in a local vault outside the repo — bench requirements,
vault setup including `orl save-token`, the fixed agent pairs, and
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
attack must be rejected. It is incremental: checks already proven for
the same task digest are read back from evidence instead of re-run
(`--force` overrides, `--repeat N` repeats the deterministic gates when
flakiness is suspected, `--parallel N` sizes how many checks share the
bench). Only then does calibration
against real agents mean anything. Calibration runs three fixed
agent+model pairs today (Claude Code + Sonnet on a subscription
token, Pi + DeepSeek on Radius prepaid quota, Pi + Sonnet on
Anthropic API prepaid billing — an L-shaped design); what each step
does, how attempts are classified and resumed,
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
