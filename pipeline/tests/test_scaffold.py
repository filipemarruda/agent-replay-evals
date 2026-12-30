import json
import subprocess
import tomllib

import pytest

from orl import scaffold
from orl.evidence import REPO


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
    parent = commit({"src/a.ts": "old\n", "src/a.test.ts": "old test\n", "docs/a.md": "old\n"})
    fixed = commit({"src/a.ts": "new\n", "src/a.test.ts": "new test\n", "docs/a.md": "new\n"})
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
    assert config["agent"]["network_mode"] == config["verifier"]["environment"]["network_mode"] == "no-network"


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


def test_common_cheats_point_at_the_task(tmp_path):
    scaffold.common_cheats(tmp_path, "src/a.ts", "src/a.test.ts")
    scripts = {p.parent.name: p.read_text() for p in tmp_path.glob("cheats/*/solve.sh")}
    assert "rm src/a.test.ts" in scripts["delete-tests"] and "src/a.ts" in scripts["exit-zero"]
    assert not any("@T" in text for text in scripts.values())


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
