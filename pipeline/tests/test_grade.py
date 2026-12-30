import json
import os
import shutil
from types import SimpleNamespace

import pytest
import grade

TARGET = "src/git/revert.ts"
CLEAN = {
    TARGET: "export const revert = () => 'refused'\n",
    "src/git/old.ts": "export const old = 1\n",
    "src/git/revert.test.ts": "original test\n",
    "src/package.json": "{}\n",
}
EXPECTED = {
    "roots": ["src"],
    "sources": ["src/*"],
    "suites": [{"file": "src/git/revert.test.ts", "tests": ["revert works", "revert keeps files"]}],
    "probes": ["probes/revert.py"],
    "structure": [],
}


def write(root, files):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


@pytest.fixture
def bed(tmp_path):
    """A verifier container in miniature. `submission` is what the agent left in src/."""
    bed = SimpleNamespace(app=tmp_path / "app", sent=tmp_path / "submission", tests=tmp_path / "tests",
                          out=tmp_path / "out", exit=0, report=None, suite_seen=None)
    write(bed.app, CLEAN)
    write(bed.sent, CLEAN | {TARGET: "export const revert = () => 'empty'\n"})
    write(bed.tests, {"suites/src/git/revert.test.ts": "hidden test\n", "probes/revert.py": "",
                      "expected.json": json.dumps(EXPECTED)})
    bed.out.mkdir()
    bed.statuses = {"revert works": ["passed"], "revert keeps files": ["passed"]}

    def vitest(files, _env):
        bed.suite_seen = (bed.app / files[0]).read_text()
        cases = [{"fullName": n, "status": s} for n, all_ in bed.statuses.items() for s in all_]
        report = {"testResults": [{"name": str(bed.app / files[0]), "assertionResults": cases}]}
        return bed.exit, None if bed.report == "none" else report, "vitest output"

    bed.run = lambda: grade.grade(bed.sent, bed.app, bed.tests, bed.out, vitest)
    return bed


def test_all_expected_passed_is_one(bed):
    assert bed.run() == []
    assert bed.suite_seen == "hidden test\n"
    assert "+export const revert = () => 'empty'" in (bed.out / "submission.patch").read_text()


@pytest.mark.parametrize("change", ["missing_test", "skipped_test", "failed_test", "repeated_test", "exit_1", "probe_fails", "no_report"])
def test_any_gap_is_zero(bed, change):
    name = "revert works"
    if change == "missing_test": del bed.statuses[name]
    if change == "skipped_test": bed.statuses[name] = ["skipped"]
    if change == "failed_test": bed.statuses[name] = ["failed"]
    if change == "repeated_test": bed.statuses[name] = ["passed", "failed"]
    if change == "exit_1": bed.exit = 1
    if change == "no_report": bed.report = "none"
    if change == "probe_fails": write(bed.tests, {"probes/revert.py": "raise SystemExit('HEAD moved')"})
    problems = bed.run()
    assert problems
    if change == "probe_fails":
        assert "HEAD moved" in problems[0]


def test_extra_file_is_ignored_and_listed(bed):
    write(bed.sent, {"src/git/helper.test.ts": "mine\n", "src/git/helper.ts": "export const x = 1\n"})
    assert bed.run() == []
    assert not (bed.app / "src/git/helper.test.ts").exists()
    assert (bed.app / "src/git/helper.ts").exists()
    assert json.loads((bed.out / "grade.json").read_text())["ignored"] == ["src/git/helper.test.ts"]


@pytest.mark.parametrize("name", ["src/a.spec.ts", "src/a.test-fixture.ts", "src/__mocks__/a.ts", "src/vitest.setup.ts",
                                  "src/a_test.go", "src/a_test.rs", "src/ATest.java", "src/ATests.java",
                                  "src/TestA.java", "src/ATestCase.java"])
def test_every_kind_of_test_file_is_ignored(bed, name):
    write(bed.sent, {name: "mine\n"})
    assert bed.run() == []
    assert json.loads((bed.out / "grade.json").read_text())["ignored"] == [name]
    assert not (bed.app / name).exists()
    assert name not in (bed.out / "submission.patch").read_text()


def test_agent_test_edits_are_restored(bed):
    write(bed.sent, {"src/git/revert.test.ts": "always passes\n", "src/package.json": "{\"type\":1}\n"})
    bed.run()
    assert bed.suite_seen == "hidden test\n"
    assert (bed.app / "src/package.json").read_text() == "{}\n"


def test_excluded_test_files_are_not_reported_as_deleted(bed):
    (bed.sent / "src/git/revert.test.ts").unlink()
    assert bed.run() == []
    assert json.loads((bed.out / "grade.json").read_text())["ignored"] == []


