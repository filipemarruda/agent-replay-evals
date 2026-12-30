import pytest

from orl import mine

GOOD = "a" * 40 + "\tfix(git): keep it (#1)\n\nM\tsrc/main/a.ts\nM\tsrc/main/a.test.ts\n"


def picked(text):
    return [c.commit[0] for c in mine.select(text.replace("\n\n", "\n"))]


def test_takes_a_small_tested_change():
    [found] = mine.select(GOOD)
    assert (found.kind, found.pull_request, found.sources, found.tests) == ("fix", 1, ["src/main/a.ts"], ["src/main/a.test.ts"])


@pytest.mark.parametrize("old, new", [
    ("M\tsrc/main/a.test.ts\n", ""),
    ("src/main/a.ts", "native/mac/a.tsx"),
    ("src/main/a.ts", "native/mac/a.swift"),
    ("fix(git)", "docs(git)"),
    ("M\tsrc/main/a.ts\n", "".join(f"M\tsrc/main/{n}.ts\n" for n in range(6))),
], ids=["no test", "interface", "native", "docs", "too many files"])
def test_leaves_out(old, new):
    assert picked(GOOD.replace(old, new)) == []


def test_reads_many_commits():
    assert picked(GOOD + "\n" + GOOD.replace("a" * 40, "b" * 40)) == ["a", "b"]


def test_a_narrower_path_filter_reproduces_the_orca_selection():
    import re
    orca = re.compile(r"^(src/(main|shared|cli|relay)|config/scripts)/.*\.[cm]?[jt]s$|^\.github/workflows/")
    renderer = GOOD.replace("src/main/a.ts", "src/renderer/a.tsx")
    assert mine.select(renderer.replace("\n\n", "\n"))  # generic default accepts it
    assert mine.select(renderer.replace("\n\n", "\n"), path_filter=orca) == []


def test_python_commits_are_candidates_by_default():
    log = "c" * 40 + "\tfix(api): keep it (#2)\nM\tsrc/api.py\nM\tsrc/test_api.py\n"
    [found] = mine.select(log)
    assert found.sources == ["src/api.py"] and found.tests == ["src/test_api.py"]


def test_java_commits_are_candidates_by_default():
    # Validation matrix (#30): *Test.java is the Java test convention; the
    # default test pattern used to miss it, so Java mining found nothing
    # even where the source layout and subjects already matched.
    log = ("e" * 40 + "\tfix(json): keep it (#3)\n"
           "M\tsrc/main/java/com/example/Writer.java\n"
           "M\tsrc/test/java/com/example/WriterTest.java\n")
    [found] = mine.select(log)
    assert found.sources == ["src/main/java/com/example/Writer.java"]
    assert found.tests == ["src/test/java/com/example/WriterTest.java"]


def test_python_package_layout_with_separate_tests_tree():
    # Second case study (HTTPX): package at repo root, tests under tests/,
    # subjects without a conventional-commit prefix.
    import re
    log = "d" * 40 + "\tFix client timeout handling (#3116)\nM\thttpx/_client.py\nM\ttests/test_client.py\n"
    [found] = mine.select(
        log,
        path_filter=re.compile(r"^httpx/.*\.py$"),
        subject_pattern=re.compile(r"^.*\(#(\d+)\)$"),
    )
    assert found.kind == "change" and found.pull_request == 3116
    assert found.sources == ["httpx/_client.py"] and found.tests == ["tests/test_client.py"]


def test_cli_dispatches_to_mine(tmp_path, capsys, monkeypatch):
    for var in ("ORL_PATH_FILTER", "ORL_TEST_PATTERN", "ORL_SUBJECT_PATTERN"):
        monkeypatch.delenv(var, raising=False)
    import subprocess
    from orl import cli
    repo = tmp_path / "target"
    repo.mkdir()
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "PATH": "/usr/bin:/bin"}
    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True)
    git("init", "-q")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("x = 1\n")
    (repo / "src" / "test_a.py").write_text("def test_a():\n    assert True\n")
    git("add", "-A")
    git("commit", "-q", "-m", "fix: keep it (#7)")
    cli.main(["mine", str(repo)])
    assert "#7" in capsys.readouterr().out
    cli.main(["--help"])
    assert "mine" in capsys.readouterr().out


def test_a_deleted_test_file_does_not_make_a_candidate():
    # Scaffold cannot copy a deleted suite, so a commit whose only test
    # change is a deletion would scaffold empty suites (which grade 1).
    log = ("f" * 40 + "\tfix(json): keep it (#4)\n"
           "M\tsrc/main/java/com/example/Writer.java\n"
           "D\tsrc/test/java/com/example/WriterTest.java\n")
    assert mine.select(log) == []
