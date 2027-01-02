"""Every number in the README comes from a run saved here."""

import hashlib
import os
import json
import re
import shutil
import statistics
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

# Task repository root. In a source checkout this is the repo root; when the
# pipeline is installed as a package, point ORL_REPO at the task repository.
REPO = Path(os.environ.get("ORL_REPO") or Path(__file__).resolve().parents[2])
EVIDENCE = REPO / "evidence"

SECRET = re.compile(
    rb"sk-ant-[a-z0-9]+-[A-Za-z0-9_-]{20,}"
    rb"|\b(?:pidk|sk)-[A-Za-z0-9._-]{24,}"
    rb"|\beyJ[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"
    rb"|(?i:bearer)\s+[A-Za-z0-9._~+/-]{24,}"
    rb"|(?:API_KEY|TOKEN|SECRET)[\"']?\s*[=:]\s*[\"']?[A-Za-z0-9_-]{24,}"
)


class SecretFound(Exception):
    pass


@dataclass(frozen=True)
class Run:
    task: str
    phase: str
    attempt: int
    agent: str
    model: str | None
    agent_version: str
    harbor_version: str
    task_digest: str
    command: list[str]
    started_at: str
    finished_at: str
    reward: float | None
    failure: str | None
    cost_usd: float | None
    # Validation only: fingerprint of the solution/ a variant ran with, so a
    # proven check is only reused for the same variant content. None in
    # evidence recorded before incremental validation (#75) and in
    # calibration runs, where the solution is the agent's own.
    variant_digest: str | None = None
    # Phase timestamps (#82), ISO 8601 UTC, keyed by phase boundary:
    # environment_setup/agent_setup/agent_execution/verifier
    # _started_at/_finished_at from Harbor's result.json, plus the
    # verifier's own grade_started_at, submission_taken_at,
    # suites_ready_at, first_runner_started_at and grade_finished_at
    # markers. Only boundaries that were actually observed are present.
    # None in evidence recorded before phase timing existed; old
    # run.json files load unchanged. Work moved earlier (a pre-started
    # verifier, say) would still land between these boundaries, so the
    # segments gap_breakdown derives cannot silently exclude it.
    timing: dict[str, str] | None = None
    # Token spend recorded by Harbor per attempt (#128): input
    # includes the cached part (cache_tokens is the share of input
    # served from cache), output is generated tokens. Total spend
    # is input + output; uncached is (input - cache) + output.
    # None in evidence recorded before token capture; the sibling
    # output/result.json still carries the counts for those runs.
    input_tokens: int | None = None
    cache_tokens: int | None = None
    output_tokens: int | None = None


# The segments of a trial, as (start boundary, end boundary) pairs into
# Run.timing. agent_to_first_runner is the agent→verifier gap #82
# prices: from the agent finishing to the first test-runner process,
# which is where neither agent nor tests are running. Its parts say
# who owns the time: Harbor collecting artifacts and stopping the
# agent environment, Harbor starting the separate verifier environment
# (compose build check, container start, submission upload), and the
# verifier's own setup before it spawns the runner.
SEGMENTS = {
    "environment_setup": ("environment_setup_started_at", "environment_setup_finished_at"),
    "agent_setup": ("agent_setup_started_at", "agent_setup_finished_at"),
    "agent_execution": ("agent_execution_started_at", "agent_execution_finished_at"),
    "collect_and_stop": ("agent_execution_finished_at", "verifier_started_at"),
    "verifier_env_start": ("verifier_started_at", "grade_started_at"),
    "grade_setup": ("grade_started_at", "first_runner_started_at"),
    "agent_to_first_runner": ("agent_execution_finished_at", "first_runner_started_at"),
    "verifier": ("verifier_started_at", "verifier_finished_at"),
}