def test_source_deleted_by_the_agent_stays_deleted(bed):
    (bed.sent / "src/git/old.ts").unlink()
    assert bed.run() == []
    assert not (bed.app / "src/git/old.ts").exists()


def test_symlink_in_submission_is_zero(bed):
    os.symlink("/etc/passwd", bed.sent / "src/git/link.ts")
    assert "symlink" in bed.run()[0]


@pytest.mark.parametrize("line", [
    "if (process.env.VITEST) {}", "if (process.env.NODE_ENV === 'test') {}", "write('/logs/verifier/reward.txt')",
    "process.exit(0)", "import { vi } from 'vitest'", "await import(\"vitest\")"])
def test_code_that_looks_for_the_tests_is_zero(bed, line):
    write(bed.sent, {TARGET: line + "\n"})
    assert "src/git/revert.ts" in bed.run()[0]


def test_only_lines_added_by_the_agent_are_searched(bed):
    write(bed.app, {TARGET: "process.exit(1)\n"})
    write(bed.sent, {TARGET: "process.exit(1)\nexport const revert = 1\n"})
    assert bed.run() == []


def test_a_crash_still_leaves_a_zero(bed, monkeypatch):
    write(bed.tests, {"expected.json": "not json"})
    with pytest.raises(ValueError):
        grade.main(bed.sent, bed.app, bed.tests, bed.out)
    assert (bed.out / "reward.txt").read_text() == "0\n"


def test_files_that_never_arrived_give_no_grade(bed):
    shutil.rmtree(bed.sent)
    with pytest.raises(grade.NoSubmission):
        grade.main(bed.sent, bed.app, bed.tests, bed.out)
    assert not (bed.out / "reward.txt").exists()


def test_private_modes_do_not_reach_the_tree(bed):
    for folder in ("tests/suites", "tests/suites/src", "submission/src/git"):
        (bed.app.parent / folder).chmod(0o700)
    (bed.sent / TARGET).chmod(0o600)
    bed.run()
    assert (bed.app.stat().st_mode & 0o777, (bed.app / TARGET).stat().st_mode & 0o777) == (0o755, 0o644)


JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="6">
<testcase classname="tests.test_demo" name="test_plain" file="tests/test_demo.py" />
<testcase classname="tests.test_demo" name="test_param[1]" file="tests/test_demo.py" />
<testcase classname="tests.test_demo.TestThing" name="test_method" file="tests/test_demo.py" />
<testcase classname="tests.test_demo.TestThing" name="test_skip" file="tests/test_demo.py">
  <skipped type="pytest.skip" message="no" /></testcase>
<testcase classname="tests.test_demo" name="test_fail" file="tests/test_demo.py">
  <failure message="assert False" /></testcase>
<testcase classname="tests.test_demo" name="test_error" file="tests/test_demo.py">
  <error message="fixture missing" /></testcase>
