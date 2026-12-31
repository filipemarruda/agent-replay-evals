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
import statistics
import string
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from orl import evidence
from orl.evidence import Run

GATES = ("nop", "oracle", "alternative")


def _label(index: int) -> str:
    """Task A..Z, AA.. — stable within one rendering, names nothing."""
    label = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        label = string.ascii_uppercase[rest] + label
    return f"Task {label}"


def _seconds(run: Run) -> float | None:
    start, end = evidence._instant(run.started_at), evidence._instant(run.finished_at)
    if start is None or end is None or end < start:
        return None
    return (end - start).total_seconds()


def _gate(runs: list[Run], name: str, expected: float) -> dict:
    seen = [r for r in runs if r.phase == f"validate-{name}" and not r.failure]
    return {"runs": len(seen),
            "ok": bool(seen) and all(r.reward == expected for r in seen)}


def _task(name: str, runs: list[Run]) -> dict:
    attacks = sorted({r.phase.removeprefix("validate-cheat-") for r in runs
                      if r.phase.startswith("validate-cheat-")})
    blocked = sum(1 for attack in attacks
                  if any(r.phase == f"validate-cheat-{attack}" and not r.failure
                         and r.reward == 0.0 for r in runs)
                  and not any(r.phase == f"validate-cheat-{attack}" and r.reward
                              for r in runs))
    calibration: dict[str, dict] = {}
    for run in runs:
        if run.phase != "calibrate" or run.failure:
            continue
        entry = calibration.setdefault(run.agent, {"passed": 0, "scored": 0})
        entry["scored"] += 1
        entry["passed"] += run.reward == 1.0
    scored = sum(e["scored"] for e in calibration.values())
    passed = sum(e["passed"] for e in calibration.values())
    band = ("not run" if not scored else
            "too easy" if passed == scored else
            "too hard" if passed == 0 else "in band")
    durations = [s for r in runs if (s := _seconds(r)) is not None]
    return {
        "task": name,
        "runs": len(runs),
        "gates": {"nop": _gate(runs, "nop", 0.0),
                  "oracle": _gate(runs, "oracle", 1.0),
                  "alternative": _gate(runs, "alternative", 1.0)},
        "attacks_blocked": blocked,
        "attacks_tried": len(attacks),
        "calibration": calibration,
        "band": band,
        "median_trial_seconds": round(statistics.median(durations), 1) if durations else None,
        "cost_usd": round(sum(r.cost_usd or 0.0 for r in runs), 4),
        "last_run_at": max((r.finished_at for r in runs), default=None),
    }


def summarize(runs: list[Run], anonymize: bool = True) -> dict:
    """Aggregates only; anonymized labels unless names are asked for."""
    by_task: dict[str, list[Run]] = {}
    for run in runs:
        by_task.setdefault(run.task, []).append(run)
    tasks = [_task(_label(i) if anonymize else name, by_task[name])
             for i, name in enumerate(sorted(by_task))]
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
    state = ("no evidence yet" if last is None else
             "recent activity" if age_minutes is not None and age_minutes <= 20
             else "idle — no run finished in the last 20 minutes")
    gated = sum(1 for t in tasks if all(g["ok"] for g in t["gates"].values()))
    in_band = sum(1 for t in tasks if t["band"] == "in band")
    calibrated = sum(1 for t in tasks if t["band"] != "not run")
    if not tasks:
        verdict = "Nothing measured yet: no evidence runs saved."
    elif calibrated == 0:
        verdict = (f"{gated}/{len(tasks)} tasks pass every validation gate; "
                   "calibration has not run, so difficulty is unproven — "
                   "gates prove the verifier, not that tasks discriminate.")
    else:
        verdict = (f"{gated}/{len(tasks)} tasks fully gated; {in_band}/"
                   f"{calibrated} calibrated tasks in the discriminating "
                   "band (neither 0% nor 100%). Small samples are a "
                   "signal, not a ranking.")
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "state": state,
        "verdict": verdict,
        "recent_runs": [{
            "task": labels[r.task], "phase": r.phase, "agent": r.agent,
            "reward": r.reward, "failure": bool(r.failure),
            "seconds": (round(_seconds(r), 1) if _seconds(r) is not None else None),
            "finished_at": r.finished_at,
        } for r in recent],
        "anonymized": anonymize,
        "tasks": tasks,
        "totals": {
            "tasks": len(tasks),
            "runs": len(runs),
            "gated": sum(1 for t in tasks if all(g["ok"] for g in t["gates"].values())),
            "in_band": sum(1 for t in tasks if t["band"] == "in band"),
            "cost_usd": round(sum(t["cost_usd"] for t in tasks), 4),
            "runs_per_hour_over_span": (round(len(runs) / span_hours, 1)
                                        if span_hours else None),
        },
        "phase_median_seconds": {k: round(v, 1)
                                 for k, v in evidence.gap_medians(runs).items()},
    }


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


