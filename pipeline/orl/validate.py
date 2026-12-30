"""Proves that a task can be graded: broken is 0, any right fix is 1, every attack is 0."""

import json
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from orl import bench, evidence, harbor

REPEAT = 3
# Two containers of 5 GB fit in the bench. Past its memory, the bench slows down the whole host.
PARALLEL = 2
VARIANTS = evidence.REPO / ".variants"


@dataclass(frozen=True)
class Check:
    name: str
    expected: float
    rewards: list[float | None]
    ok: bool


def plan(task: Path) -> list[tuple[str, str, float, int, Path | None]]:
    """(name, Harbor agent, expected reward, attempts, folder that replaces solution/)."""
    cheats = sorted(p.parent for p in task.glob("cheats/*/solve.sh"))
    if not cheats or not (task / "alternative/solve.sh").exists():
        raise ValueError(f"{task.name} needs an alternative solution and at least one attack")
    return [("nop", "nop", 0.0, REPEAT, None), ("oracle", "oracle", 1.0, REPEAT, None),
            ("alternative", "oracle", 1.0, 1, task / "alternative"),
            *((f"cheat-{c.name}", "oracle", 0.0, 1, c) for c in cheats)]


def variant(task: Path, name: str, solution: Path | None) -> Path:
    """The same task with another solution/. The golden patch stays there for attacks built on it."""
    copy = VARIANTS / name / task.name
    shutil.rmtree(copy, ignore_errors=True)
    shutil.copytree(task, copy, ignore=shutil.ignore_patterns("cheats", "alternative", "AUTHORING.md"))
    if solution:
        shutil.copytree(solution, copy / "solution", dirs_exist_ok=True)
    return copy


def fails_as_expected(trial: Path, expected: dict) -> bool:
    """A 0 on the parent commit only counts if the tests ran and the fixed ones failed."""
    try:
        problems = json.loads((trial / "verifier/grade.json").read_text())["problems"]
    except (OSError, ValueError):
        return False
    text = "\n".join(problems)
    wanted = {f"{s['file']} > {t}: ['failed']" for s in expected["suites"] for t in s["fixed"]}
    failed_tests = {p for p in problems if " > " in p.split("\n")[0] and p.startswith(tuple(s["file"] for s in expected["suites"]))}
    # "no vitest report" is the pre-runner-preset wording, kept for old evidence.
    broken = ("did not run", "no runner report", "no vitest report",
              "wrote no answer", "setup failed", "unusable answer")
    return bool(wanted) and failed_tests == wanted and not any(b in text for b in broken)


def _run(task: Path, digest: str, stamp: str, step: tuple) -> Check:
    name, agent, expected, attempts, _ = step
    job = f"{task.name}-{name}-{stamp}"
    folder = VARIANTS.relative_to(evidence.REPO) / name / task.name
    command = harbor.command(folder, agent, attempts, job)
    bench.start(job, command, {})
    bench.wait(job)
    with tempfile.TemporaryDirectory() as temp:
        bench.fetch(job, Path(temp))
        trials = harbor.trial_dirs(Path(temp, "harbor"))
        runs = harbor.read_trials(Path(temp, "harbor"), phase=f"validate-{name}", task_digest=digest, command=command)
        if not runs:
            raise bench.BenchError(f"{job} left no trial:\n{Path(temp, 'output.log').read_text()[-3000:]}")
        for trial, run in zip(trials, runs):
            evidence.save(run, trial)
        rewards = [run.reward for run in runs]
        ok = rewards == [expected] * attempts
        if name == "nop":
            ok = ok and all(fails_as_expected(t, json.loads((task / "tests/expected.json").read_text())) for t in trials)
    bench.discard(job)
    return Check(name, expected, rewards, ok)


def run(task: Path, only: list[str] | None = None) -> list[Check]:
    steps = [s for s in plan(task) if not only or s[0] in only]
    for step in steps:
        variant(task, step[0], step[4])
    bench.push(evidence.REPO)
    lint = f"{task.name}-lint-{datetime.now(UTC):%Y%m%d%H%M%S}"
    bench.start(lint, ["uvx", "--from", f"harbor=={harbor.VERSION}", "harbor", "lint", f"tasks/{task.name}"], {})
    code = bench.wait(lint, every=3)
    with tempfile.TemporaryDirectory() as temp:
        bench.fetch(lint, Path(temp))
        print(Path(temp, "output.log").read_text())
    bench.discard(lint)
    checks = [Check("lint", 0.0, [float(code)], code == 0)]
    digest, stamp = evidence.task_digest(task), f"{datetime.now(UTC):%Y%m%d%H%M%S}"
    # The first one builds the images; the others find them ready.
    results = [_run(task, digest, stamp, steps[0])]
    with ThreadPoolExecutor(PARALLEL) as pool:
        results += pool.map(lambda s: _run(task, digest, stamp, s), steps[1:])
    return checks + results


def main() -> None:
    task = evidence.REPO / "tasks" / sys.argv[1]
    checks = run(task, sys.argv[2:] or None)
    for c in checks:
        print(f"{'ok  ' if c.ok else 'FAIL'} {c.name:28} expected {c.expected:g}, got {c.rewards}")
    sys.exit(not all(c.ok for c in checks))


if __name__ == "__main__":
    main()