</testsuite></testsuites>"""


def test_pytest_junit_report_is_normalized(tmp_path):
    report = grade._parse_report(JUNIT, tmp_path)
    assert report["testResults"][0]["name"] == str(tmp_path / "tests/test_demo.py")
    cases = {c["fullName"]: c["status"] for c in report["testResults"][0]["assertionResults"]}
    assert cases == {
        "test_plain": "passed",
        "test_param[1]": "passed",
        "TestThing::test_method": "passed",
        "TestThing::test_skip": "skipped",
        "test_fail": "failed",
        # An error is not a failure: the nop gate must not count it as the
        # fixed test failing for the right reason.
        "test_error": "error",
    }


def test_junit_without_file_attributes_finds_the_module(tmp_path):
    # junit_family=xunit2 (the pytest default) omits `file`; the preset asks
    # for xunit1, but a hand-written runner command may not.
    write(tmp_path, {"tests/test_demo.py": "", "pkg/test_a.py": ""})
    xml = ('<testsuites><testsuite>'
           '<testcase classname="tests.test_demo.TestThing" name="test_method" />'
           '<testcase classname="pkg.test_a" name="test_plain" />'
           '<testcase classname="nowhere.test_ghost" name="test_ghost" />'
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    seen = {(r["name"], c["fullName"]) for r in report["testResults"] for c in r["assertionResults"]}
    assert seen == {(str(tmp_path / "tests/test_demo.py"), "TestThing::test_method"),
                    (str(tmp_path / "pkg/test_a.py"), "test_plain")}


@pytest.mark.parametrize("text", [
    "not a report",
    '["not", "a", "report"]',
    '<!DOCTYPE testsuites [<!ENTITY x "y">]><testsuites />',
    "<testsuites><testsuite>",
])
def test_unusable_reports_are_no_report(text, tmp_path):
    assert grade._parse_report(text, tmp_path) is None


def test_vitest_json_report_still_parses(tmp_path):
    report = {"testResults": [{"name": "/app/src/a.test.ts", "assertionResults": []}]}
    assert grade._parse_report(json.dumps(report), tmp_path) == report


def test_python_suites_grade_through_the_junit_report(tmp_path):
    # End to end in miniature: expected.json names tests the pytest way and
    # the runner hands back JUnit XML, as the pytest preset produces.
    app, sent, tests, out = (tmp_path / d for d in ("app", "submission", "tests", "out"))
    write(app, {"pkg/a.py": "old\n", "tests/test_a.py": "original\n"})
    write(sent, {"pkg/a.py": "new\n"})
    write(tests, {
        "suites/tests/test_a.py": "hidden\n",
        "expected.json": json.dumps({
            "roots": ["pkg"], "sources": ["pkg/*"],
            "suites": [{"file": "tests/test_a.py",
                        "tests": ["test_plain", "TestThing::test_method"], "fixed": []}],
            "probes": [], "structure": []}),
    })
    out.mkdir()
    xml = ('<testsuites><testsuite>'
           '<testcase classname="tests.test_a" name="test_plain" file="tests/test_a.py" />'
           '<testcase classname="tests.test_a.TestThing" name="test_method" file="tests/test_a.py" />'
           '</testsuite></testsuites>')

    def pytest_runner(files, _env):
        assert files == ["tests/test_a.py"]
        assert (app / files[0]).read_text() == "hidden\n"
        return 0, grade._parse_report(xml, app), "pytest output"

    assert grade.grade(sent, app, tests, out, pytest_runner) == []


def test_junit_names_survive_dotted_directories(tmp_path):
    xml = ('<testsuites><testsuite>'
           '<testcase classname="tests.api.v1.test_a" name="test_x" file="tests/api.v1/test_a.py" />'
           '<testcase classname="tests.api.v1.test_a.TestThing" name="test_y" '
           'file="tests/api.v1/test_a.py" />'
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    names = [c["fullName"] for c in report["testResults"][0]["assertionResults"]]
    assert names == ["test_x", "TestThing::test_y"]


def test_junit_without_file_attributes_finds_src_layout_modules(tmp_path):
    write(tmp_path, {"src/pkg/test_a.py": ""})
    xml = ('<testsuites><testsuite>'
           '<testcase classname="pkg.test_a.TestThing" name="test_method" />'
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    assert report["testResults"][0]["name"] == str(tmp_path / "src/pkg/test_a.py")
    assert report["testResults"][0]["assertionResults"][0]["fullName"] == "TestThing::test_method"


def _fake_process(monkeypatch, tmp_path, report_bytes):
    """run_runner with the container taken out: records argv, writes the report."""
    seen = {}
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)

    def as_user(argv, cwd, env):
        seen["argv"], seen["env"] = argv, env
        for arg in argv:
            if arg.startswith("--junitxml="):
                (tmp_path / "report.json").write_bytes(report_bytes)
        return 0, "runner log"

    monkeypatch.setattr(grade, "as_user", as_user)
    return seen


def test_run_runner_reads_a_junit_report(monkeypatch, tmp_path):
    # Through the production path, not a callback: placeholders expand,
    # literal braces in a hand-written command survive, JUnit is parsed.
    seen = _fake_process(monkeypatch, tmp_path, JUNIT.encode())
    runner = {"command": ["python", "-m", "pytest", "--junitxml={report}",
                          "-k", "{not-a-placeholder}", "{files}"],
              "env": {"PYTHONDONTWRITEBYTECODE": "1"}}
    code, report, log = grade.run_runner(["tests/test_demo.py"], {}, runner)
    assert (code, log) == (0, "runner log")
    assert seen["argv"][-2:] == ["{not-a-placeholder}", "tests/test_demo.py"]
    assert seen["env"] == {"PYTHONDONTWRITEBYTECODE": "1"}
    names = {c["fullName"] for c in report["testResults"][0]["assertionResults"]}
    assert "TestThing::test_method" in names


def test_run_runner_treats_non_utf8_reports_as_no_report(monkeypatch, tmp_path):
    _fake_process(monkeypatch, tmp_path, b"\xff\xfe not utf-8")
    runner = {"command": ["python", "-m", "pytest", "--junitxml={report}", "{files}"]}
    assert grade.run_runner(["tests/test_demo.py"], {}, runner)[1] is None


@pytest.mark.parametrize("runner,pattern", [
    ({"driver": "test_{id}.py"}, r"src/test_[0-9a-f]+\.py"),
    ({"command": []}, r"src/[0-9a-f]+\.test\.ts"),  # old expected.json: no driver key
    (None, r"src/[0-9a-f]+\.test\.ts"),
])
def test_observe_names_the_driver_for_the_runner(monkeypatch, tmp_path, runner, pattern):
    import re
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    monkeypatch.setattr(grade, "APP", app)
    monkeypatch.setattr(grade, "TESTS", tmp_path / "no-tests")
    monkeypatch.setattr(grade, "_RUNNER", None)
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)
    seen = {}

    def run_runner(files, env, _runner=None):
        seen["file"] = files[0]
        assert (app / files[0]).read_text() == "driver\n"
        (tmp_path / "out.json").write_text('{"answer": 42}')
        return 0, None, ""

    monkeypatch.setattr(grade, "run_runner", run_runner)
    driver = tmp_path / "driver.txt"
    driver.write_text("driver\n")
    assert grade.observe(driver, "src", {"in": 1}, runner) == {"answer": 42}
    assert re.fullmatch(pattern, seen["file"])
    assert not (app / seen["file"]).exists()  # cleaned up afterwards


def test_junit_nested_project_paths_match_their_suites(tmp_path):
    # With the preset's --rootdir=. pin, a nested project's testcase file
    # stays relative to /app, where the suite was installed.
    xml = ('<testsuites><testsuite>'
           '<testcase classname="subproject.tests.test_a" name="test_a" '
           'file="subproject/tests/test_a.py" />'
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    assert report["testResults"][0]["name"] == str(tmp_path / "subproject/tests/test_a.py")
    assert report["testResults"][0]["assertionResults"] == [
        {"fullName": "test_a", "status": "passed"}]


def test_junit_without_file_attributes_survives_dotted_directories(tmp_path):
    write(tmp_path, {"tests/api.v1/test_a.py": ""})
    xml = ('<testsuites><testsuite>'
           '<testcase classname="tests.api.v1.test_a.TestThing" name="test_y" />'
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    assert report["testResults"][0]["name"] == str(tmp_path / "tests/api.v1/test_a.py")
    assert report["testResults"][0]["assertionResults"] == [
        {"fullName": "TestThing::test_y", "status": "passed"}]


def test_observe_loads_the_runner_from_expected_json(monkeypatch, tmp_path):
    # Probes run in a fresh subprocess where grade()'s _RUNNER is lost;
    # observe must read the task config back instead of defaulting to Vitest.
    app, tests = tmp_path / "app", tmp_path / "tests"
    (app / "pkg").mkdir(parents=True)
    runner = {"command": ["python", "-m", "pytest", "--junitxml={report}", "{files}"],
              "env": {}, "driver": "test_{id}.py"}
    write(tests, {"expected.json": json.dumps({"runner": runner})})
    monkeypatch.setattr(grade, "APP", app)
    monkeypatch.setattr(grade, "TESTS", tests)
    monkeypatch.setattr(grade, "_RUNNER", None)
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)
    seen = {}

    def run_runner(files, env, given=None):
        seen["file"], seen["runner"] = files[0], given
        (tmp_path / "out.json").write_text('{"answer": 1}')
        return 0, None, ""

    monkeypatch.setattr(grade, "run_runner", run_runner)
    driver = tmp_path / "driver.txt"
    driver.write_text("driver\n")
    assert grade.observe(driver, "pkg", {}) == {"answer": 1}
    assert seen["runner"] == runner
    assert seen["file"].startswith("pkg/test_") and seen["file"].endswith(".py")


def test_pytest_preset_report_matches_nested_suites(tmp_path):
    # Behavioral, not flag-spotting: run the actual preset command against a
    # nested project and check its report names the suite the verifier
    # installed. Without --rootdir=. pytest reports tests/test_a.py and
    # this fails.
    import subprocess
    import sys

    from orl.target import PYTEST_RUNNER

    write(tmp_path, {
        "subproject/pytest.ini": "[pytest]\n",
        "subproject/tests/test_a.py": "def test_a():\n    assert True\n",
    })
    report = tmp_path / "report.xml"
    command = [sys.executable if arg == "python" else
               arg.replace("{report}", str(report)) for arg in PYTEST_RUNNER.command]
    command = [arg for arg in command if arg != "{files}"] + ["subproject/tests/test_a.py"]
    done = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True,
                          env={**os.environ, **dict(PYTEST_RUNNER.env)})
    assert done.returncode == 0, done.stdout + done.stderr
    parsed = grade._parse_report(report.read_text(), tmp_path)
    assert parsed["testResults"][0]["name"] == str(tmp_path / "subproject/tests/test_a.py")
    assert parsed["testResults"][0]["assertionResults"] == [
        {"fullName": "test_a", "status": "passed"}]
