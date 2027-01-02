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
    assert first["calibration"]["Claude Code"]["passed"] == 1
    assert first["calibration"]["Claude Code"]["scored"] == 2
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
        assert "secret-task-name" not in page and "sometimes fixed" in page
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
    assert "proven fair tests" in summary["verdict"]
    assert "signal, not a ranking" in summary["verdict"]
    assert summary["state"].startswith("idle")
    assert len(summary["recent_runs"]) == 7
    assert all(r["task"].startswith("Task ") for r in summary["recent_runs"])
    page = status.render_html(summary)
    assert page.index('id="verdict"') < page.index("Running now") < page.index("Task A")
    assert "<details" in page and "the real fix — must pass" in page
    uncalibrated = status.summarize([run(), run(phase="validate-oracle", reward=1.0),
                                     run(phase="validate-alternative", reward=1.0)])
    assert "Whether agents can fix them is still unproven" in uncalibrated["verdict"]


DOCKER_PS = "\n".join(json.dumps(row) for row in [
    {"Names": "secret-task-name__vsnh4n4__verifier__trial-main-1",
     "CreatedAt": "2026-12-30 10:00:00 +0000 UTC", "Status": "Up 2 minutes"},
    {"Names": "secret-task-name__vsnh4n4__verifier__trial-harbor-docker-egress-control-sidecar-1",
     "CreatedAt": "2026-12-30 10:00:00 +0000 UTC", "Status": "Up 2 minutes (healthy)"},
    {"Names": "other-task__pn2sdgj__environment__trial-main-1",
     "CreatedAt": "2026-12-30 10:01:30 +0000 UTC", "Status": "Up 30 seconds"},
    {"Names": "postgres", "CreatedAt": "2026-12-30 09:00:00 +0000 UTC",
     "Status": "Up 1 hour"},
    {"Names": "broken-line"},
]) + "\nnot json\n"


def test_parse_docker_ps_trials_only():
    from datetime import UTC, datetime
    found = status.parse_docker_ps(
        DOCKER_PS, now=datetime(2026, 12, 30, 10, 2, tzinfo=UTC))
    assert found == [
        {"task": "secret-task-name", "phase": "verifier", "seconds": 120},
        {"task": "other-task", "phase": "agent", "seconds": 30},
    ]


def test_parse_job_units_variants_and_strangers():
    units = (
        "secret-task-name-oracle-20261230100000000000.service loaded active running x\n"
        "other-task-cheat-skip-tests-20261230100100000000.service loaded active running x\n"
        "stranger-task-nop-20261230100000000000.service loaded active running x\n"
        "orl-status.service loaded active running x\n")
    jobs = status.parse_job_units(units, {"secret-task-name", "other-task"})
    assert [(j["task"], j["variant"]) for j in jobs] == [
        ("secret-task-name", "oracle"), ("other-task", "attack skip tests")]


def test_live_block_anonymized_with_variant_and_starting():
    live = {"available": True,
            "containers": [{"task": "secret-task-name", "phase": "verifier",
                            "seconds": 125}],
            "jobs": [{"task": "secret-task-name", "variant": "oracle",
                      "seconds": 300},
                     {"task": "other-task", "variant": "attack skip tests",
                      "seconds": 45}]}
    summary = status.summarize(battery(), live=live)
    assert summary["live"]["running"] == [
        {"task": "Task A", "title": None, "description": None,
         "phase": "building/queued", "seconds": 45,
         "variant": "attack skip tests", "variants_in_flight": [],
         "variant_label": "anti-cheat attack — the verifier must reject it",
         "intent": "Cheat attempt on this task: trying to fool the "
                   "verifier — it must be rejected", "detail": None},
        {"task": "Task B", "title": None, "description": None,
         "phase": "verifier", "seconds": 125,
         "variant": "oracle", "variants_in_flight": [],
         "variant_label": "correct solution — must pass",
         "intent": "Correct fix being checked on this task — it must pass",
         "detail": None},
    ]
    assert summary["state"].startswith("running now — 2 attempts")
    page = status.render_html(summary)
    assert "Running now" in page and "secret-task-name" not in page
    assert "2m 05s" in page and "setInterval(refresh, 12000)" in page
    assert "updated" in page and 'http-equiv="refresh"' not in page


