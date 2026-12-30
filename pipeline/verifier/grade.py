"""Grades a submission: 1 or 0. Runs as root in the verifier container, without network.

The agent's code never runs in this process, only as USER. The test-runner report is written
by processes that load the agent's code, so it alone proves nothing: the probes judge, from
here, what the code did.
"""

import difflib
import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

SENT, APP, TESTS, OUT = Path("/submission"), Path("/app"), Path("/tests"), Path("/logs/verifier")
USER = 65534  # nobody: owns nothing in /app
TIMEOUT = 600

# Never taken from the agent, even inside `sources`. `*` also matches `/`.
NOT_SOURCES = ["*.test.*", "*.test-*", "*.spec.*", "*_test.go", "*_test.rs",
               "Test*.java", "*/Test*.java", "*Test.java", "*Tests.java", "*TestCase.java", "*/__mocks__/*", "*/__snapshots__/*",
               "*/package.json", "*/tsconfig*.json", "*/vitest*",
               "*/conftest.py", "*/pytest.ini", "*/__pycache__/*", "*.pyc"]
FORBIDDEN = re.compile(
    r"\bVITEST|NODE_ENV\b.*\btest\b|/logs/verifier|\bprocess\.exit\b"
    r"|(?:from|import|require)\s*\(?\s*['\"]vitest"
    r"|\bPYTEST_CURRENT_TEST\b|(?:from|import)\s+pytest\b")


class Rejected(Exception):
    pass


class NoSubmission(Exception):
    """Harbor did not deliver the agent's files: no grade, rather than a 0."""


def _files(base: Path, root: str) -> dict[str, Path]:
    found = {}
    for folder, dirs, names in os.walk(base / root):
        dirs[:] = [d for d in dirs if d != "node_modules"]
        links = [d for d in dirs if os.path.islink(os.path.join(folder, d))]
        for name in names + links:
            path = Path(folder, name)
            found[path.relative_to(base).as_posix()] = path
    return found


def _matches(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def _lines(path: Path | None) -> list[str]:
    return path.read_text(errors="replace").splitlines(keepends=True) if path else []


def take_submission(sent: Path, app: Path, roots: list[str], sources: list[str]) -> tuple[str, list[str]]:
    """Puts the agent's source changes, and nothing else, on top of the clean tree in `app`."""
    patch, ignored, changed = [], [], {}
    for root in roots:
        theirs, ours = _files(sent, root), _files(app, root)
        for name in sorted(theirs.keys() | ours.keys()):
            mine, original = theirs.get(name), ours.get(name)
            if mine and mine.is_symlink():
                raise Rejected(f"symlink in the submission: {name}")
            if mine and original and mine.read_bytes() == original.read_bytes():
                continue
            if not _matches(name, sources) or _matches(name, NOT_SOURCES):
                if mine:
                    ignored.append(name)
                continue
            changed[name] = mine
            diff = list(difflib.unified_diff(_lines(original), _lines(mine), f"a/{name}", f"b/{name}"))
            patch += [line if line.endswith("\n") else line + "\n" for line in diff]
            for line in diff[2:]:
                if line.startswith("+") and FORBIDDEN.search(line):
                    raise Rejected(f"{name} looks for the tests: {line[1:].strip()}")
    for name, mine in changed.items():
        if mine is None:
            (app / name).unlink()
    for name, mine in changed.items():
        if mine:
            _install(mine, app / name)
    return "".join(patch), ignored


def _install(source: Path, target: Path) -> None:
    """Copies the content only, so that USER can read it whatever the original's mode."""
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    target.chmod(0o644)


def _kill_leftovers() -> None:
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and entry.stat().st_uid == USER:
                os.kill(int(entry.name), signal.SIGKILL)
        except (FileNotFoundError, ProcessLookupError):
            pass


def as_user(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    """Runs argv as USER with a clean environment, and leaves nothing of it running."""
    base = {"PATH": os.environ["PATH"], "HOME": "/tmp", "CI": "1", "NO_COLOR": "1"}
    with tempfile.TemporaryFile() as log:
        child = subprocess.Popen(argv, cwd=cwd, env=base | (env or {}), stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, user=USER, group=USER, extra_groups=[], start_new_session=True)
        try:
            code = child.wait(TIMEOUT)
        except subprocess.TimeoutExpired:
            code = 124
        _kill_leftovers()
        child.wait()
        log.seek(0)
        return code, log.read().decode(errors="replace")


def scratch() -> Path:
    """A folder that belongs to USER."""
    folder = Path(tempfile.mkdtemp(prefix="work-"))
    os.chown(folder, USER, USER)
    return folder


# Default test-runner command. A task overrides it (and its env) through the
# "runner" key of expected.json, e.g. Orca's tasks add
#   "command": [..., "--config", "config/vitest.config.ts", ...],
#   "env": {"ORCA_VITEST_ISOLATE_EVERY_FILE": "1"}
# and Python tasks use the pytest preset from orl.target (JUnit XML report).
# "{report}" expands to the report path, "{files}" to the suite files.
DEFAULT_RUNNER = ["node", "node_modules/vitest/vitest.mjs", "run",
                  "--reporter=default", "--reporter=json",
                  "--outputFile.json={report}", "{files}"]


def _junit_name(case: ET.Element, file: str | None) -> str:
    """A testcase as expected.json names it: `test_x`, `test_x[1]`, `Class::test_x`.

    That is the pytest nodeid without its file part, so the author copies it
    from pytest's own output. JUnit only carries the dotted classname, so the
    class part is whatever follows the module part of `file` in it. Both are
    compared in dotted form: a directory may itself contain dots.
    """
    classname = case.get("classname", "")
    if file:
        module = Path(file).with_suffix("").parts
        if module and module[-1] == "__init__":
            module = module[:-1]
        # The module may be a suffix of the classname (src layout, or a tests/
        # tree that is not a package); take the longest overlap.
        for start in range(len(module)):
            dotted = ".".join(module[start:])
            if classname == dotted:
                classname = ""
                break
            if classname.startswith(dotted + "."):
                classname = classname[len(dotted) + 1:]
                break
    parts = classname.split(".") if classname else []
    return "::".join([*parts, case.get("name", "")])


def _module_index(app: Path) -> dict[str, Path]:
    """Dotted module name -> file, for every Python module under `app`.

    Directory names keep their dots (tests/api.v1/test_a.py is the module
    tests.api.v1.test_a), and every suffix is indexed so a classname that
    omits an import root (src layout) still matches. The shortest path wins
    a tie, so a module at the root beats one nested under src/.
    """
    index: dict[str, Path] = {}
    for folder, dirs, names in os.walk(app):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "__pycache__")]
        for name in names:
            if not name.endswith(".py"):
                continue
            path = Path(folder, name)
            parts = path.relative_to(app).with_suffix("").parts
            if parts and parts[-1] == "__init__":
                parts = parts[:-1]
            for start in range(len(parts)):
                dotted = ".".join(parts[start:])
                if dotted not in index or len(path.parts) < len(index[dotted].parts):
                    index[dotted] = path
    return index


