import json
from dataclasses import replace
from pathlib import Path

import pytest

from orl import bench, calibrate, evidence, harbor
from orl.calibrate import CLAUDE, PI, Stop
from orl.evidence import Run

BASE = Run(task="t", phase="calibrate", attempt=1, agent="pi", model="radius/deepseek-v4.1-flash", agent_version="1", harbor_version="0.32.0",
           task_digest="d", command=[], started_at="2026-12-29T10:00:00Z", finished_at="2026-12-29T10:09:00Z",
           reward=1.0, failure=None, cost_usd=0.10)


def failed(kind, **changes):
    return replace(BASE, reward=None, failure=kind, **changes)


def test_reward_decides_when_the_run_ended_well():
    assert calibrate.classify(BASE) == "pass"
    assert calibrate.classify(replace(BASE, reward=0.0)) == "fail"


def test_agent_timeout_is_a_failure():
    assert calibrate.classify(failed("AgentTimeoutError")) == "fail"


@pytest.mark.parametrize("kind", ["SandboxBuildFailedError", "ApiRateLimitError", "ApiUsageLimitError", "ApiConnectionClosedError",
                                  "AgentSetupTimeoutError", "VerifierTimeoutError", "NoReward", "NonZeroAgentExitCodeError"])
def test_network_build_and_quota_errors_are_infra(kind):
    assert calibrate.classify(failed(kind)) == "infra"


def test_only_what_radius_charges_counts_as_spent():
    subscription = replace(BASE, agent="claude-code", model="anthropic/claude-sonnet-5-6", cost_usd=9.0)
    assert calibrate.spent([BASE, BASE, subscription]) == pytest.approx(0.20)


def test_radius_run_without_cost_stops_the_round():
    with pytest.raises(Stop, match="cost"):
        calibrate.spent([replace(BASE, cost_usd=None)])


@pytest.mark.parametrize("kind", ["ModelNeverAnswered", "ModelUnavailable"])
def test_an_outage_of_the_model_is_infra(kind):
    assert calibrate.classify(failed(kind)) == "infra"


def test_a_model_that_never_answered_costs_nothing():
    assert calibrate.spent([failed("ModelNeverAnswered", cost_usd=None)]) == 0


def test_an_outage_in_the_middle_still_needs_a_cost():
    with pytest.raises(Stop, match="cost"):
        calibrate.spent([failed("ModelUnavailable", cost_usd=None)])


def test_a_run_that_never_reached_the_model_costs_nothing():
    assert calibrate.spent([failed("SandboxBuildFailedError", cost_usd=None)]) == 0


class FakeBench:
    """Stands for the bench: each started job leaves the next outcome of the list."""

    def __init__(self, monkeypatch, tmp_path, outcomes):
        self.outcomes, self.jobs, self.secrets, self.measure = list(outcomes), {}, [], []
        self.containers, self.memory, self.cut = "", 20_000_000, False
        monkeypatch.setattr(evidence, "EVIDENCE", tmp_path / "evidence")
        monkeypatch.setattr(calibrate, "vault", lambda name: f"value-of-{name}")
        monkeypatch.setattr(calibrate, "containers", lambda: self.containers)
        monkeypatch.setattr(calibrate, "host_memory_kb", lambda: self.memory)
        for name in ("push", "start", "wait", "fetch", "discard", "jobs"):
            monkeypatch.setattr(bench, name, getattr(self, "jobs_named" if name == "jobs" else name))
        self.task = tmp_path / "tasks/a-task"
        for folder in ("environment", "tests"):
            (self.task / folder).mkdir(parents=True)
        (self.task / "instruction.md").write_text("fix it")
        (self.task / "task.toml").write_text("")

    def push(self, repo):
        pass

    def start(self, job, argv, secrets, measure=False):
        assert not any(value in " ".join(argv) for value in secrets.values())
        self.jobs[job] = argv
        self.secrets.append(secrets)
        self.measure.append(measure)

    def jobs_named(self, prefix):
        return [job for job in self.jobs if job.startswith(prefix)]

    def wait(self, job, every=10):
        if self.cut:
            self.cut = False
            raise KeyboardInterrupt
        return 0

    def discard(self, job):
        del self.jobs[job]

    def fetch(self, job, dest):
        outcome = {"reward": 1.0, "failure": None, "cost": 0.1, "log": "", **self.outcomes.pop(0)}
        argv = self.jobs[job]
        provider, model = argv[argv.index("-m") + 1].split("/")
        trial = dest / "harbor/a-task__1"
        trial.mkdir(parents=True)
        second = len(self.secrets)
        (trial / "agent.txt").write_text(outcome["log"])
        (trial / "result.json").write_text(json.dumps({
            "task_name": "orca/a-task", "started_at": f"2026-12-29T10:00:{second:02}Z", "finished_at": f"2026-12-29T10:01:{second:02}Z",
            "exception_info": outcome["failure"] and {"exception_type": outcome["failure"]},
            "agent_info": {"name": argv[argv.index("-a") + 1], "version": "1", "model_info": {"name": model, "provider": provider}},
            "agent_result": {"cost_usd": outcome["cost"]}, "verifier_result": {"rewards": {"reward": outcome["reward"]}}}))


