"""Starts a task from a commit: images, golden patch, the commit's tests and task.toml.

    orl scaffold <commit> --name <task> --sources <glob> --repo <clone>

The parent defaults to <commit>^ and tasks to <repo root>/tasks; target
settings (including the test runner) come from the ORL_* environment, with
--runner picking a preset over ORL_RUNNER. See `orl scaffold --help`.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Literal

from orl.evidence import REPO
from orl.target import RUNNERS, Target

VERIFIER_FILES = ("grade.py", "test.sh")


def _resolve_verifier(package: Path | None = None) -> Path:
    """Where grade.py/test.sh are copied from, independent of ORL_REPO.

    The wheel bundles them inside the package (hatch force-include from
    pipeline/verifier/, the single source of truth), so an installed
    `orl scaffold` works standalone; a source checkout has no bundled
    copy and falls back to pipeline/verifier next to the package. When
    neither is complete, the bundled location is returned so the error
    names where the files were expected.
    """
    package = Path(__file__).resolve().parent if package is None else package
    bundled = package / "verifier"
    checkout = package.parent / "verifier"
    for candidate in (bundled, checkout):
        if all((candidate / name).is_file() for name in VERIFIER_FILES):
            return candidate
    return bundled


VERIFIER = _resolve_verifier()


def _resolve_cheats(package: Path | None = None) -> Path:
    """Where the generic cheat templates are copied from, like the verifier.

    The wheel bundles pipeline/cheats inside the package (hatch
    force-include); a source checkout falls back to pipeline/cheats next
    to the package. Resolving through ORL_REPO instead made an installed
    scaffold silently produce a task with no attack cases.
    """
    package = Path(__file__).resolve().parent if package is None else package
    bundled = package / "cheats"
    checkout = package.parent / "cheats"
    for candidate in (bundled, checkout):
        if any(candidate.glob("*.sh")):
            return candidate
    return bundled


CHEATS = _resolve_cheats()


def _default_tasks() -> Path:
    """Where scaffold creates tasks when --tasks is not given.

    In a checkout (or with ORL_REPO pointing at the task repository) that
    is <repo root>/tasks. Installed from a wheel with neither, REPO
    resolves inside site-packages, so tasks go under the current
    directory instead of the Python installation.
    """
    if os.environ.get("ORL_REPO") or (REPO / "pipeline" / "cheats").is_dir():
        return REPO / "tasks"
    return Path.cwd() / "tasks"
# `grade` is loaded lazily in is_source(), from VERIFIER: importing this
# module (and `orl scaffold --help`) must not need the verifier files.

# Both images start with the same instructions, so the bench builds and stores them once.
BASE = """\
FROM {base_image}

ENV CI=1 COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable 2>/dev/null || true; install -d -o {app_user} -g {app_user} /app
USER {app_user}
WORKDIR /app

# The tree of the parent commit in a new repository: no later history, no remote.
RUN git config --global user.name dev && git config --global user.email dev@example.com \\
 && git config --global init.defaultBranch main && git config --global advice.detachedHead false \\
 && git init -q . \\
 && git fetch -q --depth 1 {repo_url} {parent} \\
 && git checkout -q FETCH_HEAD \\
 && rm -rf .git \\
 && git init -q . && git add -A && git commit -q -m "Initial commit"

RUN {install_command}
"""

# Harbor empties an artifact's folder in the verifier before filling it. Collecting through
# another path keeps the verifier's own /app clean.
AGENT_IMAGE = """
USER root
RUN mkdir /submission && cd /submission && for root in {roots}; do ln -s /app/$root $root; done
USER {app_user}
"""

# Root-package tasks (#38): the graded sources sit at the repository root
# (gin's context.go), so the artifact is the whole tree, collected through
# /submission for the same reason as above. The verifier's filter, not the
# artifact, decides what is taken: only `sources` matches that are not
# NOT_SOURCES (go.mod, package.json, ...) are installed. The artifact
# excludes keep .git and test files out of the collection.
AGENT_IMAGE_ROOT = """
USER root
RUN ln -s /app /submission
USER {app_user}
"""

VERIFIER_IMAGE = """
USER root
COPY . /tests
# The tests run as a user that owns nothing in /app; the target may need a
# writable scratch dir for its test runner (see Target.verifier_setup).
RUN chmod -R go-rwx /tests && {verifier_setup}
# Warm the runner's transform cache into the image (#78): one suite run
# over the parent tree at build time, suites removed again, cache left
# read-only to the runner user. Every variant and calibration attempt
# then starts with the module graph already transformed instead of
# paying it per container. The cache is keyed by this image — Harbor
# tags it by a hash of tests/ — so a changed task rebuilds and rewarms,
# and no run can write back into it. Warming never fails the build;
# runners without a persistent cache simply skip it. To opt out, delete
# this line (and rebuild), or set ORL_NO_TRANSFORM_CACHE=1 in the
# runner env of expected.json.
RUN python3 /tests/grade.py --warm-cache
"""

TOML = """\
schema_version = "1.4"
artifacts = [
{artifacts}
]

