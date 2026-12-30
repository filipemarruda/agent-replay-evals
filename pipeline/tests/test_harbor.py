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
