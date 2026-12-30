"""Lists the commits that can become a task: small, tested, and only code the
task environment can run.

    python -m orl.mine <clone of the target repository>

Which paths count as runnable code, and which files count as tests, is
target-specific: override with ORL_PATH_FILTER / ORL_TEST_PATTERN (regexes),
or pass them to select(). Commit-subject conventions differ per project too:
override with ORL_SUBJECT_PATTERN. The PR reference is optional (#39):
projects that commit directly, or squash without the `(#N)` suffix, mine
too, with `Candidate.pull_request` None. A subject pattern's capture
groups are read as: the last group, when it captures digits, is the PR
number (make it optional — `(?:\\(#(\\d+)\\))?$` — to capture it when
present and mine without it when absent); the first group, when it
captures non-digits, is the change kind. A pattern with no capture
group at all (e.g. `^.*$` for plain-sentence subjects) is the explicit
no-PR mode: every match is a candidate with kind "change" and no PR.
Triage then loses the PR link for reading context; the commit itself
remains the ground truth, and `orl mine` prints `no PR` so the absence
is visible in the ranking. The defaults are generic; the Orca case
study used ORL_PATH_FILTER='^(src/(main|shared|cli|relay)|config/scripts)/.*[.][cm]?[jt]s$|^[.]github/workflows/'.
A root-package project (gin, echo, cobra: the core package at the
repository root, #38) mines its root sources by default; its
subpackages still need a filter, e.g.
ORL_PATH_FILTER='^[^/]+[.]go$|^(binding|render)/.*[.]go$' — or simply
'.*[.]go$' to count every Go path, accepting example/cmd noise.
"""

import os
import re
import subprocess
import sys
from dataclasses import dataclass

KINDS = "fix|feat|refactor|ci|perf"
# The PR suffix is optional in the default pattern too: the
# conventional-commit kind already filters, so requiring `(#N)` on top
# only excluded direct-commit histories (#39). Existing patterns that
# require and capture the suffix keep working unchanged.
SUBJECT = re.compile(rf"^({KINDS})(?:\([^)]*\))?!?: .*?(?:\(#(\d+)\))?$")
TEST = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)test_[^/]*\.py$|_test\.(py|go|rs)$|(^|/)tests/[^/]*\.rs$|(^|/)Test[^/]*\.java$|(Test|Tests|TestCase)\.java$")
# Generic runnable-code paths; narrow this per target (see module docstring).
# Besides the conventional folders, a root-level source file counts
# (#38: gin's context.go, a root index.ts, a single-module Python
# project) — but not the root-level files that are configuration or
# build logic rather than graded source: *.config.* / *.setup.* /
# *.conf.* tool configs, vitest* files, conftest.py, setup.py,
# build.rs, and the
# interpreter-shadowing names. Those are NOT_SOURCES in the verifier,
# so a candidate touching only them could never scaffold; counting
# them would only add noise. A leading dot is likewise config
# (.eslintrc.js), never a root package file.
_ROOT_NOT_SOURCE = (
    r"[^/]*\.(?:config|setup|conf)\.[cm]?[jt]sx?|vitest[^/]*"
    r"|conftest\.py|setup\.py|noxfile\.py|build\.rs"
    r"|sitecustomize\.py|usercustomize\.py|pytest\.py")
RUNNABLE = re.compile(
    r"^(?:(?:src|lib|app|config/scripts)/.*"
    rf"|(?!(?:{_ROOT_NOT_SOURCE})$)[A-Za-z0-9_][^/]*)"
    r"\.(?:py|[cm]?[jt]sx?|go|rs|java|rb|php)$"
    r"|^\.github/workflows/")
MAX_SOURCES = 5


@dataclass(frozen=True)
class Candidate:
    commit: str
    kind: str
    pull_request: int | None  # None: no PR reference in the subject (#39)
    subject: str
    sources: list[str]
    tests: list[str]


def _kind_and_pull_request(match: re.Match) -> tuple[str, int | None]:
    """Read kind and PR number out of a subject match (see module docstring).

    No groups, an optional PR group that did not participate, or a
    last group capturing non-digits all mean no PR reference; a first
    group capturing digits is the PR, not a kind, so the kind falls
    back to "change". Make a scope group non-capturing
    (`(?:\\([^)]*\\))?`): the first capturing group is the kind.
    """
    groups = match.groups()
    first = groups[0] if groups else None
    last = groups[-1] if groups else None
    # Length first: int() on a suffix with thousands of digits hits
    # Python's decimal-conversion limit and would abort mining. A PR
    # number is positive and fits a TOML 64-bit integer (at most 19
    # digits); (#0) and anything larger is not a PR reference.
    pull_request = None
    if last and len(last) <= 19 and last.isascii() and last.isdigit():
        number = int(last)
        pull_request = number if 0 < number < 2**63 else None
    kind = first if first and not (first.isascii() and first.isdigit()) else "change"
    return kind, pull_request


