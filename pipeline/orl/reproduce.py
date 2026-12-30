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


def run_command(command: list[str], cwd: Path | None = None) -> Result:
    env = os.environ | {
        # Fail instead of prompting: a reproduction must never hang
        # waiting for credentials or a corepack download confirmation.
        "GIT_TERMINAL_PROMPT": "0",
        "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
        "CI": "1",
    }
    started = time.monotonic()
    done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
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
        lines += ["", "**Reproduction "
                  + ("matches the published report.**" if self.ok
                     else "DOES NOT match the published report.**")]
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
    script = REPO / "examples" / "synthetic-task" / "validate.py"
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
    report.stages.append(Stage(
        "Clone zustand at pinned revision",
        f"{revision[:10]}, depth 1000, blob:none",
        "shallow partial clone", None, seconds))
    return clone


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


def scaffold_stage(report: Report, clone: Path, workdir: Path,
                   candidate: Candidate, repo_url: str) -> Path:
    root = candidate.sources[0].split("/")[0]
    tasks = workdir / "tasks"
    # Our own generated skeleton from an earlier run: start clean so a
    # changed selection rule cannot mix revisions.
    shutil.rmtree(tasks / "zustand-reproduce", ignore_errors=True)
    target = Target(repo_url=repo_url, namespace="zustand-reproduce",
                    base_image="node:24-bookworm", app_user="node",
                    install_command="pnpm install --frozen-lockfile",
                    runner=VITEST_RUNNER)
    started = time.monotonic()
    task = scaffold.create(name="zustand-reproduce", commit=candidate.commit,
                           parent=f"{candidate.commit}^",
                           sources=[f"{root}/*"], repo=clone, tasks=tasks,
                           target=target)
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
    shutil.rmtree(base, ignore_errors=True)
    sent, app = base / "sent", base / "app"
    for tree in (sent, app):
        (tree / root).mkdir(parents=True)
        (tree / root / "keep.ts").write_text("export const keep = 1\n")
    (sent / root / "evil.test.ts").write_text("// rewritten tests\n")
    verifier = REPO / "pipeline" / "verifier"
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
          and not (app / root / "evil.test.ts").exists())
    report.stages.append(Stage(
        "Cheat: test-file rewrite ignored",
        "ignored, clean tree untouched" if ok
        else f"patch={patch!r} ignored={ignored}",
        "ignored ✔", ok, time.monotonic() - started))


def gate_stages(report: Report, clone: Path, workdir: Path,
                candidate: Candidate, task: Path, pnpm: list[str],
                runner: Runner) -> None:
    gate = workdir / "gate"
    if gate.exists():
        runner(["git", "-C", str(clone), "worktree", "remove", "--force",
                str(gate)], None)
        shutil.rmtree(gate, ignore_errors=True)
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

    vitest = ["node", "node_modules/vitest/vitest.mjs", "run", *candidate.tests]
    nop = runner(vitest, gate)
    report.stages.append(Stage(
        "Gate: nop (do nothing) → fail",
        f"exit {nop.returncode} in {nop.seconds:.1f} s (whole suite file)",
        f"fail ✔, {PUBLISHED_TIMINGS['nop']}",
        nop.returncode != 0, nop.seconds))

    _must(runner(["git", "-C", str(gate), "apply",
                  str(task / "solution/golden.patch")], None),
          "git apply golden patch")
    oracle = runner(vitest, gate)
    report.stages.append(Stage(
        "Gate: oracle (golden patch) → pass",
        f"exit {oracle.returncode} in {oracle.seconds:.1f} s (whole suite file)",
        f"pass ✔, {PUBLISHED_TIMINGS['oracle']}",
        oracle.returncode == 0, oracle.seconds))
    if oracle.returncode != 0:
        report.notes.append("Oracle gate output tail:\n"
                            + "\n".join(oracle.output.strip().splitlines()[-10:]))


def reproduce(workdir: Path, skip_gates: bool = False,
              synthetic_only: bool = False, runner: Runner = run_command,
              repo_url: str = REPO_URL, revision: str = REVISION,
              expected_candidates: int = EXPECTED_CANDIDATES,
              expected_fixes: int = EXPECTED_FIXES) -> Report:
    report = Report(workdir=workdir, repo_url=repo_url, revision=revision)
    report.environment.append(
        f"Python {platform.python_version()} on {platform.platform()}")
    try:
        synthetic_stage(report, runner)
        if synthetic_only:
            return report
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
            return report
        pnpm = find_pnpm()
        if pnpm is None:  # preflight in main() catches this first
            raise Abort("pnpm not found (tried pnpm, corepack, npx)")
        node = runner(["node", "--version"], None)
        if node.returncode == 0:
            report.environment.append(f"Node {node.output.strip()}")
        gate_stages(report, clone, workdir, candidate, task, pnpm, runner)
    except Abort as error:
        report.notes.append(f"Aborted: {error}")
        report.stages.append(Stage("Completion", "aborted (see notes)",
                                   "all stages run", False))
    return report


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
    if args.workdir is not None:
        workdir = args.workdir.expanduser().resolve()
        if workdir == REPO.resolve() or REPO.resolve() in workdir.parents:
            build_parser().error(
                f"--workdir {workdir} is inside this repository; generated "
                "task material (golden patch, hidden suites) must stay "
                "outside the public tree")
    else:
        workdir = None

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

    if workdir is None:
        workdir = default_workdir()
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
