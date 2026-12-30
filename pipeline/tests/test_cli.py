"""The `orl scaffold` subcommand: parsing, dispatch, creation, and errors."""

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from orl import cli, scaffold

TARGET_VARS = ("ORL_TARGET_REPO", "ORL_TASK_NAMESPACE", "ORL_BASE_IMAGE", "ORL_APP_USER",
               "ORL_INSTALL_COMMAND", "ORL_VERIFIER_SETUP",
               "ORL_RUNNER", "ORL_RUNNER_COMMAND", "ORL_RUNNER_ENV")


@pytest.fixture(autouse=True)
def clean_target_env(monkeypatch):
    for var in TARGET_VARS:
        monkeypatch.delenv(var, raising=False)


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
    parent = commit({"src/a.ts": "old\n", "src/a.test.ts": "old test\n"})
    fixed = commit({"src/a.ts": "new\n", "src/a.test.ts": "new test\n"},
                   message="fix: keep it (#7)")
    return root, fixed, parent


def argv(repo, tmp_path, *extra, name="demo", sources=("src/*",)):
    root, commit, _parent = repo
    args = [commit, "--name", name, "--repo", str(root), "--tasks", str(tmp_path / "tasks")]
    for glob in sources:
        args += ["--sources", glob]
    return args + list(extra)


def test_help_lists_scaffold_and_its_options(capsys):
    cli.main(["--help"])
    assert "scaffold" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exit:
        cli.main(["scaffold", "--help"])
    assert exit.value.code == 0
    out = capsys.readouterr().out
    for option in ("--name", "--sources", "--repo", "--parent", "--tasks", "--runner",
                   "--pull-request", "--no-pull-request"):
        assert option in out


def test_parse_args_defaults_and_repeated_sources():
    args = scaffold.build_parser().parse_args(
        ["abc123", "--name", "demo", "--sources", "src/*", "--sources", "lib/*",
         "--repo", "clone"])
    assert args.commit == "abc123" and args.name == "demo"
    assert args.sources == ["src/*", "lib/*"]
    assert args.parent is None and args.tasks is None and args.runner is None
    assert args.pull_request is None and args.no_pull_request is False


def test_scaffold_via_cli_creates_the_task(repo, tmp_path, capsys):
    _root, commit, parent = repo
    cli.main(["scaffold", *argv(repo, tmp_path)])
    task = tmp_path / "tasks" / "demo"
    assert f"scaffolded {task}" in capsys.readouterr().out
    patch = (task / "solution/golden.patch").read_text()
    assert "src/a.ts" in patch and "a.test.ts" not in patch
    assert (task / "tests/suites/src/a.test.ts").read_text() == "new test\n"
    config = tomllib.loads((task / "task.toml").read_text())
    # Parent defaulted to <commit>^.
    assert config["metadata"]["commit"] == commit
    assert config["metadata"]["parent"] == parent
    runner = json.loads((task / "tests/expected.json").read_text())["runner"]
    assert runner["command"][:2] == ["node", "node_modules/vitest/vitest.mjs"]


