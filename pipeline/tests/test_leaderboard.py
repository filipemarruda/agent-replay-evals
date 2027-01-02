"""The aggregate leaderboard generator: rendering, arithmetic, rejection.

The schema is aggregate by construction — these tests pin that there is no
field through which a private task's detail could be published, and that
unpublished/unmeasured values render as words, never as invented numbers.
"""

import json
from pathlib import Path

import pytest

from orl import cli, leaderboard

REPO = Path(__file__).resolve().parents[2]


def row(**overrides):
    base = {
        "batch": "Batch 2 (example shape)",
        "agent": "agent-a",
        "model": "model-x",
        "tasks": 6,
        "attempts_per_task": 3,
        "scored_attempts": 18,
        "passed_attempts": 11,
        "resolved_tasks": 5,
        "discriminating_tasks": 4,
        "mean_cost_usd_per_scored_attempt": 0.1234,
        "mean_wall_time_seconds_per_scored_attempt": 754,
        "date": "2026-12-30",
        "pipeline_version": "0.1.0",
    }
    return {**base, **overrides}


def test_renders_rates_cost_and_time():
    text = leaderboard.table({"rows": [row()]})
    assert "| Batch 2 (example shape) | agent-a + model-x | 6 | 3 |" in text
    assert "11/18 (61.1%)" in text          # pass@1 over scored attempts
    assert "5/6 (83.3%)" in text            # resolved in at least one attempt
    assert "4/6 (66.7%)" in text            # discriminating band
    assert "US$0.1234" in text
    assert "12.6 min" in text
    assert "| 2026-12-30 | 0.1.0 |" in text


def test_nulls_render_as_words_not_numbers():
    text = leaderboard.table({"rows": [row(
        scored_attempts=None, passed_attempts=None, resolved_tasks=None,
        discriminating_tasks=None, mean_cost_usd_per_scored_attempt=None,
        mean_wall_time_seconds_per_scored_attempt=None, date=None,
        pipeline_version=None)]})
    assert text.count("not published") == 5   # pass@1, resolved, band, date, pipeline
    assert text.count("not measured") == 3    # tokens, cost, wall time


def test_rows_keep_input_order_not_score_order():
    weak = row(agent="weak", passed_attempts=2, resolved_tasks=2)
    strong = row(agent="strong", passed_attempts=17, resolved_tasks=6)
    lines = leaderboard.table({"rows": [weak, strong]}).splitlines()
    assert "weak" in lines[2] and "strong" in lines[3]


def test_optional_fields_default_to_unpublished():
    minimal = {k: row()[k] for k in leaderboard.REQUIRED}
    text = leaderboard.table({"rows": [minimal]})
    assert "not published" in text and "not measured" in text


@pytest.mark.parametrize("field", ["task", "task_name", "instruction",
                                   "solution", "verifier", "per_task_results",
                                   "evidence", "commit"])
def test_per_task_fields_are_rejected(field):
    with pytest.raises(leaderboard.Invalid, match="aggregate-only"):
        leaderboard.table({"rows": [row(**{field: "anything"})]})


@pytest.mark.parametrize("data", [
    [], {}, {"rows": []}, {"rows": "x"}, {"rows": [row()], "extra": 1},
    {"rows": ["not-an-object"]},
])
def test_malformed_input_is_rejected(data):
    with pytest.raises(leaderboard.Invalid):
        leaderboard.table(data)


@pytest.mark.parametrize("overrides", [
    {"tasks": 0}, {"tasks": None}, {"tasks": True}, {"attempts_per_task": 0},
    {"agent": ""}, {"agent": "two\nlines"}, {"model": 3},
    {"agent": "carriage\rreturn"}, {"agent": "escape\x1b[31mred"},
    {"cost_basis": "free"},
    {"cost_basis": "subscription_flat"},  # per-attempt cost also set
    {"passed_attempts": 19},                       # more passes than scored
    {"scored_attempts": 19, "passed_attempts": 19},  # infra attempts counted
    {"scored_attempts": 0, "passed_attempts": 0},
    {"passed_attempts": None},                     # scored without passed
    {"scored_attempts": None},                     # passed without scored
    {"resolved_tasks": 7}, {"discriminating_tasks": 7},
    {"passed_attempts": 0, "resolved_tasks": 1},   # disagree on any success
    {"passed_attempts": 16, "resolved_tasks": 5},  # cannot fit in 5 x 3
    {"passed_attempts": 2, "resolved_tasks": 5},   # 5 solved, only 2 passes
    {"mean_cost_usd_per_scored_attempt": -1},
    {"mean_wall_time_seconds_per_scored_attempt": float("inf")},
    {"date": "30/12/2026"}, {"date": "2026-2-3"}, {"pipeline_version": ""},
])
def test_inconsistent_rows_are_rejected(overrides):
    with pytest.raises(leaderboard.Invalid):
        leaderboard.table({"rows": [row(**overrides)]})


