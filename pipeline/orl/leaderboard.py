"""Render the aggregate leaderboard table from aggregate JSON.

The input is aggregate by construction: a row is one agent+model pair on one
batch of tasks, and the schema has no field for a task name, instruction,
solution, verifier, or per-task result. Unknown keys are rejected rather
than ignored, so private task detail cannot be published through this
format by accident. See docs/LEADERBOARD.md for the definitions.

Rows render in input order. They are deliberately not sorted by score: at
the batch sizes this project runs, the table is a signal, not a ranking.
"""

import argparse
import datetime
import json
import math
import sys
from pathlib import Path

REQUIRED = ("batch", "agent", "model", "tasks", "attempts_per_task")
OPTIONAL = ("scored_attempts", "passed_attempts", "resolved_tasks",
            "discriminating_tasks", "early_stopped_tasks",
            "total_tokens", "uncached_tokens",
            "mean_cost_usd_per_scored_attempt",
            "cost_basis",
            "mean_wall_time_seconds_per_scored_attempt", "date",
            "pipeline_version")
FIELDS = frozenset(REQUIRED + OPTIONAL)

HEADER = ("Batch", "Agent + model", "Tasks", "Attempts / task",
          "Pass@1 (passed / scored)", "Resolved in ≥1 attempt",
          "Tasks in discriminating band", "Tokens (uncached)",
          "Mean cost / scored attempt",
          "Mean wall time / scored attempt", "Date", "Pipeline")


class Invalid(ValueError):
    pass


# One canonical display name per row, the same naming the status
# dashboard uses: agent + model + surface, no provider prefix, so
# rows that differ only by surface never read as duplicates. The
# aggregate input keeps the recorded agent/model; only the rendered
# name is normalized. Unknown agents/models render as recorded.
_AGENT_LABELS = {"claude-code": "Claude Code", "pi": "Pi"}
_MODEL_LABELS = {"claude-sonnet-5-6": "Sonnet",
                 "deepseek-v4.1-flash": "DeepSeek"}
_SURFACES = ("clean surface", "custom surface", "pruned surface")


def row_name(agent: str, model: str) -> str:
    surface = None
    for name in _SURFACES:
        suffix = f" ({name})"
        if agent.endswith(suffix):
            agent, surface = agent[:-len(suffix)], name
            break
    base = model
    for provider in ("anthropic/", "radius/"):
        base = base.removeprefix(provider)
    label = (f"{_AGENT_LABELS.get(agent, agent)} + "
             f"{_MODEL_LABELS.get(base, base)}")
    return f"{label} · {surface}" if surface else label


def _text(row: dict, field: str, where: str) -> str:
    value = row[field]
    if not isinstance(value, str) or not value.strip() \
            or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise Invalid(f"{where}: {field} must be a non-empty single-line string "
                      "without control characters")
    return value


def _count(row: dict, field: str, where: str, *, minimum: int) -> int | None:
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise Invalid(f"{where}: {field} must be an integer >= {minimum} or null")
    return value


def _mean(row: dict, field: str, where: str) -> float | None:
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        raise Invalid(f"{where}: {field} must be a finite number >= 0 or null")
    return float(value)


