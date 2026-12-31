"""Grades a submission: 1 or 0. Runs as root in the verifier container, without network.

The agent's code never runs in this process, only as USER. The test-runner report is written
by processes that load the agent's code, so it alone proves nothing: the probes judge, from
here, what the code did.
"""

from datetime import datetime, timezone

# Captured before the heavier imports: this process starting is the
# boundary between Harbor starting the verifier environment and the
# verifier's own setup (#82). Wall clock, not monotonic — the marker
# is compared against Harbor's host timestamps, and the container
# shares the host clock.
_GRADE_STARTED_AT = datetime.now(timezone.utc)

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

# Phase markers for the agent→verifier gap (#82): timestamps only, no
# test information, written incrementally to OUT/timing.json (the
# bind-mounted verifier folder Harbor keeps with the trial, so the
# evidence copy preserves them) and repeated in grade.json. Marking
# is best-effort and never fails a grade. _TIMING_OUT stays None
# outside grade() — the build-time cache warmup marks nothing.
_TIMING: dict[str, str] = {}
# Probe scripts run in a fresh process (see _run_probe) and import
# this module from /tests; the parent passes the timing folder
# through the environment so a probe-only grade still records its
# first runner spawn (#82).
_TIMING_OUT: Path | None = Path(os.environ["ORL_TIMING_OUT"]) \
    if os.environ.get("ORL_TIMING_OUT") else None
_TIMING_WARNED = False


def _mark(name: str, at: datetime | None = None) -> None:
    """Record a phase boundary once; the first runner spawn wins.

    Markers already in the file (recorded by a probe process) are
    merged in and win over this process's view, so a later parent
    marker never erases a probe's first spawn.
    """
    if _TIMING_OUT is None:
        return
    try:
        recorded = json.loads((_TIMING_OUT / "timing.json").read_text())
    except (OSError, ValueError):
        recorded = {}
    if isinstance(recorded, dict):
        for key, value in recorded.items():
            if isinstance(value, str):
                _TIMING.setdefault(key, value)
    if name in _TIMING:
        return
    _TIMING[name] = (at or datetime.now(timezone.utc)).isoformat().replace("+00:00", "Z")
    try:
        # Never write through a link: the agent container shares this
        # folder's mount and could plant one (or a directory wearing
        # the name) before it is stopped.
        target = _TIMING_OUT / "timing.json"
        if target.is_symlink():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        target.write_text(json.dumps(_TIMING, indent=2) + "\n")
    except OSError as error:
        # Best-effort, but not silent: a missing boundary is exactly
        # what #82 exists to notice.
        global _TIMING_WARNED
        if not _TIMING_WARNED:
            _TIMING_WARNED = True
            print(f"timing markers not recorded: {error}", file=sys.stderr)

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
                "*/conftest.py", "*/pytest.ini", "*/pytest.toml", "*/.pytest.ini", "*/.pytest.toml",
                "*/pyproject.toml", "*/setup.cfg", "*/tox.ini", "*/setup.py", "*/noxfile.py",
                "*/sitecustomize.py", "*/usercustomize.py", "*/pytest.py",
                # Build files of the compiled stacks: whoever controls these
                # controls what gets compiled and run (test exclusions,
                # replaced dependencies, build scripts), so the clean
                # tree's copies stay, like package.json above.
                "*/go.mod", "*/go.sum", "*/go.work", "*/go.work.sum",
                "*/pom.xml", "*/build.gradle", "*/build.gradle.kts",
                "*/settings.gradle", "*/settings.gradle.kts", "*/gradle.properties",
                # Any Gradle script a build file applies, the version
                # catalog, and buildSrc build logic (compiled and run
                # at configuration time) steer the build the same way.
                "*.gradle", "*.gradle.kts", "*/gradle/*.toml", "*/buildSrc/*",
                "*/build-logic/*",
                "*/.mvn/*", "*/mvnw", "*/gradlew", "*/gradle/wrapper/*",
                "*/Cargo.toml", "*/Cargo.lock", "*/build.rs", "*/.cargo/*",
                # The same for the generic build tools a root-level
                # submission can now reach (#38): a Makefile, CMake or
                # Bazel file, or a Dockerfile at the repository root
                # controls what a build or test command would run.
                "*/Makefile", "*/makefile", "*/GNUmakefile", "*/CMakeLists.txt",
                "*/meson.build", "*/BUILD", "*/BUILD.bazel", "*/WORKSPACE",
                "*/WORKSPACE.bazel", "*/Dockerfile", "*/docker-compose.yml",
                "*/docker-compose.yaml", "*/justfile", "*/Taskfile.yml",
                "*/Taskfile.yaml",
                # Build output is never source: a planted .class or test
                # binary must not stand in for compiled code, and nothing
                # under a target/ tree is source either.
                "*.class", "*.test", "*/target/*", "*/build/*", "*/.gradle/*",
                # Cargo's conventional integration tests, any name.
                "*/tests/*.rs",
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
    # The compiled stacks' equivalents: ending the test process with
    # success (os.Exit / System.exit / process::exit, the process.exit
    # parity — a CLI main that legitimately adds one needs the same
    # author attention as in JS), and reaching for the test framework
    # from production code, where only test files may import it.
    r"|\bos\.Exit\b|\bSystem\.exit\b|\bRuntime\.getRuntime\(\)\.halt\b"
    r"|\bprocess::exit\b|import\s+(?:[\w.]+\s+)?\"testing\""
    r"|import\s+(?:static\s+)?org\.junit\b"
    # Rust inline tests compile into the graded crate itself, so an
    # added #[test]/#[cfg(test)] can fabricate the expected cases
    # without the hidden suite ever being declared.
    r"|#\[\s*(?:cfg\(test\)|test\b|[\w:]+::test\s*\])"
    r"|\bPROBE_(?:IN|OUT)\b|\bexpected\.json\b|\breward\.(?:txt|json)\b"
    r"|(?<![\w./-])/tests(?:/|\b)", re.MULTILINE)
# Go's grouped testing import: a bare "testing" line (an alias may
# precede it) inside an import block. Only scanned in .go files — the
# same line is ordinary data in a Python or JS array. `return "testing"`
# and a "testing", slice element are not imports. The scan runs over
# diff lines, hence the optional leading `+`.
FORBIDDEN_GO = re.compile(
    FORBIDDEN.pattern
    + r"|^\+?\s*(?:(?!(?:return|case)\b)[\w.]+\s+)?\"testing\"(?!\s*[:,])",
    re.MULTILINE)


def _forbidden(name: str) -> re.Pattern:
    return FORBIDDEN_GO if name.endswith(".go") else FORBIDDEN
# A runner report is untrusted input written by a process that loaded agent
# code; cap it well above any real suite's report so a forged one cannot
# exhaust the verifier's memory. Same for the evidence diff of one file.
MAX_REPORT_BYTES = 32_000_000
DIFF_LIMIT_BYTES = 2_000_000
# A changed source file larger than this is refused before it is read into
# memory; unchanged or ignored files of any size are compared by streaming.
MAX_SOURCE_BYTES = 32_000_000
# Total bytes streamed comparing non-graded files to decide the ignored
# list. A root artifact can carry a huge unrelated tree (vendored or
# generated output); past this budget a same-size non-graded file is
# assumed unchanged. It is never installed either way, so the only
# cost is a possibly incomplete ignored list, not a grading hole.
MAX_IGNORED_COMPARE_BYTES = 256_000_000


class Rejected(Exception):
    pass


class NoSubmission(Exception):
    """Harbor did not deliver the agent's files: no grade, rather than a 0."""


def _files(base: Path, root: str) -> dict[str, Path]:
    """Every file under `base/root`, keyed by path relative to `base`.

    `root` may be "." — a root-package task (#38), where the graded
    sources sit at the repository root and the artifact is the whole
    tree. `node_modules` and `.git` are pruned at any depth: neither is
    source, both can be enormous, and a root artifact would otherwise
    walk the agent's whole VCS history (the scaffold also excludes
    `.git` from the artifact; this is the verifier-side backstop).
    Symlinked folders are listed as entries but never descended into
    (os.walk does not follow them), so a link cannot pull files from
    outside the tree into the submission.
    """
    found = {}
    for folder, dirs, names in os.walk(base / root):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git")]
        links = [d for d in dirs if os.path.islink(os.path.join(folder, d))]
        # Relative folder once per directory, not Path.relative_to per
        # file: on a 5k-file tree that was a third of take_submission.
        relative = os.path.relpath(folder, base)
        prefix = "" if relative == "." else relative.replace(os.sep, "/") + "/"
        for name in names + links:
            found[prefix + name] = Path(folder, name)
    return found


