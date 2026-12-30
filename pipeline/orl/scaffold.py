"""Starts a task from a commit: images, golden patch, the commit's tests and task.toml."""

import fnmatch
import json
import shutil
import subprocess
import sys
from pathlib import Path

from orl.evidence import REPO
from orl.target import Target

VERIFIER = REPO / "pipeline" / "verifier"
sys.path.insert(0, str(VERIFIER))
from grade import NOT_SOURCES  # noqa: E402

# Both images start with the same instructions, so the bench builds and stores them once.
BASE = """\
FROM {base_image}

ENV CI=1 COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable 2>/dev/null || true; install -d -o {app_user} -g {app_user} /app
USER {app_user}
WORKDIR /app

# The tree of the parent commit in a new repository: no later history, no remote.
RUN git config --global user.name dev && git config --global user.email dev@example.com \\
 && git config --global init.defaultBranch main && git config --global advice.detachedHead false \\
 && git init -q . \\
 && git fetch -q --depth 1 {repo_url} {parent} \\
 && git checkout -q FETCH_HEAD \\
 && rm -rf .git \\
 && git init -q . && git add -A && git commit -q -m "Initial commit"

RUN {install_command}
"""

# Harbor empties an artifact's folder in the verifier before filling it. Collecting through
# another path keeps the verifier's own /app clean.
AGENT_IMAGE = """
USER root
RUN mkdir /submission && cd /submission && for root in {roots}; do ln -s /app/$root $root; done
USER {app_user}
"""

VERIFIER_IMAGE = """
USER root
COPY . /tests
# The tests run as a user that owns nothing in /app; the target may need a
# writable scratch dir for its test runner (see Target.verifier_setup).
RUN chmod -R go-rwx /tests && {verifier_setup}
"""

TOML = """\
schema_version = "1.4"
artifacts = [
{artifacts}
]

[task]
name = "{namespace}/{name}"

[metadata]
type = "TODO"
difficulty = "TODO"
repo = "{repo_url}"
commit = "{commit}"
parent = "{parent}"
pull_request = "TODO"

[environment]
network_mode = "public"
build_timeout_sec = 1800
cpus = 4
memory_mb = 5120

[agent]
network_mode = "no-network"
timeout_sec = 1800

[verifier]
environment_mode = "separate"
timeout_sec = 1500

# Only to tell the author what the agent touched outside the accepted folders.
[[verifier.collect]]
command = "git -C /app status --porcelain > /logs/artifacts/git-status.txt"

[verifier.environment]
network_mode = "no-network"
build_timeout_sec = 1800
cpus = 4
memory_mb = 5120
"""


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def is_source(name: str, sources: list[str]) -> bool:
    return (any(fnmatch.fnmatchcase(name, p) for p in sources)
            and not any(fnmatch.fnmatchcase(name, p) for p in NOT_SOURCES))


def sync_verifier(task: Path) -> None:
    for name in ("grade.py", "test.sh"):
        shutil.copy(VERIFIER / name, task / "tests" / name)


def common_cheats(task: Path, target: str, test: str) -> None:
    """The attacks that every task must resist. `target` is a source the tests load; `test`, one of the tests."""
    for template in sorted((REPO / "pipeline/cheats").glob("*.sh")):
        script = task / "cheats" / template.stem / "solve.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(template.read_text().replace("@TARGET@", target).replace("@TEST@", test))
        script.chmod(0o755)


def create(name: str, commit: str, parent: str, sources: list[str], repo: Path, tasks: Path = REPO / "tasks",
           target: Target | None = None) -> Path:
    """Files written by hand later (task.toml, expected.json) are kept if they exist."""
    commit, parent = (_git(repo, "rev-parse", f"{c}^{{commit}}").decode().strip() for c in (commit, parent))
    roots = sorted({p.split("/")[0] for p in sources})
    task = tasks / name
    for folder in ("environment", "solution", "tests"):
        (task / folder).mkdir(parents=True, exist_ok=True)

    target = target or Target.from_env()
    base = BASE.format(parent=parent, base_image=target.base_image, app_user=target.app_user,
                       repo_url=target.repo_url, install_command=target.install_command)
    (task / "environment/Dockerfile").write_text(
        base + AGENT_IMAGE.format(roots=" ".join(roots), app_user=target.app_user))
    (task / "tests/Dockerfile").write_text(base + VERIFIER_IMAGE.format(verifier_setup=target.verifier_setup))
    sync_verifier(task)

    changed = _git(repo, "diff", "--name-only", "--no-renames", parent, commit).decode().split()
    code = [f for f in changed if is_source(f, sources)]
    if not code:
        raise ValueError(f"{commit} changes nothing that matches {sources}")
    (task / "solution/golden.patch").write_bytes(_git(repo, "diff", "--binary", "--full-index", "--no-renames", parent, commit, "--", *code))
    solve = task / "solution/solve.sh"
    solve.write_text('#!/usr/bin/env bash\nset -e\ncd /app\ngit apply --verbose "$(dirname "$0")/golden.patch"\n')
    solve.chmod(0o755)

    kept = _git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=d", parent, commit).decode().split()
    suites = [f for f in kept if any(fnmatch.fnmatchcase(f, p) for p in
              ("*.test.*", "*.spec.*", "*/test_*.py", "test_*.py", "*_test.py"))]
    for file in suites:
        path = task / "tests/suites" / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_git(repo, "show", f"{commit}:{file}"))

    if not (task / "tests/expected.json").exists():
        (task / "tests/expected.json").write_text(json.dumps({
            "roots": roots, "sources": sources,
            "suites": [{"file": f, "tests": [], "fixed": []} for f in suites],
            # Test-runner command/env for the verifier; adjust per target.
            "runner": {"command": ["node", "node_modules/vitest/vitest.mjs", "run",
                                   "--reporter=default", "--reporter=json",
                                   "--outputFile.json={report}", "{files}"],
                       "env": {}},
            "probes": [], "structure": []}, indent=2) + "\n")
    if not (task / "task.toml").exists():
        excludes = ", ".join(json.dumps(e) for e in target.artifact_excludes)
        artifacts = "\n".join(
            f'  {{ source = "/submission/{r}", exclude = [{excludes}] }},' for r in roots)
        (task / "task.toml").write_text(TOML.format(name=name, commit=commit, parent=parent,
                                                   artifacts=artifacts, namespace=target.namespace,
                                                   repo_url=target.repo_url))
    return task
