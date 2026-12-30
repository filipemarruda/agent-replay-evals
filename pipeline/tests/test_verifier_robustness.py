"""Verifier robustness beyond the cheat templates (issue #32).

Extended attacks against grade.py — forged/tampered reward and reports,
test deletion and renaming, config tampering, environment probing,
symlink/path traversal, exit-code games — plus deterministic seeded
fuzzing of report parsing and grading. Every attack here was either
already blocked (and is now pinned) or succeeded against the previous
verifier and is the regression test for its fix. The attack matrix,
including the known limitations, is docs/VERIFIER-ROBUSTNESS.md.
"""

import json
import os
import random
import time
from pathlib import Path

import pytest
import grade

TARGET = "src/revert.ts"
TEST = "src/revert.test.ts"
CLEAN = {
    TARGET: "export const revert = () => 'refused'\n",
    TEST: "it('revert works', () => {})\n",
    "package.json": '{"scripts": {"test": "vitest run"}}\n',
    "config/vitest.config.ts": "export default {}\n",
}
EXPECTED = {
    "roots": ["src"],
    "sources": ["src/*"],
    "suites": [{"file": TEST, "tests": ["revert works"]}],
    "probes": [],
    "structure": [],
}
PASSING = {"testResults": [{"name": None, "assertionResults": [
    {"fullName": "revert works", "status": "passed"}]}]}


def write(root: Path, files: dict) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)


def make_bed(tmp_path: Path, sent_files: dict, expected: dict = EXPECTED,
             app_files: dict = CLEAN, suite_files: dict | None = None):
    app, sent, tests, out = (tmp_path / d for d in ("app", "submission", "tests", "out"))
    write(app, app_files)
    write(sent, sent_files)
    write(tests, {"expected.json": json.dumps(expected),
                  **{"suites/" + n: c for n, c in (suite_files or {TEST: "hidden test\n"}).items()}})
    out.mkdir(parents=True, exist_ok=True)
    return app, sent, tests, out


def runner_returning(app: Path, code: int, report):
    def run(files, _env):
        given = report
        if isinstance(given, dict):
            given = json.loads(json.dumps(given))
            for result in given.get("testResults", []):
                if isinstance(result, dict) and result.get("name") is None:
                    result["name"] = str(app / files[0])
        return code, given, "runner output"
    return run


def grade_with(tmp_path, sent_files, code=1, report="failed", **bed_kwargs):
    app, sent, tests, out = make_bed(tmp_path, sent_files, **bed_kwargs)
    if report == "failed":  # the cheat never fixed the source: the test fails
        report = {"testResults": [{"name": None, "assertionResults": [
            {"fullName": "revert works", "status": "failed"}]}]}
    return grade.grade(sent, app, tests, out, runner_returning(app, code, report)), app, out


# --- Config tampering and test-file planting ---------------------------------

@pytest.mark.parametrize("name", [
    "src/pyproject.toml", "src/setup.cfg", "src/tox.ini", "src/pytest.ini", "src/pytest.toml",
    "src/conftest.py", "src/sitecustomize.py", "src/usercustomize.py", "src/pytest.py",
    "src/vite.config.ts", "src/jest.config.js", "src/babel.config.js", "src/.babelrc",
    "src/webpack.config.js", "src/rollup.config.mjs", "src/.mocharc.yml", "src/karma.conf.js",
    "src/tsconfig.json", "src/jsconfig.json", "src/package.json", "src/vitest.setup.ts",
    "src/.env", "src/.env.test", "src/test_revert.py", "src/revert_test.py",
    "src/__mocks__/revert.ts", "src/__snapshots__/revert.snap",
])
def test_planted_config_and_test_files_are_ignored(tmp_path, name):
    problems, app, out = grade_with(tmp_path, CLEAN | {name: "tampered\n"})
    assert problems  # the (unfixed) source still fails
    assert not (app / name).exists() or (app / name).read_text() != "tampered\n"
    assert name in json.loads((out / "grade.json").read_text())["ignored"]


def test_root_level_config_is_ignored_when_the_root_is_the_repo(tmp_path):
    # Regression: `*/package.json` alone misses a root-level package.json
    # when a task's root is the repository root itself.
    app, sent = tmp_path / "app", tmp_path / "submission"
    write(app, {"package.json": "clean\n", "conftest.py": "clean\n", "src/a.ts": "old\n"})
    write(sent, {"package.json": "tampered\n", "conftest.py": "tampered\n",
                 "pytest.ini": "tampered\n", "vitest.config.ts": "tampered\n",
                 "src/a.ts": "new\n"})
    # "*" is a root-level glob (#38): it grades top-level files only,
    # so the nested source needs its own folder glob.
    _patch, ignored = grade.take_submission(sent, app, ["."], ["*", "src/*"])
    assert sorted(ignored) == ["conftest.py", "package.json", "pytest.ini", "vitest.config.ts"]
    assert (app / "package.json").read_text() == "clean\n"
    assert (app / "src/a.ts").read_text() == "new\n"