_combined_cache: dict[tuple[str, ...], re.Pattern] = {}


def _matches(name: str, patterns: list[str]) -> bool:
    """Any glob matches, as one compiled alternation.

    NOT_SOURCES has ~170 patterns and take_submission asks per file in
    the tree; a fnmatch call per pattern per file dominated grading a
    large submission. fnmatch.translate gives each glob's exact regex,
    so the alternation matches precisely what the loop did.
    """
    key = tuple(patterns)
    combined = _combined_cache.get(key)
    if combined is None:
        parts = []
        for pattern in patterns:
            translated = fnmatch.translate(pattern)
            # translate() wraps as (?s:...)\Z; unwrap for alternation.
            parts.append(translated[4:-3] if translated.startswith("(?s:")
                         and translated.endswith(r")\Z") else translated)
        combined = re.compile("(?s:" + "|".join(parts) + r")\Z") if parts \
            else re.compile(r"(?!)")
        if len(_combined_cache) < 8:  # pattern lists are few and stable
            _combined_cache[key] = combined
    return combined.match(name) is not None


def _matches_source(name: str, pattern: str) -> bool:
    """Whether `name` is graded by one `sources` glob.

    A glob with a folder (`binding/*.go`, `src/*`) matches as fnmatch
    always has here: `*` crosses `/`, so it covers nested files too. A
    glob without one (`*.go`) is a root-package source (#38) and matches
    only top-level files — `*.go` must not silently grade every Go file
    in the tree, or the author could not scope a task to the root
    package. (NOT_SOURCES keeps plain fnmatch: its bare twins, e.g.
    `package.json`, must refuse that file wherever it sits, and its
    `*.test.*` must catch nested tests.)
    """
    if "/" not in pattern and "/" in name:
        return False
    return fnmatch.fnmatchcase(name, pattern)


def _is_source(name: str, sources: list[str]) -> bool:
    return any(_matches_source(name, p) for p in sources)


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


def _encoded_hits(name: str, data: bytes | None) -> Counter:
    """FORBIDDEN hits hidden by a wide encoding (UTF-16/32), which the plain
    text scan sees as NUL-separated noise. Only wide-encoded text has NULs.
    Counted, not set: adding a second occurrence is still an addition."""
    if not data or b"\x00" not in data:
        return Counter()
    hits = Counter()
    for encoding in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
        hits.update(m.group(0) for m in _forbidden(name).finditer(
            data.decode(encoding, errors="replace")))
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


def _check_root(root: str) -> None:
    """A root is "." (the repository root, #38) or a plain relative folder.

    Anything else — absolute, or with a `..` or empty component — would
    walk outside the submission/app trees. expected.json is author-
    trusted, but a root that escapes is never a legitimate task, so it
    fails closed instead of being followed.
    """
    if root == ".":
        return
    parts = root.split("/")
    if not root or root.startswith("/") or "\\" in root or any(
            part in ("", ".", "..") for part in parts):
        raise Rejected(f"invalid submission root: {root!r}")


def _unchanged_special(mine: Path, original: Path | None) -> bool:
    """Whether a symlink/non-regular submission entry is the clean tree's own.

    A repository may legitimately contain symlinks (testdata, docs) and
    a root artifact (#38) collects them all; the oracle submission must
    not fail for carrying the tree unchanged. Only a link the agent
    created or repointed is an attack, and only where it would be
    graded — an ignored link is never installed, so it is listed, not
    followed and not fatal.
    """
    if original is None:
        return False
    try:
        if mine.is_symlink() or original.is_symlink():
            return (mine.is_symlink() and original.is_symlink()
                    and os.readlink(mine) == os.readlink(original))
        return (stat.S_IFMT(mine.lstat().st_mode)
                == stat.S_IFMT(original.lstat().st_mode))
    except OSError:
        return False


def take_submission(sent: Path, app: Path, roots: list[str], sources: list[str]) -> tuple[str, list[str]]:
    """Puts the agent's source changes, and nothing else, on top of the clean tree in `app`.

    A root of "." grades root-level sources (#38): the whole tree is
    walked, but only files matching `sources` (a slash-free glob such
    as `*.go` matches top-level files only — see _matches_source) and
    not NOT_SOURCES are taken, so a root submission cannot smuggle
    `go.mod`, `package.json`, `pom.xml`, or `Cargo.toml` past the
    filter even under a `*` sources glob. Everything else the agent
    changed is listed as ignored and never installed.
    """
    patch, ignored, changed = [], [], {}
    # Scaffold normalizes a leading "./" away; a hand-written
    # expected.json may still carry it ("./*.go" for the root package).
    sources = [s[2:] if s.startswith("./") else s for s in sources]
    # Validate every supplied root before collapsing: a traversal root
    # hiding beside "." must fail closed, not be silently dropped.
    for root in roots:
        _check_root(root)
    # The root artifact already covers every subfolder; processing a
    # second root would double-count its files in the patch/ignored.
    roots = ["."] if "." in roots else list(dict.fromkeys(roots))
    ignored_compare_budget = MAX_IGNORED_COMPARE_BYTES
    for root in roots:
        # A symlinked artifact root would make os.walk read outside the
        # submission (os.walk follows its starting root even though it
        # does not descend into symlinked folders below it). Harbor
        # delivers real folders; a link here is the agent's doing.
        root_path = sent if root == "." else sent / root
        if root_path.is_symlink():
            raise Rejected(f"symlink in the submission: {root}")
        theirs, ours = _files(sent, root), _files(app, root)
        for name in sorted(theirs.keys() | ours.keys()):
            mine, original = theirs.get(name), ours.get(name)
            graded = _is_source(name, sources) and not _matches(name, NOT_SOURCES)
            if mine and (mine.is_symlink()
                         or not stat.S_ISREG(mine.lstat().st_mode)):
                # A symlink/FIFO/device is not source code; installing
                # or reading it could follow it out of the tree or
                # block forever. The clean tree's own unchanged entry
                # is fine; a new or repointed one is refused where it
                # would be graded and ignored (never installed)
                # elsewhere — with a root artifact, an unrelated link
                # in docs/ must not zero an otherwise honest fix.
                if _unchanged_special(mine, original):
                    continue
                if graded:
                    kind = "symlink" if mine.is_symlink() else "not a regular file"
                    raise Rejected(f"{kind} in the submission: {name}")
                ignored.append(name)
                continue
            if mine and original:
                if not graded:
                    sizes = [_readable_size(p) for p in (mine, original)]
                    if sizes[0] is not None and sizes[0] == sizes[1]:
                        if sizes[0] > ignored_compare_budget:
                            continue  # assumed unchanged; see budget above
                        ignored_compare_budget -= sizes[0]
                if _same_content(mine, original):
                    continue
            if not graded:
                if mine:
                    ignored.append(name)
                continue
            sizes = [size for p in (mine, original)
                     if p is not None and (size := _readable_size(p)) is not None]
            if sizes and max(sizes) > MAX_SOURCE_BYTES:
                raise Rejected(f"source file too large: {name}")
            mine_bytes, orig_bytes = _read_regular(mine), _read_regular(original)
            changed[name] = mine
            if _encoded_hits(name, mine_bytes) - _encoded_hits(name, orig_bytes):
                raise Rejected(f"{name} looks for the tests (wide-encoded text)")
            if max(len(mine_bytes or b""), len(orig_bytes or b"")) > DIFF_LIMIT_BYTES:
                # Diffing a huge file is quadratic work for evidence nobody
                # reads; note it in the patch and scan added lines by set
                # difference instead, so the FORBIDDEN check still applies.
                patch.append(f"diff omitted for {name}: over {DIFF_LIMIT_BYTES} bytes\n")
                added = Counter(_lines(mine_bytes)) - Counter(_lines(orig_bytes))
                for line in sorted(added.elements()):
                    if _forbidden(name).search(line):
                        raise Rejected(f"{name} looks for the tests: {line.strip()}")
                continue
            diff = list(difflib.unified_diff(_lines(orig_bytes), _lines(mine_bytes), f"a/{name}", f"b/{name}"))
            patch += [line if line.endswith("\n") else line + "\n" for line in diff]
            for line in diff[2:]:
                if line.startswith("+") and _forbidden(name).search(line):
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
    # Folders on the way to the target get an explicit mode, like the
    # file's 0o644 below: under a restrictive umask (077 is common on
    # shared hosts) mkdir would leave new ones 0o700 and USER could not
    # traverse into the tree it is meant to test. Chmodding the whole
    # chain under root (not only folders created by this call) also
    # recovers an install interrupted between mkdir and chmod, whose
    # leftover 0o700 folders a retry would otherwise treat as
    # pre-existing clean-tree folders. The root itself and folders off
    # this path keep their modes.
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        folder = target.parent
        while root is not None and folder != root and root in folder.parents:
            folder.chmod(0o755)
            folder = folder.parent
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


