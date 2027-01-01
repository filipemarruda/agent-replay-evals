"""Runs jobs on the shared Docker bench, detached from the SSH session."""

import hashlib
import io
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

@contextmanager
def local_lock(name: str):
    """Serializes one orchestration step across local processes.

    Validation variants, the push marker, and calibration's attempt
    counting are all shared local state: two processes working the
    same task at once would copy over each other's variant folders,
    interleave rsync with the marker write, or both spend past the
    attempt/cost limits on stale snapshots. An flock in the temp
    directory (never mirrored, never in evidence) makes the second
    process wait its turn instead. It does not coordinate across
    machines — the bench flock in START is that layer.
    """
    path = Path(tempfile.gettempdir()) / f"orl-{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}.lock"
    with path.open("a+") as handle:
        # Imported here, not at module top: fcntl is Unix-only, and
        # importing bench (via validate/report) must not break the
        # CLI on Windows, where msvcrt provides the same exclusion.
        try:
            import fcntl
        except ImportError:  # Windows
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


HOST = os.environ.get("ORL_BENCH", "bench@bench.example.com")  # set ORL_BENCH=user@your-docker-host
PROJECT = "/srv/projects/agent-replay-evals"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15"]
CONNECTION_LOST = 255
MAX_LOST_CONNECTIONS = 60

# $1 job, $2 flock mode, then the command. The secrets arrive on stdin and live in
# tmpfs until the job reads them, so they are in no argument list and on no disk.
START = f"""
set -Eeu
umask 077
export XDG_RUNTIME_DIR=/run/user/$(id -u)
job=$1; mode=$2; shift 2
mkdir -p {PROJECT}/jobs
mkdir {PROJECT}/jobs/$job
trap 'rm -rf "$XDG_RUNTIME_DIR/$job.env" {PROJECT}/jobs/$job' ERR
cat > $XDG_RUNTIME_DIR/$job.env
systemd-run --user --quiet --collect --expand-environment=no --unit=$job --working-directory={PROJECT} \\
  bash -c '
    env=$XDG_RUNTIME_DIR/$1.env; out=jobs/$1; mode=$2; shift 2
    set -a; . "$env"; set +a; rm -f "$env"
    flock $mode /srv/bench.lock "$@" > $out/output.log 2>&1
    echo $? > $out/exit.tmp; mv $out/exit.tmp $out/exit
  ' job $job $mode "$@"
"""

STATE = f"""
export XDG_RUNTIME_DIR=/run/user/$(id -u)
done={PROJECT}/jobs/$1/exit
if systemctl --user --quiet is-active $1; then echo running
elif [ -s $done ]; then echo "exit $(cat $done)"
else echo gone; fi
"""


class BenchError(Exception):
    pass


def _ssh(script: str, args: list[str], stdin: str = "") -> subprocess.CompletedProcess:
    remote = shlex.join(["bash", "-c", script, "bench", *args])
    # Bytes on the wire, decoded explicitly: the bench speaks UTF-8,
    # and locale decoding (cp1252 on a default Windows orchestrator)
    # corrupts or crashes on non-ASCII output. Text-mode stdin would
    # also translate the secret payload's newlines to CRLF on
    # Windows, and the bench would source values with trailing
    # carriage returns (#118).
    done = subprocess.run([*SSH, HOST, remote], input=stdin.encode("utf-8"),
                          capture_output=True)
    return subprocess.CompletedProcess(
        done.args, done.returncode,
        done.stdout.decode("utf-8", errors="replace"),
        done.stderr.decode("utf-8", errors="replace"))


def _check_name(job: str) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", job):
        raise ValueError(f"bad job name: {job!r}")


# What the mirror leaves out: the bench's own job folders, evidence (which
# only ever flows back), authoring notes, and local caches. The digest below
# covers exactly what rsync would send, so "unchanged" means the bench
# already holds these bytes.
SKIP_ROOT = ("jobs", "evidence", ".git", ".venv", ".superpowers")
SKIP_ANY = ("__pycache__", ".pytest_cache")
PUSH_MARKER = ".orl-push-digest"


def _mirrored(repo: Path):
    """(relative path, file) for everything push() would mirror, sorted."""
    for path in sorted(repo.rglob("*")):
        rel = path.relative_to(repo)
        if rel.parts[0] in SKIP_ROOT or any(part in SKIP_ANY for part in rel.parts):
            continue
        if len(rel.parts) == 3 and rel.parts[0] == "tasks" and rel.name == "AUTHORING.md":
            continue
        if path.is_symlink() or path.is_file() or path.is_dir():
            # Directories too: an added empty folder or a mode change is
            # mirrored state, and skipping it would leave the bench stale.
            yield rel.as_posix(), path


