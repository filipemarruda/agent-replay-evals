"""One-command reproduction of a published validation report.

    orl reproduce [--workdir DIR] [--skip-gates] [--synthetic-only]

From a fresh clone of this repository, this re-runs the zustand row of
docs/VALIDATION-MATRIX.md end to end — the row that needed no target
configuration, so it is the most reproducible claim we publish:

1. the synthetic example's validation battery (offline, seconds);
2. clone zustand at the exact revision the matrix reports, shallow and
   partial, fetched by commit so the pin holds however far upstream moves;
3. mine the same 800-commit window with the generic defaults and compare
   the candidate count with the published one;
4. scaffold one candidate — chosen by a deterministic rule (the most
   recent fix touching one source file under a top-level folder and one
   test file), because the matrix deliberately does not identify the
   candidate its author picked — and check the skeleton: golden patch
   without the hidden tests, suites copied, Vitest runner;
5. run the gates locally on the parent tree with the hidden tests
   installed: nop must fail, the golden patch (oracle) must pass, and a
   submission rewriting a test file must be ignored by the verifier's
   submission filter.

Everything generated — clone, scaffolded task (golden patch and hidden
suites included), gate tree, report — stays in the work directory, which
defaults to ~/.cache/agent-replay-evals/reproduce (reused on reruns, so
the clone is fetched once) and is refused inside this repository:
generated task material must never land in the public tree.
Timings are reported next to the published ones but never pass or fail
the run; counts and gate outcomes must match exactly, or the command
exits nonzero. What this does not reproduce, and why, is documented in
docs/REPRODUCE.md.
"""

import argparse
import contextlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from orl import scaffold
from orl.evidence import REPO
from orl.mine import Candidate, select
from orl.target import VITEST_RUNNER, Target

# This checkout, resolved from the package file — not evidence.REPO,
# which ORL_REPO may point at a separate task repository. The synthetic
# example and the verifier live here, and generated material must stay
# out of both trees.
CHECKOUT = Path(__file__).resolve().parents[2]
# Ownership marker + the fixed subpaths a run may delete and recreate.
MARKER = ".orl-reproduce"
FIXED_PATHS = ("zustand", "tasks", "gate", "cheat-check", "reproduce-report.md")

# The zustand row of docs/VALIDATION-MATRIX.md, pinned.
REPO_URL = "https://github.com/pmndrs/zustand"
REVISION = "6fd8b3920fcfeab8d3b977db40e548ff66e5264b"
WINDOW = 800  # non-merge commits mined, as in the matrix
EXPECTED_CANDIDATES = 31
EXPECTED_FIXES = 29
# zustand's packageManager pin at REVISION; only used for the npx fallback.
PNPM_VERSION = "11.3.0"

# Published timings from the matrix (one Linux VM, cold caches, single
# runs). Informational: reproduced timings vary with cache state and
# machine, so they are compared by eye, not by exit code.
PUBLISHED_TIMINGS = {
    "mine": "~0.1 s",
    "scaffold": "~0.3 s",
    "install": "48 s (cold pnpm store)",
    "nop": "4.1 s",
    "oracle": "1.9 s (whole suite file: 1.6 s)",
}


@dataclass(frozen=True)
class Result:
    returncode: int
    output: str
    seconds: float


# Every external command goes through a runner so tests can fake the
# heavy ones (pnpm install, vitest) and keep the plumbing honest.
Runner = Callable[[list[str], "Path | None"], Result]


def run_command(command: list[str], cwd: Path | None = None,
                timeout: float = 600) -> Result:
    """Run an argv list directly (no shell, so no injection surface);
    a stalled network operation becomes a reported failure, not a hang."""
    env = os.environ | {
        # Fail instead of prompting: a reproduction must never hang
        # waiting for credentials or a corepack download confirmation.
        "GIT_TERMINAL_PROMPT": "0",
        "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
        "CI": "1",
    }
    started = time.monotonic()
    try:
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        # TimeoutExpired carries bytes even with text=True.
        def text(part: str | bytes | None) -> str:
            return part.decode(errors="replace") if isinstance(part, bytes) else (part or "")
        output = text(error.stdout) + text(error.stderr)
        return Result(124, output + f"\ntimed out after {timeout:.0f} s: "
                      + " ".join(command), time.monotonic() - started)
    return Result(done.returncode, done.stdout + done.stderr, time.monotonic() - started)


