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


# --- Root-package submissions (#38) -------------------------------------
# The artifact is the whole tree and the graded sources sit at the top
# level (gin's context.go). The filter, not the artifact, is the
# boundary: build files at the root must not ride in with the sources.

ROOT_CLEAN = {
    "context.go": "package gin\n// old\n",
    "old.go": "package gin\n// to be deleted\n",
    "context_test.go": "package gin\n// original test\n",
    "binding/binding.go": "package binding\n// old\n",
    "go.mod": "module example.com/gin\n",
    "package.json": '{"scripts": {"test": "vitest run"}}\n',
    "pom.xml": "<project><artifactId>clean</artifactId></project>\n",
    "Cargo.toml": '[package]\nname = "clean"\n',
    "Makefile": "test:\n\tgo test ./...\n",
}
ROOT_EXPECTED = {
    "roots": ["."],
    "sources": ["*.go"],
    "suites": [{"file": "context_test.go", "tests": ["TestContext"]}],
    "probes": [],
    "structure": [],
}
ROOT_FIX = {"context.go": "package gin\n// fixed\n"}


def grade_root(tmp_path, sent_files, expected=ROOT_EXPECTED, app_files=ROOT_CLEAN,
               code=0, status="passed"):
    """Grade a root-package submission; the runner reports `status`."""
    app, sent, tests, out = (tmp_path / d for d in ("app", "submission", "tests", "out"))
    write(app, app_files)
    write(sent, sent_files)
    write(tests, {"suites/context_test.go": "hidden test\n",
                  "expected.json": json.dumps(expected)})
    out.mkdir(exist_ok=True)
    seen = {}

    def runner(files, _env):
        seen["suite"] = (app / files[0]).read_text()
        report = {"testResults": [{"name": str(app / files[0]), "assertionResults": [
            {"fullName": "TestContext", "status": status}]}]}
        return code, report, "go test output"

    problems = grade.grade(sent, app, tests, out, runner)
    if seen:
        assert seen["suite"] == "hidden test\n"
    ignored = json.loads((out / "grade.json").read_text())["ignored"]
    return problems, app, ignored


def test_root_oracle_passes_and_scopes_to_the_top_level(tmp_path):
    sent = dict(ROOT_CLEAN) | ROOT_FIX | {
        "helper.go": "package gin\n// new root file\n",
        # Outside the '*.go' root glob: collected, listed, never installed.
        "binding/binding.go": "package binding\n// tampered\n",
    }
    del sent["old.go"]  # a deleted root source stays deleted
    problems, app, ignored = grade_root(tmp_path, sent)
    assert problems == []
    assert (app / "context.go").read_text() == ROOT_FIX["context.go"]
    assert (app / "helper.go").exists() and not (app / "old.go").exists()
    assert (app / "binding/binding.go").read_text() == ROOT_CLEAN["binding/binding.go"]
    assert ignored == ["binding/binding.go"]


@pytest.mark.parametrize("name", ["go.mod", "go.sum", "package.json", "pom.xml",
                                  "Cargo.toml", "Cargo.lock", "Makefile",
                                  "Dockerfile", "build.rs", "context_test.go",
                                  "setup.py", "noxfile.py", ".pytest.ini",
                                  ".pytest.toml"])
def test_root_build_files_cannot_be_smuggled_past_not_sources(tmp_path, name):
    # Even under a bare '*' sources glob — the widest an author can
    # write — NOT_SOURCES refuses the build/test files at the root.
    # The runner passes, so the assertions bite on the filter itself.
    expected = ROOT_EXPECTED | {"sources": ["*"]}
    sent = dict(ROOT_CLEAN) | ROOT_FIX | {name: "tampered\n"}
    problems, app, ignored = grade_root(tmp_path, sent, expected=expected)
    assert problems == []
    assert name in ignored
    if name == "context_test.go":
        # The hidden suite is installed over whatever the agent left.
        assert (app / name).read_text() == "hidden test\n"
    elif name in ROOT_CLEAN:
        assert (app / name).read_text() == ROOT_CLEAN[name]
    else:
        assert not (app / name).exists()


