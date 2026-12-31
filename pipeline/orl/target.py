"""Configuration for the repository tasks are mined from.

Defaults are generic. Point the pipeline at a new target with environment
variables, or pass a `Target` explicitly; the Orca case study's values are
kept as the `ORCA` preset and documented in the README.
"""

import json
import os
import shlex
from dataclasses import dataclass


@dataclass(frozen=True)
class Runner:
    """The test-runner command and env scaffold writes into `tests/expected.json`.

    `{files}` expands to the suite files and is always required, or the
    verifier has nothing to judge. `files` says how the verifier translates
    suite paths before expanding: raw `paths` (Vitest, pytest), the packages
    containing them (`go-packages`), the test class names they declare
    (`java-classes`, one comma-joined `-Dtest=` value), repeated Gradle
    `--tests` pairs (`gradle-classes`), or Cargo target selectors
    (`cargo-targets`). `report` says where the verifier reads the
    results back from: the `{report}` file the command writes (required in
    the command for this mode; Vitest JSON or JUnit XML), the command's
    stdout (`stdout`: `go test -json` events or Cargo's text output),
    Surefire's per-class XML under each module's `target/` (`surefire`),
    or Gradle's per-class XML under each project's `build/` (`gradle`).
    See `pipeline/verifier/grade.py`. `driver` names the throwaway test
    file a probe runs through this runner, so it must match what the runner
    collects; `{id}` expands to a random hex string, and only a runner
    whose collected name must equal a name inside the file (a Java public
    class) may omit it, at the cost of a fixed, collision-prone name. Env
    values are written into the task files verbatim: configuration only,
    never credentials.
    """

    command: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()
    driver: str = "{id}.test.ts"
    files: str = "paths"
    report: str = "file"

    def __post_init__(self) -> None:
        if self.files not in ("paths", "go-packages", "java-classes", "gradle-classes", "cargo-targets"):
            raise ValueError(f"unknown runner files translation: {self.files!r}")
        if self.report not in ("file", "stdout", "surefire", "gradle"):
            raise ValueError(f"unknown runner report mode: {self.report!r}")
        if not any("{files}" in arg for arg in self.command):
            raise ValueError("runner command needs a {files} placeholder: "
                             f"{' '.join(self.command)!r}")
        if self.files != "paths" and self.files != "java-classes" \
                and "{files}" not in self.command:
            # These translations expand to several argv entries
            # (--tests pairs, packages, selectors); embedded in one
            # argument they would comma-join into a filter the runner
            # does not understand, instead of failing at scaffold time.
            raise ValueError(
                f"runner command needs a standalone {{files}} argument "
                f"for the {self.files} translation: {' '.join(self.command)!r}")
        if self.report == "file" and not any("{report}" in arg for arg in self.command):
            raise ValueError("runner command needs a {report} placeholder "
                             "(or a stdout/surefire/gradle report mode): "
                             f"{' '.join(self.command)!r}")
        if not self.driver or "/" in self.driver:
            raise ValueError(f"runner driver must be a plain file name: {self.driver!r}")
        for key, value in self.env:
            if not key or "=" in key or "\0" in key or "\0" in value:
                raise ValueError(f"runner env entry cannot reach a process environment: {key!r}")


VITEST_RUNNER = Runner(command=(
    "node", "node_modules/vitest/vitest.mjs", "run",
    "--reporter=default", "--reporter=json",
    "--outputFile.json={report}", "{files}"))

# junit_family=xunit1 is what puts a `file` attribute on each testcase, which
# is how the verifier matches results back to suites, and --rootdir=. (the
# runner's working directory, /app) keeps that attribute relative to /app
# instead of a nested project's rootdir. The cache provider and bytecode
# writes are off because the verifier runs tests as a user that owns
# nothing in /app. A hand-written pytest command needs the same two flags.
PYTEST_RUNNER = Runner(
    command=("python", "-m", "pytest", "-q", "-p", "no:cacheprovider",
             "--rootdir=.", "-o", "junit_family=xunit1",
             "--junitxml={report}", "{files}"),
    env=(("PYTHONDONTWRITEBYTECODE", "1"),),
    driver="test_{id}.py")

