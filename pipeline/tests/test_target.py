import pytest

from orl.target import ORCA, PYTEST_RUNNER, VITEST_RUNNER, Runner, Target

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


@pytest.mark.parametrize("driver", ["driver.py", "sub/test_{id}.py"])
def test_a_driver_without_a_usable_id_is_refused(driver):
    with pytest.raises(ValueError, match="driver"):
        Runner(command=PYTEST_RUNNER.command, driver=driver)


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
