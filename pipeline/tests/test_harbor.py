import json
from pathlib import Path

import pytest

from orl import harbor


def write_trial(job, name, **changes):
    result = {
        "task_name": "orca/a-task", "trial_name": name, "started_at": "2026-12-28T10:00:00Z",
        "finished_at": "2026-12-28T10:01:00Z", "exception_info": None,
        "agent_info": {"name": "pi", "version": "0.9", "model_info": {"name": "m", "provider": "p"}},
        "agent_result": {"cost_usd": 0.02}, "verifier_result": {"rewards": {"reward": 1}},
    }
    folder = job / name
    folder.mkdir(parents=True)
    (folder / "result.json").write_text(json.dumps({**result, **changes}))


def read(job):
    return harbor.read_trials(job, phase="pilot", task_digest="d", command=["harbor"])


def test_command_is_sequential_and_never_retries():
    c = harbor.command(Path("tasks/x"), "nop", 3, "j")
    assert c[c.index("-k") + 1] == "3"
    assert c[c.index("-n") + 1] == "1"
    assert c[c.index("--max-retries") + 1] == "0"
    assert "harbor==0.32.0" in c
    # Variants reuse Harbor's content-addressed images; never force a
    # rebuild and pay the install again (#75).
    assert "--no-force-build" in c


def test_command_names_the_model_and_the_hosts_it_may_reach():
    c = harbor.command(Path("tasks/x"), "pi", 1, "j", model="radius/m", hosts=["radius.pi.dev"])
    assert c[c.index("-m") + 1] == "radius/m"
    assert c[c.index("--allow-agent-host") + 1] == "radius.pi.dev"


def test_reads_a_trial(tmp_path):
    write_trial(tmp_path, "t1")
    (tmp_path / "result.json").write_text("{}")  # the job's own summary is not a trial
    [run] = read(tmp_path)
    assert (run.task, run.agent, run.model, run.agent_version) == ("a-task", "pi", "p/m", "0.9")
    assert (run.reward, run.failure, run.cost_usd, run.attempt) == (1.0, None, 0.02, 1)


def test_attempts_follow_the_start_time(tmp_path):
    write_trial(tmp_path, "a", started_at="2026-12-28T12:00:00Z")
    write_trial(tmp_path, "b", started_at="2026-12-28T11:00:00Z")
    assert [(r.attempt, r.started_at[11:13]) for r in read(tmp_path)] == [(1, "11"), (2, "12")]


def test_exception_yields_no_reward(tmp_path):
    write_trial(tmp_path, "t1", exception_info={"exception_type": "AgentTimeoutError"})
    [run] = read(tmp_path)
    assert (run.reward, run.failure) == (None, "AgentTimeoutError")


@pytest.mark.parametrize("verifier", [None, {"rewards": None}, {"rewards": {}}])
def test_a_trial_without_a_reward_is_a_failure(tmp_path, verifier):
    write_trial(tmp_path, "t1", verifier_result=verifier)
    [run] = read(tmp_path)
    assert (run.reward, run.failure) == (None, "NoReward")


def test_a_missing_cost_stays_missing(tmp_path):
    write_trial(tmp_path, "t1", agent_result=None)
    assert read(tmp_path)[0].cost_usd is None


SILENT = {"cost_usd": None, "n_input_tokens": 0, "n_output_tokens": 0}


def test_an_agent_whose_model_never_answered_is_not_graded(tmp_path):
    write_trial(tmp_path, "t1", agent_result=SILENT, verifier_result={"rewards": {"reward": 0}})
    [run] = read(tmp_path)
    assert (run.reward, run.failure) == (None, "ModelNeverAnswered")


def test_nop_and_oracle_have_no_model_and_are_graded(tmp_path):
    write_trial(tmp_path, "t1", agent_result=SILENT, agent_info={"name": "nop", "version": "1", "model_info": None})
    assert read(tmp_path)[0].failure is None


@pytest.mark.parametrize("retries, failure", [([False], "ModelUnavailable"), ([True, False], "ModelUnavailable"), ([True], None), ([], None)])
def test_an_agent_cut_by_an_outage_of_the_model_is_not_graded(tmp_path, retries, failure):
    write_trial(tmp_path, "t1", agent_result={"cost_usd": 0.02, "n_input_tokens": 9, "n_output_tokens": 9})
    (tmp_path / "t1/agent").mkdir()
    lines = ["not json", *(json.dumps({"type": "auto_retry_end", "success": s}) for s in retries), '{"type":"agent_settled"}']
    (tmp_path / "t1/agent/pi.txt").write_text("\n".join(lines))
    [run] = read(tmp_path)
    assert (run.failure, run.cost_usd) == (failure, 0.02)


PHASES = {
    "environment_setup": {"started_at": "2026-12-28T10:00:00Z", "finished_at": "2026-12-28T10:00:20Z"},
    "agent_setup": {"started_at": "2026-12-28T10:00:20Z", "finished_at": "2026-12-28T10:00:25Z"},
    "agent_execution": {"started_at": "2026-12-28T10:00:25Z", "finished_at": "2026-12-28T10:00:30Z"},
    "verifier": {"started_at": "2026-12-28T10:01:00Z", "finished_at": "2026-12-28T10:06:00Z"},
}
MARKS = {
    "grade_started_at": "2026-12-28T10:01:40Z",
    "submission_taken_at": "2026-12-28T10:01:45Z",
    "suites_ready_at": "2026-12-28T10:01:46Z",
    "first_runner_started_at": "2026-12-28T10:01:47Z",
    "grade_finished_at": "2026-12-28T10:05:59Z",
}


