import pytest

from orl.target import (CARGO_RUNNER, GO_RUNNER, GRADLE_RUNNER, MAVEN_RUNNER, ORCA,
                        PYTEST_RUNNER,
                        RUNNERS, VITEST_RUNNER, Runner, Target)

RUNNER_VARS = ("ORL_RUNNER", "ORL_RUNNER_COMMAND", "ORL_RUNNER_ENV")


@pytest.fixture(autouse=True)
def clean_runner_env(monkeypatch):
    for var in RUNNER_VARS:
        monkeypatch.delenv(var, raising=False)


def test_runner_guess_follows_the_suites():
    target = Target()
    assert target.runner_for(["tests/test_a.py", "tests/test_b.py"]) is PYTEST_RUNNER
    assert target.runner_for(["src/a.test.ts"]) is VITEST_RUNNER
    # Mixed or unknown stacks keep the historical default; configure explicitly.
    assert target.runner_for(["tests/test_a.py", "src/a.test.ts"]) is VITEST_RUNNER
    assert target.runner_for([]) is VITEST_RUNNER


def test_explicit_runner_wins_over_the_guess():
    assert Target(runner=PYTEST_RUNNER).runner_for(["src/a.test.ts"]) is PYTEST_RUNNER
    assert Target(runner=VITEST_RUNNER).runner_for(["tests/test_a.py"]) is VITEST_RUNNER


def test_presets_carry_the_placeholders_the_verifier_needs():
    for runner in (VITEST_RUNNER, PYTEST_RUNNER, ORCA.runner):
        assert "{files}" in runner.command
        assert any("{report}" in arg for arg in runner.command)
    assert "pytest" in PYTEST_RUNNER.command
    assert "--junitxml={report}" in PYTEST_RUNNER.command
    # Report file paths must stay relative to the runner cwd (/app),
    # not a nested project rootdir.
    assert "--rootdir=." in PYTEST_RUNNER.command
    assert dict(PYTEST_RUNNER.env) == {"PYTHONDONTWRITEBYTECODE": "1"}


def test_a_runner_without_placeholders_is_refused():
    with pytest.raises(ValueError, match=r"\{files\}"):
        Runner(command=("pytest", "-q"))
    with pytest.raises(ValueError, match=r"\{report\}"):
        Runner(command=("pytest", "{files}"))


def test_orca_preset_carries_its_vitest_config_and_env():
    assert "--config" in ORCA.runner.command
    assert "config/vitest.config.ts" in ORCA.runner.command
    assert dict(ORCA.runner.env) == {"ORCA_VITEST_ISOLATE_EVERY_FILE": "1"}


def test_no_runner_env_means_guess_from_the_suites():
    assert Target.from_env().runner is None


@pytest.mark.parametrize("name,preset", [("pytest", PYTEST_RUNNER), ("vitest", VITEST_RUNNER),
                                         ("PyTest", PYTEST_RUNNER)])
def test_orl_runner_picks_a_preset(monkeypatch, name, preset):
    monkeypatch.setenv("ORL_RUNNER", name)
    assert Target.from_env().runner is preset


def test_unknown_orl_runner_is_refused(monkeypatch):
    monkeypatch.setenv("ORL_RUNNER", "jest")
    with pytest.raises(ValueError, match="ORL_RUNNER"):
        Target.from_env()


def test_explicit_preset_wins_over_orl_runner(monkeypatch):
    # The scaffold CLI's --runner: even a bad ORL_RUNNER is overridden,
    # while ORL_RUNNER_COMMAND / ORL_RUNNER_ENV still layer on top.
    monkeypatch.setenv("ORL_RUNNER", "jest")
    assert Target.from_env(runner_preset="pytest").runner is PYTEST_RUNNER
    monkeypatch.setenv("ORL_RUNNER_COMMAND", "uv run pytest --junitxml={report} {files}")
    runner = Target.from_env(runner_preset="pytest").runner
    assert runner.command[:2] == ("uv", "run") and runner.env == PYTEST_RUNNER.env
    with pytest.raises(ValueError, match="--runner"):
        Target.from_env(runner_preset="jest")


