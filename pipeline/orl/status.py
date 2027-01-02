"""A read-only status panel over the saved evidence, on a private port.

Harbor's own viewer (`harbor view`) browses raw trial files,
trajectories and verifier output, and carries write endpoints (new
run, summarize, delete). That is the wrong surface to leave running
on a bench holding private tasks. This panel serves aggregates only:
per task, the validation gates, attacks blocked, calibration passes,
timing and recorded cost — never an instruction, solution, verifier,
trajectory or trial file. Task names are anonymized unless --named
is given explicitly for local use.

`orl status --serve --host <private-ip> --port N` binds only to
loopback, RFC1918 or tailnet CGNAT (100.64.0.0/10) addresses: the
private network (e.g. Tailscale) is the access boundary, there is no
authentication of its own, and a wildcard/public bind is refused.
`orl status --html FILE` writes the same page as a static file.
Evidence is re-read per request, so the panel tracks a validation
round in progress while costing one directory scan per page load.
"""

import argparse
import html
import ipaddress
import json
import re
import shutil
import statistics
import string
import subprocess
import threading
import time
import tomllib
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from orl import calibrate, evidence
from orl import phase as phase_marker
from orl.calibrate import is_prepaid
from orl.evidence import Run

GATES = ("nop", "oracle", "alternative")

# Harbor names trial containers <task>__<rand>__<phase>__trial-main-1,
# where phase is the task's environment/ (agent) or tests/ (verifier)
# image. The egress sidecar (...__trial-harbor-...-sidecar-1) is not a
# trial and never matches. This is the generic live source: it works
# wherever the panel runs on the same machine as the trials, with no
# orl-specific state. Variant (nop/oracle/attack/...) is not in the
# container name; on an orl bench the detached job units encode it
# (<task>-<variant>-<timestamp>.service), so those enrich the live
# view when present and are simply absent elsewhere.
_CONTAINER = re.compile(
    r"^(?P<task>.+)__[a-z0-9]{5,}__"
    r"(?P<phase>verifier|environment|env|agent)__trial-main(?:-\d+)?$")
_LIVE_CACHE: dict = {"at": 0.0, "value": None}
_LIVE_LOCK = threading.Lock()
LIVE_CACHE_SECONDS = 5.0


def parse_docker_ps(text: str, now: datetime | None = None) -> list[dict]:
    """Trial containers from `docker ps --format '{{json .}}'` lines."""
    now = now or datetime.now(UTC)
    found = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        match = _CONTAINER.match(str(row.get("Names", "")).lstrip("/"))
        if not match:
            continue
        seconds = None
        created = str(row.get("CreatedAt", ""))
        for fmt in ("%Y-%m-%d %H:%M:%S %z %Z", "%Y-%m-%d %H:%M:%S %z"):
            try:
                seconds = max(0.0, (now - datetime.strptime(created, fmt)).total_seconds())
                break
            except ValueError:
                continue
        found.append({
            "task": match["task"],
            "phase": "verifier" if match["phase"] == "verifier" else "agent",
            "seconds": round(seconds) if seconds is not None else None,
        })
    return found


def _variant_label(rest: str) -> str | None:
    """Variant from an orl bench job name tail, or None if unrecognized."""
    rest = re.sub(r"-\d{14,}$", "", rest)  # job creation timestamp
    if rest in ("nop", "oracle", "alternative"):
        return rest
    if rest.startswith("cheat-"):
        return "attack " + rest.removeprefix("cheat-").replace("-", " ")
    if rest.startswith("calibrate"):
        return "calibration"
    return None


def parse_job_units(text: str, known_tasks) -> list[dict]:
    """Running orl bench jobs: [{task, variant, seconds}] from unit names.

    Only units whose name starts with a task already in the evidence
    are believed — anything else on the machine is not ours to show.
    """
    jobs = []
    for line in text.splitlines():
        unit = line.split()[0] if line.split() else ""
        if not unit.endswith(".service"):
            continue
        name = unit.removesuffix(".service")
        for task in sorted(known_tasks, key=len, reverse=True):
            if not name.startswith(task + "-"):
                continue
            variant = _variant_label(name[len(task) + 1:])
            if variant is None:
                break
            stamp = re.search(r"-(\d{14,})$", name)
            seconds = None
            if stamp:
                try:
                    started = datetime.strptime(stamp.group(1)[:14], "%Y%m%d%H%M%S")
                    seconds = max(0, int(time.time() - started.replace(
                        tzinfo=UTC).timestamp()))
                except ValueError:
                    pass
            jobs.append({"task": task, "variant": variant, "seconds": seconds})
            break
    return jobs


def _run(argv: list[str], timeout: float) -> str | None:
    try:
        done = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def probe_live(known_tasks=()) -> dict:
    """What is executing on this machine right now, cached a few seconds.

    Never raises: no Docker, a slow daemon or a missing systemctl all
    degrade to an honest unavailable/empty live block.
    """
    with _LIVE_LOCK:
        if (_LIVE_CACHE["value"] is not None
                and time.monotonic() - _LIVE_CACHE["at"] < LIVE_CACHE_SECONDS):
            return _LIVE_CACHE["value"]
    if not shutil.which("docker"):
        live = {"available": False, "containers": [], "jobs": []}
    else:
        text = _run(["docker", "ps", "--format", "{{json .}}"], timeout=5.0)
        if text is None:
            live = {"available": False, "containers": [], "jobs": []}
        else:
            units = _run(["systemctl", "--user", "list-units",
                          "--state=running", "--no-legend", "--plain"],
                         timeout=2.0) or ""
            live = {"available": True,
                    "containers": parse_docker_ps(text),
                    "jobs": parse_job_units(units, known_tasks)}
    with _LIVE_LOCK:
        _LIVE_CACHE.update(at=time.monotonic(), value=live)
    return live


VARIANT_LABELS = {
    "nop": "do-nothing baseline — must fail",
    "oracle": "correct solution — must pass",
    "alternative": "another valid solution — must pass",
    "calibration": "calibration attempt by an agent",
}


def variant_label(variant: str | None) -> str:
    """Plain language for an internal variant name; attack specifics
    stay as the small technical detail next to it."""
    if not variant:
        return ""
    if variant.startswith("attack "):
        return "anti-cheat attack — the verifier must reject it"
    return VARIANT_LABELS.get(variant, variant)


def _problem_phrase(title: str | None, description: str | None) -> str | None:
    """The task's problem in a few words, from local title/description.

    The instruction title already names the symptom; a description is
    cut to its first sentence. Long phrases are trimmed at a word
    boundary so the live row stays one readable line.
    """
    phrase = (title or "").strip()
    if not phrase and description:
        phrase = re.split(r"(?<=[.!?])\s", description.strip())[0]
    phrase = phrase.rstrip(".")
    if len(phrase) > 90:
        phrase = phrase[:90].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return phrase or None


def live_intent(variant: str | None, problem: str | None,
                variants_in_flight: list | None = None,
                phase: str | None = None) -> str:
    """What is being attempted right now, in plain language.

    The first screen must say what the trial is trying to do about
    the task's problem — not just a title, a variant name and a
    phase. `problem` is None when nothing local may be shown
    (anonymized, or no title/description), and the sentence stays
    generic rather than inventing one.
    """
    on = f" on “{problem}”" if problem else " on this task"
    if variant == "calibration":
        return (f"Agent trying to fix: “{problem}”" if problem
                else "Agent trying to fix this task's problem")
    if variant and variant.startswith("attack "):
        return (f"Cheat attempt{on}: trying to fool the verifier "
                "— it must be rejected")
    if variant == "oracle":
        return f"Correct fix being checked{on} — it must pass"
    if variant == "nop":
        return f"Do-nothing being checked{on} — it must fail"
    if variant == "alternative":
        return (f"A different legitimate fix being checked{on} "
                "— it must pass")
    if variants_in_flight:
        return (f"{len(variants_in_flight)} checks running at once{on} "
                "— the containers cannot be told apart")
    # Variant unknown (no job unit to enrich): the container phase
    # still says who is acting, so say that instead of going generic.
    if phase == "agent":
        return (f"Agent trying to fix: “{problem}”" if problem
                else "Agent trying to fix this task's problem")
    if phase == "verifier":
        return f"A fix is being checked{on}"
    if phase == "building/queued":
        return f"A trial is being prepared{on}"
    return f"A trial is running{on}"


def _described(descriptions: dict | None, task: str) -> dict:
    """Owner-declared title/description for a task, or empty.

    Descriptions are never derived from private instructions: the
    default panel shows none. An owner may pass --descriptions with
    a local JSON file (task -> "one-liner" or {"title", "description"})
    declaring what is safe to show; that file lives outside the repo.
    """
    entry = (descriptions or {}).get(task)
    if isinstance(entry, str):
        return {"title": None, "description": entry}
    if isinstance(entry, dict):
        return {"title": entry.get("title"),
                "description": entry.get("description")}
    return {"title": None, "description": None}


