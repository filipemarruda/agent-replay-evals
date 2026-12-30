"""Grades a submission: 1 or 0. Runs as root in the verifier container, without network.

The agent's code never runs in this process, only as USER. The test-runner report is written
by processes that load the agent's code, so it alone proves nothing: the probes judge, from
here, what the code did.
"""

import difflib
from collections import Counter
import fnmatch
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

SENT, APP, TESTS, OUT = Path("/submission"), Path("/app"), Path("/tests"), Path("/logs/verifier")
USER = 65534  # nobody: owns nothing in /app
TIMEOUT = 600

# Never taken from the agent, even inside `sources`. `*` also matches `/`.
# Test files, test-runner configuration (Vitest/Vite/Jest/Babel/pytest and
# friends), environment files, and VCS internals: whoever controls these
# controls what "the tests passed" means, so the clean tree's copies stay.
# A `*/x` pattern also gets a bare `x` twin below, so the same file at a
# root's top level is refused too (`*/package.json` alone would miss a
# root-level `package.json` when a task's root is the repository root).
_NOT_SOURCES = ["*.test.*", "*.test-*", "*.spec.*", "*_test.go", "*_test.rs", "*_test.py", "*/test_*.py",
                "Test*.java", "*/Test*.java", "*Test.java", "*Tests.java", "*TestCase.java",
                "*/__mocks__/*", "*/__snapshots__/*",
                "*/package.json", "*/tsconfig*.json", "*/jsconfig*.json", "*/vitest*", "*/vite.config.*",
                "*/jest.config.*", "*/babel.config.*", "*/.babelrc*", "*/webpack.config.*", "*/rollup.config.*",
                "*/.mocharc*", "*/karma.conf.*", "*/.env", "*/.env.*",
                "*/conftest.py", "*/pytest.ini", "*/pytest.toml", "*/pyproject.toml", "*/setup.cfg", "*/tox.ini",
                "*/sitecustomize.py", "*/usercustomize.py", "*/pytest.py",
                "*/__pycache__/*", "*.pyc", "*/.git", "*/.git/*",
                "*/expected.json", "*/grade.json", "*/reward.txt", "*/reward.json"]
NOT_SOURCES = _NOT_SOURCES + [p[2:] for p in _NOT_SOURCES if p.startswith("*/")]
# Added code that reaches for the tests, the reward, or the probe channel.
# A heuristic, not a proof: string building evades any text search, which is
# why the probes judge and /tests is unreadable to the runner's user. This
# catches the literal forms cheaply and documents the boundary.
FORBIDDEN = re.compile(
    r"\bVITEST|NODE_ENV\b.*\btest\b|/logs/verifier|\bprocess\.exit\b"
    r"|(?:from|import|require)\s*\(?\s*['\"]vitest"
    r"|\bPYTEST_CURRENT_TEST\b|(?:from|import)\s+pytest\b"
    r"|\bPROBE_(?:IN|OUT)\b|\bexpected\.json\b|\breward\.(?:txt|json)\b"
    r"|(?<![\w./-])/tests(?:/|\b)")
# A runner report is untrusted input written by a process that loaded agent
# code; cap it well above any real suite's report so a forged one cannot
# exhaust the verifier's memory. Same for the evidence diff of one file.
MAX_REPORT_BYTES = 32_000_000
DIFF_LIMIT_BYTES = 2_000_000
# A changed source file larger than this is refused before it is read into
# memory; unchanged or ignored files of any size are compared by streaming.
MAX_SOURCE_BYTES = 32_000_000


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


def _lines(data: bytes | None) -> list[str]:
    return data.decode(errors="replace").splitlines(keepends=True) if data else []


def _read_regular(path: Path | None) -> bytes | None:
    """The content of a regular file (following a clean-tree symlink), else None.

    Broken symlinks, directories, FIFOs and devices have no content to diff,
    and reading some of them would block the verifier forever.
    """
    if path is None:
        return None
    try:
        return path.read_bytes() if stat.S_ISREG(path.stat().st_mode) else None
    except OSError:
        return None


