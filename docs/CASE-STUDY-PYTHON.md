# Second case study: mining a Python repository (HTTPX)

The first case study mined [Orca](https://github.com/stablyai/orca), a
TypeScript project with conventional-commit subjects and colocated tests.
This case study checks that the pipeline is generic by running candidate
mining against a public Python repository with different conventions:
[HTTPX](https://github.com/encode/httpx), chosen because it is well known,
actively maintained, has a large test suite, and — importantly — does
*not* follow the first case study's conventions:

- package code lives at the repository root (`httpx/`), not under `src/`;
- tests live in a separate `tests/` tree, not next to the source;
- commit subjects are plain sentences ending in a PR reference
  (`Fix client.send() timeout new Request instance (#3116)`), with no
  conventional-commit prefix (`fix:`, `feat:`, ...).

No tasks were built from this repository, and no task material is
published here — this is a mining/methodology report only, at the same
aggregate level as the Orca results.

## What happened with the defaults

Mining the most recent 800 non-merge commits with the generic defaults
found **0 candidates**. The history is not the problem:

| Funnel step | Commits |
|---|---:|
| Non-merge commits examined | 800 |
| Subject ends with a PR reference `(#N)` | 797 |
| Subject matches the conventional-commit pattern | 1 |
| Touch at least one test file | 262 |
| Small (≤5 source files) and tested | 199 |
| …and confined to the package + tests trees | 136 |

Two defaults, both inherited from the first case study's shape, rejected
everything:

1. **Subject pattern.** The default requires a conventional-commit prefix.
   HTTPX subjects almost never have one (1 of 800), so the subject filter
   alone eliminated the entire history.
2. **Path filter applied to test files.** The default runnable-code filter
   expects `src/`, `lib/`, or `app/` layouts, and selection required
   *every* changed file — tests included — to match it. A separate
   `tests/` tree can never match a source-layout filter, so even a
   perfectly shaped Python commit was rejected.

A third gap: the module docstring promised `ORL_PATH_FILTER` /
`ORL_TEST_PATTERN` environment overrides, but `main()` never read them —
the overrides only existed as `select()` parameters.

## Fixes made

- The path filter now constrains **source files only**; test files just
  need to look like tests. This matches how most projects are laid out
  and does not weaken the Orca selection (its tests are colocated under
  the same filtered tree).
- `main()` now actually honors `ORL_PATH_FILTER` and `ORL_TEST_PATTERN`,
  and a new `ORL_SUBJECT_PATTERN` override accepts projects without
  conventional-commit subjects. The pattern's last group captures the PR
  number; an earlier group may capture the change kind, otherwise the
  kind is reported as `change`.
- A regression test covers the HTTPX shape: root package, separate
  `tests/` tree, plain-sentence subject.

## Mining with target configuration

```bash
export ORL_PATH_FILTER='^httpx/.*\.py$'
export ORL_SUBJECT_PATTERN='^.*\(#([0-9]+)\)$'
uv run --directory pipeline python -m orl.mine <clone of encode/httpx>
```

With that configuration, the same 800 commits yield **132 candidates** —
small, tested changes with a PR reference, e.g. timeout handling, URL
escaping, and error-message fixes. That is the same order of magnitude
the first case study started from, and plenty to select a batch from
after the harder-candidate criteria in
[`RESULTS.md`](RESULTS.md) are applied.

## Scoring behavior and remaining gaps

- Without a conventional-commit prefix there is no `kind` signal
  (fix/feat/refactor), so candidate triage leans harder on diff size,
  test changes, and reading the PR. Acceptable, but worth knowing before
  promising kind-based quotas for a target repository.
- The default test pattern already recognized Python tests
  (`test_*.py`, `*_test.py`); no change needed there.
- Scaffolding a Python task (base image, install command, test runner)
  is target configuration (`orl/target.py`), not yet exercised for
  HTTPX — that is the next step if this case study graduates from
  mining to a calibrated batch, and it should be filed as its own issue
  rather than assumed.

## Verdict

The pipeline is generic, but its *defaults* carried the first case
study's shape. Mining a differently-shaped repository found three real
gaps, all fixed in the same change that added this report. The lesson
generalizes: budget a mining dry-run against any new target repository
before promising a task batch from it.
