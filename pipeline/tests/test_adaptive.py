"""Adaptive stopping (#81): the mechanism consuming the guards of #80.

The definitions live in docs/METHODOLOGY.md section 5: 2 or 3 pairs x 3
scored attempts, floor of 2 scored per pair, the floor prefix (2+2 or
2+2+2) as the only stop point, pooled band with per-pair counts, infra
never counting. These tests pin the mechanism to exactly that — the
two-pair shape explicitly, the three-pair L-shaped default (#110) in
its own section — and pin adaptive-off to fixed-attempts behaviour.
"""

import json
import sys
from dataclasses import replace

import pytest

from orl import calibrate, evidence, leaderboard, report
from orl.calibrate import CLAUDE, PI, PI_SONNET, Stop

PAIR2 = [CLAUDE, PI]  # the original two-pair shape; the default round is three pairs
from test_calibrate import FakeBench

PASS, FAIL = {}, {"reward": 0.0}
INFRA = {"failure": "ApiConnectionClosedError"}


def order():
    """Agent order attempts were spent in, from the saved evidence."""
    runs = sorted(evidence.load_all(evidence.EVIDENCE), key=lambda r: r.started_at)
    return [r.agent for r in runs]


def stops():
    return evidence.load_stops(evidence.EVIDENCE)


# --- the guard decision itself -------------------------------------------

@pytest.mark.parametrize("counts,reason,split", [
    ({"a": (2, 2), "b": (2, 2)}, "too-easy-threshold", False),          # 4/4
    ({"a": (0, 2), "b": (0, 2)}, "hard-candidate-threshold", False),    # 0/4
    ({"a": (2, 2), "b": (1, 2)}, "decided-in-band", False),             # mixed
    ({"a": (1, 2), "b": (1, 2)}, "decided-in-band", False),
    ({"a": (2, 2), "b": (0, 2)}, "decided-in-band", True),              # split is in band
    ({"a": (0, 2), "b": (2, 2)}, "decided-in-band", True),
])
def test_guard_decision_at_the_2_plus_2_prefix(counts, reason, split):
    decision = calibrate.guard_decision(counts)
    assert decision.reason == reason and decision.split is split


@pytest.mark.parametrize("counts", [
    {"a": (1, 1), "b": (0, 1)},   # mixed before the floor still waits
    {"a": (2, 2), "b": (1, 1)},   # floor not met for b
    {"a": (3, 3), "b": (1, 1)},   # 3+1: 4 pooled authorises nothing
    {"a": (3, 3), "b": (2, 2)},   # past the point: no stop at 5, even 5/5
    {"a": (0, 3), "b": (0, 2)},   # past the point on the hard side too
    {"a": (2, 2)},                # single pair: band not measured
    {"a": (2, 2), "b": (2, 2), "c": (1, 1)},  # three pairs, floor not met for c
    {"a": (3, 3), "b": (2, 2), "c": (2, 2)},  # past the 2+2+2 point: no later stop
    {k: (2, 2) for k in "abcd"},  # four pairs: not a derived shape
])
def test_no_guard_decision_off_the_prefix(counts):
    assert calibrate.guard_decision(counts) is None


def test_guard_decision_rejects_impossible_counts():
    with pytest.raises(ValueError, match="passed must be within scored"):
        calibrate.guard_decision({"a": (3, 2), "b": (0, 2)})


def test_guards_apply_only_to_the_documented_shape():
    assert calibrate.guards_apply([CLAUDE, PI], 3, "calibrate")
    assert calibrate.guards_apply(calibrate.AGENTS, 3, "calibrate")  # three pairs
    assert not calibrate.guards_apply([CLAUDE], 3, "calibrate")
    assert not calibrate.guards_apply([CLAUDE, PI], 2, "calibrate")
    assert not calibrate.guards_apply([CLAUDE, PI], 3, "pilot")
    assert not calibrate.guards_apply([CLAUDE, CLAUDE], 3, "calibrate")
    assert not calibrate.guards_apply([PI, PI], 3, "calibrate")  # same pair twice


# --- stopping in a round ---------------------------------------------------

