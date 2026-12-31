"""Measures how often real agents solve each task, one run at a time on an idle bench.

Every run is saved, so a round that stops goes on from where it was when started again.

With ``--adaptive`` (opt-in, off by default) a task stops spending attempts
once its band classification is decided, under the calibration guards in
docs/METHODOLOGY.md section 5: exactly 2 agents x 3 scored attempts in the
calibrate phase, no stop before 2 scored attempts per agent, and the only
stop point is that 2+2 prefix (agents interleaved A, B, A, B so both reach
the floor together). Past the 2+2 point without stopping, the task runs to
the full 6; there is no stop at 5. With adaptive off, scheduling and
evidence are exactly the fixed-attempts behaviour.
"""

import argparse
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from orl import bench, evidence, harbor, prewarm
from orl.evidence import CalibrationStop, Run

PVE = os.environ.get("ORL_PVE", "")  # optional: SSH target of the bench hypervisor, for the host-memory check
VAULT = Path(os.environ.get("ORL_VAULT", Path.home() / ".orl-vault"))  # local secrets module, outside this repo
MIN_HOST_KB = 13 * 1024 * 1024
INFRA_REPEATS = 2
LIMIT_USD = 5.0

# The calibration guards (docs/METHODOLOGY.md section 5, "Calibration
# guards"). These numbers are the documented definitions, not tuning
# knobs: they assume exactly this shape and do not generalise to other
# agent/attempt counts without re-deriving the floor and the risk table.
GUARD_AGENTS = 2
GUARD_ATTEMPTS = 3  # scored attempts per agent
GUARD_FLOOR = 2  # scored attempts per agent before any classification or stop

# The agent's own doing. Anything else that broke a run says nothing about the agent.
AGENT_FAULTS = {"AgentTimeoutError", "OutputTokenExceededError", "ContextWindowExceededError", "AgentSafetyRefusalError"}
NEVER_REACHED_THE_MODEL = {"SandboxBuildFailedError", "EnvironmentStartTimeoutError", "AgentSetupTimeoutError", "ModelNeverAnswered"}


class Stop(Exception):
    """The round cannot go on. What was measured so far is saved."""


@dataclass(frozen=True)
class Agent:
    name: str
    model: str
    version: str
    hosts: list[str]
    secrets: dict[str, str]  # variable the agent reads -> name in the vault
    extra: list[str] = field(default_factory=list)

    @property
    def options(self) -> list[str]:
        return ["--agent-kwarg", f"version={self.version}", *self.extra]


CLAUDE = Agent("claude-code", "anthropic/claude-sonnet-5-6", "2.1.358", ["api.anthropic.com"],
               {"CLAUDE_CODE_OAUTH_TOKEN": os.environ.get("ORL_CLAUDE_VAULT_NAME", "AGENT_REPLAY_EVALS_CLAUDE_TOKEN")})
# Harbor does not know Radius, so it needs to be told to hand the key over. It keeps the ${...} form in its records.
PI = Agent("pi", "radius/deepseek-v4.1-flash", "1.12.0", ["radius.pi.dev"], {"RADIUS_API_KEY": os.environ.get("ORL_RADIUS_VAULT_NAME", "AGENT_REPLAY_EVALS_RADIUS_KEY")},
           ["--agent-env", "RADIUS_API_KEY=${RADIUS_API_KEY}"])
AGENTS = [CLAUDE, PI]


def classify(run: Run) -> Literal["pass", "fail", "infra"]:
    if run.failure:
        return "fail" if run.failure in AGENT_FAULTS else "infra"
    return "pass" if run.reward == 1 else "fail"


@dataclass(frozen=True)
class GuardDecision:
    """A stop the guards authorise, with the label it may carry."""

    reason: str  # decided-in-band | too-easy-threshold | hard-candidate-threshold | full-attempts
    classification: str
    split: bool  # one agent always passes, the other always fails: in band


def guards_apply(agents: list[Agent], attempts: int, phase: str) -> bool:
    """The guards assume exactly 2 agents x 3 scored attempts, calibrate phase.

    Any other shape (a single-agent subset, --attempts other than 3, the
    pilot phase) runs fixed attempts and reports per-agent counts only.
    """
    return phase == "calibrate" and attempts == GUARD_ATTEMPTS \
        and len(agents) == GUARD_AGENTS and len({a.name for a in agents}) == GUARD_AGENTS


def _split(per_agent: Mapping[str, tuple[int, int]]) -> bool:
    counts = list(per_agent.values())
    return any(passed == scored > 0 for passed, scored in counts) \
        and any(passed == 0 and scored > 0 for passed, scored in counts)


