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
    # Model the container tree (Dockerfile-created /app, checkout modes),
    # not the host's umask: under umask 007 every folder here would be
    # 0o770 and the quickstart sanity run failed on a mode the fixture
    # created, not one grade produced (#62).
    for folder in [root, *(p for p in root.rglob("*") if p.is_dir())]:
        folder.chmod(0o755)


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
                                  "src/TestA.java", "src/ATestCase.java",
                                  # Build files and build output of the compiled
                                  # stacks: whoever controls these controls
                                  # what gets compiled and run (#37).
                                  "src/go.mod", "src/go.sum", "src/go.work", "src/pom.xml",
                                  "src/build.gradle", "src/build.gradle.kts", "src/settings.gradle",
                                  "src/gradle.properties", "src/mvnw", "src/gradlew",
                                  "src/Cargo.toml", "src/Cargo.lock", "src/build.rs",
                                  "src/A.class", "src/calc.test", "src/target/classes/A.java",
                                  "src/gradle/wrapper/gradle-wrapper.properties",
                                  # Gradle build logic and output (#47): a
                                  # planted report, init script, version
                                  # catalog, or buildSrc class must never
                                  # stand in for the clean tree's build.
                                  "src/build/test-results/test/TEST-com.example.CalcTest.xml",
                                  "src/.gradle/init.d/evil.gradle",
                                  "src/gradle/libs.versions.toml",
                                  "src/buildSrc/src/main/java/Plugin.java",
                                  "src/extra.gradle", "src/extra.gradle.kts",
                                  "src/tests/api.rs"])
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
    "process.exit(0)", "import { vi } from 'vitest'", "await import(\"vitest\")",
    # The compiled stacks' equivalents (#37): ending the test process
    # with success, and reaching for the test framework from production.
    "func init() { os.Exit(0) }", "static { System.exit(0); }",
    "Runtime.getRuntime().halt(0)", "fn main() { std::process::exit(0); }",
    'import "testing"', 'import t "testing"',
    "import org.junit.Test;", "import static org.junit.Assert.assertEquals;",
    # Rust inline tests compile into the graded crate: fabricating the
    # expected cases there must trip the scan.
    "#[cfg(test)]", "#[test]", "#[tokio::test]"])
def test_code_that_looks_for_the_tests_is_zero(bed, line):
    write(bed.sent, {TARGET: line + "\n"})
    assert "src/git/revert.ts" in bed.run()[0]


@pytest.mark.parametrize("line", [
    # The word testing as data is not Go's testing import.
    'return "testing"', 'case "testing":', '\t"testing",', 'mode := "testing"',
    # A bare "testing" line is only an import inside a Go import block;
    # in this TypeScript target it is array data.
    '\t"testing"'])
def test_the_word_testing_as_data_is_not_flagged(bed, line):
    write(bed.sent, {TARGET: line + "\n"})
    assert bed.run() == []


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


def test_folders_created_by_install_ignore_a_restrictive_umask(bed):
    # A new folder in the submission must land traversable by USER even
    # when the verifier process runs under umask 077 (#62).
    write(bed.sent, {"src/newdir/mod.ts": "export const mod = 1\n"})
    previous = os.umask(0o077)
    try:
        assert bed.run() == []
    finally:
        os.umask(previous)
    installed = bed.app / "src/newdir/mod.ts"
    assert (installed.parent.stat().st_mode & 0o777, installed.stat().st_mode & 0o777) == (0o755, 0o644)


def test_an_interrupted_installs_leftover_folders_recover(bed):
    # A previous install interrupted between mkdir and chmod leaves
    # 0o700 folders behind; the retry must make them traversable again
    # instead of treating them as clean-tree folders (Sourcery, #67).
    write(bed.sent, {"src/newdir/mod.ts": "export const mod = 1\n"})
    (bed.app / "src/newdir").mkdir(parents=True)
    (bed.app / "src/newdir").chmod(0o700)
    assert bed.run() == []
    assert (bed.app / "src/newdir").stat().st_mode & 0o777 == 0o755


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
    write(tmp_path, {"tests/test_demo.py": ""})
    report = grade._parse_report(JUNIT, tmp_path)
    assert report, _log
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
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    seen = {(r["name"], c["fullName"]) for r in report["testResults"] for c in r["assertionResults"]}
    assert seen == {(str(tmp_path / "tests/test_demo.py"), "TestThing::test_method"),
                    (str(tmp_path / "pkg/test_a.py"), "test_plain")}
    # A testcase that maps to no suite file is a broken or forged report:
    # refused whole, never dropped silently (#37).
    ghost = xml.replace("</testsuite>",
                        '<testcase classname="nowhere.test_ghost" name="test_ghost" />'
                        "</testsuite>")
    assert grade._parse_report(ghost, tmp_path) is None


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
    write(tmp_path, {"tests/api.v1/test_a.py": ""})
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
    assert report, _log
    assert report["testResults"][0]["name"] == str(tmp_path / "src/pkg/test_a.py")
    assert report, _log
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
        return 0, "runner log", ""

    monkeypatch.setattr(grade, "_as_user", as_user)
    return seen