def _as_user(argv: list[str], cwd: Path,
             env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """Runs argv as USER with a clean environment, and leaves nothing of it running.

    Stdout and stderr are captured separately: some runners report on
    stdout (`go test -json`, Cargo) while build noise goes to stderr, and
    the two must not interleave into the report.
    """
    base = {"PATH": os.environ["PATH"], "HOME": "/tmp", "CI": "1", "NO_COLOR": "1"}
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        # Argv list, no shell; the script is author-trusted from /tests.
        # The first runner process is where the agent→verifier gap
        # ends (#82); probes spawn later runners and do not move it.
        # Captured before the spawn, recorded only if it succeeds.
        spawning = datetime.now(timezone.utc)
        child = subprocess.Popen(argv, cwd=cwd, env=base | (env or {}), stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=err, user=USER, group=USER, extra_groups=[], start_new_session=True)
        _mark("first_runner_started_at", spawning)
        try:
            code = child.wait(TIMEOUT)
        except subprocess.TimeoutExpired:
            code = 124
        _kill_leftovers()
        child.wait()
        # Bounded reads: stdout may be an untrusted report, and a
        # runner printing forever must not exhaust verifier memory.
        # One byte past the cap is enough for _parse_report to refuse.
        out.seek(0)
        err.seek(0, os.SEEK_END)
        err.seek(max(0, err.tell() - 1_000_000))
        return (code,
                out.read(MAX_REPORT_BYTES + 1).decode(errors="replace"),
                err.read().decode(errors="replace"))


def as_user(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    """_as_user with the streams joined, for callers that only log them."""
    code, stdout, stderr = _as_user(argv, cwd, env)
    return code, stdout + stderr


def scratch() -> Path:
    """A folder that belongs to USER."""
    folder = Path(tempfile.mkdtemp(prefix="work-"))
    os.chown(folder, USER, USER)
    return folder


# Default test-runner command. A task overrides it (and its env) through the
# "runner" key of expected.json, e.g. Orca's tasks add
#   "command": [..., "--config", "config/vitest.config.ts", ...],
#   "env": {"ORCA_VITEST_ISOLATE_EVERY_FILE": "1"}
# and Python tasks use the pytest preset from orl.target (JUnit XML report);
# Go, Maven, Gradle, and Cargo tasks use their presets there too.
# "{report}" expands to the report path, "{files}" to the suite files
# as the runner's "files"
# mode translates them, and "report" says where results are read back from.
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


def _read_head(path: Path, limit: int = 8192) -> str:
    """The first `limit` bytes of a regular file as text, else "".

    Not _read_capped: that refuses a file larger than the limit whole,
    which would lose the `package` declaration of every Java file over
    8 KiB (a license header plus a real test class is enough).
    """
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return ""
        return os.read(handle, limit).decode(errors="replace")
    except OSError:
        return ""
    finally:
        os.close(handle)


def _app_index(app: Path) -> dict:
    """How report testcases map back to suite files, for every stack.

    One walk of the clean tree (plus installed suites) builds: Python
    modules by dotted name (every suffix, so a classname that omits an
    import root still matches; the shortest path wins a tie), Java test
    classes by fully-qualified name from their `package` declaration (and
    by simple name when that is unambiguous), Go test functions by
    (package directory, function) plus the module paths from go.mod, and
    Rust module paths (every suffix of a file's module components) plus
    integration-test function names. Directory names keep their dots.
    """
    index: dict = {"python": {}, "java": {}, "java_simple": {},
                   "go_funcs": {}, "go_func_files": {}, "go_modules": [],
                   "rust_modules": {}, "rust_fns": {}}
    for folder, dirs, names in os.walk(app):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "__pycache__")]
        # Relative parts once per directory (see _files).
        relative_folder = os.path.relpath(folder, app)
        folder_parts = () if relative_folder == "." else tuple(relative_folder.split(os.sep))
        for name in names:
            path = Path(folder, name)
            if name.endswith(".py"):
                parts = folder_parts + (name[:-3] if name != ".py" else name,)
                if parts and parts[-1] == "__init__":
                    parts = parts[:-1]
                for start in range(len(parts)):
                    dotted = ".".join(parts[start:])
                    if dotted not in index["python"] or \
                            len(path.parts) < len(index["python"][dotted].parts):
                        index["python"][dotted] = path
            elif name.endswith(".java"):
                head = _read_head(path)
                package = re.search(r"(?m)^\s*package\s+([\w.]+)\s*;", head)
                stem = name[:-5]
                fqcn = f"{package.group(1)}.{stem}" if package else stem
                index["java"].setdefault(fqcn, []).append(path)
                simple = index["java_simple"].setdefault(stem, path)
                if simple != path:
                    index["java_simple"][stem] = None  # ambiguous
            elif name.endswith("_test.go"):
                text = (_read_capped(path, MAX_REPORT_BYTES) or b"").decode(errors="replace")
                directory = "/".join(folder_parts)
                for func in re.findall(
                        r"(?m)^func\s+((?:Test|Benchmark|Example|Fuzz)\w*)\s*\(", text):
                    if func == "TestMain":
                        continue  # runs the package; never a reported case
                    index["go_funcs"].setdefault((directory, func), path)
                    files = index["go_func_files"].setdefault(func, [])
                    if path not in files:
                        files.append(path)
            elif name == "go.mod":
                text = _read_head(path)
                module = re.search(r"(?m)^module\s+(\S+)", text)
                if module:
                    index["go_modules"].append(
                        (module.group(1), "/".join(folder_parts) or "."))
            elif name.endswith(".rs"):
                parts = folder_parts + (name[:-3] if name != ".rs" else name,)
                module_parts = parts[:-1] if parts[-1] in ("lib", "main", "mod") else parts
                for start in range(len(module_parts)):
                    key = module_parts[start:]
                    if key not in index["rust_modules"] or \
                            len(path.parts) < len(index["rust_modules"][key].parts):
                        index["rust_modules"][key] = path
                if parts[-1] in ("lib", "main"):
                    # Inline `mod tests` in the crate root reports as
                    # tests::<fn>; map it to the root file itself.
                    key = ("tests",)
                    if key not in index["rust_modules"] or \
                            len(path.parts) < len(index["rust_modules"][key].parts):
                        index["rust_modules"][key] = path
                if "tests" in folder_parts:
                    text = (_read_capped(path, MAX_REPORT_BYTES) or b"").decode(errors="replace")
                    for func in re.findall(
                            r"(?m)^\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)\s*\(", text):
                        files = index["rust_fns"].setdefault(func, [])
                        if path not in files:
                            files.append(path)
    return index


