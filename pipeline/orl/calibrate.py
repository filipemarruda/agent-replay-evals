"""Measures how often real agents solve each task, one run at a time on an idle bench.

Every run is saved, so a round that stops goes on from where it was when started again.

With ``--adaptive`` (opt-in, off by default) a task stops spending attempts
once its band classification is decided, under the calibration guards in
docs/METHODOLOGY.md section 5: 2 or 3 agent+model pairs x 3 scored
attempts in the calibrate phase, no stop before 2 scored attempts per
pair, and the only stop point is that floor prefix (2+2, or 2+2+2 with
three pairs; pairs interleaved round-robin so all reach the floor
together). Past the floor point without stopping, the task runs to the
full attempts; there is no later stop. With adaptive off, scheduling and
evidence are exactly the fixed-attempts behaviour.

The default round is the L-shaped design of #110: Claude Code + Sonnet,
Pi + DeepSeek (Radius prepaid), Pi + Sonnet (Anthropic
subscription OAuth, direct). A pair is
identified by its ``key`` (``pi+claude-sonnet-5-6``), never by harness
name alone — two pairs share the ``pi`` harness, and counting by name
would merge their attempts. Evidence runs match a pair by
(agent, model), which is what Harbor records.

Two further pairs measure a frozen custom Pi surface against the
clean Pi + Sonnet cell (#111 full surface, #114 pruned surface):
same Pi pin, model, route, and reasoning effort, with only the
surface changed. They are opt-in (``--agent`` by key), never part
of the default round, and their snapshot tarballs live outside
version control — evidence identifies a surface run by the generic
label and tarball digest in its recorded command, which is also
how counting tells it apart from the clean row's identical
(agent, model).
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

from orl import bench, evidence, harbor, prewarm, surface
from orl.evidence import CalibrationStop, Run

PVE = os.environ.get("ORL_PVE", "")  # optional: SSH target of the bench hypervisor, for the host-memory check
VAULT = Path(os.environ.get("ORL_VAULT", Path.home() / ".orl-vault"))  # local secrets module, outside this repo
MIN_HOST_KB = 13 * 1024 * 1024
INFRA_REPEATS = 2
LIMIT_USD = 5.0

# The calibration guards (docs/METHODOLOGY.md section 5, "Calibration
# guards"). These numbers are the documented definitions, not tuning
# knobs: the floor and the risk table are derived for 2 pairs and for
# 3 pairs (the L-shaped design, #110) at 3 attempts each, and do not
# generalise to other pair/attempt counts without re-deriving them.
GUARD_PAIR_COUNTS = (2, 3)
GUARD_ATTEMPTS = 3  # scored attempts per pair
GUARD_FLOOR = 2  # scored attempts per pair before any classification or stop

# The agent's own doing. Anything else that broke a run says nothing about the agent.
AGENT_FAULTS = {"AgentTimeoutError", "OutputTokenExceededError", "ContextWindowExceededError", "AgentSafetyRefusalError"}
NEVER_REACHED_THE_MODEL = {"SandboxBuildFailedError", "EnvironmentStartTimeoutError", "AgentSetupTimeoutError", "ModelNeverAnswered"}


class Stop(Exception):
    """The round cannot go on. What was measured so far is saved."""


@dataclass(frozen=True)
class Agent:
    """One calibration pair: a harness, a pinned model, and its route.

    ``key`` is the pair's identity everywhere attempts are counted,
    stopped, or reported; ``name`` alone does not identify a pair
    (two pairs run the ``pi`` harness). ``billing`` decides the spend
    guard: a ``prepaid`` pair's recorded cost is real money charged
    per run and counts against the limit, a ``subscription`` pair's
    reported cost is nominal and does not. ``reasoning_effort`` is
    pinned explicitly for every pair — ``medium`` is each harness's
    documented default for these models, so pinning it declares the
    bundle without changing it; the level name is calibrated per
    harness/model, so equal labels are a declaration, not proof of
    equal reasoning tokens.
    """

    key: str
    name: str
    model: str
    version: str
    hosts: list[str]
    secrets: dict[str, str]  # variable the agent reads -> name in the vault
    billing: str  # "prepaid" (guarded) or "subscription" (nominal cost)
    reasoning_effort: str = "medium"
    extra: list[str] = field(default_factory=list)
    # Generic label of a frozen custom-surface snapshot (#111/#114),
    # or None for a clean upstream surface. The snapshot tarball is
    # surface-snapshots/<label>.tgz in the task repository (outside
    # version control); only the label and its digest ever reach
    # evidence or this repository.
    surface: str | None = None

    @property
    def options(self) -> list[str]:
        return ["--agent-kwarg", f"version={self.version}",
                "--agent-kwarg", f"reasoning_effort={self.reasoning_effort}",
                *self.extra]

    def surface_options(self, digest: str) -> list[str]:
        """Agent kwargs naming the frozen snapshot, digest included.

        Recorded verbatim in the run's command, so evidence carries
        exactly which snapshot a surface attempt ran.
        """
        assert self.surface is not None
        return ["--agent-kwarg", f"surface_label={self.surface}",
                "--agent-kwarg", f"surface_tarball={surface.tarball_path(self.surface)}",
                "--agent-kwarg", f"surface_digest={digest}"]

    def matches(self, run: Run) -> bool:
        """Whether a saved run is this pair's attempt.

        Harbor records the harness name and the provider/model it ran;
        that pair of fields is the evidence-side identity. A run with
        no recorded model matches no pair and counts for none, rather
        than being guessed into one of two same-harness pairs.

        Surface pairs share (agent, model) with the clean Pi + Sonnet
        pair by design — only the surface changes — so their identity
        also requires the surface label in the recorded command, and
        the clean pair refuses any run that carries one.
        """
        if run.agent != self.name or run.model != self.model:
            return False
        return _commanded_surface(run) == self.surface


CLAUDE = Agent("claude-code+claude-sonnet-5-6", "claude-code",
               "anthropic/claude-sonnet-5-6", "2.1.358", ["api.anthropic.com"],
               {"CLAUDE_CODE_OAUTH_TOKEN": os.environ.get("ORL_CLAUDE_VAULT_NAME", "AGENT_REPLAY_EVALS_CLAUDE_TOKEN")},
               billing="subscription")
# Harbor does not know Radius, so it needs to be told to hand the key over. It keeps the ${...} form in its records.
PI_DEEPSEEK = Agent("pi+deepseek-v4.1-flash", "pi", "radius/deepseek-v4.1-flash",
                    "1.12.0", ["radius.pi.dev"],
                    {"RADIUS_API_KEY": os.environ.get("ORL_RADIUS_VAULT_NAME", "AGENT_REPLAY_EVALS_RADIUS_KEY")},
                    billing="prepaid",
                    extra=["--agent-env", "RADIUS_API_KEY=${RADIUS_API_KEY}"])
# The third cell of the L (#110): the same Sonnet model as the Claude
# Code pair, inside Pi. Pi's anthropic provider is the pinnable route
# (model id in Pi's shipped catalog, api.anthropic.com); the Radius
# catalog is dynamic and account-overlaid, so a Radius Sonnet id could
# not be pinned or declared honestly from public evidence. The piloted
# route authenticates with an Anthropic subscription OAuth credential
# (#116), not an API key: a flat subscription pays, like the Claude
# Code pair, so the reported cost is nominal and the prepaid spend
# guard does not charge it. Pi reads the credential from
# ANTHROPIC_API_KEY; the vault entry keeps its #110 name so existing
# vaults keep working, but its contents are the subscription
# credential, which the Radius key does not substitute.
PI_SONNET = Agent("pi+claude-sonnet-5-6", "pi", "anthropic/claude-sonnet-5-6",
                  "1.12.0", ["api.anthropic.com"],
                  {"ANTHROPIC_API_KEY": os.environ.get("ORL_ANTHROPIC_VAULT_NAME", "AGENT_REPLAY_EVALS_ANTHROPIC_KEY")},
                  billing="subscription",
                  extra=["--agent-env", "ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY}"])
PI = PI_DEEPSEEK  # the original Pi pair, kept for existing imports
AGENTS = [CLAUDE, PI_DEEPSEEK, PI_SONNET]

# The surface rows (#111/#114): the clean Pi + Sonnet cell with only
# the surface changed — same Pi pin, model, subscription OAuth route,
# and reasoning effort. PI_OFFLINE disables Pi's startup version and
# model-catalog network requests: the surface's packages are frozen
# inside the snapshot, and the trial's egress allowlist (the model
# host only) would refuse those requests anyway, so this declares
# the row's network shape instead of letting it fail noisily. The
# pairs are opt-in by key and never join the default round; a
# missing snapshot tarball stops the round before any spend.
def _surface_pair(key: str, label: str) -> Agent:
    return Agent(key, "pi", PI_SONNET.model, PI_SONNET.version,
                 list(PI_SONNET.hosts), dict(PI_SONNET.secrets),
                 billing=PI_SONNET.billing,
                 extra=[*PI_SONNET.extra, "--agent-env", "PI_OFFLINE=1"],
                 surface=label)


PI_SONNET_CUSTOM = _surface_pair(
    "pi+claude-sonnet-5-6+custom-surface", "custom-surface")
PI_SONNET_PRUNED = _surface_pair(
    "pi+claude-sonnet-5-6+pruned-custom-surface", "pruned-custom-surface")
SURFACE_AGENTS = [PI_SONNET_CUSTOM, PI_SONNET_PRUNED]
# Every pair evidence may contain: matching, billing, and --agent
# selection consider all of them; the default round stays AGENTS.
ALL_AGENTS = [*AGENTS, *SURFACE_AGENTS]


def _commanded_surface(run: Run) -> str | None:
    """The surface label a run's recorded command names, if any."""
    for arg in run.command or []:
        if arg.startswith("surface_label="):
            return arg.removeprefix("surface_label=")
    return None