def test_missing_required_field_is_rejected():
    incomplete = row()
    del incomplete["model"]
    with pytest.raises(leaderboard.Invalid, match="missing required"):
        leaderboard.table({"rows": [incomplete]})


def test_batch_rows_must_agree_on_batch_properties():
    with pytest.raises(leaderboard.Invalid, match="disagree on tasks"):
        leaderboard.table({"rows": [row(), row(agent="b", tasks=7,
                                               scored_attempts=21)]})
    with pytest.raises(leaderboard.Invalid, match="disagree on discriminating"):
        leaderboard.table({"rows": [row(), row(agent="b", discriminating_tasks=2)]})
    # A null first row must not mask a conflict between later rows.
    with pytest.raises(leaderboard.Invalid, match="disagree on discriminating"):
        leaderboard.table({"rows": [
            row(discriminating_tasks=None),
            row(agent="b", discriminating_tasks=2),
            row(agent="c", discriminating_tasks=4),
        ]})


def test_duplicate_pair_on_a_batch_is_rejected():
    with pytest.raises(leaderboard.Invalid, match="duplicate"):
        leaderboard.table({"rows": [row(), row()]})


def test_pipes_in_names_are_escaped():
    text = leaderboard.table({"rows": [row(agent="a|b")]})
    assert "a\\|b + model-x" in text


def test_markdown_in_labels_is_escaped():
    text = leaderboard.table({"rows": [row(agent="[click](https://x.example)",
                                           model="<b>*m*</b>")]})
    assert "[click]" not in text and "\\[click\\]" in text
    assert "<b>" not in text and "\\<b\\>" in text


def test_cost_and_time_formatting():
    text = leaderboard.table({"rows": [row(
        mean_cost_usd_per_scored_attempt=2.5,
        mean_wall_time_seconds_per_scored_attempt=42)]})
    assert "US$2.50" in text and "42 s" in text
    whole = leaderboard.table({"rows": [row(mean_cost_usd_per_scored_attempt=1.0)]})
    assert "US$1.00" in whole
    tiny = leaderboard.table({"rows": [row(
        mean_cost_usd_per_scored_attempt=0.00001,
        mean_wall_time_seconds_per_scored_attempt=0.2)]})
    assert "<US$0.0001" in tiny and "<1 s" in tiny


def test_subscription_cost_renders_as_flat_not_unmeasured():
    text = leaderboard.table({"rows": [row(
        cost_basis="subscription_flat", mean_cost_usd_per_scored_attempt=None)]})
    assert "flat subscription (not per attempt)" in text


def test_batch_rows_must_share_the_sampling_budget():
    with pytest.raises(leaderboard.Invalid, match="disagree on attempts_per_task"):
        leaderboard.table({"rows": [row(), row(agent="b", attempts_per_task=5,
                                               scored_attempts=30)]})


def test_cli_renders_a_file(tmp_path, capsys):
    source = tmp_path / "aggregate.json"
    source.write_text(json.dumps({"rows": [row()]}))
    cli.main(["leaderboard", str(source)])
    assert "agent-a + model-x" in capsys.readouterr().out


def test_cli_rejects_bad_input(tmp_path):
    source = tmp_path / "aggregate.json"
    source.write_text(json.dumps({"rows": [row(task_name="secret")]}))
    with pytest.raises(SystemExit, match="aggregate-only"):
        cli.main(["leaderboard", str(source)])
    with pytest.raises(SystemExit, match="cannot read"):
        cli.main(["leaderboard", str(tmp_path / "missing.json")])
    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe{}")
    with pytest.raises(SystemExit, match="cannot read"):
        cli.main(["leaderboard", str(binary)])