def _validate(row: object, index: int) -> dict:
    where = f"row {index + 1}"
    if not isinstance(row, dict):
        raise Invalid(f"{where}: must be an object")
    unknown = sorted(set(row) - FIELDS)
    if unknown:
        raise Invalid(
            f"{where}: unknown field(s) {', '.join(unknown)}; the leaderboard "
            "input is aggregate-only and has no per-task fields")
    missing = [field for field in REQUIRED if field not in row]
    if missing:
        raise Invalid(f"{where}: missing required field(s) {', '.join(missing)}")

    clean = {field: _text(row, field, where) for field in ("batch", "agent", "model")}
    clean["tasks"] = _count(row, "tasks", where, minimum=1)
    clean["attempts_per_task"] = _count(row, "attempts_per_task", where, minimum=1)
    if clean["tasks"] is None or clean["attempts_per_task"] is None:
        raise Invalid(f"{where}: tasks and attempts_per_task must not be null")
    for field in ("scored_attempts", "passed_attempts", "resolved_tasks",
                  "discriminating_tasks", "early_stopped_tasks",
                  "total_tokens", "uncached_tokens"):
        clean[field] = _count(row, field, where, minimum=0)
    # Token spend is the primary measure (#128): total = input +
    # output over the scored attempts, uncached = input not served
    # from cache plus output. Both publish together or neither.
    if (clean["total_tokens"] is None) != (clean["uncached_tokens"] is None):
        raise Invalid(f"{where}: total_tokens and uncached_tokens go "
                      "together (both published or both null)")
    if clean["total_tokens"] is not None \
            and clean["uncached_tokens"] > clean["total_tokens"]:
        raise Invalid(f"{where}: uncached_tokens "
                      f"({clean['uncached_tokens']}) exceeds total_tokens "
                      f"({clean['total_tokens']})")
    for field in ("mean_cost_usd_per_scored_attempt",
                  "mean_wall_time_seconds_per_scored_attempt"):
        clean[field] = _mean(row, field, where)

    basis = row.get("cost_basis", "per_attempt")
    if basis not in ("per_attempt", "subscription_flat"):
        raise Invalid(f"{where}: cost_basis must be \"per_attempt\" or "
                      "\"subscription_flat\"")
    if basis == "subscription_flat" \
            and clean["mean_cost_usd_per_scored_attempt"] is not None:
        raise Invalid(f"{where}: a flat subscription has no per-attempt cost; "
                      "leave mean_cost_usd_per_scored_attempt null")
    clean["cost_basis"] = basis

    date = row.get("date")
    if date is not None:
        try:
            parsed = datetime.date.fromisoformat(date) if isinstance(date, str) else None
        except ValueError:
            parsed = None
        if parsed is None or parsed.isoformat() != date:
            raise Invalid(f"{where}: date must be YYYY-MM-DD or null")
    clean["date"] = date
    version = row.get("pipeline_version")
    clean["pipeline_version"] = None if version is None else _text(
        row, "pipeline_version", where)

    tasks, attempts = clean["tasks"], clean["attempts_per_task"]
    scored, passed = clean["scored_attempts"], clean["passed_attempts"]
    resolved, band = clean["resolved_tasks"], clean["discriminating_tasks"]
    if (scored is None) != (passed is None):
        raise Invalid(f"{where}: scored_attempts and passed_attempts go together "
                      "(both published or both null)")
    if scored is not None:
        if scored == 0:
            raise Invalid(f"{where}: scored_attempts is 0; publish nulls instead "
                          "of a rate over no attempts")
        if passed > scored:
            raise Invalid(f"{where}: passed_attempts ({passed}) exceeds "
                          f"scored_attempts ({scored})")
        if scored > tasks * attempts:
            raise Invalid(f"{where}: scored_attempts ({scored}) exceeds "
                          f"tasks x attempts_per_task ({tasks * attempts}); "
                          "infrastructure attempts do not count as scored")
    if resolved is not None and resolved > tasks:
        raise Invalid(f"{where}: resolved_tasks ({resolved}) exceeds tasks ({tasks})")
    if band is not None and band > tasks:
        raise Invalid(f"{where}: discriminating_tasks ({band}) exceeds tasks ({tasks})")
    # Early stopping is the calibration guards' disclosure
    # (docs/METHODOLOGY.md section 5): a task stops at 2 scored attempts
    # per pair instead of the planned 3, skipping exactly one attempt
    # for this pair. The row must state the attempts actually scored;
    # truncated pass@1 is never dressed as a full round's.
    stopped = clean["early_stopped_tasks"]
    if stopped is not None and stopped > tasks:
        raise Invalid(f"{where}: early_stopped_tasks ({stopped}) exceeds tasks ({tasks})")
    if stopped:
        if attempts != 3:
            raise Invalid(f"{where}: early_stopped_tasks needs attempts_per_task 3 "
                          f"(the guards' floor shape), not {attempts}")
        if scored is None:
            raise Invalid(f"{where}: an early-stopped row must publish "
                          "scored_attempts (attempts actually scored)")
        if scored != tasks * attempts - stopped:
            raise Invalid(f"{where}: scored_attempts ({scored}) does not match "
                          f"tasks x attempts_per_task - early_stopped_tasks "
                          f"({tasks * attempts - stopped}); each stopped task "
                          "skips exactly one attempt for this pair")
        if passed is not None and resolved is not None:
            # A stopped task holds at most 2 passes for this pair, a full
            # task 3: resolved tasks cannot supply more passes than that,
            # however the stopped tasks are distributed among them.
            full_resolved = min(resolved, tasks - stopped)
            most_passes = 3 * full_resolved + 2 * (resolved - full_resolved)
            if passed > most_passes:
                raise Invalid(f"{where}: passed_attempts ({passed}) cannot fit in "
                              f"{resolved} resolved tasks with {stopped} "
                              f"early-stopped (at most {most_passes} passes)")
    elif scored is not None and scored != tasks * attempts:
        # Fewer scored than planned must be explained by disclosed early
        # stops; omitting the field does not make a partial round full.
        raise Invalid(f"{where}: scored_attempts ({scored}) is not the full "
                      f"{tasks * attempts} and early_stopped_tasks does not "
                      "explain the shortfall; disclose the early-stopped "
                      "tasks or do not publish the partial round")
    if passed is not None and resolved is not None:
        if (passed == 0) != (resolved == 0):
            raise Invalid(f"{where}: passed_attempts and resolved_tasks disagree "
                          "on whether anything was solved")
        if passed > resolved * attempts:
            raise Invalid(f"{where}: passed_attempts ({passed}) cannot fit in "
                          f"resolved_tasks x attempts_per_task "
                          f"({resolved * attempts})")
        if resolved > passed:
            raise Invalid(f"{where}: resolved_tasks ({resolved}) exceeds "
                          f"passed_attempts ({passed}); each resolved task "
                          "needs at least one passing attempt")
    return clean


