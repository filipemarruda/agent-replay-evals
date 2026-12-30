"""Builds Harbor's command line and reads what it leaves behind."""

import json
from pathlib import Path

from orl.evidence import Run

VERSION = "0.32.0"


def command(task: Path, agent: str, attempts: int, job: str,
            model: str | None = None, hosts: list[str] | None = None,
            options: list[str] | None = None) -> list[str]:
    """Trials land in jobs/<job>/harbor, inside the folder the bench keeps for the job."""
    argv = ["uvx", "--from", f"harbor=={VERSION}", "harbor", "run",
            "-p", str(task), "-a", agent, "-k", str(attempts), "-n", "1", "--max-retries", "0",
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


def trial_dirs(job_dir: Path) -> list[Path]:
    """Oldest first, the order of read_trials."""
    found = [p.parent for p in job_dir.glob("*/result.json")]
    return sorted(found, key=lambda d: json.loads((d / "result.json").read_text())["started_at"])


def _outage(trial_dir: Path, trial: dict) -> str | None:
    """The model's service failed and the agent stopped there. The grade would say nothing about the agent."""
    result = trial["agent_result"] or {}
    if trial["agent_info"].get("model_info") and result.get("n_input_tokens") == result.get("n_output_tokens") == 0:
        return "ModelNeverAnswered"
    log = trial_dir / "agent/pi.txt"
    lines = log.read_text().splitlines() if log.exists() else []
    retries = [json.loads(line) for line in lines if line.startswith("{") and '"auto_retry_end"' in line[:40]]
    return "ModelUnavailable" if retries and not retries[-1]["success"] else None


def read_trials(job_dir: Path, *, phase: str, task_digest: str, command: list[str],
                variant_digest: str | None = None) -> list[Run]:
    trials = [(d, json.loads((d / "result.json").read_text())) for d in trial_dirs(job_dir)]
    runs = []
    for attempt, (folder, trial) in enumerate(trials, 1):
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
            variant_digest=variant_digest,
        ))
    return runs