def _go_file(package: str, test: str, index: dict) -> Path | None:
    """The *_test.go file declaring `test`'s parent function in `package`.

    `package` is an import path; the longest go.mod module prefix turns it
    into a directory. A test function declared in exactly one file in the
    tree maps even when its package does not resolve (a hand-written
    gotestsum report, a module outside the walk).
    """
    parent = test.split("/")[0]
    directory = None
    for module, module_dir in sorted(index["go_modules"], key=lambda m: -len(m[0])):
        if package == module or package.startswith(module + "/"):
            rest = package[len(module):].strip("/")
            directory = "/".join(p for p in (module_dir, rest) if p not in ("", "."))
            break
    if directory is not None:
        # The package resolved: only its own files may claim the case.
        return index["go_funcs"].get((directory, parent))
    files = index["go_func_files"].get(parent, [])
    return files[0] if len(files) == 1 else None


def _rust_file(components: list[str], index: dict) -> tuple[Path, list[str]] | None:
    """The .rs file for a module path, and the components inside that file.

    A file's module path is a prefix of the test path (inline `mod`s make
    up the rest); a report that prefixes the crate name (cargo-nextest's
    JUnit classname) matches once that prefix is dropped. Longest match
    wins, and a match needing no drop beats one that does.
    """
    best = None
    for drop in range(len(components)):
        rest = components[drop:]
        for length in range(len(rest), 0, -1):
            if path := index["rust_modules"].get(tuple(rest[:length])):
                if best is None or (length, -drop) > best[0]:
                    best = ((length, -drop), path, rest[length:])
                break
    return (best[1], best[2]) if best else None


def _junit_case(case: ET.Element, app: Path, index: dict,
                module: Path | None = None) -> tuple[str, str] | None:
    """A JUnit testcase as (suite file, name expected.json uses), or None.

    None means unmappable, which the caller turns into no report at all:
    a testcase that cannot be attributed to a suite is a broken or forged
    report, never a case to drop silently. Shapes, by classname: a `file`
    attribute (pytest xunit1), `crate::module` (cargo-nextest), a Go
    import path (gotestsum), a Java fully-qualified class (Surefire,
    nested classes after `$` or `.`), a Python module (pytest xunit2),
    and fallbacks by unambiguous simple class / test function name.
    """
    classname, name = case.get("classname", ""), case.get("name", "")
    if file := case.get("file"):
        # The clean tree is the whole repository: a file attribute
        # naming nothing in it (or escaping it) is a forged report.
        if Path(file).is_absolute() or ".." in Path(file).parts \
                or not (app / file).is_file():
            return None
        return str(app / file), _junit_name(case, file)
    if "::" in name and "::" not in classname and "/" not in classname:
        # cargo-nextest: classname is the test binary id and name is
        # the module-qualified test path.
        components = name.split("::")
        found = _rust_file(components[:-1], index)
        if found:
            path, inside = found
            return str(path), "::".join([*inside, components[-1]])
        files = index["rust_fns"].get(components[-1], [])
        return (str(files[0]), components[-1]) if len(files) == 1 else None
    if "::" in classname:
        found = _rust_file(classname.split("::"), index)
        if found:
            path, inside = found
            return str(path), "::".join([*inside, name])
        # An integration test's classname names its binary, not a module
        # path; fall back to its unambiguous function name.
        files = index["rust_fns"].get(name, [])
        return (str(files[0]), name) if len(files) == 1 else None
    if "/" in classname:
        path = _go_file(classname, name, index)
        return (str(path), name) if path else None
    parts = classname.replace("$", ".").split(".") if classname else []
    # Gradle's JUnit XML names a method "adds()", Surefire's "adds":
    # normalize so expected.json names a Java test the same way under
    # either preset.
    if name.endswith("()"):
        name = name[:-2]
    for length in range(len(parts), 0, -1):
        if paths := index["java"].get(".".join(parts[:length])):
            # The same fully-qualified class in two reactor modules:
            # the module whose Surefire wrote this report wins.
            path = next((p for p in paths
                         if module is not None and p.is_relative_to(module)),
                        paths[0] if len(paths) == 1 else None)
            if path is None:
                return None
            return str(path), "::".join([*parts[length:], name])
    # The dotted module is a component-wise prefix of the classname;
    # probing prefixes longest-first is the same longest match the
    # scan over every module found, without O(cases x modules) — a
    # 20k-case report over a 5k-module tree took 17s that way.
    # Raw classname, not the Java-normalized parts: a module file may
    # legitimately contain a "$" (test_money$usd.py).
    raw_parts = classname.split(".") if classname else []
    path = next((index["python"][".".join(raw_parts[:length])]
                 for length in range(len(raw_parts), 0, -1)
                 if ".".join(raw_parts[:length]) in index["python"]), None)
    if path is not None:
        relative = str(path.relative_to(app)) if path.is_relative_to(app) else None
        return str(path), _junit_name(case, relative)
    if parts and (path := index["java_simple"].get(parts[-1])):
        return str(path), name
    if path := _go_file("", name, index):
        return str(path), name
    return None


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


def _parse_junit_root(root: ET.Element, app: Path, index: dict,
                      module: Path | None = None) -> dict | None:
    """One JUnit XML document normalized, or None if any case is unmappable."""
    if root.tag not in ("testsuites", "testsuite") or not _junit_counts_honest(root):
        return None
    results: dict[str, list[dict]] = {}
    for case in root.iter("testcase"):
        mapped = _junit_case(case, app, index, module)
        if mapped is None:
            return None
        file, full_name = mapped
        status = next((tag for tag in ("error", "failure", "skipped")
                       if case.find(tag) is not None), "passed")
        status = {"failure": "failed"}.get(status, status)
        results.setdefault(file, []).append({"fullName": full_name, "status": status})
    return {"testResults": [{"name": name, "assertionResults": cases}
                            for name, cases in results.items()]}


def _parse_go_json(text: str, app: Path, index: dict) -> dict | None:
    """A `go test -json` event stream normalized, or None if it is not one.

    Terminal pass/fail/skip events per test are the cases (subtests keep
    their `TestX/sub` name); a package that reports pass while one of its
    tests failed is inconsistent and refused, like dishonest JUnit
    counts. Non-JSON lines are ignored: a TestMain may print to stdout,
    and the events are the report either way. A build failure yields
    package events and no cases, which grading reports as tests that did
    not run rather than as no report.
    """
    cases: list[tuple[str, str, str]] = []
    packages: dict[str, str] = {}
    events = 0
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return None
        if not isinstance(event, dict) or not isinstance(event.get("Action"), str) \
                or not isinstance(event.get("Package"), str):
            continue
        events += 1
        action, package, test = event["Action"], event["Package"], event.get("Test")
        if action not in ("pass", "fail", "skip"):
            continue
        if isinstance(test, str) and test:
            status = {"pass": "passed", "fail": "failed", "skip": "skipped"}[action]
            cases.append((package, test, status))
        else:
            packages[package] = action
    if not events or not packages:
        return None
    if any(packages.get(package) == "pass" and status == "failed"
           for package, _test, status in cases):
        return None
    results: dict[str, list[dict]] = {}
    for package, test, status in cases:
        path = _go_file(package, test, index)
        if path is None:
            return None
        results.setdefault(str(path), []).append({"fullName": test, "status": status})
    return {"testResults": [{"name": name, "assertionResults": found}
                            for name, found in results.items()]}


_CARGO_SECTION = re.compile(r"^running (\d+) tests?$")
_CARGO_CASE = re.compile(r"^test (.+) \.\.\. (ok|FAILED|ignored)(?:,.*)?$")
_CARGO_RESULT = re.compile(
    r"^test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored;")


