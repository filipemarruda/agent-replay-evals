"""`orl reproduce`: plumbing against a tiny fixture repository.

The heavy external commands (pnpm install, vitest) are faked through the
runner seam; git, mining, scaffolding, and the cheat check run for real
on a two-commit repository shaped like the zustand row it reproduces.
The real end-to-end run is manual/one-command, not CI (docs/REPRODUCE.md).
"""

import json
import subprocess
from pathlib import Path
import sys
import types

import pytest

from orl import cli, reproduce
from orl.mine import Candidate
from orl.reproduce import Abort, Report, Result, Stage


@pytest.fixture
def fixture(tmp_path):
    """A zustand-shaped history: one fix, one source, one test."""
    repo = tmp_path / "fixture"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)

    def commit(files, message):
        for name, text in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        for argv in (["add", "-A"],
                     ["-c", "user.name=a", "-c", "user.email=a@b",
                      "commit", "-qm", message]):
            subprocess.run(["git", "-C", str(repo), *argv], check=True)
        return subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    commit({"src/a.ts": "old\n", "tests/a.test.ts": "old test\n",
            "package.json": "{}\n"}, "chore: init")
    head = commit({"src/a.ts": "new\n", "tests/a.test.ts": "new test\n"},
                  "fix(core): the thing (#1)")
    return repo, head


def fake_runner(install_rc=0, vitest=None):
    """Real git/node; pnpm install and vitest faked. Vitest passes iff
    the golden patch has been applied to the gate tree."""
    def runner(command, cwd=None):
        joined = " ".join(command)
        if command == ["node", "--version"]:
            return Result(0, "v24.0.0", 0.01)
        if command[-1] == "--version":  # pnpm / corepack / npx launcher
            return Result(0, reproduce.PNPM_VERSION, 0.01)
        if "--frozen-lockfile" in command:
            return Result(install_rc, "installed", 0.01)
        if "vitest.mjs" in joined:
            applied = "new" in (cwd / "src/a.ts").read_text()
            rc = vitest if vitest is not None else (0 if applied else 1)
            failed = 0 if rc == 0 else 2
            for arg in command:
                if arg.startswith("--outputFile.json="):
                    Path(arg.split("=", 1)[1]).write_text(json.dumps(
                        {"numFailedTests": failed,
                         "numPassedTests": 3 - failed}))
            return Result(rc, "vitest", 0.01)
        return reproduce.run_command(command, cwd)
    return runner


def run_fixture(tmp_path, fixture, monkeypatch, **overrides):
    repo, head = fixture
    monkeypatch.setattr(reproduce, "find_pnpm", lambda: ["pnpm"])
    options = dict(runner=fake_runner(), repo_url=str(repo), revision=head,
                   expected_candidates=1, expected_fixes=1)
    options.update(overrides)
    return reproduce.reproduce(tmp_path / "work", **options)


def stage(report, fragment):
    return next(s for s in report.stages if fragment in s.name)


def test_full_plumbing_matches(tmp_path, fixture, monkeypatch):
    report = run_fixture(tmp_path, fixture, monkeypatch)
    assert report.ok, report.render()
    assert "1 candidate (1 fix)" in stage(report, "Mine").reproduced
    assert stage(report, "Scaffold").ok
    assert stage(report, "Cheat").ok
    assert stage(report, "nop").ok and stage(report, "oracle").ok
    rendered = report.render()
    assert "matches the published report" in rendered
    # Aggregate only: the candidate's subject never reaches the report.
    assert "the thing" not in rendered
    # Generated material stayed in the work directory.
    task = tmp_path / "work/tasks/zustand-reproduce"
    assert (task / "solution/golden.patch").is_file()
    assert (tmp_path / "work/gate/src/a.ts").read_text() == "new\n"


def test_rerun_reuses_clone_and_gate_tree(tmp_path, fixture, monkeypatch):
    assert run_fixture(tmp_path, fixture, monkeypatch).ok
    second = run_fixture(tmp_path, fixture, monkeypatch)
    assert second.ok, second.render()
    assert "reused" in stage(second, "Clone").reproduced