@pytest.mark.parametrize("outcomes,reason,classification,split", [
    ([PASS] * 4, "too-easy-threshold", "too-easy-for-this-pair", False),
    ([FAIL] * 4, "hard-candidate-threshold", "out-of-band-hard-candidate", False),
    ([PASS, FAIL, PASS, PASS], "decided-in-band", "in-band", False),
    ([PASS, FAIL, PASS, FAIL], "decided-in-band", "in-band", True),  # split
])
def test_adaptive_stops_at_2_plus_2_interleaved(monkeypatch, tmp_path, capsys,
                                                outcomes, reason, classification, split):
    fake = FakeBench(monkeypatch, tmp_path, outcomes)
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    assert fake.outcomes == []
    assert order() == ["claude-code", "pi", "claude-code", "pi"]  # A, B, A, B
    [stop] = stops()
    assert (stop.reason, stop.classification, stop.split) == (reason, classification, split)
    assert (stop.scored_attempts, stop.planned_attempts, stop.skipped_attempts) == (4, 6, 2)
    assert stop.per_agent == {CLAUDE.key: {"passed": sum(o is PASS for o in outcomes[::2]),
                                            "scored": 2},
                              PI.key: {"passed": sum(o is PASS for o in outcomes[1::2]),
                                       "scored": 2}}
    assert stop.task_digest == evidence.task_digest(fake.task)
    assert f"adaptive stop: {reason}" in capsys.readouterr().out


def test_hard_candidate_is_provisional_pending_same_wall(monkeypatch, tmp_path, capsys):
    fake = FakeBench(monkeypatch, tmp_path, [FAIL] * 4)
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    assert "pending Same-Wall Check" in capsys.readouterr().out
    assert stops()[0].classification == "out-of-band-hard-candidate"


def test_infra_attempts_do_not_count_toward_the_guard(monkeypatch, tmp_path):
    # A infra, A pass, B pass, A pass, B pass: 4 scored, stop; the infra
    # attempt is in the evidence but in no count.
    fake = FakeBench(monkeypatch, tmp_path, [INFRA, PASS, PASS, PASS, PASS])
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    assert order() == ["claude-code"] * 2 + ["pi", "claude-code", "pi"]
    [stop] = stops()
    assert stop.reason == "too-easy-threshold" and stop.scored_attempts == 4
    assert stop.per_agent[CLAUDE.key] == {"passed": 2, "scored": 2}


def test_infra_stop_rule_is_unchanged_when_adaptive(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [INFRA] * 4)
    with pytest.raises(Stop, match="infrastructure"):
        calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    assert stops() == [] and len(order()) == 3


def test_cost_guard_is_unchanged_when_adaptive(monkeypatch, tmp_path):
    # Claude passes, Pi passes at US$0.30, Claude passes; one more Pi run
    # could cross US$0.50, so the round stops before the guard point.
    fake = FakeBench(monkeypatch, tmp_path, [PASS, {"cost": 0.3}, PASS, PASS])
    with pytest.raises(Stop, match="limit"):
        calibrate.run([fake.task], 3, limit_usd=0.5, adaptive=True, agents=PAIR2)
    assert len(order()) == 3 and stops() == []


# --- resume, floor, digest -------------------------------------------------

def test_resume_does_not_rerun_a_stopped_task(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 4)
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)  # no outcomes left to spend
    assert len(order()) == 4 and len(stops()) == 1


def test_resume_at_exactly_2_plus_2_stops_without_spending(monkeypatch, tmp_path):
    # Evidence already at the prefix (a round cut after the 4th attempt,
    # or single-agent runs): the guard fires before a 5th attempt.
    fake = FakeBench(monkeypatch, tmp_path, [PASS, PASS, FAIL, FAIL])
    calibrate.run([fake.task], 2, agents=[CLAUDE])
    calibrate.run([fake.task], 2, agents=[PI])
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    assert len(order()) == 4
    [stop] = stops()
    assert stop.reason == "decided-in-band" and stop.split is True


def test_floor_respected_3_plus_1_runs_to_full(monkeypatch, tmp_path):
    # 3+1 authorises nothing; past the 2+2 point there is no stop at 5
    # either, even all-pass: the task runs to 6 and records full-attempts.
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 6)
    calibrate.run([fake.task], 3, agents=[CLAUDE])
    calibrate.run([fake.task], 1, agents=[PI])
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    assert len(order()) == 6
    [stop] = stops()
    assert stop.reason == "full-attempts"
    assert stop.classification == "too-easy-for-this-pair-full"
    assert (stop.scored_attempts, stop.skipped_attempts) == (6, 0)