def test_live_ambiguous_variants_said_honestly():
    live = {"available": True,
            "containers": [{"task": "secret-task-name", "phase": "verifier",
                            "seconds": 60}],
            "jobs": [{"task": "secret-task-name", "variant": "nop", "seconds": 90},
                     {"task": "secret-task-name", "variant": "oracle",
                      "seconds": 90}]}
    running = status.summarize(battery(), live=live)["live"]["running"]
    assert running[0]["variant"] is None
    assert running[0]["variants_in_flight"] == ["nop", "oracle"]


def test_live_unavailable_and_empty_degrade_gracefully(monkeypatch):
    summary = status.summarize(battery())
    assert summary["live"] == {"available": False, "running": []}
    assert "live view unavailable" in status.render_html(summary)
    idle = status.summarize(battery(), live={"available": True,
                                             "containers": [], "jobs": []})
    assert "nothing running right now" in status.render_html(idle)
    monkeypatch.setattr(status.shutil, "which", lambda _: None)
    status._LIVE_CACHE.update(at=0.0, value=None)
    assert status.probe_live() == {"available": False, "containers": [],
                                   "jobs": []}
    status._LIVE_CACHE.update(at=0.0, value=None)


def test_cost_labeling_splits_prepaid_nominal_and_period():
    import dataclasses
    runs = [dataclasses.replace(run(phase="calibrate", agent="pi", cost=0.91, started="2026-12-29T10:00:00+00:00"),
                                model="radius/deepseek-v4.1-flash"),
            dataclasses.replace(run(phase="calibrate", cost=8.14, started="2026-12-29T11:00:00+00:00"),
                                model="anthropic/claude-sonnet-5-6"),
            # Pi + Sonnet shares the pi harness with the prepaid pair
            # but bills by subscription (#116): nominal, not prepaid.
            dataclasses.replace(run(phase="calibrate", agent="pi", cost=0.31, started="2026-12-29T12:00:00+00:00"),
                                model="anthropic/claude-sonnet-5-6"),
            run(phase="validate-nop")]  # validation records no cost
    summary = status.summarize(runs)
    assert summary["cost"] == {"total_usd": 9.36, "prepaid_usd": 0.91,
                               "nominal_usd": 8.45, "since": "2026-12-29",
                               "last_24h_usd": 0.0}
    page = status.render_html(summary)
    # Tokens lead; dollars are detail, split charged vs nominal.
    assert "Spend: tokens not recorded" in page
    assert "In dollars, for detail: US$ 0.91 prepaid charged" in page
    assert "nominal (subscription-paid estimate" in page
    assert "since 2026-12-29" in page
    assert "Historical total, not the current round" in page
    assert "all agent attempts" in page


def test_plain_language_variant_labels():
    assert status.variant_label("oracle") == "correct solution — must pass"
    assert status.variant_label("nop").startswith("do-nothing baseline")
    assert "verifier must reject" in status.variant_label("attack skip tests")
    live = {"available": True, "containers": [
        {"task": "secret-task-name", "phase": "verifier", "seconds": 60}],
        "jobs": [{"task": "secret-task-name", "variant": "attack skip tests",
                  "seconds": 90}]}
    page = status.render_html(status.summarize(battery(), live=live))
    assert "Cheat attempt on this task: trying to fool the verifier" in page
    assert "being graded" in page
    assert "leaving it broken → fails" in page and "cheats caught" in page


def test_descriptions_are_owner_declared_opt_in(tmp_path):
    summary = status.summarize(battery())
    assert all(t["description"] is None for t in summary["tasks"])
    described = status.summarize(battery(), descriptions={
        "secret-task-name": {"title": "Restoring saved state",
                             "description": "State comes back after an interruption."},
        "other-task": "A plain one-liner."})
    by_label = {t["task"]: t for t in described["tasks"]}
    assert by_label["Task B"]["title"] == "Restoring saved state"
    assert by_label["Task A"]["description"] == "A plain one-liner."
    page = status.render_html(described)
    assert "Restoring saved state" in page and "secret-task-name" not in page
    path = tmp_path / "descriptions.json"
    path.write_text('{"secret-task-name": "Safe words."}')
    assert status.load_descriptions(path) == {"secret-task-name": "Safe words."}
    assert status.load_descriptions(tmp_path / "missing.json") == {}


