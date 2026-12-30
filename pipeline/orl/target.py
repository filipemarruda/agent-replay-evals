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

    `{report}` expands to the report path the verifier reads back, `{files}`
    to the suite files; both placeholders are required, or the verifier has
    nothing to judge. The report may be a Vitest JSON report or a pytest
    JUnit XML report (see `pipeline/verifier/grade.py`). `driver` names the
    throwaway test file a probe runs through this runner (`{id}` is random),
    so it must match what the runner collects. Env values are written into
    the task files verbatim: configuration only, never credentials.
    """

    command: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()
    driver: str = "{id}.test.ts"

    def __post_init__(self) -> None:
        if "{files}" not in self.command or not any("{report}" in arg for arg in self.command):
            raise ValueError("runner command needs {files} and {report} placeholders: "
                             f"{' '.join(self.command)!r}")
        if "{id}" not in self.driver or "/" in self.driver:
            raise ValueError(f"runner driver needs an {{id}} placeholder and no path: {self.driver!r}")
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

RUNNERS = {"vitest": VITEST_RUNNER, "pytest": PYTEST_RUNNER}


def _runner_from_env(preset: str | None = None) -> Runner | None:
    """ORL_RUNNER picks a preset; ORL_RUNNER_COMMAND / ORL_RUNNER_ENV override it.

    `preset` (the scaffold CLI's --runner) wins over ORL_RUNNER; the custom
    command/env variables still layer on top of whichever preset was picked.
    Unset means no opinion: `Target.runner_for` then guesses from the suites.
    A custom command keeps the preset's env unless ORL_RUNNER_ENV replaces it;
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
                        driver=runner.driver if runner else VITEST_RUNNER.driver)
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
                            driver=base.driver)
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
    artifact_excludes: tuple[str, ...] = (
        "node_modules", "__pycache__", "*.test.*", "*.spec.*", "test_*.py", "*_test.py",
        "*_test.go", "*_test.rs", "Test*.java", "*/Test*.java", "*Test.java", "*Tests.java", "*TestCase.java")
    # None: guess from the scaffolded suites (all-Python -> pytest, else vitest).
    runner: Runner | None = None

    def runner_for(self, suites: list[str]) -> Runner:
        """The configured runner, or a guess: pytest for all-Python suites, else vitest."""
        if self.runner is not None:
            return self.runner
        if suites and all(suite.endswith(".py") for suite in suites):
            return PYTEST_RUNNER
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
    verifier_setup="install -d -m 1777 node_modules/.vite-temp",
    runner=Runner(
        command=("node", "node_modules/vitest/vitest.mjs", "run",
                 "--config", "config/vitest.config.ts",
                 "--reporter=default", "--reporter=json",
                 "--outputFile.json={report}", "{files}"),
        env=(("ORCA_VITEST_ISOLATE_EVERY_FILE", "1"),)),
)