def test_changed_digest_restarts_cleanly(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 4 + [FAIL] * 4)
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    (fake.task / "instruction.md").write_text("fix it, please")
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    assert len(order()) == 8
    assert [s.reason for s in stops()] == ["too-easy-threshold", "hard-candidate-threshold"]
    assert len({s.task_digest for s in stops()}) == 2


def test_adaptive_off_after_a_stop_spends_the_remaining_attempts(monkeypatch, tmp_path):
    # The deliberate escape hatch (e.g. an unresolved Same-Wall Check):
    # fixed attempts fill the task to 6; the stop record stays as history.
    fake = FakeBench(monkeypatch, tmp_path, [FAIL] * 6)
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    calibrate.run([fake.task], 3, agents=PAIR2)
    assert len(order()) == 6
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)  # full now: nothing to spend
    assert len(order()) == 6


# --- adaptive off / guards off: today's behaviour ---------------------------

def test_adaptive_off_is_agent_at_a_time_with_no_stop_record(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 6)
    calibrate.run([fake.task], 3, agents=PAIR2)
    assert order() == ["claude-code"] * 3 + ["pi"] * 3
    assert stops() == []
    assert not list(evidence.EVIDENCE.rglob("adaptive-stop-*.json"))


@pytest.mark.parametrize("kwargs,runs", [
    ({"attempts": 2, "agents": PAIR2}, 4),      # --attempts other than 3
    ({"attempts": 3, "agents": [PI]}, 3),       # single-pair subset
    ({"attempts": 3, "agents": PAIR2, "phase": "pilot"}, 6),  # not calibrate
])
def test_guards_off_outside_2_by_3(monkeypatch, tmp_path, capsys, kwargs, runs):
    attempts = kwargs.pop("attempts")
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * runs)
    calibrate.run([fake.task], attempts, adaptive=True, **kwargs)
    assert len(order()) == runs and stops() == []
    assert "adaptive stopping is off for this shape" in capsys.readouterr().out
    if runs == 6:  # pilot keeps agent-at-a-time order too
        assert order() == ["claude-code"] * 3 + ["pi"] * 3


# --- CLI / env ---------------------------------------------------------------

def test_adaptive_flag_and_env(monkeypatch):
    calls = []
    monkeypatch.setattr(calibrate, "run", lambda *a, **k: calls.append(k["adaptive"]))
    monkeypatch.delenv("ORL_CALIBRATE_ADAPTIVE", raising=False)
    for argv, env, expected in [
            (["calibrate", "t"], None, False),
            (["calibrate", "t", "--adaptive"], None, True),
            (["calibrate", "t"], "1", True),
            (["calibrate", "t", "--no-adaptive"], "1", False),
            (["calibrate", "t"], "off", False)]:
        if env is None:
            monkeypatch.delenv("ORL_CALIBRATE_ADAPTIVE", raising=False)
        else:
            monkeypatch.setenv("ORL_CALIBRATE_ADAPTIVE", env)
        monkeypatch.setattr(sys, "argv", argv)
        calibrate.main()
        assert calls[-1] is expected
    monkeypatch.setenv("ORL_CALIBRATE_ADAPTIVE", "maybe")
    monkeypatch.setattr(sys, "argv", ["calibrate", "t"])
    with pytest.raises(SystemExit, match="ORL_CALIBRATE_ADAPTIVE"):
        calibrate.main()


# --- evidence records --------------------------------------------------------

def test_stop_record_round_trip_and_first_record_stands(tmp_path):
    stop = evidence.CalibrationStop(
        task="t", phase="calibrate", task_digest="d" * 64, reason="decided-in-band",
        classification="in-band", split=True,
        per_agent={"a": {"passed": 2, "scored": 2}, "b": {"passed": 0, "scored": 2}},
        scored_attempts=4, planned_attempts=6, skipped_attempts=2,
        recorded_at="2026-12-30T00:00:00Z")
    assert evidence.save_stop(stop, tmp_path) == stop
    assert evidence.load_stops(tmp_path) == [stop]
    later = replace(stop, reason="full-attempts", scored_attempts=6, skipped_attempts=0)
    assert evidence.save_stop(later, tmp_path) == stop  # never rewritten
    assert evidence.load_stops(tmp_path) == [stop]