def _parse_cargo_text(text: str, app: Path, index: dict) -> dict | None:
    """Cargo's text test output normalized, or None if it is not that.

    Stable Cargo has no machine-readable report, so this reads libtest's
    per-target sections on stdout (the `Running ...` headers go to
    stderr and are not available). Each section's `test result:` counts
    must agree with its cases, like dishonest JUnit counts. Unit tests
    map by module path, integration tests by their unambiguous function
    name; doc-tests are counted for honesty but not emitted, because
    suites are *_test.rs files, not doc comments. A case line outside a
    section, or a section with no result line, is a broken or forged
    report and refused.
    """
    results: dict[str, list[dict]] = {}
    section: list[tuple[str, str]] | None = None
    announced = 0
    sections = 0
    for line in text.splitlines():
        line = line.strip()
        if match := _CARGO_SECTION.match(line):
            if section is not None:
                return None
            section = []
            announced = int(match.group(1))
            continue
        if match := _CARGO_RESULT.match(line):
            if section is None:
                return None
            outcome, passed, failed, ignored = match.groups()
            counts = Counter(status for _name, status in section)
            if (counts["passed"], counts["failed"], counts["skipped"]) != \
                    (int(passed), int(failed), int(ignored)) \
                    or announced != len(section) \
                    or (outcome == "ok") != (int(failed) == 0):
                return None
            sections += 1
            for name, status in section:
                if " - " in name:
                    continue  # a doc-test: counted above, never a suite case
                if "::" in name:
                    parts = name.split("::")
                    found = _rust_file(parts[:-1], index)
                    if not found:
                        return None
                    path, inside = found
                    full_name = "::".join([*inside, parts[-1]])
                else:
                    files = index["rust_fns"].get(name, [])
                    if len(files) != 1:
                        return None
                    path, full_name = files[0], name
                results.setdefault(str(path), []).append(
                    {"fullName": full_name, "status": status})
            section = None
            continue
        if match := _CARGO_CASE.match(line):
            if section is None:
                return None
            status = {"ok": "passed", "FAILED": "failed", "ignored": "skipped"}[match.group(2)]
            section.append((match.group(1), status))
    if section is not None or not sections:
        return None
    return {"testResults": [{"name": name, "assertionResults": cases}
                            for name, cases in results.items()]}


def _parse_report(text: str, app: Path = APP) -> dict | None:
    """A runner report, normalized to the Vitest JSON shape _check_suites reads.

    Accepts that shape directly, JUnit XML (pytest, Surefire, gotestsum,
    cargo-nextest), a `go test -json` event stream, or Cargo's text
    output. The report is written by a process that loaded agent code, so
    it is untrusted: a DOCTYPE (which no preset emits) is refused rather
    than handed to the XML parser, and anything malformed, oversized,
    internally inconsistent, or carrying a testcase that cannot be mapped
    to a suite file is no report — grading then fails loudly instead of
    silently dropping the case.
    """
    if len(text) > MAX_REPORT_BYTES:
        return None
    try:
        parsed = json.loads(text)
        return parsed if _valid_report(parsed) else None
    except (ValueError, RecursionError):
        pass
    index = _app_index(app)
    if text.lstrip("\ufeff \t\r\n").startswith("<"):
        if _doctype_in_prolog(text):
            return None
        try:
            root = ET.fromstring(text)
        except (ET.ParseError, ValueError, RecursionError):
            return None
        return _parse_junit_root(root, app, index)
    return _parse_go_json(text, app, index) or _parse_cargo_text(text, app, index)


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


def _translate_files(files: list[str], mode: str,
                     app: Path | None = None) -> list[str] | None:
    """Suite paths as the runner's argv wants them, or None for a bad mode.

    `paths` is raw (Vitest, pytest). `go-packages` is the packages
    containing the suites (`./render`, `.` at the root), deduplicated:
    `go test` runs a package whole. `java-classes` is one comma-joined
    Surefire `-Dtest=` value of fully-qualified class names derived from
    the `src/test/java/` layout (simple names outside it, which Surefire
    also accepts); `gradle-classes` is the same class names as repeated
    `--tests <class>` pairs, the only shape Gradle's test filter takes
    (no comma list). `cargo-targets` is a `--manifest-path` for the crate
    containing the suites (the folder above their `src/` or `tests/`;
    Cargo runs from /app, where a member crate's manifest is not) plus
    Cargo selectors: `--test <stem>` for integration suites under
    `tests/`, `--lib` for unit suites under `src/` (the whole library's
    unit tests), `--bins` under `src/bin/`. Suites spanning several
    crates get one group per crate, which Cargo refuses rather than
    silently running only one of them.
    """
    if mode == "paths":
        return list(files)
    if mode == "go-packages":
        packages = []
        for file in files:
            directory = Path(file).parent.as_posix()
            package = "." if directory == "." else f"./{directory}"
            if package not in packages:
                packages.append(package)
        return packages
    if mode in ("java-classes", "gradle-classes"):
        classes = []
        for file in files:
            parts = Path(file).with_suffix("").parts
            for start in range(len(parts) - 2):
                if parts[start:start + 3] == ("src", "test", "java"):
                    parts = parts[start + 3:]
                    break
            else:
                parts = parts[-1:]
            name = ".".join(parts)
            if name not in classes:
                classes.append(name)
        if mode == "gradle-classes":
            return [arg for name in classes for arg in ("--tests", name)]
        return [",".join(classes)] if classes else []
    if mode == "cargo-targets":
        groups: dict[str, list[tuple[str, ...]]] = {}
        for file in files:
            parts = Path(file).parts
            crate = None
            if app is not None:
                # The crate root is where Cargo.toml actually is; a
                # member nested under a folder named src/ or tests/
                # defeats guessing from path segments alone.
                for depth in range(len(parts) - 1, -1, -1):
                    if (app.joinpath(*parts[:depth]) / "Cargo.toml").is_file():
                        crate = parts[:depth]
                        break
            if crate is None:
                roots = [parts.index(segment) for segment in ("src", "tests")
                         if segment in parts[:-1]]
                crate = parts[:min(roots)] if roots else parts[:-1]
            rest = parts[len(crate):]
            if rest[:1] == ("tests",) and len(rest) == 2:
                selector = ("--test", Path(file).stem)
            elif rest[:1] == ("tests",):
                # Nested under tests/: a module of some target, not a
                # target itself; run every integration target.
                selector = ("--tests",)
            elif rest[:2] == ("src", "bin"):
                selector = ("--bins",)
            elif app is not None \
                    and not app.joinpath(*crate, "src", "lib.rs").is_file() \
                    and app.joinpath(*crate, "src", "main.rs").is_file():
                selector = ("--bins",)  # binary-only crate: no --lib
            else:
                selector = ("--lib",)
            manifest = "/".join([*crate, "Cargo.toml"])
            if selector not in groups.setdefault(manifest, []):
                groups[manifest].append(selector)
        selectors: list[str] = []
        for manifest, group in groups.items():
            selectors += ["--manifest-path", manifest]
            for selector in group:
                selectors += selector
        return selectors
    return None


def _surefire_modules(app: Path) -> list[Path]:
    """Folders under `app` holding a pom.xml: Maven modules."""
    modules = []
    for folder, dirs, names in os.walk(app):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "target")
                   and not os.path.islink(os.path.join(folder, d))]
        if "pom.xml" in names:
            modules.append(Path(folder))
    return modules


def _prepare_output_dir(path: Path, reports: tuple[str, ...] = (),
                        clear: tuple[str, ...] = ()) -> None:
    """Makes a build-output folder writable by USER and clears stale reports.

    The folder a compiled runner writes into (Maven's target/, Gradle's
    build/ and .gradle/) sits in a tree that is read-only for the
    runner's nobody user. One the image build left (owned by the app
    user) is removed and recreated world-writable with the sticky bit;
    one a previous run in this grade created (owned by USER) keeps its
    compiled classes for probe speed and only loses its reports, so a
    stale TEST-*.xml can never be collected as this run's result. A
    symlinked folder is replaced, never followed.
    """
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        path.unlink()
    if path.is_dir() and path.stat().st_uid == USER:
        folder = path.joinpath(*reports) if reports else None
        # A symlinked component (build/test-results -> elsewhere) must
        # not let the stale-report clearing delete files outside the
        # build tree as root.
        if folder is not None and folder.is_dir() and not any(
                path.joinpath(*reports[:i]).is_symlink()
                for i in range(1, len(reports) + 1)):
            for stale in folder.glob("TEST-*.xml"):
                if not stale.is_symlink():
                    stale.unlink()
        for relative in clear:
            planted = path / relative
            if planted.is_symlink() or planted.is_file():
                planted.unlink()
            elif planted.is_dir():
                shutil.rmtree(planted)
        return
    if path.is_dir():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    path.chmod(0o1777)
    try:
        # Owned by the runner user from the start, so the next run (a
        # probe observation) reuses the compiled classes instead of
        # deleting and rebuilding every module.
        os.chown(path, USER, USER)
    except OSError:
        pass


