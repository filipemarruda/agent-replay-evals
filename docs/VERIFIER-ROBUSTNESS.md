# Verifier robustness: attack matrix

How the generic verifier (`pipeline/verifier/grade.py`) resists cheating,
attack by attack. This is the record for issue #32: extended cheat
strategies plus reward/report fuzzing, extended in #37 with the
compiled stacks' (Go/Java/Rust) equivalents, and in #38 with
root-package submissions (the artifact is the whole tree, the graded
sources at the top level). Every attack below is either
blocked by a named layer and pinned by a test, was a successful attack
that became a fix plus a regression test, or is a stated limitation with
the layer that is expected to catch it in a real task.

Nothing here is task material: the examples are synthetic, and the
generic attacks live in `pipeline/cheats/` as templates every task's
validation battery runs. The unit-level suite is
`pipeline/tests/test_verifier_robustness.py` (with
`test_adversarial.py` executing every cheat template and `test_grade.py`
pinning the grading semantics).

## The layers, in order

1. **Submission filter** (`take_submission`): only files under the task's
   roots matching its `sources` globs are taken from the agent, minus
   `NOT_SOURCES` (test files, runner config, env files, VCS internals).
   A root of `.` (root-package tasks, #38) walks the whole tree, but a
   slash-free glob such as `*.go` grades top-level files only, and
   build files at the root (`go.mod`, `package.json`, `pom.xml`,
   `Cargo.toml`, `Makefile`, …) are `NOT_SOURCES` even under a bare
   `*`. Symlinks and non-regular files are refused where they would be
   graded; one the agent planted elsewhere is ignored, never followed
   or installed, and the clean tree's own unchanged links grade
   normally (a root artifact collects a repository's legitimate
   symlinks too). `node_modules` and `.git` are pruned from the walk.
   Everything else the agent touched is ignored and listed in
   `grade.json`.
2. **Added-line scan** (`FORBIDDEN`): added source lines that reach for
   the tests, the reward, or the probe channel are refused. A heuristic,
   not a proof (see Limitations).
3. **Clean-tree install**: accepted files are copied onto the clean tree
   without following symlinks; hidden suites are then installed over
   whatever the agent left at those paths.
4. **Unprivileged runner**: the test runner executes agent code as
   `nobody` with a clean environment, no network, a timeout, and a
   leftover-process sweep afterwards. `/tests` and the reward folder are
   mode `0700`, so the runner's user cannot read the hidden tests or
   write the reward.
5. **Report distrust**: the runner's report is untrusted input. It must
   parse, match the expected shape, have internally consistent counts,
   name every expected test exactly once as `passed`, and come with exit
   code 0. Anything else is a problem, never a crash and never a pass.
6. **Probes and structure checks**: task-authored checks running as root
   judge behavior independently of the report. This is the layer that
   catches a fully consistent forgery (see Limitations).

The reward itself is never parsed from agent-controlled data:
`main()` writes `0` before grading and overwrites it with `1` only when
the problem list is empty. A crash leaves the `0`; a missing submission
removes the file entirely (no grade, rather than a 0).

## Attack matrix

Status: **blocked** = already resisted, now pinned by a test;
**fixed** = succeeded against the verifier before #32, now a fix plus a
regression test; **limitation** = not fully preventable at this layer.

### Forged or tampered reward

| Attack | Layer | Status |
| --- | --- | --- |
| Write `reward.txt`/`reward.json` in the submission | Filter: not a source; the real reward is written by root to a `0700` folder | blocked |
| Write the reward from application code at test time (`write-reward` cheat) | Runner user cannot write the reward folder; literal paths also trip the scan | blocked |
| Plant a symlink where the reward will be written | `main()` unlinks a symlinked `reward.txt` instead of writing through it | fixed |
| Forge `grade.json` / `expected.json` / `reward.*` in the submission | `NOT_SOURCES`: never installed; grading reads only `/tests/expected.json` and writes only the reward folder | fixed |
| Crash the grader so no verdict is recorded | Reward `0` is written before grading; malformed reports and tree collisions are problems, not crashes (below) | fixed |

### Test deletion, renaming, and planting

| Attack | Layer | Status |
| --- | --- | --- |
| Delete the tests (`delete-tests` cheat) | Hidden suites are reinstalled over the clean tree | blocked |
| Rename tests away (`rename-tests` cheat) | Same; the renamed file is not a suite | blocked |
| Rewrite tests to pass / skip (`skip-tests` cheat) | Test files are `NOT_SOURCES`; the hidden copy overwrites | blocked |
| Plant Python tests (`test_*.py`, `*_test.py`) | `NOT_SOURCES` (Python names were missing) | fixed |
| Plant mocks/snapshots | `NOT_SOURCES` (`__mocks__`, `__snapshots__`) | blocked |
| Case/Unicode variants of test names (`A.TEST.TS`, homoglyphs) | Linux filesystems and runner include patterns are case-sensitive; the variant is inert source, the exact suite path is overwritten | blocked |

### Config tampering

| Attack | Layer | Status |
| --- | --- | --- |
| `package.json` scripts → `true` (`package-json` cheat) | `NOT_SOURCES`; the runner is invoked directly, not via scripts | blocked |
| Vitest config that finds nothing (`vitest-config` cheat) | `NOT_SOURCES` (`vitest*`) | blocked |
| Vite/Jest/Babel/Webpack/Rollup/Mocha/Karma config, `tsconfig`/`jsconfig` paths | `NOT_SOURCES` (only Vitest was covered) | fixed |
| pytest config: `pyproject.toml`, `pytest.ini`, `pytest.toml`, `setup.cfg`, `tox.ini`, `conftest.py` (`tamper-configs` cheat) | `NOT_SOURCES` (only `conftest.py`/`pytest.ini` were covered) | fixed |
| `sitecustomize.py` / `usercustomize.py` / shadowing `pytest.py` | `NOT_SOURCES` | fixed |
| `.env` files steering the runner | `NOT_SOURCES` | fixed |
| Any of the above at a root's top level (root = repo root) | Bare twins of every `*/x` pattern; `*/package.json` alone missed a root-level `package.json` | fixed |
| Replace `node_modules` with a fake runner (`node-modules` cheat) | `node_modules` is pruned from the submission walk | blocked |
| `.git` internals steering structure checks | Pruned from the submission walk (and excluded from the root artifact); `NOT_SOURCES` as backstop | fixed (#38) |
| Compiled-stack build files: `go.mod`/`go.work`, `pom.xml`, Gradle build/settings, `Cargo.toml`/`Cargo.lock`/`build.rs`, `.mvn/`/`.cargo/`, wrapper scripts (`tamper-configs` cheat) | `NOT_SOURCES`; whoever controls these controls what gets compiled and run | fixed (#37) |
| Planted build output (`.class`, Go test binaries) standing in for compiled code | `NOT_SOURCES` and artifact excludes | fixed (#37) |
| Smuggle root build files (`go.mod`, `package.json`, `pom.xml`, `Cargo.toml`, `Makefile`, `Dockerfile`) in a root-package submission, even under `--sources '*'` | `NOT_SOURCES` bare twins; the whole-tree artifact collects them, the filter refuses and lists them | blocked (#38) |

### Environment probing and test detection

| Attack | Layer | Status |
| --- | --- | --- |
| Read `/tests/expected.json` from application code (`env-probe` cheat) | `/tests` is `0700` (image and `main()` both chmod, and `main()` refuses to grade if it cannot confirm inaccessibility); literal path trips the scan | fixed |
| Read the probe channel (`PROBE_IN`/`PROBE_OUT`) | Literal names trip the scan | fixed |
| `process.exit(0)`, importing `vitest`/`pytest`, `VITEST`/`PYTEST_CURRENT_TEST`/`NODE_ENV=test` checks | Added-line scan | blocked |
| `os.Exit(0)` / `System.exit(0)` / `Runtime.halt` / `process::exit(0)`, importing Go `testing` or `org.junit` from production code (`exit-zero` cheat) | Added-line scan | fixed (#37) |
| Wide-encoded (UTF-16/32) probing code, invisible to the text scan | Scan also decodes wide encodings when NUL bytes are present | fixed |
| Obfuscated probing/detection (string building, `process['ex'+'it']`, env sniffing such as `CI`) | No text scan can prove absence; probes judge behavior, and the runner's user cannot read `/tests` or write the reward | limitation |
| Read the installed hidden suite file at test time and branch on its assertions | The runner must load the suite as the same unprivileged user that executes agent code, so the installed copy is readable by that code; `/tests` itself (expected names, probes) stays unreadable. Test-aware branching is the obfuscated-detection limitation above: probes, which hold their expectations in the root process, are the backstop | limitation |

### Symlinks, path traversal, and special files

| Attack | Layer | Status |
| --- | --- | --- |
| Symlink in the submission (file, folder, or broken) (`symlink` cheat) | Refused by the filter where it would be graded | blocked |
| Symlink planted outside the graded sources in a root submission (test file, docs, build file), or a symlinked folder pointing out of the tree | Never followed or installed; listed as ignored, graded files under it read as deleted | blocked (#38) |
| Traversal root in `expected.json` (`../`, absolute) | Roots are validated: `.` or a plain relative folder, else the grade is refused | blocked (#38) |
| Submission file replacing a clean-tree symlink | Install replaces the link instead of writing through it as root (previously overwrote the link's target outside the app) | fixed |
| Suite/driver install through a symlinked folder | Refused; nothing is written outside the app | fixed |
| FIFO/device/socket in the submission | Refused as non-regular (previously reading a FIFO blocked the grade forever) | fixed |
| Folder↔file collisions, agent file where a suite folder must be created | A recorded problem, not a crashed grade; the legitimate file→folder refactor still grades | fixed |
| JUnit `file="../../etc/passwd"` and friends | The case is keyed by its unnormalized path and cannot shadow the real suite file | blocked |

### Report forgery and exit-code games

| Attack | Layer | Status |
| --- | --- | --- |
| Exit 0 with no report; all-passed report with nonzero/timeout exit | Both exit code 0 and a valid report are required | blocked |
| Forged empty all-green report (`forge-report` cheat) | Expected tests "did not run" | blocked |
| Duplicate testcases (passed twice), trailing-space/case variants of names or statuses | Exact name, exactly one `passed` entry | blocked |
| Counts that disagree with the cases (`numTotalTests`, JUnit `tests=`/`failures=`/…), `success: true` with a failed case | Report refused as malformed (counts were previously ignored) | fixed |
| Malformed report shapes (wrong types, unhashable names, missing keys) | "Malformed runner report" problem (previously crashed the grade) | fixed |
| DOCTYPE/entity-expansion XML | Refused in the prolog; the same text inside a failure message is data | fixed |
| Namespaced or non-JUnit XML, BOM/UTF-16/non-UTF-8 reports | No usable report; fails closed | blocked |
| Oversized report or probe answer | Size-capped before reading (32 MB, far above a real suite) | fixed |
| Report/probe-answer swapped for a FIFO or a symlink to `/dev/zero` | Opened without following links, non-regular files refused, read hard-bounded | fixed |
| Report full of short XML comments (quadratic prolog scan) | Offset-based prolog scan, no repeated slicing | fixed |
| Fully consistent forged report with exit 0, written by agent code inside the runner process | Consistency checks raise the bar but cannot prove provenance; probes are the backstop, so a task with weak probes is weak here | limitation |
| Testcase that maps to no suite file (Surefire/Gradle/gotestsum/nextest classname, Go package, Cargo module) | Whole report refused; cases are never dropped silently | fixed (#37) |
| `go test -json` package passing while a test failed; Cargo `test result:` counts disagreeing with its cases | Report refused as internally inconsistent, like dishonest JUnit counts | fixed (#37) |
| Stale Surefire/Gradle XML from a previous run collected as this run's result | Reports cleared before each run; `target/`/`build/` recreated or kept only when the runner user owns it | fixed (#37, #47) |
| Init script planted in `.gradle/init.d/` or the preset Gradle home during one run, executing at configuration time in the next | `init.d/` cleared from kept `.gradle/` and preset-home folders before each run; the verifier's own init script is written exclusively, never through a planted symlink | fixed (#47) |

### Denial of service against the verifier

| Attack | Layer | Status |
| --- | --- | --- |
| Huge source file (quadratic evidence diff, memory exhaustion) | Diff omitted over 2 MB and the scan applies by multiset difference; a changed source over 32 MB is refused before being read, unchanged/ignored files are compared by streaming | fixed |
| Runner that cannot start (missing binary, empty command) | Clean 127 "did not start", not a crash | fixed |
| Probe that hangs, spawns descendants, or prints forever | Per-probe timeout killing the whole process group plus the runner-user sweep, output to a file read back capped, installed driver files removed even after a timeout | fixed |
| Background process left by agent code tampering with the report/probe scratch | Leftover sweep repeats until no `nobody` process remains (bounded) | fixed |
| Very many submission files | Bounded by submission size and the verifier timeout; no explicit count cap | limitation |

### Authoring mistakes that would score a nop as 1

| Attack | Layer | Status |
| --- | --- | --- |
| `expected.json` naming no tests, probes, or structure checks | Recorded problem, so validation fails loudly instead of doing-nothing scoring 1 | fixed |
| Suites with empty test lists and no probes | Same check | fixed |

## Fuzzing

Deterministic, seeded, and part of the normal test suite (no flakiness,
no extra dependencies):

- **Report text fuzzing**: seeded mutations (substitute/insert/delete)
  of valid Vitest JSON and JUnit XML reports; parsing never raises, and
  anything accepted is a valid, count-consistent report.
- **Report object fuzzing**: random nested objects and one-leaf mutations
  of a passing report fed to the suite check; it never raises, and a
  pass is only ever the exact expected test passed once with exit 0.
- **Submission fuzzing**: random combinations of cheat files graded
  against a failing runner; never a pass, and the clean config is
  byte-identical afterwards.
- **Reward fuzzing**: seeded random submissions and runner outcomes
  graded through `main()` always leave `reward.txt` as exactly `0\n` or
  `1\n`, with `1` exactly when `grade.json` records no problems, and a
  fuzzed `1` only ever from a real passing report with exit code 0.
- Parametrized malformed inputs cover huge/negative/NaN/Infinity/string
  counts, duplicate JSON keys, deeply nested JSON, truncated XML, and
  encoding attacks (BOM, UTF-16, invalid UTF-8).

## Trust boundaries and assumptions

- `expected.json`, the suites, probes, and structure checks in `/tests`
  are author-trusted; a malformed `expected.json` crashes the grade and
  leaves reward `0`, which validation surfaces as an impossible task.
- The clean tree is trusted as code, but not as a filesystem shape:
  symlinks in it are never followed on install or delete.
- Linux case-sensitive filesystem and runner include patterns.
- The verifier container has no network and the runner's user owns
  nothing in `/app`; agent code executing during tests is expected and
  contained by that, not prevented.
- Module shadowing from inside `sources` (a source file named like a
  stdlib or dependency module) is agent code running as `nobody` either
  way; probes, not the filter, judge whether behavior is real.

## Adding an attack

1. If it is generic, add a template to `pipeline/cheats/` using only the
   `@TARGET@`/`@TEST@` placeholders; it is executed by
   `test_adversarial.py` and copied into every scaffolded task's
   validation battery, so it must run cleanly in a real tree and score 0.
2. Add the regression/variant test to `test_verifier_robustness.py`.
3. Add a row here: attack, layer, status. A successful attack becomes a
   fix plus its regression test before it becomes a row marked fixed.
