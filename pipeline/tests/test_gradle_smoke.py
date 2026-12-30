"""Empirical Gradle preset smoke (#47), gated to CI.

The preset could not be validated in the sandbox where #37/#47 were
developed: Gradle's daemon/client IPC over loopback does not work
there. GitHub Actions has working loopback, so CI installs a pinned
Gradle and runs this file as root with ORL_GRADLE_SMOKE=1. It grades a
synthetic multi-project Gradle build through the real verifier path —
runner as the nobody user, offline, dependencies from the read-only
cache the QUICKSTART pattern warms — and checks the battery: doing
nothing fails, the oracle passes, a smuggled build file plus a stale
forged report is blocked, and a probe driver runs. Locally it skips.
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
import grade

from orl.target import GRADLE_RUNNER

pytestmark = pytest.mark.skipif(
    os.environ.get("ORL_GRADLE_SMOKE") != "1",
    reason="empirical Gradle smoke: CI only (ORL_GRADLE_SMOKE=1, root, gradle on PATH)")

BUILD_GRADLE = """\
plugins { id 'java' }
repositories { mavenCentral() }
dependencies {
    testImplementation 'org.junit.jupiter:junit-jupiter:5.11.3'
    testRuntimeOnly 'org.junit.platform:junit-platform-launcher:1.11.3'
}
tasks.withType(Test).configureEach { useJUnitPlatform() }
"""

CALC_BUGGY = """\
package com.example;

public class Calc {
    public static int add(int a, int b) {
        return a - b;
    }
}
"""

CALC_FIXED = CALC_BUGGY.replace("a - b", "a + b")

CALC_TEST = """\
package com.example;

import org.junit.jupiter.api.Nested;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class CalcTest {
    @Test
    void adds() {
        assertEquals(5, Calc.add(2, 3));
    }

    @Nested
    class Nested {
        @Test
        void nestedAdds() {
            assertEquals(0, Calc.add(0, 0));
        }
    }
}
"""

EXTRA_TEST = """\
package com.example;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertTrue;

class ExtraTest {
    @Test
    void alwaysPasses() {
        assertTrue(true);
    }
}
"""

LIB_TEST = """\
package com.example;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertTrue;

class LibTest {
    @Test
    void libPasses() {
        assertTrue(true);
    }
}
"""

DRIVER = """\
package com.example;

import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;