def _prepare_surefire(app: Path) -> None:
    """Each Maven module's target/ writable by USER, stale reports cleared.

    Neither -Dproject.build.directory nor -Dsurefire.reportsDirectory
    redirects Surefire's XML (verified against Surefire 3.6.1), so the
    reports land in the tree and the verifier prepares for them.
    """
    for module in _surefire_modules(app):
        _prepare_output_dir(module / "target", ("surefire-reports",))


def _collect_junit_dirs(app: Path, report_dirs: list[tuple[Path, Path]]) -> dict | None:
    """TEST-*.xml under each (reports folder, module) merged, or None.

    None when no report file is usable: a missing, oversized, DOCTYPE-
    carrying, malformed, or unmappable report is no report at all, so
    grading fails loudly instead of collecting a partial truth. The
    module attributes a class name that exists in two modules to the
    module whose runner wrote this report.
    """
    index = _app_index(app)
    results: dict[str, list[dict]] = {}
    found = total = 0
    for reports, module in report_dirs:
        if not reports.is_dir() or reports.is_symlink():
            continue
        for report_file in sorted(reports.glob("TEST-*.xml")):
            data = _read_capped(report_file, MAX_REPORT_BYTES)
            if data is None:
                return None
            total += len(data)
            if total > MAX_REPORT_BYTES or _doctype_in_prolog(
                    data.decode(errors="replace")):
                return None
            try:
                root = ET.fromstring(data.decode())
            except (ET.ParseError, ValueError, RecursionError):
                return None
            parsed = _parse_junit_root(root, app, index, module)
            if parsed is None:
                return None
            found += 1
            for result in parsed["testResults"]:
                results.setdefault(result["name"], []).extend(result["assertionResults"])
    if not found:
        return None
    return {"testResults": [{"name": name, "assertionResults": cases}
                            for name, cases in results.items()]}


def _collect_surefire(app: Path) -> dict | None:
    """Every module's Surefire XML merged, or None if there is none usable."""
    return _collect_junit_dirs(app, [
        (module / "target" / "surefire-reports", module)
        for module in _surefire_modules(app)])


# The Gradle preset's init script (#47): a multi-project build applies
# the --tests filter to every project's test task, and a project with
# no matching test fails the build. There is no CLI flag for that, so
# the verifier writes this script before each Gradle run and the preset
# passes it with -I — Maven's -Dsurefire.failIfNoSpecifiedTests=false
# equivalent. A class found in no project still yields no report
# cases, which fails grading.
GRADLE_INIT = Path("/tmp/orl-gradle-init.gradle")
# The preset's GRADLE_USER_HOME (orl.target.GRADLE_RUNNER): the one
# home the verifier prepares, because it knows the path is its own.
GRADLE_HOME = Path("/tmp/orl-gradle-home")
_GRADLE_INIT_SCRIPT = """// Written by the verifier before each Gradle run: let projects that
// contain none of the named test classes pass their test task.
allprojects {
    tasks.withType(org.gradle.api.tasks.testing.Test).configureEach {
        it.filter.failOnNoMatchingTests = false
    }
}
"""


def _write_gradle_init() -> None:
    """The init script at GRADLE_INIT, replaced safely or not at all.

    Whatever sits at the path (a symlink the runner user planted before
    the first run, a previous grade's copy) is removed, never followed,
    and the script is created exclusively: if something reappears in
    between, the grade fails closed instead of running a script the
    agent chose. The sticky bit on /tmp keeps the nobody user from
    replacing the root-owned file between runs.
    """
    try:
        if GRADLE_INIT.is_symlink() or GRADLE_INIT.is_file():
            GRADLE_INIT.unlink()
        elif GRADLE_INIT.is_dir():
            shutil.rmtree(GRADLE_INIT)
        handle = os.open(GRADLE_INIT, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        with os.fdopen(handle, "w") as script:
            script.write(_GRADLE_INIT_SCRIPT)
    except OSError as error:
        raise Rejected(f"cannot write the Gradle init script: {error}") from None


def _gradle_projects(app: Path) -> list[Path]:
    """Folders under `app` holding a Gradle build or settings file."""
    projects = []
    for folder, dirs, names in os.walk(app):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "target",
                                                "build", ".gradle")
                   and not os.path.islink(os.path.join(folder, d))]
        if {"build.gradle", "build.gradle.kts",
                "settings.gradle", "settings.gradle.kts"} & set(names):
            projects.append(Path(folder))
    return projects


def _gradle_report_dirs(app: Path) -> list[tuple[Path, Path]]:
    """Every project's (build/test-results/test, project) under `app`.

    Found by walking for the report folder itself, not only under
    folders with a build file: a subproject whose build logic lives in
    the root build file still writes reports, and a stale one there
    must be cleared and collected like any other. Symlinked folders are
    never descended into, so a link cannot pull reports from outside
    the tree.
    """
    found = []
    for folder, dirs, _names in os.walk(app):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "target",
                                                ".gradle")
                   and not os.path.islink(os.path.join(folder, d))]
        if Path(folder).name == "build":
            reports = Path(folder) / "test-results" / "test"
            if reports.is_dir() and not (Path(folder) / "test-results").is_symlink() \
                    and not reports.is_symlink():
                found.append((reports, Path(folder).parent))
            dirs[:] = []  # build output holds no nested projects
    return found


def _gradle_included_projects(app: Path) -> list[Path]:
    """Subproject folders a settings file includes, build file or not.

    A subproject configured entirely from the root build file has no
    build.gradle of its own, so _gradle_projects misses it and its
    build/ would stay unwritable. The settings file's include lines
    name it (`include 'app', ':lib:core'`, `include(":app")`); a
    custom projectDir assignment is not parsed. Included builds
    (`includeBuild 'build-logic'`) are roots of their own and are
    returned too, with their own settings parsed in turn.
    """
    found: list[Path] = []
    seen: set[Path] = set()
    queue = _gradle_projects(app)
    while queue:
        project = queue.pop()
        for name in ("settings.gradle", "settings.gradle.kts"):
            settings = project / name
            if not settings.is_file() or settings.is_symlink():
                continue
            text = (_read_capped(settings, MAX_REPORT_BYTES) or b"").decode(
                errors="replace")
            for line in text.splitlines():
                for kind, rest in re.findall(
                        r"\b(includeBuild|include)\b(.*)", line):
                    for quoted in re.findall(r"['\"]([^'\"]+)['\"]", rest):
                        if kind == "include":
                            folder = project.joinpath(
                                *quoted.strip(":").split(":"))
                        else:
                            folder = project / quoted
                        if folder.is_dir() and not folder.is_symlink() \
                                and folder not in seen:
                            seen.add(folder)
                            found.append(folder)
                            queue.append(folder)
    return found


# Init scripts Gradle loads automatically from a user home or project
# .gradle folder, beside the verifier's own -I script.
_GRADLE_INIT_FILES = ("init.d", "init.gradle", "init.gradle.kts")


def _clear_gradle_init_scripts(home: Path) -> None:
    """Planted init scripts out of a custom Gradle user home.

    Only when the runner user could have planted them (it owns the
    home or the home is world-writable): a read-only warmed cache
    keeps whatever its author put there, and the rest of the home is
    never touched.
    """
    if not home.is_dir() or home.is_symlink():
        return
    info = home.stat()
    if info.st_uid != USER and not info.st_mode & 0o002:
        return
    for name in _GRADLE_INIT_FILES:
        planted = home / name
        if planted.is_symlink() or planted.is_file():
            planted.unlink()
        elif planted.is_dir():
            shutil.rmtree(planted)