# `go test` takes packages, not files, and reports as a JSON event stream
# on stdout, so the verifier translates suite paths to their packages and
# parses stdout. A package runs whole: every test in it must be green at
# the parent commit except the fixed ones, the same assumption the other
# presets make per file. -count=1 defeats the test cache (a cached pass
# would not run the probe driver). The module cache must be readable by
# the verifier's nobody user and populated at image build, because the
# verifier has no network: the QUICKSTART pattern downloads into
# /opt/gomodcache, which this env points at; GOPROXY=off and
# GOTOOLCHAIN=local make a cache miss fail loudly instead of reaching for
# the network. GOCACHE stays under the runner's HOME (/tmp, writable).
GO_RUNNER = Runner(
    command=("go", "test", "-json", "-count=1", "{files}"),
    env=(("GOMODCACHE", "/opt/gomodcache"), ("GOPROXY", "off"),
         ("GOTOOLCHAIN", "local")),
    driver="probe_{id}_test.go",
    files="go-packages",
    report="stdout")

# Surefire takes class names, not files, and writes one JUnit XML per
# class under each module's target/surefire-reports — neither
# -Dsurefire.reportsDirectory nor -Dproject.build.directory redirects it
# (verified against Surefire 3.6.1), so the verifier clears stale reports,
# makes target/ writable by its nobody user, and collects the XML itself.
# -o is offline: dependencies come from the local repository the image
# build warmed (the QUICKSTART pattern uses /opt/m2, world-readable),
# never the network. failIfNoSpecifiedTests=false lets a multi-module
# reactor pass modules that contain none of the named classes; a class
# found in no module still yields no report cases, which fails grading.
# The driver name is fixed because a Java public class must match its
# file name and the author cannot know a random id; authors must not name
# a real suite OrlProbeDriverTest.java.
MAVEN_RUNNER = Runner(
    command=("mvn", "-B", "-o", "-Dmaven.repo.local=/opt/m2",
             "-Dsurefire.failIfNoSpecifiedTests=false",
             "-DfailIfNoTests=false", "test", "-Dtest={files}"),
    driver="OrlProbeDriverTest.java",
    files="java-classes",
    report="surefire")

# Gradle takes one class pattern per --tests flag (no comma list), and
# writes one JUnit XML per class under each project's
# build/test-results/test/ — so the verifier translates {files} to
# repeated --tests pairs, clears stale reports, makes each project's
# build/ (and the root .gradle/) writable by its nobody user, and
# collects the XML itself, like Surefire. A multi-project build applies
# the --tests filter to every project's test task, and a project with
# no matching test fails the build; there is no CLI flag for that, so
# the preset passes an init script the verifier writes before each run
# (grade.py's GRADLE_INIT, failOnNoMatchingTests=false — the equivalent
# of Maven's -Dsurefire.failIfNoSpecifiedTests=false; a class found in
# no project still yields no report cases, which fails grading). A
# custom command layered on this preset must keep the -I flag, and the
# preset command only runs through the verifier, which writes that
# file. --offline: dependencies come from the read-only cache the image
# build warmed (the QUICKSTART pattern copies modules-2 into
# /opt/gradle-ro-cache, world-readable; GRADLE_RO_DEP_CACHE points at
# the directory containing modules-2), never the network, and a cache
# miss fails loudly. GRADLE_USER_HOME is still written to (locks,
# caches, the single-use daemon's registry) even offline, so it lives
# under /tmp where the nobody user can write; --no-daemon keeps no
# daemon alive between runs for the verifier's leftover sweep to kill.
# The driver name is fixed, like Maven's: a Java public class must
# match its file name.
GRADLE_RUNNER = Runner(
    command=("gradle", "--offline", "--no-daemon", "--console=plain",
             "-I", "/tmp/orl-gradle-init.gradle", "test", "{files}"),
    env=(("GRADLE_USER_HOME", "/tmp/orl-gradle-home"),
         ("GRADLE_RO_DEP_CACHE", "/opt/gradle-ro-cache")),
    driver="OrlProbeDriverTest.java",
    files="gradle-classes",
    report="gradle")