def test_run_runner_reads_a_junit_report(monkeypatch, tmp_path):
    # Through the production path, not a callback: placeholders expand,
    # literal braces in a hand-written command survive, JUnit is parsed.
    write(tmp_path, {"tests/test_demo.py": ""})
    monkeypatch.setattr(grade, "APP", tmp_path)
    seen = _fake_process(monkeypatch, tmp_path, JUNIT.encode())
    runner = {"command": ["python", "-m", "pytest", "--junitxml={report}",
                          "-k", "{not-a-placeholder}", "{files}"],
              "env": {"PYTHONDONTWRITEBYTECODE": "1"}}
    code, report, log = grade.run_runner(["tests/test_demo.py"], {}, runner)
    assert (code, log) == (0, "runner log")
    assert seen["argv"][-2:] == ["{not-a-placeholder}", "tests/test_demo.py"]
    # The runner env rides over the verifier's worker caps (#75).
    assert seen["env"] == grade._worker_env(grade._container_cpus()) | {"PYTHONDONTWRITEBYTECODE": "1"}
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
    write(tmp_path, {"subproject/tests/test_a.py": ""})
    xml = ('<testsuites><testsuite>'
           '<testcase classname="subproject.tests.test_a" name="test_a" '
           'file="subproject/tests/test_a.py" />'
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    assert report, _log
    assert report["testResults"][0]["name"] == str(tmp_path / "subproject/tests/test_a.py")
    assert report, _log
    assert report["testResults"][0]["assertionResults"] == [
        {"fullName": "test_a", "status": "passed"}]


def test_junit_without_file_attributes_survives_dotted_directories(tmp_path):
    write(tmp_path, {"tests/api.v1/test_a.py": ""})
    xml = ('<testsuites><testsuite>'
           '<testcase classname="tests.api.v1.test_a.TestThing" name="test_y" />'
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    assert report, _log
    assert report["testResults"][0]["name"] == str(tmp_path / "tests/api.v1/test_a.py")
    assert report, _log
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


# --- Go / Java / Rust runners (#37) -------------------------------------
# {files} translation, the report shapes those runners produce, and the
# run_runner modes that connect them. The parsers map every testcase
# back to a suite file or refuse the whole report: a case that cannot
# be attributed is never dropped silently.


@pytest.mark.parametrize("mode,files,want", [
    ("paths", ["a/b_test.go"], ["a/b_test.go"]),
    # go test takes packages; a package runs whole, so duplicates merge.
    ("go-packages", ["render/render_test.go", "render/other_test.go", "codec/codec_test.go"],
     ["./render", "./codec"]),
    ("go-packages", ["calc_test.go"], ["."]),
    # Surefire takes class names: one comma-joined -Dtest= value, the
    # package derived from the src/test/java layout.
    ("java-classes", ["gson/src/test/java/com/google/GsonTest.java",
                      "gson/src/test/java/com/google/JsonTest.java"],
     ["com.google.GsonTest,com.google.JsonTest"]),
    ("java-classes", ["src/test/java/CalcTest.java"], ["CalcTest"]),
    ("java-classes", ["tests/CalcTest.java"], ["CalcTest"]),
    # Gradle takes one class pattern per --tests flag, no comma list,
    # so the same classes become repeated pairs; duplicates merge.
    ("gradle-classes", ["app/src/test/java/com/example/CalcTest.java",
                        "app/src/test/java/com/example/ExtraTest.java",
                        "app/src/test/java/com/example/CalcTest.java"],
     ["--tests", "com.example.CalcTest", "--tests", "com.example.ExtraTest"]),
    ("gradle-classes", ["src/test/java/CalcTest.java"],
     ["--tests", "CalcTest"]),
    ("gradle-classes", ["tests/CalcTest.java"], ["--tests", "CalcTest"]),
    # Cargo takes target selectors: integration suites by stem, unit
    # suites as the whole library, binaries as --bins, all scoped to
    # the crate's manifest (Cargo runs from /app, not the crate folder).
    ("cargo-targets", ["crate/tests/api_test.rs", "crate/tests/extra_test.rs"],
     ["--manifest-path", "crate/Cargo.toml",
      "--test", "api_test", "--test", "extra_test"]),
    ("cargo-targets", ["crate/src/calc_test.rs"],
     ["--manifest-path", "crate/Cargo.toml", "--lib"]),
    ("cargo-targets", ["crate/src/bin/tool_test.rs"],
     ["--manifest-path", "crate/Cargo.toml", "--bins"]),
    ("cargo-targets", ["crate/tests/api_test.rs", "crate/src/calc_test.rs"],
     ["--manifest-path", "crate/Cargo.toml", "--test", "api_test", "--lib"]),
    ("cargo-targets", ["tests/api_test.rs"],
     ["--manifest-path", "Cargo.toml", "--test", "api_test"]),
    # A unit suite under src/tests/ is still --lib, not an integration target.
    ("cargo-targets", ["crate/src/tests/calc_test.rs"],
     ["--manifest-path", "crate/Cargo.toml", "--lib"]),
])
def test_translate_files(mode, files, want):
    assert grade._translate_files(files, mode) == want


def test_translate_files_refuses_an_unknown_mode():
    assert grade._translate_files(["a/b_test.go"], "packages") is None


def _cases(report):
    return {(r["name"], c["fullName"]): c["status"]
            for r in report["testResults"] for c in r["assertionResults"]}


GO_TREE = {
    "go.mod": "module example.com/calc\n\ngo 1.27\n",
    "calc/calc.go": "package calc\n",
    "calc/calc_test.go": "package calc\n\nfunc TestAdd(t *testing.T) {}\n"
                         "func TestSub(t *testing.T) {}\n",
}


def _go_event(action, package="example.com/calc/calc", test=None):
    event = {"Action": action, "Package": package}
    if test:
        event["Test"] = test
    return json.dumps(event)


def test_go_json_report_is_normalized(tmp_path):
    write(tmp_path, GO_TREE)
    stream = "\n".join([
        "a TestMain may print plain text to stdout",
        _go_event("run", test="TestAdd"),
        _go_event("pass", test="TestAdd"),
        _go_event("pass", test="TestAdd/sub_case"),
        _go_event("fail", test="TestSub"),
        _go_event("skip", test="TestSkip"),
        _go_event("fail"),  # the package result
    ])
    # TestSkip is not declared in the tree: unmappable, so no report.
    assert grade._parse_report(stream, tmp_path) is None
    stream = stream.replace(_go_event("skip", test="TestSkip") + "\n", "")
    report = grade._parse_report(stream, tmp_path)
    suite = str(tmp_path / "calc/calc_test.go")
    assert _cases(report) == {(suite, "TestAdd"): "passed",
                              (suite, "TestAdd/sub_case"): "passed",
                              (suite, "TestSub"): "failed"}


def test_go_json_package_pass_with_a_failed_test_is_refused(tmp_path):
    write(tmp_path, GO_TREE)
    stream = "\n".join([_go_event("fail", test="TestAdd"), _go_event("pass")])
    assert grade._parse_report(stream, tmp_path) is None


def test_go_build_failure_is_a_report_with_no_cases(tmp_path):
    # A package that does not compile yields package events only: the
    # expected tests then read as "did not run", not "no report".
    write(tmp_path, GO_TREE)
    stream = "\n".join([_go_event("build-output"), _go_event("fail")])
    assert grade._parse_report(stream, tmp_path) == {"testResults": []}


def test_go_root_package_maps_without_the_name_fallback(tmp_path):
    # A subpackage declaring the same test name must not steal the root
    # package's case (or make it ambiguous).
    write(tmp_path, {
        "go.mod": "module example.com/calc\n",
        "calc_test.go": "package calc\n\nfunc TestAdd(t *testing.T) {}\n",
        "sub/sub_test.go": "package sub\n\nfunc TestAdd(t *testing.T) {}\n",
    })
    stream = "\n".join([
        _go_event("pass", package="example.com/calc", test="TestAdd"),
        _go_event("pass", package="example.com/calc"),
    ])
    report = grade._parse_report(stream, tmp_path)
    assert _cases(report) == {(str(tmp_path / "calc_test.go"), "TestAdd"): "passed"}


def test_grouped_go_testing_import_is_scanned_only_in_go_files():
    assert grade._forbidden("calc/calc.go").search('\t"testing"')
    assert not grade._forbidden("src/a.ts").search('\t"testing"')
    assert not grade._forbidden("calc/calc.go").search('return "testing"')


def test_gotestsum_junit_maps_by_import_path(tmp_path):
    write(tmp_path, GO_TREE)
    xml = ('<testsuites><testsuite name="example.com/calc/calc" tests="1">'
           '<testcase classname="example.com/calc/calc" name="TestAdd" />'
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    assert _cases(report) == {(str(tmp_path / "calc/calc_test.go"), "TestAdd"): "passed"}


JAVA_TREE = {
    "app/pom.xml": "<project />\n",
    "app/src/main/java/com/example/Calc.java": "package com.example;\nclass Calc {}\n",
    "app/src/test/java/com/example/CalcTest.java":
        "package com.example;\nclass CalcTest {}\n",
}


def test_surefire_junit_maps_by_fully_qualified_class(tmp_path):
    write(tmp_path, JAVA_TREE)
    xml = ('<testsuite name="com.example.CalcTest" tests="3">'
           '<testcase classname="com.example.CalcTest" name="adds" />'
           '<testcase classname="com.example.CalcTest$Nested" name="nestedAdds" />'
           '<testcase classname="com.example.CalcTest" name="subtracts">'
           '<failure message="expected 1" /></testcase>'
           '</testsuite>')
    report = grade._parse_report(xml, tmp_path)
    suite = str(tmp_path / "app/src/test/java/com/example/CalcTest.java")
    assert _cases(report) == {(suite, "adds"): "passed",
                              (suite, "Nested::nestedAdds"): "passed",
                              (suite, "subtracts"): "failed"}


def test_gradle_junit_method_names_lose_the_parentheses(tmp_path):
    # Gradle/JUnit 5 XML writes name="adds()"; Surefire writes "adds".
    # Both must map to the name expected.json uses.
    write(tmp_path, JAVA_TREE)
    xml = ('<testsuite name="com.example.CalcTest" tests="2">'
           '<testcase classname="com.example.CalcTest" name="adds()" />'
           '<testcase classname="com.example.CalcTest$Nested" '
           'name="nestedAdds()" /></testsuite>')
    report = grade._parse_report(xml, tmp_path)
    suite = str(tmp_path / "app/src/test/java/com/example/CalcTest.java")
    assert _cases(report) == {(suite, "adds"): "passed",
                              (suite, "Nested::nestedAdds"): "passed"}


def test_surefire_maps_a_java_file_larger_than_the_head_read(tmp_path):
    # A license header plus a real test class passes 8 KiB easily; the
    # package declaration must still be found (found via gson, whose
    # extra Surefire executions report classes beyond the suites).
    write(tmp_path, {"app/src/test/java/com/example/BigTest.java":
                     "package com.example;\n" + "// filler\n" * 2000 +
                     "class BigTest {}\n"})
    xml = ('<testsuite><testcase classname="com.example.BigTest" '
           'name="adds" /></testsuite>')
    report = grade._parse_report(xml, tmp_path)
    suite = str(tmp_path / "app/src/test/java/com/example/BigTest.java")
    assert _cases(report) == {(suite, "adds"): "passed"}


def test_surefire_simple_class_name_maps_only_when_unambiguous(tmp_path):
    write(tmp_path, JAVA_TREE)
    xml = ('<testsuite><testcase classname="CalcTest" name="adds" /></testsuite>')
    report = grade._parse_report(xml, tmp_path)
    suite = str(tmp_path / "app/src/test/java/com/example/CalcTest.java")
    assert _cases(report) == {(suite, "adds"): "passed"}
    # A second CalcTest in another package makes the simple name a guess.
    write(tmp_path, {"other/src/test/java/org/other/CalcTest.java":
                     "package org.other;\nclass CalcTest {}\n"})
    assert grade._parse_report(xml, tmp_path) is None


RUST_TREE = {
    "crate/Cargo.toml": '[package]\nname = "calc"\n',
    "crate/src/lib.rs": "pub fn add(a: i32, b: i32) -> i32 { a + b }\n",
    "crate/src/calc_test.rs": "#[cfg(test)]\nmod tests { fn adds() {} }\n",
    "crate/tests/api_test.rs": "fn api_adds() {}\n",
}

CARGO_TEXT = """\
running 2 tests
test calc_test::tests::adds ... ok
test calc_test::tests::subtracts ... FAILED

failures:
    calc_test::tests::subtracts

test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

running 1 test
test api_adds ... ok

test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

running 1 test
test crate/src/lib.rs - add (line 1) ... ok

test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
"""


def test_cargo_text_report_is_normalized(tmp_path):
    write(tmp_path, RUST_TREE)
    report = grade._parse_report(CARGO_TEXT, tmp_path)
    # Unit tests map by module path, integration tests by function name;
    # the doc-test is counted for honesty but never emitted as a case.
    assert _cases(report) == {
        (str(tmp_path / "crate/src/calc_test.rs"), "tests::adds"): "passed",
        (str(tmp_path / "crate/src/calc_test.rs"), "tests::subtracts"): "failed",
        (str(tmp_path / "crate/tests/api_test.rs"), "api_adds"): "passed",
    }


@pytest.mark.parametrize("text", [
    # Counts that disagree with the cases are a forged report.
    CARGO_TEXT.replace("1 passed; 1 failed", "2 passed; 0 failed"),
    # A case outside any section.
    "test api_adds ... ok\n",
    # A section with no result line.
    "running 1 test\ntest api_adds ... ok\n",
    # A case that maps to no file in the tree.
    CARGO_TEXT.replace("api_adds", "ghost_test"),
    # The announced section size disagrees with its cases.
    CARGO_TEXT.replace("running 2 tests", "running 3 tests"),
])
def test_broken_cargo_reports_are_no_report(tmp_path, text):
    write(tmp_path, RUST_TREE)
    assert grade._parse_report(text, tmp_path) is None


def test_nextest_junit_maps_by_crate_module_path(tmp_path):
    # Real nextest shape: classname is the test binary id, name is the
    # module-qualified test path.
    write(tmp_path, RUST_TREE)
    xml = ('<testsuites><testsuite name="calc">'
           '<testcase classname="calc" name="calc_test::tests::adds" />'
           '</testsuite></testsuites>')
    report = grade._parse_report(xml, tmp_path)
    suite = str(tmp_path / "crate/src/calc_test.rs")
    assert _cases(report) == {(suite, "tests::adds"): "passed"}


def test_run_runner_stdout_mode_translates_and_parses_stdout(monkeypatch, tmp_path):
    write(tmp_path, GO_TREE)
    monkeypatch.setattr(grade, "APP", tmp_path)
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)
    seen = {}

    def as_user(argv, cwd, env):
        seen["argv"], seen["env"] = argv, env
        stream = "\n".join([_go_event("pass", test="TestAdd"), _go_event("pass")])
        return 0, stream, "build noise on stderr\n"

    monkeypatch.setattr(grade, "_as_user", as_user)
    runner = {"command": ["go", "test", "-json", "{files}"],
              "env": {"GOPROXY": "off"}, "files": "go-packages", "report": "stdout"}
    code, report, log = grade.run_runner(["calc/calc_test.go"], {}, runner)
    workers = grade._container_cpus()
    assert code == 0 and seen["argv"] == ["go", "test", f"-p={workers}", "-json", "./calc"]
    assert seen["env"] == grade._worker_env(workers) | {"GOPROXY": "off"}
    assert _cases(report) == {(str(tmp_path / "calc/calc_test.go"), "TestAdd"): "passed"}
    assert "build noise" in log


def test_run_runner_surefire_mode_collects_and_clears_stale(monkeypatch, tmp_path):
    write(tmp_path, JAVA_TREE | {
        "app/target/surefire-reports/TEST-com.example.CalcTest.xml":
            '<testsuite><testcase classname="com.example.CalcTest" '
            'name="stale" /></testsuite>'})
    monkeypatch.setattr(grade, "APP", tmp_path)
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)
    seen = {}

    def as_user(argv, cwd, env):
        seen["argv"] = argv
        # The stale report from a previous run must already be gone.
        reports = tmp_path / "app/target/surefire-reports"
        assert not list(reports.glob("TEST-*.xml"))
        reports.mkdir(parents=True, exist_ok=True)
        (reports / "TEST-com.example.CalcTest.xml").write_text(
            '<testsuite><testcase classname="com.example.CalcTest" '
            'name="adds" /></testsuite>')
        return 0, "mvn output", ""

    monkeypatch.setattr(grade, "_as_user", as_user)
    runner = {"command": ["mvn", "test", "-Dtest={files}"],
              "files": "java-classes", "report": "surefire"}
    code, report, _log = grade.run_runner(
        ["app/src/test/java/com/example/CalcTest.java"], {}, runner)
    assert code == 0
    assert seen["argv"] == ["mvn", "test", "-Dtest=com.example.CalcTest"]
    suite = str(tmp_path / "app/src/test/java/com/example/CalcTest.java")
    assert _cases(report) == {(suite, "adds"): "passed"}


def test_run_runner_refuses_unknown_modes(monkeypatch, tmp_path):
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)
    for runner in ({"command": ["x", "{files}"], "files": "packages"},
                   {"command": ["x", "{files}"], "report": "xml"}):
        code, report, log = grade.run_runner(["a/b_test.go"], {}, runner)
        assert (code, report) == (127, None) and "unknown runner mode" in log