def test_orl_runner_command_is_split_like_a_shell_line(monkeypatch):
    monkeypatch.setenv("ORL_RUNNER_COMMAND",
                       "python -m pytest --junitxml={report} -k 'not slow' {files}")
    runner = Target.from_env().runner
    assert runner.command == ("python", "-m", "pytest", "--junitxml={report}",
                              "-k", "not slow", "{files}")
    assert runner.env == ()


def test_custom_command_keeps_the_preset_env(monkeypatch):
    monkeypatch.setenv("ORL_RUNNER", "pytest")
    monkeypatch.setenv("ORL_RUNNER_COMMAND", "uv run pytest --junitxml={report} {files}")
    runner = Target.from_env().runner
    assert runner.command[:2] == ("uv", "run")
    assert runner.env == PYTEST_RUNNER.env


def test_orl_runner_env_replaces_the_preset_env(monkeypatch):
    monkeypatch.setenv("ORL_RUNNER", "pytest")
    monkeypatch.setenv("ORL_RUNNER_ENV", '{"PYTHONHASHSEED": "0"}')
    runner = Target.from_env().runner
    assert runner.command == PYTEST_RUNNER.command
    assert dict(runner.env) == {"PYTHONHASHSEED": "0"}


@pytest.mark.parametrize("value", ["not json", '["PYTHONHASHSEED"]', '{"PYTHONHASHSEED": 0}'])
def test_bad_orl_runner_env_is_refused(monkeypatch, value):
    monkeypatch.setenv("ORL_RUNNER_ENV", value)
    with pytest.raises(ValueError, match="ORL_RUNNER_ENV"):
        Target.from_env()


def test_unbalanced_orl_runner_command_is_refused(monkeypatch):
    monkeypatch.setenv("ORL_RUNNER_COMMAND", "pytest --junitxml={report} -k 'not slow {files}")
    with pytest.raises(ValueError, match="ORL_RUNNER_COMMAND"):
        Target.from_env()


def test_presets_name_probe_drivers_the_runner_collects():
    assert PYTEST_RUNNER.driver == "test_{id}.py"
    assert VITEST_RUNNER.driver == "{id}.test.ts"
    assert ORCA.runner.driver == "{id}.test.ts"


@pytest.mark.parametrize("driver", ["sub/test_{id}.py", "", "a/b.py"])
def test_a_driver_that_is_not_a_plain_file_name_is_refused(driver):
    with pytest.raises(ValueError, match="driver"):
        Runner(command=PYTEST_RUNNER.command, driver=driver)


def test_a_fixed_driver_name_is_allowed_for_java():
    # A Java public class must match its file name, and the author cannot
    # know a random {id}: the Maven preset's driver is a fixed name.
    assert Runner(command=PYTEST_RUNNER.command, driver="OrlProbeDriverTest.java")


@pytest.mark.parametrize("env", [(("", "1"),), (("A=B", "1"),), (("A\0B", "1"),), (("A", "1\0"),)])
def test_env_entries_a_process_cannot_take_are_refused(env):
    with pytest.raises(ValueError, match="env"):
        Runner(command=PYTEST_RUNNER.command, env=env)


def test_bad_orl_runner_env_key_names_the_variable(monkeypatch):
    monkeypatch.setenv("ORL_RUNNER_ENV", '{"A=B": "1"}')
    with pytest.raises(ValueError, match="ORL_RUNNER_ENV"):
        Target.from_env()


def test_custom_command_keeps_the_preset_driver(monkeypatch):
    monkeypatch.setenv("ORL_RUNNER", "pytest")
    monkeypatch.setenv("ORL_RUNNER_COMMAND", "uv run pytest --junitxml={report} {files}")
    assert Target.from_env().runner.driver == "test_{id}.py"


