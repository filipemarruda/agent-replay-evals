#!/usr/bin/env python3
"""Validates the synthetic example task, the way a real task is validated.

Runs the hidden verifier three times, each against a fresh copy of the
environment:

  nop        do nothing                 -> must FAIL  (score 0)
  oracle     apply solution/            -> must PASS  (score 1)
  anti-cheat apply wrong-patch/         -> must FAIL  (score 0)

The wrong patch is a plausible but incomplete fix (it caps SAVE10 and
ignores the other advertised rules), so a verifier that accepts it would
be measuring the headline symptom, not the behavior.

Plain Python 3, standard library only:

    python3 examples/synthetic-task/validate.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNS = [
    ("nop (do nothing)", None, False),
    ("oracle (solution/)", "solution", True),
    ("anti-cheat (wrong-patch/)", "wrong-patch", False),
]


def run_case(patch_dir: str | None) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "app"
        shutil.copytree(HERE / "environment" / "app", app)
        if patch_dir:
            for source in (HERE / patch_dir).glob("*.py"):
                shutil.copyfile(source, app / source.name)
        done = subprocess.run(
            [sys.executable, HERE / "tests" / "verify.py"],
            capture_output=True, text=True,
            env=os.environ | {"APP_DIR": str(app)})
        return done.returncode == 0, (done.stdout + done.stderr).strip()


def main() -> int:
    ok = True
    for name, patch_dir, should_pass in RUNS:
        passed, output = run_case(patch_dir)
        verdict = "PASS" if passed else "FAIL"
        expected = "PASS" if should_pass else "FAIL"
        mark = "ok" if passed == should_pass else "UNEXPECTED"
        ok = ok and passed == should_pass
        print(f"{name:28} verifier: {verdict} (expected {expected}) [{mark}]")
        for line in output.splitlines():
            print(f"    {line}")
    print("\nexample task is valid" if ok else "\nexample task is BROKEN")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