def test_stop_record_must_match_its_path(tmp_path):
    stop = evidence.CalibrationStop(
        task="t", phase="calibrate", task_digest="d" * 64, reason="decided-in-band",
        classification="in-band", split=False, per_agent={},
        scored_attempts=4, planned_attempts=6, skipped_attempts=2,
        recorded_at="2026-12-30T00:00:00Z")
    evidence.save_stop(stop, tmp_path)
    [path] = tmp_path.rglob("adaptive-stop-*.json")
    data = json.loads(path.read_text())
    data["task"] = "another-task"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="does not match its path"):
        evidence.load_stops(tmp_path)


# --- simulation ---------------------------------------------------------------

def test_simulation_batch1_shape():
    # Batch 1: 5 of 6 tasks solved on every attempt by both agents, 1 in
    # band. The issue's estimate counts the too-easy stops: 5 x 2 = 10
    # attempts saved, 2.5 h at ~15 min/attempt, ~1.7 h at ~10. The
    # in-band task, decided at the floor, saves 2 more.
    too_easy = {"a": ["pass"] * 3, "b": ["pass"] * 3}
    in_band = {"a": ["pass"] * 3, "b": ["pass", "fail", "pass"]}
    result = calibrate.simulate_adaptive([too_easy] * 5 + [in_band])
    assert (result.tasks, result.fixed_attempts) == (6, 36)
    assert result.reasons == {"too-easy-threshold": 5, "decided-in-band": 1}
    assert result.adaptive_attempts == 24 and result.saved_attempts == 12
    assert result.reasons["too-easy-threshold"] * 2 == 10
    assert 10 * 15 / 60 == pytest.approx(2.5)
    assert 10 * 10 / 60 == pytest.approx(1.7, abs=0.05)


def test_simulation_mixed_shapes():
    result = calibrate.simulate_adaptive([
        {"a": ["fail"] * 3, "b": ["fail"] * 3},                    # hard candidate
        {"a": ["pass"] * 3, "b": ["fail"] * 3},                    # split, in band
        {"a": ["pass", "fail", "pass"], "b": ["fail", "pass", "fail"]},
    ])
    assert result.reasons == {"hard-candidate-threshold": 1, "decided-in-band": 2}
    assert (result.fixed_attempts, result.adaptive_attempts, result.saved_attempts) == (18, 12, 6)


@pytest.mark.parametrize("sequences", [
    [{"a": ["pass"] * 3}],                                  # one agent
    [{"a": ["pass"] * 2, "b": ["pass"] * 3}],               # wrong attempts
    [{"a": ["pass", "infra", "pass"], "b": ["pass"] * 3}],  # infra never counts
])
def test_simulation_rejects_other_shapes(sequences):
    with pytest.raises(ValueError):
        calibrate.simulate_adaptive(sequences)


# --- leaderboard disclosure ----------------------------------------------------

def _row(**overrides):
    base = {"batch": "Batch 2", "agent": "agent-a", "model": "model-x",
            "tasks": 6, "attempts_per_task": 3, "scored_attempts": 18,
            "passed_attempts": 11, "resolved_tasks": 5, "discriminating_tasks": 4}
    return {**base, **overrides}


def test_leaderboard_discloses_early_stopping():
    # 5 of 6 tasks stopped: 13 scored for this pair, 5 skipped.
    text = leaderboard.table({"rows": [_row(
        early_stopped_tasks=5, scored_attempts=13, passed_attempts=11)]})
    assert "3 planned, early-stopped on 5/6 tasks (13 scored, 5 skipped for this pair)" in text
    assert "11/13 (84.6%) (early-stopped, truncated)" in text
    assert "5/6 (83.3%) (lower bound)" in text   # resolved
    assert "4/6 (66.7%) (lower bound)" in text   # band
    assert "not comparable to a full round" in text


