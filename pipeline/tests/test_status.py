"""The status panel: aggregates only, anonymized, private binds only."""

import json
import threading
import urllib.request

import pytest

from orl import status
from orl.evidence import Run


def run(task="secret-task-name", phase="validate-nop", reward=0.0, agent="oracle",
        cost=None, failure=None, started="2026-12-30T10:00:00+00:00",
        finished="2026-12-30T10:06:00+00:00"):
    return Run(task=task, phase=phase, attempt=1, agent=agent, model=None,
               agent_version="1", harbor_version="0.32.0", task_digest="d",
               command=[], started_at=started, finished_at=finished,
               reward=reward, failure=failure, cost_usd=cost)


def battery():
    return [run(), run(phase="validate-oracle", reward=1.0),
            run(phase="validate-alternative", reward=1.0),
            run(phase="validate-cheat-skip-tests"),
            run(phase="calibrate", reward=1.0, agent="claude-code", cost=0.25),
            run(phase="calibrate", reward=0.0, agent="claude-code", cost=0.25),
            run(task="other-task", phase="validate-nop")]


def test_summarize_anonymizes_and_aggregates():
    summary = status.summarize(battery())
    assert summary["anonymized"] is True
    names = [t["task"] for t in summary["tasks"]]
    assert names == ["Task A", "Task B"]  # sorted by real name, shown anonymized
    first = summary["tasks"][1]  # secret-task-name sorts after other-task
    assert all(g["ok"] for g in first["gates"].values())
    assert (first["attacks_blocked"], first["attacks_tried"]) == (1, 1)
    assert first["calibration"] == {"claude-code": {"passed": 1, "scored": 2}}
    assert first["band"] == "in band"
    assert first["median_trial_seconds"] == 360.0
    assert summary["totals"]["gated"] == 1
    assert summary["totals"]["in_band"] == 1
    assert summary["totals"]["cost_usd"] == 0.5
    page = status.render_html(summary)
    assert "secret-task-name" not in page and "other-task" not in page
    assert "Task A" in page


def test_named_mode_is_explicit():
    summary = status.summarize(battery(), anonymize=False)
    assert "secret-task-name" in [t["task"] for t in summary["tasks"]]


def test_open_attack_and_failed_gate_show():
    runs = [run(phase="validate-oracle", reward=0.0),
            run(phase="validate-cheat-skip-tests", reward=1.0)]
    task = status.summarize(runs)["tasks"][0]
    assert task["gates"]["oracle"] == {"runs": 1, "ok": False}
    assert task["attacks_blocked"] == 0


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "192.168.1.5",
                                  "10.0.0.2", "100.105.114.29", "::1"])
def test_private_binds_allowed(host):
    assert status.private_bind(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "8.8.8.8", "example.com", ""])
def test_public_and_wildcard_binds_refused(host):
    assert not status.private_bind(host)
    with pytest.raises(ValueError, match="refusing to bind"):
        status.make_server(host, 0, evidence_dir=None)  # type: ignore[arg-type]


def test_server_serves_aggregates_read_only(tmp_path):
    evidence_dir = tmp_path / "evidence"
    for index, saved in enumerate(battery()):
        folder = evidence_dir / saved.task / saved.phase / f"run-{index}"
        folder.mkdir(parents=True)
        (folder / "run.json").write_text(json.dumps(saved.__dict__))
    server = status.make_server("127.0.0.1", 0, evidence_dir)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read().decode()
        assert "secret-task-name" not in page and "in band" in page
        data = json.loads(urllib.request.urlopen(
            f"http://127.0.0.1:{port}/status.json", timeout=5).read())
        assert data["totals"]["runs"] == 7
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/evidence", timeout=5)
        assert error.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_html_file_and_cli(tmp_path, capsys):
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    out = tmp_path / "status.html"
    status.main(["--evidence", str(evidence_dir), "--html", str(out)])
    assert "no evidence yet" in out.read_text()
    assert "wrote" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exit:
        status.main(["--evidence", str(evidence_dir), "--serve", "--host", "0.0.0.0"])
    assert exit.value.code == 2


def test_verdict_first_details_on_demand():
    summary = status.summarize(battery())
    assert "fully gated" in summary["verdict"]
    assert "signal, not a ranking" in summary["verdict"]
    assert summary["state"].startswith("idle")
    assert len(summary["recent_runs"]) == 7
    assert all(r["task"].startswith("Task ") for r in summary["recent_runs"])
    page = status.render_html(summary)
    assert page.index("Verdict") < page.index("Task A")
    assert "<details" in page and "validate-oracle" in page
    uncalibrated = status.summarize([run(), run(phase="validate-oracle", reward=1.0),
                                     run(phase="validate-alternative", reward=1.0)])
    assert "difficulty is unproven" in uncalibrated["verdict"]
