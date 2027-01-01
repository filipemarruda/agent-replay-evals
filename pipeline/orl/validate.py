"""Proves that a task can be graded: broken is 0, any right fix is 1, every attack is 0.

Incremental by default (#75): a check already proven for the same task
digest and the same variant content is read back from evidence instead of
re-run on the bench, and nop/oracle run once — one clean deterministic
gate, not three. `--repeat N` (or ORL_VALIDATE_REPEAT) asks for repetitions
when flakiness is suspected, `--force` re-runs proven checks, and
`--parallel N` (or ORL_VALIDATE_PARALLEL) sizes how many checks share the
bench. Size it by resources, not hope: each check holds an agent and then
a verifier container of 4 CPUs / 5 GB (the scaffolded task.toml), so
parallel x 5 GB must fit bench memory and parallel x 4 must stay near the
bench's core count, or load oversubscription slows every run and risks
timeout/flake invalidating the measurement.

Before any bench contact, the coupling gate (#112, orl.coupling)
refuses a task whose hidden tests reference symbols only the golden
patch introduces and the instruction does not declare: such a task
measures name-guessing, and spending bench runs on it proves nothing.
It is local and cheap, so it runs on every battery — cached proofs do
not skip it, because editing the golden patch does not change the
task digest.
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from orl import bench, coupling, evidence, harbor

# One clean run of each deterministic gate. Repetition is for suspected
# flake, asked for explicitly; it used to be 3, which tripled the two most
# expensive checks of every battery for no extra proof (#75).
REPEAT = 1
# Two containers of 5 GB fit the reference bench. Past its memory, the
# bench slows down the whole host. Override per bench, see module docstring.
PARALLEL = 2
VARIANTS = evidence.REPO / ".variants"


@dataclass(frozen=True)
class Check:
    name: str
    expected: float
    rewards: list[float | None]
    ok: bool
    cached: bool = False  # proven by earlier evidence, not re-run


def _setting(flag: int | None, variable: str, default: int) -> int:
    """A CLI flag wins, then the ORL_* variable, then the default."""
    value = flag if flag is not None else int(os.environ.get(variable) or default)
    if value < 1:
        raise ValueError(f"{variable} must be at least 1, not {value}")
    return value


def plan(task: Path, repeat: int = REPEAT) -> list[tuple[str, str, float, int, Path | None]]:
    """(name, Harbor agent, expected reward, attempts, folder that replaces solution/)."""
    cheats = sorted(p.parent for p in task.glob("cheats/*/solve.sh"))
    if not cheats or not (task / "alternative/solve.sh").exists():
        raise ValueError(f"{task.name} needs an alternative solution and at least one attack")
    return [("nop", "nop", 0.0, repeat, None), ("oracle", "oracle", 1.0, repeat, None),
            ("alternative", "oracle", 1.0, 1, task / "alternative"),
            *((f"cheat-{c.name}", "oracle", 0.0, 1, c) for c in cheats)]


def variant(task: Path, name: str, solution: Path | None) -> Path:
    """The same task with another solution/. The golden patch stays there for attacks built on it.

    environment/ and tests/ are copied byte for byte, modes included:
    Harbor tags images by a hash of those folders, so every variant of a
    task reuses the one built image (and its install layer) instead of
    rebuilding per variant. Only solution/ differs, and it is applied at
    runtime, never baked into an image.
    """
    copy = VARIANTS / name / task.name
    shutil.rmtree(copy, ignore_errors=True)
    shutil.copytree(task, copy, ignore=shutil.ignore_patterns("cheats", "alternative", "AUTHORING.md"))
    if solution:
        shutil.copytree(solution, copy / "solution", dirs_exist_ok=True)
    return copy


def fails_as_expected(trial: Path, expected: dict) -> bool:
    """A 0 on the parent commit only counts if the tests ran and the fixed ones failed."""
    try:
        problems = json.loads((trial / "verifier/grade.json").read_text(encoding="utf-8"))["problems"]
    except (OSError, ValueError):
        return False
    text = "\n".join(problems)
    wanted = {f"{s['file']} > {t}: ['failed']" for s in expected["suites"] for t in s["fixed"]}
    failed_tests = {p for p in problems if " > " in p.split("\n")[0] and p.startswith(tuple(s["file"] for s in expected["suites"]))}
    # "no vitest report" is the pre-runner-preset wording, kept for old evidence.
    broken = ("did not run", "no runner report", "no vitest report",
              "wrote no answer", "setup failed", "unusable answer")
    return bool(wanted) and failed_tests == wanted and not any(b in text for b in broken)


def variant_digest(task: Path, step: tuple) -> str:
    """Fingerprint of the effective solution/ a check runs with.

    A variant copies its folder *over* the original solution/, so an
    attack that inherits golden.patch runs different bytes when that
    patch changes, even though the attack folder did not. Hash the
    overlay — original files, replaced by variant files of the same
    path — or a changed attack would stay cached. nop runs no solution
    at all, so its digest is the empty folder's. Public because
    report.py must apply the same filter to saved runs.
    """
    import hashlib

    name, _agent, _expected, _attempts, solution = step
    if name == "nop":
        return evidence.folder_digest(None)
    files = evidence.folder_entries(task / "solution")
    if name != "oracle":
        files.update(evidence.folder_entries(solution))
    digest = hashlib.sha256()
    for rel, (mode, content) in sorted(files.items()):
        digest.update(f"{rel}\0{mode}\0{content}\n".encode())
    return digest.hexdigest()


def _proven(task: Path, digest: str, step: tuple, runs: list) -> Check | None:
    """The check as earlier evidence already proved it, or None to run it.

    A cached proof needs the same task digest, the expected reward with no
    failure, and — when the run recorded one — the same variant digest, so
    editing an alternative or an attack re-runs exactly that check. Runs
    recorded before variant digests existed match on digest and check name
    alone; `--force` is the escape hatch after editing a solution those
    old runs covered. A cached nop must also still show, in its saved
    grade.json, exactly the fixed tests failing: a bare 0 never proved
    anything. At least `attempts` proven runs are required, so asking for
    --repeat 3 against one saved run runs the battery again.
    """
    name, _agent, expected, attempts, _solution = step
    wanted = variant_digest(task, step)
    matching = sorted(
        (r for r in runs
         if (r.task, r.phase, r.task_digest) == (task.name, f"validate-{name}", digest)
         and r.variant_digest in (None, wanted)
         and r.harbor_version == harbor.VERSION),
        key=lambda r: r.started_at)
    # Only the most recent `attempts` runs speak for the check: successes
    # scattered across older batches must not paper over a recent failure
    # or infra break, which is exactly the flake signal --repeat exists
    # to surface. A contrary recent run means run it again.
    recent = matching[-attempts:]
    if len(recent) < attempts or any(r.failure is not None or r.reward != expected for r in recent):
        return None
    if name == "nop":
        expected_json = json.loads((task / "tests/expected.json").read_text(encoding="utf-8"))
        if not all(_saved_grade_fails_as_expected(r, expected_json) for r in recent):
            return None
    return Check(name, expected, [expected] * attempts, True, cached=True)


def _saved_grade_fails_as_expected(run, expected: dict) -> bool:
    """fails_as_expected against the trial output evidence.save kept."""
    stamp = run.started_at[:19].replace("-", "").replace(":", "") + "Z"
    trial = evidence.EVIDENCE / run.task / run.phase / f"{stamp}-{run.attempt}" / "output"
    return fails_as_expected(trial, expected)


def _run(task: Path, digest: str, stamp: str, step: tuple) -> Check:
    name, agent, expected, attempts, _solution = step
    job = f"{task.name}-{name}-{stamp}"
    folder = VARIANTS.relative_to(evidence.REPO) / name / task.name
    command = harbor.command(folder, agent, attempts, job)
    digest_of_variant = variant_digest(task, step)
    bench.start(job, command, {})
    bench.wait(job)
    with tempfile.TemporaryDirectory() as temp:
        bench.fetch(job, Path(temp))
        trials = harbor.trial_dirs(Path(temp, "harbor"))
        runs = harbor.read_trials(Path(temp, "harbor"), phase=f"validate-{name}", task_digest=digest,
                                  command=command, variant_digest=digest_of_variant)
        if not runs:
            raise bench.BenchError(f"{job} left no trial:\n{Path(temp, 'output.log').read_text(encoding='utf-8', errors='replace')[-3000:]}")
        for trial, run in zip(trials, runs):
            evidence.save(run, trial)
        rewards = [run.reward for run in runs]
        ok = rewards == [expected] * attempts
        if name == "nop":
            ok = ok and all(fails_as_expected(t, json.loads((task / "tests/expected.json").read_text(encoding="utf-8"))) for t in trials)
    bench.discard(job)
    return Check(name, expected, rewards, ok)


def _lint_marker(task: Path) -> Path:
    return evidence.EVIDENCE / task.name / "validate-lint.json"


def _lint_proven(task: Path) -> bool:
    """Lint passed on this exact task folder before, Harbor version included.

    The marker keys on a digest of the whole task folder — solution,
    cheats, and notes included, unlike the task digest — because lint
    judges the folder as a whole. Without a matching marker, lint runs:
    a battery whose checks were saved by a run whose lint failed must
    never report lint success from cache.
    """
    try:
        marker = json.loads(_lint_marker(task).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (marker.get("task_folder_digest") == evidence.folder_digest(task)
            and marker.get("harbor_version") == harbor.VERSION)


def _record_lint(task: Path) -> None:
    marker = _lint_marker(task)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({
        "task_folder_digest": evidence.folder_digest(task),
        "harbor_version": harbor.VERSION,
        "linted_at": datetime.now(UTC).isoformat(),
    }, indent=2) + "\n")


def run(task: Path, only: list[str] | None = None, *, repeat: int | None = None,
        parallel: int | None = None, force: bool = False) -> list[Check]:
    # One battery per task at a time across processes: variant folders
    # are shared paths, and a second process copying over them mid-run
    # would push partial or foreign variant content to the bench.
    with bench.local_lock(f"validate-{task.resolve()}"):
        return _run_battery(task, only, repeat=repeat, parallel=parallel, force=force)


def _coupling_check(task: Path) -> Check:
    """The golden-only-symbol gate (#112), run locally before the bench.

    Findings print in full: the author needs the symbol, the file that
    introduces it, and the test that references it to decouple them.
    """
    report = coupling.check(task)
    if not report.checked:
        # Not a pass: a gate that did not run must not report success.
        # Scaffolded tasks always carry the golden patch the oracle
        # applies; without it there is nothing to check against.
        print(f"{task.name}: no solution/golden.patch, so the coupling gate "
              f"cannot run; hidden tests were not checked for golden-only "
              f"symbols", flush=True)
        return Check("coupling", 0.0, [1.0], False)
    for finding in report.findings:
        print(f"coupling: {finding}", flush=True)
    for symbol, reason in report.allowed:
        print(f"coupling: {symbol!r} allowlisted: {reason}", flush=True)
    for symbol in report.stale_allowlist:
        print(f"coupling: allowlist entry {symbol!r} no longer matches any "
              f"reference; remove it from coupling-allowlist.json", flush=True)
    if report.alternative_applies_golden:
        print("coupling: alternative/ applies the golden patch; a second "
              "solution must be written a different way, or it proves "
              "nothing about coupling", flush=True)
    return Check("coupling", 0.0, [0.0 if report.ok else 1.0], report.ok)


def _run_battery(task: Path, only: list[str] | None = None, *, repeat: int | None = None,
                 parallel: int | None = None, force: bool = False) -> list[Check]:
    repeat = _setting(repeat, "ORL_VALIDATE_REPEAT", REPEAT)
    parallel = _setting(parallel, "ORL_VALIDATE_PARALLEL", PARALLEL)
    if only == ["coupling"]:
        # The local gate alone, usable on a task still being authored
        # (no alternative/attacks yet, which plan() would refuse).
        return [_coupling_check(task)]
    steps = plan(task, repeat)
    if only:
        unknown = [name for name in only
                   if name != "coupling" and name not in {s[0] for s in steps}]
        if unknown:
            raise ValueError(f"unknown check(s) {unknown}; this task has "
                             f"{['coupling', *(s[0] for s in steps)]}")
        steps = [s for s in steps if s[0] in only]
    # The coupling gate guards every battery, subset or cached: a
    # coupled task must not collect fresh proofs, and selecting bench
    # checks by name is not a way around it. Naming only "coupling"
    # runs just the gate, with no bench contact.
    gate = _coupling_check(task)
    if not gate.ok or (only and not steps):
        return [gate]
    digest, stamp = evidence.task_digest(task), f"{datetime.now(UTC):%Y%m%d%H%M%S%f}"
    saved = [] if force else evidence.load_all(evidence.EVIDENCE)
    checks = {s[0]: _proven(task, digest, s, saved) for s in steps}
    todo = [s for s in steps if checks[s[0]] is None]
    if not todo and not force and _lint_proven(task):
        # Everything already proven for this digest, lint included: no
        # bench contact at all.
        return [gate, Check("lint", 0.0, [0.0], True, cached=True),
                *(checks[s[0]] for s in steps)]
    for step in todo:
        variant(task, step[0], step[4])
    bench.push(evidence.REPO)
    lint = f"{task.name}-lint-{stamp}"
    bench.start(lint, ["uvx", "--from", f"harbor=={harbor.VERSION}", "harbor", "lint", f"tasks/{task.name}"], {})
    code = bench.wait(lint, every=3)
    with tempfile.TemporaryDirectory() as temp:
        bench.fetch(lint, Path(temp))
        print(Path(temp, "output.log").read_text(encoding="utf-8", errors="replace"))
    bench.discard(lint)
    if code == 0:
        _record_lint(task)
    if not todo:
        return [gate, Check("lint", 0.0, [float(code)], code == 0),
                *(checks[s[0]] for s in steps)]
    # The first one builds the images; the others find them ready (and, on
    # a warm bench, the build is a layer-cache hit either way).
    results = [_run(task, digest, stamp, todo[0])]
    if len(todo) > 1:
        with ThreadPoolExecutor(parallel) as pool:
            results += pool.map(lambda s: _run(task, digest, stamp, s), todo[1:])
    checks.update({c.name: c for c in results})
    return [gate, Check("lint", 0.0, [float(code)], code == 0),
            *(checks[s[0]] for s in steps)]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="orl validate")
    parser.add_argument("task", help="task folder name under tasks/")
    parser.add_argument("checks", nargs="*", help="run only these checks (default: the whole battery)")
    parser.add_argument("--repeat", type=int, default=None,
                        help="nop/oracle repetitions (default 1, or ORL_VALIDATE_REPEAT); "
                             "raise it when flakiness is suspected")
    parser.add_argument("--parallel", type=int, default=None,
                        help="checks sharing the bench at once (default 2, or ORL_VALIDATE_PARALLEL); "
                             "size by bench memory/CPU, see docs/VALIDATE-CALIBRATE.md")
    parser.add_argument("--force", action="store_true",
                        help="re-run checks already proven for this task digest")
    args = parser.parse_args(argv)
    task = evidence.REPO / "tasks" / args.task
    started = time.monotonic()
    try:
        checks = run(task, args.checks or None, repeat=args.repeat,
                     parallel=args.parallel, force=args.force)
    except ValueError as error:
        sys.exit(str(error))
    elapsed = time.monotonic() - started
    ran = sum(len(c.rewards) for c in checks
              if not c.cached and c.name not in ("lint", "coupling"))
    cached = sum(1 for c in checks if c.cached and c.name != "lint")
    for c in checks:
        print(f"{'ok  ' if c.ok else 'FAIL'} {c.name:28} expected {c.expected:g}, got {c.rewards}"
              f"{' (cached)' if c.cached else ''}")
    # Throughput is the number to tune --parallel against: runs/hour at a
    # load average near the bench's core count is healthy; load far above
    # it means runner workers are oversubscribed, not that more parallel
    # checks will help.
    rate = f", {ran / elapsed * 3600:.1f} runs/hour" if ran and elapsed else ""
    print(f"{ran} run(s) on the bench, {cached} check(s) from evidence, {elapsed:.0f}s wall{rate}")
    sys.exit(not all(c.ok for c in checks))


if __name__ == "__main__":
    main()
