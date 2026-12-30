"""Lists the commits that can become a task: small, tested, and only code the
task environment can run.

    python -m orl.mine <clone of the target repository>

Which paths count as runnable code, and which files count as tests, is
target-specific: override with ORL_PATH_FILTER / ORL_TEST_PATTERN (regexes),
or pass them to select(). Commit-subject conventions differ per project too:
override with ORL_SUBJECT_PATTERN (a regex whose last group captures the PR
number; an earlier group may capture the change kind). The defaults are
generic; the Orca case study used
ORL_PATH_FILTER='^(src/(main|shared|cli|relay)|config/scripts)/.*\.[cm]?[jt]s$|^\.github/workflows/'.
"""

import os
import re
import subprocess
import sys
from dataclasses import dataclass

KINDS = "fix|feat|refactor|ci|perf"
SUBJECT = re.compile(rf"^({KINDS})(\([^)]*\))?!?: .*\(#(\d+)\)$")
TEST = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)test_[^/]*\.py$|_test\.(py|go|rs)$|(^|/)tests/[^/]*\.rs$|(^|/)Test[^/]*\.java$|(Test|Tests|TestCase)\.java$")
# Generic runnable-code paths; narrow this per target (see module docstring).
RUNNABLE = re.compile(
    r"^(src|lib|app|config/scripts)/.*\.(py|[cm]?[jt]sx?|go|rs|java|rb|php)$|^\.github/workflows/")
MAX_SOURCES = 5


@dataclass(frozen=True)
class Candidate:
    commit: str
    kind: str
    pull_request: int
    subject: str
    sources: list[str]
    tests: list[str]


def select(log: str, path_filter: re.Pattern = RUNNABLE, test_pattern: re.Pattern = TEST,
           subject_pattern: re.Pattern = SUBJECT) -> list[Candidate]:
    """`log` is git's output with "<hash><tab><subject>" and then the changed files of each commit."""
    found = []
    for block in re.split(r"^(?=[0-9a-f]{40}\t)", log, flags=re.M)[1:]:
        head, *lines = [line for line in block.splitlines() if line]
        commit, subject = head.split("\t", 1)
        files = [line.split("\t")[-1] for line in lines]
        # A deleted test file is not evidence the commit is tested, and
        # scaffold cannot copy it into the hidden suites.
        tests = [line.split("\t")[-1] for line in lines
                 if not line.startswith("D\t") and test_pattern.search(line.split("\t")[-1])]
        sources = [f for f in files if not test_pattern.search(f)]
        match = subject_pattern.match(subject)
        # The path filter constrains sources; tests only need to look like
        # tests (many projects keep them in a separate tests/ tree).
        if match and tests and 0 < len(sources) <= MAX_SOURCES and all(path_filter.match(f) for f in sources):
            groups = [g for g in match.groups() if g is not None]
            kind = groups[0] if len(groups) > 1 else "change"
            found.append(Candidate(commit, kind, int(groups[-1]), subject, sources, tests))
    return found


def main() -> None:
    log = subprocess.run(["git", "-C", sys.argv[1], "log", "--no-merges", "--no-renames", "--name-status", "--format=%H%x09%s"],
                         check=True, capture_output=True, text=True).stdout
    overrides = {}
    for env, key in [("ORL_PATH_FILTER", "path_filter"), ("ORL_TEST_PATTERN", "test_pattern"),
                     ("ORL_SUBJECT_PATTERN", "subject_pattern")]:
        if os.environ.get(env):
            overrides[key] = re.compile(os.environ[env])
    for c in select(log, **overrides):
        print(f"{c.commit[:10]}  {c.kind:8} #{c.pull_request:<6} {len(c.sources)} sources, {len(c.tests)} tests  {c.subject}")


if __name__ == "__main__":
    main()