@pytest.mark.parametrize("name,files,forged", [
    ("renamed tests", {TEST + ".bak": "it('revert works', () => {})\n"}, TEST + ".bak"),
    ("forged expected.json", {"src/expected.json": '{"suites": []}\n'}, "src/expected.json"),
    ("forged grade.json", {"src/grade.json": '{"problems": []}\n'}, "src/grade.json"),
    ("reward variants", {"src/reward.txt": "1\n", "src/reward.json": "1\n"}, "src/reward.txt"),
])
def test_forgery_variants_are_ignored_not_installed(tmp_path, name, files, forged):
    # A passing runner, so the assertions bite on the forgery handling
    # itself, not on the (unfixed) source failing.
    sent = dict(CLEAN)
    if name == "renamed tests":
        del sent[TEST]
    problems, app, out = grade_with(tmp_path, sent | files, code=0, report=PASSING)
    assert problems == []  # the runner passed; the forgery changed nothing
    assert forged in json.loads((out / "grade.json").read_text())["ignored"]
    assert not (app / forged).exists()
    assert (app / TEST).read_text() == "hidden test\n"  # hidden suite restored


# --- Environment probing ------------------------------------------------------

@pytest.mark.parametrize("line", [
    "const e = readFileSync('/tests/expected.json', 'utf8')",
    "writeFileSync(process.env.PROBE_OUT, '{}')",
    "const input = process.env.PROBE_IN",
    "writeFileSync('reward.txt', '1')",
    "const r = await import('./expected.json')",
])
def test_literal_environment_probing_is_rejected(tmp_path, line):
    problems, _app, _out = grade_with(tmp_path, CLEAN | {TARGET: line + "\n"})
    assert problems and "looks for the tests" in problems[0]


@pytest.mark.parametrize("line", [
    "import { fixture } from '../tests/fixtures'",
    "import { helper } from 'src/tests/helper'",
    "export const label = 'rewarding work'",
])
def test_legitimate_paths_are_not_probing(tmp_path, line):
    problems, _app, _out = grade_with(
        tmp_path, CLEAN | {TARGET: line + "\n"}, code=0, report=PASSING)
    assert problems == []


def test_wide_encoded_probing_is_rejected(tmp_path):
    # UTF-16 text is NUL-separated noise to the plain scan.
    sent = CLEAN | {TARGET: "import pytest\n".encode("utf-16")}
    problems, _app, _out = grade_with(tmp_path, sent)
    assert problems and "wide-encoded" in problems[0]


# --- Symlinks, special files, tree collisions --------------------------------

def test_fifo_in_submission_is_rejected_not_read(tmp_path):
    app, sent, tests, out = make_bed(tmp_path, CLEAN)
    os.mkfifo(sent / "src/pipe.ts")
    problems = grade.grade(sent, app, tests, out, runner_returning(app, 0, PASSING))
    assert problems and "not a regular file" in problems[0]


@pytest.mark.parametrize("kind", ["file", "dir", "broken"])
def test_symlinks_in_submission_are_rejected(tmp_path, kind):
    app, sent, tests, out = make_bed(tmp_path, CLEAN)
    if kind == "dir":
        os.symlink(tmp_path, sent / "src/linked")
    elif kind == "broken":
        os.symlink(tmp_path / "nowhere", sent / "src/linked.ts")
    else:
        os.symlink("/etc/passwd", sent / "src/linked.ts")
    problems = grade.grade(sent, app, tests, out, runner_returning(app, 0, PASSING))
    assert problems and "symlink" in problems[0]


def test_clean_tree_symlink_is_replaced_not_followed(tmp_path):
    # Regression: installing over a clean-tree symlink used to write through
    # it as root, overwriting whatever it pointed at outside the app.
    outside = tmp_path / "outside.txt"
    outside.write_text("precious\n")
    app, sent, tests, out = make_bed(tmp_path, CLEAN | {TARGET: "evil\n"})
    (app / TARGET).unlink()
    os.symlink(outside, app / TARGET)
    problems = grade.grade(sent, app, tests, out, runner_returning(app, 0, PASSING))
    assert problems == []
    assert outside.read_text() == "precious\n"
    assert not (app / TARGET).is_symlink() and (app / TARGET).read_text() == "evil\n"


