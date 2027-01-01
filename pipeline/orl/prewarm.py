"""Builds every image of a round before the first attempt, off the attempts' clock.

A cold environment/verifier build is minutes per task (#83), and since
#78/#79 the verifier build also runs the transform-cache warmup baked
into the image. Paid lazily, that setup lands inside the first attempt
of each task and distorts its timing; paid here, up front, it is
reported as setup and a broken image fails the round before any agent
attempt or quota is spent — a cheap pre-flight for the whole round.

How it stays honest about staleness: each image is built from the
task's current ``environment/`` or ``tests/`` folder and tagged by a
digest of that folder, so a changed folder is a different tag and
rebuilds (and rewarms), while an unchanged folder finds its tag
already on the bench and is a no-op check. Prewarm never decides what
an attempt runs, though: Harbor still builds/tags from the current
folders itself (``--no-force-build``, #75), reusing the layer cache
these builds warmed — including the baked, read-only transform cache.
If Harbor's own build invocation ever misses that layer cache, the
attempt is slower, never stale. No cache volume is shared or writable;
warmth stays baked into images exactly as #79 designed.

Builds run as shared-lock bench jobs (like validation checks), so they
can share the bench with each other but never with a measured
calibration attempt, which holds the lock exclusively. Parallelism is
bounded and sized by the same CPU/RAM rule as validation ``--parallel``
(parallel x 5 GB inside bench memory, parallel x 4 near the core
count), with one extra caution: a ``docker build`` is not capped by
the task's container limits, so watch the bench load and lower it if
builds saturate the machine.
"""

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
import time
import tomllib
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from orl import bench, evidence

# Two builds at a time, like validation's default: past bench memory/CPU
# the builds only slow each other down. Override per bench, see docstring.
PARALLEL = 2
# The scaffolded build timeout (task.toml); a task's own value wins.
DEFAULT_BUILD_TIMEOUT = 1800
# (report label, task folder, task.toml section holding build_timeout_sec)
KINDS = (("environment", "environment", ("environment",)),
         ("verifier", "tests", ("verifier", "environment")))

# $1 tag, $2 Dockerfile, $3 build context, $4 build timeout seconds.
# The marker line is how the report tells a real build from a no-op:
# the tag is the folder digest, so an existing tag is this exact
# content already built (and, for the verifier, already warmed).
SCRIPT = """
set -eu
tag=$1; dockerfile=$2; context=$3; limit=$4
if docker image inspect "$tag" >/dev/null 2>&1; then
  echo "orl-prewarm cached $tag"
  exit 0
fi
timeout "$limit" docker build --tag "$tag" --file "$dockerfile" "$context"
echo "orl-prewarm built $tag"
"""


class PrewarmError(Exception):
    """An image could not be built or proven warm. No attempt may start."""


@dataclass(frozen=True)
class Image:
    tasks: tuple[str, ...]  # tasks sharing this exact folder content
    kind: str  # "environment" or "verifier"
    folder: str  # folder under the task: "environment" or "tests"
    digest: str
    tag: str
    timeout: int

    @property
    def context(self) -> str:
        """Build context on the bench, relative to the mirrored repo root.

        The first sharing task names the path; every sharing task's
        folder is byte-identical by construction (same digest), so any
        of them builds the same image.
        """
        return f"tasks/{self.tasks[0]}/{self.folder}"


@dataclass(frozen=True)
class Result:
    image: Image
    status: str  # "built" or "cached"
    seconds: float


@dataclass(frozen=True)
class Report:
    results: tuple[Result, ...]
    wall_seconds: float

    def __str__(self) -> str:
        built = [r for r in self.results if r.status == "built"]
        lines = [f"prewarm setup (not attempt time): {len(self.results)} image(s), "
                 f"{len(built)} built, {len(self.results) - len(built)} cached, "
                 f"{sum(r.seconds for r in built):.0f}s build/warmup, "
                 f"{self.wall_seconds:.0f}s wall"]
        for result in self.results:
            image = result.image
            lines.append(f"  {result.status:6} {','.join(image.tasks):28} {image.kind:11} "
                         f"sha256:{image.digest[:12]} {result.seconds:.0f}s")
        return "\n".join(lines)


