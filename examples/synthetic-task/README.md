# Synthetic example task

A complete, fictional task in the same shape as the real ones — which stay
private, because publishing them would burn the evaluation. Nothing here is
mined from a real repository; the shop, the bug, and the fix are invented,
so this example can be public forever.

One naming warning: here `alternative/` is a wrong patch that must
score 0. In a real task (see the quickstart), `alternative/solve.sh`
means the opposite — a second *correct* solution that must score 1,
proving the verifier accepts answers it has never seen. Same folder
name, opposite role; check which document you are in.

It demonstrates the full cycle:

| Piece | File | Role |
|---|---|---|
| Instruction | [`instruction.md`](instruction.md) | What the agent sees: symptoms and advertised rules, no cause, no file names |
| Environment | [`environment/app/coupons.py`](environment/app/coupons.py) | The buggy starting point |
| Oracle solution | [`solution/`](solution/) | The known-good fix; must score 1 |
| Hidden verifier | [`tests/verify.py`](tests/verify.py) | What the agent never sees; checks the rules, including implied edge cases |
| Plausible-but-wrong patch | [`alternative/`](alternative/) | An incomplete fix the verifier must reject; must score 0 |

That patch is the interesting part: it fixes the headline symptom
(capping `SAVE10` at $20) and ignores the other advertised rules. A
verifier that accepted it would be measuring the symptom, not the
behavior — which is why every real task ships attacks like this and
requires them to be blocked before any agent is measured.

## Run it

Plain Python 3, no installs, no Docker:

```bash
python3 examples/synthetic-task/validate.py
```

This runs the verifier three times against fresh copies of the
environment and checks the expected scores:

```
nop (do nothing)             verifier: FAIL (expected FAIL) [ok]
oracle (solution/)           verifier: PASS (expected PASS) [ok]
anti-cheat (alternative/)    verifier: FAIL (expected FAIL) [ok]
```

Try breaking it yourself: edit `environment/app/coupons.py` with your own
fix, point the verifier at it, and see if you score 1:

```bash
APP_DIR=examples/synthetic-task/environment/app \
  python3 examples/synthetic-task/tests/verify.py
```

## With Harbor / Docker

[`task.toml`](task.toml) and the two Dockerfiles sketch the Harbor layout
used by the real tasks (agent environment separate from the verifier
environment, no network). The lightweight `validate.py` path above is the
supported way to run this example; it exercises the same
nop / oracle / anti-cheat battery the pipeline requires of every task,
without needing a Docker bench.