def test_phase_timing_is_kept(tmp_path):
    # Harbor 0.32.0 result.json TimingInfo per phase, plus grade.py's
    # markers from verifier/timing.json (#82).
    write_trial(tmp_path, "t1", finished_at="2026-12-28T10:06:00Z", **PHASES)
    (tmp_path / "t1/verifier").mkdir()
    (tmp_path / "t1/verifier/timing.json").write_text(json.dumps(MARKS))
    [run] = read(tmp_path)
    assert run.timing["agent_execution_finished_at"] == "2026-12-28T10:00:30Z"
    assert run.timing["verifier_started_at"] == "2026-12-28T10:01:00Z"
    assert run.timing["first_runner_started_at"] == "2026-12-28T10:01:47Z"


def test_no_phase_timing_stays_missing(tmp_path):
    write_trial(tmp_path, "t1")  # pre-#82 result.json: no TimingInfo
    assert read(tmp_path)[0].timing is None


def test_partial_phase_timing_keeps_what_exists(tmp_path):
    write_trial(tmp_path, "t1", agent_execution=PHASES["agent_execution"],
                verifier={"started_at": "2026-12-28T10:01:00Z", "finished_at": None})
    [run] = read(tmp_path)
    assert run.timing == {
        "agent_execution_started_at": "2026-12-28T10:00:25Z",
        "agent_execution_finished_at": "2026-12-28T10:00:30Z",
        "verifier_started_at": "2026-12-28T10:01:00Z",
    }


def test_planted_grade_markers_are_not_believed(tmp_path):
    # The verifier folder is mounted into the agent container; markers
    # from before the verifier phase (or after the trial) are planted,
    # not measured, and unknown keys never enter evidence.
    write_trial(tmp_path, "t1", finished_at="2026-12-28T10:06:00Z", **PHASES)
    (tmp_path / "t1/verifier").mkdir()
    planted = {**MARKS, "grade_started_at": "2026-12-28T10:00:31Z",
               "grade_finished_at": "2026-12-28T11:00:00Z", "reward": "1"}
    (tmp_path / "t1/verifier/timing.json").write_text(json.dumps(planted))
    [run] = read(tmp_path)
    assert "grade_started_at" not in run.timing
    assert "grade_finished_at" not in run.timing
    assert "reward" not in run.timing
    assert run.timing["first_runner_started_at"] == MARKS["first_runner_started_at"]


def test_broken_timing_file_is_ignored(tmp_path):
    write_trial(tmp_path, "t1", **PHASES)
    (tmp_path / "t1/verifier").mkdir()
    (tmp_path / "t1/verifier/timing.json").write_text("not json")
    [run] = read(tmp_path)
    assert run.timing["verifier_started_at"] == "2026-12-28T10:01:00Z"
    assert "grade_started_at" not in run.timing


def test_grade_markers_without_a_verifier_phase_are_not_believed(tmp_path):
    # No Harbor verifier boundary to check against: a planted
    # timing.json inside the trial window still proves nothing.
    write_trial(tmp_path, "t1", finished_at="2026-12-28T10:06:00Z",
                agent_execution=PHASES["agent_execution"])
    (tmp_path / "t1/verifier").mkdir()
    (tmp_path / "t1/verifier/timing.json").write_text(json.dumps(MARKS))
    [run] = read(tmp_path)
    assert "grade_started_at" not in run.timing
    assert run.timing["agent_execution_finished_at"] == "2026-12-28T10:00:30Z"


def test_command_uses_forward_slashes_for_a_windows_task_path():
    # The argv runs on the Linux bench; an orchestrator on Windows
    # must not hand Harbor a backslash path (#118).
    from pathlib import PureWindowsPath
    c = harbor.command(PureWindowsPath("tasks") / "x", "pi", 1, "j")
    assert c[c.index("-p") + 1] == "tasks/x"


def test_reads_a_utf8_result_json(tmp_path):
    # Harbor writes UTF-8; reading with the orchestrator's locale
    # (cp1252 on Windows) would corrupt non-ASCII fields (#118).
    write_trial(tmp_path, "t1")
    result = tmp_path / "t1/result.json"
    data = json.loads(result.read_text(encoding="utf-8"))
    data["exception_info"] = {"exception_type": "NãoRespondeu"}
    result.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    [run] = read(tmp_path)
    assert run.failure == "NãoRespondeu"


def test_reads_token_spend(tmp_path):
    write_trial(tmp_path, "t1", agent_result={
        "cost_usd": 0.02, "n_input_tokens": 286_000,
        "n_cache_tokens": 241_000, "n_output_tokens": 17_000})
    [run] = read(tmp_path)
    assert (run.input_tokens, run.cache_tokens, run.output_tokens) == \
        (286_000, 241_000, 17_000)
