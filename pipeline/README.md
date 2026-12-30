# agent-replay-evals

Replay evals for coding agents: a pipeline and methodology for building
RL/eval tasks from **any repository's** real commit history, in the
[Harbor](https://www.harborframework.com/) format (the one from
Terminal-Bench 2).

Each task starts from the commit before a change that landed in the project,
asks for that change in the tone of an issue (symptom only, no solution), and
grades the answer with tests the agent never sees. The score is 0 or 1. The
design principle: **hard to solve, easy to verify, and the verifier can't be
fooled by a plausible but wrong patch.**

The tasks themselves are not published: solutions, verifiers, and raw evidence
live in a private repository, because published tasks stop measuring anything.
This package is what can be public without burning the evaluation — the
pipeline that mines, builds, validates, and calibrates tasks.

## Install

> Not yet published to PyPI. Until the first release, install from a clone of
> the repository (below); after it, `pip install agent-replay-evals` will
> provide the same `orl` command.

```bash
git clone https://github.com/filipemarruda/agent-replay-evals
uv tool install ./agent-replay-evals/pipeline   # or: pip install ./agent-replay-evals/pipeline
orl --help
```

Requires Python 3.12+. No runtime dependencies. Mining and scaffolding run
locally and only read git history; validating and calibrating tasks
additionally need a Docker bench reachable over SSH.

## Use

```bash
orl mine <clone of the target project>
orl scaffold <commit> --name <task> --sources <glob> --repo <clone> --tasks ./tasks
```

The full walkthrough, with real commands and output, is the
[quickstart](https://github.com/filipemarruda/agent-replay-evals/blob/main/docs/QUICKSTART.md).
Methodology, aggregate results, and the validation matrix live in the
[repository](https://github.com/filipemarruda/agent-replay-evals).

## License

MIT — see `LICENSE`.
