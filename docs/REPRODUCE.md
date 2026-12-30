# Reproduce a published report in one command

The reports in this repository publish aggregate numbers, not the tasks
behind them, so a reader cannot check the claims by inspecting files.
This command re-runs one published claim end to end instead: the
zustand row of [`VALIDATION-MATRIX.md`](VALIDATION-MATRIX.md) — the row
that needed no target configuration, which makes it the most
reproducible claim we publish — plus the synthetic example's battery.

```bash
git clone https://github.com/filipemarruda/agent-replay-evals
cd agent-replay-evals
uv run --directory pipeline orl reproduce
```

That is the whole interface. It clones zustand at the exact revision
the matrix reports (`6fd8b3920f`, fetched by commit, shallow and
partial, so the pin holds however far upstream moves), mines the same
800-commit window with the generic defaults, scaffolds one candidate,
runs the gates locally, prints a comparison table, and writes it to
`reproduce-report.md` in the work directory. Candidate counts and gate
outcomes must match the published numbers exactly or the command exits
nonzero; timings are printed for comparison but never pass or fail the
run.

## What it checks

| Stage | Published | Reproduced 2026-12-30 (this machine) |
|---|---|---|
| Synthetic example battery | nop 0, oracle 1, anti-cheat 0 | match |
| Mine 800 commits, generic defaults | 31 candidates (29 fixes), ~0.1 s | 31 candidates (29 fixes), 0.1 s |
| Scaffold one candidate | ~0.3 s | skeleton checks pass, 0.2–0.8 s |
| Cheat: test-file rewrite ignored | ✔ | ignored, clean tree untouched |
| Environment setup | 48 s (cold pnpm store) | 47.7 s cold store; 3.0 s warm |
| Gate: nop → fail | ✔, 4.1 s | exit 1, 3.0–3.1 s |
| Gate: oracle → pass | ✔, 1.9 s (whole suite file 1.6 s) | exit 0, 1.6–1.8 s |

Two honest differences from the matrix run:

- **The gated candidate may differ.** The matrix deliberately does not
  identify the candidate its author picked ("a small tested fix, chosen
  for unit-test simplicity"), so `orl reproduce` selects by a
  deterministic rule instead: the most recent fix touching one source
  file under a top-level folder and one test file. The counts are the
  published ones; the gate outcomes are comparable, not identical
  reruns of the same task. The report never prints the candidate's
  subject — aggregate only, as in the matrix.
- **Both gates run the whole suite file.** The matrix's nop/oracle rows
  timed the new tests, with a separate whole-suite oracle row; here nop
  and oracle both run the candidate's full suite file with the hidden
  tests installed over the parent tree. Same verdicts, slightly
  different stopwatch.

The scaffold stage also checks the skeleton itself: golden patch
non-empty, hidden tests not inside it, suites copied into
`tests/suites/`, and the Vitest runner written into `expected.json` —
the failure class the matrix found on other stacks (empty suites grade
1 for doing nothing).

## Requirements and expected runtime

- **Tools**: git, [`uv`](https://docs.astral.sh/uv/) (Python ≥ 3.12 for
  the pipeline), and Node for the gates — 24 in both the published and
  reproduced runs; the pinned Vitest requires `^22.12 || ^24 || >=26`.
  pnpm is taken from your PATH, else `corepack pnpm` (which honors
  zustand's `packageManager` pin, pnpm 11.3.0), else
  `npx --yes pnpm@11.3.0`. If the installed pnpm is a different
  version, a pinned launcher takes over and the report says so. No
  Docker, no bench, no credentials.
- **Network**: to clone zustand from GitHub and to install its
  dependencies from the npm registry. The synthetic battery and
  `--skip-gates` mining/scaffolding after the clone need none.
- **Disk**: ~500 MB free covers the partial clone, the gate tree's
  `node_modules`, and a cold pnpm store.
- **Runtime**: about **1 minute cold** (the pnpm install is ~48 s of
  it; everything else is seconds), about **15 s warm** on a rerun
  (measured wall time 16 s, of which ~8 s is measured stage time; the
  rest is `uv` and interpreter startup). Slower networks stretch the
  clone and install, nothing else.

Options: `--workdir DIR` chooses where the clone, scaffolded task, gate
tree, and report go (default `~/.cache/agent-replay-evals/reproduce`,
reused on reruns so the clone is fetched once; delete it for a fully
cold run). `--skip-gates` stops after mining, scaffolding, and the
cheat check — no Node or pnpm needed. `--synthetic-only` runs just the
offline battery (this is the CI smoke check; the heavy run is manual,
not in CI). Both partial modes say so in their report instead of
claiming the full reproduction matched.

The work directory is refused inside this repository (including when
`XDG_CACHE_HOME` would put the default there), a marker file proves the
command created the subpaths it deletes on reruns, and a lock keeps
concurrent runs out of each other's gate tree. It contains
generated task material (golden patch, hidden suites) derived from a
public commit, and that must never land in the public tree where it
could be committed by accident. Treat it as scratch; do not publish it.

## What this does not reproduce, and why

- **The plausible-but-wrong patch.** In the matrix it was author-written
  against a specific candidate; there is no generic way to synthesize
  one, and publishing it would identify the candidate. The synthetic
  example's anti-cheat alternative covers the same class (a
  plausible-but-incomplete fix must score 0), and the generic attack
  templates are covered by the adversarial verifier suite in CI.
- **The gin and gson rows.** They need target configuration and Go /
  Java toolchains, and the gson row additionally depended on an offline
  Maven prefetch in the original sandbox. They remain published
  aggregate reports; reproducing them is a matter of the documented
  configuration, not one command — yet.
- **The HTTPX validation** ([`VALIDATION-SECOND-REPO.md`](VALIDATION-SECOND-REPO.md)):
  same loop, but that report does not pin the mined revision, so its
  candidate count is a moving target. The zustand row is pinned, which
  is why it is the one reproduced here.
- **Orca tasks, calibration, and [`RESULTS.md`](RESULTS.md).** The tasks
  are private by design (published, they stop measuring anything),
  calibration spends model quota on a Docker bench, and the
  second-correct-solution (`alternative`) gate needs a hand-written
  solution per task. None of that can be a public one-command check;
  the synthetic example is the public stand-in for the battery shape.

## If it mismatches

A mismatch means something drifted: the pipeline's mining or
scaffolding changed, zustand's history was rewritten upstream, or the
gate environment differs (Node/pnpm versions are recorded in the
report). The report file shows every stage's reproduced vs published
value and how far the run got, which is the starting point for an
issue — that is the point of making the claim checkable.