def test_skip_gates_needs_no_pnpm(tmp_path, fixture, monkeypatch):
    monkeypatch.setattr(reproduce, "find_pnpm", lambda: None)
    report = run_fixture(tmp_path, fixture, monkeypatch, skip_gates=True)
    assert report.ok, report.render()
    assert not any("Gate:" in s.name for s in report.stages)
    assert any("Gates skipped" in note for note in report.notes)


def test_count_mismatch_is_reported_not_hidden(tmp_path, fixture, monkeypatch):
    report = run_fixture(tmp_path, fixture, monkeypatch, expected_candidates=31)
    assert not report.ok
    assert stage(report, "Mine").verdict == "MISMATCH"
    # Later stages still ran, so the report shows how far it got.
    assert stage(report, "oracle").ok
    assert "DOES NOT match" in report.render()


def test_nop_passing_is_a_mismatch(tmp_path, fixture, monkeypatch):
    report = run_fixture(tmp_path, fixture, monkeypatch,
                         runner=fake_runner(vitest=0))
    assert not report.ok
    assert stage(report, "nop").verdict == "MISMATCH"


def test_oracle_failing_is_a_mismatch_with_output(tmp_path, fixture, monkeypatch):
    report = run_fixture(tmp_path, fixture, monkeypatch,
                         runner=fake_runner(vitest=1))
    assert not report.ok
    assert stage(report, "oracle").verdict == "MISMATCH"
    assert any("Oracle gate output" in note for note in report.notes)


def test_install_failure_aborts_gates(tmp_path, fixture, monkeypatch):
    report = run_fixture(tmp_path, fixture, monkeypatch,
                         runner=fake_runner(install_rc=1))
    assert not report.ok
    assert stage(report, "Environment setup").verdict == "MISMATCH"
    assert stage(report, "Completion").verdict == "MISMATCH"
    assert any("pnpm install failed" in note for note in report.notes)


def test_unreachable_repository_aborts_cleanly(tmp_path, fixture, monkeypatch):
    report = run_fixture(tmp_path, fixture, monkeypatch,
                         repo_url=str(tmp_path / "nope"))
    assert not report.ok
    assert any("Aborted" in note for note in report.notes)


def test_existing_non_clone_workdir_is_refused(tmp_path, fixture, monkeypatch):
    (tmp_path / "work/zustand").mkdir(parents=True)
    (tmp_path / "work/zustand/file.txt").write_text("x")
    report = run_fixture(tmp_path, fixture, monkeypatch)
    assert not report.ok
    assert any("no .orl-reproduce marker" in note for note in report.notes)


def test_clone_at_wrong_revision_is_refused(tmp_path, fixture, monkeypatch):
    assert run_fixture(tmp_path, fixture, monkeypatch).ok
    repo, _head = fixture
    parent = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD^"], text=True).strip()
    report = run_fixture(tmp_path, fixture, monkeypatch, revision=parent)
    assert not report.ok
    assert any("not at" in note for note in report.notes)


def candidate(kind="fix", sources=("src/a.ts",), tests=("tests/a.test.ts",)):
    return Candidate("a" * 40, kind, 1, "fix: x (#1)", list(sources), list(tests))


def test_select_candidate_rule():
    chosen = candidate()
    earlier = [candidate(kind="feat"), candidate(sources=("src/a.ts", "src/b.ts")),
               candidate(tests=("tests/a.test.ts", "tests/b.test.ts")),
               candidate(sources=("a.ts",)), chosen]
    assert reproduce.select_candidate(earlier) is chosen
    with pytest.raises(Abort):
        reproduce.select_candidate([candidate(kind="feat")])


@pytest.mark.parametrize("available,expected", [
    ({"pnpm", "corepack", "npx"}, ["pnpm"]),
    ({"corepack", "npx"}, ["corepack", "pnpm"]),
    ({"npx"}, ["npx", "--yes", f"pnpm@{reproduce.PNPM_VERSION}"]),
    (set(), None),
])
def test_find_pnpm_precedence(monkeypatch, available, expected):
    monkeypatch.setattr(reproduce.shutil, "which",
                        lambda name: f"/bin/{name}" if name in available else None)
    assert reproduce.find_pnpm() == expected


