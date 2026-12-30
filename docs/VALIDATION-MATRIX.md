# Validation matrix: the pipeline across languages and repo sizes

The Orca case study is TypeScript, the second-repo validation
([`VALIDATION-SECOND-REPO.md`](VALIDATION-SECOND-REPO.md)) is Python.
This report repeats the end-to-end loop — mine, scaffold one real
candidate, run the gates — on three more public repositories, one per
language family the pipeline claims to handle, at three sizes. The
generated tasks stay out of this repository (eval integrity); only
aggregate results and timings are published. No candidate details,
instructions, solutions, or verifier contents are included.

## Repositories

Chosen to be well known, actively maintained, and small enough to clone
and gate on one machine; deliberately *not* chosen to flatter the
pipeline's defaults (two of the three need target configuration, and one
keeps its core package where the pipeline cannot grade it — see below).

| Repository | Language | Size at HEAD | HEAD |
|---|---|---|---|
| [zustand](https://github.com/pmndrs/zustand) | TypeScript | 101 tracked files, 35 TS/TSX files (313 KiB) | `6fd8b3920f` (2026-12-24) |
| [gin](https://github.com/gin-gonic/gin) | Go | 136 tracked files, 105 Go files (734 KiB) | `83c3daf634` (2026-12-27) |
| [gson](https://github.com/google/gson) | Java | 320 tracked files, 271 Java files (2,095 KiB) | `e44a74aa31` (2026-12-15) |

Clones were shallow and partial (`--depth 1000 --filter=blob:none`);
mining examined the 800 most recent non-merge commits of each, the same
window as the HTTPX validation. Everything ran locally on one Linux VM
(no Docker available on it): Node 24, Go 1.27.5, Temurin JDK 21 +
Maven 3.9.9, pnpm 11.3.0. Install timings are cold-cache (empty pnpm
store, Go module cache, and Maven local repository).

The zustand row is reproducible in one command —
`uv run --directory pipeline orl reproduce` re-runs it at the pinned
revision above and compares counts and gate outcomes with this report
([`REPRODUCE.md`](REPRODUCE.md)). Its candidate is selected by a
deterministic rule rather than by hand, since this report does not
identify the original, so the gated candidate may differ; the gin and
gson rows are not yet one-command reproducible.

## The matrix

One candidate per repository was scaffolded and gated: in each case a
small tested fix (one source file, one test file), chosen for unit-test
simplicity. Gates ran on the parent tree with the candidate's hidden
tests installed, using each project's own test runner: **nop** (do
nothing — the new tests must fail), **oracle** (apply the scaffolded
golden patch — they must pass), and a **plausible-but-wrong patch** (author-written, fixes the headline
symptom only — it must be rejected; this is a cheat-class check, not
the validation battery's `alternative` gate, which is a second
*correct* solution scoring 1 and was not run here). A cheat check additionally verified, through the
verifier's own submission filter (`grade.take_submission`), that a
submission rewriting the test file is ignored and leaves the clean tree
untouched.

| Stage | zustand (TS) | gin (Go) | gson (Java) |
|---|---|---|---|
| Candidates mined, generic defaults | 31 | 1 | 0 |
| Candidates mined, configured | 31 (no config needed) | 21 | 113 |
| Mine 800 commits | ~0.1 s | ~0.1 s | ~0.1 s |
| Scaffold one candidate | ~0.3 s | ~0.3 s | ~0.4 s |
| Environment setup (cold) | 48 s (pnpm install) | 34 s (`go mod download`) | offline prefetch, see note † |
| Gate: nop → fail ✔ | 4.1 s | 96 s (first build) | 56 s |
| Gate: oracle → pass ✔ | 1.9 s | 2.8 s | 73 s |
| Gate: oracle, whole suite file/package/class | 1.6 s | 0.9 s | 18 s |
| Gate: plausible-but-wrong (cheat-class) → rejected ✔ | 1.6 s | 1.4 s | 68 s |
| Cheat: test-file rewrite ignored ✔ | ✔ | ✔ | ✔ |
| Manual adjustments | target config only | path filter + target config; subpackages only | subject/path filters + target config |

† Java could not reach Maven Central from this sandbox at all (its
egress proxy rejects Java's HTTP client, and direct TCP is denied), so
gson's dependencies were prefetched into a local Maven repository with
a Python script and Maven ran offline. That prefetch took ~11 minutes
of iterative artifact resolution and says nothing about gson or the
pipeline; on a normal machine it is part of the first Maven run. The
gson gate times are likewise dominated by Maven lifecycle work
(compile, ProGuard test-class obfuscation, Surefire) around two tests
that themselves run in ~0.1 s.

Mining and scaffolding are seconds everywhere, as on HTTPX. The machine
time is environment setup — dependency installation, cold — and it
scales with the ecosystem, not with the pipeline. The human time is
still authoring judgment, which this matrix does not measure.

## Per-repository notes

### zustand (TypeScript): the defaults just work

Conventional-commit subjects with PR references, `src/` layout, Vitest:
the shape the defaults were built for, in a repository that is not
Orca. Mining needed no configuration (31 candidates, 29 of them
fixes), scaffolding produced a Vitest runner and copied the suite, and
the only manual settings were the target's identity (repo URL,
namespace, base image, pnpm install command). This is the control row:
a second TypeScript repository behaves like the first.

### gin (Go): subpackages mine and gate; the core package was out of reach

Gin keeps its core package at the repository root and subpackages
(`binding/`, `render/`, `codec/`, …) below it. With
`ORL_PATH_FILTER` narrowed to the subpackages, mining found 21
candidates and the gated candidate behaved exactly as required. But
that filter is a workaround, not a configuration choice: counting all
Go paths, the same 800 commits contain 99 small tested candidates, 78
of which touch a root-level source file — and root-level sources
could not be graded, because `orl scaffold --sources` required a
top-level folder (it becomes the artifact root) and the verifier
treated roots as directories. Most of gin was therefore unmineable *as
tasks* until that was fixed; filed as
[#38](https://github.com/filipemarruda/agent-replay-evals/issues/38).
*Update:* #38 has landed — a slash-free `--sources '*.go'` grades the
root package (artifact root `.`, the whole tree collected through
`/submission`, build files at the root refused by the verifier's
filter), and the default mining filter counts root-level sources. On
the same clone and 800-commit window, default mining now finds 73
candidates (the root-package ones; subpackages still need a configured
filter), a root+binding/render/codec filter finds 98, and counting
every Go path finds the 99 measured above. A root-package candidate
was scaffolded (`*.go`, roots `["."]`, Go preset, ~0.2 s) and gated
locally through the verifier: nop fails on the fixed tests (3.4 s),
oracle passes (2.7 s), a cheat smuggling a rewritten `go.mod`,
`package.json`, and test file is ignored and fails (2.6 s), and an
`os.Exit(0)` helper at the root is refused by the added-line scan.
Warm module/build caches; the runner was scoped with `-run` to the
fixed test, because `go test` runs the root package whole and
unrelated gin tests write into the working directory and bind unix
sockets, which cannot pass as the verifier's unprivileged user in a
read-only `/app` — a package-granularity caveat, documented in the
QUICKSTART, not a root-layout one.

### gson (Java): configuration, not code — once test files are recognized

Gson subjects are plain sentences ending in a PR reference and its
code lives in a Maven module (`gson/src/main/java/…`), so mining
needed `ORL_SUBJECT_PATTERN` and `ORL_PATH_FILTER`, exactly the HTTPX
pattern. With those two overrides: 113 candidates. The gated candidate
passed the same battery through Maven/Surefire. What did *not* work
out of the box is below — it was a pipeline bug, not configuration.

## Bugs found, fixed in the same change

Scaffolding the Go and Java candidates exposed a silent failure that
mining alone would never have caught:

- **Scaffold recognized only JS/Python test names.** For Go
  (`*_test.go`) and Java (`*Test.java`) candidates it copied **zero**
  suites into `tests/suites/` and wrote an empty `suites` list into
  `expected.json` — and an empty suites list grades **1 for doing
  nothing**, because the verifier has nothing to run. Worse, when the
  `--sources` glob also matched the test file (e.g. `render/*.go`),
  the hidden tests were included in `solution/golden.patch`.
- **Mining's default test pattern had no Java convention**, so a Java
  repository whose layout and subjects already matched still mined
  zero candidates without an `ORL_TEST_PATTERN` override.
- **The verifier's `NOT_SOURCES` had no Go/Java/Rust test names**, so
  a submission could carry test files of those stacks past the
  submission filter (the hidden suites are reinstalled over them, but
  *new* test files in a package the runner executes wholesale are a
  real surface).

All three are fixed here, with regression tests: scaffold copies
`*_test.go` / `*_test.rs` / `*Test.java` / `*Tests.java` suites and
keeps them out of the golden patch, mining recognizes `*Test.java` by
default, `NOT_SOURCES` and the artifact excludes cover the same names,
and `orl scaffold` now warns when `expected.json` ends up with no
suites instead of reporting plain success.

## Gaps filed as follow-ups

- **No Go/Java runner preset, and the verifier's report parser is
  pytest-shaped** ([#37](https://github.com/filipemarruda/agent-replay-evals/issues/37)).
  Scaffolded Go/Java tasks still get the Vitest runner guess unless
  the author hand-writes `ORL_RUNNER_COMMAND`; `{files}` expands to
  suite file paths, while `go test` wants packages and Surefire wants
  class names; and Surefire's JUnit XML carries neither the `file`
  attribute nor a Python module for the parser to map testcases back
  to suites, so they would be silently dropped. Until this lands, the
  Go/Java rows prove mine → scaffold → local gates, not the Harbor /
  Docker-bench verifier path. *Update:* #37 has landed — `go`,
  `maven`, and `cargo` presets with `{files}` translation (packages,
  class names, Cargo target selectors), report parsing for
  `go test -json`, Surefire/gotestsum/cargo-nextest JUnit XML, and
  Cargo text output, unmappable testcases failing loudly instead of
  being dropped, and anti-cheat parity for the compiled stacks. The
  gin and gson candidates above were re-scaffolded with the presets
  and re-gated locally through the verifier itself (gin: nop fails,
  oracle passes, 72 s cold-cache / 2.6 s warm; gson: nop fails on the
  fixed tests and the oracle's suite passes 28/28, ~72 s per gate —
  but the reactor still exits nonzero offline because a sibling
  module's plugin was missing from the prefetched cache, which is
  exactly the warm-the-whole-reactor caveat in [`COMPILED-STACKS.md`](COMPILED-STACKS.md)). Gradle remains unpreset
  ([#47](https://github.com/filipemarruda/agent-replay-evals/issues/47)),
  and the Docker-bench path for these images is still unproven.
- **Root-package layouts** ([#38](https://github.com/filipemarruda/agent-replay-evals/issues/38)),
  as above: gin's core, and by extension cobra, echo, testify, zap.
  *Update:* landed; see the gin note above for the re-mined counts and
  the root-package gate. The Docker-bench/Harbor collection of the
  whole-tree artifact is still unproven, like the Go/Java images.
- **Mining requires a PR reference in the subject**
  ([#39](https://github.com/filipemarruda/agent-replay-evals/issues/39)).
  Mining-only spot checks in the same 800-commit window, with filters
  configured, underline it: zod (TypeScript) yielded 175 candidates
  and echo (Go, `middleware/` only) 31, but jsoup (Java) yielded 9
  and testify (Go) 20, mostly from older history — both projects
  commit directly without the `(#N)` suffix, so the subject filter,
  not the history, is the constraint. zap yielded 1 subpackage
  candidate: its recent history is mostly root-package and
  dependency-bump commits. *Update:* #39 has landed — the PR reference
  is optional. The default pattern mines conventional-commit subjects
  without the suffix (the kind is the filter; zustand's row above is
  unchanged at 31 candidates, 29 fixes, re-mined on the same clone),
  a configured pattern may capture the number optionally
  (`^.*?(?:\(#(\d+)\))?$`) or have no capture group at all (the
  explicit no-PR mode), and `Candidate.pull_request` is `int | None`.
  Re-mining the same jsoup/testify clones and 800-commit window with
  the same path/test filters and only the subject pattern changed:
  jsoup 9 → 49 candidates (40 with no PR) and testify 20 → 196 (176
  with no PR); the no-group pattern yields the same counts with every
  PR recorded as absent. Mining stayed in the same order of magnitude
  (`git log` ~0.05–0.06 s, selection ~8–12 ms median, single machine).
  `orl mine` prints `no PR` in the PR column, scaffolded `task.toml`
  omits `pull_request` with a comment recording the absence, and the
  results report links the commit instead of a PR. The cost is triage
  context: no PR link to read, every plain-subject candidate's kind is
  `change`, and the commit itself is the ground truth. Noise stayed
  low in these two histories (1 of testify's 196 and 0 of jsoup's 49
  have a docs/CI/release-like subject; the small, tested, source-only
  filters still do that work), but 196 candidates is a longer hand
  triage than 20.

## Limitations of this validation

- Gates ran **locally**, not through Harbor on a Docker bench: no
  container isolation, no agent attempts, no calibration. For
  zustand the scaffolded runner is the real Vitest preset; for gin
  and gson the gates originally used each project's native runner
  directly, because no preset existed yet — since #37 landed, both
  were re-gated through the scaffolded presets and the verifier
  (see the update under Gaps), still locally. This proves the gate
  *logic* (nop fails, oracle passes, wrong-but-plausible is
  rejected) on three stacks; it does not prove the bench path for
  Go/Java images.
- The second-correct-solution (`alternative`) gate was not run; only
  the oracle proves a correct patch scores 1 here.
- One candidate per repository, chosen for unit-test simplicity.
  Candidates with fixtures, generated code, or multi-module builds
  would exercise more of the environment and likely surface more
  setup gaps.
- The plausible-but-wrong patches were author-written for this report;
  their rejection shows the hidden tests
  discriminate, not that every plausible wrong patch is caught. The
  generic anti-cheat templates are covered by the adversarial
  verifier suite in CI; here only the test-rewrite cheat was checked
  per stack, through `take_submission`, not against a Docker image.
- Timings are one machine, cold caches, single runs. They are
  orders of magnitude for budgeting, not benchmarks.

## Verdict

The pipeline's machinery — mining, scaffolding, gate logic — runs on
TypeScript, Go, and Java repositories it was not built for, in seconds
plus dependency-install time. The defaults carry the first case
study's shape (zustand needed nothing; gin and gson needed the
documented configuration), and the matrix earned its keep by finding
one silent, score-corrupting bug class (unrecognized test files →
empty suites → free 1, hidden tests in the golden patch) that neither
the Orca batch nor the HTTPX validation could have surfaced. Runner
presets and report parsing for Go/Java (and Rust) have since landed
(#37), as has root-package grading (#38); what remains stack-specific
work, now filed: a Gradle preset (#47). Mining histories without PR
references has also landed (#39, see the update under Gaps). Budget
authoring and calibration, as before — and, for a new stack, one
matrix row like this before promising a batch.