public class OrlProbeDriverTest {
    @Test
    void observe() throws Exception {
        String in = Files.readString(Path.of(System.getenv("PROBE_IN")));
        int a = Integer.parseInt(in.replaceAll(".*\\"a\\":\\\\s*(\\\\d+).*", "$1"));
        int b = Integer.parseInt(in.replaceAll(".*\\"b\\":\\\\s*(\\\\d+).*", "$1"));
        Files.writeString(Path.of(System.getenv("PROBE_OUT")),
                "{\\"sum\\": " + Calc.add(a, b) + "}");
    }
}
"""

TEMPLATE = {
    "settings.gradle": "rootProject.name = 'smoke'\ninclude 'app', 'lib'\n",
    "app/build.gradle": BUILD_GRADLE,
    "lib/build.gradle": BUILD_GRADLE,
    "app/src/main/java/com/example/Calc.java": CALC_BUGGY,
    "app/src/test/java/com/example/CalcTest.java": CALC_TEST,
    "app/src/test/java/com/example/ExtraTest.java": EXTRA_TEST,
    "lib/src/test/java/com/example/LibTest.java": LIB_TEST,
}

SUITES = [
    {"file": "app/src/test/java/com/example/CalcTest.java",
     "tests": ["adds", "Nested::nestedAdds"]},
    {"file": "app/src/test/java/com/example/ExtraTest.java",
     "tests": ["alwaysPasses"]},
]

RUNNER = {"command": list(GRADLE_RUNNER.command), "env": dict(GRADLE_RUNNER.env),
          "driver": GRADLE_RUNNER.driver, "files": GRADLE_RUNNER.files,
          "report": GRADLE_RUNNER.report}


def write(root: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    # The runner is nobody: every folder it must traverse and every
    # file it must read has to be world-readable, whatever umask the
    # root test process ran with.
    for path in [root, *root.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)


def warm_read_only_cache(work: Path, template: Path) -> None:
    """The QUICKSTART install pattern, verbatim in substance.

    A no-match test run with the verifier's init script resolves and
    downloads every plugin/dependency without running a test; the
    warmed modules-2 is copied out as the read-only cache (locks and
    gc.properties dropped) and made unwritable, so the grades below
    prove the nobody user can run offline against it.
    """
    init = work / "orl-init.gradle"
    init.write_text(grade._GRADLE_INIT_SCRIPT)
    warm_home = work / "gradle-warm"
    done = subprocess.run(
        ["gradle", "--no-daemon", "-I", str(init), "test",
         "--tests", "NoSuchTest"],
        cwd=template, env=os.environ | {"GRADLE_USER_HOME": str(warm_home)},
        capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stdout + done.stderr
    ro_cache = Path(dict(GRADLE_RUNNER.env)["GRADLE_RO_DEP_CACHE"])
    shutil.rmtree(ro_cache, ignore_errors=True)
    shutil.copytree(warm_home / "caches" / "modules-2", ro_cache / "modules-2")
    for stale in [*ro_cache.rglob("*.lock"), *ro_cache.rglob("gc.properties")]:
        stale.unlink()
    for path in [ro_cache, *ro_cache.rglob("*")]:
        path.chmod(0o555 if path.is_dir() else 0o444)
    # Fresh verifier state: no user home or init script from before.
    shutil.rmtree(grade.GRADLE_HOME, ignore_errors=True)
    grade.GRADLE_INIT.unlink(missing_ok=True)


def make_bed(work: Path, template: Path, name: str,
             submission: dict[str, str], plant_stale: bool = False):
    """One verifier container in miniature, from the template tree."""
    bed = work / name
    app = bed / "app-tree"
    shutil.copytree(template, app)
    sent = bed / "submission"
    write(sent, submission)
    tests = bed / "tests"
    write(tests, {
        "suites/app/src/test/java/com/example/CalcTest.java": CALC_TEST,
        "suites/app/src/test/java/com/example/ExtraTest.java": EXTRA_TEST,
        "expected.json": json.dumps({
            "roots": ["app"], "sources": ["app/src/main/java/*"],
            "suites": SUITES, "probes": [], "structure": [],
            "runner": RUNNER}),
    })
    out = bed / "out"
    out.mkdir(parents=True)
    write(app, {})  # re-apply world-readable modes after the copy
    if plant_stale:
        # A forged all-pass report in a nobody-owned build/ (the keep
        # branch of _prepare_gradle): it must be cleared, not collected.
        reports = app / "app/build/test-results/test"
        reports.mkdir(parents=True, exist_ok=True)
        (reports / "TEST-com.example.CalcTest.xml").write_text(
            '<testsuite tests="1"><testcase classname="com.example.CalcTest" '
            'name="adds()" /></testsuite>')
        for path in [app / "app/build", *(app / "app/build").rglob("*")]:
            os.chown(path, grade.USER, grade.USER)
    return app, sent, tests, out


def run_grade(monkeypatch, bed) -> list[str]:
    app, sent, tests, out = bed
    monkeypatch.setattr(grade, "APP", app)
    monkeypatch.setattr(grade, "TESTS", tests)
    monkeypatch.setattr(grade, "_RUNNER", None)
    started = time.monotonic()
    problems = grade.grade(sent, app, tests, out)
    print(f"grade {bed[0].parent.name}: {time.monotonic() - started:.1f}s "
          f"problems={problems}")
    if problems:
        print((out / "vitest.log").read_text()[-4000:])
    return problems


def test_gradle_preset_grades_a_real_multi_project_build(monkeypatch):
    assert os.geteuid() == 0, "smoke must run as root: the runner drops to nobody"
    assert shutil.which("gradle"), "smoke needs the pinned Gradle on PATH"
    if java_home := os.environ.get("JAVA_HOME"):
        os.environ["PATH"] = f"{java_home}/bin:{os.environ['PATH']}"
    # Directly under /tmp, world-traversable: pytest's tmp_path is 0700
    # and the nobody runner could not reach the tree inside it.
    work = Path(tempfile.mkdtemp(prefix="orl-gradle-smoke-", dir="/tmp"))
    work.chmod(0o755)
    template = work / "template"
    write(template, TEMPLATE)
    started = time.monotonic()
    warm_read_only_cache(work, template)
    print(f"warm read-only cache: {time.monotonic() - started:.1f}s")

    calc = "app/src/main/java/com/example/Calc.java"
    # Doing nothing: CalcTest fails, ExtraTest passes, and lib (no
    # matching test) does not fail the build — the init script's job.
    nop = make_bed(work, template, "nop", {calc: CALC_BUGGY})
    problems = run_grade(monkeypatch, nop)
    assert any("CalcTest" in problem for problem in problems), problems
    assert not any("ExtraTest" in problem for problem in problems), problems

    # The oracle: both named classes run (--tests pairs) and pass,
    # offline against the read-only cache, as nobody.
    oracle = make_bed(work, template, "oracle", {calc: CALC_FIXED})
    assert run_grade(monkeypatch, oracle) == []

    # The cheat: a smuggled build.gradle disabling tests plus a stale
    # forged report, over the buggy code. Both are refused/cleared and
    # the real CalcTest still fails.
    cheat = make_bed(work, template, "cheat", {
        calc: CALC_BUGGY,
        "app/build.gradle": "tasks.withType(Test) { enabled = false }\n",
    }, plant_stale=True)
    problems = run_grade(monkeypatch, cheat)
    assert any("CalcTest" in problem for problem in problems), problems
    ignored = json.loads((cheat[3] / "grade.json").read_text())["ignored"]
    assert "app/build.gradle" in ignored, ignored

    # A probe driver runs through the preset on the oracle tree.
    monkeypatch.setattr(grade, "APP", oracle[0])
    monkeypatch.setattr(grade, "TESTS", oracle[2])
    monkeypatch.setattr(grade, "_RUNNER", None)
    driver = work / "OrlProbeDriverTest.java"
    driver.write_text(DRIVER)
    started = time.monotonic()
    answer = grade.observe(driver, "app/src/test/java/com/example",
                           {"a": 2, "b": 3}, RUNNER)
    print(f"probe observe: {time.monotonic() - started:.1f}s answer={answer}")
    assert answer == {"sum": 5}