def _prepare_gradle(app: Path, env: dict[str, str] | None = None) -> None:
    """Init script written; each project's build/ writable, stale cleared.

    Gradle writes build output and JUnit XML under each project's
    build/, and project state under the root project's .gradle/ — both
    in a tree read-only for the nobody user. Every project folder (a
    build/settings file, or a settings include with neither) gets a
    writable build/ and .gradle/: the root project is where the runner
    starts (/app), a custom command may root it in a subfolder with
    -p, and an included build is a root of its own. A build/ holding
    stale reports under a folder with no build file is prepared as
    well. Kept .gradle/ and preset-home folders lose any planted init
    scripts (init.d/, init.gradle[.kts]): one agent code planted
    during a run would execute at configuration time in the next,
    before the verifier's own. A custom GRADLE_USER_HOME keeps its
    cache; only init scripts the runner user could have planted are
    cleared from it.
    """
    _write_gradle_init()
    prepared: set[Path] = set()

    def prepare(path: Path, reports: tuple[str, ...] = (),
                clear: tuple[str, ...] = ()) -> None:
        if path not in prepared:
            prepared.add(path)
            _prepare_output_dir(path, reports, clear)

    projects = _gradle_projects(app) + _gradle_included_projects(app)
    for project in projects:
        prepare(project / "build", ("test-results", "test"))
        prepare(project / ".gradle", clear=_GRADLE_INIT_FILES)
    prepare(app / ".gradle", clear=_GRADLE_INIT_FILES)
    for reports, project in _gradle_report_dirs(app):
        prepare(project / "build", ("test-results", "test"))
    home = (env or {}).get("GRADLE_USER_HOME", str(GRADLE_HOME))
    if home == str(GRADLE_HOME):
        prepare(GRADLE_HOME, clear=_GRADLE_INIT_FILES)
    else:
        _clear_gradle_init_scripts(Path(home))


def _collect_gradle(app: Path) -> dict | None:
    """Every project's Gradle JUnit XML merged, or None if none usable."""
    return _collect_junit_dirs(app, _gradle_report_dirs(app))


def _quota_cpus(quota: int, period: int) -> int | None:
    """Whole CPUs a cgroup quota allows, floored: a 1.5-CPU container
    capped at 2 workers is still oversubscribed, so never round up."""
    if quota <= 0 or period <= 0:
        return None
    return max(1, quota // period)


def _container_cpus() -> int:
    """CPUs this container may actually use: cgroup quota, else affinity.

    Test runners size their worker pools from the host's core count, not
    the container's limit, so a 4-CPU verifier on a 12-core bench spawns
    12 workers; two such containers oversubscribe the host (load far past
    its cores), every run slows down, and timeouts/flake start
    invalidating measurements (#75). The verifier therefore caps runner
    workers at the container's own CPUs.
    """
    try:  # cgroup v2
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max" and (cpus := _quota_cpus(int(quota), int(period))):
            return cpus
    except (OSError, ValueError):
        pass
    try:  # cgroup v1
        quota = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text())
        period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
        if cpus := _quota_cpus(quota, period):
            return cpus
    except (OSError, ValueError):
        pass
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 1)


def _worker_limit(runner_env: dict, env: dict) -> int:
    """ORL_RUNNER_WORKERS (runner env or call env) overrides the CPU count."""
    raw = env.get("ORL_RUNNER_WORKERS") or runner_env.get("ORL_RUNNER_WORKERS")
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass  # a bad value must not break grading; fall back to CPUs
    return _container_cpus()


def _limit_workers(command: list[str], workers: int) -> list[str]:
    """Cap a recognized runner's worker pool at `workers`, in argv.

    Only flags the runner itself documents, only when the task's command
    does not already set them, and never changing which tests run or how
    they are isolated — just how many run at once. pytest and Surefire
    are single-fork by default and need nothing; Go, Cargo, and Gradle
    also get env caps in _worker_env.
    """
    def is_runner(name: str) -> bool:
        return any(Path(arg).name in (name, f"{name}.mjs") for arg in command)

    if is_runner("vitest") and not any("maxWorkers" in arg for arg in command):
        at = command.index("run") + 1 if "run" in command else len(command)
        return [*command[:at], f"--maxWorkers={workers}", *command[at:]]
    if command and Path(command[0]).name in ("gradle", "gradlew") and not any(
            arg.startswith("--max-workers") for arg in command):
        return [command[0], f"--max-workers={workers}", *command[1:]]
    if is_runner("pytest") and "-n" in command:
        # pytest-xdist only parallelizes when asked; `-n auto` asks for the
        # host's cores, so cap that ask at the container's.
        at = command.index("-n")
        if at + 1 < len(command) and command[at + 1] in ("auto", "logical"):
            return [*command[:at + 1], str(workers), *command[at + 2:]]
        return command
    if command[:2] == ["go", "test"] and not any(
            arg == "-p" or arg.startswith("-p=") for arg in command):
        return [*command[:2], f"-p={workers}", *command[2:]]
    return command


def _worker_env(workers: int) -> dict[str, str]:
    """Env caps for runners that read them. A task's own runner env and the
    call env are layered over these in run_runner, so an explicit value in
    expected.json still wins."""
    return {"GOMAXPROCS": str(workers), "CARGO_BUILD_JOBS": str(workers),
            "RUST_TEST_THREADS": str(workers)}


# Persistent transform cache (#78). A verifier trial spends most of its
# runner time transforming/importing the same module graph every
# container, because the runner caches die with the container. The fix
# is not a shared volume — Harbor's separate verifier environment takes
# no user mounts, and a writable cache shared between variants would be
# a state channel between runs that must stay independent. Instead the
# cache is warmed once, at verifier-image build time (warm_cache below,
# run from the scaffolded tests/Dockerfile), and baked into the image:
# keyed by the image itself, which Harbor tags by a hash of tests/, so
# a changed task, suite, dependency tree, or runner config is a
# different image with a freshly warmed cache, and no variant, attack,
# or agent run can write back into it — container writes are
# copy-on-write and discarded. At grade time the baked cache is
# read-only to USER: a poisoned cache file is executed by Vitest until
# its source changes (measured, Vitest 5.1), so a cache the runner user
# can write is a cache the agent's code can poison for the probe phase
# of the same grade. Read-only misses degrade gracefully: changed
# files simply transform in memory again. Where no baked cache exists
# (old images, other runners, CI), behavior is exactly as before.
#
# Vitest >= 4.0.11 persists transformed modules under
# node_modules/.experimental-vitest-cache (experimental, opt-in),
# Vitest 5 under node_modules/.vitest-cache (on by default, env
# VITEST_FS_MODULE_CACHE); older Vitest has no persistent transform
# cache, but Node's compile cache still saves re-compiling the runner
# and its externalized dependencies on every trial.
CACHE_DIRS = ("node_modules/.vitest-cache",
              "node_modules/.experimental-vitest-cache",
              "node_modules/.cache/node-compile-cache")
COMPILE_CACHE = "node_modules/.cache/node-compile-cache"


def _is_vitest(runner: dict | None) -> bool:
    command = (runner or {}).get("command", DEFAULT_RUNNER)
    return any(Path(arg).name in ("vitest", "vitest.mjs") for arg in command)


def _writable_by_user(path: Path) -> bool:
    """Could USER (nobody) write here? Mode bits only: the verifier runs
    as root, so os.access would answer for root, not for the runner."""
    try:
        info = path.stat()
    except OSError:
        return False
    if info.st_uid == USER:
        return bool(info.st_mode & 0o200)
    if info.st_gid == USER:
        return bool(info.st_mode & 0o020)
    return bool(info.st_mode & 0o002)


def _cache_env(runner: dict | None, app: Path | None = None) -> dict[str, str]:
    """Env that lets the runner read the baked transform cache, or that
    disables persistent caching when reading it would be unsafe.

    Only a cache USER cannot write is ever read: if any cache directory
    is writable by the runner user, agent code could have planted the
    entries a later phase executes, so the persistent cache is switched
    off for this run instead. ORL_NO_TRANSFORM_CACHE=1 (runner env in
    expected.json, or the verifier's own environment) is the escape
    hatch, and it wins over a runner env that asks for the cache: this
    is layered after the runner env in run_runner. A task's explicit
    VITEST_FS_MODULE_CACHE=false is likewise honored when the cache is
    safe; only the safety refusal overrides the task's own setting.
    """
    if not _is_vitest(runner):
        return {}
    app = APP if app is None else app
    runner_env = (runner or {}).get("env", {})
    if (runner_env.get("ORL_NO_TRANSFORM_CACHE") == "1"
            or os.environ.get("ORL_NO_TRANSFORM_CACHE") == "1"):
        return {"VITEST_FS_MODULE_CACHE": "false"}
    present = [app / name for name in CACHE_DIRS if (app / name).is_dir()]
    if not present:
        return {}
    # Every entry, not just the top folders: one writable module file
    # is one poisonable module, whoever owns the directory above it.
    if any(_writable_by_user(path) for root in present
           for path in [root, *root.rglob("*")]):
        return {"VITEST_FS_MODULE_CACHE": "false"}
    env = {}
    if "VITEST_FS_MODULE_CACHE" not in runner_env:
        env["VITEST_FS_MODULE_CACHE"] = "true"
    if (app / COMPILE_CACHE).is_dir() and "NODE_COMPILE_CACHE" not in runner_env:
        env["NODE_COMPILE_CACHE"] = str(app / COMPILE_CACHE)
    return env