def load(data: object) -> list[dict]:
    """Validate parsed JSON and return the cleaned rows, in input order."""
    if not isinstance(data, dict) or set(data) != {"rows"}:
        raise Invalid('input must be an object with exactly one key: "rows"')
    if not isinstance(data["rows"], list) or not data["rows"]:
        raise Invalid('"rows" must be a non-empty list')
    rows = [_validate(row, index) for index, row in enumerate(data["rows"])]

    seen = set()
    batches: dict[str, dict] = {}
    for row in rows:
        key = (row["batch"], row["agent"], row["model"])
        if key in seen:
            raise Invalid(f"duplicate row for {row['agent']} + {row['model']} "
                          f"on {row['batch']!r}")
        seen.add(key)
        # Tasks and the discriminating band are properties of the batch,
        # pooled across pairs; rows of one batch must not disagree on them.
        # Early stopping is not: a single-pair staged row stops on its own
        # mixed tasks, so rows of one batch may legitimately stop on
        # different counts (each row still discloses its own).
        batch = batches.setdefault(row["batch"], {})
        if row["early_stopped_tasks"]:
            batch["early_stopped_tasks"] = True
        for field in ("tasks", "attempts_per_task", "discriminating_tasks"):
            if row[field] is None:
                continue
            known = batch.setdefault(field, row[field])
            if known != row[field]:
                raise Invalid(f"batch {row['batch']!r}: rows disagree on {field} "
                              f"({known} vs {row[field]})")
    # If one pair's row discloses early stopping, no row of that batch may
    # hide its own stopping behind a full-round shape.
    for name, batch in batches.items():
        if batch.get("early_stopped_tasks"):
            for row in rows:
                if row["batch"] == name and row["early_stopped_tasks"] is None:
                    raise Invalid(f"batch {name!r}: an early-stopped batch must "
                                  "disclose early_stopped_tasks on every row")
    return rows


def _cell(text: str) -> str:
    # Labels are data, not markup: escape what could turn a cell into a
    # link, emphasis, code span, or raw HTML when the table is published.
    for char in "\\`*_[]<>|":
        text = text.replace(char, f"\\{char}")
    return text