def saved():
    return [calibrate.classify(r) for r in evidence.load_all(evidence.EVIDENCE)]


def test_runs_each_agent_alone_on_the_bench(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{}, {}, {"reward": 0.0}, {}, {}, {}])
    calibrate.run([fake.task], 2)
    assert sorted(saved()) == ["fail"] + ["pass"] * 5
    assert fake.measure == [True] * 6
    assert {tuple(s) for s in fake.secrets} == {
        ("RADIUS_API_KEY",), ("CLAUDE_CODE_OAUTH_TOKEN",), ("ANTHROPIC_API_KEY",)}
    assert fake.jobs == {}


def test_a_round_that_stopped_goes_on_from_where_it_was(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{}, {}, {}])
    calibrate.run([fake.task], 1, agents=[PI])
    calibrate.run([fake.task], 3, agents=[PI])
    assert saved() == ["pass"] * 3
    assert [r.attempt for r in evidence.load_all(evidence.EVIDENCE)] == [1, 2, 3]


def test_a_job_left_on_the_bench_is_collected_and_not_paid_twice(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{"reward": 0.0}])
    fake.cut = True
    with pytest.raises(KeyboardInterrupt):
        calibrate.run([fake.task], 1, agents=[PI])
    [job] = fake.jobs
    fake.containers = "its-own-container"  # it may still be running
    calibrate.run([fake.task], 1, agents=[PI])
    assert saved() == ["fail"] and len(fake.secrets) == 1 and fake.jobs == {}
    [run] = evidence.load_all(evidence.EVIDENCE)
    assert any(job in part for part in run.command)


def test_a_job_saved_but_not_discarded_is_not_counted_twice(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{}, {}, {}])
    discard, lost = fake.discard, []

    def cut_once(job):
        if not lost:
            lost.append(job)
            raise bench.BenchError("connection lost")
        discard(job)

    monkeypatch.setattr(bench, "discard", cut_once)
    with pytest.raises(bench.BenchError):
        calibrate.run([fake.task], 2, agents=[PI])
    calibrate.run([fake.task], 2, agents=[PI])
    runs = evidence.load_all(evidence.EVIDENCE)
    assert len(runs) == len({r.started_at for r in runs}) == 2
    assert not fake.jobs


def test_the_bench_gets_the_task_as_it_is_at_each_run(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{}, {}, {}])  # Pi runs again: its first run was on the old text
    pushed, started = [], []
    start = fake.start
    monkeypatch.setattr(bench, "push", lambda repo: pushed.append(evidence.task_digest(fake.task)))

    def edit_after_start(job, *args, **kwargs):
        start(job, *args, **kwargs)
        started.append(pushed[-1])
        if len(started) == 1:
            (fake.task / "instruction.md").write_text("fix it, please")

    monkeypatch.setattr(bench, "start", edit_after_start)
    calibrate.run([fake.task], 1, agents=[PI, CLAUDE])
    assert sorted(r.task_digest for r in evidence.load_all(evidence.EVIDENCE)) == sorted(started)
    assert len(set(started)) == 2


def test_a_job_left_by_an_older_version_of_the_task_is_not_collected(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{}])
    fake.cut = True
    with pytest.raises(KeyboardInterrupt):
        calibrate.run([fake.task], 1, agents=[PI])
    (fake.task / "instruction.md").write_text("fix it, please")
    calibrate.run([fake.task], 1, agents=[PI])
    assert len(fake.secrets) == 2 and len(fake.jobs) == 1