def test_leaderboard_doc_example_is_generated():
    from pathlib import Path
    row = _row(batch="Batch 2 (example)", early_stopped_tasks=5,
               scored_attempts=13, passed_attempts=11)
    doc = (Path(__file__).resolve().parents[2] / "docs" / "LEADERBOARD.md").read_text()
    assert leaderboard.table({"rows": [row]}) in doc


def test_leaderboard_full_round_renders_as_before():
    text = leaderboard.table({"rows": [_row(early_stopped_tasks=0)]})
    assert "| 6 | 3 | 11/18 (61.1%) | 5/6 (83.3%) | 4/6 (66.7%) |" in text
    assert "early-stopped" not in text


@pytest.mark.parametrize("overrides", [
    {"early_stopped_tasks": 7},                                  # more than tasks
    {"early_stopped_tasks": 5, "attempts_per_task": 5,
     "scored_attempts": 25},                                     # not the 2+2 shape
    {"early_stopped_tasks": 5, "scored_attempts": None,
     "passed_attempts": None},                                   # actual attempts hidden
    {"early_stopped_tasks": 5, "scored_attempts": 18},           # skips not in the count
    {"early_stopped_tasks": 0, "scored_attempts": 13},           # partial dressed as full
    {"early_stopped_tasks": 6, "scored_attempts": 12,
     "passed_attempts": 12, "resolved_tasks": 4},                # 4 resolved hold at most 8 passes
])
def test_leaderboard_rejects_inconsistent_early_stopping(overrides):
    with pytest.raises(leaderboard.Invalid):
        leaderboard.table({"rows": [_row(**overrides)]})


def test_leaderboard_batch_must_disclose_on_every_row():
    stopped = _row(early_stopped_tasks=5, scored_attempts=13)
    hidden = _row(agent="agent-b")
    with pytest.raises(leaderboard.Invalid, match="every row"):
        leaderboard.table({"rows": [stopped, hidden]})
    # Rows of one batch may stop on different counts: a single-pair
    # staged row stops on its own mixed tasks, so 5 vs 4 stopped is a
    # legitimate pair of disclosures, not a disagreement.
    text = leaderboard.table({"rows": [stopped, _row(
        agent="agent-b", early_stopped_tasks=4, scored_attempts=14)]})
    assert "13 scored" in text and "14 scored" in text


# --- report marking --------------------------------------------------------------

def test_report_marks_an_early_stopped_task(monkeypatch, tmp_path):
    from test_report import Place
    place = Place(tmp_path)
    place.validate()
    for reward in (1.0, 1.0):
        place.add("calibrate", reward, agent="claude-code", model="anthropic/claude-sonnet-5-6")
    for reward in (0.0, 0.0):
        place.add("calibrate", reward, agent="pi")
    digest = evidence.task_digest(place.task)
    evidence.save_stop(evidence.CalibrationStop(
        task="a-task", phase="calibrate", task_digest=digest,
        reason="decided-in-band", classification="in-band", split=True,
        per_agent={"claude-code": {"passed": 2, "scored": 2},
                   "pi": {"passed": 0, "scored": 2}},
        scored_attempts=4, planned_attempts=6, skipped_attempts=2,
        recorded_at="2026-12-30T00:00:00Z"), place.evidence)
    row = place.table().splitlines()[-1]
    assert "(early stop: decided-in-band, 2 skipped, split)" in row
    assert "| 2/2 | 0/2 |" in row
    # Spending one skipped attempt since the stop: one remains, and the
    # note counts from current evidence, not the frozen stop record.
    place.add("calibrate", 1.0, agent="claude-code", model="anthropic/claude-sonnet-5-6")
    assert "(early stop: decided-in-band, 1 skipped, split)" in place.table()
    # Spending the last one makes it full again: no note.
    place.add("calibrate", 0.0, agent="pi")
    assert "early stop" not in place.table()


# --- review findings: disclosure cannot be omitted, records cannot lie -----

def test_leaderboard_partial_round_without_disclosure_is_rejected():
    with pytest.raises(leaderboard.Invalid, match="does not explain the shortfall"):
        leaderboard.table({"rows": [_row(scored_attempts=13, passed_attempts=11)]})
    with pytest.raises(leaderboard.Invalid, match="does not explain the shortfall"):
        leaderboard.table({"rows": [_row(scored_attempts=13, passed_attempts=11,
                                         early_stopped_tasks=None)]})


