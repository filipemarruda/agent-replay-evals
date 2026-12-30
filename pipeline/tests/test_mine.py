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


@pytest.mark.parametrize("subject, kind, pull_request", [
    ("fix(git): keep it", "fix", None),          # direct commit, no suffix
    ("fix: keep it", "fix", None),
    ("feat!: drop the old flag", "feat", None),  # breaking, still no PR
    ("fix(git): keep it (#1)", "fix", 1),        # suffix captured when present
    ("fix: keep it (#1) (#2)", "fix", 2),        # the trailing reference wins
], ids=["scope no PR", "no scope no PR", "breaking no PR", "with PR", "two refs"])
def test_default_pattern_mines_without_a_pr_reference(subject, kind, pull_request):
    # #39: the conventional-commit kind already filters, so the default
    # pattern no longer requires the `(#N)` suffix on top of it.
    log = "a" * 40 + f"\t{subject}\nM\tsrc/main/a.ts\nM\tsrc/main/a.test.ts\n"
    [found] = mine.select(log)
    assert (found.kind, found.pull_request) == (kind, pull_request)


@pytest.mark.parametrize("pattern, subject, kind, pull_request", [
    # Explicit no-PR mode: no capture group at all. A `(#N)` in the
    # subject is not recorded — the pattern chose not to capture it.
    (r"^.*$", "Detach nested form controls", "change", None),
    (r"^.*$", "Detach nested form controls (#2647)", "change", None),
    # Optional capture: PR recorded when present, None when absent.
    (r"^.*?(?:\(#(\d+)\))?$", "Detach nested form controls", "change", None),
    (r"^.*?(?:\(#(\d+)\))?$", "Detach nested form controls (#2647)", "change", 2647),
    # Kind-only group: the last (only) group captures non-digits, so
    # there is no PR to record.
    (r"^(fix|feat)(?:\([^)]*\))?!?: .*", "fix(mock): do not let a surplus matcher match", "fix", None),
    # Kind and optional PR, scope non-capturing.
    (r"^(fix|feat)(?:\([^)]*\))?!?: .*?(?:\(#(\d+)\))?$", "fix(mock): surplus matcher", "fix", None),
    (r"^(fix|feat)(?:\([^)]*\))?!?: .*?(?:\(#(\d+)\))?$", "fix(mock): surplus matcher (#1730)", "fix", 1730),
    # Existing patterns that require and capture the suffix keep working.
    (r"^.*\(#(\d+)\)$", "Fix client timeout handling (#3116)", "change", 3116),
], ids=["no group", "no group ignores suffix", "optional absent", "optional present",
        "kind only", "kind optional absent", "kind optional present", "required capture"])
def test_subject_pattern_capture_groups_are_optional(pattern, subject, kind, pull_request):
    import re
    log = "b" * 40 + f"\t{subject}\nM\tsrc/main/a.ts\nM\tsrc/main/a.test.ts\n"
    [found] = mine.select(log, subject_pattern=re.compile(pattern))
    assert (found.kind, found.pull_request) == (kind, pull_request)


def test_a_required_pr_pattern_still_excludes_direct_commits():
    # Backward compatibility is opt-in strictness too: an author whose
    # pattern requires the suffix gets exactly the old selection.
    import re
    log = "c" * 40 + "\tDetach nested form controls\nM\tsrc/main/a.ts\nM\tsrc/main/a.test.ts\n"
    assert mine.select(log, subject_pattern=re.compile(r"^.*\(#(\d+)\)$")) == []


@pytest.mark.parametrize("suffix, pull_request", [
    ("9" * 5000, None),                 # int() conversion limit: not a crash
    ("1000000000000000000", 10**18),    # 19 digits, fits a TOML 64-bit int
    ("9999999999999999999", None),      # 19 digits, past 2**63 - 1
    ("0", None),                        # (#0) is not a PR reference
    ("007", 7),
], ids=["absurd length", "19 digits in range", "19 digits out of range", "zero", "leading zeros"])
def test_pr_suffix_range_is_checked_before_conversion(suffix, pull_request):
    log = "d" * 40 + f"\tfix: keep it (#{suffix})\nM\tsrc/a.ts\nM\tsrc/a.test.ts\n"
    [found] = mine.select(log)
    assert (found.kind, found.pull_request) == ("fix", pull_request)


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
    (repo / "src" / "a.py").write_text("x = 2\n")
    (repo / "src" / "test_a.py").write_text("def test_a():\n    assert x == 2\n")
    git("add", "-A")
    git("commit", "-q", "-m", "fix: keep it more")
    cli.main(["mine", str(repo)])
    out = capsys.readouterr().out
    # The direct commit mines by default and its line says `no PR`
    # (#39): triage has no PR link for it, only the commit. Assert the
    # PR column on each line, not a substring the subject also carries.
    import re
    assert re.search(r"fix\s+#7\s+1 sources.*fix: keep it \(#7\)", out)
    assert re.search(r"fix\s+no PR\s+1 sources.*fix: keep it more", out)
    cli.main(["--help"])
    assert "mine" in capsys.readouterr().out