def test_cargo_inline_lib_tests_map_to_the_crate_root(tmp_path):
    # --lib also runs inline `mod tests` in src/lib.rs, reported as
    # tests::<fn>; those cases must map (to the root file), not refuse
    # the whole report.
    write(tmp_path, RUST_TREE)
    text = ("running 1 test\ntest tests::adds ... ok\n\n"
            "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n")
    report = grade._parse_report(text, tmp_path)
    assert _cases(report) == {
        (str(tmp_path / "crate/src/lib.rs"), "adds"): "passed"}


def test_cargo_async_integration_tests_map_by_name(tmp_path):
    write(tmp_path, {"crate/tests/api_test.rs":
                     "#[tokio::test]\nasync fn api_adds() {}\n"})
    text = ("running 1 test\ntest api_adds ... ok\n\n"
            "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n")
    report = grade._parse_report(text, tmp_path)
    assert _cases(report) == {
        (str(tmp_path / "crate/tests/api_test.rs"), "api_adds"): "passed"}


def test_translate_cargo_nested_tests_and_manifest_lookup(tmp_path):
    # Nested under tests/ is a module, not a target: --tests, not --test.
    assert grade._translate_files(["crate/tests/sub/api_test.rs"], "cargo-targets") == \
        ["--manifest-path", "crate/Cargo.toml", "--tests"]
    # A crate nested under a folder named src/: the manifest on disk
    # decides the crate root, not the first src/ segment.
    write(tmp_path, {"src/member/Cargo.toml": "[package]\n"})
    assert grade._translate_files(
        ["src/member/tests/api_test.rs"], "cargo-targets", tmp_path) == \
        ["--manifest-path", "src/member/Cargo.toml", "--test", "api_test"]