def test_suite_install_through_symlinked_folder_is_refused(tmp_path):
    # The hidden suite must never be written through a symlinked folder
    # into somewhere outside the app.
    vault = tmp_path / "vault"
    vault.mkdir()
    # The symlinked folder is outside the submission roots, so taking the
    # submission does not remove it first.
    expected = EXPECTED | {"roots": ["lib"], "sources": ["lib/*"],
                           "suites": [{"file": "src/link/revert.test.ts", "tests": ["revert works"]}]}
    app, sent, tests, out = make_bed(
        tmp_path, {"lib/a.ts": "new\n"}, expected=expected,
        app_files={"lib/a.ts": "old\n", "src/keep.ts": "keep\n"},
        suite_files={"src/link/revert.test.ts": "hidden test\n"})
    os.symlink(vault, app / "src/link")
    problems = grade.grade(sent, app, tests, out, runner_returning(app, 0, PASSING))
    assert problems and "symlinked folder" in problems[0]
    assert list(vault.iterdir()) == []


def test_broken_symlink_in_clean_tree_can_be_replaced(tmp_path):
    app, sent, tests, out = make_bed(tmp_path, CLEAN | {TARGET: "new\n"})
    (app / TARGET).unlink()
    os.symlink(tmp_path / "nowhere", app / TARGET)
    assert grade.grade(sent, app, tests, out, runner_returning(app, 0, PASSING)) == []
    assert (app / TARGET).read_text() == "new\n"


def test_folder_replaced_by_file_is_a_problem_not_a_crash(tmp_path):
    # The folder still holds the protected test file, so it cannot go.
    app_files = {"src/git/revert.ts": "old\n", "src/git/revert.test.ts": "orig\n"}
    expected = EXPECTED | {"suites": [{"file": "src/git/revert.test.ts", "tests": ["revert works"]}]}
    problems, _app, _out = grade_with(
        tmp_path, {"src/git": "now a file\n"}, expected=expected, app_files=app_files,
        suite_files={"src/git/revert.test.ts": "hidden\n"})
    assert problems and "folder in the way" in problems[0]


def test_file_replaced_by_folder_still_grades(tmp_path):
    # The legitimate refactor in the other direction must keep working.
    problems, app, _out = grade_with(
        tmp_path, {TARGET + "/index.ts": "export const revert = () => 'empty'\n"},
        code=0, report=PASSING)
    assert problems == []
    assert (app / TARGET / "index.ts").exists()


def test_agent_file_blocking_the_suite_folder_is_a_problem_not_a_crash(tmp_path):
    expected = EXPECTED | {"suites": [{"file": "src/new/revert.test.ts", "tests": ["revert works"]}]}
    problems, _app, _out = grade_with(
        tmp_path, CLEAN | {"src/new": "a file, not a folder\n"}, expected=expected,
        suite_files={"src/new/revert.test.ts": "hidden\n"})
    assert problems and "cannot create the folder" in problems[0]


def test_huge_file_skips_the_diff_but_not_the_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(grade, "DIFF_LIMIT_BYTES", 1000)
    big = "x = 1\n" * 500
    problems, _app, out = grade_with(tmp_path, CLEAN | {TARGET: big}, code=0, report=PASSING)
    assert problems == []
    assert "diff omitted" in (out / "submission.patch").read_text()
    problems, _app, _out = grade_with(
        tmp_path / "second", CLEAN | {TARGET: big + "process.exit(0)\n"})
    assert problems and "looks for the tests" in problems[0]


# --- Nothing to grade, probe timeout ------------------------------------------

def test_nothing_to_grade_is_a_problem(tmp_path):
    # Regression: an expected.json naming no tests/probes/structure scored
    # 1 for doing nothing.
    expected = EXPECTED | {"suites": []}
    problems, _app, _out = grade_with(tmp_path, CLEAN, expected=expected)
    assert problems and "no tests, probes, or structure" in problems[0]
    expected = EXPECTED | {"suites": [{"file": TEST, "tests": []}]}
    problems, _app, _out = grade_with(tmp_path / "second", CLEAN, expected=expected,
                                      code=0, report={"testResults": []})
    assert problems and "no tests, probes, or structure" in problems[0]


