# Contributing

Thanks for your interest. This repository contains the pipeline and
methodology for building replay-eval tasks from a project's commit
history. The tasks themselves (instructions, solutions, verifiers,
evidence) live in a private repository by design — please don't open
issues or PRs that try to reconstruct them.

## Ground rules

- **Changes go through a pull request** with green `pipeline-tests` CI.
  Direct pushes to `main` are blocked by branch protection.
- Keep the public/private line intact: aggregate findings and methodology
  are welcome; task answers are not.
- Small, focused PRs merge faster. Link the issue you are addressing
  (`Closes #N`).

## Code review bots

Greptile, Sourcery, and Copilot review pull requests automatically.
CodeRabbit is **on-demand only** (`reviews.auto_review.enabled: false`
in [`.coderabbit.yaml`](.coderabbit.yaml)) so its free OSS review rate
window isn't spent on every PR and push. To get a CodeRabbit review on
a specific PR, comment:

```
@coderabbitai review
```

Use `@coderabbitai full review` to re-review every file from scratch.

## Development setup

Requires [`uv`](https://docs.astral.sh/uv/) and git.

```bash
git clone https://github.com/filipemarruda/agent-replay-evals
cd agent-replay-evals
uv run --directory pipeline pytest -q
```

New to the project? Start with [`docs/QUICKSTART.md`](docs/QUICKSTART.md)
and [`docs/METHODOLOGY.md`](docs/METHODOLOGY.md).

## What to work on

- Mining/scoring improvements for differently-shaped repositories
  (see the case studies in `docs/`).
- Generic anti-cheat attacks and verifier hardening.
- Documentation: quickstart gaps, methodology clarifications.

If you mined a new target repository, a case-study report at aggregate
level (funnel numbers, defaults that needed adjusting) is a great
contribution — see `docs/CASE-STUDY-PYTHON.md` for the shape.

## Reporting bugs

Use the issue templates. Include the command you ran, the target
repository shape (layout, subject convention), and the output you got —
redact anything that looks like a credential.