def _setting(flag: int | None) -> int:
    """A CLI flag wins, then ORL_PREWARM_PARALLEL, then the default."""
    if flag is not None:
        value = flag
    else:
        raw = os.environ.get("ORL_PREWARM_PARALLEL") or str(PARALLEL)
        try:
            value = int(raw)
        except ValueError:
            raise ValueError(f"ORL_PREWARM_PARALLEL must be an integer, not {raw!r}") from None
    if value < 1:
        raise ValueError(f"prewarm parallelism must be at least 1, not {value}")
    return value


def _folder_digest(folder: Path) -> str:
    """Digest of everything a build could copy: files (mode + content) and dirs.

    ``evidence.folder_digest`` hashes files only; an added empty
    directory changes what ``COPY . /tests`` puts in the image, so it
    must change the tag too, or prewarm would call a changed folder
    cached. Files still come from ``folder_entries``, so symlinks
    digest by the bytes behind them, as a copy would deliver.
    """
    digest = hashlib.sha256()
    for rel, (mode, content) in sorted(evidence.folder_entries(folder).items()):
        digest.update(f"file\0{rel}\0{mode}\0{content}\n".encode())
    # Directories and symlinks are build-context state too: a copied
    # directory's mode, or a link retargeted to identical bytes, changes
    # what the build sees and must move the tag.
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder).as_posix()
        if path.is_symlink():
            digest.update(f"link\0{rel}\0{os.readlink(path)}\n".encode())
        elif path.is_dir():
            digest.update(f"dir\0{rel}\0{oct(path.lstat().st_mode & 0o777)}\n".encode())
    return digest.hexdigest()


