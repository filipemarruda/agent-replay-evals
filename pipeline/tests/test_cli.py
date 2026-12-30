"""The `orl scaffold` subcommand: parsing, dispatch, creation, and errors."""

import json
import subprocess
import tomllib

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

    def commit(files):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        for argv in (["add", "-A"], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", root, *argv], check=True)
        return subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()

    root.mkdir()
    subprocess.run(["git", "init", "-q", root], check=True)
    parent = commit({"src/a.ts": "old\n", "src/a.test.ts": "old test\n"})
    fixed = commit({"src/a.ts": "new\n", "src/a.test.ts": "new test\n"})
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
    for option in ("--name", "--sources", "--repo", "--parent", "--tasks", "--runner"):
        assert option in out


def test_parse_args_defaults_and_repeated_sources():
    args = scaffold.build_parser().parse_args(
        ["abc123", "--name", "demo", "--sources", "src/*", "--sources", "lib/*",
         "--repo", "clone"])
    assert args.commit == "abc123" and args.name == "demo"
    assert args.sources == ["src/*", "lib/*"]
    assert args.parent is None and args.tasks is None and args.runner is None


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
    _root, _commit, parent = repo
    task = scaffold.main(argv(repo, tmp_path, "--parent", parent[:10]))
    assert tomllib.loads((task / "task.toml").read_text())["metadata"]["parent"] == parent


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


@pytest.mark.parametrize("name", ["../evil", "a/b", "/abs", ".", ".."])
def test_name_must_be_a_plain_folder_name(repo, tmp_path, name):
    with pytest.raises(SystemExit) as exit:
        scaffold.main(argv(repo, tmp_path, name=name))
    assert exit.value.code == 2
    assert not (tmp_path / "evil").exists()


def test_empty_sources_glob_is_refused(repo, tmp_path):
    with pytest.raises(SystemExit) as exit:
        scaffold.main(argv(repo, tmp_path, sources=("",)))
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