def _mode(rel: str, path: Path, normalize_sh: bool = False) -> int:
    """The mode one transport installs for an entry.

    Shell scripts are executable by convention in this pipeline
    (solve.sh, test.sh, cheats), but a Windows checkout records no
    executable bit, so the tar transport normalises *.sh to +x or
    it would install them non-executable. The rsync transport
    installs actual modes, so its digest keeps them: normalising
    there would hide a later chmod +x from the skip check (#118).
    """
    mode = path.lstat().st_mode & 0o777
    return mode | 0o111 if normalize_sh and rel.endswith(".sh") else mode


def _digest_entry(digest, rel: str, kind: str, mode: int, data: bytes) -> None:
    # Kind too: an empty file and an empty directory with the same
    # mode must not fingerprint alike, or replacing one with the
    # other would skip the push that mirrors the change.
    content = hashlib.sha256(data).hexdigest()
    digest.update(f"{rel}\0{kind}\0{oct(mode)}\0{content}\n".encode())


def repo_digest(repo: Path, normalize_sh: bool = False) -> str:
    """Content fingerprint of the mirrored tree (path, mode, bytes).

    With normalize_sh, the fingerprint of the tree as the tar
    transport installs it (scripts +x); without, actual modes, as
    rsync installs them. A marker left by either transport must
    match one of the two for the tree to count as unchanged.
    """
    digest = hashlib.sha256()
    for rel, path in _mirrored(repo):
        # A symlink mirrors as a symlink (rsync -a), so its target is the
        # content that matters, not the bytes behind it.
        kind = "link" if path.is_symlink() else "dir" if path.is_dir() else "file"
        data = (os.readlink(path).encode() if path.is_symlink()
                else b"" if path.is_dir() else path.read_bytes())
        _digest_entry(digest, rel, kind, _mode(rel, path, normalize_sh), data)
    return digest.hexdigest()


def _push(repo: Path) -> bool:
    """Mirrors the repository, leaving the bench's own job folders alone.

    Skips the rsync when the bench already holds this exact tree: the last
    push left its digest in a marker file on the bench, and one SSH read
    checks it. That keeps calibrate's push-before-every-attempt (a task may
    be edited mid-round, and the digest must be of what the bench runs)
    without re-scanning and re-sending an unchanged repository each time.
    A wiped or foreign bench has no matching marker and gets a full push.
    Returns True when it actually pushed.
    """
    digest = repo_digest(repo)
    marker = _ssh(f"cat {PROJECT}/{PUSH_MARKER} 2>/dev/null || true", [])
    if marker.returncode == 0 and marker.stdout.strip() in (
            digest, repo_digest(repo, normalize_sh=True)):
        return False
    skip = [f"--exclude={name}" for name in ("/jobs", "/evidence", "/tasks/*/AUTHORING.md", ".git", ".venv",
                                              ".superpowers", "__pycache__", ".pytest_cache", f"/{PUSH_MARKER}")]
    if shutil.which("rsync"):
        subprocess.run(["rsync", "-az", "--delete", *skip, "-e", shlex.join(SSH), f"{repo}/", f"{HOST}:{PROJECT}/"], check=True)
    else:
        # The marker must name the snapshot actually sent, which the
        # tar transport digests as it builds it.
        digest = _push_tar(repo, skip)
    written = _ssh(f"mkdir -p {PROJECT} && cat > {PROJECT}/{PUSH_MARKER}", [], digest + "\n")
    if written.returncode:
        raise BenchError(f"pushed, but could not record the push digest: {written.stderr.strip()}")
    return True


def _push_tar(repo: Path, skip: list[str]) -> str:
    """push() without a local rsync (stock Windows has none, #118).

    Builds a tarball of exactly the mirrored tree — the set
    repo_digest covers — in a temp file (streamed to the bench, not
    buffered in memory), digesting each entry from the same bytes
    that go into the tarball, so the returned digest names the
    snapshot sent even if the live tree is edited mid-push. The
    bench extracts into a fresh staging folder under jobs/
    (excluded from the mirror, so staging can neither be deleted by
    nor leak into the mirror) and mirrors it into place with its
    own rsync --delete and the same exclusions, so stale files
    still disappear. The caller writes the digest marker only after
    this returns.
    """
    digest = hashlib.sha256()
    with tempfile.TemporaryFile() as snapshot:
        with tarfile.open(fileobj=snapshot, mode="w:gz") as tar:
            for rel, path in _mirrored(repo):
                kind = "link" if path.is_symlink() else "dir" if path.is_dir() else "file"
                data = (os.readlink(path).encode() if path.is_symlink()
                        else b"" if path.is_dir() else path.read_bytes())
                _digest_entry(digest, rel, kind, _mode(rel, path, normalize_sh=True), data)
                info = tar.gettarinfo(path, arcname=rel)
                info.mode = _mode(rel, path, normalize_sh=True)
                if kind == "file":
                    # Size from the captured bytes, not the live file:
                    # an edit between read and addfile must not
                    # truncate or pad the snapshot the digest names.
                    info.size = len(data)
                tar.addfile(info, io.BytesIO(data) if kind == "file" else None)
        snapshot.seek(0)
        script = f"""
set -eu
stage=$(mktemp -d {PROJECT}/jobs/.orl-push-staging-XXXXXX)
trap 'rm -rf "$stage"' EXIT
tar xzf - -C "$stage"
rsync -a --delete {shlex.join(skip)} "$stage"/ {PROJECT}/
"""
        remote = shlex.join(["bash", "-c", script, "bench"])
        with tempfile.TemporaryFile() as errors:
            proc = subprocess.Popen([*SSH, HOST, remote], stdin=subprocess.PIPE,
                                    stdout=subprocess.DEVNULL, stderr=errors)
            try:
                shutil.copyfileobj(snapshot, proc.stdin)
                proc.stdin.close()
            except BrokenPipeError:
                pass  # the bench side failed; its stderr says why
            if proc.wait():
                errors.seek(0)
                raise BenchError(f"push failed: {errors.read().decode(errors='replace').strip()}")
    return digest.hexdigest()