def test_parent_flag_overrides_the_default(repo, tmp_path):
    root, commit, parent = repo
    # A third commit: its default parent is `commit`, so passing the earlier
    # ancestor proves --parent is honoured, not just defaulted.
    (root / "src/a.ts").write_text("newer\n")
    for git_argv in (["add", "-A"],
                     ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "y"]):
        subprocess.run(["git", "-C", root, *git_argv], check=True)
    third = subprocess.check_output(
        ["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()
    args = argv(repo, tmp_path, "--parent", parent[:10])
    args[0] = third
    task = scaffold.main(args)
    metadata = tomllib.loads((task / "task.toml").read_text())["metadata"]
    assert metadata["commit"] == third and metadata["parent"] == parent
    assert commit != parent  # sanity: default would have recorded `commit`


def test_runner_flag_wins_over_orl_runner(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("ORL_RUNNER", "vitest")
    task = scaffold.main(argv(repo, tmp_path, "--runner", "pytest"))
    runner = json.loads((task / "tests/expected.json").read_text())["runner"]
    assert runner["command"][:3] == ["python", "-m", "pytest"]
    assert runner["driver"] == "test_{id}.py"


def test_runner_command_env_still_layers_on_the_flag_preset(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("ORL_RUNNER_COMMAND", "uv run pytest --junitxml={report} {files}")
    task = scaffold.main(argv(repo, tmp_path, "--runner", "pytest"))
    runner = json.loads((task / "tests/expected.json").read_text())["runner"]
    assert runner["command"][:2] == ["uv", "run"]
    assert runner["env"] == {"PYTHONDONTWRITEBYTECODE": "1"}
    assert runner["driver"] == "test_{id}.py"


@pytest.mark.parametrize("extra", [
    [],  # --name/--sources/--repo are required
    ["--name", "demo", "--sources", "src/*"],  # --repo missing
    ["--name", "demo", "--repo", "clone"],  # --sources missing
    ["--sources", "src/*", "--repo", "clone"],  # --name missing
    ["--name", "demo", "--sources", "src/*", "--repo", "clone", "--runner", "jest"],
])
def test_bad_arguments_exit_with_usage(repo, extra):
    _root, commit, _parent = repo
    with pytest.raises(SystemExit) as exit:
        scaffold.main([commit, *extra])
    assert exit.value.code == 2


@pytest.mark.parametrize("name", ["../evil", "a/b", "/abs", ".", "..",
                                  "demo_task", "Demo", 'a"b', "a b", "demo.task"])
def test_name_must_be_a_plain_folder_name(repo, tmp_path, name):
    with pytest.raises(SystemExit) as exit:
        scaffold.main(argv(repo, tmp_path, name=name))
    assert exit.value.code == 2
    assert not (tmp_path / "evil").exists()


@pytest.mark.parametrize("glob", ["", "**/*.py", "$(touch pwned)/*", "*/x.py",
                                  "../src/*", "/src/*", "src/../*.py", "src//*.py",
                                  ".", "..", "src/"])
def test_sources_glob_must_be_root_level_or_a_plain_folder(repo, tmp_path, glob):
    # A slash-free glob ('*.py', 'app.py') is a root-package source
    # (#38) and './src/*' normalizes; traversal, absolute, and
    # wildcard-folder globs are still usage errors.
    with pytest.raises(SystemExit) as exit:
        scaffold.main(argv(repo, tmp_path, sources=(glob,)))
    assert exit.value.code == 2


def test_repo_must_be_a_directory(repo, tmp_path):
    args = argv(repo, tmp_path)
    args[args.index("--repo") + 1] = str(tmp_path / "nope")
    with pytest.raises(SystemExit) as exit:
        scaffold.main(args)
    assert exit.value.code == 2


def test_unknown_commit_is_a_clean_error(repo, tmp_path):
    args = argv(repo, tmp_path)
    args[0] = "deadbeef"
    with pytest.raises(SystemExit) as exit:
        scaffold.main(args)
    assert "orl scaffold: git failed" in str(exit.value.code)
    assert "\n" not in str(exit.value.code)  # one-line diagnostic
    assert not (tmp_path / "tasks" / "demo").exists()


def test_sources_matching_nothing_is_a_clean_error(repo, tmp_path):
    with pytest.raises(SystemExit) as exit:
        scaffold.main(argv(repo, tmp_path, sources=("lib/*",)))
    assert "changes nothing that matches" in str(exit.value.code)
    # Refused before writing: no partial skeleton.
    assert not (tmp_path / "tasks" / "demo").exists()


def test_bad_runner_env_is_a_clean_error(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("ORL_RUNNER", "jest")
    with pytest.raises(SystemExit) as exit:
        scaffold.main(argv(repo, tmp_path))
    assert "ORL_RUNNER" in str(exit.value.code)
    assert not (tmp_path / "tasks" / "demo").exists()


def test_rescaffolding_a_different_revision_is_refused(repo, tmp_path):
    root, _commit, _parent = repo
    task = scaffold.main(argv(repo, tmp_path))
    scaffold.main(argv(repo, tmp_path))  # same revision: rerun is fine
    patch = (task / "solution/golden.patch").read_bytes()
    (root / "src/a.ts").write_text("newer\n")
    for git_argv in (["add", "-A"],
                     ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "y"]):
        subprocess.run(["git", "-C", root, *git_argv], check=True)
    third = subprocess.check_output(
        ["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()
    args = argv(repo, tmp_path)
    args[0] = third
    with pytest.raises(SystemExit) as exit:
        scaffold.main(args)
    assert "already exists" in str(exit.value.code)
    assert (task / "solution/golden.patch").read_bytes() == patch


def test_filenames_with_spaces_are_scaffolded(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", root], check=True)

    def commit(files):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        for git_argv in (["add", "-A"],
                         ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", root, *git_argv], check=True)
        return subprocess.check_output(
            ["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()

    commit({"src/a file.ts": "old\n", "src/a file.test.ts": "old test\n"})
    fixed = commit({"src/a file.ts": "new\n", "src/a file.test.ts": "new test\n"})
    task = scaffold.main([fixed, "--name", "demo", "--sources", "src/*",
                          "--repo", str(root), "--tasks", str(tmp_path / "tasks")])
    assert "a file.ts" in (task / "solution/golden.patch").read_text()
    assert (task / "tests/suites/src/a file.test.ts").read_text() == "new test\n"


def test_help_works_without_the_verifier_tree(tmp_path):
    # Importing scaffold (and --help) must not need the verifier files,
    # even with ORL_REPO pointing at a tree that has none.
    env = {**os.environ, "ORL_REPO": str(tmp_path),
           "PYTHONPATH": str(Path(scaffold.__file__).parents[1])}
    result = subprocess.run([sys.executable, "-m", "orl.cli", "scaffold", "--help"],
                            capture_output=True, text=True, env=env)
    assert result.returncode == 0 and "--sources" in result.stdout


def test_rescaffolding_with_different_sources_is_refused(repo, tmp_path):
    task = scaffold.main(argv(repo, tmp_path))
    patch = (task / "solution/golden.patch").read_bytes()
    with pytest.raises(SystemExit) as exit:
        scaffold.main(argv(repo, tmp_path, sources=("lib/*",)))
    assert "already exists with sources" in str(exit.value.code)
    assert (task / "solution/golden.patch").read_bytes() == patch


def test_scaffold_without_suites_warns(repo, tmp_path, capsys):
    # A commit that changes sources but no recognized test file scaffolds
    # an empty suites list, which would grade 1 for doing nothing; the CLI
    # must say so instead of reporting plain success (#30).
    root, _commit, _parent = repo
    (root / "src/a.ts").write_text("newer\n")
    for git_argv in (["add", "-A"],
                     ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "y"]):
        subprocess.run(["git", "-C", root, *git_argv], check=True)
    third = subprocess.check_output(
        ["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()
    args = argv(repo, tmp_path)
    args[0] = third
    scaffold.main(args)
    assert "no suites" in capsys.readouterr().err


def test_pull_request_flags_record_the_mining_result(repo, tmp_path):
    # The fixture subject ends in (#7): both flags must override the
    # derivation, not merely agree with it.
    task = scaffold.main(argv(repo, tmp_path, "--pull-request", "9"))
    metadata = tomllib.loads((task / "task.toml").read_text())["metadata"]
    assert metadata["pull_request"] == 9
    task = scaffold.main(argv(repo, tmp_path, "--no-pull-request", name="demo-none"))
    text = (task / "task.toml").read_text()
    assert "pull_request" not in tomllib.loads(text)["metadata"]
    assert "No pull_request recorded" in text


@pytest.mark.parametrize("extra", [
    ["--pull-request", "9", "--no-pull-request"],
    ["--pull-request", "0"],
    ["--pull-request", "nine"],
])
def test_bad_pull_request_flags_exit_with_usage(repo, tmp_path, extra):
    with pytest.raises(SystemExit) as exit:
        scaffold.main(argv(repo, tmp_path, *extra))
    assert exit.value.code == 2


def test_rescaffolding_with_a_different_pull_request_is_refused(repo, tmp_path):
    scaffold.main(argv(repo, tmp_path, "--no-pull-request"))
    scaffold.main(argv(repo, tmp_path, "--no-pull-request"))  # same: rerun is fine
    with pytest.raises(SystemExit) as exit:
        scaffold.main(argv(repo, tmp_path, "--pull-request", "9"))
    assert "already exists with pull_request" in str(exit.value.code)