@dataclass
class Stage:
    name: str
    reproduced: str
    published: str
    ok: bool | None  # None: informational only (timings)
    seconds: float = 0.0

    @property
    def verdict(self) -> str:
        return "info" if self.ok is None else ("match" if self.ok else "MISMATCH")


@dataclass
class Report:
    workdir: Path
    stages: list[Stage] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    environment: list[str] = field(default_factory=list)
    repo_url: str = REPO_URL
    revision: str = REVISION
    partial: bool = False  # --skip-gates / --synthetic-only: not the full check

    @property
    def ok(self) -> bool:
        return all(stage.ok is not False for stage in self.stages)

    @property
    def seconds(self) -> float:
        return sum(stage.seconds for stage in self.stages)

    def render(self) -> str:
        lines = [
            "# Reproduction report: zustand row of VALIDATION-MATRIX.md",
            "",
            f"- When: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
            f"- Work directory: `{self.workdir}` (generated task material "
            "lives here; do not commit it)",
            f"- Pinned revision: `{self.revision}` of {self.repo_url}",
            *[f"- {line}" for line in self.environment],
            "",
            "| Stage | Reproduced | Published | Verdict |",
            "|---|---|---|---|",
        ]
        for stage in self.stages:
            lines.append(
                f"| {stage.name} | {stage.reproduced} | {stage.published} "
                f"| {stage.verdict} |")
        lines += [
            "",
            f"Total measured stage time: {self.seconds:.1f} s. Timings are "
            "informational — cache state and machine move them by an order "
            "of magnitude; candidate counts and gate outcomes are exact.",
            "",
            "Candidate selection is deterministic (most recent fix with one "
            "source file under a top-level folder and one test file); the "
            "matrix does not identify its author's candidate, so the gated "
            "candidate may differ while the counts and gate outcomes are "
            "comparable. The plausible-but-wrong patch, the other matrix "
            "rows, and calibration are not reproduced — see "
            "docs/REPRODUCE.md.",
        ]
        lines += ["", *[f"- {note}" for note in self.notes]] if self.notes else []
        if not self.ok:
            verdict = "**Reproduction DOES NOT match the published report.**"
        elif self.partial:
            verdict = ("**Partial reproduction: the stages that ran match; "
                       "the full reproduction was not checked.**")
        else:
            verdict = "**Reproduction matches the published report.**"
        lines += ["", verdict]
        return "\n".join(lines) + "\n"


class Abort(Exception):
    """A stage failed hard enough that later stages cannot run."""


def find_pnpm() -> list[str] | None:
    """pnpm as installed, via corepack (which honors zustand's
    packageManager pin), or via npx at that same pinned version."""
    if shutil.which("pnpm"):
        return ["pnpm"]
    if shutil.which("corepack"):
        return ["corepack", "pnpm"]
    if shutil.which("npx"):
        return ["npx", "--yes", f"pnpm@{PNPM_VERSION}"]
    return None


def select_candidate(candidates: list[Candidate]) -> Candidate:
    """The deterministic stand-in for the matrix author's hand-picked
    candidate: most recent (mining order) fix, one source, one test."""
    for candidate in candidates:
        if (candidate.kind == "fix" and len(candidate.sources) == 1
                and len(candidate.tests) == 1 and "/" in candidate.sources[0]):
            return candidate
    raise Abort("no candidate matches the selection rule "
                "(fix, one source under a folder, one test)")


def _must(result: Result, what: str) -> Result:
    if result.returncode != 0:
        tail = "\n".join(result.output.strip().splitlines()[-5:])
        raise Abort(f"{what} failed (exit {result.returncode}):\n{tail}")
    return result


def synthetic_stage(report: Report, runner: Runner) -> None:
    script = CHECKOUT / "examples" / "synthetic-task" / "validate.py"
    if not script.is_file():
        raise Abort(f"synthetic example not found at {script}; "
                    "run from a checkout of agent-replay-evals")
    result = runner([sys.executable, str(script)], None)
    ok = result.returncode == 0 and "example task is valid" in result.output
    report.stages.append(Stage(
        "Synthetic example battery",
        "nop 0, oracle 1, anti-cheat 0" if ok else f"exit {result.returncode}",
        "nop 0, oracle 1, anti-cheat 0", ok, result.seconds))