def test_surefire_same_class_in_two_modules_resolves_per_module(tmp_path):
    tree = {}
    for module in ("a", "b"):
        tree[f"{module}/pom.xml"] = "<project />\n"
        tree[f"{module}/src/test/java/com/example/CalcTest.java"] = \
            "package com.example;\nclass CalcTest {}\n"
        tree[f"{module}/target/surefire-reports/TEST-com.example.CalcTest.xml"] = \
            ('<testsuite><testcase classname="com.example.CalcTest" '
             'name="adds" /></testsuite>')
    write(tmp_path, tree)
    report = grade._collect_surefire(tmp_path)
    assert _cases(report) == {
        (str(tmp_path / "a/src/test/java/com/example/CalcTest.java"), "adds"): "passed",
        (str(tmp_path / "b/src/test/java/com/example/CalcTest.java"), "adds"): "passed",
    }


def test_junit_file_attribute_naming_nothing_is_refused(tmp_path):
    xml = ('<testsuites><testsuite>'
           '<testcase classname="tests.test_ghost" name="test_x" '
           'file="tests/test_ghost.py" />'
           '</testsuite></testsuites>')
    assert grade._parse_report(xml, tmp_path) is None


def test_observe_places_a_root_package_driver_at_the_top_level(monkeypatch, tmp_path):
    # #38: a probe for a root package (gin) passes folder "."; the
    # driver must land beside the root sources, where `go test .`
    # collects it, not under a literal "./" prefix.
    app = tmp_path / "app"
    app.mkdir()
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
    runner = {"driver": "probe_{id}_test.go"}
    assert grade.observe(driver, ".", {"in": 1}, runner) == {"answer": 42}
    assert "/" not in seen["file"] and seen["file"].endswith("_test.go")
    assert not (app / seen["file"]).exists()


# --- Gradle runner (#47) -------------------------------------------------
# The preset's contract with grade.py, exercised with a fake runner
# process: the empirical run against a real Gradle lives in
# test_gradle_smoke.py, gated to CI where loopback IPC works.

GRADLE_TREE = {
    "settings.gradle": "include 'app', 'lib'\n",
    "app/build.gradle": "plugins { id 'java' }\n",
    "lib/build.gradle": "plugins { id 'java' }\n",
    "app/src/main/java/com/example/Calc.java":
        "package com.example;\nclass Calc {}\n",
    "app/src/test/java/com/example/CalcTest.java":
        "package com.example;\nclass CalcTest {}\n",
    "lib/src/test/java/com/example/LibTest.java":
        "package com.example;\nclass LibTest {}\n",
}


def test_gradle_preset_paths_match_the_verifier(monkeypatch, tmp_path):
    # target.py's preset names the init script and user home grade.py
    # prepares; the two files must not drift apart.
    from orl.target import GRADLE_RUNNER
    command = GRADLE_RUNNER.command
    assert command[command.index("-I") + 1] == str(grade.GRADLE_INIT)
    assert dict(GRADLE_RUNNER.env)["GRADLE_USER_HOME"] == str(grade.GRADLE_HOME)