def test_scaffold_checks_catch_a_leaking_patch(tmp_path, fixture, monkeypatch):
    repo, head = fixture

    def leaking_create(**kwargs):
        task = kwargs["tasks"] / kwargs["name"]
        (task / "solution").mkdir(parents=True)
        (task / "tests").mkdir(parents=True)
        (task / "solution/golden.patch").write_text("diff tests/a.test.ts\n")
        (task / "tests/expected.json").write_text(json.dumps(
            {"roots": ["src"], "sources": ["src/*"], "suites": [],
             "runner": {"command": ["node", "node_modules/vitest/vitest.mjs"],
                        "env": {}, "driver": "{id}.test.ts"}}))
        return task

    monkeypatch.setattr(reproduce.scaffold, "create", leaking_create)
    report = Report(workdir=tmp_path)
    reproduce.scaffold_stage(report, repo, tmp_path,
                             candidate(), str(repo))
    assert stage(report, "Scaffold").verdict == "MISMATCH"
    assert "hidden tests not in golden patch" in stage(report, "Scaffold").reproduced
    assert head  # fixture sanity


def test_cheat_check_catch_a_filter_that_lets_tests_through(tmp_path, monkeypatch):
    task = tmp_path / "task"
    (task / "tests").mkdir(parents=True)
    (task / "tests/expected.json").write_text(json.dumps(
        {"roots": ["src"], "sources": ["src/*"]}))
    fake_grade = types.SimpleNamespace(
        take_submission=lambda sent, app, roots, sources: ("patch", []))
    monkeypatch.setitem(sys.modules, "grade", fake_grade)
    report = Report(workdir=tmp_path)
    reproduce.cheat_stage(report, tmp_path, task)
    assert stage(report, "Cheat").verdict == "MISMATCH"


def test_synthetic_only_via_main(tmp_path, capsys):
    workdir = tmp_path / "work"
    assert reproduce.main(["--synthetic-only", "--workdir", str(workdir)]) == 0
    assert "Partial reproduction" in capsys.readouterr().out
    assert (workdir / "reproduce-report.md").is_file()


def test_default_workdir_is_under_user_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    assert reproduce.default_workdir() == \
        tmp_path / "cache/agent-replay-evals/reproduce"
    assert reproduce.main(["--synthetic-only"]) == 0
    assert (tmp_path / "cache/agent-replay-evals/reproduce"
            / "reproduce-report.md").is_file()
    monkeypatch.delenv("XDG_CACHE_HOME")
    assert reproduce.default_workdir().parts[-3:] == \
        (".cache", "agent-replay-evals", "reproduce")


