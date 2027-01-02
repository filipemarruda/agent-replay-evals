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


TIMING = {
    "environment_setup_started_at": "2026-12-28T10:00:00Z",
    "environment_setup_finished_at": "2026-12-28T10:00:20Z",
    "agent_execution_started_at": "2026-12-28T10:00:25Z",
    "agent_execution_finished_at": "2026-12-28T10:00:30Z",
    "verifier_started_at": "2026-12-28T10:01:00Z",
    "grade_started_at": "2026-12-28T10:01:40Z",
    "first_runner_started_at": "2026-12-28T10:01:47Z",
    "verifier_finished_at": "2026-12-28T10:06:00Z",
}


def test_gap_breakdown_splits_the_agent_to_verifier_gap():
    breakdown = evidence.gap_breakdown(TIMING)
    assert breakdown["collect_and_stop"] == 30
    assert breakdown["verifier_env_start"] == 40
    assert breakdown["grade_setup"] == 7
    # The parts sum to the gap: moved work cannot hide between them.
    assert breakdown["agent_to_first_runner"] == 77
    assert breakdown["verifier"] == 300
    assert "agent_setup" not in breakdown  # never recorded, never invented


def test_gap_breakdown_of_old_evidence_is_empty():
    assert evidence.gap_breakdown(None) == {}
    assert evidence.gap_breakdown({}) == {}
    backwards = {**TIMING, "verifier_started_at": "2026-12-28T10:00:10Z"}
    assert "collect_and_stop" not in evidence.gap_breakdown(backwards)


def test_gap_medians_over_runs():
    runs = [a_run(timing=TIMING),  # gap 77
            a_run(timing={**TIMING, "first_runner_started_at": "2026-12-28T10:02:47Z"}),  # 137
            a_run(timing={**TIMING, "first_runner_started_at": "2026-12-28T10:17:10Z"}),  # 1000
            a_run()]  # pre-#82 run: contributes nothing
    medians = evidence.gap_medians(runs)
    assert medians["agent_to_first_runner"] == 137  # median, not the mean
    assert medians["collect_and_stop"] == 30


def test_timing_round_trips_and_old_runs_load(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    evidence.save(a_run(timing=TIMING), output, root=tmp_path / "evidence")
    assert evidence.load_all(tmp_path / "evidence") == [a_run(timing=TIMING)]
    # A run.json written before timing existed has no timing key.
    folder = tmp_path / "old/task/oracle/20261228T100000Z-1"
    folder.mkdir(parents=True)
    import json
    from dataclasses import asdict
    old = {k: v for k, v in asdict(a_run()).items() if k not in ("timing", "variant_digest")}
    (folder / "run.json").write_text(json.dumps(old))
    assert evidence.load_all(tmp_path / "old")[0].timing is None


def test_run_json_round_trips_non_ascii(tmp_path):
    # run.json is UTF-8 whatever the orchestrator's locale (#118):
    # a non-ASCII failure label must survive save + load, and the
    # bytes on disk must be UTF-8, not a locale encoding.
    output = tmp_path / "out"
    output.mkdir()
    saved = evidence.save(a_run(failure="não respondeu — ção"), output,
                          root=tmp_path / "evidence")
    assert "não respondeu".encode("utf-8") in (saved / "run.json").read_bytes()
    [run] = evidence.load_all(tmp_path / "evidence")
    assert run.failure == "não respondeu — ção"


def test_load_all_fills_tokens_from_sibling_result(tmp_path):
    # Runs recorded before token capture (#128) carry no counts in
    # run.json; the sibling Harbor result still does.
    import dataclasses
    import json
    run = a_run(phase="calibrate", agent="pi")
    folder = tmp_path / run.task / run.phase / "20261228T100000Z-1"
    (folder / "output").mkdir(parents=True)
    (folder / "run.json").write_text(
        json.dumps(dataclasses.asdict(run)), encoding="utf-8")
    (folder / "output/result.json").write_text(json.dumps(
        {"agent_result": {"n_input_tokens": 1000, "n_cache_tokens": 700,
                          "n_output_tokens": 50}}), encoding="utf-8")
    [loaded] = evidence.load_all(tmp_path)
    assert (loaded.input_tokens, loaded.cache_tokens,
            loaded.output_tokens) == (1000, 700, 50)
    # The record on disk is never rewritten.
    assert json.loads((folder / "run.json").read_text(
        encoding="utf-8"))["input_tokens"] is None


def test_load_all_without_result_leaves_tokens_absent(tmp_path):
    import dataclasses
    import json
    run = a_run(phase="calibrate", agent="pi")
    folder = tmp_path / run.task / run.phase / "20261228T100000Z-1"
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(
        json.dumps(dataclasses.asdict(run)), encoding="utf-8")
    [loaded] = evidence.load_all(tmp_path)
    assert loaded.input_tokens is None