def _instant(value: str | None) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def gap_breakdown(timing: dict[str, str] | None) -> dict[str, float]:
    """Segment seconds for one trial's phase timestamps.

    A segment appears only when both boundaries were recorded and the
    end is not before the start (a negative span is clock trouble, not
    a measurement). Missing boundaries stay missing: evidence from
    before #82 yields {}, never an invented split.
    """
    timing = timing or {}
    breakdown = {}
    for segment, (start, end) in SEGMENTS.items():
        first, last = _instant(timing.get(start)), _instant(timing.get(end))
        if first is not None and last is not None and last >= first:
            breakdown[segment] = (last - first).total_seconds()
    return breakdown


def gap_medians(runs: list["Run"]) -> dict[str, float]:
    """Median seconds per segment over the runs that recorded it.

    The #82 bench criterion reads off this: the median
    agent_to_first_runner over a handful of trials on the reference
    bench, before and after a change, with collect_and_stop /
    verifier_env_start / grade_setup saying which part moved.
    """
    seen: dict[str, list[float]] = {}
    for run in runs:
        for segment, seconds in gap_breakdown(run.timing).items():
            seen.setdefault(segment, []).append(seconds)
    return {segment: statistics.median(values) for segment, values in seen.items()}


@dataclass(frozen=True)
class CalibrationStop:
    """Why an adaptive calibration round stopped spending attempts on a task.

    One record per task digest and agent pair, written next to the runs
    it summarises (``evidence/<task>/<phase>/adaptive-stop-<digest>-<pair>.json``)
    so a resumed round does not re-run a stopped task and reports can
    disclose the attempts actually scored and skipped. ``reason`` is one
    of ``decided-in-band``, ``too-easy-threshold``,
    ``hard-candidate-threshold`` or ``full-attempts``
    (docs/METHODOLOGY.md, "Calibration guards"). A changed task digest
    or a different agent pair is a different record: counts restart
    cleanly, and one pair's stop never stands in for another's.
    ``same_wall_verdict`` is the human Same-Wall Check outcome for a
    hard candidate, recorded in the record once the check concludes
    (``out-of-band-hard``, ``misleading-quarantined``,
    ``broken-quarantined`` or ``unresolved``); None while pending.
    """

    task: str
    phase: str
    task_digest: str
    reason: str
    classification: str
    split: bool
    per_agent: dict[str, dict[str, int]]  # pair key -> {"passed": n, "scored": n}
    scored_attempts: int
    planned_attempts: int
    skipped_attempts: int
    recorded_at: str
    same_wall_verdict: str | None = None


def task_digest(task_dir: Path) -> str:
    """Fingerprint of what the agent receives and what grades it.

    A result only counts for the task it was measured on. The solution, the cheats and
    the notes change neither side, so editing them keeps old results valid. The same goes
    for the difficulty, which is written down after the measurement.
    """
    files = [task_dir / "instruction.md", task_dir / "task.toml"]
    for folder in ("environment", "tests"):
        files += sorted(p for p in (task_dir / folder).rglob("*") if p.is_file())
    digest = hashlib.sha256()
    for path in files:
        data = path.read_bytes()
        if path.name == "task.toml":
            data = re.sub(rb'^difficulty = ".*"$', b'difficulty = "uncalibrated"', data, flags=re.M)
        content = hashlib.sha256(data).hexdigest()
        # Mode too: an executable bit flipped on a test or setup script is
        # a different task, and cached proofs must not survive it (#75).
        mode = oct(path.lstat().st_mode & 0o777)
        digest.update(f"{path.relative_to(task_dir).as_posix()}\0{mode}\0{content}\n".encode())
    return digest.hexdigest()