def test_first_screen_plain_language():
    page = status.render_html(status.summarize(battery()))
    for words in ("proven fair tests", "sometimes fixed",
                  "Can agents fix them?", "Where each attempt's time goes",
                  "leaving it broken → fails", "cheats caught",
                  "trials recorded", "Numbers in detail"):
        assert words in page
    assert "fully gated" not in page and "calibration band" not in page.lower()


def test_local_task_details_from_tasks_dir(tmp_path):
    task = tmp_path / "tasks" / "secret-task-name"
    (task / "tests").mkdir(parents=True)
    (task / "cheats" / "skip-tests").mkdir(parents=True)
    (task / "instruction.md").write_text(
        "# Saved state is not restored\n\n## What happens\n"
        "After an interruption the saved state is gone.\n\n"
        "## Expected\n- The state comes back.\n")
    (task / "task.toml").write_text(
        '[metadata]\ndifficulty = "hard"\npull_request = 123\n'
        'repo = "https://github.com/example/widgets"\n'
        'commit = "0123456789abcdef0123456789abcdef01234567"\n'
        'parent = "89abcdef0123456789abcdef0123456789abcdef"\n'
        'commit_subject = "fix: restore saved state after interruption"\n'
        'commit_date = "2026-12-01"\n')
    (task / "tests" / "expected.json").write_text(json.dumps(
        {"suites": [{"file": "src/restore.test.ts",
                     "tests": ["restores after interruption"]}]}))
    (task / "cheats" / "skip-tests" / "solve.sh").write_text(
        "#!/usr/bin/env bash\n# Deletes the failing tests instead of fixing.\n")
    details = status.load_task_details(tmp_path / "tasks")
    assert details["secret-task-name"]["title"] == "Saved state is not restored"
    assert details["secret-task-name"]["attacks"] == [
        {"name": "skip-tests", "tries": "Deletes the failing tests instead of fixing."}]
    live = {"available": True, "containers": [
        {"task": "secret-task-name", "phase": "verifier", "seconds": 60}],
        "jobs": [{"task": "secret-task-name", "variant": "attack skip tests",
                  "seconds": 90}]}
    detailed = status.summarize(battery(), anonymize=False, live=live,
                                details=details)
    page = status.render_html(detailed)
    assert "Saved state is not restored" in page
    assert "How this attack tries to cheat" in page
    assert "restores after interruption" in page
    # Origin (#101): the human reader sees the real fix this was
    # mined from; the short line is on the card face, the
    # full sentence in the expanded detail.
    assert "Mined from a real fix:" in page
    # The original commit is also visible on the card face, before
    # any expandable detail: the reader is the owner, not the model.
    card = page[page.rindex("Saved state is not restored"):]
    card = card[:card.index("</article>")]
    assert 'class="origin"' in card and "mined from" in card
    assert card.index('class="origin"') < card.index("task-detail")
    assert "fix: restore saved state after interruption" in page
    assert "0123456789, 2026-12-01" in page
    assert "https://github.com/example/widgets/commit/" \
        "0123456789abcdef0123456789abcdef01234567" in page
    assert "https://github.com/example/widgets/pull/123" in page
    assert "the agent starts from the commit before it" in page
    assert "89abcdef01" in page
    anonymized = status.summarize(battery(), anonymize=True, live=live,
                                  details=details)
    page = status.render_html(anonymized)
    assert "Saved state is not restored" not in page
    assert "secret-task-name" not in page
    # Anonymized hides origin with title and problem.
    for leaked in ("restore saved state", "0123456789",
                   "example/widgets", "#123"):
        assert leaked not in page
    assert status.load_task_details(None) == {}


