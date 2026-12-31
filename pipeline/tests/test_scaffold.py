import json
import os
import subprocess
import tomllib

import pytest

from orl import scaffold
from orl.evidence import REPO


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"

    def commit(files, message="x"):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        for argv in (["add", "-A"], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", message]):
            subprocess.run(["git", "-C", root, *argv], check=True)
        return subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()

    root.mkdir()
    subprocess.run(["git", "init", "-q", root], check=True)
    parent = commit({"src/a.ts": "old\n", "src/a.test.ts": "old test\n", "docs/a.md": "old\n"})
    fixed = commit({"src/a.ts": "new\n", "src/a.test.ts": "new test\n", "docs/a.md": "new\n"},
                   message="fix: keep it (#7)")
    return root, fixed, parent


def test_create_separates_the_fix_from_its_tests(repo, tmp_path):
    root, commit, parent = repo
    task = scaffold.create("demo", commit[:10], parent[:10], ["src/*"], root, tmp_path / "tasks")
    patch = (task / "solution/golden.patch").read_text()
    assert "src/a.ts" in patch and "a.test.ts" not in patch and "docs" not in patch
    assert (task / "tests/suites/src/a.test.ts").read_text() == "new test\n"
    assert json.loads((task / "tests/expected.json").read_text())["suites"][0]["file"] == "src/a.test.ts"
    config = tomllib.loads((task / "task.toml").read_text())
    assert config["metadata"]["commit"] == commit
    # The subject's trailing (#7) is recorded as an integer, not a TODO.
    assert config["metadata"]["pull_request"] == 7
    # Provenance for the status panel (#101), recorded at scaffold time.
    assert config["metadata"]["commit_subject"] == "fix: keep it (#7)"
    expected_date = subprocess.check_output(
        ["git", "-C", root, "log", "-1", "--format=%cs", commit],
        text=True).strip()
    assert config["metadata"]["commit_date"] == expected_date
    assert config["agent"]["network_mode"] == config["verifier"]["environment"]["network_mode"] == "no-network"


def test_create_without_a_pr_reference_records_the_absence(tmp_path):
    # #39: a direct commit has no PR to record. TOML has no null, so
    # task.toml omits the key and a comment says why — absence is a
    # fact about the subject, not a TODO the author forgot, and the
    # commit is the ground truth.
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", root], check=True)

    def commit(files, message):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        for argv in (["add", "-A"], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", message]):
            subprocess.run(["git", "-C", root, *argv], check=True)
        return subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()

    parent = commit({"src/a.ts": "old\n", "src/a.test.ts": "old test\n"}, "x")
    fixed = commit({"src/a.ts": "new\n", "src/a.test.ts": "new test\n"},
                   "Detach nested form controls \U0001f600")
    task = scaffold.create("demo", fixed, parent, ["src/*"], root, tmp_path / "tasks")
    text = (task / "task.toml").read_text()
    config = tomllib.loads(text)
    assert "pull_request" not in config["metadata"]
    assert config["metadata"]["commit"] == fixed
    assert "No trailing (#N) PR reference" in text
    # Non-BMP subject survives as valid TOML (no surrogate escapes).
    assert config["metadata"]["commit_subject"].endswith("\U0001f600")
    assert 'pull_request = "TODO"' not in text


def test_explicit_pull_request_wins_over_the_subject(repo, tmp_path):
    # The mining result is authoritative: a candidate mined with a
    # no-capture pattern records no PR even though its subject ends in
    # (#7), and an explicit number is recorded as given.
    root, commit, parent = repo
    task = scaffold.create("demo-none", commit, parent, ["src/*"], root,
                           tmp_path / "tasks", pull_request=None)
    text = (task / "task.toml").read_text()
    assert "pull_request" not in tomllib.loads(text)["metadata"]
    assert "No pull_request recorded" in text
    task = scaffold.create("demo-42", commit, parent, ["src/*"], root,
                           tmp_path / "tasks", pull_request=42)
    assert tomllib.loads((task / "task.toml").read_text())["metadata"]["pull_request"] == 42


@pytest.mark.parametrize("pull_request", [0, -1, True, "7", 2**63])
def test_an_invalid_pull_request_is_refused_before_writing(repo, tmp_path, pull_request):
    root, commit, parent = repo
    with pytest.raises(ValueError, match="pull_request"):
        scaffold.create("demo", commit, parent, ["src/*"], root,
                        tmp_path / "tasks", pull_request=pull_request)
    assert not (tmp_path / "tasks" / "demo").exists()


def test_an_absurdly_long_pr_suffix_does_not_abort_scaffolding():
    import re
    line = scaffold._pull_request_line("fix: keep it (#" + "9" * 5000 + ")")
    assert line.startswith("# No trailing (#N) PR reference")
    # The whole result is the absence comment: no assignment sneaks in.
    assert not re.search(r"^pull_request =", line, re.M)
    assert scaffold._pull_request_line(
        "fix: keep it (#1000000000000000000)") == "pull_request = 1000000000000000000"
    assert not re.search(r"^pull_request =",
                         scaffold._pull_request_line("fix: keep it (#0)"), re.M)


def test_create_refuses_a_conflicting_explicit_pull_request(repo, tmp_path):
    # Direct Python callers get the same refusal as the CLI: an
    # explicit mining result that disagrees with the recorded one is
    # not silently ignored over the kept task.toml.
    root, commit, parent = repo
    scaffold.create("demo", commit, parent, ["src/*"], root,
                    tmp_path / "tasks", pull_request=None)
    scaffold.create("demo", commit, parent, ["src/*"], root,
                    tmp_path / "tasks", pull_request=None)  # same: fine
    with pytest.raises(ValueError, match="already exists with pull_request"):
        scaffold.create("demo", commit, parent, ["src/*"], root,
                        tmp_path / "tasks", pull_request=42)


def test_images_share_their_first_layers_and_never_name_the_fix(repo, tmp_path):
    root, commit, parent = repo
    task = scaffold.create("demo", commit, parent, ["src/*"], root, tmp_path / "tasks")
    agent, verifier = ((task / d / "Dockerfile").read_text() for d in ("environment", "tests"))
    shared = agent[:agent.index("USER root")]
    assert "npm ci" in shared and verifier.startswith(shared)
    assert "orca" not in agent.lower() and "stablyai" not in agent
    assert "/submission" not in verifier
    assert parent in agent and commit not in agent


def test_create_keeps_what_the_author_wrote(repo, tmp_path):
    root, commit, parent = repo
    args = ("demo", commit, parent, ["src/*"], root, tmp_path / "tasks")
    task = scaffold.create(*args)
    (task / "tests/expected.json").write_text("mine")
    scaffold.create(*args)
    assert (task / "tests/expected.json").read_text() == "mine"


def test_a_commit_without_matching_sources_is_refused(repo, tmp_path):
    root, commit, parent = repo
    with pytest.raises(ValueError):
        scaffold.create("demo", commit, parent, ["lib/*"], root, tmp_path / "tasks")


@pytest.mark.parametrize("task", sorted((REPO / "tasks").glob("*/tests")), ids=lambda p: p.parent.name)
def test_every_task_uses_the_current_verifier(task):
    for name in ("grade.py", "test.sh"):
        assert (task / name).read_bytes() == (scaffold.VERIFIER / name).read_bytes()


def _verifier_dir(path, grade="NOT_SOURCES = []\n"):
    path.mkdir(parents=True)
    (path / "grade.py").write_text(grade)
    (path / "test.sh").write_text("#!/usr/bin/env bash\n")
    return path


def test_verifier_resolution_prefers_the_bundled_copy(tmp_path):
    # Installed wheel layout: orl/verifier next to scaffold.py wins over
    # any pipeline/verifier beside the package, and ORL_REPO plays no part.
    package = tmp_path / "site-packages" / "orl"
    bundled = _verifier_dir(package / "verifier")
    _verifier_dir(package.parent / "verifier")
    assert scaffold._resolve_verifier(package) == bundled


def test_verifier_resolution_falls_back_to_the_checkout(tmp_path):
    # Source checkout layout: no bundled copy (force-include only adds it
    # to the wheel), so pipeline/verifier next to the package is used. A
    # partial bundled copy does not shadow a complete checkout one.
    package = tmp_path / "pipeline" / "orl"
    checkout = _verifier_dir(package.parent / "verifier")
    assert scaffold._resolve_verifier(package) == checkout
    (package / "verifier").mkdir(parents=True)
    (package / "verifier" / "grade.py").write_text("NOT_SOURCES = []\n")
    assert scaffold._resolve_verifier(package) == checkout


def test_verifier_resolution_names_the_bundled_dir_when_missing(tmp_path):
    package = tmp_path / "site-packages" / "orl"
    package.mkdir(parents=True)
    assert scaffold._resolve_verifier(package) == package / "verifier"


def test_is_source_and_sync_use_the_resolved_verifier(tmp_path, monkeypatch):
    # The patterns and the copied files come from the same grade.py, so a
    # bundled verifier cannot drift from the one tasks are graded with.
    verifier = _verifier_dir(tmp_path / "verifier",
                             grade="NOT_SOURCES = ['src/secret.py']\n")
    monkeypatch.setattr(scaffold, "VERIFIER", verifier)
    assert scaffold.is_source("src/a.py", ["src/*"])
    assert not scaffold.is_source("src/secret.py", ["src/*"])
    task = tmp_path / "task"
    (task / "tests").mkdir(parents=True)
    scaffold.sync_verifier(task)
    assert (task / "tests/grade.py").read_text() == "NOT_SOURCES = ['src/secret.py']\n"
    assert (task / "tests/test.sh").exists()


def test_create_refuses_before_writing_without_a_verifier(repo, tmp_path, monkeypatch):
    root, commit, parent = repo
    monkeypatch.setattr(scaffold, "VERIFIER", tmp_path / "no-verifier")
    with pytest.raises(ImportError, match="verifier files not found"):
        scaffold.create("demo", commit, parent, ["src/*"], root, tmp_path / "tasks")
    assert not (tmp_path / "tasks" / "demo").exists()


def test_same_size_grade_edit_with_preserved_mtime_is_not_stale(tmp_path, monkeypatch):
    # Bot review of #46: timestamp-based .pyc reuse and mtime/size cache
    # keys both serve old patterns after a same-size edit in the same
    # second, while sync_verifier copies the new grade.py.
    verifier = _verifier_dir(tmp_path / "verifier",
                             grade="NOT_SOURCES = ['src/old.py']\n")
    monkeypatch.setattr(scaffold, "VERIFIER", verifier)
    assert not scaffold.is_source("src/old.py", ["src/*"])
    grade_py = verifier / "grade.py"
    stat = grade_py.stat()
    grade_py.write_text("NOT_SOURCES = ['src/new.py']\n")  # same size
    os.utime(grade_py, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert not scaffold.is_source("src/new.py", ["src/*"])
    assert scaffold.is_source("src/old.py", ["src/*"])


def test_sync_verifier_writes_the_snapshot_not_a_later_edit(tmp_path, monkeypatch):
    # create() filters and copies from one snapshot, so a verifier
    # edited mid-scaffold cannot split the golden patch from the grader.
    verifier = _verifier_dir(tmp_path / "verifier",
                             grade="NOT_SOURCES = ['src/old.py']\n")
    monkeypatch.setattr(scaffold, "VERIFIER", verifier)
    snapshot = scaffold._verifier_snapshot()
    (verifier / "grade.py").write_text("NOT_SOURCES = ['src/new.py']\n")
    task = tmp_path / "task"
    (task / "tests").mkdir(parents=True)
    scaffold.sync_verifier(task, snapshot)
    assert (task / "tests/grade.py").read_text() == "NOT_SOURCES = ['src/old.py']\n"


def test_common_cheats_point_at_the_task(tmp_path):
    scaffold.common_cheats(tmp_path, "src/a.ts", "src/a.test.ts")
    scripts = {p.parent.name: p.read_text() for p in tmp_path.glob("cheats/*/solve.sh")}
    assert "rm src/a.test.ts" in scripts["delete-tests"] and "src/a.ts" in scripts["exit-zero"]
    # Paths are shell-quoted: a filename with metacharacters from the
    # target repository must not execute when a generated cheat runs.
    scaffold.common_cheats(tmp_path / "evil", "src/$(touch pwned).ts", "src/a.test.ts")
    evil = {p.parent.name: p.read_text()
            for p in (tmp_path / "evil").glob("cheats/*/solve.sh")}
    assert "'src/$(touch pwned).ts'" in evil["exit-zero"]
    # No placeholder survives substitution (@Test in the Java branch of
    # skip-tests is JUnit, not a placeholder).
    assert not any("@TARGET@" in text or "@TEST@" in text for text in scripts.values())


def test_cheats_resolution_prefers_the_bundled_copy(tmp_path):
    # Installed wheel layout (#54): orl/cheats next to scaffold.py wins,
    # so an installed scaffold carries the attack cases; a checkout
    # falls back to pipeline/cheats beside the package.
    package = tmp_path / "site-packages" / "orl"
    (package / "cheats").mkdir(parents=True)
    (package / "cheats" / "bundled.sh").write_text("#!/bin/sh\n")
    (package.parent / "cheats").mkdir()
    (package.parent / "cheats" / "checkout.sh").write_text("#!/bin/sh\n")
    assert scaffold._resolve_cheats(package) == package / "cheats"
    checkout_package = tmp_path / "pipeline" / "orl"
    checkout_package.mkdir(parents=True)
    (checkout_package.parent / "cheats").mkdir()
    (checkout_package.parent / "cheats" / "checkout.sh").write_text("#!/bin/sh\n")
    assert scaffold._resolve_cheats(checkout_package) == checkout_package.parent / "cheats"


def test_common_cheats_refuses_an_empty_template_dir(tmp_path, monkeypatch):
    # Silently scaffolding a task with no attack cases is the failure
    # this guards: missing templates must be loud.
    monkeypatch.setattr(scaffold, "CHEATS", tmp_path / "nowhere")
    with pytest.raises(FileNotFoundError, match="no cheat templates"):
        scaffold.common_cheats(tmp_path / "task", "src/a.ts", "src/a.test.ts")


def test_default_tasks_avoids_site_packages(tmp_path, monkeypatch):
    # Installed from a wheel, REPO resolves inside site-packages; the
    # default tasks directory must be the caller's ./tasks, not the
    # Python installation. ORL_REPO (or a checkout) keeps <repo>/tasks.
    monkeypatch.delenv("ORL_REPO", raising=False)
    monkeypatch.setattr(scaffold, "REPO", tmp_path / "site-packages")
    monkeypatch.chdir(tmp_path)
    assert scaffold._default_tasks() == tmp_path / "tasks"
    monkeypatch.setenv("ORL_REPO", str(tmp_path / "task-repo"))
    assert scaffold._default_tasks() == tmp_path / "site-packages" / "tasks"


def test_target_configuration_reaches_the_images_and_toml(repo, tmp_path):
    from orl.target import ORCA
    root, commit, parent = repo
    task = scaffold.create("demo", commit, parent, ["src/*"], root, tmp_path / "tasks", target=ORCA)
    agent = (task / "environment/Dockerfile").read_text()
    assert "stablyai/orca" in agent and "pnpm install --frozen-lockfile" in agent
    config = tomllib.loads((task / "task.toml").read_text())
    assert config["task"]["name"] == "orca/demo"
    assert config["metadata"]["repo"] == "https://github.com/stablyai/orca"
    expected = json.loads((task / "tests/expected.json").read_text())
    assert "{files}" in expected["runner"]["command"]
    assert "config/vitest.config.ts" in expected["runner"]["command"]
    assert expected["runner"]["env"] == {"ORCA_VITEST_ISOLATE_EVERY_FILE": "1"}


def _expected_runner(task):
    return json.loads((task / "tests/expected.json").read_text())["runner"]


def test_typescript_suites_scaffold_the_vitest_runner(repo, tmp_path, monkeypatch):
    for var in ("ORL_RUNNER", "ORL_RUNNER_COMMAND", "ORL_RUNNER_ENV"):
        monkeypatch.delenv(var, raising=False)
    root, commit, parent = repo
    task = scaffold.create("demo", commit, parent, ["src/*"], root, tmp_path / "tasks")
    runner = _expected_runner(task)
    assert runner["command"][:2] == ["node", "node_modules/vitest/vitest.mjs"]
    assert runner["env"] == {} and runner["driver"] == "{id}.test.ts"


def test_python_suites_scaffold_the_pytest_runner(tmp_path, monkeypatch):
    # The #27 regression: a Python target must not get a Node/Vitest runner.
    for var in ("ORL_RUNNER", "ORL_RUNNER_COMMAND", "ORL_RUNNER_ENV"):
        monkeypatch.delenv(var, raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", root], check=True)

    def commit(files):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        for argv in (["add", "-A"], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", root, *argv], check=True)
        return subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()

    parent = commit({"pkg/a.py": "old\n", "tests/test_a.py": "old test\n"})
    fixed = commit({"pkg/a.py": "new\n", "tests/test_a.py": "new test\n"})
    task = scaffold.create("demo", fixed, parent, ["pkg/*"], root, tmp_path / "tasks")
    runner = _expected_runner(task)
    assert runner["command"][:3] == ["python", "-m", "pytest"]
    assert "--junitxml={report}" in runner["command"] and "{files}" in runner["command"]
    assert "--rootdir=." in runner["command"]
    assert runner["env"] == {"PYTHONDONTWRITEBYTECODE": "1"}
    assert runner["driver"] == "test_{id}.py"


def test_configured_runner_reaches_expected_json(repo, tmp_path, monkeypatch):
    from orl.target import PYTEST_RUNNER, Target
    root, commit, parent = repo
    task = scaffold.create("demo", commit, parent, ["src/*"], root, tmp_path / "tasks",
                           target=Target(runner=PYTEST_RUNNER))
    assert "pytest" in _expected_runner(task)["command"]

    monkeypatch.setenv("ORL_RUNNER", "pytest")
    task = scaffold.create("demo-env", commit, parent, ["src/*"], root, tmp_path / "tasks")
    assert "pytest" in _expected_runner(task)["command"]


@pytest.mark.parametrize("source,test,glob,command,files,report,driver", [
    ("render/reader.go", "render/reader_test.go", "render/*.go",
     ["go", "test", "-json"], "go-packages", "stdout", "probe_{id}_test.go"),
    ("gson/src/main/java/com/example/Writer.java",
     "gson/src/test/java/com/example/WriterTest.java", "gson/*.java",
     ["mvn"], "java-classes", "surefire", "OrlProbeDriverTest.java"),
    ("crate/src/lib.rs", "crate/tests/api_test.rs", "crate/*.rs",
     ["cargo", "test"], "cargo-targets", "stdout", "orl_probe_{id}_test.rs"),
], ids=["go", "java", "rust"])
def test_compiled_suites_are_copied_and_scaffold_their_runner(
        tmp_path, monkeypatch, source, test, glob, command, files, report, driver):
    # Validation matrix (#30): scaffold only recognized JS/Python test
    # names, so Go/Java tasks silently got zero suites (which grades 1
    # for doing nothing) and the hidden tests leaked into golden.patch
    # whenever the --sources glob also matched them. And until #37 they
    # scaffolded the Vitest runner guess; now each stack's preset, with
    # its {files} translation and report modes, reaches expected.json.
    for var in ("ORL_RUNNER", "ORL_RUNNER_COMMAND", "ORL_RUNNER_ENV"):
        monkeypatch.delenv(var, raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", root], check=True)

    def commit(files):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        for argv in (["add", "-A"], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", root, *argv], check=True)
        return subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()

    parent = commit({source: "old\n", test: "old test\n"})
    fixed = commit({source: "new\n", test: "new test\n"})
    task = scaffold.create("demo", fixed, parent, [glob], root, tmp_path / "tasks")
    assert (task / "tests/suites" / test).read_text() == "new test\n"
    expected = json.loads((task / "tests/expected.json").read_text())
    assert [s["file"] for s in expected["suites"]] == [test]
    runner = expected["runner"]
    assert runner["command"][:len(command)] == command
    assert (runner["files"], runner["report"], runner["driver"]) == (files, report, driver)
    patch = (task / "solution/golden.patch").read_text()
    assert source in patch and test not in patch


def _root_repo(tmp_path):
    """A gin-shaped repository: core package at the root, one subpackage."""
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", root], check=True)

    def commit(files):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        for argv in (["add", "-A"], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", root, *argv], check=True)
        return subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()

    parent = commit({"context.go": "package gin\n// old\n",
                     "context_test.go": "package gin\n// old test\n",
                     "binding/binding.go": "package binding\n// old\n",
                     "go.mod": "module example.com/gin\n"})
    fixed = commit({"context.go": "package gin\n// new\n",
                    "context_test.go": "package gin\n// new test\n",
                    "binding/binding.go": "package binding\n// new\n",
                    "go.mod": "module example.com/gin\n// bumped\n"})
    return root, fixed, parent


def test_root_package_scaffolds_with_the_root_artifact(tmp_path, monkeypatch):
    # #38: gin's core package sits at the repository root. '*.go' grades
    # top-level files only: the subpackage change and the go.mod bump in
    # the same commit stay out of the golden patch, the root suite is
    # copied, and the artifact is the whole tree through /submission.
    for var in ("ORL_RUNNER", "ORL_RUNNER_COMMAND", "ORL_RUNNER_ENV"):
        monkeypatch.delenv(var, raising=False)
    root, fixed, parent = _root_repo(tmp_path)
    task = scaffold.create("demo", fixed, parent, ["*.go"], root, tmp_path / "tasks")
    expected = json.loads((task / "tests/expected.json").read_text())
    assert expected["roots"] == ["."] and expected["sources"] == ["*.go"]
    assert [s["file"] for s in expected["suites"]] == ["context_test.go"]
    assert expected["runner"]["command"][:3] == ["go", "test", "-json"]
    assert expected["runner"]["files"] == "go-packages"
    patch = (task / "solution/golden.patch").read_text()
    assert "context.go" in patch
    assert "context_test.go" not in patch and "binding" not in patch
    assert "go.mod" not in patch
    agent = (task / "environment/Dockerfile").read_text()
    assert "ln -s /app /submission" in agent
    verifier = (task / "tests/Dockerfile").read_text()
    assert "/submission" not in verifier
    # The transform cache is warmed into the verifier image only (#78);
    # the agent image must never carry it (it is warmed from the hidden
    # suites).
    assert "grade.py --warm-cache" in verifier
    assert "warm-cache" not in agent
    config = tomllib.loads((task / "task.toml").read_text())
    [artifact] = config["artifacts"]
    assert artifact["source"] == "/submission"
    # The whole-tree artifact must not collect the agent's VCS history
    # or the test files the verifier reinstalls itself.
    assert ".git" in artifact["exclude"] and "*_test.go" in artifact["exclude"]


def test_root_and_subpackage_globs_collapse_to_the_root_artifact(tmp_path):
    root, fixed, parent = _root_repo(tmp_path)
    task = scaffold.create("demo", fixed, parent, ["./*.go", "binding/*.go"],
                           root, tmp_path / "tasks")
    expected = json.loads((task / "tests/expected.json").read_text())
    # './' is normalized away; the root artifact covers binding/, so it
    # is not listed (and collected/graded) a second time.
    assert expected["roots"] == ["."]
    assert expected["sources"] == ["*.go", "binding/*.go"]
    patch = (task / "solution/golden.patch").read_text()
    assert "context.go" in patch and "binding/binding.go" in patch


@pytest.mark.parametrize("glob", ["../*.go", "/etc/*.go", "src/../*.go", "**/*.go",
                                  "*/x.go", "src//*.go", "", ".", "..", "src/",
                                  "$(touch pwned)/*"])
def test_normalize_sources_refuses_traversal_and_wildcard_folders(glob):
    with pytest.raises(ValueError, match="root-level glob"):
        scaffold.normalize_sources([glob])


def test_is_source_scopes_a_root_glob_to_the_top_level():
    assert scaffold.is_source("context.go", ["*.go"])
    assert not scaffold.is_source("binding/binding.go", ["*.go"])
    assert scaffold.is_source("binding/binding.go", ["*.go", "binding/*.go"])
    # Build files are never sources, even under a bare '*' (#38).
    for name in ("go.mod", "package.json", "pom.xml", "Cargo.toml", "Makefile"):
        assert not scaffold.is_source(name, ["*"]), name


def test_gradle_runner_reaches_expected_json(repo, tmp_path, monkeypatch):
    # Java suites guess Maven; a Gradle target selects its preset
    # explicitly, and its translation/report modes reach expected.json.
    root, commit, parent = repo
    monkeypatch.setenv("ORL_RUNNER", "gradle")
    task = scaffold.create("demo-gradle", commit, parent, ["src/*"], root,
                           tmp_path / "tasks")
    runner = _expected_runner(task)
    assert runner["command"][0] == "gradle"
    assert (runner["files"], runner["report"], runner["driver"]) == \
        ("gradle-classes", "gradle", "OrlProbeDriverTest.java")
    assert runner["env"]["GRADLE_RO_DEP_CACHE"] == "/opt/gradle-ro-cache"


def test_show_many_reads_every_suite_in_one_git_process(repo, tmp_path):
    # cat-file --batch replaced a `git show` subprocess per suite (#74);
    # contents must be byte-identical, binary and odd names included.
    root, commit, _parent = repo
    files = [f"src/suite{i}.py" for i in range(20)]
    for name in files:
        (root / name).write_bytes(b"\x00\xff" + name.encode())
    (root / "src/with\nnewline.py").write_bytes(b"odd name\n")
    subprocess.run(["git", "-C", root, "add", "-A"], check=True)
    subprocess.run(["git", "-C", root, "-c", "user.name=a", "-c",
                    "user.email=a@b", "commit", "-qm", "suites"], check=True)
    head = subprocess.check_output(
        ["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()
    names = files + ["src/with\nnewline.py"]
    contents = scaffold._show_many(root, head, names)
    assert contents["src/with\nnewline.py"] == b"odd name\n"
    for name in files:
        assert contents[name] == b"\x00\xff" + name.encode()
    assert scaffold._show_many(root, head, []) == {}


def test_any_glob_alternation_equals_the_fnmatch_loop():
    import fnmatch
    patterns = ("*.test.*", "*/test_*.py", "test_*.py", "*_test.go",
                "Test*.java", "*/tests/*.rs", "package.json", "*/package.json")
    names = ["src/a.test.ts", "tests/test_a.py", "test_a.py", "a/b_test.go",
             "TestFoo.java", "x/TestFoo.java", "crate/tests/it.rs",
             "package.json", "src/package.json", "src/normal.py", "weird[1].py"]
    for name in names:
        expected = any(fnmatch.fnmatchcase(name, p) for p in patterns)
        assert scaffold._any_glob(name, patterns) == expected, name
    assert scaffold._any_glob("anything", ()) is False