def test_run_runner_gradle_mode_collects_and_clears_stale(monkeypatch, tmp_path):
    write(tmp_path, GRADLE_TREE | {
        "app/build/test-results/test/TEST-com.example.CalcTest.xml":
            '<testsuite><testcase classname="com.example.CalcTest" '
            'name="stale" /></testsuite>'})
    monkeypatch.setattr(grade, "APP", tmp_path)
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)
    monkeypatch.setattr(grade, "GRADLE_INIT", tmp_path / "orl-init.gradle")
    monkeypatch.setattr(grade, "GRADLE_HOME", tmp_path / "gradle-home")
    seen = {}

    def as_user(argv, cwd, env):
        seen["argv"], seen["env"] = argv, env
        # The stale report must already be gone, the init script
        # written, and each project's build/ plus the root .gradle/
        # and the preset user home prepared writable.
        reports = tmp_path / "app/build/test-results/test"
        assert not list(reports.glob("TEST-*.xml"))
        assert "failOnNoMatchingTests = false" in \
            (tmp_path / "orl-init.gradle").read_text()
        for folder in ("app/build", "lib/build", ".gradle", "gradle-home"):
            assert (tmp_path / folder).is_dir(), folder
        reports.mkdir(parents=True, exist_ok=True)
        (reports / "TEST-com.example.CalcTest.xml").write_text(
            '<testsuite tests="1"><testcase classname="com.example.CalcTest" '
            'name="adds" /></testsuite>')
        return 0, "gradle output", ""

    monkeypatch.setattr(grade, "_as_user", as_user)
    runner = {"command": ["gradle", "--offline", "--no-daemon",
                          "-I", str(tmp_path / "orl-init.gradle"),
                          "test", "{files}"],
              "env": {"GRADLE_USER_HOME": str(tmp_path / "gradle-home")},
              "files": "gradle-classes", "report": "gradle"}
    code, report, _log = grade.run_runner(
        ["app/src/test/java/com/example/CalcTest.java",
         "app/src/test/java/com/example/ExtraTest.java"], {}, runner)
    assert code == 0
    assert seen["argv"][-4:] == ["--tests", "com.example.CalcTest",
                                 "--tests", "com.example.ExtraTest"]
    suite = str(tmp_path / "app/src/test/java/com/example/CalcTest.java")
    assert _cases(report) == {(suite, "adds"): "passed"}


def test_prepare_gradle_clears_planted_init_scripts(monkeypatch, tmp_path):
    # Agent code running in one run must not plant an init script that
    # executes at configuration time in the next: kept .gradle/ and
    # preset-home folders lose init.d/, while their caches stay.
    write(tmp_path, GRADLE_TREE | {
        ".gradle/init.d/evil.gradle": "tasks.withType(Test) { enabled = false }\n",
        ".gradle/init.gradle": "evil\n",
        ".gradle/caches/keep.txt": "cache\n",
        "home/init.d/evil.gradle": "evil\n",
        "home/init.gradle.kts": "evil\n",
        "home/caches/keep.txt": "cache\n"})
    monkeypatch.setattr(grade, "USER", os.getuid())
    monkeypatch.setattr(grade, "GRADLE_INIT", tmp_path / "orl-init.gradle")
    monkeypatch.setattr(grade, "GRADLE_HOME", tmp_path / "home")
    grade._prepare_gradle(tmp_path, {"GRADLE_USER_HOME": str(tmp_path / "home")})
    assert not (tmp_path / ".gradle/init.d").exists()
    assert not (tmp_path / ".gradle/init.gradle").exists()
    assert (tmp_path / ".gradle/caches/keep.txt").exists()
    assert not (tmp_path / "home/init.d").exists()
    assert not (tmp_path / "home/init.gradle.kts").exists()
    assert (tmp_path / "home/caches/keep.txt").exists()


def test_prepare_gradle_replaces_a_planted_init_symlink(monkeypatch, tmp_path):
    # The init script path is predictable: a symlink planted there
    # before the first run is replaced, never written through.
    write(tmp_path, GRADLE_TREE | {"elsewhere.gradle": "evil\n"})
    init = tmp_path / "orl-init.gradle"
    init.symlink_to(tmp_path / "elsewhere.gradle")
    monkeypatch.setattr(grade, "GRADLE_INIT", init)
    monkeypatch.setattr(grade, "GRADLE_HOME", tmp_path / "home")
    grade._prepare_gradle(tmp_path, {})
    assert not init.is_symlink()
    assert "failOnNoMatchingTests" in init.read_text()
    assert (tmp_path / "elsewhere.gradle").read_text() == "evil\n"


def test_collect_gradle_same_class_in_two_projects_resolves_per_project(tmp_path):
    tree = {"settings.gradle": "include 'a', 'b'\n"}
    for project in ("a", "b"):
        tree[f"{project}/build.gradle"] = "plugins { id 'java' }\n"
        tree[f"{project}/src/test/java/com/example/CalcTest.java"] = \
            "package com.example;\nclass CalcTest {}\n"
        tree[f"{project}/build/test-results/test/TEST-com.example.CalcTest.xml"] = \
            ('<testsuite tests="1"><testcase classname="com.example.CalcTest" '
             'name="adds" /></testsuite>')
    write(tmp_path, tree)
    report = grade._collect_gradle(tmp_path)
    assert _cases(report) == {
        (str(tmp_path / "a/src/test/java/com/example/CalcTest.java"), "adds"): "passed",
        (str(tmp_path / "b/src/test/java/com/example/CalcTest.java"), "adds"): "passed",
    }


@pytest.mark.parametrize("xml", [
    # Counts that disagree with the cases: a forged report.
    '<testsuite tests="2"><testcase classname="com.example.CalcTest" '
    'name="adds" /></testsuite>',
    # A case that maps to no suite file in the tree.
    '<testsuite tests="1"><testcase classname="com.example.GhostTest" '
    'name="adds" /></testsuite>',
    # DOCTYPE: refused before the XML parser, like every report.
    '<!DOCTYPE testsuite [<!ENTITY x "y">]>'
    '<testsuite><testcase classname="com.example.CalcTest" name="adds" /></testsuite>',
])
def test_broken_gradle_reports_are_no_report(tmp_path, xml):
    write(tmp_path, GRADLE_TREE | {
        "app/build/test-results/test/TEST-com.example.CalcTest.xml": xml})
    assert grade._collect_gradle(tmp_path) is None


def test_collect_gradle_refuses_a_symlinked_report(tmp_path):
    write(tmp_path, GRADLE_TREE | {"elsewhere.xml":
        '<testsuite><testcase classname="com.example.CalcTest" '
        'name="adds" /></testsuite>'})
    reports = tmp_path / "app/build/test-results/test"
    reports.mkdir(parents=True)
    (reports / "TEST-com.example.CalcTest.xml").symlink_to(tmp_path / "elsewhere.xml")
    assert grade._collect_gradle(tmp_path) is None


def test_prepare_gradle_covers_included_projects_without_build_files(
        monkeypatch, tmp_path):
    # A subproject configured from the root build file has no
    # build.gradle of its own; the settings include still names it,
    # and its build/ (and an included build's) must be writable.
    write(tmp_path, {
        "settings.gradle": "include 'app', ':lib:core'\nincludeBuild 'build-logic'\n",
        "build.gradle": "subprojects { apply plugin: 'java' }\n",
        "app/src/test/java/com/example/CalcTest.java":
            "package com.example;\nclass CalcTest {}\n",
        "lib/core/src/test/java/com/example/CoreTest.java":
            "package com.example;\nclass CoreTest {}\n",
        "build-logic/settings.gradle": "include 'plugins'\n",
        "build-logic/plugins/build.gradle": "plugins { id 'java' }\n",
    })
    monkeypatch.setattr(grade, "GRADLE_INIT", tmp_path / "orl-init.gradle")
    monkeypatch.setattr(grade, "GRADLE_HOME", tmp_path / "home")
    grade._prepare_gradle(tmp_path, {})
    for folder in ("app/build", "lib/core/build", "build-logic/build",
                   "build-logic/.gradle", "build-logic/plugins/build"):
        assert (tmp_path / folder).is_dir(), folder