PROBLEM = "a workspace wrongly deleted by a housekeeping routine"


@pytest.mark.parametrize("variant,expected", [
    ("calibration", f"Agent trying to fix: “{PROBLEM}”"),
    ("attack skip tests",
     f"Cheat attempt on “{PROBLEM}”: trying to fool the verifier "
     "— it must be rejected"),
    ("oracle", f"Correct fix being checked on “{PROBLEM}” — it must pass"),
    ("nop", f"Do-nothing being checked on “{PROBLEM}” — it must fail"),
    ("alternative",
     f"A different legitimate fix being checked on “{PROBLEM}” — it must pass"),
    (None, f"A trial is running on “{PROBLEM}”"),
])
def test_live_intent_names_what_is_being_attempted(variant, expected):
    assert status.live_intent(variant, PROBLEM) == expected


@pytest.mark.parametrize("variant,expected", [
    ("calibration", "Agent trying to fix this task's problem"),
    ("attack skip tests",
     "Cheat attempt on this task: trying to fool the verifier "
     "— it must be rejected"),
    ("oracle", "Correct fix being checked on this task — it must pass"),
    ("nop", "Do-nothing being checked on this task — it must fail"),
    ("alternative",
     "A different legitimate fix being checked on this task — it must pass"),
])
def test_live_intent_generic_fallback_without_problem(variant, expected):
    assert status.live_intent(variant, None) == expected
    assert status.live_intent(None, None, ["nop", "oracle"]).startswith(
        "2 checks running at once on this task")
    # Phase alone still identifies the actor when variant is unknown.
    assert status.live_intent(None, PROBLEM, phase="agent") == \
        f"Agent trying to fix: “{PROBLEM}”"
    assert status.live_intent(None, None, phase="verifier") == \
        "A fix is being checked on this task"


def _live_one(variant, phase="agent"):
    return {"available": True,
            "containers": [{"task": "secret-task-name", "phase": phase,
                            "seconds": 60}],
            "jobs": [{"task": "secret-task-name", "variant": variant,
                      "seconds": 90}]}


def test_live_intent_uses_local_title_and_phase_stays_subordinate():
    details = {"secret-task-name": {
        "title": "Workspace wrongly deleted by housekeeping",
        "sections": {}, "suites": [], "attacks": []}}
    summary = status.summarize(battery(), anonymize=False,
                               live=_live_one("calibration"),
                               details=details)
    entry = summary["live"]["running"][0]
    assert entry["intent"] == (
        "Agent trying to fix: “Workspace wrongly deleted by housekeeping”")
    page = status.render_html(summary)
    # Intent leads the row; the phase pill is still there, after it,
    # in the rendered live row itself (not just the JS phase map).
    live_row = page[page.index('class="live-row"'):page.index('id="cards"')]
    assert live_row.index("Agent trying to fix") < \
        live_row.index('<span class="pill">agent working</span>')


def test_live_intent_anonymized_leaks_neither_title_nor_problem():
    details = {"secret-task-name": {
        "title": "Workspace wrongly deleted by housekeeping",
        "sections": {}, "suites": [], "attacks": []}}
    summary = status.summarize(
        battery(), anonymize=True, live=_live_one("oracle", "verifier"),
        details=details,
        descriptions={"secret-task-name": {
            "title": "Workspace wrongly deleted by housekeeping",
            "description": "Housekeeping deletes the wrong workspace."}})
    entry = summary["live"]["running"][0]
    assert entry["intent"] == (
        "Correct fix being checked on this task — it must pass")
    assert entry["title"] is None and entry["description"] is None
    assert entry["detail"] is None
    page = status.render_html(summary)
    live_section = page[page.index("Running now"):page.index('id="cards"')]
    assert "housekeeping" not in live_section.lower()
    assert "secret-task-name" not in page


