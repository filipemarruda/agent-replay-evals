"""Packaging metadata stays publishable — and unpublished until the owner acts.

The PyPI preparation (#54) is only useful if the metadata cannot silently
rot: these tests pin the distribution name, license, URLs, and entry point,
and pin the publish workflow to trusted publishing with no stored token
and no trigger a push or PR could fire.
"""

import tomllib
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
ROOT = PIPELINE.parent


def _project() -> dict:
    with open(PIPELINE / "pyproject.toml", "rb") as f:
        return tomllib.load(f)["project"]


def test_distribution_metadata_is_complete() -> None:
    project = _project()
    assert project["name"] == "agent-replay-evals"
    assert project["version"]
    assert project["description"]
    assert project["readme"] == "README.md"
    assert (PIPELINE / "README.md").is_file()
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert project["authors"] == [{"name": "Filipe Arruda"}]
    assert project["requires-python"] == ">=3.12"
    assert project["dependencies"] == []
    assert project["keywords"]
    classifiers = project["classifiers"]
    assert "Environment :: Console" in classifiers
    assert "Programming Language :: Python :: 3.12" in classifiers
    # PEP 639: the SPDX license expression replaces the license classifier.
    assert not any(c.startswith("License ::") for c in classifiers)


def test_project_urls_point_at_the_repository() -> None:
    urls = _project()["urls"]
    repo = "https://github.com/filipemarruda/agent-replay-evals"
    assert urls["Repository"] == repo
    assert urls["Issues"] == f"{repo}/issues"
    assert urls["Documentation"].startswith(repo)


def test_console_entry_point_stays_orl() -> None:
    assert _project()["scripts"] == {"orl": "orl.cli:main"}


def test_pipeline_license_matches_repository_license() -> None:
    # The sdist must carry the license, so pipeline/ holds a copy; it must
    # never drift from the repository's LICENSE.
    assert (PIPELINE / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


def test_publish_workflow_is_inert_and_tokenless() -> None:
    workflow = (ROOT / ".github/workflows/publish.yml").read_text()
    # Trusted publishing only: OIDC permission, the official action, and
    # no credential of any kind.
    assert "id-token: write" in workflow
    assert "pypa/gh-action-pypi-publish" in workflow
    for forbidden in ("password", "secrets.", "TWINE_", "api-token"):
        assert forbidden not in workflow, forbidden
    # Only a published release or a manual dispatch can fire it — never a
    # push or a pull request.
    assert "release:" in workflow
    assert "workflow_dispatch:" in workflow
    assert "push:" not in workflow
    assert "pull_request:" not in workflow
    # The environment names are the contract with the PyPI pending
    # publisher configuration (docs/PUBLISHING.md).
    assert "inputs.target || 'pypi'" in workflow
    assert "https://test.pypi.org/legacy/" in workflow
