"""End-to-end: fixture git history -> mine -> scaffold -> validation plan.

No Docker, no network, no private material: the fixture repository is
created inside the test with a controlled history (a buggy commit, noise
commits, and one small tested fix that should be the only candidate).
"""

import json
import os
import subprocess
from pathlib import Path

from orl import mine, scaffold, validate

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, env=ENV,
                          capture_output=True, text=True).stdout.strip()


def commit(repo: Path, files: dict[str, str], subject: str) -> str:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", subject)
    return git(repo, "rev-parse", "HEAD")


def fixture_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "target"
    repo.mkdir()
    git(repo, "init", "-q")
    # The bug: discount can go negative.
    commit(repo, {
        "src/pricing.py": "def total(price, discount):\n    return price - discount\n",
        "src/test_pricing.py": "from pricing import total\n\n\ndef test_total():\n    assert total(10, 3) == 7\n",
    }, "Initial pricing")
    # Noise: docs-only and untested changes are not candidates.
    commit(repo, {"README.md": "# fixture\n"}, "docs: readme (#2)")
    commit(repo, {"src/pricing.py": "def total(price, discount):\n    # TODO clamp\n    return price - discount\n"},
           "refactor: comment (#3)")
    # The fix: small, tested, conventional subject with PR reference.
    fix = commit(repo, {
        "src/pricing.py": "def total(price, discount):\n    return max(0, price - discount)\n",
        "src/test_pricing.py": (
            "from pricing import total\n\n\ndef test_total():\n    assert total(10, 3) == 7\n\n\n"
            "def test_total_never_negative():\n    assert total(5, 9) == 0\n"),
    }, "fix(pricing): clamp total at zero (#4)")
    # Noise after the fix: a wide change touching too many sources.
    commit(repo, {f"src/mod{n}.py": f"x = {n}\n" for n in range(7)} |
           {"src/test_pricing.py": "from pricing import total\n"}, "refactor: split modules (#5)")
    return repo, fix


def test_mine_scaffold_validate_end_to_end(tmp_path):
    repo, fix = fixture_repo(tmp_path)

    log = subprocess.run(
        ["git", "-C", str(repo), "log", "--no-merges", "--no-renames",
         "--name-status", "--format=%H%x09%s"],
        check=True, capture_output=True, text=True).stdout
    candidates = mine.select(log)
    assert [c.commit for c in candidates] == [fix], "the tested fix ranks first and alone"
    candidate = candidates[0]
    assert (candidate.kind, candidate.pull_request) == ("fix", 4)
    assert candidate.sources == ["src/pricing.py"]
    assert candidate.tests == ["src/test_pricing.py"]

    tasks = tmp_path / "tasks"
    task = scaffold.create(
        name="fixture-clamp", commit=fix, parent=f"{fix}^",
        sources=["src/*.py"], repo=repo, tasks=tasks)
    assert (task / "environment" / "Dockerfile").exists()
    assert (task / "tests" / "Dockerfile").exists()
    golden = (task / "solution" / "golden.patch").read_text()
    assert "max(0, price - discount)" in golden
    assert (task / "solution" / "solve.sh").stat().st_mode & 0o111
    expected = json.loads((task / "tests" / "expected.json").read_text())
    assert expected["roots"] == ["src"]
    assert [s["file"] for s in expected["suites"]] == ["src/test_pricing.py"]
    # Python suites scaffold a pytest runner, not the Vitest default (#27).
    assert expected["runner"]["command"][:3] == ["python", "-m", "pytest"]
    assert "test_total_never_negative" in (
        task / "tests" / "suites" / "src" / "test_pricing.py").read_text()
    assert "fixture-clamp" in (task / "task.toml").read_text()

    # Author the remaining pieces validation requires, then check the plan
    # (the gates themselves run on the Docker bench, not here).
    alternative = task / "alternative"
    alternative.mkdir()
    (alternative / "solve.sh").write_text(
        "#!/usr/bin/env bash\nset -e\ncd /app\n"
        "python3 - <<'EOF'\nimport pathlib\np = pathlib.Path('src/pricing.py')\n"
        "p.write_text(p.read_text().replace('return price - discount',\n"
        "                                   'result = price - discount\\n    return result if result > 0 else 0'))\nEOF\n")
    (alternative / "solve.sh").chmod(0o755)
    scaffold.common_cheats(task, "src/pricing.py", "src/test_pricing.py")

    plan = validate.plan(task)
    by_name = {name: expected for name, _agent, expected, _attempts, _folder in plan}
    assert by_name["nop"] == 0
    assert by_name["oracle"] == 1
    assert by_name["alternative"] == 1
    cheats = [expected for name, expected in by_name.items() if name.startswith("cheat-")]
    assert len(cheats) >= 5 and all(expected == 0 for expected in cheats)