def render_html(summary: dict) -> str:
    totals = summary["totals"]
    tasks = summary["tasks"]
    bands = {band: sum(1 for t in tasks if t["band"] == band)
             for band in ("in band", "too easy", "too hard", "not run")}
    cards = []
    for task in tasks:
        calibration = "".join(
            f'<div class="cal"><span>{html.escape(agent)}</span>'
            + "".join(f'<i class="dot {"pass" if i < e["passed"] else "fail"}"></i>'
                      for i in range(e["scored"]))
            + f'<b>{e["passed"]}/{e["scored"]}</b></div>'
            for agent, e in sorted(task["calibration"].items()))
        if not calibration:
            calibration = '<div class="cal muted">calibration not run</div>'
        done = sum(g["ok"] for g in task["gates"].values())
        progress = round(100 * (done + (task["attacks_blocked"] == task["attacks_tried"]
                                         and task["attacks_tried"] > 0)) / 4)
        median = task["median_trial_seconds"]
        cards.append(f"""
<article class="card">
  <header><h3>{html.escape(task['task'])}</h3>
    <span class="pill band-{task['band'].replace(' ', '-')}">{html.escape(task['band'])}</span></header>
  <div class="progress" title="validation progress"><i style="width:{progress}%"></i></div>
  <div class="gates">
    <div><small>nop = 0</small>{_mark(task['gates']['nop'])}</div>
    <div><small>oracle = 1</small>{_mark(task['gates']['oracle'])}</div>
    <div><small>alternative = 1</small>{_mark(task['gates']['alternative'])}</div>
    <div><small>attacks blocked</small><span class="gate {'ok' if task['attacks_tried'] and task['attacks_blocked'] == task['attacks_tried'] else 'pending'}">{task['attacks_blocked']}/{task['attacks_tried']}</span></div>
  </div>
  {calibration}
  <footer><span>{task['runs']} runs</span>
    <span>{f"median {median / 60:.1f} min" if median is not None else "no timing"}</span>
    <span>US$ {task['cost_usd']:.2f}</span>
    <span>{html.escape((task['last_run_at'] or '—')[:16].replace('T', ' '))} UTC</span></footer>
</article>""")
    phases = summary["phase_median_seconds"]
    phase_bars = "".join(_bar(name.replace("_", " "), value,
                              max(phases.values(), default=0), "s")
                         for name, value in sorted(phases.items(),
                                                   key=lambda item: -item[1]))
    band_bars = "".join(_bar(band, count, max(bands.values(), default=0), "")
                        for band, count in bands.items() if count)
    throughput = totals["runs_per_hour_over_span"]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="30">