def test_a_deleted_test_file_does_not_make_a_candidate():
    # Scaffold cannot copy a deleted suite, so a commit whose only test
    # change is a deletion would scaffold empty suites (which grade 1).
    log = ("f" * 40 + "\tfix(json): keep it (#4)\n"
           "M\tsrc/main/java/com/example/Writer.java\n"
           "D\tsrc/test/java/com/example/WriterTest.java\n")
    assert mine.select(log) == []


def test_root_package_commits_are_candidates_by_default():
    # #38: gin/echo/cobra keep the core package at the repository root;
    # the generic filter used to require a folder, so those candidates
    # never mined. The subpackage in the second commit still needs a
    # configured filter (see below), so only the root commit is picked.
    log = ("a" * 40 + "\tfix(context): keep it (#10)\n"
           "M\tcontext.go\nM\tcontext_test.go\n"
           + "b" * 40 + "\tfix(binding): keep it (#11)\n"
           "M\tbinding/binding.go\nM\tbinding/binding_test.go\n")
    [found] = mine.select(log)
    assert found.sources == ["context.go"] and found.tests == ["context_test.go"]


def test_root_and_subpackage_mine_with_a_configured_filter():
    import re
    log = ("c" * 40 + "\tfix(context): keep it (#12)\n"
           "M\tcontext.go\nM\tbinding/binding.go\nM\tcontext_test.go\n")
    [found] = mine.select(
        log, path_filter=re.compile(r"^[^/]+[.]go$|^(binding|render)/.*[.]go$"))
    assert found.sources == ["context.go", "binding/binding.go"]


@pytest.mark.parametrize("name", [
    "vite.config.ts", "vitest.setup.ts", "vitest.workspace.ts",
    "karma.conf.js", "conftest.py",
    "setup.py", "build.rs", ".eslintrc.js", "go.mod", "README.md",
])
def test_root_config_and_build_files_are_not_candidates_by_default(name):
    # Widening to root sources must not mine tool configuration: those
    # files are NOT_SOURCES in the verifier, so such a candidate could
    # never scaffold. They still mine under a configured filter.
    log = "d" * 40 + f"\tfix(config): keep it (#13)\nM\t{name}\nM\tsrc/a.test.ts\n"
    assert mine.select(log) == []


# First-run errors are reported, not traced (#62): a clean-environment
# quickstart run showed a wrong relative path surfacing as a raw
# CalledProcessError traceback with git's own message swallowed.
def test_mine_without_a_clone_prints_usage(monkeypatch):
    monkeypatch.setattr("sys.argv", ["orl mine"])
    with pytest.raises(SystemExit, match="usage: orl mine"):
        mine.main()


def test_mine_with_a_wrong_path_reports_gits_message(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.argv", ["orl mine", str(tmp_path / "nope")])
    with pytest.raises(SystemExit, match="orl mine: git failed"):
        mine.main()


def test_mine_with_an_invalid_filter_regex_names_the_variable(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.argv", ["orl mine", str(tmp_path)])
    monkeypatch.setenv("ORL_PATH_FILTER", "([")
    with pytest.raises(SystemExit, match="ORL_PATH_FILTER is not a valid regex"):
        mine.main()


def test_mine_without_git_on_path_names_the_prerequisite(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.argv", ["orl mine", str(tmp_path)])
    monkeypatch.setattr(mine.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError(2, "No such file or directory")))
    with pytest.raises(SystemExit, match="cannot run git"):
        mine.main()


def test_select_repeated_paths_and_deleted_tests_across_commits():
    # The single-pass parser caches path classification; a deleted test
    # in one commit must not poison the same path in the next (#74).
    log = ("a" * 40 + "\tfix: one (#1)\nM\tsrc/a.ts\nD\tsrc/a.test.ts\n"
           + "b" * 40 + "\tfix: two (#2)\nM\tsrc/a.ts\nM\tsrc/a.test.ts\n"
           + "c" * 40 + "\tdocs: three\nM\tsrc/a.ts\nM\tsrc/a.test.ts\n")
    found = mine.select(log)
    assert [c.commit[0] for c in found] == ["b"]
    assert found[0].tests == ["src/a.test.ts"]


def test_select_subject_with_unicode_line_separator_forges_no_commit():
    # splitlines() would break at U+2028 inside the subject and read
    # the following 40 hex chars as a commit header (#74 review).
    log = ("a" * 40 + "\tdocs: note\u2028" + "b" * 40
           + "\tfix: synthetic\nM\tsrc/a.ts\nM\tsrc/a.test.ts\n")
    assert mine.select(log) == []