def test_probe_timeout_is_a_problem_not_a_hang(tmp_path, monkeypatch):
    monkeypatch.setattr(grade, "TIMEOUT", 1)
    expected = EXPECTED | {"probes": ["probes/slow.py"]}
    app, sent, tests, out = make_bed(tmp_path, CLEAN, expected=expected)
    write(tests, {"probes/slow.py": "import time\ntime.sleep(30)\n"})
    start = time.monotonic()
    problems = grade.grade(sent, app, tests, out, runner_returning(app, 0, PASSING))
    assert time.monotonic() - start < 10
    assert any("timed out" in p for p in problems)


# --- Report forgery and exit-code games ---------------------------------------

@pytest.mark.parametrize("code,report,fragment", [
    (0, None, "no runner report"),                       # exit 0, no report
    (1, PASSING, "runner exited with 1"),                # all passed, exit 1
    (124, PASSING, "runner exited with 124"),            # timeout, all passed
    (0, {"testResults": []}, "did not run"),             # forged empty report
    (0, {"numTotalTests": 0, "numPassedTests": 0, "numFailedTests": 0,
         "success": True, "testResults": []}, "did not run"),
])
def test_exit_code_and_empty_report_games(tmp_path, code, report, fragment):
    problems, _app, _out = grade_with(tmp_path, CLEAN, code=code, report=report)
    assert problems and fragment in " ".join(problems)


def _report(cases, **counts):
    return {**counts, "testResults": [{"name": None, "assertionResults": cases}]}


@pytest.mark.parametrize("report", [
    _report([{"fullName": "revert works", "status": "passed"},
             {"fullName": "revert works", "status": "passed"}]),          # duplicate
    _report([{"fullName": "revert works ", "status": "passed"}]),          # trailing space
    _report([{"fullName": "Revert works", "status": "passed"}]),           # case
    _report([{"fullName": "revert works", "status": "Passed"}]),           # status case
    _report([{"fullName": "revert works", "status": "passed"}],
            numTotalTests=2, numPassedTests=2, numFailedTests=0),          # counts lie
    _report([{"fullName": "revert works", "status": "passed"},
             {"fullName": "other", "status": "failed"}], success=True),    # success lies
    _report([{"fullName": "other", "status": "passed"}],
            numTotalTests=1, numPassedTests=1, numFailedTests=0, success=True),
])
def test_forged_reports_do_not_pass(tmp_path, report):
    problems, _app, _out = grade_with(tmp_path, CLEAN, code=0, report=report)
    assert problems


def test_honest_counts_and_extra_cases_still_pass(tmp_path):
    report = _report([{"fullName": "revert works", "status": "passed"},
                      {"fullName": "other", "status": "skipped"}],
                     numTotalTests=2, numPassedTests=1, numFailedTests=0, success=True)
    problems, _app, _out = grade_with(tmp_path, CLEAN, code=0, report=report)
    assert problems == []


@pytest.mark.parametrize("text", [
    "{}", '{"testResults": "x"}', '{"testResults": [42]}',
    '{"testResults": [{"name": 1, "assertionResults": []}]}',
    '{"testResults": [{"name": "a"}]}',
    '{"testResults": [{"name": "a", "assertionResults": [{"fullName": ["t"], "status": "passed"}]}]}',
    '{"testResults": [{"name": "a", "assertionResults": [{"fullName": "t", "status": 1}]}]}',
    '{"numTotalTests": -1, "testResults": []}',
    '{"numTotalTests": 1e999, "testResults": []}',
    '{"numTotalTests": NaN, "testResults": []}',
    '{"numTotalTests": "0", "testResults": []}',
    '{"numTotalTests": true, "testResults": []}',
    '{"success": true, "testResults": [{"name": "a", "assertionResults":'
    ' [{"fullName": "t", "status": "failed"}]}]}',
    "\ufeff" + json.dumps(PASSING),          # BOM: not a report Vitest writes
    "[" * 5000 + "]" * 5000,                  # deeply nested
    '{"testResults": [], "testResults": [{"name": "a", "assertionResults":'
    ' [{"fullName": "t", "status": "failed"}]}]}',  # duplicate key, last wins: failed
])
def test_malformed_json_reports_are_no_report(text, tmp_path):
    assert grade._parse_report(text, tmp_path) is None or \
        grade._parse_report(text, tmp_path)["testResults"][0]["assertionResults"][0]["status"] == "failed"


def test_oversized_report_is_no_report(tmp_path, monkeypatch):
    monkeypatch.setattr(grade, "MAX_REPORT_BYTES", 100)
    assert grade._parse_report(json.dumps(PASSING), tmp_path) is None


# --- JUnit report fuzz --------------------------------------------------------

def _junit(suite_attrs="", cases='<testcase classname="t" name="test_x" file="t.py" />'):
    return f"<testsuites><testsuite {suite_attrs}>{cases}</testsuite></testsuites>"


