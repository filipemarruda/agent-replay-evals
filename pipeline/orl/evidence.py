"""Every number in the README comes from a run saved here."""

import hashlib
import os
import json
import re
import shutil
from dataclasses import asdict, dataclass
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
    folder.mkdir(parents=True)
    shutil.copytree(output, folder / "output")
    (folder / "run.json").write_text(json.dumps(asdict(run), indent=2) + "\n")
    return folder


def load_all(root: Path = EVIDENCE) -> list[Run]:
    return [Run(**json.loads(p.read_text())) for p in sorted(root.glob("*/*/*/run.json"))]