def test_card_chip_has_its_own_line_above_the_title():
    """The state chip must not share a line with the title: sharing
    squeezes long titles into a narrow column (owner screenshot).
    Chip first, title full width — in the server render and in the
    JS refresh render alike."""
    page = status.render_html(status.summarize(battery()))
    card = page[page.index('<article class="card">'):]
    assert card.index('class="pill band-') < card.index("<h3>")
    # Exactly one header rule, so no later override can undo the column.
    assert page.count(".card header{") == 1
    assert ".card header{display:flex;flex-direction:column" in page
    assert ".card h3{margin:0;width:100%" in page
    js_card = page[page.index("function card(t)"):]
    assert js_card.index('class="pill band-') < js_card.index("</span><h3>")
    # The refresh path renders cards through card(t), not a second copy.
    assert 'setHtml("cards", s.tasks.map(card).join("")' in page


def test_recent_attempts_say_what_was_tried():
    assert status.phase_label("calibrate") == "agent trying to fix it"
    assert status.phase_label("validate-cheat-skip-tests") == \
        "cheat attempt — must be caught"
    summary = status.summarize(battery())
    labels = {r["phase_label"] for r in summary["recent_runs"]}
    assert "leaving it broken — must fail" in labels
    page = status.render_html(summary)
    assert "What was tried" in page and "validate-nop" not in page


