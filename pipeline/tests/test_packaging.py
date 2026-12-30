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
    import yaml

    raw = (ROOT / ".github/workflows/publish.yml").read_text()
    workflow = yaml.safe_load(raw)
    # PyYAML reads the bare `on:` key as boolean True (YAML 1.1).
    triggers = workflow.get("on", workflow.get(True))
    # Only a published release or a manual dispatch can fire it — never a
    # push or a pull request, and a mere created/drafted release cannot.
    assert set(triggers) == {"release", "workflow_dispatch"}
    assert triggers["release"] == {"types": ["published"]}
    target = triggers["workflow_dispatch"]["inputs"]["target"]
    # A manual dispatch can only rehearse on TestPyPI; PyPI is reachable
    # solely through a published, version-checked release.
    assert target["options"] == ["testpypi"]
    assert target["default"] == "testpypi"

    job = workflow["jobs"]["publish"]
    # The environment name is the contract with the PyPI pending
    # publisher configuration (docs/PUBLISHING.md).
    assert job["environment"] == "${{ inputs.target || 'pypi' }}"
    # Trusted publishing only: OIDC permission and nothing else, no
    # credential of any kind anywhere in the workflow.
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    for forbidden in ("password", "secrets", "TWINE_", "api-token"):
        assert forbidden not in raw, forbidden

    steps = job["steps"]
    publish_steps = [
        s for s in steps if str(s.get("uses", "")).startswith("pypa/gh-action-pypi-publish")
    ]
    assert len(publish_steps) == 2
    by_condition = {s["if"]: s for s in publish_steps}
    testpypi = by_condition["inputs.target == 'testpypi'"]
    assert testpypi["with"]["repository-url"] == "https://test.pypi.org/legacy/"
    pypi = by_condition["inputs.target != 'testpypi'"]
    assert "repository-url" not in pypi["with"]
    # Build, check, and upload must agree on one absolute dist directory:
    # a relative --out-dir resolves inside pipeline/ (uv --directory).
    runs = [s.get("run", "") for s in steps]
    assert any('--out-dir "$GITHUB_WORKSPACE/dist"' in r for r in runs)
    assert any('twine check "$GITHUB_WORKSPACE"/dist/*' in r for r in runs)
    assert all(s["with"]["packages-dir"] == "dist" for s in publish_steps)