def _live_summary(live: dict | None, labels: dict, anonymize: bool,
                  descriptions: dict | None = None,
                  details: dict | None = None) -> dict:
    """Anonymized live block for the page/JSON, same labels as the cards."""
    if not live or not live.get("available"):
        return {"available": False, "running": []}
    extra: dict[str, str] = {}

    def label(task: str) -> str:
        if not anonymize:
            return task
        if task not in labels and task not in extra:
            extra[task] = _label(len(labels) + len(extra))
        return labels.get(task) or extra[task]

    variants: dict[str, list[str]] = {}
    for job in live.get("jobs", []):
        variants.setdefault(job["task"], []).append(job["variant"])
    running = []
    containers_per_task: dict[str, int] = {}
    for container in live.get("containers", []):
        containers_per_task[container["task"]] = \
            containers_per_task.get(container["task"], 0) + 1
        in_flight = variants.get(container["task"], [])
        running.append({
            "_real_task": container["task"],
            "task": label(container["task"]),
            **_described(descriptions, container["task"]),
            "phase": container["phase"],
            "seconds": container.get("seconds"),
            # One job for the task names the variant; several jobs mean
            # the containers cannot be told apart, so say so honestly.
            "variant": in_flight[0] if len(in_flight) == 1 else None,
            "variants_in_flight": in_flight if len(in_flight) > 1 else [],
        })
    # A running job whose task has no container yet is building or
    # queued (image build or bench lock). With some containers up, an excess job cannot be told
    # from the ones already running, so it is not invented as starting.
    for job in live.get("jobs", []):
        if not containers_per_task.get(job["task"]):
            running.append({"_real_task": job["task"],
                            "task": label(job["task"]),
                            **_described(descriptions, job["task"]),
                            "phase": "building/queued",
                            "seconds": job.get("seconds"),
                            "variant": job["variant"],
                            "variants_in_flight": []})
    for entry in running:
        detail = (details or {}).get(entry.pop("_real_task", "")) or {}
        if detail.get("title") and not entry.get("title"):
            entry["title"] = detail["title"]
        entry["detail"] = detail or None
        if anonymize:
            # The live row must not leak the title or the problem;
            # owner-declared card descriptions stay a card concern.
            entry["title"] = None
            entry["description"] = None
            entry["detail"] = None
        entry["variant_label"] = variant_label(entry["variant"]) or (
            "anti-cheat attacks — the verifier must reject them"
            if entry["variants_in_flight"] else "")
        entry["intent"] = live_intent(
            entry["variant"],
            None if anonymize else _problem_phrase(
                entry.get("title"), entry.get("description")),
            entry["variants_in_flight"], phase=entry["phase"])
    running.sort(key=lambda entry: (entry["task"], entry["phase"]))
    return {"available": True, "running": running}


def _label(index: int) -> str:
    """Task A..Z, AA.. — stable within one rendering, names nothing."""
    label = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        label = string.ascii_uppercase[rest] + label
    return f"Task {label}"


# One canonical display name per calibration row: agent + model +
# surface, so rows that differ only by surface never read as
# duplicates. Evidence records the raw harness and provider/model
# (pi + anthropic/claude-sonnet-5-6); the panel normalizes for
# display only and never rewrites a record. Route and billing are
# expanded detail, not part of the name.
ROW_LABELS = {
    "claude-code+claude-sonnet-5-6": "Claude Code + Sonnet",
    "pi+deepseek-v4.1-flash": "Pi + DeepSeek",
    "pi+claude-sonnet-5-6": "Pi + Sonnet · clean surface",
    "pi+claude-sonnet-5-6+custom-surface": "Pi + Sonnet · custom surface",
    "pi+claude-sonnet-5-6+pruned-custom-surface":
        "Pi + Sonnet · pruned surface",
}
MODEL_LABELS = {"claude-sonnet-5-6": "Sonnet",
                "deepseek-v4.1-flash": "DeepSeek"}
AGENT_LABELS = {"claude-code": "Claude Code", "pi": "Pi"}
SURFACE_LABELS = {"custom-surface": "custom surface",
                  "pruned-custom-surface": "pruned surface"}


def _model_label(model: str | None) -> str:
    base = model or ""
    for provider in ("anthropic/", "radius/"):
        base = base.removeprefix(provider)
    return MODEL_LABELS.get(base, base)


def row_identity(run: Run) -> dict:
    """Which calibration row a recorded run belongs to, for display.

    Matched against every configured pair (clean and surface rows
    alike) by the recorded agent, model and surface label in the
    command. A run no configured row matches is shown as recorded,
    with the attribution limit said out loud: without a surface in
    the record, clean-vs-custom could only be told by round window,
    and the panel does not guess that.
    """
    pair = next((a for a in calibrate.ALL_AGENTS if a.matches(run)), None)
    if pair is not None:
        billing = ("flat subscription (nominal cost)"
                   if pair.billing == "subscription"
                   else "prepaid per attempt")
        detail = (f"{AGENT_LABELS.get(pair.name, pair.name)} "
                  f"{pair.version} · {pair.model} · reasoning "
                  f"{pair.reasoning_effort} · {', '.join(pair.hosts)} · "
                  f"{billing}")
        if pair.surface:
            attribution = ("identified from the recorded agent, model "
                           "and surface label in the command")
        elif pair.key == "pi+claude-sonnet-5-6":
            attribution = ("identified from the recorded agent and "
                           "model; clean-surface attempts record no "
                           "surface label, custom/pruned attempts "
                           "record theirs")
        else:
            attribution = "identified from the recorded agent and model"
        return {"label": ROW_LABELS.get(
                    pair.key,
                    f"{AGENT_LABELS.get(pair.name, pair.name)} + "
                    f"{_model_label(pair.model)}"),
                "detail": detail, "attribution": attribution}
    surface = calibrate._commanded_surface(run)
    label = AGENT_LABELS.get(run.agent, run.agent)
    if run.model:
        label += f" + {_model_label(run.model)}"
    if surface:
        label += f" · {SURFACE_LABELS.get(surface, surface)}"
    return {"label": label,
            "detail": f"recorded as {run.agent}"
                      + (f" + {run.model}" if run.model else ""),
            "attribution": ("no configured row matches this record; "
                            "shown as recorded — its surface is not "
                            "in the record, so clean-vs-custom could "
                            "only be told by round window")}


def _seconds(run: Run) -> float | None:
    start, end = evidence._instant(run.started_at), evidence._instant(run.finished_at)
    if start is None or end is None or end < start:
        return None
    return (end - start).total_seconds()


def _gate(runs: list[Run], name: str, expected: float) -> dict:
    seen = [r for r in runs if r.phase == f"validate-{name}" and not r.failure]
    return {"runs": len(seen),
            "ok": bool(seen) and all(r.reward == expected for r in seen)}