def test_runner_guess_covers_the_compiled_stacks():
    target = Target()
    assert target.runner_for(["render/render_test.go"]) is GO_RUNNER
    assert target.runner_for(["gson/src/test/java/com/google/GsonTest.java"]) is MAVEN_RUNNER
    assert target.runner_for(["crate/tests/api_test.rs"]) is CARGO_RUNNER
    # Mixed stacks keep the historical default; configure explicitly.
    assert target.runner_for(["a/b_test.go", "a/BTest.java"]) is VITEST_RUNNER
    # Cargo's conventional integration-test name, and unit suites in
    # the library root, are Rust suites too.
    assert target.runner_for(["crate/tests/api.rs"]) is CARGO_RUNNER
    assert target.runner_for(["crate/src/lib.rs"]) is CARGO_RUNNER


@pytest.mark.parametrize("name,preset", [("go", GO_RUNNER), ("maven", MAVEN_RUNNER),
                                         ("gradle", GRADLE_RUNNER),
                                         ("cargo", CARGO_RUNNER), ("Go", GO_RUNNER)])
def test_orl_runner_picks_the_compiled_presets(monkeypatch, name, preset):
    monkeypatch.setenv("ORL_RUNNER", name)
    assert Target.from_env().runner is preset


def test_compiled_presets_translate_files_and_read_reports_their_way():
    # {files} is never raw paths for these runners, and none of them
    # writes a {report} file: the modes are the contract with grade.py.
    assert (GO_RUNNER.files, GO_RUNNER.report) == ("go-packages", "stdout")
    assert (MAVEN_RUNNER.files, MAVEN_RUNNER.report) == ("java-classes", "surefire")
    assert (GRADLE_RUNNER.files, GRADLE_RUNNER.report) == ("gradle-classes", "gradle")
    assert (CARGO_RUNNER.files, CARGO_RUNNER.report) == ("cargo-targets", "stdout")
    for runner in (GO_RUNNER, MAVEN_RUNNER, GRADLE_RUNNER, CARGO_RUNNER):
        assert any("{files}" in arg for arg in runner.command)
        assert not any("{report}" in arg for arg in runner.command)
    assert GO_RUNNER.command[:3] == ("go", "test", "-json")
    assert "-Dtest={files}" in MAVEN_RUNNER.command
    # Gradle's --tests pairs come from {files} translation, after `test`.
    assert GRADLE_RUNNER.command[-2:] == ("test", "{files}")
    assert CARGO_RUNNER.command[:2] == ("cargo", "test")


def test_compiled_presets_are_offline_and_name_collectable_drivers():
    # The verifier has no network: every preset must fail loudly on a
    # cache miss instead of reaching for it, and point at the cache the
    # image build warmed (the QUICKSTART pattern).
    assert dict(GO_RUNNER.env)["GOPROXY"] == "off"
    assert dict(GO_RUNNER.env)["GOMODCACHE"] == "/opt/gomodcache"
    assert "-o" in MAVEN_RUNNER.command
    assert "-Dmaven.repo.local=/opt/m2" in MAVEN_RUNNER.command
    assert "--offline" in GRADLE_RUNNER.command
    assert "--no-daemon" in GRADLE_RUNNER.command
    # The init script the verifier writes (multi-project --tests), the
    # writable user home, and the read-only cache the image warmed.
    assert GRADLE_RUNNER.command[GRADLE_RUNNER.command.index("-I") + 1] == \
        "/tmp/orl-gradle-init.gradle"
    assert dict(GRADLE_RUNNER.env) == {
        "GRADLE_USER_HOME": "/tmp/orl-gradle-home",
        "GRADLE_RO_DEP_CACHE": "/opt/gradle-ro-cache"}
    assert "--offline" in CARGO_RUNNER.command
    assert dict(CARGO_RUNNER.env)["CARGO_HOME"] == "/opt/cargo"
    assert GO_RUNNER.driver == "probe_{id}_test.go"
    assert MAVEN_RUNNER.driver == "OrlProbeDriverTest.java"
    assert GRADLE_RUNNER.driver == "OrlProbeDriverTest.java"
    assert CARGO_RUNNER.driver == "orl_probe_{id}_test.rs"