def test_a_changed_task_starts_again(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{}, {}])
    calibrate.run([fake.task], 1, agents=[PI])
    (fake.task / "instruction.md").write_text("fix it, please")
    calibrate.run([fake.task], 1, agents=[PI])
    assert fake.outcomes == []


def test_infra_failures_repeat_up_to_two_times(monkeypatch, tmp_path):
    broken = {"failure": "ApiConnectionClosedError"}
    fake = FakeBench(monkeypatch, tmp_path, [broken, broken, {}])
    calibrate.run([fake.task], 1, agents=[PI])
    assert saved() == ["infra", "infra", "pass"]
    fake = FakeBench(monkeypatch, tmp_path / "b", [broken] * 4)
    with pytest.raises(Stop, match="infrastructure"):
        calibrate.run([fake.task], 1, agents=[PI])
    assert saved() == ["infra"] * 3


def test_an_empty_quota_stops_at_once(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{"failure": "ApiUsageLimitError"}, {}])
    with pytest.raises(Stop, match="quota"):
        calibrate.run([fake.task], 1, agents=[CLAUDE])
    assert saved() == ["infra"]


def test_stops_before_a_run_that_could_cross_the_limit(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{"cost": 0.3}, {"cost": 0.1}, {}])
    with pytest.raises(Stop, match="limit"):
        calibrate.run([fake.task], 3, limit_usd=0.6, agents=[PI])  # 0.4 spent, and one run already cost 0.3
    assert len(fake.outcomes) == 1


def test_a_missing_cost_stops_after_that_run(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{"cost": None}, {}])
    with pytest.raises(Stop, match="cost"):
        calibrate.run([fake.task], 2, agents=[PI])
    assert len(fake.outcomes) == 1


def test_refuses_when_another_container_is_running(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{}])
    fake.containers = "someone-elses"
    with pytest.raises(Stop, match="someone-elses"):
        calibrate.run([fake.task], 1, agents=[PI])
    assert fake.secrets == []


def test_refuses_when_pve_has_less_than_13_gb_available(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [{}])
    fake.memory = 12 * 1024 * 1024
    with pytest.raises(Stop, match="memory"):
        calibrate.run([fake.task], 1, agents=[PI])
    assert fake.secrets == []


def test_a_key_the_agent_printed_is_not_saved(monkeypatch, tmp_path):
    log = "RADIUS=value-of-AGENT_REPLAY_EVALS_RADIUS_KEY and a fixture sk-ant-api03-" + "x" * 40
    fake = FakeBench(monkeypatch, tmp_path, [{"log": log}])
    calibrate.run([fake.task], 1, agents=[PI])
    [kept] = evidence.EVIDENCE.rglob("agent.txt")
    assert "value-of" not in kept.read_text() and "sk-ant" not in kept.read_text()
    assert kept.read_text().count("[REDACTED]") == 2


def test_versions_are_pinned():
    for agent in calibrate.AGENTS:
        argv = harbor.command(Path("tasks/x"), agent.name, 1, "j", model=agent.model, hosts=agent.hosts, options=agent.options)
        assert f"version={agent.version}" in argv and agent.version[0].isdigit()


def test_evidence_is_loaded_once_per_round(monkeypatch, tmp_path):
    # #75: the round keeps evidence in memory instead of re-reading every
    # saved run before each attempt.
    FakeBench(monkeypatch, tmp_path, [{}, {}, {}])
    loads = []
    real = evidence.load_all
    monkeypatch.setattr(evidence, "load_all", lambda root: loads.append(root) or real(root))
    calibrate.run([tmp_path / "tasks/a-task"], 3, agents=[PI])
    assert len(loads) == 1
    assert saved() == ["pass"] * 3


def test_the_third_pair_is_pinned_and_declared():
    from orl.calibrate import AGENTS, PI_SONNET
    assert [a.key for a in AGENTS] == [
        "claude-code+claude-sonnet-5-6", "pi+deepseek-v4.1-flash",
        "pi+claude-sonnet-5-6"]
    # Same model as the Claude Code pair, same Pi version as the other
    # Pi pair, direct Anthropic route on a subscription OAuth
    # credential (#116), effort pinned.
    assert PI_SONNET.model == CLAUDE.model == "anthropic/claude-sonnet-5-6"
    assert PI_SONNET.version == PI.version
    assert PI_SONNET.hosts == ["api.anthropic.com"]
    assert PI_SONNET.billing == "subscription"
    assert set(PI_SONNET.secrets) == {"ANTHROPIC_API_KEY"}
    assert PI_SONNET.extra == ["--agent-env", "ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY}"]
    for agent in AGENTS:
        assert agent.reasoning_effort == "medium"
        assert "reasoning_effort=medium" in agent.options
    assert [a.billing for a in AGENTS] == ["subscription", "prepaid", "subscription"]