def _fmt_tokens(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{value / 1_000:.0f}k"
    return str(value)


def token_totals(runs: list[Run]) -> dict:
    """Token spend, the primary measure (#128).

    Total = input + output; input includes the cached share, so
    uncached = (input - cache) + output — output is never cached.
    Runs recorded before token capture carry no counts: they are
    counted as unrecorded and named as such, never estimated.
    """
    recorded = [r for r in runs if r.input_tokens is not None
                or r.output_tokens is not None]
    input_tokens = sum(r.input_tokens or 0 for r in recorded)
    cache_tokens = sum(r.cache_tokens or 0 for r in recorded)
    output_tokens = sum(r.output_tokens or 0 for r in recorded)
    total = input_tokens + output_tokens
    uncached = max(input_tokens - cache_tokens, 0) + output_tokens
    if not recorded:
        label = "tokens not recorded"
    else:
        label = (f"{_fmt_tokens(total)} tokens "
                 f"({_fmt_tokens(uncached)} uncached)")
        missing = len(runs) - len(recorded)
        if missing:
            label += (f" · tokens not recorded for {missing} "
                      f"attempt{'s' if missing != 1 else ''}")
    return {"input": input_tokens, "cache": cache_tokens,
            "output": output_tokens, "total": total,
            "uncached": uncached, "recorded": len(recorded),
            "attempts": len(runs), "label": label}


def _task(name: str, runs: list[Run]) -> dict:
    attacks = sorted({r.phase.removeprefix("validate-cheat-") for r in runs
                      if r.phase.startswith("validate-cheat-")})
    blocked = sum(1 for attack in attacks
                  if any(r.phase == f"validate-cheat-{attack}" and not r.failure
                         and r.reward == 0.0 for r in runs)
                  and not any(r.phase == f"validate-cheat-{attack}" and r.reward
                              for r in runs))
    calibration: dict[str, dict] = {}
    calibration_runs: dict[str, list[Run]] = {}
    for run in runs:
        if run.phase != "calibrate" or run.failure:
            continue
        identity = row_identity(run)
        entry = calibration.setdefault(
            identity["label"],
            {"passed": 0, "scored": 0, "detail": identity["detail"],
             "attribution": identity["attribution"]})
        entry["scored"] += 1
        entry["passed"] += run.reward == 1.0
        calibration_runs.setdefault(identity["label"], []).append(run)
    for label, entry in calibration.items():
        entry["tokens"] = token_totals(calibration_runs[label])
    scored = sum(e["scored"] for e in calibration.values())
    passed = sum(e["passed"] for e in calibration.values())
    band = ("not run" if not scored else
            "too easy" if passed == scored else
            "too hard" if passed == 0 else "in band")
    durations = [s for r in runs if (s := _seconds(r)) is not None]
    gates = {"nop": _gate(runs, "nop", 0.0),
             "oracle": _gate(runs, "oracle", 1.0),
             "alternative": _gate(runs, "alternative", 1.0)}
    return {
        "task": name,
        "runs": len(runs),
        "gates": gates,
        # Proven fair means cheats were actually tried and caught,
        # not merely untested.
        "fair": (all(g["ok"] for g in gates.values())
                 and len(attacks) > 0 and blocked == len(attacks)),
        "attacks_blocked": blocked,
        "attacks_tried": len(attacks),
        "attempts_failed_infra": sum(
            1 for r in runs if r.phase in ("calibrate", "pilot")
            and r.failure),
        "calibration": calibration,
        "band": band,
        "median_trial_seconds": round(statistics.median(durations), 1) if durations else None,
        "cost_usd": round(sum(r.cost_usd or 0.0 for r in runs), 4),
        "last_run_at": max((r.finished_at for r in runs), default=None),
    }


def summarize(runs: list[Run], anonymize: bool = True,
              live: dict | None = None,
              descriptions: dict | None = None,
              details: dict | None = None,
              declared_phase: dict | None = None) -> dict:
    """Aggregates only; anonymized labels unless names are asked for."""
    by_task: dict[str, list[Run]] = {}
    for run in runs:
        by_task.setdefault(run.task, []).append(run)
    tasks = []
    for i, name in enumerate(sorted(by_task)):
        detail = None if anonymize else (details or {}).get(name)
        described = _described(descriptions, name)
        if not described.get("title") and detail and detail.get("title"):
            # The card face names the problem in human words; the
            # slug stays the technical identifier underneath.
            described["title"] = detail["title"]
        tasks.append({**_task(_label(i) if anonymize else name,
                               by_task[name]),
                      **described, "detail": detail})
    starts = [t for r in runs if (t := evidence._instant(r.started_at))]
    ends = [t for r in runs if (t := evidence._instant(r.finished_at))]
    span_hours = ((max(ends) - min(starts)).total_seconds() / 3600
                  if starts and ends and max(ends) > min(starts) else None)
    labels = {name: (_label(i) if anonymize else name)
              for i, name in enumerate(sorted(by_task))}
    recent = sorted(runs, key=lambda r: r.finished_at, reverse=True)[:30]
    last = max(ends) if ends else None
    age_minutes = ((datetime.now(UTC) - last).total_seconds() / 60
                   if last else None)
    live_block = _live_summary(live, labels, anonymize, descriptions,
                               None if anonymize else details)
    # Declared orchestration phase (orl phase): preparation off-bench
    # leaves no container and no evidence, so without this the panel
    # reads idle while work moves. Anonymized mode hides the label —
    # it is owner wording and may name private work. An expired
    # marker never fakes work: state falls back to derived, and the
    # expiry is said out loud.
    phase_block = None
    if declared_phase:
        phase_block = {
            **declared_phase,
            "label": ("work in progress (declared phase hidden)"
                      if anonymize else declared_phase["label"]),
        }
    if live_block["running"]:
        count = len(live_block["running"])
        state = (f"running now — {count} attempt"
                 f"{'s' if count != 1 else ''} in progress")
        if phase_block and not phase_block["expired"]:
            state += (f" · {phase_block['label']} — "
                      f"for {_elapsed(phase_block['seconds'])}")
        elif phase_block and phase_block["expired"]:
            state += (" · last declared phase expired "
                      f"{_elapsed(phase_block['expired_seconds_ago'])} ago")
    elif phase_block and not phase_block["expired"]:
        state = (f"{phase_block['label']} — "
                 f"for {_elapsed(phase_block['seconds'])}")
    else:
        state = ("no evidence yet" if last is None else
                 "recent activity" if age_minutes is not None and age_minutes <= 20
                 else "idle — no run finished in the last 20 minutes")
        if phase_block and phase_block["expired"]:
            state += (" · last declared phase expired "
                      f"{_elapsed(phase_block['expired_seconds_ago'])} ago")
    gated = sum(1 for t in tasks if t["fair"])
    in_band = sum(1 for t in tasks if t["band"] == "in band")
    calibrated = sum(1 for t in tasks if t["band"] != "not run")
    if not tasks:
        verdict = ("Nothing measured yet: no agent has been asked "
                   "to fix anything.")
    elif calibrated == 0:
        tried = ""
        if any(e["variant"] == "calibration"
               for e in live_block["running"]):
            tried = " An agent attempt is under way right now."
        elif any(t["attempts_failed_infra"] for t in tasks):
            tried = (" Agent attempts so far ended in infrastructure "
                     "failure and were not scored.")
        verdict = (f"{gated}/{len(tasks)} tasks are proven fair tests: "
                   "leaving the problem broken fails, the real fix "
                   "passes, and cheats are caught."
                   + (tried or " No agent has tried to fix them yet.")
                   + " Whether agents can fix them is still unproven.")
    else:
        verdict = (f"{gated}/{len(tasks)} tasks are proven fair tests; "
                   f"agents sometimes fix {in_band}/{calibrated} of the "
                   "measured ones and sometimes don't — the useful "
                   "middle that tells agents apart. Small samples are "
                   "a signal, not a ranking.")
    # Cost labeling: the total is historical, across all recorded
    # evidence — not the current round. Split it the way the spend
    # guard does (calibrate.is_prepaid): the prepaid pair's cost is
    # charged per run (Pi + DeepSeek through Radius); both Sonnet
    # pairs report a nominal cost paid by subscription. Decided by
    # pair, not harness: the two Pi pairs bill differently.
    # "Recent" is the last 24h of evidence.
    costed = [r for r in runs if r.cost_usd]
    day_ago = datetime.now(UTC).timestamp() - 24 * 3600
    cost = {
        "total_usd": round(sum(r.cost_usd or 0.0 for r in costed), 4),
        "prepaid_usd": round(sum(r.cost_usd or 0.0 for r in costed
                                 if is_prepaid(r)), 4),
        "nominal_usd": round(sum(r.cost_usd or 0.0 for r in costed
                                 if not is_prepaid(r)), 4),
        "since": min((r.started_at[:10] for r in costed), default=None),
        "last_24h_usd": round(sum(
            r.cost_usd or 0.0 for r in costed
            if (t := evidence._instant(r.started_at)) and t.timestamp() >= day_ago), 4),
    }
    # The row legend: every calibration row present in the evidence,
    # named once with its route/billing detail and how attempts are
    # attributed to it, so no card line has to be guessed at.
    rows: dict[str, dict] = {}
    for task in tasks:
        for label, entry in task["calibration"].items():
            rows.setdefault(label, {"label": label,
                                    "detail": entry["detail"],
                                    "attribution": entry["attribution"]})
    # Row spend counts every agent attempt recorded for the row —
    # scored, pilot and infrastructure failures alike; the tokens
    # were spent either way.
    row_runs: dict[str, list[Run]] = {}
    for run in runs:
        if run.phase in ("calibrate", "pilot"):
            row_runs.setdefault(row_identity(run)["label"], []).append(run)
    for label, spent in row_runs.items():
        if label in rows:
            rows[label]["tokens"] = token_totals(spent)
    for label, row in rows.items():
        entries = [t["calibration"][label] for t in tasks
                   if label in t["calibration"]]
        row["passed"] = sum(e["passed"] for e in entries)
        row["scored"] = sum(e["scored"] for e in entries)
        row["resolved"] = sum(1 for e in entries if e["passed"] > 0)
        row["tasks"] = len(entries)
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "tokens": token_totals(
            [r for r in runs if r.phase in ("calibrate", "pilot")]),
        "cost": cost,
        "state": state,
        "verdict": verdict,
        "live": live_block,
        "phase": phase_block,
        "rows": [rows[label] for label in sorted(rows)],
        "recent_runs": [{
            "task": labels[r.task], "phase": r.phase,
            "phase_label": phase_label(r.phase),
            "agent": (row_identity(r)["label"]
                      if r.phase in ("calibrate", "pilot") else r.agent),
            "reward": r.reward, "failure": bool(r.failure),
            "tokens": token_totals([r]),
            "seconds": (round(_seconds(r), 1) if _seconds(r) is not None else None),
            "finished_at": r.finished_at,
        } for r in recent],
        "anonymized": anonymize,
        "tasks": tasks,
        "totals": {
            "tasks": len(tasks),
            "runs": len(runs),
            "gated": gated,
            "in_band": sum(1 for t in tasks if t["band"] == "in band"),
            "cost_usd": round(sum(t["cost_usd"] for t in tasks), 4),
            "tokens": token_totals(
                [r for r in runs if r.phase in ("calibrate", "pilot")]),
            "runs_per_hour_over_span": (round(len(runs) / span_hours, 1)
                                        if span_hours else None),
        },
        "phase_median_seconds": {k: round(v, 1)
                                 for k, v in evidence.gap_medians(runs).items()},
    }


def phase_label(phase: str) -> str:
    """What a recorded run was trying, not its internal phase name."""
    if phase == "calibrate":
        return "agent trying to fix it"
    if phase == "pilot":
        return "pilot attempt — agent trying to fix it (not scored)"
    if phase == "validate-nop":
        return "leaving it broken — must fail"
    if phase == "validate-oracle":
        return "the real fix — must pass"
    if phase == "validate-alternative":
        return "another honest fix — must pass"
    if phase.startswith("validate-cheat-"):
        return "cheat attempt — must be caught"
    return phase.replace("-", " ")


def _mark(gate: dict) -> str:
    if not gate["runs"]:
        return '<span class="gate pending" title="not run yet">—</span>'
    state = "ok" if gate["ok"] else "bad"
    symbol = "✓" if gate["ok"] else "✗"
    return f'<span class="gate {state}">{symbol}<small>×{gate["runs"]}</small></span>'


def _bar(label: str, value: float, maximum: float, suffix: str) -> str:
    width = 0 if maximum <= 0 else max(2.0, 100.0 * value / maximum)
    return (f'<div class="bar-row"><span>{html.escape(label)}</span>'
            f'<div class="bar"><i style="width:{width:.1f}%"></i></div>'
            f'<b>{value:g}{suffix}</b></div>')