[task]
name = "{namespace}/{name}"

[metadata]
type = "TODO"
difficulty = "TODO"
repo = "{repo_url}"
commit = "{commit}"
parent = "{parent}"
{pull_request}
{origin}

[environment]
network_mode = "public"
build_timeout_sec = 1800
cpus = 4
memory_mb = 5120

[agent]
network_mode = "no-network"
timeout_sec = 1800

[verifier]
environment_mode = "separate"
timeout_sec = 1500

# Only to tell the author what the agent touched outside the accepted folders.
[[verifier.collect]]
command = "git -C /app status --porcelain > /logs/artifacts/git-status.txt"

[verifier.environment]
network_mode = "no-network"
build_timeout_sec = 1800
cpus = 4
memory_mb = 5120
"""


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def _validate_pull_request(pull_request: int | None | Literal["derive"]) -> None:
    if pull_request == "derive" or pull_request is None:
        return
    if (isinstance(pull_request, bool) or not isinstance(pull_request, int)
            or not 0 < pull_request < 2**63):  # TOML integers are 64-bit
        raise ValueError(
            f"pull_request must be a positive integer, None, or 'derive', "
            f"not {pull_request!r}")


def _check_pull_request(task: Path,
                        pull_request: int | None | Literal["derive"]) -> None:
    """Refuse an explicit pull_request that disagrees with task.toml.

    create() keeps an existing task.toml, so without this an explicit
    mining result that conflicts with the recorded one would be
    silently ignored — two answers to "which PR is this?" in one task.
    "derive" never conflicts: the recorded value (hand edits included)
    stands.
    """
    toml = task / "task.toml"
    if pull_request == "derive" or not toml.exists():
        return
    try:
        metadata = tomllib.loads(toml.read_text()).get("metadata", {})
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"existing {toml} does not parse: {error}") from error
    recorded = metadata.get("pull_request")
    matches = (recorded is None if pull_request is None
               else type(recorded) is int and recorded == pull_request)
    if not matches:
        raise ValueError(
            f"{task} already exists with pull_request {recorded!r}; "
            f"refusing to re-scaffold with pull_request {pull_request!r} "
            "over it — pick another name, edit task.toml, or remove the task")


def _pull_request_line(subject: str,
                       pull_request: int | None | Literal["derive"] = "derive") -> str:
    """The task.toml [metadata] line recording the change's PR, if any.

    An explicit `pull_request` — the mining result, passed through
    `--pull-request` / `--no-pull-request` — wins over the subject, so
    a candidate mined with a no-capture pattern does not acquire a PR
    link scaffold inferred on its own. Otherwise ("derive") a trailing
    `(#N)` in the commit subject is recorded as an integer instead of
    leaving a TODO. With no PR to record (#39: a direct commit, or a
    squash that dropped the suffix) TOML has no null, so the key is
    omitted and a comment says why: absence is a fact, not a field the
    author forgot, and the commit recorded above it is the ground
    truth. An author who knows a PR the subject does not name (or
    whose `(#N)` named an issue) edits the line by hand; re-scaffolding
    keeps the edited task.toml.
    """
    _validate_pull_request(pull_request)
    if isinstance(pull_request, int):
        return f"pull_request = {pull_request}"
    if pull_request is None:
        return ("# No pull_request recorded for this task; the commit above "
                "is the ground truth.\n"
                "# Add pull_request = N here if the change came from a PR.")
    match = re.search(r"\(#([0-9]+)\)$", subject)
    # Length before int(): thousands of digits would hit Python's
    # decimal-conversion limit and abort scaffolding. A PR number is
    # positive and fits a TOML 64-bit integer (at most 19 digits).
    if match and len(match[1]) <= 19 and 0 < int(match[1]) < 2**63:
        return f"pull_request = {int(match[1])}"
    return ("# No trailing (#N) PR reference in the commit subject; the commit "
            "above is the ground truth.\n"
            "# Add pull_request = N here if the change came from a PR the "
            "subject does not name.")


# (path, content hash) -> NOT_SOURCES, so a repointed VERIFIER (tests)
# or an edited grade.py is never served stale patterns — a same-size
# edit preserving mtime included, which mtime/size keys would miss.
_not_sources_cache: tuple[tuple[str, str], list[str]] | None = None


def _patterns(grade_source: bytes) -> list[str]:
    """grade.NOT_SOURCES from these exact grade.py bytes.

    Compiling the source directly (not importing `grade` via sys.path,
    and not exec_module) keeps the patterns tied to the grade.py that
    sync_verifier copies into the task, cannot pick up an unrelated
    `grade` module, and cannot reuse timestamp-based .pyc bytecode
    after a same-size edit within one second.
    """
    global _not_sources_cache
    grade_py = VERIFIER / "grade.py"
    key = (str(grade_py), hashlib.sha256(grade_source).hexdigest())
    if _not_sources_cache is not None and _not_sources_cache[0] == key:
        return _not_sources_cache[1]
    namespace = {"__name__": "_orl_verifier_grade", "__file__": str(grade_py)}
    exec(compile(grade_source, str(grade_py), "exec"), namespace)
    try:
        patterns = list(namespace["NOT_SOURCES"])
    except KeyError as error:
        raise ImportError(f"verifier at {grade_py} defines no NOT_SOURCES") from error
    _not_sources_cache = (key, patterns)
    return patterns


def _verifier_snapshot() -> dict[str, tuple[bytes, int]]:
    """The verifier files (bytes and mode), read once.

    create() filters sources and copies the verifier from this one
    snapshot, so a verifier edited mid-scaffold cannot make the golden
    patch and the copied grader disagree. Missing files refuse before
    anything is written.
    """
    missing = [name for name in VERIFIER_FILES if not (VERIFIER / name).is_file()]
    if missing:
        raise ImportError(
            f"verifier files not found under {VERIFIER} (missing {', '.join(missing)})")
    return {name: ((VERIFIER / name).read_bytes(),
                   (VERIFIER / name).stat().st_mode) for name in VERIFIER_FILES}


def _matches_source(name: str, pattern: str) -> bool:
    """One `sources` glob against a path; mirrors grade._matches_source.

    A glob with a folder (`binding/*.go`) matches nested files too (`*`
    crosses `/`, as it always has here); a glob without one (`*.go`) is
    a root-package source (#38) and matches top-level files only, so an
    author can scope a task to the root package. Keep the two copies in
    agreement: scaffold decides the golden patch, grade decides the
    submission, and they must grade the same files.
    """
    if "/" not in pattern and "/" in name:
        return False
    return fnmatch.fnmatchcase(name, pattern)


_combined_cache: dict[tuple[str, ...], re.Pattern] = {}


def _any_glob(name: str, patterns) -> bool:
    """Any plain-fnmatch glob matches, as one compiled alternation.

    NOT_SOURCES has ~170 patterns and create() asks per changed file;
    fnmatch.translate gives each glob's exact regex, so the
    alternation matches precisely what the per-pattern loop did
    (mirrors grade._matches).
    """
    key = tuple(patterns)
    combined = _combined_cache.get(key)
    if combined is None:
        parts = []
        for pattern in key:
            translated = fnmatch.translate(pattern)
            parts.append(translated[4:-3] if translated.startswith("(?s:")
                         and translated.endswith(r")\Z") else translated)
        combined = re.compile("(?s:" + "|".join(parts) + r")\Z") if parts \
            else re.compile(r"(?!)")
        if len(_combined_cache) < 8:
            _combined_cache[key] = combined
    return combined.match(name) is not None


def _matches(name: str, sources: list[str], not_sources: list[str]) -> bool:
    return (any(_matches_source(name, p) for p in sources)
            and not _any_glob(name, not_sources))


def _show_many(repo: Path, commit: str, files: list[str]) -> dict[str, bytes]:
    """File contents at `commit`, in one git process.

    A `git show` subprocess per suite file cost ~25 ms each in this
    sandbox — 500 suites, 12.7 s of pure process spawn. cat-file
    --batch -z takes NUL-separated "<commit>:<path>" requests (paths
    with newlines survive) and answers "<oid> <type> <size>\n<bytes>\n"
    per request, in order.
    """
    if not files:
        return {}
    request = b"\0".join(f"{commit}:{f}".encode() for f in files) + b"\0"
    result = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch", "-z"],
                            input=request, capture_output=True)
    if result.returncode != 0:
        # NUL-terminated batch input needs Git >= 2.38; the documented
        # prerequisite has no minimum version, so older Git keeps the
        # previous per-file reads (slower, same bytes).
        return {f: _git(repo, "show", f"{commit}:{f}") for f in files}
    out, contents, at = result.stdout, {}, 0
    for file in files:
        # Slice only the header: partition on out[at:] would copy all
        # remaining output per suite (quadratic bytes copied).
        end = out.find(b"\n", at)
        header = out[at:end] if end != -1 else out[at:]
        fields = header.rsplit(b" ", 2)
        if len(fields) != 3 or not fields[2].isdigit():
            raise ValueError(f"cannot read {file} at {commit}: {header.decode(errors='replace')}")
        size = int(fields[2])
        start = at + len(header) + 1
        contents[file] = out[start:start + size]
        at = start + size + 1  # trailing LF after each object
    return contents


_FOLDER = re.compile(r"\.?[A-Za-z0-9][A-Za-z0-9._-]*")


def normalize_sources(sources: list[str]) -> list[str]:
    """Validate `--sources` globs and strip a leading `./` from each.

    Each glob is either a root-package glob with no folder (`*.go`,
    `context.go` — artifact root `.`, #38) or starts with a plain
    top-level folder (`binding/*.go`, `.github/workflows/*.yml`),
    because that folder becomes an artifact root and a shell word in
    the agent Dockerfile. Absolute globs, `..` or empty components,
    and wildcards in the folder component are refused: they would
    collect outside the tree or break the generated image. Raises
    ValueError naming the offending glob.
    """
    normalized = []
    for glob in sources:
        cleaned = glob[2:] if glob.startswith("./") else glob
        parts = cleaned.split("/")
        if (not cleaned or cleaned in (".", "..") or cleaned.startswith("/")
                or "\\" in cleaned or any(c in cleaned for c in "\n\r\0")
                or any(part in ("", ".", "..") for part in parts)
                or (len(parts) > 1 and not _FOLDER.fullmatch(parts[0]))):
            raise ValueError(
                "--sources glob must be a root-level glob (e.g. '*.go') or "
                f"start with a plain top-level folder (e.g. 'httpx/*.py'), not {glob!r}")
        normalized.append(cleaned)
    return normalized


def roots_for(sources: list[str]) -> list[str]:
    """Artifact roots for normalized sources: ["."] if any glob is root-level.

    The root artifact collects the whole tree, so it already covers
    every subfolder glob (`*.go` plus `binding/*.go`); listing both
    would collect and grade the subfolder twice.
    """
    if any("/" not in glob for glob in sources):
        return ["."]
    return sorted({glob.split("/")[0] for glob in sources})


def is_source(name: str, sources: list[str]) -> bool:
    sources = normalize_sources(sources)
    try:
        grade_source = (VERIFIER / "grade.py").read_bytes()
    except OSError as error:
        raise ImportError(f"verifier files not found under {VERIFIER}") from error
    return _matches(name, sources, _patterns(grade_source))


def sync_verifier(task: Path, snapshot: dict[str, tuple[bytes, int]] | None = None) -> None:
    for name in VERIFIER_FILES:
        destination = task / "tests" / name
        if snapshot is None:
            shutil.copy(VERIFIER / name, destination)
        else:
            data, mode = snapshot[name]
            destination.write_bytes(data)
            destination.chmod(mode)


def common_cheats(task: Path, target: str, test: str) -> None:
    """The attacks that every task must resist. `target` is a source the tests load; `test`, one of the tests.

    Paths are shell-quoted: they come from the target repository, and a
    filename with shell metacharacters must not execute when the
    generated cheat runs.
    """
    templates = sorted(CHEATS.glob("*.sh"))
    if not templates:
        raise FileNotFoundError(
            f"no cheat templates in {CHEATS}: a task without attack cases "
            "must not be scaffolded silently")
    for template in templates:
        script = task / "cheats" / template.stem / "solve.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(template.read_text()
                          .replace("@TARGET@", shlex.quote(target))
                          .replace("@TEST@", shlex.quote(test)))
        script.chmod(0o755)


def create(name: str, commit: str, parent: str, sources: list[str], repo: Path, tasks: Path = REPO / "tasks",
           target: Target | None = None,
           pull_request: int | None | Literal["derive"] = "derive") -> Path:
    """Files written by hand later (task.toml, expected.json) are kept if they exist.

    `pull_request` is the mining result to record in task.toml: an
    integer, None for no PR, or "derive" (the default) to read a
    trailing `(#N)` off the commit subject. See `_pull_request_line`.
    """
    _validate_pull_request(pull_request)  # refuse before writing anything
    sources = normalize_sources(sources)
    snapshot = _verifier_snapshot()
    not_sources = _patterns(snapshot["grade.py"][0])
    commit, parent = _git(repo, "rev-parse", f"{commit}^{{commit}}",
                          f"{parent}^{{commit}}").decode().split()
    # Refuse before writing anything, so a bad --sources leaves no skeleton.
    # One name-status diff answers both "changed" and "kept" (not deleted).
    # With -z, status and name are separate NUL-terminated fields.
    fields = [f for f in _git(repo, "diff", "--name-status", "-z",
                              "--no-renames", parent, commit).decode().split("\0") if f]
    status = list(zip(fields[::2], fields[1::2]))
    changed = [name for _code, name in status]
    kept = [name for code, name in status if not code.startswith("D")]
    code = [f for f in changed if _matches(f, sources, not_sources)]
    if not code:
        raise ValueError(f"{commit} changes nothing that matches {sources}")
    roots = roots_for(sources)
    task = tasks / name
    _check_pull_request(task, pull_request)  # before writing anything
    for folder in ("environment", "solution", "tests"):
        (task / folder).mkdir(parents=True, exist_ok=True)

    target = target or Target.from_env()
    base = BASE.format(parent=parent, base_image=target.base_image, app_user=target.app_user,
                       repo_url=target.repo_url, install_command=target.install_command)
    if roots == ["."]:
        agent_image = AGENT_IMAGE_ROOT.format(app_user=target.app_user)
    else:
        agent_image = AGENT_IMAGE.format(roots=" ".join(roots),
                                         app_user=target.app_user)
    (task / "environment/Dockerfile").write_text(base + agent_image)
    (task / "tests/Dockerfile").write_text(base + VERIFIER_IMAGE.format(verifier_setup=target.verifier_setup))
    sync_verifier(task, snapshot)
    (task / "solution/golden.patch").write_bytes(_git(repo, "diff", "--binary", "--full-index", "--no-renames", parent, commit, "--", *code))
    solve = task / "solution/solve.sh"
    solve.write_text('#!/usr/bin/env bash\nset -e\ncd /app\ngit apply --verbose "$(dirname "$0")/golden.patch"\n')
    solve.chmod(0o755)

    suites = [f for f in kept if _any_glob(f,
              ("*.test.*", "*.spec.*", "*/test_*.py", "test_*.py", "*_test.py",
               "*_test.go", "*_test.rs", "Test*.java", "*/Test*.java", "*Test.java", "*Tests.java", "*TestCase.java"))
              # Cargo's conventional integration tests: any name, but
              # only directly under tests/ (nested files are helpers).
              or (f.endswith(".rs") and Path(f).parent.name == "tests")]
    contents = _show_many(repo, commit, suites)
    for file in suites:
        path = task / "tests/suites" / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents[file])

    if not (task / "tests/expected.json").exists():
        # Test-runner command/env for the verifier, from the target config:
        # an explicit Target.runner / ORL_RUNNER*, else guessed from the suites.
        runner = target.runner_for(suites)
        runner_json = {"command": list(runner.command), "env": dict(runner.env),
                       "driver": runner.driver}
        # Non-default translation/report modes (go/maven/cargo presets);
        # absent means raw suite paths and a {report} file, as before.
        if runner.files != "paths":
            runner_json["files"] = runner.files
        if runner.report != "file":
            runner_json["report"] = runner.report
        (task / "tests/expected.json").write_text(json.dumps({
            "roots": roots, "sources": sources,
            "suites": [{"file": f, "tests": [], "fixed": []} for f in suites],
            "runner": runner_json,
            "probes": [], "structure": []}, indent=2) + "\n")
    if not (task / "task.toml").exists():
        excludes = ", ".join(json.dumps(e) for e in target.artifact_excludes)
        # The root artifact is /submission itself (the whole tree);
        # folder roots collect through /submission/<root>.
        artifacts = "\n".join(
            f'  {{ source = "{"/submission" if r == "." else f"/submission/{r}"}", '
            f'exclude = [{excludes}] }},' for r in roots)
        subject = _git(repo, "log", "-1", "--format=%s", commit).decode(
            errors="replace").strip()
        date = _git(repo, "log", "-1", "--format=%cs", commit).decode(
            errors="replace").strip()
        # Provenance for humans reading the status panel (#101): the
        # original commit's title and date, recorded locally so the
        # panel never needs a network lookup to say where a task
        # came from. Optional metadata; older tasks simply lack it.
        origin = "\n".join(
            f"{key} = {json.dumps(value, ensure_ascii=False)}"
            for key, value in (("commit_subject", subject),
                               ("commit_date", date)) if value)
        (task / "task.toml").write_text(TOML.format(
            name=name, commit=commit, parent=parent,
            artifacts=artifacts, namespace=target.namespace,
            repo_url=target.repo_url,
            pull_request=_pull_request_line(
                subject if pull_request == "derive" else "", pull_request),
            origin=origin))
    return task


def _pull_request_arg(text: str) -> int:
    try:
        number = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a PR number: {text!r}") from None
    if not 0 < number < 2**63:
        raise argparse.ArgumentTypeError(f"PR number out of range: {text!r}")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orl scaffold",
        description="Scaffold a task from a candidate commit: environment Dockerfiles "
                    "pinned to the parent commit, the golden patch, the commit's test "
                    "suites, and task.toml. Target settings come from the ORL_* "
                    "environment (see docs/QUICKSTART.md).")
    parser.add_argument("commit", help="candidate commit in the target clone (any rev)")
    parser.add_argument("--name", required=True,
                        help="task folder name, created under --tasks")
    parser.add_argument("--sources", required=True, action="append", metavar="GLOB",
                        help="glob for the graded source files, e.g. 'httpx/*.py' "
                             "or '*.go' for a root-level package; repeat for "
                             "several globs")
    parser.add_argument("--repo", required=True, type=Path, metavar="CLONE",
                        help="clone of the target repository")
    parser.add_argument("--parent", metavar="REV",
                        help="commit the agent starts from (default: <commit>^)")
    parser.add_argument("--tasks", type=Path, metavar="DIR",
                        help="directory tasks are created in (default: <repo root>/tasks "
                             "in a checkout or with ORL_REPO set, else ./tasks; "
                             "keep that tree private)")
    pull_request = parser.add_mutually_exclusive_group()
    pull_request.add_argument("--pull-request", type=_pull_request_arg, metavar="N",
                              help="PR number to record in task.toml (the mining "
                                   "result; default: derive from a trailing (#N) "
                                   "in the commit subject)")
    pull_request.add_argument("--no-pull-request", action="store_true",
                              help="record no PR in task.toml, even if the subject "
                                   "ends in (#N) — for a candidate mined with a "
                                   "no-capture subject pattern")
    parser.add_argument("--runner", choices=sorted(RUNNERS),
                        help="test-runner preset written into tests/expected.json; wins "
                             "over ORL_RUNNER, while ORL_RUNNER_COMMAND / ORL_RUNNER_ENV "
                             "still override the preset (default: ORL_RUNNER, else "
                             "guessed from the suites)")
    return parser


def _check_existing(task: Path, repo: Path, commit: str, parent: str,
                    sources: list[str],
                    pull_request: int | None | Literal["derive"] = "derive") -> None:
    """Refuse to re-scaffold a different revision/sources over a task.

    create() keeps a hand-finished task.toml/expected.json, so scaffolding
    commit B over commit A's folder would mix B's patch and Dockerfiles
    with A's recorded revision, and likewise for a different --sources
    set at the same revision. Identical reruns stay allowed.
    """
    expected = task / "tests/expected.json"
    if expected.exists():
        try:
            recorded_sources = json.loads(expected.read_text()).get("sources")
        except (OSError, ValueError) as error:
            sys.exit(f"orl scaffold: existing {expected} does not parse: {error}")
        if recorded_sources is not None and sorted(recorded_sources) != sorted(sources):
            sys.exit(f"orl scaffold: {task} already exists with sources "
                     f"{recorded_sources}; refusing to re-scaffold with {sources} "
                     "over it — pick another --name or remove the task")
    toml = task / "task.toml"
    if not toml.exists():
        return
    try:
        metadata = tomllib.loads(toml.read_text()).get("metadata", {})
    except (OSError, tomllib.TOMLDecodeError) as error:
        sys.exit(f"orl scaffold: existing {toml} does not parse: {error}")
    try:
        _check_pull_request(task, pull_request)
    except ValueError as error:
        sys.exit(f"orl scaffold: {error}")
    recorded = (metadata.get("commit"), metadata.get("parent"))
    if not any(recorded):
        return
    resolved = tuple(_git(repo, "rev-parse", f"{commit}^{{commit}}",
                          f"{parent}^{{commit}}").decode().split())
    if any(old and old != new for old, new in zip(recorded, resolved)):
        sys.exit(f"orl scaffold: {task} already exists for commit {recorded[0]} "
                 f"(parent {recorded[1]}); refusing to re-scaffold {resolved[0]} "
                 f"(parent {resolved[1]}) over it — pick another --name or remove the task")


def main(argv: list[str] | None = None) -> Path:
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    # The name becomes a folder under --tasks, a TOML string, and part of
    # downstream bench job names (bench._check_name): one strict shape
    # covers path traversal, TOML injection, and unusable job names.
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.name):
        parser.error(f"--name must match [a-z0-9][a-z0-9-]*, not {args.name!r}")
    # Each glob's folder component (if any) becomes an artifact root and
    # a shell word in the agent Dockerfile; a slash-free glob is a
    # root-package source with artifact root "." (#38). See
    # normalize_sources for the exact shape refused.
    try:
        args.sources = normalize_sources(args.sources)
    except ValueError as error:
        parser.error(str(error))
    if not args.repo.is_dir():
        parser.error(f"--repo {args.repo} is not a directory")
    tasks = args.tasks or _default_tasks()
    parent = args.parent or f"{args.commit}^"
    pull_request = (None if args.no_pull_request
                    else args.pull_request if args.pull_request is not None
                    else "derive")
    try:
        _check_existing(tasks / args.name, args.repo, args.commit, parent, args.sources,
                        pull_request)
        task = create(name=args.name, commit=args.commit, parent=parent,
                      sources=args.sources, repo=args.repo, tasks=tasks,
                      target=Target.from_env(runner_preset=args.runner),
                      pull_request=pull_request)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or b"").decode(errors="replace").strip()
        first = detail.splitlines()[0] if detail else str(error)
        sys.exit(f"orl scaffold: git failed in {args.repo}: {first}")
    except ImportError as error:
        sys.exit(f"orl scaffold: {error}; the wheel bundles the verifier, "
                 "so reinstall orl or run from a checkout")
    except (OSError, ValueError) as error:
        sys.exit(f"orl scaffold: {error}")
    print(f"scaffolded {task}")
    # An empty suites list grades 1 for doing nothing (nothing to run), so
    # say so now rather than at validation time: the commit changed no
    # recognized test file, or expected.json was hand-kept empty.
    try:
        expected = json.loads((task / "tests/expected.json").read_text())
        suites = [expected.get(k) for k in ("suites", "probes", "structure")] \
            if isinstance(expected, dict) else None
    except (OSError, ValueError):
        suites = None
    if suites == [[], [], []]:
        print("orl scaffold: warning: no suites, probes, or structure checks in "
              "tests/expected.json; the verifier would have nothing to run — "
              "add them by hand before validating", file=sys.stderr)
    return task


if __name__ == "__main__":
    main()
