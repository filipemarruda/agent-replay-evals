"""Measures how often real agents solve each task, one run at a time on an idle bench.

Every run is saved, so a round that stops goes on from where it was when started again.
"""

import argparse
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from orl import bench, evidence, harbor, prewarm
from orl.evidence import Run

PVE = os.environ.get("ORL_PVE", "")  # optional: SSH target of the bench hypervisor, for the host-memory check
VAULT = Path(os.environ.get("ORL_VAULT", Path.home() / ".orl-vault"))  # local secrets module, outside this repo
MIN_HOST_KB = 13 * 1024 * 1024
INFRA_REPEATS = 2
LIMIT_USD = 5.0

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


def _measure(task: Path, agent: Agent, phase: str, attempts: int, limit_usd: float,
             every: list[Run]) -> None:
    # `every` is the round's in-memory evidence: loaded once by run() and
    # appended to as attempts land, instead of re-reading every saved run
    # from disk before each attempt (#75). A restarted round reloads, which
    # is what makes resume count what is actually on disk.
    infra = 0
    while True:
        digest = evidence.task_digest(task)
        mine = [r for r in every if (r.task, r.phase, r.agent, r.task_digest) == (task.name, phase, agent.name, digest)]
        done = sum(classify(r) != "infra" for r in mine)
        if done >= attempts:
            return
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
        infra += result == "infra"
        if infra > INFRA_REPEATS:
            raise Stop(f"{task.name}, {agent.name}: {infra} infrastructure failures, the last one {run.failure}")


def run(tasks: list[Path], attempts: int, limit_usd: float = LIMIT_USD, *, phase: str = "calibrate", agents: list[Agent] = AGENTS,
        prewarm_first: bool = False, prewarm_parallel: int | None = None) -> None:
    # One round at a time across processes: attempt and cost limits
    # are counted from an evidence snapshot, and two rounds on stale
    # snapshots would both spend past them.
    with bench.local_lock(f"calibrate-{evidence.REPO.resolve()}"):
        _run_round(tasks, attempts, limit_usd, phase=phase, agents=agents,
                   prewarm_first=prewarm_first, prewarm_parallel=prewarm_parallel)


def _run_round(tasks: list[Path], attempts: int, limit_usd: float = LIMIT_USD, *, phase: str = "calibrate", agents: list[Agent] = AGENTS,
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
    for task in tasks:
        for agent in agents:
            _measure(task, agent, phase, attempts, limit_usd, every)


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
    args = parser.parse_args()
    if args.prewarm_parallel is not None and not args.prewarm:
        parser.error("--prewarm-parallel needs --prewarm")
    chosen = [a for a in AGENTS if not args.agent or a.name in args.agent]
    try:
        run([evidence.REPO / "tasks" / t for t in args.tasks], args.attempts, phase=args.phase, agents=chosen,
            prewarm_first=args.prewarm, prewarm_parallel=args.prewarm_parallel)
    except Stop as stop:
        sys.exit(f"stopped: {stop}")


if __name__ == "__main__":
    main()