def _elapsed(seconds) -> str:
    if seconds is None:
        return ""
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def _cost_note(cost: dict, tokens: dict | None = None) -> str:
    """Tokens first — the real spend. Dollars are detail: prepaid is
    charged per attempt, nominal is a subscription estimate, and
    neither should dominate the reading (#128)."""
    tokens = tokens or {}
    spend = (f"Spend: {tokens['label']} across all recorded agent "
             "attempts (total = input + output; uncached = input not "
             "served from cache, plus output). "
             if tokens.get("recorded") else
             "Spend: tokens not recorded in the evidence yet. ")
    if not cost.get("total_usd"):
        return spend + "No dollar cost recorded yet."
    return (spend
            + f"In dollars, for detail: US$ {cost['prepaid_usd']:.2f} "
            "prepaid charged (real per-attempt billing), "
            f"US$ {cost['nominal_usd']:.2f} nominal (subscription-paid "
            "estimate, not charged per attempt)"
            f"{' since ' + cost['since'] if cost.get('since') else ''}; "
            f"US$ {cost['last_24h_usd']:.2f} in the last 24h. "
            "Historical total, not the current round.")


PHASE_LABELS = {"verifier": "being graded", "agent": "agent working",
                "building/queued": "building / queued"}
BAND_LABELS = {"in band": "sometimes fixed — tells agents apart",
               "too easy": "always fixed — too easy to tell apart",
               "too hard": "never fixed — too hard, or misleading?",
               "not run": "no agent has tried yet"}
SEGMENT_LABELS = {
    "environment_setup": "starting the environment",
    "agent_setup": "preparing the agent",
    "agent_execution": "agent trying to fix it",
    "collect_and_stop": "handing over to grading",
    "verifier_env_start": "starting the grader",
    "grade_setup": "preparing the tests",
    "agent_to_first_runner": "agent done → first test",
    "verifier": "checking the fix (total)",
}


def _origin_html(origin: dict | None) -> str:
    """'Mined from a real fix: …' — provenance for the human reader."""
    if not origin:
        return ""
    label = origin.get("subject") or f"commit {origin['short']}"
    if origin.get("commit_url"):
        label = (f'<a href="{html.escape(origin["commit_url"], quote=True)}" '
                 f'target="_blank" rel="noopener noreferrer">'
                 f'{html.escape(label)}</a>')
    else:
        label = html.escape(label)
    facts = [origin["short"]] if origin.get("subject") else []
    if origin.get("date"):
        facts.append(origin["date"][:10])
    text = f"<p><b>Mined from a real fix:</b> {label}"
    if facts:
        text += f" ({html.escape(', '.join(facts))})"
    if origin.get("pull_request"):
        pr = f"PR #{origin['pull_request']}"
        if origin.get("pull_request_url"):
            pr = (f'<a href="{html.escape(origin["pull_request_url"], quote=True)}" '
                  f'target="_blank" rel="noopener noreferrer">{pr}</a>')
        text += f" · {pr}"
    text += " — the agent starts from the commit before it"
    if origin.get("parent_short"):
        text += f" (<code>{html.escape(origin['parent_short'])}</code>)"
    return text + " and must rediscover the fix.</p>"


def _origin_line_html(origin: dict | None) -> str:
    """Discreet visible provenance line for the card face.

    The panel serves local evidence to the owner's screen, not the
    evaluated model, so the original commit does not hide behind
    expand: short hash, date and PR in one quiet line, linked when
    the host route is known. --anonymize drops detail entirely, so
    this never renders there.
    """
    if not origin:
        return ""
    short = html.escape(origin["short"])
    if origin.get("commit_url"):
        short = (f'<a href="{html.escape(origin["commit_url"], quote=True)}" '
                 f'target="_blank" rel="noopener noreferrer">{short}</a>')
    parts = [f"mined from {short}"]
    if origin.get("date"):
        parts.append(html.escape(origin["date"][:10]))
    if origin.get("pull_request"):
        pr = f"PR #{origin['pull_request']}"
        if origin.get("pull_request_url"):
            pr = (f'<a href="{html.escape(origin["pull_request_url"], quote=True)}" '
                  f'target="_blank" rel="noopener noreferrer">{pr}</a>')
        parts.append(pr)
    subject = origin.get("subject")
    title = f' title="{html.escape(subject, quote=True)}"' if subject else ""
    return f'<p class="origin"{title}>' + " · ".join(parts) + "</p>"


def _detail_html(detail: dict | None, variant: str | None = None,
                 key: str | None = None) -> str:
    """Expandable real detail, local data only; empty without --tasks."""
    if not detail:
        return ""
    parts = [part for part in [_origin_html(detail.get("origin"))] if part]
    for name, text in (detail.get("sections") or {}).items():
        parts.append(f"<p><b>{html.escape(name)}.</b> {html.escape(text)}</p>")
    meta = []
    if detail.get("difficulty"):
        meta.append(f"difficulty: {detail['difficulty']}")
    if detail.get("pull_request") and not detail.get("origin"):
        meta.append(f"from upstream PR #{detail['pull_request']}")
    if meta:
        parts.append(f'<p class="muted">{html.escape(" · ".join(meta))}</p>')
    attacks = detail.get("attacks") or []
    current = [a for a in attacks
               if variant and variant == "attack " + a["name"].replace("-", " ")]
    for attack in current:
        parts.append(f"<p><b>How this attack tries to cheat:</b> "
                     f"{html.escape(attack['tries'] or attack['name'])} "
                     "The verifier must reject it — a pass here would "
                     "mean the grading can be fooled.</p>")
    if detail.get("suites"):
        items = "".join(
            f"<li><code>{html.escape(suite['file'])}</code><ul>"
            + "".join(f"<li>{html.escape(test)}</li>"
                      for test in suite["tests"]) + "</ul></li>"
            for suite in detail["suites"])
        parts.append(f"<p><b>What the verifier checks</b> (hidden tests):"
                     f"</p><ul>{items}</ul>")
    if attacks and not variant:
        items = "".join(
            f"<li><code>{html.escape(a['name'])}</code> — "
            f"{html.escape(a['tries'])}</li>" for a in attacks)
        parts.append(f"<p><b>Anti-cheat attacks it must reject:</b></p>"
                     f"<ul>{items}</ul>")
    if not parts:
        return ""
    # data-key is the panel's stable identity across refreshes: the
    # page re-renders sections in place and restores open panels by
    # key, so a refresh can never close what the user opened.
    attr = f' data-key="{html.escape(key, quote=True)}"' if key else ""
    return (f'<details class="task-detail"{attr}><summary>The problem '
            'the agent must fix, and how the fix is graded</summary>'
            + "".join(parts) + "</details>")


def _phase_row(phase: dict | None) -> str:
    if not phase:
        return ""
    if phase["expired"]:
        return ('<p class="muted">last declared phase expired '
                f'{_elapsed(phase["expired_seconds_ago"])} ago — '
                'nothing declared since</p>')
    return (f'<div class="live-row"><i class="pulse"></i><div>'
            f'<b>{html.escape(phase["label"])}</b>'
            '<div class="muted">declared by orchestration — work '
            'happening off this machine leaves no trial to show</div></div>'
            '<span class="pill">preparing</span>'
            f'<span class="live-age">{_elapsed(phase["seconds"])}</span></div>')


def _live_rows(live: dict, phase: dict | None = None) -> str:
    phase_row = _phase_row(phase)
    if not live.get("available"):
        return (phase_row + '<p class="muted">live view unavailable here '
                '— no Docker on this machine, so only saved evidence '
                'is shown</p>')
    if not live["running"]:
        return phase_row or '<p class="muted">nothing running right now</p>'
    rows = []
    for entry in live["running"]:
        technical = entry["variant"] or " · ".join(entry["variants_in_flight"])
        # Intent first: what is being attempted about the problem.
        # Title/task/variant are the subordinate technical line; the
        # phase pill stays, smaller than the intention it serves.
        context = " · ".join(part for part in (
            entry.get("title") or entry["task"],
            entry["task"] if entry.get("title") else "",
            technical) if part)
        rows.append(
            f'<div class="live-row"><i class="pulse"></i><div>'
            f'<b>{html.escape(entry.get("intent") or entry["task"])}</b>'
            f'<div class="muted">{html.escape(context)}</div>'
            f'{_detail_html(entry.get("detail"), entry["variant"], key="live:" + entry["task"] + ":" + (entry["variant"] or ""))}</div>'
            f'<span class="pill">{html.escape(PHASE_LABELS.get(entry["phase"], entry["phase"]))}</span>'
            f'<span class="live-age">{_elapsed(entry["seconds"])}</span></div>')
    return "".join(rows) + phase_row


def _rows_html(rows: list[dict]) -> str:
    """Which row is which, spelled out once: name, route, billing,
    and how a recorded attempt is attributed to the row."""
    if not rows:
        return ""
    items = "".join(
        f"<li><b>{html.escape(row['label'])}</b> — "
        f"resolved {row.get('resolved', 0)}/{row.get('tasks', 0)} tasks, "
        f"{row.get('passed', 0)}/{row.get('scored', 0)} passes · "
        f"{html.escape((row.get('tokens') or {}).get('label', 'tokens not recorded'))}"
        f" across {(row.get('tokens') or {}).get('attempts', 0)} attempts; "
        f"{html.escape(row['detail'])}; "
        f"{html.escape(row['attribution'])}.</li>"
        for row in rows)
    return f"<h2>Which row is which</h2><ul>{items}</ul>"