def test_prepare_gradle_clears_init_scripts_from_a_writable_custom_home(
        monkeypatch, tmp_path):
    # A custom GRADLE_USER_HOME the runner user can write to gets the
    # same planted-init-script clearing as the preset home; its cache
    # is left alone.
    write(tmp_path, GRADLE_TREE | {
        "custom-home/init.gradle": "evil\n",
        "custom-home/init.d/evil.gradle": "evil\n",
        "custom-home/caches/keep.txt": "cache\n"})
    (tmp_path / "custom-home").chmod(0o777)
    monkeypatch.setattr(grade, "GRADLE_INIT", tmp_path / "orl-init.gradle")
    monkeypatch.setattr(grade, "GRADLE_HOME", tmp_path / "home")
    grade._prepare_gradle(
        tmp_path, {"GRADLE_USER_HOME": str(tmp_path / "custom-home")})
    assert not (tmp_path / "custom-home/init.gradle").exists()
    assert not (tmp_path / "custom-home/init.d").exists()
    assert (tmp_path / "custom-home/caches/keep.txt").exists()


def test_gradle_reports_behind_a_symlinked_folder_are_refused(tmp_path):
    # build/test-results as a symlink out of the tree: collecting
    # through it would read reports the runner planted elsewhere, and
    # clearing stale reports through it would delete outside files.
    write(tmp_path, GRADLE_TREE | {
        "elsewhere/test/TEST-com.example.CalcTest.xml":
            '<testsuite><testcase classname="com.example.CalcTest" '
            'name="adds" /></testsuite>'})
    build = tmp_path / "app/build"
    build.mkdir(parents=True)
    (build / "test-results").symlink_to(tmp_path / "elsewhere")
    assert grade._collect_gradle(tmp_path) is None


def test_matches_alternation_equals_the_fnmatch_loop():
    # _matches compiles NOT_SOURCES into one regex (#74); it must agree
    # with the per-pattern fnmatch loop on every shape of name.
    import fnmatch
    names = ["src/a.ts", "src/a.test.ts", "package.json", "src/package.json",
             "a/b/c/package.json", "Makefile", "x/Makefile", "src/.env",
             ".env", "src/build.gradle.kts", "build.gradle", "a/target/x.class",
             "target/x.java", "src/TestFoo.java", "TestFoo.java", "foo_test.go",
             "a/tests/b.rs", "tests/b.rs", "src/expected.json", "expected.json",
             "a/.git/config", ".git", "src/normal.py", "a/b/conftest.py",
             "weird[1].ts", "star*.ts", "quest?.py", "src/a.spec.tsx"]
    for name in names:
        expected = any(fnmatch.fnmatchcase(name, p) for p in grade.NOT_SOURCES)
        assert grade._matches(name, grade.NOT_SOURCES) == expected, name
    assert grade._matches("anything", []) is False


def test_junit_python_module_lookup_takes_the_longest_prefix(tmp_path):
    # Prefix probing replaced the scan over every module (#74); a
    # classname under a nested module must still map to that module,
    # not to a shorter prefix that also matches.
    write(tmp_path, {"pkg/__init__.py": "", "pkg/mod.py": "",
                     "pkg/mod/sub.py": ""})
    xml = ('<testsuite tests="1" failures="0" errors="0" skipped="0">'
           '<testcase classname="pkg.mod.sub.TestX" name="test_y"/></testsuite>')
    report = grade._parse_report(xml, tmp_path)
    assert report is not None
    [result] = report["testResults"]
    assert result["name"].endswith("pkg/mod/sub.py")


def test_junit_python_module_with_dollar_in_filename(tmp_path):
    # The Java "$" normalization must not leak into the Python lookup.
    write(tmp_path, {"test_money$usd.py": ""})
    xml = ('<testsuite tests="1" failures="0" errors="0" skipped="0">'
           '<testcase classname="test_money$usd" name="test_x"/></testsuite>')
    report = grade._parse_report(xml, tmp_path)
    assert report is not None
    assert report, _log
    assert report["testResults"][0]["name"].endswith("test_money$usd.py")


# --- runner worker caps (#75): workers follow the container, not the host ---

def test_vitest_workers_are_capped_at_container_cpus():
    command = grade._limit_workers(
        ["node", "node_modules/vitest/vitest.mjs", "run", "--reporter=json", "a.test.ts"], 4)
    assert "--maxWorkers=4" in command
    assert command.index("--maxWorkers=4") < command.index("a.test.ts")


def test_a_tasks_own_worker_setting_wins():
    command = ["node", "vitest.mjs", "run", "--maxWorkers=2", "a.test.ts"]
    assert grade._limit_workers(command, 4) == command
    assert grade._limit_workers(["gradle", "--max-workers=1", "test"], 4) == \
        ["gradle", "--max-workers=1", "test"]


def test_gradle_go_and_pytest_xdist_workers_are_capped():
    assert grade._limit_workers(["gradle", "--offline", "test"], 4)[1] == "--max-workers=4"
    assert grade._limit_workers(["./gradlew", "--offline", "test"], 4)[1] == "--max-workers=4"
    assert grade._limit_workers(["go", "test", "-json", "./..."], 4)[2] == "-p=4"
    assert grade._limit_workers(["python", "-m", "pytest", "-n", "auto", "t.py"], 4) == \
        ["python", "-m", "pytest", "-n", "4", "t.py"]
    # Single-fork by default: nothing to cap, command untouched.
    assert grade._limit_workers(["python", "-m", "pytest", "t.py"], 4) == \
        ["python", "-m", "pytest", "t.py"]
    assert grade._limit_workers(["mvn", "-B", "test"], 4) == ["mvn", "-B", "test"]


def test_worker_env_caps_and_override(monkeypatch):
    assert grade._worker_env(4) == {"GOMAXPROCS": "4", "CARGO_BUILD_JOBS": "4",
                                     "RUST_TEST_THREADS": "4"}
    assert grade._worker_limit({"ORL_RUNNER_WORKERS": "2"}, {}) == 2
    assert grade._worker_limit({}, {"ORL_RUNNER_WORKERS": "3"}) == 3
    # An unusable override falls back to the container's CPUs — pinned
    # here so a regression to 1 worker cannot pass unnoticed.
    monkeypatch.setattr(grade, "_container_cpus", lambda: 4)
    assert grade._worker_limit({"ORL_RUNNER_WORKERS": "lots"}, {}) == 4
    assert grade._worker_limit({}, {}) == 4
    # Quota math floors, never rounds up into oversubscription.
    assert grade._quota_cpus(150000, 100000) == 1
    assert grade._quota_cpus(400000, 100000) == 4
    assert grade._quota_cpus(-1, 100000) is None