def clone_stage(report: Report, workdir: Path, runner: Runner,
                repo_url: str, revision: str) -> Path:
    clone = workdir / "zustand"
    if clone.is_symlink():
        raise Abort(f"{clone} is a symlink; refusing to write through it")
    if clone.is_dir() and (clone / ".git").exists():
        head = runner(["git", "-C", str(clone), "rev-parse", "HEAD"], None)
        if head.returncode == 0 and head.output.strip() == revision:
            report.stages.append(Stage(
                "Clone zustand at pinned revision",
                "reused existing clone", "shallow partial clone", None, head.seconds))
            return clone
        raise Abort(f"{clone} exists but is not at {revision}; "
                    "remove it or pick another --workdir")
    if clone.exists():
        raise Abort(f"{clone} exists and is not a git clone; "
                    "remove it or pick another --workdir")
    clone.mkdir(parents=True)
    seconds = 0.0
    try:
        seconds = _clone_into(clone, runner, repo_url, revision)
    except Abort:
        # A partial clone would block every retry with "not at revision".
        shutil.rmtree(clone, ignore_errors=True)
        raise
    report.stages.append(Stage(
        "Clone zustand at pinned revision",
        f"{revision[:10]}, depth 1000, blob:none",
        "shallow partial clone", None, seconds))
    return clone


def _clone_into(clone: Path, runner: Runner, repo_url: str,
                revision: str) -> float:
    seconds = 0.0
    for command in (
            ["git", "init", "-q", str(clone)],
            ["git", "-C", str(clone), "remote", "add", "origin", repo_url],
            # Fetch by commit, depth 1000: the pin survives upstream
            # moving on, and the 800-commit window plus candidate
            # parents are inside the depth.
            ["git", "-C", str(clone), "fetch", "-q", "--depth", "1000",
             "--filter=blob:none", "origin", revision],
            ["git", "-C", str(clone), "checkout", "-q", "FETCH_HEAD"]):
        result = _must(runner(command, None), " ".join(command[:3]))
        seconds += result.seconds
    return seconds


def mine_stage(report: Report, clone: Path, runner: Runner, revision: str,
               expected_candidates: int, expected_fixes: int) -> list[Candidate]:
    result = _must(runner(
        ["git", "-C", str(clone), "log", "--no-merges", "--no-renames",
         "--name-status", "--format=%H%x09%s", "-n", str(WINDOW), revision],
        None), "git log")
    candidates = select(result.output)
    fixes = sum(c.kind == "fix" for c in candidates)
    def counted(count: int, noun: str) -> str:
        plural = {"candidate": "candidates", "fix": "fixes"}[noun]
        return f"{count} {noun if count == 1 else plural}"

    report.stages.append(Stage(
        f"Mine {WINDOW} commits, generic defaults",
        f"{counted(len(candidates), 'candidate')} "
        f"({counted(fixes, 'fix')}) in {result.seconds:.1f} s",
        f"{counted(expected_candidates, 'candidate')} "
        f"({counted(expected_fixes, 'fix')}), {PUBLISHED_TIMINGS['mine']}",
        len(candidates) == expected_candidates and fixes == expected_fixes,
        result.seconds))
    return candidates


def _clear_scratch(path: Path) -> None:
    """Remove a generated subpath we own; refuse symlinks and files, so
    a planted link cannot redirect writes or deletions elsewhere."""
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise Abort(f"{path} is not a plain directory; refusing to "
                    "remove or write through it")
    shutil.rmtree(path, ignore_errors=True)


def scaffold_stage(report: Report, clone: Path, workdir: Path,
                   candidate: Candidate, repo_url: str) -> Path:
    root = candidate.sources[0].split("/")[0]
    tasks = workdir / "tasks"
    # Our own generated skeleton from an earlier run: start clean so a
    # changed selection rule cannot mix revisions.
    _clear_scratch(tasks / "zustand-reproduce")
    target = Target(repo_url=repo_url, namespace="zustand-reproduce",
                    base_image="node:24-bookworm", app_user="node",
                    install_command="pnpm install --frozen-lockfile",
                    runner=VITEST_RUNNER)
    started = time.monotonic()
    # scaffold copies the verifier from evidence.REPO, which ORL_REPO may
    # point at a task repository; the verifier for this run is the
    # checkout's own.
    original_verifier = scaffold.VERIFIER
    scaffold.VERIFIER = CHECKOUT / "pipeline" / "verifier"
    try:
        task = scaffold.create(name="zustand-reproduce", commit=candidate.commit,
                               parent=f"{candidate.commit}^",
                               sources=[f"{root}/*"], repo=clone, tasks=tasks,
                               target=target)
    finally:
        scaffold.VERIFIER = original_verifier
    seconds = time.monotonic() - started
    patch = (task / "solution/golden.patch").read_text(errors="replace")
    expected = json.loads((task / "tests/expected.json").read_text())
    suites = [suite["file"] for suite in expected["suites"]]
    checks = {
        "golden patch non-empty": bool(patch.strip()),
        "hidden tests not in golden patch":
            all(test not in patch for test in candidate.tests),
        "suites copied": suites == candidate.tests and all(
            (task / "tests/suites" / test).is_file() for test in candidate.tests),
        "Vitest runner": expected["runner"]["command"][:2]
            == ["node", "node_modules/vitest/vitest.mjs"],
    }
    failed = [name for name, passed in checks.items() if not passed]
    report.stages.append(Stage(
        "Scaffold one candidate (deterministic rule)",
        f"1 source, 1 test; skeleton checks "
        f"{'pass' if not failed else 'FAILED: ' + ', '.join(failed)} "
        f"in {seconds:.1f} s",
        f"scaffolded, {PUBLISHED_TIMINGS['scaffold']}",
        not failed, seconds))
    return task