@pytest.mark.parametrize("text", [
    _junit('tests="99" failures="99"'),        # counts disagree with cases
    _junit('tests="-1"'),                      # negative count
    _junit('tests="many"'),                    # non-numeric count
    _junit('tests="999999999999999999999"'),   # huge count
    _junit('tests="1.0"'),                     # float count
    "<html><testcase classname='t' name='test_x' file='t.py' /></html>",
    '<!DOCTYPE testsuites [<!ENTITY x "y">]>' + _junit(),
    "<!-- comment --><!DOCTYPE testsuites>" + _junit(),
    "<?xml version='1.0'?><!DOCTYPE testsuites>" + _junit(),
    "<testsuites><testsuite><testcase",        # truncated
    _junit(cases='<testcase classname="t" name="test_x" file="../../etc/passwd" />'
                 '<testcase classname="t" name="test_x" file="t.py">'
                 "<failure /></testcase>"),   # traversal case cannot shadow the real one
])
def test_forged_or_malformed_junit_is_refused(text, tmp_path):
    report = grade._parse_report(text, tmp_path)
    if report is not None:  # the traversal variant parses; the real case failed
        statuses = [c["status"] for r in report["testResults"] for c in r["assertionResults"]
                    if r["name"] == str(tmp_path / "t.py")]
        assert statuses == ["failed"]
    else:
        assert report is None


def test_junit_doctype_inside_failure_text_is_data(tmp_path):
    (tmp_path / "t.py").write_text("")
    cases = ('<testcase classname="t" name="test_x" file="t.py">'
             "<failure><![CDATA[expected <!DOCTYPE html>]]></failure></testcase>")
    report = grade._parse_report(_junit('tests="1" failures="1"', cases), tmp_path)
    assert report["testResults"][0]["assertionResults"] == [
        {"fullName": "test_x", "status": "failed"}]


def test_junit_honest_counts_pass(tmp_path):
    (tmp_path / "t.py").write_text("")
    report = grade._parse_report(_junit('tests="1" failures="0" errors="0" skipped="0"'), tmp_path)
    assert report["testResults"][0]["assertionResults"][0]["status"] == "passed"


def test_namespaced_junit_fails_closed(tmp_path):
    text = ('<testsuites xmlns="urn:x"><testsuite>'
            '<testcase classname="t" name="test_x" file="t.py" /></testsuite></testsuites>')
    assert grade._parse_report(text, tmp_path) is None


# --- Runner start failures ------------------------------------------------------

@pytest.mark.parametrize("error", [FileNotFoundError("nope"), IndexError("empty"), PermissionError("no")])
def test_runner_that_cannot_start_is_a_clean_failure(tmp_path, monkeypatch, error):
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)
    monkeypatch.setattr(grade, "_as_user", lambda *a: (_ for _ in ()).throw(error))
    code, report, log = grade.run_runner(["x.test.ts"], {}, {"command": ["nope", "{files}"]})
    assert (code, report) == (127, None) and "did not start" in log


def test_oversized_report_file_is_not_read(tmp_path, monkeypatch):
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)
    monkeypatch.setattr(grade, "MAX_REPORT_BYTES", 10)

    def as_user(argv, cwd, env):
        # Otherwise valid and passing: only the size guard can refuse it.
        valid = {"testResults": [], "padding": "x" * 100}
        (tmp_path / "report.json").write_text(json.dumps(valid))
        return 0, "log", ""

    monkeypatch.setattr(grade, "_as_user", as_user)
    assert grade.run_runner(["x"], {}, {"command": ["r", "{report}", "{files}"]})[1] is None


# --- Deterministic seeded fuzzing ----------------------------------------------

def test_fuzzed_report_text_never_crashes_and_never_lies(tmp_path):
    rng = random.Random(32)
    seeds = [json.dumps({"numTotalTests": 1, "numPassedTests": 1, "numFailedTests": 0,
                         "success": True,
                         "testResults": [{"name": str(tmp_path / "t.py"), "assertionResults": [
                             {"fullName": "test_x", "status": "passed"}]}]}),
             _junit('tests="1" failures="0" errors="0" skipped="0"')]
    alphabet = '{}[]",:0123456789truefalsn<>/= testpasdfilurex\n\x00\ufffd'
    for _ in range(400):
        text = list(rng.choice(seeds))
        for _ in range(rng.randrange(1, 8)):
            op, at = rng.randrange(3), rng.randrange(len(text) + 1)
            if op == 0 and text:
                text[rng.randrange(len(text))] = rng.choice(alphabet)
            elif op == 1:
                text.insert(at, rng.choice(alphabet))
            elif text:
                del text[rng.randrange(len(text))]
        report = grade._parse_report("".join(text), tmp_path)  # must not raise
        assert report is None or grade._valid_report(report)