def test_unknown_files_or_report_mode_is_refused():
    with pytest.raises(ValueError, match="files translation"):
        Runner(command=("go", "test", "{files}"), files="packages", report="stdout")
    with pytest.raises(ValueError, match="report mode"):
        Runner(command=("go", "test", "{files}"), files="go-packages", report="xml")


def test_a_stdout_or_surefire_runner_needs_no_report_placeholder():
    assert Runner(command=("go", "test", "-json", "{files}"),
                  files="go-packages", report="stdout")
    assert Runner(command=("gradle", "test", "{files}"),
                  files="gradle-classes", report="gradle")
    with pytest.raises(ValueError, match=r"\{report\}"):
        Runner(command=("go", "test", "{files}"), files="go-packages")


def test_custom_command_keeps_the_preset_modes(monkeypatch):
    # A wrapped go command (extra flags) still translates {files} to
    # packages and reports on stdout; only the argv changed.
    monkeypatch.setenv("ORL_RUNNER", "go")
    monkeypatch.setenv("ORL_RUNNER_COMMAND", "go test -json -count=1 -tags=netgo {files}")
    runner = Target.from_env().runner
    assert (runner.files, runner.report, runner.driver) == \
        ("go-packages", "stdout", "probe_{id}_test.go")
    assert runner.env == GO_RUNNER.env


def test_runner_env_replacement_keeps_the_preset_modes(monkeypatch):
    monkeypatch.setenv("ORL_RUNNER", "maven")
    monkeypatch.setenv("ORL_RUNNER_ENV", '{"MAVEN_OPTS": "-Xmx512m"}')
    runner = Target.from_env().runner
    assert (runner.files, runner.report) == ("java-classes", "surefire")
    assert dict(runner.env) == {"MAVEN_OPTS": "-Xmx512m"}


def test_every_preset_is_selectable_by_name():
    assert set(RUNNERS) == {"vitest", "pytest", "go", "maven", "gradle", "cargo"}


def test_artifact_excludes_cover_build_output():
    # A planted .class or Go test binary in the submission artifact must
    # never reach the verifier as if it were source.
    for pattern in ("*.class", "*.test", "target", "*/target", "build", "*/build",
                    ".gradle", "*/.gradle", "*/tests/*.rs"):
        assert pattern in Target().artifact_excludes


def test_custom_command_keeps_the_gradle_modes(monkeypatch):
    # A wrapped gradle command (the wrapper script, extra flags) still
    # translates {files} to --tests pairs and collects build/ XML; it
    # must keep the -I init script for multi-project builds.
    monkeypatch.setenv("ORL_RUNNER", "gradle")
    monkeypatch.setenv(
        "ORL_RUNNER_COMMAND",
        "./gradlew --offline --no-daemon -I /tmp/orl-gradle-init.gradle test {files}")
    runner = Target.from_env().runner
    assert (runner.files, runner.report, runner.driver) == \
        ("gradle-classes", "gradle", "OrlProbeDriverTest.java")
    assert runner.env == GRADLE_RUNNER.env


def test_an_embedded_files_placeholder_is_refused_for_multi_arg_modes():
    # --tests={files} would comma-join the --tests pairs into a filter
    # Gradle does not understand; refuse it where the runner is built.
    with pytest.raises(ValueError, match="standalone"):
        Runner(command=("gradle", "test", "--tests={files}"),
               files="gradle-classes", report="gradle")
    with pytest.raises(ValueError, match="standalone"):
        Runner(command=("go", "test", "-json", "./{files}"),
               files="go-packages", report="stdout")
    # java-classes is one comma-joined value, so embedding is its shape.
    assert Runner(command=("mvn", "test", "-Dtest={files}"),
                  files="java-classes", report="surefire")