def cheat_stage(report: Report, workdir: Path, task: Path) -> None:
    """The matrix's cheat check, through the verifier's own filter: a
    submission rewriting a test file is ignored, clean tree untouched."""
    expected = json.loads((task / "tests/expected.json").read_text())
    root = expected["roots"][0]
    base = workdir / "cheat-check"
    _clear_scratch(base)
    sent, app = base / "sent", base / "app"
    for tree in (sent, app):
        (tree / root).mkdir(parents=True)
        (tree / root / "keep.ts").write_text("export const keep = 1\n")
        (tree / root / "evil.test.ts").write_text("// original tests\n")
    # Rewrite an existing test file, as the matrix's cheat did.
    (sent / root / "evil.test.ts").write_text("// rewritten tests\n")
    verifier = CHECKOUT / "pipeline" / "verifier"
    if str(verifier) not in sys.path:
        sys.path.insert(0, str(verifier))
    try:
        from grade import take_submission
    except ImportError as error:
        raise Abort(f"verifier not found under {verifier} ({error}); "
                    "run from a checkout of agent-replay-evals") from error
    started = time.monotonic()
    patch, ignored = take_submission(sent, app, expected["roots"],
                                     expected["sources"])
    ok = (ignored == [f"{root}/evil.test.ts"] and patch == ""
          and (app / root / "evil.test.ts").read_text() == "// original tests\n")
    report.stages.append(Stage(
        "Cheat: test-file rewrite ignored",
        "ignored, clean tree untouched" if ok
        else f"patch={patch!r} ignored={ignored}",
        "ignored ✔", ok, time.monotonic() - started))


