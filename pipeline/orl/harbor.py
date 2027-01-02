"""Builds Harbor's command line and reads what it leaves behind."""

import json
from datetime import datetime
from pathlib import Path

from orl.evidence import Run

VERSION = "0.32.0"

# Harbor 0.32.0's result.json carries a TimingInfo (started_at /
# finished_at) per phase: environment_setup, agent_setup,
# agent_execution and verifier (harbor/models/trial/result.py). The
# verifier span starts before the separate verifier environment is
# created and ends after test.sh returns, so environment start and
# submission upload are inside it, not in the agent→verifier gap.
_PHASES = ("environment_setup", "agent_setup", "agent_execution", "verifier")
# The verifier's own markers (grade.py writes verifier/timing.json in
# the trial folder, which evidence.save copies with the trial).
_GRADE_MARKS = ("grade_started_at", "submission_taken_at", "suites_ready_at",
                "first_runner_started_at", "grade_finished_at")


def command(task: Path, agent: str, attempts: int, job: str,
            model: str | None = None, hosts: list[str] | None = None,
            options: list[str] | None = None) -> list[str]:
    """Trials land in jobs/<job>/harbor, inside the folder the bench keeps for the job."""
    # as_posix, not str: this argv runs on the bench (Linux), but the
    # orchestrator building it may be Windows, where str(Path) joins
    # with backslashes Harbor cannot resolve there (#118).
    argv = ["uvx", "--from", f"harbor=={VERSION}", "harbor", "run",
            "-p", task.as_posix(), "-a", agent, "-k", str(attempts), "-n", "1", "--max-retries", "0",
            # Images are content-addressed by Harbor (tag = hash of the
            # environment/ or tests/ folder), so variants of a task, which
            # share those folders byte for byte, reuse the built image and
            # its layer cache instead of paying the install again. Pin that
            # down: never force a rebuild (#75).
            "--no-force-build",
            "--jobs-dir", f"jobs/{job}", "--job-name", "harbor", "--yes"]
    if model:
        argv += ["-m", model]
    for host in hosts or []:
        argv += ["--allow-agent-host", host]
    return argv + (options or [])


def _trials(job_dir: Path) -> list[tuple[Path, dict]]:
    """(trial folder, parsed result.json), oldest first, each parsed once."""
    found = [(p.parent, json.loads(p.read_text(encoding="utf-8"))) for p in job_dir.glob("*/result.json")]
    return sorted(found, key=lambda item: item[1]["started_at"])


def trial_dirs(job_dir: Path) -> list[Path]:
    """Oldest first, the order of read_trials."""
    return [folder for folder, _trial in _trials(job_dir)]


def _instant(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _timing(folder: Path, trial: dict) -> dict[str, str] | None:
    """Phase boundaries for evidence (#82); None when Harbor recorded none.

    Grade markers are read from the trial's verifier/timing.json. That
    folder is bind-mounted into the agent container too, so a marker is
    only believed inside the trial's own window and not before the
    verifier phase Harbor recorded: a file the agent planted to fake a
    small gap falls outside and is dropped, and grade.py overwrites
    the file when it actually runs.
    """
    timing: dict[str, str] = {}
    for phase in _PHASES:
        span = trial.get(phase) or {}
        for edge in ("started_at", "finished_at"):
            if isinstance(span.get(edge), str) and _instant(span[edge]) is not None:
                timing[f"{phase}_{edge}"] = span[edge]
    try:
        marks = json.loads((folder / "verifier/timing.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marks = {}
    if isinstance(marks, dict) and "verifier_started_at" in timing:
        # Without Harbor's verifier boundary there is nothing to check
        # a marker against, so none is believed.
        floor = _instant(timing["verifier_started_at"])
        ceiling = _instant(trial.get("finished_at"))
        for name in _GRADE_MARKS:
            at = _instant(marks.get(name))
            if at is not None and floor is not None and at >= floor \
                    and (ceiling is None or at <= ceiling):
                timing[name] = marks[name]
    return timing or None


def _outage(trial_dir: Path, trial: dict) -> str | None:
    """The model's service failed and the agent stopped there. The grade would say nothing about the agent."""
    result = trial["agent_result"] or {}
    if trial["agent_info"].get("model_info") and result.get("n_input_tokens") == result.get("n_output_tokens") == 0:
        return "ModelNeverAnswered"
    log = trial_dir / "agent/pi.txt"
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.exists() else []
    retries = [json.loads(line) for line in lines if line.startswith("{") and '"auto_retry_end"' in line[:40]]
    return "ModelUnavailable" if retries and not retries[-1]["success"] else None


def read_trials(job_dir: Path, *, phase: str, task_digest: str, command: list[str],
                variant_digest: str | None = None) -> list[Run]:
    runs = []
    for attempt, (folder, trial) in enumerate(_trials(job_dir), 1):
        failure = (trial["exception_info"] or {}).get("exception_type") or _outage(folder, trial)
        reward = ((trial["verifier_result"] or {}).get("rewards") or {}).get("reward")
        if failure is None and reward is None:
            failure = "NoReward"
        info = trial["agent_info"]
        model = info.get("model_info")
        runs.append(Run(
            task=trial["task_name"].split("/")[-1], phase=phase, attempt=attempt,
            agent=info["name"], agent_version=info["version"],
            model="/".join(filter(None, (model.get("provider"), model["name"]))) if model else None,
            harbor_version=VERSION, task_digest=task_digest, command=command,
            started_at=trial["started_at"], finished_at=trial["finished_at"],
            reward=None if failure else float(reward), failure=failure,
            cost_usd=(trial["agent_result"] or {}).get("cost_usd"),
            input_tokens=(trial["agent_result"] or {}).get("n_input_tokens"),
            cache_tokens=(trial["agent_result"] or {}).get("n_cache_tokens"),
            output_tokens=(trial["agent_result"] or {}).get("n_output_tokens"),
            variant_digest=variant_digest,
            timing=_timing(folder, trial),
        ))
    return runs