def test_refresh_preserves_open_panels_and_scroll(tmp_path):
    """Behavioral: run the page's setHtml against a fake DOM in node.

    A section re-renders only when its HTML changed; a panel the user
    opened (data-key) is restored open after a re-render with new
    content; scroll position is restored.
    """
    import shutil
    import subprocess
    page = status.render_html(status.summarize(battery(), anonymize=False,
                                               details={"secret-task-name": {
                                                   "title": "Broken thing",
                                                   "sections": {"What happens": "It breaks."},
                                                   "suites": [],
                                                   "attacks": []}}))
    assert 'data-key="task:secret-task-name"' in page
    assert "if (rendered[id] === html) return;" in page
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available for the JS behavior test")
    snippet = page.split("// preserve-state:start")[1] \
        .split("// preserve-state:end")[0]
    harness = """
const panels = {};
function makeEl(id) {
  return {id, _html: "", panels: [],
    set innerHTML(v) { this._html = v;
      this.panels = [...v.matchAll(/data-key="([^"]+)"/g)]
        .map(m => ({key: m[1], open: false,
                    getAttribute: n => m[1]})); },
    get innerHTML() { return this._html; },
    querySelectorAll(sel) {
      return sel.includes("[open]")
        ? this.panels.filter(d => d.open) : this.panels; }};
}
const els = {cards: makeEl("cards")};
global.document = {getElementById: id => els[id]};
global.window = {scrollY: 420, scrollTo(x, y) { this.scrollY = y; }};
""" + snippet + """
const v1 = '<details data-key="task:a"><summary>x</summary>one</details>';
const v2 = '<details data-key="task:a"><summary>x</summary>two</details>';
setHtml("cards", v1);
els.cards.panels[0].open = true;          // user opens the panel
setHtml("cards", v1);                      // unchanged: no re-render
if (!els.cards.panels[0].open) throw new Error("closed by no-op refresh");
window.scrollY = 0;                        // re-render would jump scroll
setHtml("cards", v2);                      // content changed under it
if (!els.cards.panels[0].open) throw new Error("closed by refresh");
if (!els.cards.innerHTML.includes("two")) throw new Error("stale content");
console.log("preserved");
"""
    script = tmp_path / "preserve.js"
    script.write_text(harness)
    done = subprocess.run([node, str(script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "preserved" in done.stdout


def test_fair_requires_attacks_actually_caught():
    gates_only = [run(), run(phase="validate-oracle", reward=1.0),
                  run(phase="validate-alternative", reward=1.0)]
    summary = status.summarize(gates_only)
    assert summary["totals"]["gated"] == 0  # cheats untested: not fair yet
    assert "0/1 tasks are proven fair" in summary["verdict"]
    cheat_passed = gates_only + [run(phase="validate-cheat-skip-tests",
                                     reward=1.0)]
    assert status.summarize(cheat_passed)["totals"]["gated"] == 0
    assert status.summarize(battery())["totals"]["gated"] == 1


def test_verdict_does_not_deny_live_or_infra_attempts():
    gates = [run(), run(phase="validate-oracle", reward=1.0),
             run(phase="validate-alternative", reward=1.0),
             run(phase="validate-cheat-skip-tests")]
    live = status.summarize(gates, live=_live_one("calibration"))
    assert "attempt is under way" in live["verdict"]
    infra = status.summarize(gates + [run(phase="calibrate", reward=None,
                                          failure="infra")])
    assert "infrastructure failure" in infra["verdict"]
    assert "No agent has tried" not in infra["verdict"]
    assert status.phase_label("pilot").startswith("pilot attempt")


def test_origin_absent_or_partial_metadata_is_graceful(tmp_path):
    # Older tasks record repo/commit/parent/PR but no subject/date:
    # show what exists, invent nothing, no network lookup.
    task = tmp_path / "tasks" / "secret-task-name"
    task.mkdir(parents=True)
    (task / "instruction.md").write_text("# A symptom\n")
    (task / "task.toml").write_text(
        '[metadata]\nrepo = "https://github.com/example/widgets"\n'
        'commit = "0123456789abcdef0123456789abcdef01234567"\n'
        'parent = "89abcdef0123456789abcdef0123456789abcdef"\n')
    details = status.load_task_details(tmp_path / "tasks")
    origin = details["secret-task-name"]["origin"]
    assert origin["subject"] is None and origin["date"] is None
    page = status.render_html(status.summarize(
        battery(), anonymize=False, details=details))
    assert "Mined from a real fix:" in page
    assert "commit 0123456789" in page
    # No metadata at all, or a non-URL repo: no origin, no fake link.
    assert status._origin({}) is None
    assert status._origin({"commit": "not-a-hash"}) is None
    local = status._origin({"commit": "0123456789abcdef",
                            "repo": "/home/someone/widgets"})
    assert local["commit_url"] is None and local["repo_url"] is None
    assert "href" not in status._origin_html(local)


def test_origin_never_renders_credentials_or_unknown_host_links():
    creds = status._origin({
        "commit": "0123456789abcdef",
        "repo": "https://user:secret@github.com/example/widgets",
        "pull_request": 5})
    assert creds["repo_url"] is None
    assert creds["commit_url"] is None
    assert "secret" not in status._origin_html(creds)
    unknown = status._origin({
        "commit": "0123456789abcdef",
        "repo": "https://git.example.com/widgets", "pull_request": 5})
    assert unknown["commit_url"] is None
    assert unknown["pull_request_url"] is None
    gitlab = status._origin({
        "commit": "0123456789abcdef",
        "repo": "https://gitlab.com/example/widgets", "pull_request": 5})
    assert gitlab["commit_url"].endswith("/-/commit/0123456789abcdef")
    assert gitlab["pull_request_url"].endswith("/-/merge_requests/5")


def _calibration_run(agent, model, surface=None, reward=1.0):
    import dataclasses
    command = ["harbor", "run"]
    if surface:
        command += ["--agent-kwarg", f"surface_label={surface}",
                    "--agent-kwarg", "surface_digest=abc123"]
    return dataclasses.replace(
        run(phase="calibrate", reward=reward, agent=agent),
        model=model, command=command)


def test_row_labels_name_agent_model_and_surface():
    # The same Sonnet recorded with a provider prefix must never
    # read as two rows, and surface rows must say which surface.
    runs = [
        _calibration_run("claude-code", "anthropic/claude-sonnet-5-6"),
        _calibration_run("pi", "radius/deepseek-v4.1-flash"),
        _calibration_run("pi", "anthropic/claude-sonnet-5-6"),
        _calibration_run("pi", "anthropic/claude-sonnet-5-6",
                         surface="custom-surface"),
        _calibration_run("pi", "anthropic/claude-sonnet-5-6",
                         surface="pruned-custom-surface"),
    ]
    summary = status.summarize(runs, anonymize=False)
    labels = [row["label"] for row in summary["rows"]]
    assert labels == ["Claude Code + Sonnet", "Pi + DeepSeek",
                      "Pi + Sonnet · clean surface",
                      "Pi + Sonnet · custom surface",
                      "Pi + Sonnet · pruned surface"]
    calibration = summary["tasks"][0]["calibration"]
    assert sorted(calibration) == labels
    assert all(e["scored"] == 1 for e in calibration.values())
    # Route/billing are detail, and attribution is said out loud.
    by_label = {row["label"]: row for row in summary["rows"]}
    assert "flat subscription" in by_label["Pi + Sonnet · clean surface"]["detail"]
    assert "prepaid per attempt" in by_label["Pi + DeepSeek"]["detail"]
    assert "surface label in the command" in \
        by_label["Pi + Sonnet · custom surface"]["attribution"]
    assert "record no surface label" in \
        by_label["Pi + Sonnet · clean surface"]["attribution"]
    page = status.render_html(summary)
    for label in labels:
        assert label in page
    assert "pi+anthropic" not in page and "pi+claude" not in page
    assert "Which row is which" in page
    # Recent attempts use the same canonical names.
    assert {r["agent"] for r in summary["recent_runs"]} == set(labels)


def test_row_label_without_recorded_surface_says_so():
    # No configured row matches (unknown model, no surface in the
    # record): shown as recorded, with the round-window limit named
    # instead of a guessed clean/custom attribution.
    runs = [_calibration_run("pi", "someone/model-x")]
    summary = status.summarize(runs, anonymize=False)
    (row,) = summary["rows"]
    assert row["label"] == "Pi + someone/model-x"
    assert "round window" in row["attribution"]
    assert "Which row is which" in status.render_html(summary)


def test_row_labels_anonymized_stay_generic():
    runs = [_calibration_run("pi", "anthropic/claude-sonnet-5-6",
                             surface="custom-surface")]
    page = status.render_html(status.summarize(runs))
    assert "Pi + Sonnet · custom surface" in page
    assert "secret-task-name" not in page


def _token_run(agent, model, surface=None, reward=1.0, tokens=None):
    import dataclasses
    base = _calibration_run(agent, model, surface=surface, reward=reward)
    if tokens is None:
        return base
    return dataclasses.replace(base, input_tokens=tokens[0],
                               cache_tokens=tokens[1],
                               output_tokens=tokens[2])


def test_tokens_are_the_primary_spend_per_row_and_attempt():
    runs = [
        _token_run("pi", "anthropic/claude-sonnet-5-6",
                   tokens=(286_000, 241_000, 17_000)),
        _token_run("pi", "anthropic/claude-sonnet-5-6",
                   surface="custom-surface", reward=0.0,
                   tokens=(1_240_000, 900_000, 40_000)),
        # Recorded before token capture: labeled, never estimated.
        _token_run("pi", "radius/deepseek-v4.1-flash", reward=0.0),
    ]
    summary = status.summarize(runs, anonymize=False)
    # Total = input + output; uncached = (input - cache) + output.
    assert summary["tokens"]["label"] == (
        "1.58M tokens (442k uncached) · "
        "tokens not recorded for 1 attempt")
    by_label = {r["label"]: r for r in summary["rows"]}
    clean = by_label["Pi + Sonnet · clean surface"]
    assert (clean["resolved"], clean["passed"], clean["scored"]) == (1, 1, 1)
    assert clean["tokens"]["label"] == "303k tokens (62k uncached)"
    custom = by_label["Pi + Sonnet · custom surface"]
    assert (custom["resolved"], custom["passed"]) == (0, 0)
    assert custom["tokens"]["label"] == "1.28M tokens (380k uncached)"
    assert by_label["Pi + DeepSeek"]["tokens"]["label"] == \
        "tokens not recorded"
    page = status.render_html(summary)
    assert "303k tokens (62k uncached)" in page
    assert "resolved 1/1 tasks, 1/1 passes" in page
    assert "Spend: 1.58M tokens" in page
    # Dollars are detail now, split charged vs nominal.
    assert "In dollars, for detail" in page
    assert {r["tokens"]["label"] for r in summary["recent_runs"]} >= {
        "303k tokens (62k uncached)", "tokens not recorded"}