def guard_decision(per_agent: Mapping[str, tuple[int, int]]) -> GuardDecision | None:
    """The guard stop for per-agent (passed, scored) counts, or None.

    Exactly one stop point exists: the 2+2 prefix. Below the floor
    (either agent under 2 scored, however mixed) nothing is decided;
    past it (either agent over 2, e.g. a resumed 3+1 or 3+2) the point
    has passed and the task runs to the full 6 — there is no stop at 5.
    Infra attempts are never in these counts: scored means pass or fail.
    """
    if len(per_agent) != GUARD_AGENTS:
        return None
    if any(not 0 <= passed <= scored for passed, scored in per_agent.values()):
        raise ValueError(f"passed must be within scored: {dict(per_agent)}")
    if any(scored != GUARD_FLOOR for _, scored in per_agent.values()):
        return None
    passed = sum(p for p, _ in per_agent.values())
    if passed == 0:
        # Only a candidate until the human Same-Wall Check concludes.
        return GuardDecision("hard-candidate-threshold", "out-of-band-hard-candidate", False)
    if passed == GUARD_AGENTS * GUARD_FLOOR:
        return GuardDecision("too-easy-threshold", "too-easy-for-this-pair", False)
    return GuardDecision("decided-in-band", "in-band", _split(per_agent))


def _full_decision(per_agent: Mapping[str, tuple[int, int]]) -> GuardDecision:
    """The label a task that ran its full attempts takes (no early stop)."""
    passed = sum(p for p, _ in per_agent.values())
    scored = sum(s for _, s in per_agent.values())
    if passed == 0:
        classification = "out-of-band-hard-candidate-full"
    elif passed == scored:
        classification = "too-easy-for-this-pair-full"
    else:
        classification = "in-band"
    return GuardDecision("full-attempts", classification, _split(per_agent))


@dataclass(frozen=True)
class AdaptiveSimulation:
    tasks: int
    fixed_attempts: int
    adaptive_attempts: int
    saved_attempts: int
    reasons: dict[str, int]


def simulate_adaptive(sequences: Iterable[Mapping[str, Sequence[str]]]) -> AdaptiveSimulation:
    """Dry-run the guards over synthetic scored sequences; spends nothing.

    Each task maps the 2 agents to their 3 scored outcomes ("pass" /
    "fail"; infra never counts and is rejected here rather than silently
    dropped). Attempts are interleaved A, B, A, B and the guard is
    evaluated after each scored attempt, exactly as a live adaptive
    round schedules them, so the saving reported is the mechanism's.
    """
    tasks = fixed = adaptive = 0
    reasons: dict[str, int] = {}
    for sequence in sequences:
        if len(sequence) != GUARD_AGENTS or any(len(outcomes) != GUARD_ATTEMPTS
                                                 for outcomes in sequence.values()):
            raise ValueError("each task needs exactly 2 agents x 3 scored outcomes")
        if any(outcome not in ("pass", "fail") for outcomes in sequence.values()
               for outcome in outcomes):
            raise ValueError('outcomes must be "pass" or "fail"; infra attempts never count')
        tasks += 1
        fixed += GUARD_AGENTS * GUARD_ATTEMPTS
        counts = {agent: (0, 0) for agent in sequence}
        decision = None
        for index in range(GUARD_FLOOR):
            for agent, outcomes in sequence.items():
                passed, scored = counts[agent]
                counts[agent] = (passed + (outcomes[index] == "pass"), scored + 1)
                adaptive += 1
                decision = guard_decision(counts)
        # At the 2+2 prefix every outcome stops: mixed, 4/4 or 0/4.
        assert decision is not None
        reasons[decision.reason] = reasons.get(decision.reason, 0) + 1
    return AdaptiveSimulation(tasks, fixed, adaptive, fixed - adaptive, reasons)


def _charged(runs: list[Run]) -> list[float]:
    """Radius charges per run. Claude Code reports a cost too, but a subscription pays for it."""
    costs = []
    for run in runs:
        if not (run.model or "").startswith("radius/") or run.failure in NEVER_REACHED_THE_MODEL:
            continue
        if run.cost_usd is None:
            raise Stop(f"{run.task}, {run.started_at}: a Radius run has no recorded cost")
        costs.append(run.cost_usd)
    return costs


def spent(runs: list[Run]) -> float:
    return sum(_charged(runs))


def _ssh(host: str, command: str) -> str:
    return subprocess.run([*bench.SSH, host, command], check=True, capture_output=True, text=True).stdout


def containers() -> str:
    return _ssh(bench.HOST, "docker ps --format '{{.Names}}'").strip()


