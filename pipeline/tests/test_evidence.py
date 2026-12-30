import pytest

from orl import evidence


def a_run(**changes):
    values = dict(task="a-task", phase="oracle", attempt=1, agent="oracle", model=None,
                  agent_version="1", harbor_version="0.32.0", task_digest="d", command=["harbor", "run"],
                  started_at="2026-12-28T10:00:00Z", finished_at="2026-12-28T10:01:00Z",
                  reward=1.0, failure=None, cost_usd=None)
    return evidence.Run(**{**values, **changes})


@pytest.mark.parametrize("name", ["solution/golden.patch", "cheats/one/solve.sh", "AUTHORING.md"])
def test_digest_ignores_what_the_agent_and_the_grade_never_see(task_dir, name):
    before = evidence.task_digest(task_dir)
    (task_dir / name).write_text("changed")
    assert evidence.task_digest(task_dir) == before


@pytest.mark.parametrize("name", ["instruction.md", "task.toml", "environment/Dockerfile", "tests/test.sh"])
def test_digest_changes_with_the_task(task_dir, name):
    before = evidence.task_digest(task_dir)
    (task_dir / name).write_text("changed")
    assert evidence.task_digest(task_dir) != before


def test_digest_sees_a_rename(task_dir):
    before = evidence.task_digest(task_dir)
    (task_dir / "tests/test.sh").rename(task_dir / "tests/other.sh")
    assert evidence.task_digest(task_dir) != before


def test_saved_runs_come_back(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    (output / "output.log").write_text("log")
    saved = evidence.save(a_run(), output, root=tmp_path / "evidence")
    assert saved == tmp_path / "evidence/a-task/oracle/20261228T100000Z-1"
    assert (saved / "output/output.log").read_text() == "log"
    assert evidence.load_all(tmp_path / "evidence") == [a_run()]


def test_save_refuses_to_overwrite(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    evidence.save(a_run(), output, root=tmp_path / "evidence")
    with pytest.raises(FileExistsError):
        evidence.save(a_run(reward=0.0), output, root=tmp_path / "evidence")
    assert evidence.load_all(tmp_path / "evidence")[0].reward == 1.0


@pytest.mark.parametrize("text", [
    "sk-ant-" + "oat01-" + "a1B2" * 10,
    "Authorization: Bearer " + "a1B2" * 10,
    "RADIUS_API_KEY=" + "a1B2" * 10,
    "pidk-" + "a1B2" * 10,  # Radius
    "eyJ" + "a1B2" * 10 + "." + "a1B2" * 10,  # any JWT
], ids=["anthropic", "bearer", "assignment", "radius", "jwt"])
def test_find_secrets_flags_known_token_shapes(tmp_path, text):
    (tmp_path / "clean.log").write_text("Bearer token missing; RADIUS_API_KEY=$RADIUS_API_KEY")
    (tmp_path / "leak.log").write_text(text)
    assert evidence.find_secrets(tmp_path) == [tmp_path / "leak.log"]


def test_save_refuses_a_secret(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    (output / "output.log").write_text("Bearer " + "a1B2" * 10)
    with pytest.raises(evidence.SecretFound):
        evidence.save(a_run(), output, root=tmp_path / "evidence")
    assert evidence.load_all(tmp_path / "evidence") == []


def test_writing_down_the_measured_difficulty_keeps_the_results(task_dir):
    toml = task_dir / "task.toml"
    toml.write_text('[metadata]\ndifficulty = "uncalibrated"\n[agent]\ntimeout_sec = 1800\n')
    before = evidence.task_digest(task_dir)
    toml.write_text('[metadata]\ndifficulty = "hard"\n[agent]\ntimeout_sec = 1800\n')
    assert evidence.task_digest(task_dir) == before
    toml.write_text('[metadata]\ndifficulty = "hard"\n[agent]\ntimeout_sec = 900\n')
    assert evidence.task_digest(task_dir) != before


def test_folder_digest_sees_bytes_behind_a_file_symlink(tmp_path):
    # copytree copies the bytes behind a file link into a variant, so
    # editing the target is editing the variant (Greptile, PR #77).
    target = tmp_path / "target.sh"
    target.write_text("echo one\n")
    folder = tmp_path / "solution"
    folder.mkdir()
    (folder / "solve.sh").symlink_to(target)
    before = evidence.folder_digest(folder)
    target.write_text("echo two\n")
    assert evidence.folder_digest(folder) != before