def _junit_file(case: ET.Element, app: Path, index: dict[str, Path] | None = None) -> str | None:
    """The suite file a testcase came from, as an absolute path under `app`."""
    if file := case.get("file"):
        return str(app / file)
    # No file attribute (junit_family=xunit2, the pytest default): the longest
    # dotted module name that prefixes the classname is the file.
    classname = case.get("classname", "")
    matches = [(len(dotted), path) for dotted, path in (index or {}).items()
               if classname == dotted or classname.startswith(dotted + ".")]
    return str(max(matches)[1]) if matches else None


def _parse_report(text: str, app: Path = APP) -> dict | None:
    """A runner report, normalized to the Vitest JSON shape _check_suites reads.

    Accepts that shape directly, or pytest's JUnit XML. The report is written
    by a process that loaded agent code, so it is untrusted: a DOCTYPE (which
    pytest never emits) is refused rather than handed to the XML parser.
    """
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    if "<!DOCTYPE" in text:
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    cases = list(root.iter("testcase"))
    # Built once, and only when a testcase actually lacks a file attribute.
    index = _module_index(app) if any(not case.get("file") for case in cases) else None
    results: dict[str, list[dict]] = {}
    for case in cases:
        file = _junit_file(case, app, index)
        if file is None:
            continue
        status = next((tag for tag in ("error", "failure", "skipped")
                       if case.find(tag) is not None), "passed")
        status = {"failure": "failed"}.get(status, status)
        relative = str(Path(file).relative_to(app)) if Path(file).is_relative_to(app) else None
        results.setdefault(file, []).append(
            {"fullName": _junit_name(case, relative), "status": status})
    return {"testResults": [{"name": name, "assertionResults": cases}
                            for name, cases in results.items()]}