_COMMIT_LINE = re.compile(r"[0-9a-f]{40}\t")


def select(log: str, path_filter: re.Pattern = RUNNABLE, test_pattern: re.Pattern = TEST,
           subject_pattern: re.Pattern = SUBJECT) -> list[Candidate]:
    """`log` is git's output with "<hash><tab><subject>" and then the changed files of each commit.

    One pass over the lines, classifying each distinct path once: the
    same files recur across a large history, and the test/path regexes
    were the hot spot (two searches per changed file per commit).
    """
    found = []
    is_test: dict[str, bool] = {}
    is_runnable: dict[str, bool] = {}
    commit = subject = None
    lines: list[str] = []

    def flush() -> None:
        if commit is None:
            return
        match = subject_pattern.match(subject)
        if not match:
            return
        files = [line.rsplit("\t", 1)[-1] for line in lines]
        for f in files:
            if f not in is_test:
                is_test[f] = bool(test_pattern.search(f))
        # A deleted test file is not evidence the commit is tested, and
        # scaffold cannot copy it into the hidden suites.
        tests = [f for line, f in zip(lines, files)
                 if not line.startswith("D\t") and is_test[f]]
        sources = [f for f in files if not is_test[f]]
        # The path filter constrains sources; tests only need to look like
        # tests (many projects keep them in a separate tests/ tree).
        if tests and 0 < len(sources) <= MAX_SOURCES:
            for f in sources:
                if f not in is_runnable:
                    is_runnable[f] = bool(path_filter.match(f))
            if all(is_runnable[f] for f in sources):
                kind, pull_request = _kind_and_pull_request(match)
                found.append(Candidate(commit, kind, pull_request, subject, sources, tests))

    # LF only: splitlines() also breaks at U+2028 and friends, which
    # can occur inside a commit subject and forge a commit boundary.
    for line in log.split("\n"):
        line = line[:-1] if line.endswith("\r") else line
        if _COMMIT_LINE.match(line):
            flush()
            commit, subject = line.split("\t", 1)
            lines = []
        elif line and commit is not None:
            lines.append(line)
    flush()
    return found


def main() -> None:
    # First-run errors are reported, not traced (#62): the likeliest one
    # is a wrong relative path (`uv run --directory pipeline` executes
    # from pipeline/, so a sibling clone is ../../<target>), and git's
    # own message names it better than a CalledProcessError traceback.
    if len(sys.argv) != 2:
        sys.exit("usage: orl mine <clone of the target repository>")
    overrides = {}
    for env, key in [("ORL_PATH_FILTER", "path_filter"), ("ORL_TEST_PATTERN", "test_pattern"),
                     ("ORL_SUBJECT_PATTERN", "subject_pattern")]:
        if os.environ.get(env):
            try:
                overrides[key] = re.compile(os.environ[env])
            except re.error as error:
                sys.exit(f"orl mine: {env} is not a valid regex: {error}")
    try:
        result = subprocess.run(["git", "-C", sys.argv[1], "log", "--no-merges", "--no-renames",
                                 "--name-status", "--format=%H%x09%s"],
                                capture_output=True, text=True)
    except OSError as error:
        sys.exit(f"orl mine: cannot run git ({error.strerror or error}); "
                 "git is a prerequisite — see docs/QUICKSTART.md")
    if result.returncode != 0:
        first = (result.stderr.strip().splitlines() or ["git log failed"])[0]
        sys.exit(f"orl mine: git failed in {sys.argv[1]}: {first}\n"
                 "hint: paths are relative to pipeline/ when run via "
                 "`uv run --directory pipeline` (a sibling clone is ../../<target>)")
    log = result.stdout
    for c in select(log, **overrides):
        # `no PR` in the PR column: triage has no PR link to read for
        # this candidate, only the commit (#39).
        pull_request = f"#{c.pull_request}" if c.pull_request is not None else "no PR"
        print(f"{c.commit[:10]}  {c.kind:8} {pull_request:<7} {len(c.sources)} sources, {len(c.tests)} tests  {c.subject}")


if __name__ == "__main__":
    main()