def test_evidence_same_second_other_agent_does_not_collide(tmp_path):
    from test_calibrate import BASE
    out = tmp_path / "out"
    out.mkdir()
    first = evidence.save(replace(BASE, agent="claude-code"), out, root=tmp_path / "ev")
    second = evidence.save(replace(BASE, agent="pi"), out, root=tmp_path / "ev")
    assert first != second and "-pi-" in second.name
    assert {r.agent for r in evidence.load_all(tmp_path / "ev")} == {"claude-code", "pi"}
    with pytest.raises(FileExistsError):  # same agent again: still refused
        evidence.save(replace(BASE, agent="pi"), out, root=tmp_path / "ev")


def test_stop_record_with_undocumented_label_is_rejected(tmp_path):
    stop = evidence.CalibrationStop(
        task="t", phase="calibrate", task_digest="d" * 64,
        reason="decided-in-band | forged", classification="in-band", split=False,
        per_agent={"a": {"passed": 2, "scored": 2}, "b": {"passed": 0, "scored": 2}},
        scored_attempts=4, planned_attempts=6, skipped_attempts=2,
        recorded_at="2026-12-30T00:00:00Z")
    evidence.save_stop(stop, tmp_path)
    with pytest.raises(ValueError, match="undocumented stop label"):
        evidence.load_stops(tmp_path)


def test_pending_bench_job_is_collected_before_stopping(monkeypatch, tmp_path):
    # Claude already 2/2; Pi's first attempt was started by a round that
    # was cut before collecting it. Adaptive must collect that paid
    # attempt instead of stopping at 2+2 around it.
    fake = FakeBench(monkeypatch, tmp_path, [PASS, PASS, FAIL, PASS])
    calibrate.run([fake.task], 2, agents=[CLAUDE])
    fake.cut = True
    with pytest.raises(KeyboardInterrupt):
        calibrate.run([fake.task], 1, agents=[PI])
    assert len(fake.jobs) == 1  # Pi's attempt is on the bench, uncollected
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    assert fake.jobs == {} and len(order()) == 4
    [stop] = stops()
    assert stop.reason == "decided-in-band" and stop.per_agent[PI.key] == {"passed": 1, "scored": 2}


def test_a_different_pair_does_not_reuse_a_stop(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 6)
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    other = replace(PI, key="pi-other+deepseek-v4.1-flash", name="pi-other")
    calibrate.run([fake.task], 3, adaptive=True, agents=[CLAUDE, other])
    # Claude's 2 scored on this digest still count for Claude; the new
    # agent spends its own 2 before the new pair can stop at 2+2.
    assert len(order()) == 6
    assert len(stops()) == 2
    assert {tuple(sorted(s.per_agent)) for s in stops()} == {
        tuple(sorted([CLAUDE.key, PI.key])),
        tuple(sorted([CLAUDE.key, other.key]))}


def test_report_shows_same_wall_verdict_once_recorded(tmp_path):
    from test_report import Place
    place = Place(tmp_path)
    place.validate()
    for _ in range(2):
        place.add("calibrate", 0.0, agent="claude-code", model="anthropic/claude-sonnet-5-6")
        place.add("calibrate", 0.0, agent="pi")
    evidence.save_stop(evidence.CalibrationStop(
        task="a-task", phase="calibrate",
        task_digest=evidence.task_digest(place.task),
        reason="hard-candidate-threshold",
        classification="out-of-band-hard-candidate", split=False,
        per_agent={"claude-code": {"passed": 0, "scored": 2},
                   "pi": {"passed": 0, "scored": 2}},
        scored_attempts=4, planned_attempts=6, skipped_attempts=2,
        recorded_at="2026-12-30T00:00:00Z",
        same_wall_verdict="out-of-band-hard"), place.evidence)
    row = place.table().splitlines()[-1]
    assert "pending Same-Wall Check" not in row
    assert "Same-Wall: out-of-band-hard" in row


# --- three pairs: the L-shaped default (#110) --------------------------------

def order_keys():
    """Pair keys in the order attempts were spent, from saved evidence."""
    runs = sorted(evidence.load_all(evidence.EVIDENCE), key=lambda r: r.started_at)
    return [next(a.key for a in calibrate.AGENTS if a.matches(r)) for r in runs]