def test_main_exits_nonzero_on_mismatch(tmp_path, monkeypatch, capsys):
    def mismatched(workdir, **kwargs):
        report = Report(workdir=workdir)
        report.stages.append(Stage("Mine", "30", "31", False))
        return report

    monkeypatch.setattr(reproduce, "reproduce", mismatched)
    monkeypatch.setattr(reproduce.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(reproduce, "find_pnpm", lambda: ["pnpm"])
    with pytest.raises(SystemExit) as exit:
        reproduce.main(["--workdir", str(tmp_path / "work")])
    assert exit.value.code == 1
    assert (tmp_path / "work/reproduce-report.md").is_file()
    capsys.readouterr()


def test_workdir_inside_repository_is_refused():
    with pytest.raises(SystemExit) as exit:
        reproduce.main(["--workdir", str(reproduce.REPO / "reproduce-work")])
    assert exit.value.code == 2
    assert not (reproduce.REPO / "reproduce-work").exists()


def test_exclusive_flags_and_missing_tools(monkeypatch):
    with pytest.raises(SystemExit) as exit:
        reproduce.main(["--synthetic-only", "--skip-gates"])
    assert exit.value.code == 2
    monkeypatch.setattr(reproduce.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit) as exit:
        reproduce.main([])
    assert "missing required tools" in str(exit.value.code)
    assert "git" in str(exit.value.code) and "node" in str(exit.value.code)


def test_help_and_cli_registration(capsys):
    cli.main(["--help"])
    assert "reproduce" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exit:
        cli.main(["reproduce", "--help"])
    assert exit.value.code == 0
    out = capsys.readouterr().out
    for option in ("--workdir", "--skip-gates", "--synthetic-only"):
        assert option in out


def test_run_command_captures_output_and_failure():
    ok = reproduce.run_command([sys.executable, "-c", "print('hi')"])
    assert ok.returncode == 0 and ok.output == "hi\n" and ok.seconds >= 0
    bad = reproduce.run_command([sys.executable, "-c", "raise SystemExit(3)"])
    assert bad.returncode == 3


def test_nop_startup_crash_is_not_proof(tmp_path, fixture, monkeypatch):
    """A nonzero exit with no vitest report (crash before tests ran)
    must not count as the nop gate failing, even if oracle passes."""
    inner = fake_runner()
    calls = {"vitest": 0}

    def crashing(command, cwd=None):
        if "vitest.mjs" in " ".join(command):
            calls["vitest"] += 1
            if calls["vitest"] == 1:
                return Result(1, "startup crash", 0.01)  # no report written
        return inner(command, cwd)

    report = run_fixture(tmp_path, fixture, monkeypatch, runner=crashing)
    assert not report.ok
    assert stage(report, "nop").verdict == "MISMATCH"
    assert "no usable vitest report" in stage(report, "nop").reproduced
    assert stage(report, "oracle").ok


def test_failed_clone_can_be_retried(tmp_path, fixture, monkeypatch):
    bad = run_fixture(tmp_path, fixture, monkeypatch,
                      repo_url=str(tmp_path / "nope"))
    assert not bad.ok
    assert not (tmp_path / "work/zustand").exists()
    assert run_fixture(tmp_path, fixture, monkeypatch).ok


def test_symlinked_scratch_is_refused(tmp_path, fixture, monkeypatch):
    work = tmp_path / "work"
    (work / "tasks").mkdir(parents=True)
    (work / reproduce.MARKER).write_text("x")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (work / "tasks/zustand-reproduce").symlink_to(elsewhere)
    report = run_fixture(tmp_path, fixture, monkeypatch)
    assert not report.ok
    assert any("symlink" in note or "not a plain directory" in note
               for note in report.notes)


def test_concurrent_run_is_refused(tmp_path, fixture, monkeypatch):
    fcntl = pytest.importorskip("fcntl")
    work = tmp_path / "work"
    work.mkdir()
    handle = open(work / f"{reproduce.MARKER}.lock", "a+")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        report = run_fixture(tmp_path, fixture, monkeypatch)
    finally:
        handle.close()
    assert not report.ok
    assert any("another reproduce run" in note for note in report.notes)


def test_orl_repo_elsewhere_does_not_break_assets(tmp_path, fixture, monkeypatch):
    monkeypatch.setattr(reproduce, "REPO", tmp_path / "task-repo")
    report = run_fixture(tmp_path, fixture, monkeypatch)
    assert report.ok, report.render()


def test_unpinned_installed_pnpm_uses_pinned_launcher(tmp_path, fixture,
                                                      monkeypatch):
    inner = fake_runner()

    def old_pnpm(command, cwd=None):
        if command == ["pnpm", "--version"]:
            return Result(0, "9.0.0", 0.01)
        return inner(command, cwd)

    monkeypatch.setattr(reproduce.shutil, "which",
                        lambda name: "/bin/npx" if name == "npx" else None)
    report = run_fixture(tmp_path, fixture, monkeypatch, runner=old_pnpm)
    assert report.ok, report.render()
    assert any("not the pinned" in note for note in report.notes)
    assert any(f"pnpm {reproduce.PNPM_VERSION} via npx" in line
               for line in report.environment)


def test_default_workdir_inside_repository_is_refused(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(reproduce.CHECKOUT / ".cache"))
    with pytest.raises(SystemExit) as exit:
        reproduce.main([])
    assert exit.value.code == 2
    assert not (reproduce.CHECKOUT / ".cache/agent-replay-evals").exists()


def test_run_command_timeout_is_a_reported_failure(monkeypatch):
    def stall(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"],
                                        output=b"partial")
    monkeypatch.setattr(reproduce.subprocess, "run", stall)
    result = reproduce.run_command(["git", "fetch"], timeout=5)
    assert result.returncode == 124
    assert "timed out after 5 s" in result.output


def test_run_command_real_timeout():
    result = reproduce.run_command(
        [sys.executable, "-c", "import time; print('started', flush=True); "
                               "time.sleep(30)"], timeout=1)
    assert result.returncode == 124
    assert "started" in result.output
