"""Runs jobs on the shared Docker bench, detached from the SSH session."""

import os
import re
import shlex
import subprocess
import time
from pathlib import Path

HOST = os.environ.get("ORL_BENCH", "bench@bench.example.com")  # set ORL_BENCH=user@your-docker-host
PROJECT = "/srv/projects/agent-replay-evals"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15"]
CONNECTION_LOST = 255
MAX_LOST_CONNECTIONS = 60

# $1 job, $2 flock mode, then the command. The secrets arrive on stdin and live in
# tmpfs until the job reads them, so they are in no argument list and on no disk.
START = f"""
set -Eeu
umask 077
export XDG_RUNTIME_DIR=/run/user/$(id -u)
job=$1; mode=$2; shift 2
mkdir -p {PROJECT}/jobs
mkdir {PROJECT}/jobs/$job
trap 'rm -rf "$XDG_RUNTIME_DIR/$job.env" {PROJECT}/jobs/$job' ERR
cat > $XDG_RUNTIME_DIR/$job.env
systemd-run --user --quiet --collect --expand-environment=no --unit=$job --working-directory={PROJECT} \\
  bash -c '
    env=$XDG_RUNTIME_DIR/$1.env; out=jobs/$1; mode=$2; shift 2
    set -a; . "$env"; set +a; rm -f "$env"
    flock $mode /srv/bench.lock "$@" > $out/output.log 2>&1
    echo $? > $out/exit.tmp; mv $out/exit.tmp $out/exit
  ' job $job $mode "$@"
"""

STATE = f"""
export XDG_RUNTIME_DIR=/run/user/$(id -u)
done={PROJECT}/jobs/$1/exit
if systemctl --user --quiet is-active $1; then echo running
elif [ -s $done ]; then echo "exit $(cat $done)"
else echo gone; fi
"""


class BenchError(Exception):
    pass


def _ssh(script: str, args: list[str], stdin: str = "") -> subprocess.CompletedProcess:
    remote = shlex.join(["bash", "-c", script, "bench", *args])
    return subprocess.run([*SSH, HOST, remote], input=stdin, capture_output=True, text=True)


def _check_name(job: str) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", job):
        raise ValueError(f"bad job name: {job!r}")


def push(repo: Path) -> None:
    """Mirrors the repository, leaving the bench's own job folders alone."""
    skip = [f"--exclude={name}" for name in ("/jobs", "/evidence", "/tasks/*/AUTHORING.md", ".git", ".venv", ".superpowers", "__pycache__", ".pytest_cache")]
    subprocess.run(["rsync", "-a", "--delete", *skip, "-e", shlex.join(SSH), f"{repo}/", f"{HOST}:{PROJECT}/"], check=True)


def start(job: str, argv: list[str], secrets: dict[str, str], measure: bool = False) -> None:
    """`measure` takes the bench alone; other jobs share it with each other."""
    _check_name(job)
    env = "".join(f"{name}={shlex.quote(value)}\n" for name, value in secrets.items())
    done = _ssh(START, [job, "-x" if measure else "-s", *argv], env)
    if done.returncode:
        raise BenchError(f"{job} did not start (exit {done.returncode}): {done.stderr.strip()}")


def wait(job: str, every: float = 10) -> int:
    """Exit code of the job. A lost connection does not stop it, so keep asking."""
    _check_name(job)
    lost = 0
    while True:
        done = _ssh(STATE, [job])
        if done.returncode == CONNECTION_LOST and lost < MAX_LOST_CONNECTIONS:
            lost += 1
        elif done.returncode:
            raise BenchError(f"cannot read the state of {job}: {done.stderr.strip()}")
        elif done.stdout.startswith("exit "):
            return int(done.stdout.split()[1])
        elif done.stdout.strip() != "running":
            raise BenchError(f"{job} ended without an exit code")
        else:
            lost = 0
        time.sleep(every)


def jobs(prefix: str) -> list[str]:
    """Names of the jobs still on the bench, oldest first when the names end in a time."""
    done = _ssh(f"ls -1 {PROJECT}/jobs", [])
    if done.returncode:
        raise BenchError(f"cannot list the jobs: {done.stderr.strip()}")
    return sorted(job for job in done.stdout.split() if job.startswith(prefix))


def fetch(job: str, dest: Path) -> None:
    """Leaves out the agent's whole source tree: the verifier keeps its diff."""
    _check_name(job)
    dest.mkdir(parents=True, exist_ok=True)
    subprocess.run(["rsync", "-a", "--exclude=/harbor/*/artifacts/submission", "-e", shlex.join(SSH), f"{HOST}:{PROJECT}/jobs/{job}/", f"{dest}/"], check=True)


def discard(job: str) -> None:
    _check_name(job)
    done = _ssh(f"rm -rf {PROJECT}/jobs/$1", [job])
    if done.returncode:
        raise BenchError(f"cannot remove {job}: {done.stderr.strip()}")