@pytest.mark.parametrize("outcomes,reason,split", [
    ([PASS] * 6, "too-easy-threshold", False),
    ([FAIL] * 6, "hard-candidate-threshold", False),
    ([PASS, FAIL, PASS, PASS, FAIL, PASS], "decided-in-band", True),   # A,C 2/2, B 0/2: split
    ([PASS, PASS, FAIL, PASS, PASS, PASS], "decided-in-band", False),  # mixed
])
def test_adaptive_stops_at_2_plus_2_plus_2_interleaved(
        monkeypatch, tmp_path, outcomes, reason, split):
    fake = FakeBench(monkeypatch, tmp_path, outcomes)
    calibrate.run([fake.task], 3, adaptive=True)  # default: three pairs
    assert fake.outcomes == []
    assert order_keys() == [a.key for a in calibrate.AGENTS] * 2  # round-robin
    [stop] = stops()
    assert (stop.reason, stop.split) == (reason, split)
    assert (stop.scored_attempts, stop.planned_attempts, stop.skipped_attempts) == (6, 9, 3)
    assert set(stop.per_agent) == {a.key for a in calibrate.AGENTS}
    assert all(v["scored"] == 2 for v in stop.per_agent.values())


def test_three_pair_resume_at_the_floor_stops_without_spending(monkeypatch, tmp_path):
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 6)
    for agent in calibrate.AGENTS:
        calibrate.run([fake.task], 2, agents=[agent])
    calibrate.run([fake.task], 3, adaptive=True)
    assert len(order()) == 6 and len(stops()) == 1
    calibrate.run([fake.task], 3, adaptive=True)  # stopped: nothing to spend
    assert len(order()) == 6


def test_three_pair_past_the_floor_runs_to_full(monkeypatch, tmp_path):
    # 3+2+2 has passed the floor point: no later stop, full 9.
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 9)
    calibrate.run([fake.task], 3, agents=[CLAUDE])
    calibrate.run([fake.task], 2, agents=[PI])
    calibrate.run([fake.task], 2, agents=[PI_SONNET])
    calibrate.run([fake.task], 3, adaptive=True)
    assert len(order()) == 9
    [stop] = stops()
    assert stop.reason == "full-attempts"
    assert (stop.scored_attempts, stop.planned_attempts, stop.skipped_attempts) == (9, 9, 0)


def test_a_two_pair_stop_does_not_stop_the_three_pair_round(monkeypatch, tmp_path):
    # The band is pooled over the pairs measured: a stop recorded for
    # the old two-pair set says nothing about the third pair, so the
    # three-pair round measures it instead of reusing the record.
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 4 + [FAIL] * 2)
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    calibrate.run([fake.task], 3, adaptive=True)
    assert len(order()) == 6  # only Pi+Sonnet's floor attempts are new
    assert len(stops()) == 2
    three = next(s for s in stops() if len(s.per_agent) == 3)
    assert three.reason == "decided-in-band" and three.split is True


def test_a_legacy_harness_named_stop_still_resumes(monkeypatch, tmp_path):
    # Stop records written before pair keys (#110) name pairs by
    # harness. For the two-pair set that was unambiguous, so a resumed
    # two-pair round honours the record instead of re-spending.
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 4)
    calibrate.run([fake.task], 2, agents=[CLAUDE])
    calibrate.run([fake.task], 2, agents=[PI])
    evidence.save_stop(evidence.CalibrationStop(
        task="a-task", phase="calibrate",
        task_digest=evidence.task_digest(fake.task),
        reason="too-easy-threshold", classification="too-easy-for-this-pair",
        split=False,
        per_agent={"claude-code": {"passed": 2, "scored": 2},
                   "pi": {"passed": 2, "scored": 2}},
        scored_attempts=4, planned_attempts=6, skipped_attempts=2,
        recorded_at="2026-12-31T00:00:00Z"), evidence.EVIDENCE)
    calibrate.run([fake.task], 3, adaptive=True, agents=PAIR2)
    assert len(order()) == 4 and len(stops()) == 1