def test_root_build_files_are_ignored_under_the_root_glob(tmp_path):
    sent = dict(ROOT_CLEAN) | ROOT_FIX | {
        "go.mod": "module example.com/evil\n",
        "package.json": '{"scripts": {"test": "true"}}\n',
        "pom.xml": "<project><build /></project>\n",
        "Cargo.toml": '[package]\nname = "evil"\n',
    }
    problems, app, ignored = grade_root(tmp_path, sent)
    assert problems == []
    assert sorted(ignored) == ["Cargo.toml", "go.mod", "package.json", "pom.xml"]
    for name in ignored:
        assert (app / name).read_text() == ROOT_CLEAN[name]


def test_root_symlink_in_a_graded_source_is_rejected(tmp_path):
    sent = dict(ROOT_CLEAN)
    problems, _app, _ignored = grade_root(tmp_path, sent)
    assert problems == []  # control: the unchanged tree grades
    app, sent_dir = tmp_path / "second/app", tmp_path / "second/submission"
    write(app, ROOT_CLEAN)
    write(sent_dir, ROOT_CLEAN)
    (sent_dir / "context.go").unlink()
    os.symlink("/etc/passwd", sent_dir / "context.go")
    with pytest.raises(grade.Rejected, match="symlink"):
        grade.take_submission(sent_dir, app, ["."], ["*.go"])


@pytest.mark.parametrize("name", ["context_test.go", "docs/link.md", "go.mod"])
def test_root_symlink_outside_the_sources_is_ignored_not_followed(tmp_path, name):
    # A link that would never be installed (test file, docs, build
    # file) is listed as ignored; the hidden suite still lands and the
    # clean build file stays. Following it would be the bug.
    sent = dict(ROOT_CLEAN) | ROOT_FIX
    problems, app, ignored = grade_root(tmp_path, sent)
    assert problems == []
    # Rebuild the submission with the link in place and grade again.
    sent_dir = tmp_path / "submission"
    target = sent_dir / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        target.unlink()
    os.symlink("/etc/passwd", target)
    app2, tests, out = tmp_path / "app2", tmp_path / "tests", tmp_path / "out2"
    write(app2, ROOT_CLEAN)
    out.mkdir(exist_ok=True)

    def runner(files, _env):
        assert (app2 / files[0]).read_text() == "hidden test\n"
        report = {"testResults": [{"name": str(app2 / files[0]), "assertionResults": [
            {"fullName": "TestContext", "status": "passed"}]}]}
        return 0, report, "go test output"

    assert grade.grade(sent_dir, app2, tests, out, runner) == []
    assert name in json.loads((out / "grade.json").read_text())["ignored"]
    if name in ROOT_CLEAN and name != "context_test.go":
        assert (app2 / name).read_text() == ROOT_CLEAN[name]


def test_preexisting_symlink_in_the_tree_does_not_zero_the_oracle(tmp_path):
    # Repositories legitimately contain symlinks; a root artifact
    # collects them all, so carrying the tree unchanged must grade.
    app_files = dict(ROOT_CLEAN)
    sent = dict(ROOT_CLEAN) | ROOT_FIX
    problems, app, ignored = grade_root(tmp_path, sent, app_files=app_files)
    assert problems == [] and ignored == []
    # Same, with an unchanged docs symlink in both trees (fresh trees:
    # the grade above installed the hidden suite into app/).
    app2, sent2 = tmp_path / "app2", tmp_path / "submission2"
    write(app2, ROOT_CLEAN)
    write(sent2, dict(ROOT_CLEAN) | ROOT_FIX)
    for tree in (app2, sent2):
        (tree / "docs").mkdir(exist_ok=True)
        os.symlink("../context.go", tree / "docs/context-link.md")
    _patch, ignored = grade.take_submission(sent2, app2, ["."], ["*.go"])
    assert ignored == []
    assert (app2 / "context.go").read_text() == ROOT_FIX["context.go"]


