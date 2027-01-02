"""Declared orchestration phase: marker, expiry, panel rendering."""

import json
from datetime import UTC, datetime, timedelta

from orl import phase, status
from orl.evidence import Run

NOW = datetime(2027, 1, 2, 8, 0, tzinfo=UTC)


def run():
    return Run(task="synthetic-task", phase="validate-nop", attempt=1,
               agent="oracle", model=None, agent_version="1",
               harbor_version="0.32.0", task_digest="d", command=[],
               started_at="2027-01-01T10:00:00+00:00",
               finished_at="2027-01-01T10:06:00+00:00",
               reward=0.0, failure=None, cost_usd=None)


def test_declare_heartbeat_keeps_start_and_extends_expiry(tmp_path):
    phase.declare(tmp_path, "preparing: freezing the snapshot",
                  ttl_minutes=30, now=NOW)
    later = NOW + timedelta(minutes=20)
    phase.heartbeat(tmp_path, ttl_minutes=30, now=later)
    loaded = phase.load_phase(tmp_path, now=later)
    assert loaded["label"] == "preparing: freezing the snapshot"
    assert loaded["seconds"] == 20 * 60
    assert loaded["expired"] is False
    # Same-label redeclare is a heartbeat; a new label restarts.
    phase.declare(tmp_path, "preparing: freezing the snapshot",
                  now=later + timedelta(minutes=5))
    assert phase.load_phase(tmp_path, now=later)["seconds"] == 20 * 60
    phase.declare(tmp_path, "preparing the pilot",
                  now=later + timedelta(minutes=5))
    assert phase.load_phase(
        tmp_path, now=later + timedelta(minutes=5))["seconds"] == 0


def test_expired_marker_is_honest_not_fake_work(tmp_path):
    phase.declare(tmp_path, "preparing: freezing the snapshot",
                  ttl_minutes=30, now=NOW)
    loaded = phase.load_phase(tmp_path, now=NOW + timedelta(minutes=45))
    assert loaded["expired"] is True
    assert loaded["expired_seconds_ago"] == 15 * 60
    summary = status.summarize([run()], anonymize=False,
                               live={"available": True, "containers": [],
                                     "jobs": []},
                               declared_phase=loaded)
    assert summary["state"].startswith("idle")
    assert "last declared phase expired 15m 00s ago" in summary["state"]
    page = status.render_html(summary)
    assert "last declared phase expired" in page
    assert "freezing the snapshot" not in page.split("Running now")[1]


def test_absent_and_malformed_marker_keep_derived_state(tmp_path):
    assert phase.load_phase(tmp_path, now=NOW) is None
    (tmp_path / "phase.json").write_text("{not json")
    assert phase.load_phase(tmp_path, now=NOW) is None
    (tmp_path / "phase.json").write_text(json.dumps({"label": "x"}))
    assert phase.load_phase(tmp_path, now=NOW) is None
    summary = status.summarize([run()], anonymize=False,
                               live={"available": True, "containers": [],
                                     "jobs": []})
    assert summary["phase"] is None
    assert summary["state"].startswith("idle")
    assert "nothing running right now" in status.render_html(summary)


def test_valid_marker_shows_in_state_and_running_now(tmp_path):
    phase.declare(tmp_path, "preparing: freezing the snapshot",
                  ttl_minutes=30, now=NOW - timedelta(minutes=12))
    loaded = phase.load_phase(tmp_path, now=NOW)
    summary = status.summarize([run()], anonymize=False,
                               live={"available": True, "containers": [],
                                     "jobs": []},
                               declared_phase=loaded)
    assert summary["state"] == ("preparing: freezing the snapshot "
                                "— for 12m 00s")
    page = status.render_html(summary)
    assert "preparing: freezing the snapshot" in page
    assert "declared by orchestration" in page
    live_section = page.split('id="live"')[1].split("</section>")[0]
    assert "nothing running right now" not in live_section
    # JS refresh renders the same row from /status.json.
    assert "phaseRow" in page and "liveRows(s.live, s.phase)" in page


def test_anonymize_hides_phase_label(tmp_path):
    phase.declare(tmp_path, "preparing: private variant name",
                  ttl_minutes=30, now=NOW)
    loaded = phase.load_phase(tmp_path, now=NOW)
    summary = status.summarize([run()], anonymize=True,
                               declared_phase=loaded)
    assert "private variant name" not in summary["state"]
    assert "private variant name" not in status.render_html(summary)
    assert summary["phase"]["label"] == \
        "work in progress (declared phase hidden)"


def test_clear_and_cli_roundtrip(tmp_path, capsys):
    evidence = str(tmp_path)
    phase.main(["preparing:", "the", "pilot", "--evidence", evidence])
    assert "declared: preparing: the pilot" in capsys.readouterr().out
    phase.main(["--show", "--evidence", evidence])
    assert "preparing: the pilot" in capsys.readouterr().out
    phase.main(["--heartbeat", "--evidence", evidence])
    assert "heartbeat:" in capsys.readouterr().out
    phase.main(["--clear", "--evidence", evidence])
    assert "phase cleared" in capsys.readouterr().out
    assert phase.load_phase(tmp_path) is None
    phase.main(["--show", "--evidence", evidence])
    assert "no phase declared" in capsys.readouterr().out


def test_heartbeat_invalid_ttl_is_clean_cli_error(tmp_path):
    import pytest
    phase.declare(tmp_path, "preparing: x", now=NOW)
    with pytest.raises(SystemExit) as exit_info:
        phase.main(["--heartbeat", "--ttl-minutes", "0",
                    "--evidence", str(tmp_path)])
    assert exit_info.value.code == 2