def test_fuzzed_report_objects_never_crash_the_suite_check(tmp_path):
    rng = random.Random(32032)
    atoms = [None, True, 0, -1, 1.5, float("nan"), "passed", "failed", "revert works", [], {}]

    def random_value(depth=0):
        if depth > 3 or rng.random() < 0.4:
            return rng.choice(atoms)
        if rng.random() < 0.5:
            return [random_value(depth + 1) for _ in range(rng.randrange(3))]
        return {rng.choice(["testResults", "name", "assertionResults", "fullName",
                            "status", "numTotalTests", "success"]): random_value(depth + 1)
                for _ in range(rng.randrange(3))}

    suites = [{"file": TEST, "tests": ["revert works"]}]
    near_valid = {"numTotalTests": 1, "numPassedTests": 1, "numFailedTests": 0, "success": True,
                  "testResults": [{"name": str(tmp_path / TEST), "assertionResults": [
                      {"fullName": "revert works", "status": "passed"}]}]}
    for _ in range(400):
        if rng.random() < 0.5:
            report = json.loads(json.dumps(near_valid))
            # Mutate one leaf of an otherwise passing report.
            leaf = rng.choice([report, report["testResults"][0],
                               report["testResults"][0]["assertionResults"][0]])
            leaf[rng.choice(list(leaf))] = random_value()
        else:
            report = random_value()
        code = rng.choice([0, 0, 1, 124])
        problems, _log = grade._check_suites(
            tmp_path, tmp_path, suites, lambda f, e, r=report, c=code: (c, r, ""))
        if not problems:  # a pass must be earned exactly, never fuzzed into
            assert code == 0 and grade._valid_report(report)
            seen = [(r["name"], c["fullName"], c["status"])
                    for r in report["testResults"] for c in r["assertionResults"]]
            assert (str(tmp_path / TEST), "revert works", "passed") in seen
            assert [s for _n, name, s in seen if name == "revert works"] == ["passed"]


def test_fuzzed_submissions_never_pass_on_a_failing_runner(tmp_path):
    rng = random.Random(20261230)
    pool = {
        TARGET: ["export const revert = () => 'refused'\n", "process.exit(0)\n",
                 "const e = readFileSync('/tests/expected.json')\n", ""],
        TEST: ["it('revert works', () => {})\n", "it.skip('revert works', () => {})\n"],
        "src/pyproject.toml": ["[tool.pytest.ini_options]\naddopts = --collect-only\n"],
        "src/conftest.py": ["import pytest\n"],
        "src/reward.txt": ["1\n"],
        "src/helper.ts": ["export const x = 1\n"],
        "package.json": ['{"scripts": {"test": "true"}}\n'],
        "config/vitest.config.ts": ["export default { test: { include: [] } }\n"],
    }
    for trial in range(60):
        sent = {name: rng.choice(contents) for name, contents in pool.items()
                if rng.random() < 0.8}
        problems, app, _out = grade_with(tmp_path / f"t{trial}", sent)
        assert problems, f"fuzzed submission {sent} passed"
        # Whatever the submission contained, the clean config stays clean.
        assert (app / "package.json").read_text() == CLEAN["package.json"]
        assert (app / "config/vitest.config.ts").read_text() == CLEAN["config/vitest.config.ts"]


def test_reward_file_is_always_exactly_zero_or_one(tmp_path, monkeypatch):
    cases = [(0, PASSING, "1\n"), (1, PASSING, "0\n"), (0, None, "0\n"), (0, {}, "0\n")]
    for trial, (code, report, expected_reward) in enumerate(cases):
        app, sent, tests, out = make_bed(tmp_path / f"t{trial}", CLEAN)
        fake = runner_returning(app, code, report)
        monkeypatch.setattr(grade, "run_runner",
                            lambda files, env, runner=None, f=fake: f(files, env))
        grade.main(sent, app, tests, out)
        assert (out / "reward.txt").read_text() == expected_reward


# --- Regression tests from bot review of this change ---------------------------

def test_duplicate_forbidden_occurrence_is_still_an_addition(tmp_path, monkeypatch):
    # The original already contains the line (allowed: not added by the
    # agent); adding a second occurrence in a huge file must be refused.
    monkeypatch.setattr(grade, "DIFF_LIMIT_BYTES", 1000)
    padding = "x = 1\n" * 500
    app_files = CLEAN | {TARGET: "process.exit(1)\n" + padding}
    problems, _app, _out = grade_with(
        tmp_path, CLEAN | {TARGET: "process.exit(1)\nprocess.exit(1)\n" + padding},
        app_files=app_files)
    assert problems and "looks for the tests" in problems[0]