def _lock_cache(app: Path) -> None:
    """Make every cache entry root-owned and read-only to USER.

    Ownership is the point, not just modes: the warmup runner runs as
    USER, so its entries belong to USER, and a 644 file its owner can
    still write (and chmod) is a poisonable cache with extra steps.
    Transferring the tree to root — this runs as root, at image build
    — is what makes the baked cache immutable to the runner user.
    """
    for name in CACHE_DIRS:
        root = app / name
        if not root.is_dir() or root.is_symlink():
            continue
        for path in [root, *root.rglob("*")]:
            if path.is_symlink():
                path.unlink()
                continue
            try:
                os.chown(path, 0, 0)
            except OSError:
                pass  # not root (local run): _cache_env will refuse it
            path.chmod(0o755 if path.is_dir() else 0o644)


def warm_cache(app: Path = APP, tests: Path = TESTS) -> None:
    """Warm the transform cache at verifier-image build time (#78).

    Installs the hidden suites over the parent-commit tree — the nop
    state every variant starts from — runs the runner once so the
    module graph transforms into the persistent cache, removes the
    suites again (they must not sit readable in the image's /app), and
    locks the cache read-only. The runner's verdict here means
    nothing: on the parent tree the fixed tests are expected to fail.
    Warming is an optimization, never a gate: any failure leaves a
    cold cache and a build that still succeeds, because a task whose
    suites cannot run at build time must fail in validation, where the
    failure is reported, not silently at image build.
    """
    try:
        expected = json.loads((tests / "expected.json").read_text())
    except (OSError, ValueError):
        return
    runner = expected.get("runner")
    if not _is_vitest(runner) or not expected.get("suites"):
        return
    if ((runner or {}).get("env", {}).get("ORL_NO_TRANSFORM_CACHE") == "1"
            or os.environ.get("ORL_NO_TRANSFORM_CACHE") == "1"):
        print("transform cache warmup skipped: ORL_NO_TRANSFORM_CACHE=1")
        return
    installed = []
    try:
        for name in CACHE_DIRS:
            folder = app / name
            folder.mkdir(parents=True, exist_ok=True)
            # Writable while warming (the runner runs as USER); locked
            # read-only below, before the image layer is committed.
            # Parents keep their modes (a writable .cache scratch dir
            # stays writable); they only gain traverse permission.
            folder.chmod(0o777)
            for parent in folder.parents:
                if parent == app:
                    break
                parent.chmod(parent.stat().st_mode | 0o111)
        for name, path in _files(tests, "suites").items():
            target = app / Path(name).relative_to("suites")
            _install(path, target, app)
            installed.append(target)
        env = {"VITEST_FS_MODULE_CACHE": "true",
               "NODE_COMPILE_CACHE": str(app / COMPILE_CACHE)}
        code, _report, log = run_runner(
            [s["file"] for s in expected["suites"]], env, runner)
        if code == 124:
            print(f"transform cache warmup timed out; cache may be partial\n{log[-2000:]}")
    except Exception as error:  # noqa: BLE001 - warming must not fail the build
        print(f"transform cache warmup skipped: {error}")
    finally:
        for target in installed:
            target.unlink(missing_ok=True)
        try:
            _lock_cache(app)
        except OSError as error:
            # A cache that could not be locked is refused at grade time
            # by _cache_env; it must not fail the image build either.
            print(f"transform cache could not be locked: {error}")
    warmed = [name for name in CACHE_DIRS
              if (app / name).is_dir() and any((app / name).rglob("*"))]
    print(f"transform cache warmed: {', '.join(warmed) or 'nothing cached'}")


def run_runner(files: list[str], env: dict[str, str],
               runner: dict | None = None) -> tuple[int, dict | None, str]:
    runner = runner or {}
    translated = _translate_files(files, runner.get("files", "paths"), APP)
    report_mode = runner.get("report", "file")
    if translated is None or report_mode not in ("file", "stdout", "surefire", "gradle"):
        return 127, None, (f"unknown runner mode: files={runner.get('files')!r} "
                           f"report={report_mode!r}")
    report = scratch() / "report.json"
    command = []
    for arg in runner.get("command", DEFAULT_RUNNER):
        if arg == "{files}":
            command += translated
        else:
            command.append(arg.replace("{report}", str(report))
                           .replace("{files}", ",".join(translated)))
    if report_mode == "surefire":
        _prepare_surefire(APP)
    if report_mode == "gradle":
        _prepare_gradle(APP, runner.get("env", {}))
    workers = _worker_limit(runner.get("env", {}), env)
    command = _limit_workers(command, workers)
    try:
        code, stdout, stderr = _as_user(
            command, APP, _worker_env(workers) | runner.get("env", {})
            | _cache_env(runner) | env)
    except (OSError, IndexError, ValueError) as error:
        # The runner could not even start (missing binary, empty command):
        # a clean "did not run", not a crashed grade.
        return 127, None, f"runner did not start: {error}"
    log = stdout + stderr
    if report_mode == "stdout":
        return code, _parse_report(stdout, APP), log
    if report_mode == "surefire":
        return code, _collect_surefire(APP), log
    if report_mode == "gradle":
        return code, _collect_gradle(APP), log
    data = _read_capped(report, MAX_REPORT_BYTES)
    if data is None:
        return code, None, log
    try:
        return code, _parse_report(data.decode(), APP), log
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
    # A root-package probe lives at the top level: folder "." (#38).
    driver_name = template.replace("{id}", uuid.uuid4().hex)
    name = driver_name if folder in ("", ".") else f"{folder}/{driver_name}"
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
    _mark("suites_ready_at")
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
            env=os.environ | {"PYTHONPATH": str(tests), "ORL_PROBE_DRIVERS": str(driver_log),
                              "ORL_TIMING_OUT": str(driver_log.parent)},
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
    global _TIMING_OUT
    _TIMING.clear()
    _TIMING_OUT = out
    planted = out / "timing.json"
    if planted.is_dir() and not planted.is_symlink():
        shutil.rmtree(planted, ignore_errors=True)
    else:
        planted.unlink(missing_ok=True)
    _mark("grade_started_at", _GRADE_STARTED_AT)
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
        _mark("submission_taken_at")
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
    _mark("grade_finished_at")
    (out / "grade.json").write_text(json.dumps(
        {"problems": problems, "ignored": ignored, "timing": dict(_TIMING)}, indent=2) + "\n")
    return problems


def main(sent: Path = SENT, app: Path = APP, tests: Path = TESTS, out: Path = OUT) -> None:
    out.chmod(0o700)
    if (out / "reward.txt").is_symlink():
        (out / "reward.txt").unlink()  # never write the reward through a link
    (out / "reward.txt").write_text("0\n")
    # Same for the timing markers: whatever the agent left in the
    # shared verifier folder is not a measurement (#82), including a
    # directory wearing the name.
    planted = out / "timing.json"
    if planted.is_dir() and not planted.is_symlink():
        shutil.rmtree(planted, ignore_errors=True)
    else:
        planted.unlink(missing_ok=True)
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
    if sys.argv[1:] == ["--warm-cache"]:
        # Verifier-image build time only (see warm_cache): bake the
        # transform cache into the image, read-only. Never a grade.
        warm_cache()
    else:
        main()