def test_published_rows_match_the_doc():
    """docs/LEADERBOARD.md's table is generated, not hand-typed."""
    data = json.loads((REPO / "docs" / "leaderboard-batch1.json").read_text())
    doc = (REPO / "docs" / "LEADERBOARD.md").read_text()
    assert leaderboard.table(data) in doc
    for entry in data["rows"]:
        assert entry["tasks"] == 6
        # Batch 1 and the original (misleading) batch 2 landed 1 of 6
        # in band; the corrected batch lands 3 of 6 pooled.
        expected_band = 3 if entry["batch"].startswith("Batch 2 corrected") else 1
        assert entry["discriminating_tasks"] == expected_band
    # Batch 1 carries only published aggregates: no per-agent rate.
    batch1 = [e for e in data["rows"] if e["batch"].startswith("Batch 1")]
    assert len(batch1) == 2
    for entry in batch1:
        assert entry["passed_attempts"] is None
    # Batch 2 rows disclose early stopping, and the quarantined-task
    # count travels with the table (denominator never shrunk).
    batch2 = [e for e in data["rows"]
              if e["batch"] == "Batch 2 (Orca case study)"]
    assert len(batch2) == 2
    for entry in batch2:
        assert entry["early_stopped_tasks"] == 6
        assert entry["scored_attempts"] == 12
    assert "quarantined **3 of the 6 tasks**" in doc
    # Corrected-batch rows: two clean-surface Pi rows differing only in
    # model, plus the full and pruned custom-surface rows on the same
    # model as the clean Sonnet row, pooled band 3 of 6, and the
    # missing Claude Code row on the corrected batch declared in the doc
    # so no harness delta is read into the table. Each row staged its
    # own floor discipline, so early-stopped counts may differ per row
    # (the pruned row scored a tiebreak attempt on its one mixed task).
    corrected = [e for e in data["rows"]
                 if e["batch"].startswith("Batch 2 corrected")]
    assert len(corrected) == 4
    assert {e["agent"] for e in corrected} == {
        "Pi (clean surface)", "Pi (custom surface)",
        "Pi (pruned surface)"}
    assert {e["model"] for e in corrected} == {
        "anthropic/claude-sonnet-5-6", "radius/deepseek-v4.1-flash"}
    for entry in corrected:
        assert entry["discriminating_tasks"] == 3
        assert entry["scored_attempts"] == \
            18 - entry["early_stopped_tasks"]
    pruned = [e for e in corrected
              if e["agent"] == "Pi (pruned surface)"]
    assert len(pruned) == 1
    assert pruned[0]["early_stopped_tasks"] == 5
    assert pruned[0]["scored_attempts"] == 13
    assert "no Claude Code row on the corrected batch" in doc


def test_row_names_are_canonical_agent_model_surface():
    # Provider prefixes never render, and the surface is part of the
    # name so clean/custom/pruned rows cannot read as duplicates.
    assert leaderboard.row_name(
        "Pi (clean surface)", "anthropic/claude-sonnet-5-6") == \
        "Pi + Sonnet · clean surface"
    assert leaderboard.row_name(
        "Pi (custom surface)", "anthropic/claude-sonnet-5-6") == \
        "Pi + Sonnet · custom surface"
    assert leaderboard.row_name(
        "Pi (pruned surface)", "anthropic/claude-sonnet-5-6") == \
        "Pi + Sonnet · pruned surface"
    assert leaderboard.row_name("Claude Code", "anthropic/claude-sonnet-5-6") \
        == "Claude Code + Sonnet"
    assert leaderboard.row_name("Pi", "radius/deepseek-v4.1-flash") \
        == "Pi + DeepSeek"
    # Unknown pairs render as recorded, prefix aside.
    assert leaderboard.row_name("agent-a", "model-x") == "agent-a + model-x"


def test_tokens_render_total_with_uncached_in_parentheses():
    text = leaderboard.table({"rows": [row(
        total_tokens=17_282_001, uncached_tokens=1_784_066)]})
    assert "17.28M (1.78M uncached)" in text


def test_token_fields_go_together_and_uncached_never_exceeds_total():
    with pytest.raises(leaderboard.Invalid, match="go together"):
        leaderboard.table({"rows": [row(total_tokens=100)]})
    with pytest.raises(leaderboard.Invalid, match="exceeds total_tokens"):
        leaderboard.table({"rows": [row(total_tokens=100,
                                        uncached_tokens=101)]})