def _build_timeout(task: Path, section: tuple[str, ...]) -> int:
    try:
        config = tomllib.loads((task / "task.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PrewarmError(f"{task.name}: cannot read task.toml: {error}") from error
    node = config
    for key in section:
        node = node.get(key, {}) if isinstance(node, dict) else {}
    value = node.get("build_timeout_sec", DEFAULT_BUILD_TIMEOUT) if isinstance(node, dict) else None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise PrewarmError(f"{task.name}: build_timeout_sec in [{'.'.join(section)}] "
                           f"must be a positive integer, not {value!r}")
    return value


def plan(tasks: list[Path]) -> list[Image]:
    """The distinct images a round needs, in first-needed order.

    Tasks are deduplicated by name, and images by content: two tasks
    whose ``environment/`` (or ``tests/``) folders are byte-identical
    share one tag and one build. A missing Dockerfile fails here,
    before the bench is contacted at all.
    """
    unique = list(dict.fromkeys(tasks))  # same task named twice is one task
    names = [task.name for task in unique]
    if len(set(names)) != len(names):
        # Bench paths are tasks/<name>/..., so two roots with one name
        # would build the same mirrored folder under two digests.
        raise PrewarmError(f"duplicate task name(s): "
                           f"{sorted({n for n in names if names.count(n) > 1})}")
    missing = [f"{task.name}/{folder}/Dockerfile" for task in unique
               for _kind, folder, _section in KINDS
               if not (task / folder / "Dockerfile").is_file()]
    if missing:
        raise PrewarmError(f"no Dockerfile to prewarm: {', '.join(missing)}")
    images: dict[str, Image] = {}
    for task in unique:
        for kind, folder, section in KINDS:
            digest = _folder_digest(task / folder)
            tag = f"orl-prewarm/{kind}:{digest}"
            timeout = _build_timeout(task, section)
            if tag in images:
                shared = images[tag]
                # The strictest timeout wins: a shared build must fit
                # every sharing task's own build budget.
                images[tag] = Image((*shared.tasks, task.name), kind, folder, digest, tag,
                                    min(shared.timeout, timeout))
            else:
                images[tag] = Image((task.name,), kind, folder, digest, tag, timeout)
    return list(images.values())


def command(image: Image) -> list[str]:
    return ["bash", "-c", SCRIPT, "orl-prewarm", image.tag,
            f"{image.context}/Dockerfile", image.context, str(image.timeout)]


def _build(image: Image, stamp: str) -> Result:
    job = f"prewarm-{image.kind}-{image.digest[:12]}-{stamp}"
    started = time.monotonic()
    bench.start(job, command(image), {})
    code = bench.wait(job)
    with tempfile.TemporaryDirectory() as temp:
        # Discard only once the log is collected: if the connection
        # drops during fetch, the job folder on the bench holds the
        # only complete build log, and deleting it would force a
        # rebuild just to see why the first one failed.
        bench.fetch(job, Path(temp))
        log = Path(temp, "output.log").read_text(encoding="utf-8", errors="replace")
    bench.discard(job)
    seconds = time.monotonic() - started
    marker = next((line.split()[1] for line in log.splitlines()
                   if line.startswith("orl-prewarm ") and line.endswith(image.tag)), None)
    if code != 0 or marker not in ("built", "cached"):
        tail = "\n".join(log.splitlines()[-30:])
        raise PrewarmError(f"{','.join(image.tasks)} {image.kind} image "
                           f"(sha256:{image.digest[:12]}) failed to build "
                           f"(exit {code}):\n{tail}")
    return Result(image, marker, seconds)


def warm(tasks: list[Path], parallel: int | None = None) -> Report:
    """Builds/warms every image of the round; the caller holds the round lock.

    ``calibrate --prewarm`` calls this inside its own lock; the
    standalone command goes through :func:`run`, which takes the same
    lock so a prewarm cannot push/build under a running round. A
    failed build stops new builds from starting, lets the ones already
    running finish, and raises: the round must not spend quota on a
    task whose image does not build.
    """
    parallel = _setting(parallel)
    images = plan(tasks)
    try:
        bench.push(evidence.REPO)
    except (bench.BenchError, OSError, subprocess.SubprocessError) as error:
        raise PrewarmError(f"could not mirror the repository to the bench: {error}") from error
    if [image.tag for image in plan(tasks)] != [image.tag for image in images]:
        # Edited between planning and mirroring: the tags no longer
        # describe the build contexts on the bench, so a "cached"
        # report could skip warming the changed image. Fail the
        # pre-flight; rerunning plans from the current folders.
        raise PrewarmError("task folders changed while prewarming; rerun prewarm")
    stamp = f"{datetime.now(UTC):%Y%m%d%H%M%S%f}"
    started = time.monotonic()
    results: dict[str, Result] = {}
    failures: list[str] = []
    pending = list(images)
    with ThreadPoolExecutor(parallel) as pool:
        running = {}
        while pending or running:
            while pending and not failures and len(running) < parallel:
                image = pending.pop(0)
                running[pool.submit(_build, image, stamp)] = image
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                image = running.pop(future)
                try:
                    results[image.tag] = future.result()
                except PrewarmError as error:
                    failures.append(str(error))
                except (bench.BenchError, OSError, subprocess.SubprocessError) as error:
                    # A bench/transport failure is a prewarm failure:
                    # the round must stop cleanly, not traceback.
                    failures.append(f"{','.join(image.tasks)} {image.kind} image: {error}")
    if failures:
        raise PrewarmError("prewarm failed before any attempt:\n" + "\n".join(failures))
    return Report(tuple(results[image.tag] for image in images),
                  time.monotonic() - started)


def run(tasks: list[Path], parallel: int | None = None) -> Report:
    # The calibration round's lock: prewarm mirrors the repo and builds
    # on the bench, so it must not interleave with a running round.
    with bench.local_lock(f"calibrate-{evidence.REPO.resolve()}"):
        return warm(tasks, parallel=parallel)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="orl prewarm")
    parser.add_argument("tasks", nargs="+", help="task folder names under tasks/")
    parser.add_argument("--parallel", type=int, default=None,
                        help="image builds sharing the bench at once (default 2, or "
                             "ORL_PREWARM_PARALLEL); size by bench memory/CPU like "
                             "validate --parallel, see docs/VALIDATE-CALIBRATE.md")
    args = parser.parse_args(argv)
    try:
        report = run([evidence.REPO / "tasks" / t for t in args.tasks],
                     parallel=args.parallel)
    except (PrewarmError, ValueError) as error:
        sys.exit(f"prewarm failed: {error}")
    print(report)


if __name__ == "__main__":
    main()