def folder_entries(folder: Path | None) -> dict[str, tuple[str, str]]:
    """{relative path: (mode, content hash)} for a folder's files.

    Directory symlinks are followed — copytree follows them when a
    variant is built, so the digest must see the bytes behind the link,
    not just the link — with a visited set so a link cycle terminates.
    File symlinks digest by the bytes behind the link, because
    copytree copies those bytes into a variant; digesting only the
    target path would keep a changed linked solution cached. A
    dangling link digests by its target path.
    """
    entries: dict[str, tuple[str, str]] = {}
    if folder is None or not folder.exists():
        return entries
    seen: set[Path] = set()
    stack = [folder]
    while stack:
        current = stack.pop()
        real = current.resolve()
        if real in seen:
            continue
        seen.add(real)
        for path in sorted(current.iterdir()):
            rel = path.relative_to(folder).as_posix()
            if path.is_dir() and not path.is_symlink():
                stack.append(path)
            elif path.is_symlink() and path.is_dir():
                # Contents land under the link's path in a copy; walk the
                # target with that prefix by re-rooting through the link.
                stack.append(path)
            elif path.is_symlink() or path.is_file():
                try:
                    data = path.read_bytes()
                except OSError:
                    data = os.readlink(path).encode()
                entries[rel] = (oct(path.lstat().st_mode & 0o777),
                                hashlib.sha256(data).hexdigest())
    return entries


def folder_digest(folder: Path | None) -> str:
    """Fingerprint of a folder's files (relative path, mode, content).

    None (the nop variant, which replaces nothing) digests as the empty
    folder. This is what makes a cached validation check mean "this exact
    alternative/attack/oracle solution was already proven", since the task
    digest deliberately excludes solution/ and cheats/.
    """
    digest = hashlib.sha256()
    for rel, (mode, content) in sorted(folder_entries(folder).items()):
        digest.update(f"{rel}\0{mode}\0{content}\n".encode())
    return digest.hexdigest()


def find_secrets(root: Path) -> list[Path]:
    return [p for p in sorted(root.rglob("*")) if p.is_file() and SECRET.search(p.read_bytes())]