def host_memory_kb() -> int:
    if not PVE:  # ORL_PVE unset: skip the hypervisor memory check
        return MIN_HOST_KB
    return int(_ssh(PVE, "awk '/^MemAvailable/ {print $2}' /proc/meminfo"))


def vault(name: str) -> str:
    code = f"import sys; sys.path.insert(0, {str(VAULT)!r}); import secrets; sys.stdout.write(secrets.get_raw({name!r}))"
    value = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True).stdout.strip()
    if not value:
        raise Stop(f"{name} is not in the vault")
    return value


def _redact(folder: Path, secrets: list[str]) -> None:
    """An agent may print its own environment, and the repository has fake keys in its tests."""
    for path in (p for p in folder.rglob("*") if p.is_file()):
        old = path.read_bytes()
        new = old
        for secret in secrets:
            new = new.replace(secret.encode(), b"[REDACTED]")
        new = evidence.SECRET.sub(b"[REDACTED]", new)
        if new != old:
            path.write_bytes(new)


def _check_idle() -> None:
    if running := containers():
        raise Stop(f"the bench is busy: {running}")
    if (memory := host_memory_kb()) < MIN_HOST_KB:
        raise Stop(f"the host has too little memory available: {memory / 1024 / 1024:.1f} GB")


def _attempt(task: Path, agent: Agent, phase: str, number: int, known: list[Run]) -> Run:
    digest = evidence.task_digest(task)
    prefix = f"{task.name}-{phase}-{agent.name}-{digest[:12]}-"
    left = bench.jobs(prefix)  # started by a round that was cut before it could collect the result
    if not left:
        _check_idle()
        bench.push(evidence.REPO)  # each time: a task may be edited while the round runs, and the digest is of the local files
    job = left[0] if left else f"{prefix}{datetime.now(UTC):%Y%m%d%H%M%S%f}"
    command = harbor.command(Path("tasks") / task.name, agent.name, 1, job, agent.model, agent.hosts, agent.options)
    secrets = {name: vault(entry) for name, entry in agent.secrets.items()}
    if not left:
        bench.start(job, command, secrets, measure=True)
    bench.wait(job)
    with tempfile.TemporaryDirectory() as temp:
        bench.fetch(job, Path(temp))
        _redact(Path(temp), list(secrets.values()))
        trials = harbor.trial_dirs(Path(temp, "harbor"))
        runs = harbor.read_trials(Path(temp, "harbor"), phase=phase, task_digest=digest, command=command)
        if len(runs) != 1:
            raise bench.BenchError(f"{job} left {len(runs)} trials:\n{Path(temp, 'output.log').read_text()[-3000:]}")
        run = replace(runs[0], attempt=number)
        # A round can be cut after saving the result and before discarding the job.
        if not any((r.task, r.agent, r.started_at) == (run.task, run.agent, run.started_at) for r in known):
            evidence.save(run, trials[0], evidence.EVIDENCE)
            known.append(run)
    bench.discard(job)
    return run


def _attempt_once(task: Path, agent: Agent, phase: str, attempts: int, limit_usd: float,
                  every: list[Run], infra: dict[tuple[str, str], int]) -> str | None:
    """One attempt for this agent, or None when it already has `attempts` scored.

    `every` is the round's in-memory evidence: loaded once by run() and
    appended to as attempts land, instead of re-reading every saved run
    from disk before each attempt (#75). A restarted round reloads, which
    is what makes resume count what is actually on disk. `infra` counts
    infrastructure failures per task/agent pair for this invocation, so
    interleaving agents does not reset the existing retry/stop rule.
    """
    digest = evidence.task_digest(task)
    mine = [r for r in every if (r.task, r.phase, r.agent, r.task_digest) == (task.name, phase, agent.name, digest)]
    done = sum(classify(r) != "infra" for r in mine)
    if done >= attempts:
        return None
    if agent.model.startswith("radius/"):
        costs = _charged(every)
        if sum(costs) + max(costs, default=0) > limit_usd:
            raise Stop(f"one more run could cross the limit of US$ {limit_usd}: {sum(costs):.2f} spent")
    run = _attempt(task, agent, phase, len(mine) + 1, every)
    result = classify(run)
    print(f"{task.name:28} {agent.name:12} {done + 1}/{attempts} {result:5} {run.failure or ''} US$ {run.cost_usd}", flush=True)
    spent([run])  # stops here when the cost is missing
    if run.failure == "ApiUsageLimitError":
        raise Stop(f"{agent.name}: the quota is over, start again when it renews")
    key = (task.name, agent.name)
    infra[key] = infra.get(key, 0) + (result == "infra")
    if infra[key] > INFRA_REPEATS:
        raise Stop(f"{task.name}, {agent.name}: {infra[key]} infrastructure failures, the last one {run.failure}")
    return result