def _vitest_counts(report_file: Path) -> tuple[int, int] | None:
    """(failed, passed) from a Vitest JSON report, or None if the runner
    never produced a usable one."""
    try:
        data = json.loads(report_file.read_text())
        return int(data["numFailedTests"]), int(data["numPassedTests"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def gate_stages(report: Report, clone: Path, workdir: Path,
                candidate: Candidate, task: Path, pnpm: list[str],
                runner: Runner) -> None:
    gate = workdir / "gate"
    if gate.is_symlink():
        raise Abort(f"{gate} is a symlink; refusing to write through it")
    # Reconcile Git's registrations even when the directory is already
    # gone, or a stale registration rejects the worktree add below.
    runner(["git", "-C", str(clone), "worktree", "remove", "--force",
            str(gate)], None)
    runner(["git", "-C", str(clone), "worktree", "prune"], None)
    _clear_scratch(gate)
    parent = _must(runner(
        ["git", "-C", str(clone), "rev-parse", f"{candidate.commit}^"],
        None), "git rev-parse").output.strip()
    _must(runner(["git", "-C", str(clone), "worktree", "add", "--detach",
                  str(gate), parent], None), "git worktree add")
    # Install the hidden tests over the parent tree, as the matrix did.
    for test in candidate.tests:
        destination = gate / test
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(task / "tests/suites" / test, destination)

    install = runner([*pnpm, "install", "--frozen-lockfile"], gate)
    report.stages.append(Stage(
        "Environment setup (pnpm install)",
        f"exit {install.returncode} in {install.seconds:.1f} s "
        f"(via {' '.join(pnpm)})",
        PUBLISHED_TIMINGS["install"],
        install.returncode == 0, install.seconds))
    if install.returncode != 0:
        tail = "\n".join(install.output.strip().splitlines()[-5:])
        raise Abort(f"pnpm install failed; gates cannot run:\n{tail}")

    def vitest(name: str) -> tuple[Result, tuple[int, int] | None]:
        # A nonzero exit alone is not proof: a startup crash also exits
        # nonzero. Require the JSON report to show tests actually ran.
        report_file = workdir / f"{name}-vitest-report.json"
        report_file.unlink(missing_ok=True)
        result = runner(
            ["node", "node_modules/vitest/vitest.mjs", "run",
             "--reporter=default", "--reporter=json",
             f"--outputFile.json={report_file}", *candidate.tests], gate)
        return result, _vitest_counts(report_file)

    nop, nop_counts = vitest("nop")
    nop_ok = nop.returncode != 0 and nop_counts is not None and nop_counts[0] >= 1
    report.stages.append(Stage(
        "Gate: nop (do nothing) → fail",
        f"exit {nop.returncode}, "
        + (f"{nop_counts[0]} tests failed" if nop_counts
           else "no usable vitest report")
        + f", in {nop.seconds:.1f} s (whole suite file)",
        f"fail ✔, {PUBLISHED_TIMINGS['nop']}",
        nop_ok, nop.seconds))

    _must(runner(["git", "-C", str(gate), "apply",
                  str(task / "solution/golden.patch")], None),
          "git apply golden patch")
    oracle, oracle_counts = vitest("oracle")
    oracle_ok = (oracle.returncode == 0 and oracle_counts is not None
                 and oracle_counts[0] == 0 and oracle_counts[1] >= 1)
    report.stages.append(Stage(
        "Gate: oracle (golden patch) → pass",
        f"exit {oracle.returncode}, "
        + (f"{oracle_counts[1]} tests passed" if oracle_counts
           else "no usable vitest report")
        + f", in {oracle.seconds:.1f} s (whole suite file)",
        f"pass ✔, {PUBLISHED_TIMINGS['oracle']}",
        oracle_ok, oracle.seconds))
    if not oracle_ok:
        report.notes.append("Oracle gate output tail:\n"
                            + "\n".join(oracle.output.strip().splitlines()[-10:]))


def resolve_pnpm(runner: Runner) -> tuple[list[str], str, str | None] | None:
    """The pnpm command, its version, and a note if the installed pnpm
    was not the pinned one and a pinned launcher took over — lockfile
    behavior is part of what is being reproduced."""
    pnpm = find_pnpm()
    if pnpm is None:
        return None
    version = runner([*pnpm, "--version"], None).output.strip()
    if pnpm == ["pnpm"] and version != PNPM_VERSION:
        for launcher in (["corepack", "pnpm"],
                         ["npx", "--yes", f"pnpm@{PNPM_VERSION}"]):
            if shutil.which(launcher[0]):
                pinned = runner([*launcher, "--version"], None).output.strip()
                return launcher, pinned, (
                    f"Installed pnpm is {version or 'unknown'}, not the "
                    f"pinned {PNPM_VERSION}; used {' '.join(launcher)} instead.")
    return pnpm, version, None


@contextlib.contextmanager
def _workdir_lock(workdir: Path):
    """One run per work directory: concurrent runs would delete each
    other's gate tree and scaffold."""
    try:
        import fcntl
    except ImportError:  # non-POSIX: no lock, documented scratch dir
        yield
        return
    handle = open(workdir / f"{MARKER}.lock", "a+")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Abort(f"another reproduce run is using {workdir}; "
                        "wait for it or pick another --workdir")
        yield
    finally:
        handle.close()


def _claim_workdir(workdir: Path) -> None:
    """Refuse to delete fixed subpaths in a directory we did not create:
    a marker proves an earlier run owned them."""
    if (workdir / MARKER).exists():
        return
    present = [name for name in FIXED_PATHS if (workdir / name).exists()]
    if present:
        raise Abort(f"{workdir} already contains {', '.join(present)} but "
                    f"no {MARKER} marker; refusing to overwrite data this "
                    "command did not create — pick another --workdir")
    (workdir / MARKER).write_text("orl reproduce work directory\n")


def reproduce(workdir: Path, skip_gates: bool = False,
              synthetic_only: bool = False, runner: Runner = run_command,
              repo_url: str = REPO_URL, revision: str = REVISION,
              expected_candidates: int = EXPECTED_CANDIDATES,
              expected_fixes: int = EXPECTED_FIXES) -> Report:
    report = Report(workdir=workdir, repo_url=repo_url, revision=revision,
                    partial=skip_gates or synthetic_only)
    report.environment.append(
        f"Python {platform.python_version()} on {platform.platform()}")
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        with _workdir_lock(workdir):
            _claim_workdir(workdir)
            _reproduce(report, workdir, skip_gates, synthetic_only, runner,
                       repo_url, revision, expected_candidates, expected_fixes)
    except Abort as error:
        report.notes.append(f"Aborted: {error}")
        report.stages.append(Stage("Completion", "aborted (see notes)",
                                   "all stages run", False))
    return report


def _reproduce(report: Report, workdir: Path, skip_gates: bool,
               synthetic_only: bool, runner: Runner, repo_url: str,
               revision: str, expected_candidates: int,
               expected_fixes: int) -> None:
    synthetic_stage(report, runner)
    if synthetic_only:
        return
    clone = clone_stage(report, workdir, runner, repo_url, revision)
    candidates = mine_stage(report, clone, runner, revision,
                            expected_candidates, expected_fixes)
    candidate = select_candidate(candidates)
    task = scaffold_stage(report, clone, workdir, candidate, repo_url)
    cheat_stage(report, workdir, task)
    if skip_gates:
        report.notes.append(
            "Gates skipped (--skip-gates): clone, mining, scaffolding, "
            "and the cheat check ran; nop/oracle need Node and pnpm.")
        return
    resolved = resolve_pnpm(runner)
    if resolved is None:  # preflight in main() catches this first
        raise Abort("pnpm not found (tried pnpm, corepack, npx)")
    pnpm, pnpm_version, pnpm_note = resolved
    if pnpm_note:
        report.notes.append(pnpm_note)
    node = runner(["node", "--version"], None)
    if node.returncode == 0:
        report.environment.append(f"Node {node.output.strip()}")
    report.environment.append(
        f"pnpm {pnpm_version or 'unknown'} via {' '.join(pnpm)}")
    gate_stages(report, clone, workdir, candidate, task, pnpm, runner)


def default_workdir() -> Path:
    """Under the user cache, not /tmp: the gate tree's node_modules alone
    outgrows small tmpfs mounts, and reusing the directory makes reruns
    skip the clone. Delete it to force a fully cold run."""
    cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(cache).expanduser() if cache else Path.home() / ".cache"
    return base / "agent-replay-evals" / "reproduce"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orl reproduce",
        description="Reproduce the zustand row of docs/VALIDATION-MATRIX.md "
                    "end to end: synthetic battery, pinned clone, mining, "
                    "scaffolding, and the nop/oracle/cheat gates. Needs "
                    "git, network, and (for the gates) Node with pnpm, "
                    "corepack, or npx. See docs/REPRODUCE.md.")
    parser.add_argument("--workdir", type=Path, metavar="DIR",
                        help="where the clone, scaffolded task, gate tree, "
                             "and report go (default: "
                             "~/.cache/agent-replay-evals/reproduce; must be "
                             "outside this repository)")
    parser.add_argument("--skip-gates", action="store_true",
                        help="stop after mining, scaffolding, and the cheat "
                             "check (no Node/pnpm needed)")
    parser.add_argument("--synthetic-only", action="store_true",
                        help="run only the offline synthetic battery "
                             "(CI smoke check)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if args.synthetic_only and args.skip_gates:
        build_parser().error("--synthetic-only and --skip-gates are exclusive")
    workdir = (args.workdir.expanduser() if args.workdir is not None
               else default_workdir()).resolve()
    for tree in {CHECKOUT.resolve(), REPO.resolve()}:
        if workdir == tree or tree in workdir.parents:
            build_parser().error(
                f"work directory {workdir} is inside {tree}; generated "
                "task material (golden patch, hidden suites) must stay "
                "outside the public tree")

    missing = []
    if not args.synthetic_only and not shutil.which("git"):
        missing.append("git")
    if not args.synthetic_only and not args.skip_gates:
        if not shutil.which("node"):
            missing.append("node")
        if find_pnpm() is None:
            missing.append("pnpm (or corepack, or npx)")
    if missing:
        sys.exit("orl reproduce: missing required tools: "
                 + ", ".join(missing) + " — see docs/REPRODUCE.md")

    workdir.mkdir(parents=True, exist_ok=True)

    report = reproduce(workdir, skip_gates=args.skip_gates,
                       synthetic_only=args.synthetic_only)
    rendered = report.render()
    (workdir / "reproduce-report.md").write_text(rendered)
    print(rendered)
    print(f"report written to {workdir / 'reproduce-report.md'}")
    if not report.ok:
        sys.exit(1)
    return 0


if __name__ == "__main__":
    main()