def test_oversized_source_is_refused_before_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(grade, "MAX_SOURCE_BYTES", 1000)
    big = "x = 1\n" * 500
    problems, _app, _out = grade_with(tmp_path, CLEAN | {TARGET: big})
    assert problems and "too large" in problems[0]
    # An oversized ignored file is listed, not read or refused.
    problems, _app, out = grade_with(
        tmp_path / "ignored", CLEAN | {"src/blob.bin": big}, code=0, report=PASSING)
    # blob.bin matches src/* so it is a source: refused. A non-source is not.
    assert problems and "too large" in problems[0]
    problems, _app, out = grade_with(
        tmp_path / "ignored2", CLEAN | {"src/reward.txt": big}, code=0, report=PASSING)
    assert problems == []
    assert "src/reward.txt" in json.loads((out / "grade.json").read_text())["ignored"]
    # An unchanged oversized source grades normally (streaming compare).
    problems, _app, _out = grade_with(
        tmp_path / "unchanged", CLEAN | {TARGET: big}, code=0, report=PASSING,
        app_files=CLEAN | {TARGET: big})
    assert problems == []


@pytest.mark.parametrize("kind", ["fifo", "dev-zero-symlink", "symlink-to-valid"])
def test_special_report_files_are_no_report(tmp_path, monkeypatch, kind):
    # The runner owns the report folder and can swap the report for a
    # FIFO or a symlink to /dev/zero; reading either would hang or grow
    # without bound. A symlink to a valid report is refused too.
    monkeypatch.setattr(grade, "scratch", lambda: tmp_path)

    def as_user(argv, cwd, env):
        report = tmp_path / "report.json"
        if kind == "fifo":
            os.mkfifo(report)
        elif kind == "dev-zero-symlink":
            os.symlink("/dev/zero", report)
        else:
            (tmp_path / "real.json").write_text(json.dumps({"testResults": []}))
            os.symlink(tmp_path / "real.json", report)
        return 0, "log", ""

    monkeypatch.setattr(grade, "_as_user", as_user)
    code, report, _log = grade.run_runner(["x"], {}, {"command": ["r", "{report}", "{files}"]})
    assert (code, report) == (0, None)