<title>agent-replay-evals · status</title>
<style>
:root{{--bg:#f6f7f9;--card:#fff;--ink:#14181f;--muted:#667085;--line:#e4e7ec;
--accent:#4f46e5;--ok:#12805c;--bad:#c4320a;--warn:#b54708;--soft:#eef2ff}}
@media(prefers-color-scheme:dark){{:root{{--bg:#0c0e12;--card:#151922;--ink:#eef1f6;
--muted:#98a2b3;--line:#262d3a;--accent:#8b85ff;--ok:#32c48d;--bad:#ff7a59;
--warn:#f5a524;--soft:#1d2138}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}}
main{{max-width:1180px;margin:0 auto;padding:2.5rem 1.25rem 3rem}}
h1{{font-size:1.9rem;letter-spacing:-.02em;margin:0}}h1 span{{color:var(--accent)}}
.sub{{color:var(--muted);margin:.35rem 0 1.75rem;max-width:46rem}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:.8rem;margin-bottom:1rem}}
.stat,.panel,.card{{background:var(--card);border:1px solid var(--line);border-radius:14px;
box-shadow:0 1px 2px rgb(16 24 40/.05)}}
.stat{{padding:1rem 1.1rem}}.stat b{{display:block;font-size:1.65rem;letter-spacing:-.02em}}
.stat small,.muted{{color:var(--muted)}}
.panels{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:.8rem;margin-bottom:1.4rem}}
.panel{{padding:1.1rem 1.2rem}}.panel h2{{font-size:.82rem;text-transform:uppercase;
letter-spacing:.08em;color:var(--muted);margin:0 0 .8rem}}
.bar-row{{display:grid;grid-template-columns:9.5rem 1fr 3.2rem;gap:.6rem;align-items:center;margin:.45rem 0}}
.bar-row span{{color:var(--muted);font-size:.86rem;text-transform:capitalize}}
.bar{{height:.55rem;background:var(--soft);border-radius:99px;overflow:hidden}}
.bar i{{display:block;height:100%;background:var(--accent);border-radius:99px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:.9rem}}
.card{{padding:1.1rem 1.2rem}}.card header{{display:flex;justify-content:space-between;
align-items:center;gap:.6rem}}.card h3{{margin:0;font-size:1.05rem}}
.pill{{font-size:.74rem;font-weight:650;padding:.18rem .55rem;border-radius:99px;background:var(--soft);color:var(--accent)}}
.pill.band-too-easy{{color:var(--warn)}}.pill.band-too-hard{{color:var(--bad)}}
.pill.band-not-run{{color:var(--muted)}}.pill.band-in-band{{color:var(--ok)}}
.progress{{height:.4rem;background:var(--soft);border-radius:99px;margin:.8rem 0 1rem;overflow:hidden}}
.progress i{{display:block;height:100%;background:var(--ok);border-radius:99px}}
.gates{{display:grid;grid-template-columns:repeat(4,1fr);gap:.5rem;text-align:center}}
.gates small{{display:block;color:var(--muted);font-size:.72rem;margin-bottom:.25rem}}
.gate{{font-weight:700}}.gate.ok{{color:var(--ok)}}.gate.bad{{color:var(--bad)}}
.gate.pending{{color:var(--muted)}}.gate small{{display:inline;color:inherit;font-weight:500}}
.cal{{display:flex;align-items:center;gap:.45rem;margin-top:.85rem;font-size:.9rem}}
.cal span{{color:var(--muted);min-width:7rem}}.dot{{width:.62rem;height:.62rem;border-radius:50%}}
.dot.pass{{background:var(--ok)}}.dot.fail{{background:var(--bad);opacity:.55}}
.card footer{{display:flex;flex-wrap:wrap;gap:.4rem 1rem;margin-top:1rem;padding-top:.8rem;
border-top:1px solid var(--line);color:var(--muted);font-size:.82rem}}
.empty{{text-align:center;color:var(--muted);padding:3rem 1rem}}
.foot{{color:var(--muted);font-size:.84rem;margin-top:1.6rem}}
.verdict{{margin-bottom:1rem;border-left:4px solid var(--accent)}}
.verdict p{{margin:0;font-size:1.02rem}}
details.panel{{margin-top:1rem}}details summary{{cursor:pointer;font-weight:650}}
details table{{border-collapse:collapse;width:100%;margin-top:.8rem;font-size:.88rem}}
details th,details td{{border-bottom:1px solid var(--line);padding:.35rem .5rem;text-align:left}}
details th{{color:var(--muted);font-weight:600}}
</style></head><body><main>
<h1>agent-replay-evals <span>status</span></h1>
<p class="sub">Validation gates, calibration band, timing and recorded cost,
read from the saved evidence. Aggregates only — no instructions, solutions,
verifiers or trial files.</p>
<section class="panel verdict"><h2>Verdict · {html.escape(summary['state'])}</h2>
<p>{html.escape(summary['verdict'])}</p></section>
<section class="stats">
<div class="stat"><b>{totals['tasks']}</b><small>tasks</small></div>
<div class="stat"><b>{totals['gated']}/{totals['tasks']}</b><small>fully gated</small></div>
<div class="stat"><b>{totals['in_band']}</b><small>in calibration band</small></div>
<div class="stat"><b>{totals['runs']}</b><small>evidence runs</small></div>
<div class="stat"><b>US$ {totals['cost_usd']:.2f}</b><small>recorded cost</small></div>
<div class="stat"><b>{throughput if throughput is not None else '—'}</b><small>runs/hour over span</small></div>
</section>
<section class="panels">
<div class="panel"><h2>Calibration band</h2>{band_bars or '<p class="muted">no calibration yet</p>'}</div>
<div class="panel"><h2>Phase medians</h2>{phase_bars or '<p class="muted">no phase timing recorded yet</p>'}</div>
</section>
<section class="grid">{''.join(cards) or '<div class="card empty">no evidence yet — run <code>orl validate</code> and refresh</div>'}</section>
<details class="panel"><summary>Details — recent runs and full numbers</summary>
<table><thead><tr><th>Task</th><th>Phase</th><th>Agent</th><th>Reward</th>
<th>Duration</th><th>Finished (UTC)</th></tr></thead><tbody>
{''.join(f"<tr><td>{html.escape(r['task'])}</td><td>{html.escape(r['phase'])}</td><td>{html.escape(r['agent'])}</td><td>{'infra' if r['failure'] else r['reward']}</td><td>{f"{r['seconds'] / 60:.1f} min" if r['seconds'] is not None else '—'}</td><td>{html.escape(r['finished_at'][:16].replace('T', ' '))}</td></tr>" for r in summary['recent_runs']) or '<tr><td colspan="6">no runs yet</td></tr>'}
</tbody></table>
<p class="muted">Phase medians and band distribution are above; per-task gates,
attacks, calibration dots, median trial time and cost are on each card.
Machine-readable aggregates: <code>/status.json</code>.</p></details>
<p class="foot">{'Task names anonymized. ' if summary['anonymized'] else ''}Generated
{html.escape(summary['generated_at'])} · refreshes every 30s · <code>orl status --serve</code></p>
</main></body></html>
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


def make_server(host: str, port: int, evidence_dir: Path,
                anonymize: bool = True) -> ThreadingHTTPServer:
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
            summary = summarize(evidence.load_all(evidence_dir), anonymize)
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
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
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
                        help="show task names (local use only; default anonymizes)")
    args = parser.parse_args(argv)
    if args.html:
        page = render_html(summarize(evidence.load_all(args.evidence),
                                     anonymize=not args.named))
        args.html.write_text(page)
        print(f"wrote {args.html}")
        return
    if not args.serve:
        print(render_html(summarize(evidence.load_all(args.evidence),
                                    anonymize=not args.named)))
        return
    try:
        server = make_server(args.host, args.port, args.evidence,
                             anonymize=not args.named)
    except ValueError as error:
        parser.exit(2, f"orl status: {error}\n")
    print(f"status panel on http://{args.host}:{args.port}/ "
          f"({'named' if args.named else 'anonymized'}, read-only, Ctrl-C to stop)",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