def render_html(summary: dict) -> str:
    totals = summary["totals"]
    tasks = summary["tasks"]
    bands = {band: sum(1 for t in tasks if t["band"] == band)
             for band in ("in band", "too easy", "too hard", "not run")}
    cards = []
    for task in tasks:
        calibration = "".join(
            f'<div class="cal"><span title="{html.escape(e["detail"] + " — " + e["attribution"], quote=True)}">'
            f'{html.escape(agent)}</span>'
            + "".join(f'<i class="dot {"pass" if i < e["passed"] else "fail"}"></i>'
                      for i in range(e["scored"]))
            + f'<b>{e["passed"]}/{e["scored"]}</b>'
            + f'<span class="muted">{html.escape((e.get("tokens") or {}).get("label", ""))}</span></div>'
            for agent, e in sorted(task["calibration"].items()))
        if not calibration:
            calibration = ('<div class="cal muted">agent attempts so far '
                           'ended in infrastructure failure — not scored</div>'
                           if task["attempts_failed_infra"] else
                           '<div class="cal muted">no agent has tried to '
                           'fix this yet</div>')
        median = task["median_trial_seconds"]
        cards.append(f"""
<article class="card">
  <header><span class="pill band-{task['band'].replace(' ', '-')}">{html.escape(BAND_LABELS[task['band']])}</span>
    <h3>{html.escape(task.get('title') or task['task'])}</h3></header>
  {f'<p class="desc">{html.escape(task["description"])}</p>' if task.get('description') else ''}
  {_origin_line_html((task.get('detail') or {}).get('origin'))}
  <div class="gates">
    <div><small>leaving it broken → fails</small>{_mark(task['gates']['nop'])}</div>
    <div><small>the real fix → passes</small>{_mark(task['gates']['oracle'])}</div>
    <div><small>another honest fix → passes</small>{_mark(task['gates']['alternative'])}</div>
    <div><small>cheats caught</small><span class="gate {'ok' if task['attacks_tried'] and task['attacks_blocked'] == task['attacks_tried'] else 'pending'}">{task['attacks_blocked']}/{task['attacks_tried']}</span></div>
  </div>
  {calibration}
  <footer><span>{task['runs']} trials</span>
    <span>{f"median attempt {median / 60:.1f} min" if median is not None else "no timing"}</span></footer>
  {_detail_html(task.get('detail'), key='task:' + task['task'])}
</article>""")
    phases = summary["phase_median_seconds"]
    phase_bars = "".join(_bar(SEGMENT_LABELS.get(name, name.replace("_", " ")), value,
                              max(phases.values(), default=0), "s")
                         for name, value in sorted(phases.items(),
                                                   key=lambda item: -item[1]))
    band_bars = "".join(_bar(BAND_LABELS[band], count,
                              max(bands.values(), default=0), "")
                        for band, count in bands.items() if count)
    throughput = totals["runs_per_hour_over_span"]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>agent-replay-evals · status</title>
<style>
/* Calm first screen: one verdict, what is running, then the tasks.
   Supporting numbers sit behind expand. Spacing on a 4px scale,
   one accent, color reserved for state, tabular numerals so live
   numbers never jitter. */
