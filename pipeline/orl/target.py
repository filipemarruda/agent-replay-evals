"""Configuration for the repository tasks are mined from.

Defaults are generic. Point the pipeline at a new target with environment
variables, or pass a `Target` explicitly; the Orca case study's values are
kept as the `ORCA` preset and documented in the README.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    repo_url: str = "https://example.com/target.git"
    namespace: str = "target"
    base_image: str = "node:24-bookworm"
    app_user: str = "node"
    install_command: str = "npm ci --ignore-scripts || npm install --ignore-scripts"
    # Extra verifier-image setup, e.g. a writable temp dir for the test runner.
    verifier_setup: str = "install -d -m 1777 /tmp/task-temp"
    artifact_excludes: tuple[str, ...] = (
        "node_modules", "__pycache__", "*.test.*", "*.spec.*", "test_*.py", "*_test.py")

    @classmethod
    def from_env(cls) -> "Target":
        """Generic defaults, overridden by ORL_TARGET_* environment variables."""
        env = os.environ.get
        return cls(
            repo_url=env("ORL_TARGET_REPO", cls.repo_url),
            namespace=env("ORL_TASK_NAMESPACE", cls.namespace),
            base_image=env("ORL_BASE_IMAGE", cls.base_image),
            app_user=env("ORL_APP_USER", cls.app_user),
            install_command=env("ORL_INSTALL_COMMAND", cls.install_command),
            verifier_setup=env("ORL_VERIFIER_SETUP", cls.verifier_setup),
        )


# The first case study. Use these values (or the matching ORL_* variables)
# to reproduce the Orca task images exactly.
ORCA = Target(
    repo_url="https://github.com/stablyai/orca",
    namespace="orca",
    base_image="node:24.24.0-bookworm@sha256:94e2ee3f505eff24c7ce2b866a6df9285f9652c42c9beefd1070ec3effc13e1f",
    app_user="node",
    install_command="pnpm install --frozen-lockfile && pnpm store prune",
    verifier_setup="install -d -m 1777 node_modules/.vite-temp",
)