def _commanded_digest(run: Run) -> str | None:
    """The snapshot digest a run's recorded command names, if any."""
    for arg in run.command or []:
        if arg.startswith("surface_digest="):
            return arg.removeprefix("surface_digest=")
    return None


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
    """The guards assume 2 or 3 pairs x 3 scored attempts, calibrate phase.

    Any other shape (a single-pair subset, --attempts other than 3, the
    pilot phase) runs fixed attempts and reports per-pair counts only.
    """
    return phase == "calibrate" and attempts == GUARD_ATTEMPTS \
        and len(agents) in GUARD_PAIR_COUNTS \
        and len({a.key for a in agents}) == len(agents)


def _split(per_agent: Mapping[str, tuple[int, int]]) -> bool:
    counts = list(per_agent.values())
    return any(passed == scored > 0 for passed, scored in counts) \
        and any(passed == 0 and scored > 0 for passed, scored in counts)


def guard_decision(per_agent: Mapping[str, tuple[int, int]]) -> GuardDecision | None:
    """The guard stop for per-agent (passed, scored) counts, or None.

    Exactly one stop point exists: the floor prefix (2+2 for two
    pairs, 2+2+2 for three). Below the floor (any pair under 2
    scored, however mixed) nothing is decided; past it (any pair over
    2, e.g. a resumed 3+1 or 3+2+2) the point has passed and the task
    runs to the full attempts — there is no later stop. Infra
    attempts are never in these counts: scored means pass or fail.
    The band is pooled across pairs, with per-pair counts reported
    alongside (docs/METHODOLOGY.md section 5).
    """
    if len(per_agent) not in GUARD_PAIR_COUNTS:
        return None
    if any(not 0 <= passed <= scored for passed, scored in per_agent.values()):
        raise ValueError(f"passed must be within scored: {dict(per_agent)}")
    if any(scored != GUARD_FLOOR for _, scored in per_agent.values()):
        return None
    passed = sum(p for p, _ in per_agent.values())
    if passed == 0:
        # Only a candidate until the human Same-Wall Check concludes.
        return GuardDecision("hard-candidate-threshold", "out-of-band-hard-candidate", False)
    if passed == len(per_agent) * GUARD_FLOOR:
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

    Each task maps its 2 or 3 pairs to their 3 scored outcomes
    ("pass" / "fail"; infra never counts and is rejected here rather
    than silently dropped). Attempts are interleaved round-robin and
    the guard is evaluated after each scored attempt, exactly as a
    live adaptive round schedules them, so the saving reported is the
    mechanism's.
    """
    tasks = fixed = adaptive = 0
    reasons: dict[str, int] = {}
    for sequence in sequences:
        if len(sequence) not in GUARD_PAIR_COUNTS or any(
                len(outcomes) != GUARD_ATTEMPTS for outcomes in sequence.values()):
            raise ValueError("each task needs 2 or 3 pairs x 3 scored outcomes")
        if any(outcome not in ("pass", "fail") for outcomes in sequence.values()
               for outcome in outcomes):
            raise ValueError('outcomes must be "pass" or "fail"; infra attempts never count')
        tasks += 1
        fixed += len(sequence) * GUARD_ATTEMPTS
        counts = {agent: (0, 0) for agent in sequence}
        decision = None
        for index in range(GUARD_FLOOR):
            for agent, outcomes in sequence.items():
                passed, scored = counts[agent]
                counts[agent] = (passed + (outcomes[index] == "pass"), scored + 1)
                adaptive += 1
                decision = guard_decision(counts)
        # At the floor prefix every outcome stops: mixed, all-pass,
        # or all-fail.
        assert decision is not None
        reasons[decision.reason] = reasons.get(decision.reason, 0) + 1
    return AdaptiveSimulation(tasks, fixed, adaptive, fixed - adaptive, reasons)


def is_prepaid(run: Run) -> bool:
    """Whether a saved run's cost was real per-run money.

    Decided by the pair that ran it (its declared billing), not by
    the harness or model string alone: the two Pi pairs bill
    differently — Pi + DeepSeek is prepaid per run through Radius,
    Pi + Sonnet is nominal, paid by an Anthropic subscription (#116)
    like the Claude Code pair. A run matching no configured pair (a
    fork's pair, or evidence from before a pair was renamed) falls
    back conservatively: any Pi run counts, including one Harbor
    recorded under an unexpected model string, which may still be
    the prepaid Radius pair and have charged a prepaid account — as
    does any ``radius/``-routed run.
    """
    for agent in ALL_AGENTS:
        if agent.matches(run):
            return agent.billing == "prepaid"
    return run.agent == "pi" or (run.model or "").startswith("radius/")


def _charged(runs: list[Run]) -> list[float]:
    """Prepaid charges per run. A subscription pair reports a cost too, but a flat subscription pays for it."""
    costs = []
    for run in runs:
        if not is_prepaid(run) or run.failure in NEVER_REACHED_THE_MODEL:
            continue
        if run.cost_usd is None:
            raise Stop(f"{run.task}, {run.started_at}: a prepaid run "
                       f"({run.agent} + {run.model}) has no recorded cost")
        costs.append(run.cost_usd)
    return costs


def spent(runs: list[Run]) -> float:
    return sum(_charged(runs))


def _ssh(host: str, command: str) -> str:
    return subprocess.run([*bench.SSH, host, command], check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stdout


def containers() -> str:
    return _ssh(bench.HOST, "docker ps --format '{{.Names}}'").strip()


def host_memory_kb() -> int:
    if not PVE:  # ORL_PVE unset: skip the hypervisor memory check
        return MIN_HOST_KB
    return int(_ssh(PVE, "awk '/^MemAvailable/ {print $2}' /proc/meminfo"))


def vault(name: str) -> str:
    code = f"import sys; sys.path.insert(0, {str(VAULT)!r}); import secrets; sys.stdout.write(secrets.get_raw({name!r}))"
    # -X utf8: the child must also emit UTF-8, or a non-ASCII value
    # leaves it in the locale encoding and the decode above fails.
    value = subprocess.run([sys.executable, "-X", "utf8", "-c", code], check=True,
                           capture_output=True, text=True, encoding="utf-8").stdout.strip()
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


def _job_prefix(task: Path, agent: Agent, phase: str, digest: str) -> str:
    """Bench job prefix naming the pair, in job-name characters only.

    The pair key (``pi+claude-sonnet-5-6``) carries ``+`` and ``.``,
    which bench job names refuse; sanitised, it still separates the
    two Pi pairs' jobs, which the harness name alone never could.
    """
    tag = "".join(c if c.isalnum() else "-" for c in agent.key)
    return f"{task.name}-{phase}-{tag}-{digest[:12]}-"


def _pending_jobs(task: Path, agent: Agent, phase: str, digest: str) -> list[str]:
    left = bench.jobs(_job_prefix(task, agent, phase, digest))
    if not left and agent.key in ("claude-code+claude-sonnet-5-6",
                                   "pi+deepseek-v4.1-flash"):
        # A job started before pair keys existed (#110) is named by
        # harness alone; for these two pairs that name was unambiguous
        # (the only Pi pair then), so a cut round still collects it
        # instead of paying for the attempt twice.
        left = bench.jobs(f"{task.name}-{phase}-{agent.name}-{digest[:12]}-")
    return left


def _surface_digest(agent: Agent) -> str:
    """Digest of the pair's frozen snapshot tarball, or Stop.

    A surface row without its snapshot must not spend: there is no
    clean fallback, because scoring the clean surface under a
    surface pair's key would fabricate the delta being measured.
    """
    assert agent.surface is not None
    tarball = evidence.REPO / surface.tarball_path(agent.surface)
    if not tarball.is_file():
        raise Stop(f"{agent.key}: no frozen snapshot at "
                   f"{surface.tarball_path(agent.surface)}; freeze one "
                   f"before measuring this row (#111/#114)")
    return surface.digest_of(tarball)


def _attempt(task: Path, agent: Agent, phase: str, number: int, known: list[Run]) -> Run:
    digest = evidence.task_digest(task)
    prefix = _job_prefix(task, agent, phase, digest)
    left = _pending_jobs(task, agent, phase, digest)  # started by a round that was cut before it could collect the result
    if not left:
        _check_idle()
        bench.push(evidence.REPO)  # each time: a task may be edited while the round runs, and the digest is of the local files
    job = left[0] if left else f"{prefix}{datetime.now(UTC):%Y%m%d%H%M%S%f}"
    if agent.surface is None:
        command = harbor.command(Path("tasks") / task.name, agent.name, 1, job,
                                 agent.model, agent.hosts, agent.options)
    else:
        # Harbor loads the surface agent from the mirrored pipeline
        # (the job's working directory is the bench tree, so a
        # relative PYTHONPATH resolves there). The digest is taken
        # from the orchestrator's tarball — the same bytes push()
        # mirrors — and the agent on the bench refuses any other.
        command = ["env", "PYTHONPATH=pipeline", *harbor.command(
            Path("tasks") / task.name, surface.IMPORT_PATH, 1, job,
            agent.model, agent.hosts,
            [*agent.options, *agent.surface_options(_surface_digest(agent))])]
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
            raise bench.BenchError(f"{job} left {len(runs)} trials:\n{Path(temp, 'output.log').read_text(encoding='utf-8', errors='replace')[-3000:]}")
        run = replace(runs[0], attempt=number)
        # A round can be cut after saving the result and before discarding the job.
        if not any((r.task, r.agent, r.model, r.started_at)
                   == (run.task, run.agent, run.model, run.started_at) for r in known):
            evidence.save(run, trials[0], evidence.EVIDENCE)
            known.append(run)
    bench.discard(job)
    return run


def _commanded_pair(run: Run) -> str | None:
    """The pair a run's recorded command was configured for, if any.

    The command carries the harness (``-a``) and model (``-m``) the
    calibrator asked Harbor for, which identifies the intended pair
    even when Harbor recorded the result under different names. A
    surface pair's ``-a`` is the surface agent's import path and its
    identity is completed by the surface label: without it, the
    clean Pi + Sonnet pair and the surface pairs are the same
    command.
    """
    command = run.command or []

    def value(flag: str) -> str | None:
        return command[command.index(flag) + 1] if flag in command[:-1] else None

    for pair in ALL_AGENTS:
        harness = surface.IMPORT_PATH if pair.surface else pair.name
        if value("-a") == harness and value("-m") == pair.model \
                and _commanded_surface(run) == pair.surface:
            return pair.key
    return None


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
    for run in every:
        if (run.task, run.phase, run.task_digest) == (task.name, phase, digest) \
                and not agent.matches(run) and _commanded_pair(run) == agent.key:
            # An earlier invocation already spent an attempt on this
            # pair and Harbor recorded it under a different agent or
            # model, so it never counted. Spending again would repeat
            # the same configuration failure; a human fixes the
            # recording (or removes the quarantined evidence) first.
            raise Stop(f"{agent.key}: an earlier attempt was recorded as "
                       f"{run.agent} + {run.model}, not the configured "
                       f"pair; fix the recording before spending again")
    mine = [r for r in every if (r.task, r.phase, r.task_digest)
            == (task.name, phase, digest) and agent.matches(r)]
    done = sum(classify(r) != "infra" for r in mine)
    if done >= attempts:
        return None
    if agent.surface is not None and mine:
        # One row, one frozen snapshot: attempts already scored under
        # a different digest measured a different surface, and
        # topping the row up with the new tarball would blend two
        # surfaces into one number. A changed surface is a new row.
        frozen = _surface_digest(agent)
        if any(_commanded_digest(r) != frozen for r in mine):
            raise Stop(f"{agent.key}: earlier attempts ran a different "
                       f"surface snapshot digest than the tarball now "
                       f"present; a changed surface is a new row, not "
                       f"a resume")
    if agent.billing == "prepaid":
        # The guard covers every prepaid pair from one pool: before a
        # prepaid attempt, recorded prepaid spend plus the largest
        # single prepaid charge so far (either pair's — the next
        # attempt's charge is unknown, so the bound is conservative)
        # must stay within the limit.
        costs = _charged(every)
        if sum(costs) + max(costs, default=0) > limit_usd:
            raise Stop(f"one more run could cross the limit of US$ {limit_usd}: {sum(costs):.2f} spent")
    run = _attempt(task, agent, phase, len(mine) + 1, every)
    if not agent.matches(run):
        # The attempt is saved, but it does not count toward this
        # pair, so counting would loop spending attempts forever.
        # Harbor recording a different agent/model than configured is
        # a configuration break to fix, not a result to retry.
        raise Stop(f"{agent.key}: Harbor recorded {run.agent} + {run.model}, "
                   f"not the configured pair; stopping instead of "
                   f"re-spending attempts that never count")
    result = classify(run)
    print(f"{task.name:28} {agent.key:28} {done + 1}/{attempts} {result:5} {run.failure or ''} US$ {run.cost_usd}", flush=True)
    spent([run])  # stops here when the cost is missing
    if run.failure == "ApiUsageLimitError":
        raise Stop(f"{agent.key}: the quota is over, start again when it renews")
    key = (task.name, agent.key)
    infra[key] = infra.get(key, 0) + (result == "infra")
    if infra[key] > INFRA_REPEATS:
        raise Stop(f"{task.name}, {agent.key}: {infra[key]} infrastructure failures, the last one {run.failure}")
    return result


def _measure(task: Path, agent: Agent, phase: str, attempts: int, limit_usd: float,
             every: list[Run]) -> None:
    infra: dict[tuple[str, str], int] = {}
    while _attempt_once(task, agent, phase, attempts, limit_usd, every, infra) is not None:
        pass


def _counts(task: Path, agents: list[Agent], phase: str, digest: str,
            every: list[Run]) -> dict[str, tuple[int, int]]:
    """Per-pair (passed, scored) on this digest, keyed by pair key; infra never counts."""
    counts = {}
    for agent in agents:
        results = [classify(r) for r in every
                   if (r.task, r.phase, r.task_digest) == (task.name, phase, digest)
                   and agent.matches(r)]
        counts[agent.key] = (results.count("pass"), len(results) - results.count("infra"))
    return counts


def _record_stop(task: Path, phase: str, digest: str, decision: GuardDecision,
                 counts: dict[str, tuple[int, int]], stops: list[CalibrationStop]) -> CalibrationStop:
    scored = sum(s for _, s in counts.values())
    planned = len(counts) * GUARD_ATTEMPTS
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
    """Interleave pairs round-robin to the floor guard point; stop, or run full.

    The guard is evaluated before the next attempt is spent, which is
    after each scored attempt and also on resume at exactly the floor
    prefix (a round cut after the last floor attempt still stops
    instead of spending one more). Evidence already past the floor —
    a resumed 3+1, 3+2, 3+2+2, … — runs to the full attempts with no
    later stop, as the guards define. A recorded stop for this digest
    is never re-run; a changed digest has no record and restarts
    cleanly. Running with adaptive off afterwards is the way to spend
    the remaining attempts deliberately (e.g. a Same-Wall Check that
    came back unresolved).
    """
    infra: dict[tuple[str, str], int] = {}
    while True:
        digest = evidence.task_digest(task)
        counts = _counts(task, agents, phase, digest, every)
        # A stop is this set of pairs' decision on this digest:
        # another set's record (a fork that changed the pairs) never
        # stands in for it. Records written before pair keys existed
        # (#110) name pairs by harness; a legacy {claude-code, pi}
        # record is the original two-pair round and matches only that
        # exact set — Claude + Pi-Sonnet shares those harness names
        # but is a different measurement.
        recorded = next((s for s in stops if (s.task, s.phase, s.task_digest)
                         == (task.name, phase, digest)
                         and (set(s.per_agent) == {a.key for a in agents}
                              or (set(s.per_agent) == {"claude-code", "pi"}
                                  and {a.key for a in agents}
                                  == {CLAUDE.key, PI_DEEPSEEK.key}))), None)
        if all(scored >= GUARD_ATTEMPTS for _, scored in counts.values()):
            if recorded is None:
                _record_stop(task, phase, digest, _full_decision(counts), counts, stops)
            return
        if recorded is not None:
            return  # stopped earlier on this digest; resume does not re-run it
        # An attempt already started on the bench (a round cut before
        # collecting it) is collected first, whichever agent it belongs
        # to: stopping at the floor must not abandon a paid attempt or leave
        # its job on the bench. Collecting it may move the counts past
        # the guard point, and then the task runs full, as defined.
        pending = next((a for a in agents if counts[a.key][1] < GUARD_ATTEMPTS
                        and _pending_jobs(task, a, phase, digest)), None)
        if pending is not None:
            _attempt_once(task, pending, phase, GUARD_ATTEMPTS, limit_usd, every, infra)
            continue
        if decision := guard_decision(counts):
            _record_stop(task, phase, digest, decision, counts, stops)
            return
        # Fewest scored first (ties in pair order) is round-robin from
        # a fresh task, retries the same pair after an infra attempt
        # (counts unchanged), and fills the short pair past the point.
        agent = min(agents, key=lambda a: counts[a.key][1])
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
        print("adaptive stopping is off for this shape: the guards need "
              "2 or 3 pairs x 3 attempts in the calibrate phase "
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
    parser.add_argument("--agent", action="append", metavar="PAIR",
                        help="run only this pair (repeatable): one of "
                             + ", ".join(a.key for a in ALL_AGENTS)
                             + ". The surface pairs are opt-in this way "
                               "and never join the default round. A "
                               "harness name alone works only when it "
                               "names one pair; 'pi' is ambiguous now that "
                               "several pairs run Pi.")
    parser.add_argument("--prewarm", action="store_true",
                        help="build/warm every task image before the first attempt, "
                             "reported as setup, not attempt time (see orl prewarm)")
    parser.add_argument("--prewarm-parallel", type=int, default=None,
                        help="image builds sharing the bench at once with --prewarm "
                             "(default 2, or ORL_PREWARM_PARALLEL)")
    parser.add_argument("--adaptive", action=argparse.BooleanOptionalAction, default=None,
                        help="stop a task at the floor guard point (2 scored "
                             "attempts per pair) once its band is decided "
                             "(2 or 3 pairs x 3 attempts, calibrate phase only; "
                             "docs/METHODOLOGY.md section 5). "
                             "Or set ORL_CALIBRATE_ADAPTIVE=1. Default off.")
    args = parser.parse_args()
    if args.prewarm_parallel is not None and not args.prewarm:
        parser.error("--prewarm-parallel needs --prewarm")
    chosen = AGENTS
    if args.agent:
        chosen = []
        for wanted in args.agent:
            matches = [a for a in ALL_AGENTS if wanted in (a.key, a.name)]
            if len(matches) != 1:
                parser.error(f"--agent {wanted!r} does not name one pair; "
                             f"use a pair key: {', '.join(a.key for a in ALL_AGENTS)}")
            if matches[0] not in chosen:
                chosen.append(matches[0])
    try:
        run([evidence.REPO / "tasks" / t for t in args.tasks], args.attempts, phase=args.phase, agents=chosen,
            adaptive=_adaptive(args.adaptive),
            prewarm_first=args.prewarm, prewarm_parallel=args.prewarm_parallel)
    except Stop as stop:
        sys.exit(f"stopped: {stop}")


if __name__ == "__main__":
    main()
