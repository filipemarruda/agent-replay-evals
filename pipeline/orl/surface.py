"""Frozen custom-surface snapshots for calibration rows (#111/#114).

A surface row runs the same pinned Pi + model as the clean row, with
one variable changed: a frozen snapshot of a customised Pi surface
(agent-directory config, extensions, skills, packages) installed
into the trial container before Pi starts. The snapshot itself is
private: it lives outside version control (``surface-snapshots/`` is
gitignored), travels to the bench with the mirrored tree, and is
identified in evidence only by a generic label and the SHA-256 of
its tarball. Nothing in this module knows or records what a snapshot
contains.

Tarball layout (paths inside the archive):

- ``agent/`` — installed as ``~/.pi/agent`` (Pi's default agent
  directory, so no environment override is needed and the clean
  row's invocation is unchanged apart from the surface's presence).
- ``agents-skills/`` — installed as ``~/.agents/skills`` when
  present (the Agent Skills location Pi also scans).
- ``SURFACE.json`` — ``{"label": ...}``, the generic row label the
  snapshot was frozen for; the install refuses a tarball whose
  marker disagrees with the pair being measured.
"""

import hashlib
import json
import shlex
import tarfile
from pathlib import Path

SNAPSHOT_DIR = "surface-snapshots"
IMPORT_PATH = "orl.surface_agent:PiSurface"


def tarball_path(label: str) -> str:
    """Repo-relative tarball path for a surface label.

    Relative, so the same string names the file on the orchestrator
    (inside the task repository), on the bench (inside the mirrored
    tree, which is the job's working directory), and in the recorded
    command in evidence.
    """
    return f"{SNAPSHOT_DIR}/{label}.tgz"


def digest_of(path: Path) -> str:
    """SHA-256 of a snapshot tarball: the snapshot's identity."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def marker_label(path: Path) -> str:
    """The generic label recorded inside a snapshot tarball."""
    with tarfile.open(path, "r:gz") as tar:
        member = tar.extractfile("SURFACE.json")
        if member is None:
            raise ValueError(f"{path} has no SURFACE.json marker")
        return json.loads(member.read())["label"]


def install_script(remote_tarball: str) -> str:
    """Shell that installs an uploaded snapshot into the container.

    Runs as the agent user. The extract staging directory is wiped
    first so a reused container can never blend two snapshots, and
    the agent directory is replaced, not merged: what Pi loads is
    exactly the frozen tree. A missing ``agent/settings.json``
    fails the install (an infrastructure error) rather than letting
    Pi start on a partial surface and score it as the row.
    """
    staging = "/tmp/orl-surface-extract"
    return (
        "set -eu; "
        f"rm -rf {staging} && mkdir -p {staging} && "
        f"tar xzf {shlex.quote(remote_tarball)} -C {staging} && "
        f"test -f {staging}/agent/settings.json && "
        "mkdir -p \"$HOME/.pi\" \"$HOME/.agents\" && "
        "rm -rf \"$HOME/.pi/agent\" && "
        f"cp -a {staging}/agent \"$HOME/.pi/agent\" && "
        f"if [ -d {staging}/agents-skills ]; then "
        "rm -rf \"$HOME/.agents/skills\" && "
        f"cp -a {staging}/agents-skills \"$HOME/.agents/skills\"; fi && "
        f"rm -rf {staging} && "
        # Best-effort: the uploaded tarball may be owned by another
        # user in the container (Harbor uploads as root), and failing
        # to delete it must not fail an install that already landed.
        f"rm -f {shlex.quote(remote_tarball)} || true"
    )