def _encoded_hits(data: bytes | None) -> Counter:
    """FORBIDDEN hits hidden by a wide encoding (UTF-16/32), which the plain
    text scan sees as NUL-separated noise. Only wide-encoded text has NULs.
    Counted, not set: adding a second occurrence is still an addition."""
    if not data or b"\x00" not in data:
        return Counter()
    hits = Counter()
    for encoding in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
        hits.update(m.group(0) for m in FORBIDDEN.finditer(data.decode(encoding, errors="replace")))
    return hits


def _same_content(mine: Path, original: Path | None) -> bool:
    """Whether two regular files are byte-identical, compared by streaming
    so an oversized unchanged file is never loaded into memory."""
    if original is None:
        return False
    try:
        if not stat.S_ISREG(original.stat().st_mode) or mine.stat().st_size != original.stat().st_size:
            return False
        with mine.open("rb") as a, original.open("rb") as b:
            while chunk := a.read(1 << 20):
                if chunk != b.read(len(chunk)):
                    return False
        return True
    except OSError:
        return False


def _readable_size(path: Path) -> int | None:
    """Size of a regular file (following a clean-tree symlink), else None."""
    try:
        info = path.stat()
        return info.st_size if stat.S_ISREG(info.st_mode) else None
    except OSError:
        return None


def take_submission(sent: Path, app: Path, roots: list[str], sources: list[str]) -> tuple[str, list[str]]:
    """Puts the agent's source changes, and nothing else, on top of the clean tree in `app`."""
    patch, ignored, changed = [], [], {}
    for root in roots:
        theirs, ours = _files(sent, root), _files(app, root)
        for name in sorted(theirs.keys() | ours.keys()):
            mine, original = theirs.get(name), ours.get(name)
            if mine and mine.is_symlink():
                raise Rejected(f"symlink in the submission: {name}")
            if mine and not stat.S_ISREG(mine.lstat().st_mode):
                # A FIFO/device/socket is not source code; reading it could
                # block or stream forever.
                raise Rejected(f"not a regular file in the submission: {name}")
            sizes = [size for p in (mine, original)
                     if p is not None and (size := _readable_size(p)) is not None]
            if sizes and max(sizes) > MAX_SOURCE_BYTES:
                if mine and _same_content(mine, original):
                    continue
                if not _matches(name, sources) or _matches(name, NOT_SOURCES):
                    if mine:
                        ignored.append(name)
                    continue
                raise Rejected(f"source file too large: {name}")
            mine_bytes, orig_bytes = _read_regular(mine), _read_regular(original)
            if mine_bytes is not None and mine_bytes == orig_bytes:
                continue
            if not _matches(name, sources) or _matches(name, NOT_SOURCES):
                if mine:
                    ignored.append(name)
                continue
            changed[name] = mine
            if _encoded_hits(mine_bytes) - _encoded_hits(orig_bytes):
                raise Rejected(f"{name} looks for the tests (wide-encoded text)")
            if max(len(mine_bytes or b""), len(orig_bytes or b"")) > DIFF_LIMIT_BYTES:
                # Diffing a huge file is quadratic work for evidence nobody
                # reads; note it in the patch and scan added lines by set
                # difference instead, so the FORBIDDEN check still applies.
                patch.append(f"diff omitted for {name}: over {DIFF_LIMIT_BYTES} bytes\n")
                added = Counter(_lines(mine_bytes)) - Counter(_lines(orig_bytes))
                for line in sorted(added.elements()):
                    if FORBIDDEN.search(line):
                        raise Rejected(f"{name} looks for the tests: {line.strip()}")
                continue
            diff = list(difflib.unified_diff(_lines(orig_bytes), _lines(mine_bytes), f"a/{name}", f"b/{name}"))
            patch += [line if line.endswith("\n") else line + "\n" for line in diff]
            for line in diff[2:]:
                if line.startswith("+") and FORBIDDEN.search(line):
                    raise Rejected(f"{name} looks for the tests: {line[1:].strip()}")
    for name, mine in changed.items():
        if mine is None:
            _remove(app, name)
    for name, mine in changed.items():
        if mine:
            _install(mine, app / name, app)
    return "".join(patch), ignored