# Cargo takes target selectors, not files: an integration suite
# tests/foo_test.rs becomes --test foo_test, a unit suite under src/
# becomes --lib (the whole library's unit tests, like Go's package
# granularity), scoped by --manifest-path to the suites' crate. Stable Cargo has no machine-readable test report (the
# libtest JSON format is nightly-only), so the verifier parses the text
# output's per-target sections and checks its counts. CARGO_HOME must be
# the world-readable registry cache the image build warmed (QUICKSTART
# pattern: /opt/cargo); CARGO_TARGET_DIR keeps build output out of the
# read-only /app tree; offline makes a cache miss fail loudly, and
# --no-fail-fast makes every selected target report, so a nop run
# shows all fixed tests failing, not just the first target's.
CARGO_RUNNER = Runner(
    command=("cargo", "test", "--offline", "--no-fail-fast", "{files}"),
    env=(("CARGO_HOME", "/opt/cargo"), ("CARGO_TARGET_DIR", "/tmp/orl-cargo-target"),
         ("CARGO_NET_OFFLINE", "true"),
         # The official rust image's cargo is a rustup proxy; with a
         # clean env and HOME=/tmp it finds no toolchain without this.
         ("RUSTUP_HOME", "/usr/local/rustup")),
    driver="orl_probe_{id}_test.rs",
    files="cargo-targets",
    report="stdout")

RUNNERS = {"vitest": VITEST_RUNNER, "pytest": PYTEST_RUNNER, "go": GO_RUNNER,
           "maven": MAVEN_RUNNER, "gradle": GRADLE_RUNNER, "cargo": CARGO_RUNNER}


