# Compiled stacks: Go, Java (Maven/Gradle), Rust

Cache-warming patterns for the compiled-stack runner presets, split
out of the [quickstart](QUICKSTART.md) so its tutorial spine stays
short. Read this when your target is Go, Java, or Rust; Python and
TypeScript/JavaScript targets need none of it. The environment
variables named below are the quickstart's §1 table.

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
  ["Root-package layouts"](QUICKSTART.md#root-package-layouts) in
  the quickstart). The whole package still runs: if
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