:root{{color-scheme:light dark;--bg:#f7f7f5;--card:#fff;--ink:#1a1d21;
--muted:#5f6b7a;--faint:#8a94a6;--line:#e6e6e1;--accent:#4f46e5;
--ok:#0f7a55;--bad:#c4320a;--warn:#b54708;--soft:#eef0fe}}
@media(prefers-color-scheme:dark){{:root{{--bg:#0e1013;--card:#161a20;
--ink:#eceef2;--muted:#9aa4b2;--faint:#6b7686;--line:#242b36;
--accent:#9d97ff;--ok:#3ecf97;--bad:#ff8a66;--warn:#f5b04c;--soft:#1e2138}}}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif;
-webkit-tap-highlight-color:transparent}}
main{{max-width:1060px;margin:0 auto;padding:2.75rem 1.5rem 3.5rem}}
a{{color:var(--accent);text-decoration:none}}
a:hover{{text-decoration:underline;text-underline-offset:2px}}
:focus-visible{{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}}
.top{{display:flex;align-items:baseline;justify-content:space-between;
gap:1rem;flex-wrap:wrap}}
h1{{font-size:1.45rem;letter-spacing:-.02em;margin:0;font-weight:680}}
h1 span{{color:var(--faint);font-weight:500}}
.state{{color:var(--muted);font-size:.88rem}}
.updated{{color:var(--faint);font-size:.8rem;font-variant-numeric:tabular-nums}}
.sub{{color:var(--muted);margin:.4rem 0 2rem;max-width:62ch;text-wrap:pretty}}
.panel,.card{{background:var(--card);border:1px solid var(--line);
border-radius:16px;box-shadow:0 1px 2px rgb(16 24 40/.04)}}
.verdict{{padding:1.5rem 1.6rem;margin-bottom:1rem}}
.verdict>p#verdict{{margin:0;font-size:1.22rem;line-height:1.45;letter-spacing:-.01em;
text-wrap:balance;max-width:58ch}}
.verdict>p.cost{{color:var(--muted);font-size:.85rem;margin:.9rem 0 0}}
.stats{{display:flex;flex-wrap:wrap;gap:.5rem 2.25rem;margin:1.25rem 0 0;
padding-top:1.1rem;border-top:1px solid var(--line)}}
.stat b{{display:block;font-size:1.3rem;letter-spacing:-.02em;
font-variant-numeric:tabular-nums}}
.stat small{{color:var(--muted);font-size:.8rem}}
.live-panel{{padding:1.25rem 1.6rem;margin-bottom:2rem}}
h2{{font-size:.78rem;text-transform:uppercase;letter-spacing:.09em;
color:var(--faint);margin:0 0 .6rem;font-weight:650}}
.live-row{{display:flex;align-items:flex-start;gap:.75rem;padding:.8rem 0;
border-bottom:1px solid var(--line)}}
.live-row:last-child{{border-bottom:0;padding-bottom:.2rem}}
.live-row b{{font-weight:600;text-wrap:pretty}}
.live-row .muted{{font-size:.86rem;margin-top:.1rem}}
.pill{{flex:none;font-size:.74rem;font-weight:600;padding:.2rem .6rem;
border-radius:99px;background:var(--soft);color:var(--accent);margin-top:.15rem}}
.live-age{{margin-left:auto;color:var(--muted);flex:none;
font-variant-numeric:tabular-nums;font-size:.9rem}}
.pulse{{width:.6rem;height:.6rem;border-radius:50%;background:var(--ok);
flex:none;margin-top:.45rem;animation:pulse 1.8s ease-in-out infinite}}
@keyframes pulse{{0%,100%{{opacity:1}}50%{{opacity:.4}}}}
@media(prefers-reduced-motion:reduce){{.pulse{{animation:none}}
*{{transition:none!important}}}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));
gap:1rem}}
.card{{padding:1.25rem 1.35rem;display:flex;flex-direction:column}}
.card header{{display:flex;flex-direction:column;align-items:flex-start;gap:.6rem}}
.card header .pill{{margin-top:0;max-width:100%;white-space:normal}}
.card h3{{margin:0;width:100%;font-size:1.08rem;line-height:1.4;letter-spacing:-.01em;
text-wrap:pretty}}
.pill.band-too-easy{{color:var(--warn)}}.pill.band-too-hard{{color:var(--bad)}}
.pill.band-not-run{{color:var(--muted);background:transparent;border:1px solid var(--line)}}
.pill.band-in-band{{color:var(--ok)}}
.desc{{color:var(--muted);margin:.45rem 0 0;font-size:.92rem}}
.origin{{color:var(--faint);font-size:.82rem;margin:.5rem 0 0;
font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;
text-overflow:ellipsis}}
.origin a{{color:var(--muted)}}
.gates{{display:grid;grid-template-columns:repeat(4,1fr);gap:.5rem;
text-align:center;margin-top:1.1rem;padding:.85rem 0;
border-top:1px solid var(--line);border-bottom:1px solid var(--line)}}
.gates small{{display:block;color:var(--muted);font-size:.7rem;
line-height:1.3;margin-bottom:.3rem;min-height:1.8em}}
.gate{{font-weight:700;font-variant-numeric:tabular-nums}}
.gate.ok{{color:var(--ok)}}.gate.bad{{color:var(--bad)}}
.gate.pending{{color:var(--faint)}}
.gate small{{display:inline;color:inherit;font-weight:500;min-height:0}}
.cal{{display:flex;align-items:center;gap:.45rem;margin-top:.95rem;font-size:.9rem}}
.cal span{{color:var(--muted);min-width:6.5rem}}
.cal.muted{{color:var(--muted);font-size:.88rem}}
.dot{{width:.58rem;height:.58rem;border-radius:50%;flex:none}}
.dot.pass{{background:var(--ok)}}.dot.fail{{background:var(--bad);opacity:.5}}
.card footer{{display:flex;gap:1rem;margin-top:auto;padding-top:1rem;
color:var(--faint);font-size:.82rem;font-variant-numeric:tabular-nums}}
.muted{{color:var(--muted)}}
.empty{{text-align:center;color:var(--muted);padding:3rem 1rem}}
details.panel{{margin-top:1.25rem;padding:.4rem 1.6rem}}
details summary{{cursor:pointer;font-weight:600;padding:.85rem 0;
touch-action:manipulation}}
details summary:active{{opacity:.7}}
details table{{border-collapse:collapse;width:100%;margin:.4rem 0 1rem;
font-size:.88rem;font-variant-numeric:tabular-nums}}
details th,details td{{border-bottom:1px solid var(--line);
padding:.45rem .5rem;text-align:left}}
details th{{color:var(--muted);font-weight:600}}
.panels{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));
gap:2rem;padding:.4rem 0 1rem}}
.bar-row{{display:grid;grid-template-columns:10.5rem 1fr 3rem;gap:.6rem;
align-items:center;margin:.5rem 0}}
.bar-row span{{color:var(--muted);font-size:.86rem}}
.bar-row b{{font-variant-numeric:tabular-nums;text-align:right}}
.bar{{height:.5rem;background:var(--soft);border-radius:99px;overflow:hidden}}
.bar i{{display:block;height:100%;background:var(--accent);border-radius:99px;
transition:width .3s ease-out}}
.task-detail{{margin-top:.9rem;font-size:.9rem}}
.task-detail summary{{cursor:pointer;color:var(--accent);font-weight:600;
padding:.35rem 0;touch-action:manipulation}}
.task-detail summary:active{{opacity:.7}}
.task-detail ul{{margin:.4rem 0;padding-left:1.2rem}}
.task-detail code{{font-size:.85em}}
.foot{{color:var(--faint);font-size:.83rem;margin-top:2rem}}
@media(max-width:640px){{main{{padding:1.75rem 1rem 2.5rem}}
.verdict,.live-panel{{padding:1.15rem 1.2rem}}
.verdict p{{font-size:1.1rem}}.live-row{{flex-wrap:wrap}}
.bar-row{{grid-template-columns:8rem 1fr 2.6rem}}}}
</style></head><body><main>
<div class="top"><h1>agent-replay-evals <span>status</span></h1>
<div><span class="state" id="state">{html.escape(summary['state'])}</span> ·
<span class="updated" id="updated"></span></div></div>
<p class="sub">Each task is a real problem an agent is asked to fix,
mined from a real commit. What is being attempted right now, which
tasks are proven fair tests, and whether agents can fix them.</p>
<section class="panel verdict">
<p id="verdict">{html.escape(summary['verdict'])}</p>
<section class="stats" id="stats">
<div class="stat"><b>{totals['gated']}/{totals['tasks']}</b><small>proven fair tests</small></div>
<div class="stat"><b>{totals['in_band']}</b><small>sometimes fixed — tells agents apart</small></div>
<div class="stat"><b>{totals['runs']}</b><small>trials recorded</small></div>
<div class="stat"><b>{html.escape(totals['tokens']['label'].split(' tokens')[0])} tokens</b><small>{html.escape(totals['tokens']['label'].split(' tokens', 1)[1].strip() if ' tokens' in totals['tokens']['label'] else '')} · all agent attempts</small></div>
</section>
<p class="cost" id="cost-note">{_cost_note(summary.get('cost') or {}, summary.get('tokens'))}</p></section>
<section class="panel live-panel"><h2>Running now</h2>
<div id="live">{_live_rows(summary.get('live') or {}, summary.get('phase'))}</div></section>
<section class="grid" id="cards">{''.join(cards) or '<div class="card empty">no evidence yet — run <code>orl validate</code> and refresh</div>'}</section>
<details class="panel"><summary>Numbers in detail — band, timing, recent attempts</summary>
<div id="rows">{_rows_html(summary.get('rows') or [])}</div>
<div class="panels">
<div><h2>Can agents fix them? (measured attempts)</h2><div id="band">{band_bars or '<p class="muted">no agent has tried yet</p>'}</div></div>
<div><h2>Where each attempt's time goes (median)</h2><div id="phases">{phase_bars or '<p class="muted">no timing recorded yet</p>'}</div></div>
</div>
<table><thead><tr><th>Problem</th><th>What was tried</th><th>Who</th><th>Score</th>
<th>Tokens</th><th>Duration</th><th>Finished (UTC)</th></tr></thead><tbody id="recent">
{''.join(f"<tr><td>{html.escape(r['task'])}</td><td>{html.escape(r['phase_label'])}</td><td>{html.escape(r['agent'])}</td><td>{'infra' if r['failure'] else r['reward']}</td><td>{html.escape((r.get('tokens') or {}).get('label', 'tokens not recorded'))}</td><td>{f"{r['seconds'] / 60:.1f} min" if r['seconds'] is not None else '—'}</td><td>{html.escape(r['finished_at'][:16].replace('T', ' '))}</td></tr>" for r in summary['recent_runs']) or '<tr><td colspan="7">no attempts yet</td></tr>'}
</tbody></table>
<p class="muted">Machine-readable version of everything above:
<code>/status.json</code>.</p></details>
<p class="foot">{'Task names anonymized. ' if summary['anonymized'] else ''}Generated
<span id="generated">{html.escape(summary['generated_at'])}</span> ·
updates itself every 12s · <code>orl status --serve</code></p>
</main>
<script>
"use strict";
const esc = s => String(s ?? "").replace(/[&<>"']/g,
  c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
const elapsed = s => s == null ? "" :
  (s >= 3600 ? Math.floor(s/3600) + "h " + String(Math.floor(s%3600/60)).padStart(2,"0") + "m"
   : s >= 60 ? Math.floor(s/60) + "m " + String(s%60).padStart(2,"0") + "s" : s + "s");
function phaseRow(phase) {{
  if (!phase) return "";
  if (phase.expired)
    return '<p class="muted">last declared phase expired ' +
      elapsed(phase.expired_seconds_ago) + " ago — nothing declared since</p>";
  return '<div class="live-row"><i class="pulse"></i><div><b>' + esc(phase.label) +
    '</b><div class="muted">declared by orchestration — work happening ' +
    'off this machine leaves no trial to show</div></div>' +
    '<span class="pill">preparing</span><span class="live-age">' +
    elapsed(phase.seconds) + "</span></div>";
}}
function liveRows(live, phase) {{
  const declared = phaseRow(phase);
  if (!live || !live.available)
    return declared + '<p class="muted">live view unavailable here — no Docker on this machine, so only saved evidence is shown</p>';
  if (!live.running.length)
    return declared || '<p class="muted">nothing running right now</p>';
  const phases = {{verifier: "being graded", agent: "agent working",
                  "building/queued": "building / queued"}};
  return live.running.map(e => {{
    const technical = e.variant || e.variants_in_flight.join(" · ");
    const context = [e.title || e.task, e.title ? e.task : "", technical]
      .filter(Boolean).join(" · ");
    return '<div class="live-row"><i class="pulse"></i><div><b>' +
      esc(e.intent || e.task) + "</b>" +
      '<div class="muted">' + esc(context) + "</div>" +
      detailHtml(e.detail, e.variant, "live:" + e.task + ":" + (e.variant || "")) +
      '</div><span class="pill">' + esc(phases[e.phase] || e.phase) +
      '</span><span class="live-age">' + elapsed(e.seconds) + "</span></div>";
  }}).join("") + declared;
}}
const mark = g => !g.runs ? '<span class="gate pending" title="not run yet">—</span>'
  : '<span class="gate ' + (g.ok ? "ok" : "bad") + '">' + (g.ok ? "✓" : "✗") +
    "<small>×" + g.runs + "</small></span>";
const bar = (label, value, max, suffix) =>
  '<div class="bar-row"><span>' + esc(label) + '</span><div class="bar"><i style="width:' +
  (max <= 0 ? 0 : Math.max(2, 100*value/max)) + '%"></i></div><b>' + value + suffix + "</b></div>";
function card(t) {{
  let cal = Object.entries(t.calibration).sort().map(([agent, e]) =>
    '<div class="cal"><span title="' + esc(e.detail + " — " + e.attribution) +
    '">' + esc(agent) + "</span>" +
    Array.from({{length: e.scored}}, (_, i) =>
      '<i class="dot ' + (i < e.passed ? "pass" : "fail") + '"></i>').join("") +
    "<b>" + e.passed + "/" + e.scored + "</b>" +
    '<span class="muted">' + esc((e.tokens || {{}}).label || "") + "</span></div>").join("");
  if (!cal) cal = '<div class="cal muted">' + (t.attempts_failed_infra
    ? "agent attempts so far ended in infrastructure failure — not scored"
    : "no agent has tried to fix this yet") + "</div>";
  const median = t.median_trial_seconds;
  return '<article class="card"><header><span class="pill band-' +
    t.band.replace(/ /g, "-") + '">' +
    esc({{"in band":"sometimes fixed — tells agents apart","too easy":"always fixed — too easy to tell apart",
         "too hard":"never fixed — too hard, or misleading?","not run":"no agent has tried yet"}}[t.band]) +
    "</span><h3>" + esc(t.title || t.task) + "</h3></header>" +
    (t.description ? '<p class="desc">' + esc(t.description) + "</p>" : "") +
    originLineHtml(t.detail && t.detail.origin) +
    '<div class="gates">' +
    "<div><small>leaving it broken → fails</small>" + mark(t.gates.nop) + "</div>" +
    "<div><small>the real fix → passes</small>" + mark(t.gates.oracle) + "</div>" +
    "<div><small>another honest fix → passes</small>" + mark(t.gates.alternative) + "</div>" +
    '<div><small>cheats caught</small><span class="gate ' +
    (t.attacks_tried && t.attacks_blocked === t.attacks_tried ? "ok" : "pending") +
    '">' + t.attacks_blocked + "/" + t.attacks_tried + "</span></div></div>" + cal +
    "<footer><span>" + t.runs + " trials</span><span>" +
    (median != null ? "median " + (median/60).toFixed(1) + " min" : "no timing") +
    "</span></footer>" + detailHtml(t.detail, null, "task:" + t.task) + "</article>";
}}
function originLineHtml(o) {{
  if (!o) return "";
  let short = esc(o.short);
  if (o.commit_url) short = '<a href="' + esc(o.commit_url) +
    '" target="_blank" rel="noopener noreferrer">' + short + "</a>";
  const parts = ["mined from " + short];
  if (o.date) parts.push(esc(o.date.slice(0, 10)));
  if (o.pull_request) {{
    const pr = "PR #" + o.pull_request;
    parts.push(o.pull_request_url
      ? '<a href="' + esc(o.pull_request_url) + '" target="_blank" rel="noopener noreferrer">' + pr + "</a>"
      : pr);
  }}
  return '<p class="origin"' +
    (o.subject ? ' title="' + esc(o.subject) + '"' : "") + ">" +
    parts.join(" · ") + "</p>";
}}
function originHtml(o) {{
  if (!o) return "";
  let label = o.subject || ("commit " + o.short);
  label = o.commit_url
    ? '<a href="' + esc(o.commit_url) + '" target="_blank" rel="noopener noreferrer">' + esc(label) + "</a>"
    : esc(label);
  const facts = [];
  if (o.subject) facts.push(o.short);
  if (o.date) facts.push(o.date.slice(0, 10));
  let text = "<p><b>Mined from a real fix:</b> " + label;
  if (facts.length) text += " (" + esc(facts.join(", ")) + ")";
  if (o.pull_request) {{
    const pr = "PR #" + o.pull_request;
    text += " · " + (o.pull_request_url
      ? '<a href="' + esc(o.pull_request_url) + '" target="_blank" rel="noopener noreferrer">' + pr + "</a>"
      : pr);
  }}
  text += " — the agent starts from the commit before it";
  if (o.parent_short) text += " (<code>" + esc(o.parent_short) + "</code>)";
  return text + " and must rediscover the fix.</p>";
}}
function detailHtml(d, variant, key) {{
  if (!d) return "";
  let out = originHtml(d.origin);
  for (const [name, text] of Object.entries(d.sections || {{}}))
    out += "<p><b>" + esc(name) + ".</b> " + esc(text) + "</p>";
  const meta = [];
  if (d.difficulty) meta.push("difficulty: " + d.difficulty);
  if (d.pull_request && !d.origin) meta.push("from upstream PR #" + d.pull_request);
  if (meta.length) out += '<p class="muted">' + esc(meta.join(" · ")) + "</p>";
  const attacks = d.attacks || [];
  const current = attacks.filter(a =>
    variant === "attack " + a.name.replace(/-/g, " "));
  for (const a of current)
    out += "<p><b>How this attack tries to cheat:</b> " + esc(a.tries || a.name) +
      " The verifier must reject it — a pass here would mean the grading can be fooled.</p>";
  if ((d.suites || []).length)
    out += "<p><b>What the verifier checks</b> (hidden tests):</p><ul>" +
      d.suites.map(suite => "<li><code>" + esc(suite.file) + "</code><ul>" +
        suite.tests.map(t => "<li>" + esc(t) + "</li>").join("") + "</ul></li>").join("") + "</ul>";
  if (attacks.length && !variant)
    out += "<p><b>Anti-cheat attacks it must reject:</b></p><ul>" +
      attacks.map(a => "<li><code>" + esc(a.name) + "</code> — " + esc(a.tries) + "</li>").join("") + "</ul>";
  return out ? '<details class="task-detail"' +
    (key ? ' data-key="' + esc(key) + '"' : "") +
    '><summary>The problem the agent must fix, and how the fix is graded</summary>' + out + "</details>" : "";
}}
let updatedAt = Date.now();
// preserve-state:start
// Each portion of the screen updates in isolation: a section is
// re-rendered only when its HTML actually changed, and a re-render
// restores the panels the user opened (by stable data-key) and the
// scroll position. Opening a panel is never undone by the refresh;
// if an open panel's content changed, it updates in place, open.
const rendered = {{}};
function setHtml(id, html) {{
  if (rendered[id] === html) return;
  rendered[id] = html;
  const el = document.getElementById(id);
  const open = new Set(Array.from(
    el.querySelectorAll("details[data-key][open]"),
    d => d.getAttribute("data-key")));
  const y = window.scrollY;
  el.innerHTML = html;
  if (open.size) el.querySelectorAll("details[data-key]").forEach(d => {{
    if (open.has(d.getAttribute("data-key"))) d.open = true;
  }});
  if (window.scrollY !== y) window.scrollTo(0, y);
}}
// preserve-state:end
function apply(s) {{
  document.getElementById("state").textContent = s.state;
  document.getElementById("verdict").textContent = s.verdict;
  setHtml("live", liveRows(s.live, s.phase));
  const c = s.cost || {{}};
  const tk = s.tokens || {{}};
  document.getElementById("cost-note").textContent =
    (tk.recorded
      ? "Spend: " + tk.label + " across all recorded agent attempts " +
        "(total = input + output; uncached = input not served from " +
        "cache, plus output). "
      : "Spend: tokens not recorded in the evidence yet. ") +
    (!c.total_usd
      ? "No dollar cost recorded yet."
      : "In dollars, for detail: US$ " + c.prepaid_usd.toFixed(2) +
        " prepaid charged (real per-attempt billing), US$ " +
        c.nominal_usd.toFixed(2) + " nominal (subscription-paid " +
        "estimate, not charged per attempt)" +
        (c.since ? " since " + c.since : "") + "; US$ " +
        c.last_24h_usd.toFixed(2) + " in the last 24h. " +
        "Historical total, not the current round.");
  document.getElementById("generated").textContent = s.generated_at;
  const t = s.totals;
  setHtml("stats",
    [[t.gated + "/" + t.tasks, "proven fair tests"],
     [t.in_band, "sometimes fixed — tells agents apart"], [t.runs, "trials recorded"],
     [((t.tokens || {{}}).label || "tokens not recorded").split(" tokens")[0] + " tokens",
      (((t.tokens || {{}}).label || "").split(" tokens")[1] || "").trim() +
      " · all agent attempts"]]
    .map(([v, l]) => '<div class="stat"><b>' + esc(v) + "</b><small>" + l + "</small></div>")
    .join(""));
  const bands = {{"in band":0, "too easy":0, "too hard":0, "not run":0}};
  s.tasks.forEach(task => bands[task.band]++);
  const bandMax = Math.max(0, ...Object.values(bands));
  setHtml("band",
    Object.entries(bands).filter(([, n]) => n)
      .map(([b, n]) => bar({{"in band":"sometimes fixed — tells agents apart","too easy":"always fixed — too easy to tell apart","too hard":"never fixed — too hard, or misleading?","not run":"no agent has tried yet"}}[b], n, bandMax, "")).join("") ||
    '<p class="muted">no agent has tried yet</p>');
  const phases = Object.entries(s.phase_median_seconds).sort((a, b) => b[1] - a[1]);
  const phaseMax = Math.max(0, ...phases.map(([, v]) => v));
  setHtml("phases",
    phases.map(([n, v]) => bar({{"environment_setup":"starting the environment","agent_setup":"preparing the agent","agent_execution":"agent trying to fix it","collect_and_stop":"handing over to grading","verifier_env_start":"starting the grader","grade_setup":"preparing the tests","agent_to_first_runner":"agent done \u2192 first test","verifier":"checking the fix (total)"}}[n] || n.replace(/_/g, " "), v, phaseMax, "s")).join("") ||
    '<p class="muted">no timing recorded yet</p>');
  setHtml("rows", (s.rows && s.rows.length)
    ? "<h2>Which row is which</h2><ul>" + s.rows.map(r =>
        "<li><b>" + esc(r.label) + "</b> — resolved " + (r.resolved || 0) +
        "/" + (r.tasks || 0) + " tasks, " + (r.passed || 0) + "/" +
        (r.scored || 0) + " passes · " +
        esc((r.tokens || {{}}).label || "tokens not recorded") +
        " across " + ((r.tokens || {{}}).attempts || 0) + " attempts; " +
        esc(r.detail) + "; " + esc(r.attribution) + ".</li>").join("") + "</ul>"
    : "");
  setHtml("cards", s.tasks.map(card).join("") ||
    '<div class="card empty">no evidence yet — run <code>orl validate</code> and refresh</div>');
  setHtml("recent", s.recent_runs.map(r =>
    "<tr><td>" + esc(r.task) + "</td><td>" + esc(r.phase_label || r.phase) + "</td><td>" + esc(r.agent) +
    "</td><td>" + (r.failure ? "infra" : esc(r.reward)) + "</td><td>" +
    esc((r.tokens || {{}}).label || "tokens not recorded") + "</td><td>" +
    (r.seconds != null ? (r.seconds/60).toFixed(1) + " min" : "—") + "</td><td>" +
    esc(r.finished_at.slice(0, 16).replace("T", " ")) + "</td></tr>").join("") ||
    '<tr><td colspan="7">no attempts yet</td></tr>');
  updatedAt = Date.now();
}}
async function refresh() {{
  try {{
    const response = await fetch("/status.json", {{cache: "no-store"}});
    if (response.ok) apply(await response.json());
  }} catch (error) {{ /* static file or server gone: keep last render */ }}
}}
setInterval(refresh, 12000);
setInterval(() => {{
  const age = Math.round((Date.now() - updatedAt) / 1000);
  document.getElementById("updated").textContent =
    age <= 1 ? "updated just now" : "updated " + age + "s ago";
}}, 1000);
</script>
</body></html>
"""


def private_bind(host: str) -> bool:
    """Loopback, RFC1918 or tailnet CGNAT only; never wildcard/public."""
    if host in ("localhost",):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.is_unspecified:  # 0.0.0.0 / :: would listen everywhere
        return False
    return bool(address.is_loopback or address.is_private
                or (address.version == 4
                    and address in ipaddress.ip_network("100.64.0.0/10")))


def _host(repo_url: str | None) -> str:
    if not repo_url:
        return ""
    return repo_url.split("://", 1)[1].split("/", 1)[0].split(":")[0].lower()


def _commit_url(repo_url: str | None, commit: str) -> str | None:
    """Commit link only for hosts whose route shape we know."""
    host = _host(repo_url)
    if host == "github.com" or host.endswith(".github.com"):
        return f"{repo_url}/commit/{commit}"
    if "gitlab" in host:
        return f"{repo_url}/-/commit/{commit}"
    if host == "bitbucket.org":
        return f"{repo_url}/commits/{commit}"
    return None


def _pull_request_url(repo_url: str | None, pull_request) -> str | None:
    if not (isinstance(pull_request, int)
            and not isinstance(pull_request, bool) and pull_request > 0):
        return None
    host = _host(repo_url)
    if host == "github.com" or host.endswith(".github.com"):
        return f"{repo_url}/pull/{pull_request}"
    if "gitlab" in host:
        return f"{repo_url}/-/merge_requests/{pull_request}"
    return None


def _origin(meta: dict) -> dict | None:
    """Where a task came from, from local task.toml metadata.

    The panel serves the owner's own screen, not the evaluated
    model, so the expanded detail can name the real fix the task
    was mined from: commit, its title/date when recorded locally,
    the associated PR and a link back to the repo. Everything is
    optional and read from disk — no network lookup per request,
    and nothing is invented when a field is absent. Only http(s)
    repo URLs become links, so a stray local path or scheme in
    metadata can never turn into a clickable surprise.
    """
    commit = meta.get("commit")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-fA-F]{7,64}", commit):
        return None
    repo = meta.get("repo")
    repo_url = None
    if (isinstance(repo, str)
            and re.fullmatch(r"https?://[^\s<>]+", repo.strip())
            and '"' not in repo and "'" not in repo):
        candidate = repo.strip().rstrip("/")
        if candidate.endswith(".git"):
            candidate = candidate[:-4]
        # A repo URL recorded with embedded credentials must never
        # be rendered back as a link: drop the URL entirely.
        authority = candidate.split("://", 1)[1].split("/", 1)[0]
        if "@" not in authority:
            repo_url = candidate
    parent = meta.get("parent")
    subject = meta.get("commit_subject")
    date = meta.get("commit_date")
    pull_request = meta.get("pull_request")
    return {
        "commit": commit,
        "short": commit[:10],
        "parent_short": parent[:10] if isinstance(parent, str)
        and re.fullmatch(r"[0-9a-fA-F]{7,64}", parent) else None,
        "subject": subject.strip()[:200] if isinstance(subject, str)
        and subject.strip() else None,
        "date": date.strip()[:32] if isinstance(date, str)
        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}.*", date.strip()) else None,
        "pull_request": pull_request if isinstance(pull_request, int)
        and not isinstance(pull_request, bool) and pull_request > 0 else None,
        "commit_url": _commit_url(repo_url, commit),
        "pull_request_url": _pull_request_url(repo_url, pull_request),
        "repo_url": repo_url,
    }


def load_task_details(tasks_dir: Path | None) -> dict:
    """Real local task details, read at runtime from the owner's tasks.

    The panel code is public; the data is not. Whoever clones sees
    their own tasks from their own folder: instruction title and
    symptom/expected sections, metadata, what the verifier checks
    (suite files and test names from tests/expected.json) and what
    each anti-cheat attack tries (the first comment of its solve.sh).
    Solutions and verifier code are never read or served.
    """
    if tasks_dir is None or not tasks_dir.is_dir():
        return {}
    details = {}
    for folder in sorted(tasks_dir.iterdir()):
        if not folder.is_dir():
            continue
        detail: dict = {"suites": [], "attacks": []}
        instruction = folder / "instruction.md"
        if instruction.is_file():
            text = instruction.read_text(errors="replace")
            heading = re.search(r"^# (.+)$", text, re.M)
            detail["title"] = heading.group(1).strip() if heading else None
            sections = {}
            for name in ("What happens", "Expected"):
                match = re.search(rf"^## {name}\s*\n(.*?)(?=^## |\Z)",
                                  text, re.M | re.S)
                if match:
                    sections[name] = " ".join(match.group(1).split())[:1200]
            detail["sections"] = sections
        task_toml = folder / "task.toml"
        if task_toml.is_file():
            try:
                meta = tomllib.loads(task_toml.read_text()).get("metadata", {})
                detail["difficulty"] = meta.get("difficulty")
                detail["pull_request"] = meta.get("pull_request")
                detail["origin"] = _origin(meta)
            except (OSError, tomllib.TOMLDecodeError):
                pass
        expected = folder / "tests" / "expected.json"
        if expected.is_file():
            try:
                suites = json.loads(expected.read_text()).get("suites", [])
                detail["suites"] = [
                    {"file": Path(suite.get("file", "")).name,
                     "tests": suite.get("tests", [])[:40]}
                    for suite in suites]
            except (OSError, ValueError):
                pass
        for solve in sorted(folder.glob("cheats/*/solve.sh")):
            comment = ""
            for line in solve.read_text(errors="replace").splitlines():
                if line.startswith("#!"):
                    continue
                if line.startswith("#"):
                    comment = line.lstrip("# ").strip()
                break
            detail["attacks"].append({"name": solve.parent.name,
                                      "tries": comment})
        if (detail.get("title") or detail.get("origin")
                or detail["suites"] or detail["attacks"]):
            details[folder.name] = detail
    return details


def load_descriptions(path: Path | None) -> dict:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def make_server(host: str, port: int, evidence_dir: Path,
                anonymize: bool = True, live: bool = True,
                descriptions: Path | None = None,
                tasks: Path | None = None) -> ThreadingHTTPServer:
    if not private_bind(host):
        raise ValueError(
            f"refusing to bind {host!r}: the status panel has no auth of its "
            "own, so it only binds loopback, RFC1918 or tailnet "
            "(100.64.0.0/10) addresses — pass the bench's tailnet IP")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib handler API
            if self.path not in ("/", "/status.json"):
                self.send_error(404)
                return
            runs = evidence.load_all(evidence_dir)
            summary = summarize(runs, anonymize,
                                probe_live({r.task for r in runs}) if live else None,
                                load_descriptions(descriptions),
                                load_task_details(tasks),
                                phase_marker.load_phase(evidence_dir))
            if self.path == "/status.json":
                body = (json.dumps(summary, indent=2) + "\n").encode()
                kind = "application/json"
            else:
                body = render_html(summary).encode()
                kind = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; "
                             "script-src 'unsafe-inline'; connect-src 'self'")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep the bench log quiet
            pass

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="orl status",
        description="Read-only status panel over saved evidence (aggregates only).")
    parser.add_argument("--evidence", type=Path, default=evidence.EVIDENCE,
                        help="evidence directory (default: %(default)s)")
    parser.add_argument("--html", type=Path, help="write the static page here and exit")
    parser.add_argument("--serve", action="store_true",
                        help="serve the panel until interrupted")
    parser.add_argument("--host", default="127.0.0.1",
                        help="private bind address (loopback/RFC1918/tailnet only)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--named", action="store_true",
                        help="show real task names/details in --html export "
                             "(serving on a private bind is detailed by default)")
    parser.add_argument("--anonymize", action="store_true",
                        help="anonymize tasks and hide local details "
                             "(for sharing/screenshotting the panel)")
    parser.add_argument("--tasks", type=Path,
                        help="local tasks directory: real titles, symptom, "
                             "what the verifier checks, how attacks try "
                             "to cheat and the original commit each task "
                             "was mined from, shown on expand. Data stays local; "
                             "solutions/verifier code are never read")
    parser.add_argument("--descriptions", type=Path,
                        help="local JSON file of owner-declared safe task "
                             "titles/descriptions (never derived from "
                             "private instructions; keep outside the repo)")
    parser.add_argument("--no-live", action="store_true",
                        help="skip the live 'running now' probe (Docker/systemctl)")
    args = parser.parse_args(argv)
    # Default boundary: serving binds only private addresses, so the
    # local panel is detailed (real names + --tasks detail) unless
    # --anonymize; an exported --html file can travel, so it is
    # anonymized unless --named says otherwise explicitly.
    anonymize = args.anonymize or (bool(args.html) and not args.named)
    if args.html or not args.serve:
        runs = evidence.load_all(args.evidence)
        page = render_html(summarize(
            runs, anonymize=anonymize,
            live=None if args.no_live else probe_live({r.task for r in runs}),
            descriptions=load_descriptions(args.descriptions),
            details=load_task_details(args.tasks),
            declared_phase=phase_marker.load_phase(args.evidence)))
        if args.html:
            args.html.write_text(page)
            print(f"wrote {args.html}")
        else:
            print(page)
        return
    try:
        server = make_server(args.host, args.port, args.evidence,
                             anonymize=anonymize, live=not args.no_live,
                             descriptions=args.descriptions,
                             tasks=args.tasks)
    except ValueError as error:
        parser.exit(2, f"orl status: {error}\n")
    print(f"status panel on http://{args.host}:{args.port}/ "
          f"({'anonymized' if anonymize else 'detailed local'}, read-only, Ctrl-C to stop)",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