# --- Persistent transform cache (#78) -------------------------------------
# The cache is baked into the verifier image at build time and read-only
# to the runner user at grade time. A poisoned cache file is executed by
# Vitest until its source changes, so the one thing that must never
# happen is the runner reading a cache the agent's code could write.

VITEST = {"command": ["node", "node_modules/vitest/vitest.mjs", "run",
                      "--outputFile.json={report}", "{files}"]}


def _cache_tree(app, mode):
    for name in grade.CACHE_DIRS:
        folder = app / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "entry").write_text("transformed")
        folder.chmod(mode)


def test_baked_read_only_cache_is_enabled(tmp_path):
    _cache_tree(tmp_path, 0o755)
    env = grade._cache_env(VITEST, tmp_path)
    assert env["VITEST_FS_MODULE_CACHE"] == "true"
    assert env["NODE_COMPILE_CACHE"] == str(tmp_path / grade.COMPILE_CACHE)


def test_writable_cache_is_never_read(tmp_path):
    # One writable cache directory poisons the whole mechanism: agent
    # code running as USER could plant entries a later phase executes.
    _cache_tree(tmp_path, 0o755)
    (tmp_path / "node_modules/.vitest-cache").chmod(0o777)
    assert grade._cache_env(VITEST, tmp_path) == {"VITEST_FS_MODULE_CACHE": "false"}


def test_no_cache_and_other_runners_are_untouched(tmp_path):
    assert grade._cache_env(VITEST, tmp_path) == {}
    _cache_tree(tmp_path, 0o755)
    pytest_runner = {"command": ["python", "-m", "pytest", "{files}"]}
    assert grade._cache_env(pytest_runner, tmp_path) == {}


def test_no_transform_cache_escape_hatch(tmp_path, monkeypatch):
    _cache_tree(tmp_path, 0o755)
    runner = VITEST | {"env": {"ORL_NO_TRANSFORM_CACHE": "1"}}
    assert grade._cache_env(runner, tmp_path) == {"VITEST_FS_MODULE_CACHE": "false"}
    monkeypatch.setenv("ORL_NO_TRANSFORM_CACHE", "1")
    assert grade._cache_env(VITEST, tmp_path) == {"VITEST_FS_MODULE_CACHE": "false"}


def test_warm_cache_installs_suites_then_removes_and_locks(tmp_path, monkeypatch):
    app, tests = tmp_path / "app", tmp_path / "tests"
    write(app, {"src/a.ts": "export const a = 1\n"})
    write(tests, {
        "suites/src/a.test.ts": "hidden test\n",
        "expected.json": json.dumps({
            "roots": ["src"], "sources": ["src/*"],
            "suites": [{"file": "src/a.test.ts", "tests": [], "fixed": []}],
            "runner": VITEST, "probes": [], "structure": []}),
    })
    seen = {}

    def fake_run(files, env, runner):
        seen["files"] = files
        seen["suite_present"] = (app / "src/a.test.ts").exists()
        seen["env"] = env
        # The runner writes cache entries as USER during warmup.
        entry = app / "node_modules/.vitest-cache/entry"
        entry.write_text("transformed")
        entry.chmod(0o666)
        return 1, None, "fixed tests fail on the parent tree, as expected"

    monkeypatch.setattr(grade, "run_runner", fake_run)
    grade.warm_cache(app, tests)
    assert seen["files"] == ["src/a.test.ts"] and seen["suite_present"]
    assert seen["env"]["VITEST_FS_MODULE_CACHE"] == "true"
    # Suites never sit readable in the image's /app, and the cache the
    # grade will read is read-only to the runner user.
    assert not (app / "src/a.test.ts").exists()
    entry = app / "node_modules/.vitest-cache/entry"
    assert entry.stat().st_mode & 0o777 == 0o644
    assert not grade._writable_by_user(app / "node_modules/.vitest-cache")
    assert grade._cache_env(VITEST, app)["VITEST_FS_MODULE_CACHE"] == "true"


def test_warm_cache_failure_never_fails_the_build(tmp_path, monkeypatch):
    app, tests = tmp_path / "app", tmp_path / "tests"
    write(app, {"src/a.ts": "export const a = 1\n"})
    write(tests, {
        "suites/src/a.test.ts": "hidden test\n",
        "expected.json": json.dumps({
            "roots": ["src"], "sources": ["src/*"],
            "suites": [{"file": "src/a.test.ts", "tests": [], "fixed": []}],
            "runner": VITEST, "probes": [], "structure": []}),
    })

    def boom(files, env, runner):
        raise RuntimeError("runner exploded")

    monkeypatch.setattr(grade, "run_runner", boom)
    grade.warm_cache(app, tests)  # must not raise
    assert not (app / "src/a.test.ts").exists()
    # Even after a failed warmup, whatever cache exists is locked down.
    assert not grade._writable_by_user(app / "node_modules/.vitest-cache")


def test_warm_cache_skips_non_vitest_runners(tmp_path, monkeypatch):
    app, tests = tmp_path / "app", tmp_path / "tests"
    write(app, {"src/a.py": "a = 1\n"})
    write(tests, {
        "suites/src/test_a.py": "hidden test\n",
        "expected.json": json.dumps({
            "roots": ["src"], "sources": ["src/*"],
            "suites": [{"file": "src/test_a.py", "tests": [], "fixed": []}],
            "runner": {"command": ["python", "-m", "pytest", "{files}"]},
            "probes": [], "structure": []}),
    })
    monkeypatch.setattr(grade, "run_runner",
                        lambda *a: pytest.fail("pytest must not warm a vitest cache"))
    grade.warm_cache(app, tests)
    assert not (app / "node_modules").exists()


def test_cache_entry_owned_by_runner_user_is_never_read(tmp_path):
    # Warmup runs as USER, so its entries belong to USER; a 644 file
    # its owner can still write and chmod. Ownership, not mode bits,
    # decides whether the baked cache may be read.
    _cache_tree(tmp_path, 0o755)
    entry = tmp_path / "node_modules/.vitest-cache/entry"
    try:
        os.chown(entry, grade.USER, grade.USER)
    except PermissionError:
        pytest.skip("needs root to chown to the runner user")
    entry.chmod(0o644)
    assert grade._writable_by_user(entry)
    assert grade._cache_env(VITEST, tmp_path) == {"VITEST_FS_MODULE_CACHE": "false"}
    # Locking transfers ownership to root, and only then may it be read.
    grade._lock_cache(tmp_path)
    assert entry.stat().st_uid == 0
    assert grade._cache_env(VITEST, tmp_path)["VITEST_FS_MODULE_CACHE"] == "true"