def _measure(task: Path, agent: Agent, phase: str, attempts: int, limit_usd: float,
             every: list[Run]) -> None:
    infra: dict[tuple[str, str], int] = {}
    while _attempt_once(task, agent, phase, attempts, limit_usd, every, infra) is not None:
        pass


def _counts(task: Path, agents: list[Agent], phase: str, digest: str,
            every: list[Run]) -> dict[str, tuple[int, int]]:
    """Per-agent (passed, scored) on this digest; infra never counts."""
    counts = {}
    for agent in agents:
        results = [classify(r) for r in every
                   if (r.task, r.phase, r.agent, r.task_digest) == (task.name, phase, agent.name, digest)]
        counts[agent.name] = (results.count("pass"), len(results) - results.count("infra"))
    return counts


def _record_stop(task: Path, phase: str, digest: str, decision: GuardDecision,
                 counts: dict[str, tuple[int, int]], stops: list[CalibrationStop]) -> CalibrationStop:
    scored = sum(s for _, s in counts.values())
    planned = GUARD_AGENTS * GUARD_ATTEMPTS
    stop = evidence.save_stop(CalibrationStop(
        task=task.name, phase=phase, task_digest=digest,
        reason=decision.reason, classification=decision.classification, split=decision.split,
        per_agent={agent: {"passed": passed, "scored": agent_scored}
                   for agent, (passed, agent_scored) in counts.items()},
        scored_attempts=scored, planned_attempts=planned,
        skipped_attempts=max(0, planned - scored),
        recorded_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")), evidence.EVIDENCE)
    if stop not in stops:
        stops.append(stop)
    per_agent = ", ".join(f"{agent} {passed}/{agent_scored}"
                          for agent, (passed, agent_scored) in counts.items())
    passed = sum(p for p, _ in counts.values())
    note = " split" if stop.split else ""
    note += ", pending Same-Wall Check" if stop.reason == "hard-candidate-threshold" else ""
    print(f"{task.name:28} adaptive stop: {stop.reason} pooled {passed}/{scored} "
          f"({per_agent}){note}, {stop.skipped_attempts} skipped", flush=True)
    return stop


def _measure_adaptive(task: Path, agents: list[Agent], phase: str, limit_usd: float,
                      every: list[Run], stops: list[CalibrationStop]) -> None:
    """Interleave A, B, A, B to the 2+2 guard point; stop there, or run full.

    The guard is evaluated before the next attempt is spent, which is
    after each scored attempt and also on resume at exactly 2+2 (a round
    cut after the fourth attempt still stops instead of spending a
    fifth). Evidence already past 2+2 — a resumed 3+1, 3+2, … — runs to
    the full 6 with no stop at 5, as the guards define. A recorded stop
    for this digest is never re-run; a changed digest has no record and
    restarts cleanly. Running with adaptive off afterwards is the way to
    spend the remaining attempts deliberately (e.g. a Same-Wall Check
    that came back unresolved).
    """
    infra: dict[tuple[str, str], int] = {}
    while True:
        digest = evidence.task_digest(task)
        counts = _counts(task, agents, phase, digest, every)
        # A stop is this pair's decision on this digest: another pair's
        # record (a fork that changed the agents) never stands in for it.
        recorded = next((s for s in stops if (s.task, s.phase, s.task_digest)
                         == (task.name, phase, digest)
                         and set(s.per_agent) == {a.name for a in agents}), None)
        if all(scored >= GUARD_ATTEMPTS for _, scored in counts.values()):
            if recorded is None:
                _record_stop(task, phase, digest, _full_decision(counts), counts, stops)
            return
        if recorded is not None:
            return  # stopped earlier on this digest; resume does not re-run it
        # An attempt already started on the bench (a round cut before
        # collecting it) is collected first, whichever agent it belongs
        # to: stopping at 2+2 must not abandon a paid attempt or leave
        # its job on the bench. Collecting it may move the counts past
        # the guard point, and then the task runs full, as defined.
        pending = next((a for a in agents if counts[a.name][1] < GUARD_ATTEMPTS
                        and bench.jobs(f"{task.name}-{phase}-{a.name}-{digest[:12]}-")), None)
        if pending is not None:
            _attempt_once(task, pending, phase, GUARD_ATTEMPTS, limit_usd, every, infra)
            continue
        if decision := guard_decision(counts):
            _record_stop(task, phase, digest, decision, counts, stops)
            return
        # Fewest scored first (ties in agent order) is A, B, A, B from a
        # fresh task, retries the same agent after an infra attempt
        # (counts unchanged), and fills the short agent past the point.
        agent = min(agents, key=lambda a: counts[a.name][1])
        _attempt_once(task, agent, phase, GUARD_ATTEMPTS, limit_usd, every, infra)


def run(tasks: list[Path], attempts: int, limit_usd: float = LIMIT_USD, *, phase: str = "calibrate",
        agents: list[Agent] = AGENTS, adaptive: bool = False,
        prewarm_first: bool = False, prewarm_parallel: int | None = None) -> None:
    # One round at a time across processes: attempt and cost limits
    # are counted from an evidence snapshot, and two rounds on stale
    # snapshots would both spend past them.
    with bench.local_lock(f"calibrate-{evidence.REPO.resolve()}"):
        _run_round(tasks, attempts, limit_usd, phase=phase, agents=agents, adaptive=adaptive,
                   prewarm_first=prewarm_first, prewarm_parallel=prewarm_parallel)


def _run_round(tasks: list[Path], attempts: int, limit_usd: float = LIMIT_USD, *, phase: str = "calibrate",
               agents: list[Agent] = AGENTS, adaptive: bool = False,
               prewarm_first: bool = False, prewarm_parallel: int | None = None) -> None:
    if prewarm_first:
        # Setup before measurement (#83): every image of the round is
        # built/warmed (or proven cached) and reported as setup, so no
        # attempt carries a cold build and a broken image stops the
        # round before any quota is spent.
        try:
            print(prewarm.warm(tasks, parallel=prewarm_parallel), flush=True)
        except (prewarm.PrewarmError, ValueError) as error:
            raise Stop(f"prewarm failed, no attempt started: {error}") from error
    every = evidence.load_all(evidence.EVIDENCE)
    if adaptive and guards_apply(agents, attempts, phase):
        stops = evidence.load_stops(evidence.EVIDENCE)
        for task in tasks:
            _measure_adaptive(task, agents, phase, limit_usd, every, stops)
        return
    if adaptive:
        print("adaptive stopping is off for this shape: the guards need exactly "
              "2 agents x 3 attempts in the calibrate phase "
              "(docs/METHODOLOGY.md section 5); running fixed attempts", flush=True)
    for task in tasks:
        for agent in agents:
            _measure(task, agent, phase, attempts, limit_usd, every)


def _adaptive(flag: bool | None) -> bool:
    """--adaptive/--no-adaptive wins, then ORL_CALIBRATE_ADAPTIVE, then off."""
    if flag is not None:
        return flag
    value = os.environ.get("ORL_CALIBRATE_ADAPTIVE", "").strip().lower()
    if value in ("", "0", "false", "no", "off"):
        return False
    if value in ("1", "true", "yes", "on"):
        return True
    raise Stop(f"ORL_CALIBRATE_ADAPTIVE must be 1/0, true/false, yes/no or on/off, not {value!r}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m orl.calibrate")
    parser.add_argument("tasks", nargs="+")
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--phase", choices=["pilot", "calibrate"], default="calibrate")
    parser.add_argument("--agent", choices=[a.name for a in AGENTS], action="append")
    parser.add_argument("--prewarm", action="store_true",
                        help="build/warm every task image before the first attempt, "
                             "reported as setup, not attempt time (see orl prewarm)")
    parser.add_argument("--prewarm-parallel", type=int, default=None,
                        help="image builds sharing the bench at once with --prewarm "
                             "(default 2, or ORL_PREWARM_PARALLEL)")
    parser.add_argument("--adaptive", action=argparse.BooleanOptionalAction, default=None,
                        help="stop a task at the 2+2 guard point once its band is decided "
                             "(2 agents x 3 attempts, calibrate phase only; "
                             "docs/METHODOLOGY.md section 5). "
                             "Or set ORL_CALIBRATE_ADAPTIVE=1. Default off.")
    args = parser.parse_args()
    if args.prewarm_parallel is not None and not args.prewarm:
        parser.error("--prewarm-parallel needs --prewarm")
    chosen = [a for a in AGENTS if not args.agent or a.name in args.agent]
    try:
        run([evidence.REPO / "tasks" / t for t in args.tasks], args.attempts, phase=args.phase, agents=chosen,
            adaptive=_adaptive(args.adaptive),
            prewarm_first=args.prewarm, prewarm_parallel=args.prewarm_parallel)
    except Stop as stop:
        sys.exit(f"stopped: {stop}")


if __name__ == "__main__":
    main()