def save(run: Run, output: Path, root: Path = EVIDENCE) -> Path:
    """Copies `output` next to the run's record. Never replaces an earlier run."""
    leaks = find_secrets(output)
    if leaks:
        raise SecretFound(f"not saved, these files look like they hold a secret: {leaks}")
    stamp = re.sub(r"[-:]", "", run.started_at[:19]) + "Z"
    folder = root / run.task / run.phase / f"{stamp}-{run.attempt}"
    if folder.exists():
        # Two pairs' same-numbered attempts can start within the same
        # second (interleaved adaptive rounds make this likelier): the
        # second pair's run gets a pair-suffixed folder instead of
        # colliding. The suffix carries the model when the harness is
        # the same (two pairs run Pi). The same pair again is a
        # duplicate and still refused below, never replaced.
        try:
            recorded = json.loads((folder / "run.json").read_text(encoding="utf-8"))
            other = (recorded.get("agent"), recorded.get("model"))
        except (OSError, ValueError):
            other = None
        if other is not None and other != (run.agent, run.model):
            suffix = f"{run.agent}-{(run.model or '').split('/')[-1]}"
            folder = root / run.task / run.phase / f"{stamp}-{run.attempt}-{suffix}"
            counter = 2
            while folder.exists():
                # A third pair in the same second: keep going until an
                # unused folder, unless it is this pair again (a
                # duplicate, refused by mkdir below).
                try:
                    recorded = json.loads((folder / "run.json").read_text(encoding="utf-8"))
                    other = (recorded.get("agent"), recorded.get("model"))
                except (OSError, ValueError):
                    other = None
                if other == (run.agent, run.model):
                    break
                folder = root / run.task / run.phase / \
                    f"{stamp}-{run.attempt}-{suffix}-{counter}"
                counter += 1
    folder.mkdir(parents=True)
    shutil.copytree(output, folder / "output")
    (folder / "run.json").write_text(json.dumps(asdict(run), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return folder


def _with_tokens(run: Run, folder: Path) -> Run:
    """Fill token counts from the sibling Harbor result for runs
    recorded before token capture (#128). The record itself is
    never rewritten; a missing or unreadable result leaves the
    counts absent, to be labeled not recorded, never estimated."""
    if run.input_tokens is not None or run.output_tokens is not None:
        return run
    try:
        result = json.loads(
            (folder / "output/result.json").read_text(encoding="utf-8"))
        agent_result = result.get("agent_result") or {}
    except (OSError, ValueError, AttributeError):
        return run
    if agent_result.get("n_input_tokens") is None \
            and agent_result.get("n_output_tokens") is None:
        return run
    from dataclasses import replace
    return replace(
        run,
        input_tokens=agent_result.get("n_input_tokens"),
        cache_tokens=agent_result.get("n_cache_tokens"),
        output_tokens=agent_result.get("n_output_tokens"))


def load_all(root: Path = EVIDENCE) -> list[Run]:
    return [_with_tokens(Run(**json.loads(p.read_text(encoding="utf-8"))),
                         p.parent)
            for p in sorted(root.glob("*/*/*/run.json"))]


STOP_REASONS = frozenset({"decided-in-band", "too-easy-threshold",
                          "hard-candidate-threshold", "full-attempts"})
STOP_CLASSIFICATIONS = frozenset({"in-band", "too-easy-for-this-pair",
                                  "out-of-band-hard-candidate",
                                  "too-easy-for-this-pair-full",
                                  "out-of-band-hard-candidate-full"})
SAME_WALL_VERDICTS = frozenset({"out-of-band-hard", "misleading-quarantined",
                                "broken-quarantined", "unresolved"})


def _pair_tag(per_agent: dict) -> str:
    """Short tag naming the agent pair a stop record belongs to."""
    return hashlib.sha256(",".join(sorted(per_agent)).encode()).hexdigest()[:12]


def save_stop(stop: CalibrationStop, root: Path = EVIDENCE) -> CalibrationStop:
    """Record a calibration stop; the first record for a digest+pair stands.

    A classification already decided is never rewritten by a later round,
    so an existing record for the same task/phase/digest is returned
    unchanged instead of replaced. The write is atomic (link a complete
    temp file into place), so a round cut mid-write cannot leave a
    half-written record that breaks the next resume.
    """
    folder = root / stop.task / stop.phase
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"adaptive-stop-{stop.task_digest}-{_pair_tag(stop.per_agent)}.json"
    if path.exists():
        return _load_stop(path)
    data = (json.dumps(asdict(stop), indent=2) + "\n").encode()
    if SECRET.search(data):
        raise SecretFound(f"not saved, the stop record looks like it holds a secret: {path}")
    handle, temp = tempfile.mkstemp(dir=folder, prefix=".adaptive-stop-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        try:
            os.link(temp, path)
        except FileExistsError:  # another round recorded it first; theirs stands
            return _load_stop(path)
    finally:
        Path(temp).unlink(missing_ok=True)
    return stop


def _load_stop(path: Path) -> CalibrationStop:
    stop = CalibrationStop(**json.loads(path.read_text(encoding="utf-8")))
    # The path is part of the record: a file copied under another task,
    # phase or digest must not silently stop that task instead.
    if (stop.task, stop.phase) != (path.parent.parent.name, path.parent.name) \
            or path.name != f"adaptive-stop-{stop.task_digest}-{_pair_tag(stop.per_agent)}.json":
        raise ValueError(f"{path}: stop record does not match its path "
                         f"({stop.task}/{stop.phase}/{stop.task_digest})")
    # The reason/classification/verdict are interpolated into generated
    # reports: only the documented labels may travel that path.
    if stop.reason not in STOP_REASONS or stop.classification not in STOP_CLASSIFICATIONS \
            or stop.same_wall_verdict not in SAME_WALL_VERDICTS | {None}:
        raise ValueError(f"{path}: undocumented stop label "
                         f"({stop.reason!r}, {stop.classification!r}, "
                         f"{stop.same_wall_verdict!r})")
    return stop


def load_stops(root: Path = EVIDENCE) -> list[CalibrationStop]:
    return [_load_stop(p) for p in sorted(root.glob("*/*/adaptive-stop-*.json"))]
