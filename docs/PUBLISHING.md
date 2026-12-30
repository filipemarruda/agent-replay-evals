# Publishing to PyPI (owner runbook)

Status: **prepared, not published.** The package metadata, the build, and the
publish workflow are ready and guarded by CI. Nothing has been uploaded to
PyPI or TestPyPI, and no release tag exists. Publication is deliberately a
separate, owner-triggered step: it waits until the harder-batch calibration
(issue #31) is closed and the owner gives the go-ahead, so the first public
release can say something proven.

Distribution name: `agent-replay-evals` (checked unregistered on PyPI on
2026-12-30, as was the shorter `orl`; the import package and the console
command stay `orl` either way). A pending publisher does **not** reserve a
name until the first successful upload, so recheck availability right before
publishing. Switching to `orl` before the first upload is a one-line change
in `pipeline/pyproject.toml` plus the pending-publisher project name below.

## One-time owner setup (about ten minutes)

No API token is involved: the workflow uses PyPI trusted publishing (OIDC),
so GitHub proves its identity to PyPI per run and nothing secret is stored.

1. **PyPI account** — create one at <https://pypi.org/account/register/> and
   enable two-factor authentication (required for publishing).
2. **Pending publisher on PyPI** — at
   <https://pypi.org/manage/account/publishing/>, add a pending publisher:
   - PyPI project name: `agent-replay-evals`
   - Owner: `filipemarruda`
   - Repository name: `agent-replay-evals`
   - Workflow name: `publish.yml`
   - Environment name: `pypi`
3. **(Optional rehearsal) TestPyPI twin** — same steps at
   <https://test.pypi.org/manage/account/publishing/> with environment name
   `testpypi`. TestPyPI is a separate account system; uploading there is
   still an external publication, so only do it deliberately.
4. **GitHub environments** — in the repository, Settings → Environments,
   create `pypi` (and `testpypi` if rehearsing). Adding yourself as a
   required reviewer is recommended: every publish then needs your explicit
   approval in the Actions UI, on top of the release itself.

The workflow (`.github/workflows/publish.yml`) uploads to PyPI only on a
published GitHub release; a manual dispatch can only rehearse on TestPyPI,
never reach PyPI from an arbitrary ref. It builds the sdist and wheel with
`uv build`, validates them with `twine check`, refuses a release whose tag
does not match `version` in `pipeline/pyproject.toml`, and uploads via
`pypa/gh-action-pypi-publish`.

## Publishing a release (when the go-ahead comes)

1. Bump `version` in `pipeline/pyproject.toml` via the normal
   branch → PR → CI → merge flow (first release: `0.1.0` as prepared).
2. Optionally rehearse: Actions → "Publish to PyPI" → Run workflow →
   target `testpypi`, then
   `pip install -i https://test.pypi.org/simple/ agent-replay-evals` in a
   clean venv and run `orl --help`.
3. Tag and release: create a GitHub release with tag `vX.Y.Z` matching the
   version. Publishing the release triggers the workflow, which uploads to
   PyPI. Approve the `pypi` environment deployment if a required reviewer
   is set.
4. Verify: `pip install agent-replay-evals` in a clean venv, `orl --help`,
   and the project page at <https://pypi.org/project/agent-replay-evals/>.
5. Only then update the install sections in `README.md`,
   `pipeline/README.md`, and `docs/QUICKSTART.md` to present
   `pip install agent-replay-evals` as available (they currently say
   "not yet published", which is the truth until this step).

## Local build check (what CI runs)

```bash
# Absolute out-dir: a relative one resolves inside pipeline/.
uv build --directory pipeline --out-dir "$PWD/dist"
uvx twine check dist/*
```