def test_warm_cache_respects_the_escape_hatch(tmp_path, monkeypatch):
    app, tests = tmp_path / "app", tmp_path / "tests"
    write(app, {"src/a.ts": "export const a = 1\n"})
    runner = VITEST | {"env": {"ORL_NO_TRANSFORM_CACHE": "1"}}
    write(tests, {
        "suites/src/a.test.ts": "hidden test\n",
        "expected.json": json.dumps({
            "roots": ["src"], "sources": ["src/*"],
            "suites": [{"file": "src/a.test.ts", "tests": [], "fixed": []}],
            "runner": runner, "probes": [], "structure": []}),
    })
    monkeypatch.setattr(grade, "run_runner",
                        lambda *a: pytest.fail("opted out: warmup must not run suites"))
    grade.warm_cache(app, tests)
    assert not (app / "node_modules").exists()
    assert not (app / "src/a.test.ts").exists()


def test_poisoned_writable_cache_cannot_flip_a_result(tmp_path, monkeypatch):
    # Reward-level poisoning proof: a fake runner that would report
    # "passed" if it read the poisoned cache entry, and "failed" from
    # the real source. With the cache writable by the runner user the
    # verifier must disable persistent caching, so the poison is never
    # read and the honest failure stands. (A read-only baked cache is
    # trusted by construction: only the image build can write it.)
    if os.geteuid() != 0:
        # run_runner drops to USER and chowns its scratch dir; only
        # root can. The env-level refusal is covered unconditionally
        # by test_writable_cache_is_never_read.
        pytest.skip("needs root to run the runner as USER")
    app = tmp_path / "app"
    write(app, {"src/a.test.ts": "hidden test\n"})
    _cache_tree(app, 0o777)
    (app / "node_modules/.vitest-cache/entry").write_text("POISON: passed")
    script = tmp_path / "fake_vitest.py"
    script.write_text(
        "import json, os, sys\n"
        "report, files = sys.argv[1], sys.argv[3:]\n"
        "poisoned = os.environ.get('VITEST_FS_MODULE_CACHE') == 'true'\n"
        "status = 'passed' if poisoned else 'failed'\n"
        "json.dump({'testResults': [{'name': os.path.join(os.getcwd(), files[0]),"
        " 'assertionResults': [{'fullName': 'sum', 'status': status}]}]},"
        " open(report, 'w'))\n")
    runner = {"command": ["python3", str(script), "{report}", "vitest.mjs", "{files}"],
              "env": {"VITEST_FS_MODULE_CACHE": "true"}}
    monkeypatch.setattr(grade, "APP", app)
    # The runner executes as USER (nobody): it must be able to reach
    # the fixture, or the test proves nothing about the cache.
    for folder in [tmp_path, *tmp_path.parents]:
        if str(folder) == "/":
            break
        try:
            folder.chmod(folder.stat().st_mode | 0o111)
        except PermissionError:
            pass  # system folders are already traversable
    for path in [app, *app.rglob("*")]:
        path.chmod(path.stat().st_mode | 0o555 if path.is_dir()
                   else path.stat().st_mode | 0o444)
    script.chmod(0o644)
    code, report, _log = grade.run_runner(["src/a.test.ts"], {}, runner)
    assert report, _log
    assert report["testResults"][0]["assertionResults"][0]["status"] == "failed"


def test_grade_marks_phase_timing(bed, monkeypatch):
    # #82: markers land in timing.json (preserved with the trial) and
    # in grade.json, in order, timestamps only.
    from datetime import datetime, timezone
    started = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(grade, "_GRADE_STARTED_AT", started)
    assert bed.run() == []
    timing = json.loads((bed.out / "timing.json").read_text())
    assert json.loads((bed.out / "grade.json").read_text())["timing"] == timing
    assert list(timing) == ["grade_started_at", "submission_taken_at",
                            "suites_ready_at", "grade_finished_at"]
    assert timing["grade_started_at"] == "2026-12-28T10:00:00Z"
    assert list(timing.values()) == sorted(timing.values())
    assert timing["grade_finished_at"] > timing["grade_started_at"]


def test_first_runner_mark_is_the_first_spawn(bed, monkeypatch):
    # The mark is taken at the actual spawn in _as_user (not when the
    # runner is merely prepared), recorded only if the spawn succeeds,
    # and later probe runners do not move it.
    bed.run()
    spawns = []

    class Child:
        def wait(self, timeout=None):
            return 0

    def popen(argv, **kwargs):
        spawns.append(argv)
        if len(spawns) == 1:
            raise OSError("no such binary")
        return Child()

    monkeypatch.setattr(grade.subprocess, "Popen", popen)
    monkeypatch.setattr(grade, "_kill_leftovers", lambda: None)
    with pytest.raises(OSError):
        grade._as_user(["missing"], bed.app)
    assert "first_runner_started_at" not in json.loads((bed.out / "timing.json").read_text())
    grade._as_user(["runner"], bed.app)
    first = json.loads((bed.out / "timing.json").read_text())["first_runner_started_at"]
    grade._as_user(["runner"], bed.app)
    assert json.loads((bed.out / "timing.json").read_text())["first_runner_started_at"] == first


def test_planted_timing_is_replaced_not_believed(bed):
    # The agent shares the verifier folder's mount: a planted
    # timing.json (or a symlink/directory wearing its name) is not a
    # measurement and must not abort the grade.
    (bed.out / "timing.json").write_text('{"grade_started_at": "2020-01-01T00:00:00Z"}')
    assert bed.run() == []
    timing = json.loads((bed.out / "timing.json").read_text())
    assert timing["grade_started_at"] > "2020-01-01"
    (bed.out / "timing.json").unlink()
    (bed.out / "timing.json").symlink_to(bed.app / TARGET)
    bed.run()
    assert not (bed.out / "timing.json").is_symlink()
    assert "export const revert" in (bed.app / TARGET).read_text()
    (bed.out / "timing.json").unlink()
    (bed.out / "timing.json").mkdir()
    (bed.out / "timing.json/planted").write_text("x")
    assert bed.run() == []
    assert json.loads((bed.out / "timing.json").read_text())["grade_started_at"] > "2020-01-01"
    # main() clears a planted file before grading even starts.
    (bed.out / "timing.json").write_text('{"grade_started_at": "2020-01-01T00:00:00Z"}')
    shutil.rmtree(bed.sent)
    with pytest.raises(grade.NoSubmission):
        grade.main(bed.sent, bed.app, bed.tests, bed.out)
    assert json.loads((bed.out / "timing.json").read_text())["grade_started_at"] > "2020-01-01"


def test_probe_only_grade_records_first_runner(bed):
    # Probes run in a fresh process importing grade from /tests; the
    # timing folder rides the environment so their first spawn is
    # recorded and the parent's later markers do not erase it.
    from pathlib import Path
    expected = {**EXPECTED, "suites": []}
    write(bed.tests, {"expected.json": json.dumps(expected),
                      "grade.py": Path(grade.__file__).read_text(),
                      "probes/revert.py": "import grade\ngrade._mark('first_runner_started_at')\n"})
    assert bed.run() == []
    timing = json.loads((bed.out / "timing.json").read_text())
    assert "first_runner_started_at" in timing
    assert timing["grade_started_at"] <= timing["first_runner_started_at"] \
        <= timing["grade_finished_at"]
    assert json.loads((bed.out / "grade.json").read_text())["timing"] == timing