def test_prepaid_is_decided_by_pair_not_harness_or_model_string():
    # The two Pi pairs bill differently (#116): Pi + DeepSeek is
    # prepaid through Radius; Pi + Sonnet runs on a subscription
    # OAuth credential, so its reported cost is nominal like the
    # Claude Code pair's, despite sharing the pi harness with the
    # prepaid pair and the anthropic/ model with the subscription one.
    pi_sonnet = replace(BASE, agent="pi", model="anthropic/claude-sonnet-5-6",
                        cost_usd=0.40)
    subscription = replace(BASE, agent="claude-code",
                           model="anthropic/claude-sonnet-5-6", cost_usd=9.0)
    assert calibrate.is_prepaid(BASE)  # Pi + DeepSeek via Radius
    # A Pi run recorded under an unexpected model string may still be
    # the prepaid Radius pair: it counts against the guard.
    assert calibrate.is_prepaid(replace(BASE, model="mystery/model"))
    assert not calibrate.is_prepaid(pi_sonnet)
    assert not calibrate.is_prepaid(subscription)
    # Only the Radius charge is real money; neither nominal figure is.
    assert calibrate.spent([BASE, pi_sonnet, subscription]) == pytest.approx(0.10)
    # A nominal run with no recorded cost does not stop the round;
    # a prepaid one does.
    assert calibrate.spent([replace(pi_sonnet, cost_usd=None)]) == 0
    with pytest.raises(Stop, match="prepaid run"):
        calibrate.spent([replace(BASE, cost_usd=None)])


def test_the_two_pi_pairs_are_counted_separately(monkeypatch, tmp_path):
    # Same harness, different models: attempts, resume counts, and
    # bench jobs must not merge.
    from orl.calibrate import PI_SONNET
    fake = FakeBench(monkeypatch, tmp_path, [{}, {"reward": 0.0}, {}, {}])
    calibrate.run([fake.task], 2, agents=[PI, PI_SONNET])
    runs = evidence.load_all(evidence.EVIDENCE)
    assert [(r.model, r.attempt) for r in runs] == [
        ("radius/deepseek-v4.1-flash", 1), ("radius/deepseek-v4.1-flash", 2),
        ("anthropic/claude-sonnet-5-6", 1), ("anthropic/claude-sonnet-5-6", 2)]
    assert {tuple(s) for s in fake.secrets} == {
        ("RADIUS_API_KEY",), ("ANTHROPIC_API_KEY",)}
    calibrate.run([fake.task], 2, agents=[PI_SONNET])  # already full: no spend
    assert fake.outcomes == []


def test_the_spend_guard_does_not_charge_the_pi_sonnet_pair(monkeypatch, tmp_path):
    from orl.calibrate import PI_SONNET
    # Pi+DeepSeek charges US$0.30 of prepaid money; Pi+Sonnet then
    # records a large nominal US$4.90. A further prepaid attempt
    # under a US$0.70 limit must still run: the guard pool holds
    # 0.30 and its largest-charge bound is 0.30 (0.30 + 0.30 <= 0.70).
    # If the nominal figure leaked into either, the pool alone would
    # cross the limit and this attempt would be refused — so the
    # values distinguish correct exclusion from a regression.
    fake = FakeBench(monkeypatch, tmp_path, [{"cost": 0.3}, {"cost": 4.9}, {"cost": 0.3}])
    calibrate.run([fake.task], 1, limit_usd=0.7, agents=[PI])
    calibrate.run([fake.task], 1, limit_usd=0.7, agents=[PI_SONNET])
    calibrate.run([fake.task], 2, limit_usd=0.7, agents=[PI])
    assert fake.outcomes == []  # all three attempts ran