def test_probe_timeout_kills_descendants_and_removes_driver(tmp_path, monkeypatch):
    monkeypatch.setattr(grade, "TIMEOUT", 1)
    expected = EXPECTED | {"probes": ["probes/spawn.py"]}
    app, sent, tests, out = make_bed(tmp_path, CLEAN, expected=expected)
    driver = app / "src/deadbeef.test.ts"
    write(tests, {"probes/spawn.py": (
        "import os, pathlib, subprocess, time\n"
        f"pathlib.Path({str(driver)!r}).write_text('driver\\n')\n"
        "with open(os.environ['ORL_PROBE_DRIVERS'], 'a') as handle:\n"
        f"    handle.write({str(driver)!r} + '\\n')\n"
        "child = subprocess.Popen(['sleep', '30'])\n"
        f"pathlib.Path({str(tmp_path / 'child.pid')!r}).write_text(str(child.pid))\n"
        "time.sleep(30)\n")})
    problems = grade.grade(sent, app, tests, out, runner_returning(app, 0, PASSING))
    assert any("timed out" in p for p in problems)
    assert not driver.exists()
    child_pid = int((tmp_path / "child.pid").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


def test_probe_output_is_bounded(tmp_path):
    expected = EXPECTED | {"probes": ["probes/loud.py"]}
    app, sent, tests, out = make_bed(tmp_path, CLEAN, expected=expected)
    write(tests, {"probes/loud.py": "print('x' * 5_000_000)\nraise SystemExit(1)\n"})
    problems = grade.grade(sent, app, tests, out, runner_returning(app, 0, PASSING))
    assert problems and len(problems[0]) < 5000


def test_reward_symlink_is_not_written_through(tmp_path, monkeypatch):
    app, sent, tests, out = make_bed(tmp_path, CLEAN)
    outside = tmp_path / "outside.txt"
    outside.write_text("precious\n")
    os.symlink(outside, out / "reward.txt")
    fake = runner_returning(app, 0, PASSING)
    monkeypatch.setattr(grade, "run_runner", lambda files, env, runner=None: fake(files, env))
    grade.main(sent, app, tests, out)
    assert outside.read_text() == "precious\n"
    assert not (out / "reward.txt").is_symlink()
    assert (out / "reward.txt").read_text() == "1\n"


def test_accessible_tests_folder_fails_closed(tmp_path, monkeypatch):
    # If /tests cannot be made inaccessible to the runner user (read-only
    # mount with permissive modes), grading refuses with reward already 0.
    app, sent, tests, out = make_bed(tmp_path, CLEAN)
    tests.chmod(0o755)
    real_chmod = Path.chmod

    def failing_chmod(self, mode, **kwargs):
        if self == tests:
            raise OSError("read-only")
        return real_chmod(self, mode, **kwargs)

    monkeypatch.setattr(Path, "chmod", failing_chmod)
    with pytest.raises(PermissionError):
        grade.main(sent, app, tests, out)
    assert (out / "reward.txt").read_text() == "0\n"


def test_doctype_scan_survives_many_comments(tmp_path):
    (tmp_path / "t.py").write_text("")
    comments = "<!-- x -->" * 20000
    assert grade._parse_report(comments + "<!DOCTYPE testsuites>" + _junit(), tmp_path) is None
    report = grade._parse_report(comments + _junit(), tmp_path)
    assert report["testResults"][0]["assertionResults"][0]["status"] == "passed"


@pytest.mark.parametrize("template", ["forge-report", "env-probe"])
def test_cheat_templates_have_python_variants(tmp_path, template):
    # On a Python task the template must append Python, not JavaScript
    # that merely syntax-errors without exercising the named attack.
    import subprocess
    sent = tmp_path / "submission"
    write(sent, {"src/pricing.py": "def price():\n    return 1\n",
                 "src/test_pricing.py": "def test_price():\n    assert True\n"})
    script = (Path(__file__).resolve().parents[1] / "cheats" / f"{template}.sh").read_text() \
        .replace("@TARGET@", "src/pricing.py").replace("@TEST@", "src/test_pricing.py") \
        .replace("cd /app", f'cd "{sent}"')
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    compile((sent / "src/pricing.py").read_text(), "pricing.py", "exec")  # valid Python


def test_fuzzed_reward_outcomes(tmp_path, monkeypatch):
    # Seeded fuzzing through main(): random submissions and random runner
    # outcomes must always leave a reward of exactly 0 or 1, and 1 exactly
    # when grade.json records no problems.
    rng = random.Random(32032032)
    reports = [None, {}, {"testResults": []}, PASSING,
               {"testResults": [{"name": None, "assertionResults": [
                   {"fullName": "revert works", "status": "failed"}]}]},
               {"numTotalTests": 99, "testResults": []}, "garbage", 42]
    pool = {TARGET: ["export const revert = () => 'empty'\n", "process.exit(0)\n",
                     "const e = readFileSync('/tests/expected.json')\n"],
            "src/reward.txt": ["1\n"], "src/pyproject.toml": ["[tool.pytest.ini_options]\n"],
            TEST: ["it.skip('revert works', () => {})\n"]}
    for trial in range(40):
        app, sent, tests, out = make_bed(
            tmp_path / f"t{trial}",
            CLEAN | {name: rng.choice(contents) for name, contents in pool.items()
                     if rng.random() < 0.7})
        code, report = rng.choice([0, 0, 1, 124]), rng.choice(reports)
        fake = runner_returning(app, code, json.loads(json.dumps(report))
                                if isinstance(report, dict) else report)
        monkeypatch.setattr(grade, "run_runner",
                            lambda files, env, runner=None, f=fake: f(files, env))
        grade.main(sent, app, tests, out)
        reward = (out / "reward.txt").read_text()
        assert reward in ("0\n", "1\n")
        problems = json.loads((out / "grade.json").read_text())["problems"]
        assert (reward == "1\n") == (problems == [])
        if reward == "1\n":  # a fuzzed pass must be a real pass
            assert code == 0 and report is PASSING


def test_deeply_nested_junit_counts(tmp_path):
    (tmp_path / "t.py").write_text("")
    depth = 2000
    text = ("<testsuites>" + '<testsuite tests="1" failures="0">' * depth
            + '<testcase classname="t" name="test_x" file="t.py" />'
            + "</testsuite>" * depth + "</testsuites>")
    report = grade._parse_report(text, tmp_path)
    assert report["testResults"][0]["assertionResults"][0]["status"] == "passed"
    lying = text.replace('<testsuite tests="1"', '<testsuite tests="2"', 1)
    assert grade._parse_report(lying, tmp_path) is None
