"""Lists the commits that can become a task: small, tested, and only code that Node runs on Linux.

    python -m orl.mine <clone of the target repository>
"""

import re
import subprocess
import sys
from dataclasses import dataclass

KINDS = "fix|feat|refactor|ci|perf"
SUBJECT = re.compile(rf"^({KINDS})(\([^)]*\))?!?: .*\(#(\d+)\)$")
TEST = re.compile(r"\.(test|spec)\.[cm]?[jt]s$")
RUNS_ON_NODE = re.compile(r"^(src/(main|shared|cli|relay)|config/scripts)/.*\.[cm]?[jt]s$|^\.github/workflows/")
MAX_SOURCES = 5


@dataclass(frozen=True)
class Candidate:
    commit: str
    kind: str
    pull_request: int
    subject: str
    sources: list[str]
    tests: list[str]


def select(log: str) -> list[Candidate]:
    """`log` is git's output with "<hash><tab><subject>" and then the changed files of each commit."""
    found = []
    for block in re.split(r"^(?=[0-9a-f]{40}\t)", log, flags=re.M)[1:]:
        head, *lines = [line for line in block.splitlines() if line]
        commit, subject = head.split("\t", 1)
        files = [line.split("\t")[-1] for line in lines]
        tests = [f for f in files if TEST.search(f)]
        sources = [f for f in files if f not in tests]
        match = SUBJECT.match(subject)
        if match and tests and 0 < len(sources) <= MAX_SOURCES and all(RUNS_ON_NODE.match(f) for f in files):
            found.append(Candidate(commit, match[1], int(match[3]), subject, sources, tests))
    return found


def main() -> None:
    log = subprocess.run(["git", "-C", sys.argv[1], "log", "--no-merges", "--no-renames", "--name-status", "--format=%H%x09%s"],
                         check=True, capture_output=True, text=True).stdout
    for c in select(log):
        print(f"{c.commit[:10]}  {c.kind:8} #{c.pull_request:<6} {len(c.sources)} sources, {len(c.tests)} tests  {c.subject}")


if __name__ == "__main__":
    main()