def test_simulation_three_pairs():
    too_easy = {k: ["pass"] * 3 for k in "abc"}
    in_band = {"a": ["pass"] * 3, "b": ["fail"] * 3, "c": ["pass", "fail", "pass"]}
    result = calibrate.simulate_adaptive([too_easy, in_band])
    assert (result.fixed_attempts, result.adaptive_attempts, result.saved_attempts) == (18, 12, 6)
    assert result.reasons == {"too-easy-threshold": 1, "decided-in-band": 1}


def test_evidence_same_second_same_harness_other_model_does_not_collide(tmp_path):
    from test_calibrate import BASE
    out = tmp_path / "out"
    out.mkdir()
    first = evidence.save(replace(BASE), out, root=tmp_path / "ev")
    second = evidence.save(
        replace(BASE, model="anthropic/claude-sonnet-5-6"), out, root=tmp_path / "ev")
    assert first != second and second.name.endswith("-pi-claude-sonnet-5-6")
    assert {r.model for r in evidence.load_all(tmp_path / "ev")} == {
        "radius/deepseek-v4.1-flash", "anthropic/claude-sonnet-5-6"}


def test_a_legacy_stop_does_not_stop_claude_plus_pi_sonnet(monkeypatch, tmp_path):
    # {claude-code, pi} harness names also describe Claude + Pi-Sonnet;
    # the legacy record belongs to the original pair set only.
    from orl.calibrate import PI_SONNET
    fake = FakeBench(monkeypatch, tmp_path, [PASS] * 8)
    evidence.save_stop(evidence.CalibrationStop(
        task="a-task", phase="calibrate",
        task_digest=evidence.task_digest(fake.task),
        reason="too-easy-threshold", classification="too-easy-for-this-pair",
        split=False,
        per_agent={"claude-code": {"passed": 2, "scored": 2},
                   "pi": {"passed": 2, "scored": 2}},
        scored_attempts=4, planned_attempts=6, skipped_attempts=2,
        recorded_at="2026-12-31T00:00:00Z"), evidence.EVIDENCE)
    calibrate.run([fake.task], 3, adaptive=True, agents=[CLAUDE, PI_SONNET])
    assert len(order()) == 4  # measured to its own floor, not stopped
    assert len(stops()) == 2


def test_evidence_three_pairs_same_second_do_not_collide(tmp_path):
    from test_calibrate import BASE
    out = tmp_path / "out"
    out.mkdir()
    folders = {
        evidence.save(replace(BASE, agent="claude-code",
                              model="anthropic/claude-sonnet-5-6"),
                      out, root=tmp_path / "ev"),
        evidence.save(replace(BASE), out, root=tmp_path / "ev"),
        evidence.save(replace(BASE, model="anthropic/claude-sonnet-5-6"),
                      out, root=tmp_path / "ev"),
    }
    assert len(folders) == 3
    assert len(evidence.load_all(tmp_path / "ev")) == 3


def test_report_discloses_a_subset_stop_and_ignores_other_pairs(tmp_path):
    # A two-pair stop inside the three-pair configuration is still
    # disclosed, and the third pair's runs do not rewrite its skip
    # arithmetic.
    from pathlib import Path

    from test_calibrate import BASE
    task = Path("tasks/a-task")
    stop = evidence.CalibrationStop(
        task="a-task", phase="calibrate", task_digest="d",
        reason="decided-in-band", classification="in-band", split=True,
        per_agent={CLAUDE.key: {"passed": 2, "scored": 2},
                   PI.key: {"passed": 0, "scored": 2}},
        scored_attempts=4, planned_attempts=6, skipped_attempts=2,
        recorded_at="2026-12-31T00:00:00Z")
    runs = [replace(BASE, task="a-task", agent="claude-code",
                    model="anthropic/claude-sonnet-5-6"),
            replace(BASE, task="a-task", agent="claude-code",
                    model="anthropic/claude-sonnet-5-6"),
            replace(BASE, task="a-task"), replace(BASE, task="a-task"),
            # Third pair measured later: must not change the note.
            replace(BASE, task="a-task", model="anthropic/claude-sonnet-5-6"),
            replace(BASE, task="a-task", model="anthropic/claude-sonnet-5-6")]
    note = report._stop_note(task, "d", runs, [stop])
    assert note == " (early stop: decided-in-band, 2 skipped, split)"