def test_agent_selection_names_pairs(monkeypatch):
    calls = []
    monkeypatch.setattr(calibrate, "run",
                        lambda *a, **k: calls.append([x.key for x in k["agents"]]))
    import sys
    for argv, expected in [
            (["calibrate", "t"], [a.key for a in calibrate.AGENTS]),
            (["calibrate", "t", "--agent", "pi+claude-sonnet-5-6"],
             ["pi+claude-sonnet-5-6"]),
            (["calibrate", "t", "--agent", "claude-code"],
             ["claude-code+claude-sonnet-5-6"]),
            (["calibrate", "t", "--agent", "pi+deepseek-v4.1-flash",
              "--agent", "pi+claude-sonnet-5-6"],
             ["pi+deepseek-v4.1-flash", "pi+claude-sonnet-5-6"])]:
        monkeypatch.setattr(sys, "argv", argv)
        calibrate.main()
        assert calls[-1] == expected
    # A bare harness name that names two pairs is refused, not guessed.
    monkeypatch.setattr(sys, "argv", ["calibrate", "t", "--agent", "pi"])
    with pytest.raises(SystemExit):
        calibrate.main()


def test_a_recorded_model_that_is_not_the_pair_stops_the_round(monkeypatch, tmp_path):
    # If Harbor records a different model than configured, the attempt
    # never counts toward the pair; looping would re-spend forever
    # (on a subscription pair, with no spend guard to stop it).
    fake = FakeBench(monkeypatch, tmp_path, [{}])
    fetch = fake.fetch

    def wrong_model(job, dest):
        fetch(job, dest)
        result = dest / "harbor/a-task__1/result.json"
        data = json.loads(result.read_text())
        data["agent_info"]["model_info"] = {"name": "other", "provider": "radius"}
        result.write_text(json.dumps(data))

    monkeypatch.setattr(bench, "fetch", wrong_model)
    with pytest.raises(Stop, match="not the configured pair"):
        calibrate.run([fake.task], 1, agents=[PI])
    assert len(fake.secrets) == 1  # one attempt spent, then stopped


def test_a_mismatched_attempt_is_not_respawned_on_rerun(monkeypatch, tmp_path):
    # The mismatch stops one invocation; the next must not spend
    # another attempt on the same configuration failure.
    fake = FakeBench(monkeypatch, tmp_path, [{}, {}])
    fetch = fake.fetch

    def wrong_model(job, dest):
        fetch(job, dest)
        result = dest / "harbor/a-task__1/result.json"
        data = json.loads(result.read_text())
        data["agent_info"]["model_info"] = {"name": "other", "provider": "radius"}
        result.write_text(json.dumps(data))

    monkeypatch.setattr(bench, "fetch", wrong_model)
    with pytest.raises(Stop, match="not the configured pair"):
        calibrate.run([fake.task], 1, agents=[PI])
    with pytest.raises(Stop, match="fix the recording"):
        calibrate.run([fake.task], 1, agents=[PI])
    assert len(fake.secrets) == 1  # still only the one spent attempt


def test_a_pending_pi_job_is_not_adopted_by_the_other_pi_pair(monkeypatch, tmp_path):
    # Bench jobs are named per pair: a pending Pi + DeepSeek job must
    # not be collected as a Pi + Sonnet attempt (or vice versa).
    from orl.calibrate import PI_SONNET
    fake = FakeBench(monkeypatch, tmp_path, [{}, {}])
    digest = evidence.task_digest(fake.task)
    pending = calibrate._job_prefix(fake.task, PI, "calibrate", digest) + "20261231"
    fake.jobs[pending] = ["harbor", "run"]
    calibrate.run([fake.task], 1, agents=[PI_SONNET])
    assert pending in fake.jobs  # not adopted, not discarded
    assert len(fake.secrets) == 1  # Sonnet paid for its own attempt
    runs = evidence.load_all(evidence.EVIDENCE)
    assert [r.model for r in runs] == ["anthropic/claude-sonnet-5-6"]


def test_ssh_and_vault_captures_pin_utf8(monkeypatch):
    # Bench output and vault values are UTF-8; locale decoding on a
    # Windows orchestrator (cp1252) must not corrupt them (#118).
    import subprocess
    seen = []

    def run(argv, **kwargs):
        seen.append(kwargs)
        return subprocess.CompletedProcess(argv, 0, "olá", "")

    monkeypatch.setattr(calibrate.subprocess, "run", run)
    assert calibrate._ssh("host", "true") == "olá"
    assert calibrate.vault("ENTRY") == "olá"
    assert all(k["encoding"] == "utf-8" for k in seen)