def _rate(numerator: int | None, denominator: int, unpublished: str) -> str:
    if numerator is None:
        return unpublished
    return f"{numerator}/{denominator} ({100 * numerator / denominator:.1f}%)"


def _cost(row: dict) -> str:
    if row["cost_basis"] == "subscription_flat":
        return "flat subscription (not per attempt)"
    value = row["mean_cost_usd_per_scored_attempt"]
    if value is None:
        return "not measured"
    if 0 < value < 0.00005:
        return "<US$0.0001"
    text = f"{value:,.4f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    whole, _, fraction = text.partition(".")
    return f"US${whole}.{fraction.ljust(2, '0')}"


def _fmt_tokens(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{value / 1_000:.0f}k"
    return str(value)


def _tokens(row: dict) -> str:
    if row["total_tokens"] is None:
        return "not measured"
    return (f"{_fmt_tokens(row['total_tokens'])} "
            f"({_fmt_tokens(row['uncached_tokens'])} uncached)")


def _time(value: float | None) -> str:
    if value is None:
        return "not measured"
    if 0 < value < 0.5:
        return "<1 s"
    if value < 90:
        return f"{value:.0f} s"
    return f"{value / 60:.1f} min"


def render(rows: list[dict]) -> str:
    lines = [f"| {' | '.join(HEADER)} |", "|" + "---|" * len(HEADER)]
    for row in rows:
        scored, passed = row["scored_attempts"], row["passed_attempts"]
        stopped = row.get("early_stopped_tasks") or 0
        pass_at_1 = "not published" if passed is None else _rate(passed, scored, "")
        attempts = str(row["attempts_per_task"])
        resolved = _rate(row["resolved_tasks"], row["tasks"], "not published")
        band = _rate(row["discriminating_tasks"], row["tasks"], "not published")
        if stopped:
            # Disclosure travels with the numbers it qualifies: planned
            # vs actually scored, truncated pass@1, and a band/resolved
            # count that can only undercount (a conservative lower bound).
            attempts = (f"{row['attempts_per_task']} planned, early-stopped on "
                        f"{stopped}/{row['tasks']} tasks ({scored} scored, "
                        f"{stopped} skipped for this pair)")
            pass_at_1 += " (early-stopped, truncated)"
            if row["resolved_tasks"] is not None:
                resolved += " (lower bound)"
            if row["discriminating_tasks"] is not None:
                band += " (lower bound)"
        cells = [
            _cell(row["batch"]),
            _cell(row_name(row["agent"], row["model"])),
            str(row["tasks"]),
            attempts,
            pass_at_1,
            resolved,
            band,
            _tokens(row),
            _cost(row),
            _time(row["mean_wall_time_seconds_per_scored_attempt"]),
            row["date"] or "not published",
            _cell(row["pipeline_version"]) if row["pipeline_version"] else "not published",
        ]
        lines.append(f"| {' | '.join(cells)} |")
    if any(row.get("early_stopped_tasks") for row in rows):
        lines.append("")
        lines.append("Early-stopped round(s) above: tasks stopped at the floor guard "
                     "point (docs/METHODOLOGY.md section 5), so pass@1 is truncated "
                     "and biased and is not comparable to a full round's; the "
                     "discriminating-band and resolved counts are conservative "
                     "lower bounds; token totals, mean cost and wall time per "
                     "scored attempt reweight tasks and are not directly "
                     "comparable either.")
    return "\n".join(lines)


def table(data: object) -> str:
    return render(load(data))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="orl leaderboard",
        description="Render the aggregate leaderboard table (docs/LEADERBOARD.md) "
                    "from aggregate JSON. Unknown/per-task fields are rejected.")
    parser.add_argument("input", help="aggregate JSON file with a \"rows\" list")
    args = parser.parse_args(argv)
    try:
        data = json.loads(Path(args.input).read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        sys.exit(f"orl leaderboard: cannot read {args.input}: {error}")
    try:
        print(table(data))
    except Invalid as error:
        sys.exit(f"orl leaderboard: {error}")


if __name__ == "__main__":
    main()