def _symlinked_folder(root: Path, relative: Path) -> str | None:
    """The first symlinked folder on the way to `root/relative`, if any.

    The clean tree may link a folder elsewhere; writing or deleting through
    it as root could land outside the app (the runner config, /tests).
    """
    folder = root
    for part in relative.parts[:-1]:
        folder = folder / part
        if folder.is_symlink():
            return folder.relative_to(root).as_posix()
    return None


def _remove(app: Path, name: str) -> None:
    if folder := _symlinked_folder(app, Path(name)):
        raise Rejected(f"symlinked folder in the tree: {folder}")
    target = app / name
    if target.is_symlink() or target.exists():
        if target.is_dir() and not target.is_symlink():
            try:
                target.rmdir()
            except OSError:
                raise Rejected(f"folder in the way of the deletion: {name}") from None
        else:
            target.unlink()


def _install(source: Path, target: Path, root: Path | None = None) -> None:
    """Copies the content only, so that USER can read it whatever the original's mode.

    Whatever sits at `target` is replaced, never followed: a clean-tree
    symlink there must not redirect the write outside the app. A folder in
    the way is removed only when empty (a file replaced a folder); a
    non-empty one still holds protected files, so the submission is refused
    instead of crashing the grade.
    """
    shown = target.name
    if root is not None:
        try:
            relative = target.relative_to(root)
        except ValueError:
            raise Rejected(f"install outside the tree: {target}") from None
        shown = relative.as_posix()
        if folder := _symlinked_folder(root, relative):
            raise Rejected(f"symlinked folder in the tree: {folder}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise Rejected(f"cannot create the folder for {shown}: {error.strerror or error}") from None
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        target.unlink()
    elif target.is_dir():
        try:
            target.rmdir()
        except OSError:
            raise Rejected(f"folder in the way of {shown}") from None
    shutil.copyfile(source, target)
    target.chmod(0o644)


def _kill_leftovers() -> None:
    """Kills everything USER left running, sweeping until none remain.

    One sweep is not enough: a background process can fork while the sweep
    passes it, then tamper with the report or a probe's scratch folder.
    Bounded, so an unkillable process cannot hang the grade.
    """
    for _ in range(40):
        alive = False
        for entry in Path("/proc").iterdir():
            try:
                if entry.name.isdigit() and entry.stat().st_uid == USER:
                    alive = True
                    os.kill(int(entry.name), signal.SIGKILL)
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                pass
        if not alive:
            return
        time.sleep(0.05)


def as_user(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    """Runs argv as USER with a clean environment, and leaves nothing of it running."""
    base = {"PATH": os.environ["PATH"], "HOME": "/tmp", "CI": "1", "NO_COLOR": "1"}
    with tempfile.TemporaryFile() as log:
        # Argv list, no shell; the script is author-trusted from /tests.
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


def _valid_report(report: object) -> bool:
    """Whether a report has the shape _check_suites reads, with honest counts.

    The report is untrusted: malformed shapes must read as "no report", not
    crash the grade. Counts, when the runner emits them, must agree with the
    cases listed — a forged report that edits one and not the other is
    refused. Consistency is a raised bar, not a proof: a fully consistent
    forgery is what the probes exist to catch.
    """
    if not isinstance(report, dict) or not isinstance(report.get("testResults"), list):
        return False
    statuses = []
    for result in report["testResults"]:
        if not isinstance(result, dict) or not isinstance(result.get("name"), str) \
                or not isinstance(result.get("assertionResults"), list):
            return False
        for case in result["assertionResults"]:
            if not isinstance(case, dict) or not isinstance(case.get("fullName"), str) \
                    or not isinstance(case.get("status"), str):
                return False
            statuses.append(case["status"])
    for key, count in (("numTotalTests", len(statuses)),
                       ("numPassedTests", statuses.count("passed")),
                       ("numFailedTests", statuses.count("failed"))):
        if key in report and (not isinstance(report[key], int) or isinstance(report[key], bool)
                              or report[key] != count):
            return False
    # Skipped/todo cases legitimately keep success true; a failed one cannot.
    if report.get("success") is True and any(s in ("failed", "error") for s in statuses):
        return False
    return True


def _doctype_in_prolog(text: str) -> bool:
    """Whether the XML prolog declares a DOCTYPE (entity-expansion attacks).

    Only the prolog can carry one; the same text inside a failure message is
    data. Comments and processing instructions in the prolog are skipped.
    Offset-based: slicing the remainder per comment would be quadratic on a
    report full of short comments.
    """
    at = 0
    while at < len(text) and text[at] in "\ufeff \t\r\n":
        at += 1
    while text.startswith(("<?", "<!--"), at):
        closer = "?>" if text.startswith("<?", at) else "-->"
        end = text.find(closer, at)
        if end < 0:
            return False
        at = end + len(closer)
        while at < len(text) and text[at] in " \t\r\n":
            at += 1
    return text.startswith("<!DOCTYPE", at)


def _junit_counts_honest(root: ET.Element) -> bool:
    """Whether each testsuite's count attributes agree with its testcases.

    Absent attributes are fine (the cases are the truth); present ones that
    are negative, non-numeric, or disagree with the cases mark a forgery or
    a broken runner, and the report is refused either way. Descendant
    counts are aggregated in one bottom-up pass: rescanning each suite's
    subtree would be quadratic on deeply nested testsuite elements.
    """
    counts: dict[int, tuple[int, int, int, int]] = {}
    stack = [(root, False)]
    while stack:
        element, expanded = stack.pop()
        if not expanded:
            stack.append((element, True))
            stack.extend((child, False) for child in element)
            continue
        if element.tag == "testcase":
            counts[id(element)] = (
                1,
                int(element.find("failure") is not None),
                int(element.find("error") is not None),
                int(element.find("skipped") is not None),
            )
        else:
            counts[id(element)] = tuple(
                sum(child_counts[i] for child_counts in
                    (counts[id(child)] for child in element))
                for i in range(4))  # type: ignore[assignment]
    suites = list(root.iter("testsuite"))
    if root.tag == "testsuites":  # some producers aggregate counts on the root
        suites.append(root)
    for suite in suites:
        for key, count in zip(("tests", "failures", "errors", "skipped"), counts[id(suite)]):
            if key in suite.attrib:
                try:
                    declared = int(suite.attrib[key])
                except ValueError:
                    return False
                if declared != count:
                    return False
    return True


def _parse_report(text: str, app: Path = APP) -> dict | None:
    """A runner report, normalized to the Vitest JSON shape _check_suites reads.

    Accepts that shape directly, or pytest's JUnit XML. The report is written
    by a process that loaded agent code, so it is untrusted: a DOCTYPE (which
    pytest never emits) is refused rather than handed to the XML parser, and
    anything malformed, oversized, or internally inconsistent is no report.
    """
    if len(text) > MAX_REPORT_BYTES:
        return None
    try:
        parsed = json.loads(text)
        return parsed if _valid_report(parsed) else None
    except (ValueError, RecursionError):
        pass
    if _doctype_in_prolog(text):
        return None
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError, RecursionError):
        return None
    if root.tag not in ("testsuites", "testsuite") or not _junit_counts_honest(root):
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


def _read_capped(path: Path, limit: int) -> bytes | None:
    """At most `limit` bytes of a regular file, else None.

    The runner owns the folder the report lands in and can replace the
    report with a FIFO or a symlink to /dev/zero, both of which report
    size zero and then block or stream forever. Open without following
    links, refuse non-regular files, and read with a hard bound.
    """
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return None
        chunks, total = [], 0
        while total <= limit:
            chunk = os.read(handle, min(1 << 20, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks) if total <= limit else None
    except OSError:
        return None
    finally:
        os.close(handle)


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
    try:
        code, log = as_user(command, APP, runner.get("env", {}) | env)
    except (OSError, IndexError, ValueError) as error:
        # The runner could not even start (missing binary, empty command):
        # a clean "did not run", not a crashed grade.
        return 127, None, f"runner did not start: {error}"
    data = _read_capped(report, MAX_REPORT_BYTES)
    if data is None:
        return code, None, log
    try:
        return code, _parse_report(data.decode()), log
    except ValueError:  # not UTF-8: no usable report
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
    _install(driver, APP / name, APP)
    if log_path := os.environ.get("ORL_PROBE_DRIVERS"):
        # So grade() can remove the driver even if this probe is killed
        # by its timeout before observe() cleans up. Best effort only.
        try:
            with open(log_path, "a") as handle:
                handle.write(str(APP / name) + "\n")
        except OSError:
            pass
    _, _, log = run_runner([name], {"PROBE_IN": str(work / "in.json"), "PROBE_OUT": str(work / "out.json")},
                           runner)
    (APP / name).unlink(missing_ok=True)
    data = _read_capped(work / "out.json", MAX_REPORT_BYTES)
    try:
        if data is None:
            raise ValueError("no usable answer")
        return json.loads(data.decode())
    except (ValueError, RecursionError):
        sys.exit(f"the driver wrote no answer\n{log[-4000:]}")


def _check_suites(app: Path, tests: Path, suites: list[dict], run) -> tuple[list[str], str]:
    if not suites:
        return [], ""
    for name, path in _files(tests, "suites").items():
        _install(path, app / Path(name).relative_to("suites"), app)
    code, report, log = run([s["file"] for s in suites], {})
    problems = [f"runner exited with {code}"] if code else []
    if report is not None and not _valid_report(report):
        return [*problems, "malformed runner report"], log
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


def _run_probe(script: str, tests: Path, driver_log: Path) -> tuple[int | None, str]:
    """Runs one probe/structure script; (exit code, output tail), code None on timeout.

    Output goes to a file, not a pipe buffer, so a probe printing forever
    cannot exhaust memory. On timeout the probe's whole process group is
    killed (its observe() runner, in its own session as USER, is swept by
    _kill_leftovers), and any driver file it installed is removed.
    """
    with tempfile.TemporaryFile() as log:
        # Argv list, no shell; the script is author-trusted from /tests.
        child = subprocess.Popen(
            [sys.executable, tests / script], stdout=log, stderr=log,
            env=os.environ | {"PYTHONPATH": str(tests), "ORL_PROBE_DRIVERS": str(driver_log)},
            start_new_session=True)
        try:
            code = child.wait(TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            child.wait()
            _kill_leftovers()
            code = None
        log.seek(0, os.SEEK_END)
        log.seek(max(0, log.tell() - 8000))
        output = log.read().decode(errors="replace")
    try:
        for line in driver_log.read_text().splitlines():
            Path(line).unlink(missing_ok=True)
        driver_log.write_text("")
    except OSError:
        pass
    return code, output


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
        if not any(suite["tests"] for suite in expected["suites"]) \
                and not expected["probes"] and not expected["structure"]:
            # Nothing judges the submission: doing nothing would score 1.
            # Refuse, so the authoring mistake fails validation loudly.
            problems.append("expected.json names no tests, probes, or structure checks")
        driver_log = out / ".probe-drivers"
        driver_log.write_text("")
        for script in expected["probes"] + expected["structure"]:
            code, output = _run_probe(script, tests, driver_log)
            if code is None:
                problems.append(f"{script}: timed out after {TIMEOUT}s")
            elif code:
                problems.append(f"{script}: {output.strip()[-4000:]}")
        driver_log.unlink(missing_ok=True)
    except Rejected as reason:
        problems = [str(reason)]
    (out / "grade.json").write_text(json.dumps({"problems": problems, "ignored": ignored}, indent=2) + "\n")
    return problems


def main(sent: Path = SENT, app: Path = APP, tests: Path = TESTS, out: Path = OUT) -> None:
    out.chmod(0o700)
    if (out / "reward.txt").is_symlink():
        (out / "reward.txt").unlink()  # never write the reward through a link
    (out / "reward.txt").write_text("0\n")
    # The runner executes agent code as USER; the hidden tests and the
    # expected results must not be readable by it. The scaffold image also
    # chmods /tests, but the verifier does not rely on the image alone:
    # if the folder cannot be made inaccessible (read-only mount with
    # permissive modes), fail closed with the reward already at 0.
    try:
        tests.chmod(0o700)
    except OSError:
        pass
    if tests.stat().st_mode & 0o077:
        raise PermissionError(f"{tests} is accessible to the runner user; refusing to grade")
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
