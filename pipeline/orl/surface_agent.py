"""Harbor agent for surface rows: stock Pi plus a frozen snapshot.

Loaded by Harbor on the bench through its agent import path
(``-a orl.surface_agent:PiSurface``, with ``pipeline/`` on
``PYTHONPATH``); never imported by the pipeline itself, which is
why the Harbor imports live here and the testable logic lives in
``orl.surface``.

The subclass changes exactly one thing about the clean Pi row: after
Harbor installs the pinned Pi, it installs the frozen surface
snapshot into the container's Pi agent directory (and the Agent
Skills directory) before Pi starts. Model, route, reasoning effort,
session handling, and trajectory accounting are Harbor's Pi agent,
unchanged — the surface is the only variable (#111/#114). The
recorded agent name stays ``pi``; evidence tells the rows apart by
the surface label and digest in the recorded command.
"""

from pathlib import Path

from harbor.agents.installed.pi import Pi, PiOptions
from harbor.environments.base import BaseEnvironment

from orl import surface

REMOTE_TARBALL = "/tmp/orl-surface.tgz"


class PiSurfaceOptions(PiOptions):
    # Plain fields, no Cli/Env annotation: they configure the
    # install step, they are not Pi command-line flags.
    surface_label: str
    surface_tarball: str  # repo-relative path on the bench
    surface_digest: str  # SHA-256 the tarball must match


class PiSurface(Pi):
    options_model = PiSurfaceOptions
    options: PiSurfaceOptions

    async def install(self, environment: BaseEnvironment) -> None:
        await super().install(environment)
        tarball = Path(self.options.surface_tarball)
        # Refuse to measure anything but the frozen snapshot: a
        # tarball edited or swapped after freezing is a different
        # surface, and scoring it under the frozen digest would
        # mislabel the row.
        actual = surface.digest_of(tarball)
        if actual != self.options.surface_digest:
            raise RuntimeError(
                f"surface snapshot digest mismatch: {tarball} is "
                f"{actual}, the row froze {self.options.surface_digest}")
        if surface.marker_label(tarball) != self.options.surface_label:
            raise RuntimeError(
                f"surface snapshot {tarball} is not labelled "
                f"{self.options.surface_label!r}")
        await environment.upload_file(tarball, REMOTE_TARBALL)
        await self.exec_as_agent(
            environment, command=surface.install_script(REMOTE_TARBALL))