def _runner_from_env(preset: str | None = None) -> Runner | None:
    """ORL_RUNNER picks a preset; ORL_RUNNER_COMMAND / ORL_RUNNER_ENV override it.

    `preset` (the scaffold CLI's --runner) wins over ORL_RUNNER; the custom
    command/env variables still layer on top of whichever preset was picked.
    Unset means no opinion: `Target.runner_for` then guesses from the suites.
    A custom command keeps the preset's env, driver, and files/report modes
    unless ORL_RUNNER_ENV replaces the env;
    ORL_RUNNER_ENV on its own pairs with the Vitest command, so Python targets
    set ORL_RUNNER=pytest alongside it.
    """
    env = os.environ.get
    name = (preset or env("ORL_RUNNER") or "").lower()
    if name and name not in RUNNERS:
        source = "--runner" if preset else "ORL_RUNNER"
        raise ValueError(f"{source} must be one of {sorted(RUNNERS)}, not {name!r}")
    runner = RUNNERS.get(name)
    if command := env("ORL_RUNNER_COMMAND"):
        try:
            split = tuple(shlex.split(command))
        except ValueError as error:
            raise ValueError(f"ORL_RUNNER_COMMAND does not split like a shell line: {error}") from error
        runner = Runner(command=split, env=runner.env if runner else (),
                        driver=runner.driver if runner else VITEST_RUNNER.driver,
                        files=runner.files if runner else "paths",
                        report=runner.report if runner else "file")
    if runner_env := env("ORL_RUNNER_ENV"):
        try:
            parsed = json.loads(runner_env)
        except ValueError as error:
            raise ValueError(f"ORL_RUNNER_ENV is not valid JSON: {error}") from error
        if not isinstance(parsed, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
            raise ValueError("ORL_RUNNER_ENV must be a JSON object of string values")
        base = runner or VITEST_RUNNER
        try:
            runner = Runner(command=base.command, env=tuple(sorted(parsed.items())),
                            driver=base.driver, files=base.files, report=base.report)
        except ValueError as error:
            raise ValueError(f"ORL_RUNNER_ENV: {error}") from error
    return runner


@dataclass(frozen=True)
class Target:
    repo_url: str = "https://example.com/target.git"
    namespace: str = "target"
    base_image: str = "node:24-bookworm"
    app_user: str = "node"
    install_command: str = "npm ci --ignore-scripts || npm install --ignore-scripts"
    # Extra verifier-image setup, e.g. a writable temp dir for the test runner.
    verifier_setup: str = "install -d -m 1777 /tmp/task-temp"
    # ".git" matters for root-package tasks (#38), whose artifact is the
    # whole tree: the agent's VCS history is never source and can dwarf
    # the submission. The verifier prunes it again when walking.
    artifact_excludes: tuple[str, ...] = (
        ".git", "node_modules", "__pycache__", "*.test.*", "*.spec.*", "test_*.py", "*_test.py",
        "*_test.go", "*_test.rs", "*/tests/*.rs", "Test*.java", "*/Test*.java", "*Test.java", "*Tests.java", "*TestCase.java",
        "*.class", "*.test", "target", "*/target", "build", "*/build",
        ".gradle", "*/.gradle")
    # None: guess from the scaffolded suites (see runner_for).
    runner: Runner | None = None

    def runner_for(self, suites: list[str]) -> Runner:
        """The configured runner, or a guess from the suites' stack.

        All-Python suites get pytest, all-Go the go preset, all-Java Maven
        (a Gradle target sets ORL_RUNNER=gradle explicitly: the suites
        alone cannot tell the two Java build tools apart), all-Rust
        Cargo; anything mixed or unknown keeps the historical Vitest
        default, so configure those targets explicitly.
        """
        if self.runner is not None:
            return self.runner
        if suites and all(suite.endswith(".py") for suite in suites):
            return PYTEST_RUNNER
        if suites and all(suite.endswith("_test.go") for suite in suites):
            return GO_RUNNER
        if suites and all(suite.endswith(".java") for suite in suites):
            return MAVEN_RUNNER
        if suites and all(suite.endswith(".rs") for suite in suites):
            return CARGO_RUNNER
        return VITEST_RUNNER

    @classmethod
    def from_env(cls, runner_preset: str | None = None) -> "Target":
        """Generic defaults, overridden by ORL_* environment variables.

        `runner_preset` is an explicit preset name (the scaffold CLI's
        --runner) and wins over ORL_RUNNER; see `_runner_from_env`.
        """
        env = os.environ.get
        return cls(
            repo_url=env("ORL_TARGET_REPO", cls.repo_url),
            namespace=env("ORL_TASK_NAMESPACE", cls.namespace),
            base_image=env("ORL_BASE_IMAGE", cls.base_image),
            app_user=env("ORL_APP_USER", cls.app_user),
            install_command=env("ORL_INSTALL_COMMAND", cls.install_command),
            verifier_setup=env("ORL_VERIFIER_SETUP", cls.verifier_setup),
            runner=_runner_from_env(runner_preset),
        )


# The first case study. Use these values (or the matching ORL_* variables)
# to reproduce the Orca task images exactly.
ORCA = Target(
    repo_url="https://github.com/stablyai/orca",
    namespace="orca",
    base_image="node:24.24.0-bookworm@sha256:94e2ee3f505eff24c7ce2b866a6df9285f9652c42c9beefd1070ec3effc13e1f",
    app_user="node",
    install_command="pnpm install --frozen-lockfile && pnpm store prune",
    verifier_setup="install -d -m 1777 node_modules/.vite-temp node_modules/.cache",
    runner=Runner(
        command=("node", "node_modules/vitest/vitest.mjs", "run",
                 "--config", "config/vitest.config.ts",
                 "--reporter=default", "--reporter=json",
                 "--outputFile.json={report}", "{files}"),
        env=(("ORCA_VITEST_ISOLATE_EVERY_FILE", "1"),)),
)
