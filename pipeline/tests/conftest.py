import subprocess
from types import SimpleNamespace

import pytest

from orl import bench


@pytest.fixture
def task_dir(tmp_path):
    task = tmp_path / "a-task"
    for name in ("instruction.md", "task.toml", "environment/Dockerfile", "tests/test.sh",
                 "solution/golden.patch", "cheats/one/solve.sh", "AUTHORING.md"):
        path = task / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    return task


@pytest.fixture
def fake_ssh(monkeypatch):
    """Records the last ssh call; `replies` holds (exit code, stdout) in order."""
    seen = SimpleNamespace(argv=[], stdin="", replies=[], calls=0)

    def run(argv, input=None, **_):
        seen.argv, seen.stdin, seen.calls = argv, input or "", seen.calls + 1
        code, out = seen.replies.pop(0) if seen.replies else (0, "")
        return subprocess.CompletedProcess(argv, code, out, "")

    monkeypatch.setattr(bench.subprocess, "run", run)
    monkeypatch.setattr(bench.shutil, "which", lambda _: "/usr/bin/rsync")
    monkeypatch.setattr(bench.time, "sleep", lambda _: None)
    return seen