def push(repo: Path) -> bool:
    """_push under the local lock: rsync and marker must not interleave."""
    with local_lock(f"push-{repo.resolve()}"):
        return _push(repo)


def start(job: str, argv: list[str], secrets: dict[str, str], measure: bool = False) -> None:
    """`measure` takes the bench alone; other jobs share it with each other."""
    _check_name(job)
    env = "".join(f"{name}={shlex.quote(value)}\n" for name, value in secrets.items())
    done = _ssh(START, [job, "-x" if measure else "-s", *argv], env)
    if done.returncode:
        raise BenchError(f"{job} did not start (exit {done.returncode}): {done.stderr.strip()}")


def wait(job: str, every: float = 4) -> int:
    """Exit code of the job. A lost connection does not stop it, so keep asking.

    Polls adaptively: fast at first (short jobs like lint finish in
    seconds and should not wait out a full interval), backing off to
    `every` seconds for minute-scale jobs so SSH is not hammered.
    The cap is 4 s, not 10 (#82): the poll interval is dead time
    between a trial finishing and the next one starting — half the
    cap on average, paid per attempt — and one SSH state check per
    job per 4 s is not a load the bench notices.
    """
    _check_name(job)
    lost = 0
    interval = min(2.0, every)
    while True:
        done = _ssh(STATE, [job])
        if done.returncode == CONNECTION_LOST and lost < MAX_LOST_CONNECTIONS:
            lost += 1
        elif done.returncode:
            raise BenchError(f"cannot read the state of {job}: {done.stderr.strip()}")
        elif done.stdout.startswith("exit "):
            return int(done.stdout.split()[1])
        elif done.stdout.strip() != "running":
            raise BenchError(f"{job} ended without an exit code")
        else:
            lost = 0
        time.sleep(interval)
        interval = min(every, interval * 2)


def jobs(prefix: str) -> list[str]:
    """Names of the jobs still on the bench, oldest first when the names end in a time."""
    done = _ssh(f"ls -1 {PROJECT}/jobs", [])
    if done.returncode:
        raise BenchError(f"cannot list the jobs: {done.stderr.strip()}")
    return sorted(job for job in done.stdout.split() if job.startswith(prefix))


def fetch(job: str, dest: Path) -> None:
    """Leaves out the agent's whole source tree: the verifier keeps its diff."""
    _check_name(job)
    dest.mkdir(parents=True, exist_ok=True)
    if shutil.which("rsync"):
        subprocess.run(["rsync", "-az", "--exclude=/harbor/*/artifacts/submission", "-e", shlex.join(SSH), f"{HOST}:{PROJECT}/jobs/{job}/", f"{dest}/"], check=True)
        return
    # No local rsync (stock Windows, #118): the bench streams a
    # tarball with the same submission exclusion. Job contents are
    # agent-written, so extraction uses tarfile's data filter, which
    # refuses absolute or traversing members instead of writing them.
    # Both spellings of the exclusion: GNU tar matches the bare
    # pattern against ./-prefixed members, other tars may not.
    remote = (f"tar czf - --exclude='harbor/*/artifacts/submission' "
              f"--exclude='./harbor/*/artifacts/submission' -C {PROJECT}/jobs/{job} .")
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen([*SSH, HOST, remote], stdout=subprocess.PIPE,
                                stderr=errors)
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|gz") as tar:
                tar.extractall(dest, filter="data")
        except tarfile.TarError as error:
            proc.kill()
            proc.wait()
            errors.seek(0)
            detail = errors.read().decode(errors="replace").strip()
            raise BenchError(f"fetch {job} failed: {error}"
                             + (f" ({detail})" if detail else "")) from error
        if proc.wait():
            errors.seek(0)
            raise BenchError(f"fetch {job} failed: {errors.read().decode(errors='replace').strip()}")


def discard(job: str) -> None:
    _check_name(job)
    done = _ssh(f"rm -rf {PROJECT}/jobs/$1", [job])
    if done.returncode:
        raise BenchError(f"cannot remove {job}: {done.stderr.strip()}")
