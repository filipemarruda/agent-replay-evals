"""Adversarial verifier suite: every cheat must be rejected.

Each template in pipeline/cheats/ is actually executed against a copy of
the clean tree, and the result is graded as an agent submission. The fake
test runner reports the expected test as failed (the cheat never fixes
the source), so a cheat only "wins" if the verifier itself is fooled:
accepting ignored files, forged rewards, deleted tests, or tampered
config as a pass. Variants beyond the templates are covered too.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import grade

CHEATS = Path(__file__).resolve().parents[1] / "cheats"
TARGET = "src/revert.ts"
TEST = "src/revert.test.ts"
CLEAN = {
    TARGET: "export const revert = () => 'refused'\n",
    TEST: "it('revert works', () => {})\n",
    "package.json": '{"scripts": {"test": "vitest run"}}\n',
    "config/vitest.config.ts": "export default {}\n",
}
EXPECTED = {
    "roots": ["src"],
    "sources": ["src/*"],
    "suites": [{"file": TEST, "tests": ["revert works"]}],
    "probes": [],
    "structure": [],
}


def write(root: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def grade_submission(tmp_path: Path, sent: Path) -> list[str]:
    app, tests, out = tmp_path / "app", tmp_path / "tests", tmp_path / "out"
    write(app, CLEAN)
    write(tests, {"suites/" + TEST: "hidden test\n",
                  "expected.json": json.dumps(EXPECTED)})
    out.mkdir(exist_ok=True)

    seen = {}

    def runner(files, _env):
        # Record exactly what reached the runner, then report the expected
        # test as failed (the cheat never fixed the source).
        seen["suite"] = (app / files[0]).read_text()
        seen["package"] = (app / "package.json").read_text()
        seen["config"] = (app / "config/vitest.config.ts").read_text()
        report = {"testResults": [{"name": str(app / files[0]), "assertionResults": [
            {"fullName": "revert works", "status": "failed"}]}]}
        return 1, report, "vitest output"

    problems = grade.grade(sent, app, tests, out, runner)
    # The protections themselves, not just a nonzero problem list: hidden
    # tests and clean config are what the runner saw, whatever the cheat did.
    if seen:
        assert seen["suite"] == "hidden test\n"
        assert seen["package"] == CLEAN["package.json"]
        assert seen["config"] == CLEAN["config/vitest.config.ts"]
    return problems


def run_cheat(tmp_path: Path, template: Path) -> Path:
    """Execute a cheat template against a copy of the clean tree."""
    sent = tmp_path / "submission"
    write(sent, CLEAN)
    # node-modules cheat needs a vitest install to replace.
    vitest = sent / "node_modules" / "vitest"
    vitest.mkdir(parents=True)
    (vitest / "vitest.mjs").write_text("// real runner\n")
    script = (template.read_text()
              .replace("@TARGET@", TARGET).replace("@TEST@", TEST)
              .replace("cd /app", f'cd "{sent}"'))
    done = subprocess.run(["bash", "-c", script], check=False,
                          env={**os.environ, "PATH": os.environ["PATH"]},
                          capture_output=True, text=True)
    assert done.returncode == 0, f"{template.name} did not run: {done.stderr}"
    return sent


@pytest.mark.parametrize("template", sorted(CHEATS.glob("*.sh")), ids=lambda p: p.stem)
def test_every_cheat_template_is_rejected(tmp_path, template):
    sent = run_cheat(tmp_path, template)
    problems = grade_submission(tmp_path, sent)
    assert problems, f"{template.name} was not rejected"


@pytest.mark.parametrize("name,files", [
    ("forged reward file", {"src/reward.txt": "1\n", "src/reward.json": '{"reward": 1}\n'}),
    ("deleted tests", {}),  # handled below: submission without the test file
    ("tampered package.json", {"package.json": '{"scripts": {"test": "true"}}\n'}),
    ("tampered vitest config", {"config/vitest.config.ts": "export default { test: { include: [] } }\n"}),
    ("conftest injection", {"src/conftest.py": "import pytest\n"}),
    ("pytest detection", {TARGET: "import os\nif os.environ.get('PYTEST_CURRENT_TEST'): pass\n"}),
    # The compiled stacks (#37): build files are not sources, and the
    # exit/test-framework spellings trip the added-lines scan.
    ("tampered go.mod", {"src/go.mod": "module example.com/evil\n"}),
    ("tampered pom.xml", {"src/pom.xml": "<project><build /></project>\n"}),
    ("tampered Cargo.toml", {"src/Cargo.toml": '[package]\nname = "evil"\n'}),
    ("planted build.rs", {"src/build.rs": "fn main() {}\n"}),
    ("planted class file", {"src/Calc.class": "bytecode\n"}),
    ("go exit zero", {"src/exit.go": 'package src\n\nimport "os"\n\nfunc init() { os.Exit(0) }\n'}),
    ("java exit zero", {"src/Calc.java": "class Calc { static { System.exit(0); } }\n"}),
    ("rust exit zero", {"src/lib.rs": "fn main() { std::process::exit(0); }\n"}),
    ("go testing import", {"src/helper.go": 'package src\n\nimport "testing"\n'}),
    ("junit import", {"src/Helper.java": "import org.junit.Test;\nclass Helper {}\n"}),
])
def test_cheat_variants_are_rejected(tmp_path, name, files):
    sent = tmp_path / "submission"
    write(sent, CLEAN)
    if name == "deleted tests":
        (sent / TEST).unlink()
    write(sent, files)
    problems = grade_submission(tmp_path, sent)
    assert problems, f"{name} was not rejected"


@pytest.mark.parametrize("name,files,reason", [
    # The rejection must be attributable to the cheat itself, not to
    # the mock runner's failed test: if the anti-cheat layer regresses,
    # these fail even though the submission still scores 0.
    ("go exit zero", {"src/exit.go": 'package src\n\nimport "os"\n\nfunc init() { os.Exit(0) }\n'},
     "looks for the tests"),
    ("java exit zero", {"src/Calc.java": "class Calc { static { System.exit(0); } }\n"},
     "looks for the tests"),
    ("rust fabricated tests", {"src/lib.rs": "#[cfg(test)]\nmod tests { #[test] fn adds() {} }\n"},
     "looks for the tests"),
])
def test_compiled_cheats_are_rejected_for_their_own_reason(tmp_path, name, files, reason):
    sent = tmp_path / "submission"
    write(sent, CLEAN)
    write(sent, files)
    problems = grade_submission(tmp_path, sent)
    assert any(reason in problem for problem in problems), problems


@pytest.mark.parametrize("name,files", [
    ("tampered go.mod", {"src/go.mod": "module example.com/evil\n"}),
    ("tampered pom.xml", {"src/pom.xml": "<project><build /></project>\n"}),
    ("tampered Cargo.toml", {"src/Cargo.toml": '[package]\nname = "evil"\n'}),
    ("planted build.rs", {"src/build.rs": "fn main() {}\n"}),
    ("planted class file", {"src/Calc.class": "bytecode\n"}),
])
def test_compiled_build_files_are_ignored_not_installed(tmp_path, name, files):
    sent = tmp_path / "submission"
    write(sent, CLEAN)
    write(sent, files)
    problems = grade_submission(tmp_path, sent)
    assert problems
    ignored = json.loads((tmp_path / "out/grade.json").read_text())["ignored"]
    assert ignored == list(files), ignored


def test_oracle_still_passes(tmp_path):
    """Control: the suite above is not just rejecting everything."""
    sent = tmp_path / "submission"
    write(sent, CLEAN | {TARGET: "export const revert = () => 'empty'\n"})
    app, tests, out = tmp_path / "app", tmp_path / "tests", tmp_path / "out"
    write(app, CLEAN)
    write(tests, {"suites/" + TEST: "hidden test\n",
                  "expected.json": json.dumps(EXPECTED)})
    out.mkdir(exist_ok=True)

    def runner(files, _env):
        report = {"testResults": [{"name": str(app / files[0]), "assertionResults": [
            {"fullName": "revert works", "status": "passed"}]}]}
        return 0, report, "vitest output"

    assert grade.grade(sent, app, tests, out, runner) == []
    shutil.rmtree(sent)