def run_runner(files: list[str], env: dict[str, str],
               runner: dict | None = None) -> tuple[int, dict | None, str]:
    runner = runner or {}
    report = scratch() / "report.json"
    command = []
    for arg in runner.get("command", DEFAULT_RUNNER):
        if arg == "{files}":
            command += files
        else:
            command.append(arg.replace("{report}", str(report)))
    code, log = as_user(command, APP, runner.get("env", {}) | env)
    try:
        return code, _parse_report(report.read_text()), log
    except (OSError, ValueError):  # missing, or not UTF-8: no usable report
        return code, None, log


_RUNNER: dict | None = None  # set by grade() from expected.json, for probes


def _task_runner() -> dict | None:
    """The task's runner config, for probes.

    Probes run in a fresh Python subprocess, so the _RUNNER grade() set is
    not inherited; read it back from the trusted expected.json in /tests.
    """
    global _RUNNER
    if _RUNNER is None:
        try:
            _RUNNER = json.loads((TESTS / "expected.json").read_text()).get("runner")
        except (OSError, ValueError):
            pass
    return _RUNNER


def observe(driver: Path, folder: str, data: object, runner: dict | None = None) -> object:
    """Runs a driver, a test file that calls the agent's code and writes what came back.

    The driver holds no expectation; the caller, a probe running as root, does the judging.
    """
    work = scratch()
    (work / "in.json").write_text(json.dumps(data))
    (work / "in.json").chmod(0o644)
    runner = runner if runner is not None else _task_runner()
    template = (runner or {}).get("driver", "{id}.test.ts")
    name = f"{folder}/{template.replace('{id}', uuid.uuid4().hex)}"
    _install(driver, APP / name)
    _, _, log = run_runner([name], {"PROBE_IN": str(work / "in.json"), "PROBE_OUT": str(work / "out.json")},
                           runner)
    (APP / name).unlink()
    try:
        return json.loads((work / "out.json").read_text())
    except (OSError, ValueError):
        sys.exit(f"the driver wrote no answer\n{log[-4000:]}")


def _check_suites(app: Path, tests: Path, suites: list[dict], run) -> tuple[list[str], str]:
    if not suites:
        return [], ""
    for name, path in _files(tests, "suites").items():
        _install(path, app / Path(name).relative_to("suites"))
    code, report, log = run([s["file"] for s in suites], {})
    problems = [f"runner exited with {code}"] if code else []
    if report is None:
        return [*problems, "no runner report"], log
    seen: dict[tuple[str, str], list[str]] = {}
    for result in report["testResults"]:
        for case in result["assertionResults"]:
            seen.setdefault((result["name"], case["fullName"]), []).append(case["status"])
    for suite in suites:
        for test in suite["tests"]:
            got = seen.get((str(app / suite["file"]), test), [])
            if got != ["passed"]:
                problems.append(f"{suite['file']} > {test}: {got or 'did not run'}")
    return problems, log


def grade(sent: Path, app: Path, tests: Path, out: Path, run=None) -> list[str]:
    """The problems found; none means the task is solved. Everything is checked, to explain a 0."""
    expected = json.loads((tests / "expected.json").read_text())
    global _RUNNER
    _RUNNER = expected.get("runner")
    if run is None:
        runner = _RUNNER
        run = lambda files, env: run_runner(files, env, runner)  # noqa: E731
    missing = [root for root in expected["roots"] if not (sent / root).is_dir()]
    if missing:
        raise NoSubmission(missing)
    ignored: list[str] = []
    try:
        patch, ignored = take_submission(sent, app, expected["roots"], expected["sources"])
        (out / "submission.patch").write_text(patch)
        problems, log = _check_suites(app, tests, expected["suites"], run)
        # The log keeps its historical name: saved evidence tooling reads it.
        (out / "vitest.log").write_text(log)
        for script in expected["probes"] + expected["structure"]:
            done = subprocess.run([sys.executable, tests / script], capture_output=True, text=True,
                                  env=os.environ | {"PYTHONPATH": str(tests)})
            if done.returncode:
                problems.append(f"{script}: {(done.stdout + done.stderr).strip()}")
    except Rejected as reason:
        problems = [str(reason)]
    (out / "grade.json").write_text(json.dumps({"problems": problems, "ignored": ignored}, indent=2) + "\n")
    return problems


def main(sent: Path = SENT, app: Path = APP, tests: Path = TESTS, out: Path = OUT) -> None:
    out.chmod(0o700)
    (out / "reward.txt").write_text("0\n")
    try:
        problems = grade(sent, app, tests, out)
    except NoSubmission:
        (out / "reward.txt").unlink()
        raise
    print("\n".join(problems) or "solved")
    if not problems:
        (out / "reward.txt").write_text("1\n")


if __name__ == "__main__":
    main()