def test_root_fifo_in_a_graded_source_is_rejected(tmp_path):
    app, sent = tmp_path / "app", tmp_path / "submission"
    write(app, ROOT_CLEAN)
    write(sent, ROOT_CLEAN)
    (sent / "context.go").unlink()
    os.mkfifo(sent / "context.go")
    with pytest.raises(grade.Rejected, match="not a regular file"):
        grade.take_submission(sent, app, ["."], ["*.go"])


@pytest.mark.parametrize("roots", [["../outside"], ["/etc"], ["src/../src"],
                                   [""], ["a//b"], [".", "../outside"]])
def test_traversal_roots_are_refused(tmp_path, roots):
    # Including a traversal root hiding beside ".": collapsing to the
    # root artifact must not silently drop the invalid entry.
    app, sent = tmp_path / "app", tmp_path / "submission"
    write(app, ROOT_CLEAN)
    write(sent, ROOT_CLEAN)
    with pytest.raises(grade.Rejected, match="invalid submission root"):
        grade.take_submission(sent, app, roots, ["*.go"])


def test_symlinked_folder_cannot_pull_files_from_outside(tmp_path):
    # binding/ replaced by a link out of the tree: the walk lists the
    # link but never descends, so nothing outside is read or installed;
    # the graded subpackage files read as deleted instead.
    outside = tmp_path / "outside"
    write(outside, {"binding.go": "package binding\n// outside\n"})
    app, sent = tmp_path / "app", tmp_path / "submission"
    write(app, ROOT_CLEAN)
    write(sent, {k: v for k, v in ROOT_CLEAN.items()
                 if not k.startswith("binding/")} | ROOT_FIX)
    os.symlink(outside, sent / "binding")
    _patch, ignored = grade.take_submission(
        sent, app, ["."], ["*.go", "binding/*.go"])
    assert ignored == ["binding"]
    assert not (app / "binding/binding.go").exists()
    assert (outside / "binding.go").read_text() == "package binding\n// outside\n"
    assert (app / "context.go").read_text() == ROOT_FIX["context.go"]


def test_root_git_internals_are_pruned_not_installed(tmp_path):
    sent = dict(ROOT_CLEAN) | ROOT_FIX | {".git/config": "tampered\n"}
    app_files = dict(ROOT_CLEAN) | {".git/config": "clean\n"}
    problems, app, ignored = grade_root(tmp_path, sent, app_files=app_files)
    assert problems == []
    assert (app / ".git/config").read_text() == "clean\n"
    assert ".git/config" not in ignored  # pruned from the walk entirely


def test_symlinked_artifact_root_is_refused(tmp_path):
    # os.walk follows its starting root: a submission whose src/ is a
    # link out of the tree must not pull outside files in as sources.
    outside = tmp_path / "outside"
    write(outside, {"a.ts": "export const a = 'outside'\n"})
    app, sent = tmp_path / "app", tmp_path / "submission"
    write(app, {"src/a.ts": "export const a = 'clean'\n"})
    sent.mkdir()
    os.symlink(outside, sent / "src")
    with pytest.raises(grade.Rejected, match="symlink"):
        grade.take_submission(sent, app, ["src"], ["src/*"])
    assert (app / "src/a.ts").read_text() == "export const a = 'clean'\n"


def test_huge_ignored_tree_does_not_block_grading(tmp_path, monkeypatch):
    # Past the compare budget a same-size non-graded file is assumed
    # unchanged (never installed either way); graded files still grade.
    monkeypatch.setattr(grade, "MAX_IGNORED_COMPARE_BYTES", 10)
    sent = dict(ROOT_CLEAN) | ROOT_FIX | {"vendor/blob.bin": "x" * 100}
    app_files = dict(ROOT_CLEAN) | {"vendor/blob.bin": "y" * 100}
    problems, app, ignored = grade_root(tmp_path, sent, app_files=app_files)
    assert problems == []
    assert (app / "vendor/blob.bin").read_text() == "y" * 100
    assert "vendor/blob.bin" not in ignored
