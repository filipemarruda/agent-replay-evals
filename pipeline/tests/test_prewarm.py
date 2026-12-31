"""Prewarm (#83): images built/warmed before a round, off the attempts' clock.

The bench is faked: a started job's tag decides whether its fetched
output.log reports ``built`` or ``cached``, or the job fails. No Docker,
no bench, no quota.
"""

import json
import os
import subprocess
import threading
import time

import pytest

from orl import bench, calibrate, cli, evidence, prewarm
from orl.calibrate import PI, Stop

TOML = """
[environment]
build_timeout_sec = 900

[verifier.environment]
build_timeout_sec = 600
"""


def make_task(tmp_path, name="a-task", *, environment="FROM base\n", tests="FROM base\nCOPY . /tests\n",
              toml=TOML):
    task = tmp_path / "tasks" / name
    (task / "environment").mkdir(parents=True, exist_ok=True)
    (task / "tests").mkdir(parents=True, exist_ok=True)
    (task / "environment/Dockerfile").write_text(environment)
    (task / "tests/Dockerfile").write_text(tests)
    (task / "instruction.md").write_text("fix it")
    (task / "task.toml").write_text(toml)
    return task


class FakeBench:
    """Stands for the bench: prewarm jobs report by tag; attempt jobs leave a trial."""

    def __init__(self, monkeypatch, tmp_path, *, cached=(), failing=(), delay=0.0):
        self.cached, self.failing, self.delay = set(cached), set(failing), delay
        self.jobs, self.order, self.pushes, self.measures = {}, [], 0, []
        self.concurrent = self.max_concurrent = 0
        self.lock = threading.Lock()
        monkeypatch.setattr(evidence, "EVIDENCE", tmp_path / "evidence")
        for name in ("push", "start", "wait", "fetch", "discard"):
            monkeypatch.setattr(bench, name, getattr(self, name))

    def push(self, repo):
        self.pushes += 1

    def start(self, job, argv, secrets, measure=False):
        assert secrets == {} or job.startswith("a-task-")  # builds carry no secrets
        self.jobs[job] = (argv, measure)
        self.order.append(job)
        self.measures.append(measure)

    def wait(self, job, every=10):
        with self.lock:
            self.concurrent += 1
            self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            if self.delay:
                time.sleep(self.delay)
        finally:
            with self.lock:
                self.concurrent -= 1
        argv, _measure = self.jobs[job]
        return 1 if job.startswith("prewarm-") and argv[4] in self.failing else 0

    def fetch(self, job, dest):
        dest.mkdir(parents=True, exist_ok=True)
        argv, _measure = self.jobs[job]
        if job.startswith("prewarm-"):
            tag = argv[4]
            status = "cached" if tag in self.cached else "built"
            log = f"docker build noise\norl-prewarm {status} {tag}\n"
            if tag in self.failing:
                log = "Step 3/5 : RUN install\nthe install exploded\n"
            (dest / "output.log").write_text(log)
            return
        trial = dest / "harbor/a-task__1"
        trial.mkdir(parents=True)
        (trial / "result.json").write_text(json.dumps({
            "task_name": "orca/a-task", "started_at": "2026-12-30T10:00:00Z",
            "finished_at": "2026-12-30T10:01:00Z", "exception_info": None,
            "agent_info": {"name": "pi", "version": "1",
                           "model_info": {"name": "deepseek-v4.1-flash", "provider": "radius"}},
            "agent_result": {"cost_usd": 0.1},
            "verifier_result": {"rewards": {"reward": 1.0}}}))

    def discard(self, job):
        del self.jobs[job]


def tags(task):
    return {image.kind: image.tag for image in prewarm.plan([task])}


def test_plan_tags_images_by_folder_digest(tmp_path):
    task = make_task(tmp_path)
    before = tags(task)
    assert tags(task) == before  # unchanged folders: same tags, a no-op check
    assert before["environment"].startswith("orl-prewarm/environment:")
    assert before["verifier"].startswith("orl-prewarm/verifier:")

    (task / "tests/expected.json").write_text("{}")  # verifier content changed
    changed = tags(task)
    assert changed["verifier"] != before["verifier"]  # rebuild + rewarm
    assert changed["environment"] == before["environment"]

    (task / "environment/extra.txt").write_text("x")
    assert tags(task)["environment"] != before["environment"]


def test_an_added_empty_directory_changes_the_digest(tmp_path):
    # COPY . /tests would put the empty directory in the image, so the
    # tag must move even though no file changed.
    task = make_task(tmp_path)
    before = tags(task)
    (task / "tests/empty").mkdir()
    assert tags(task)["verifier"] != before["verifier"]


def test_builds_both_images_and_reports_setup_separately(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    fake = FakeBench(monkeypatch, tmp_path)
    report = prewarm.warm([task])
    assert [r.status for r in report.results] == ["built", "built"]
    assert [r.image.kind for r in report.results] == ["environment", "verifier"]
    assert fake.pushes == 1 and fake.jobs == {}
    text = str(report)
    assert "prewarm setup (not attempt time): 2 image(s), 2 built, 0 cached" in text
    assert "build/warmup" in text and "a-task" in text
    # Shared lock, never a measured attempt's exclusive one.
    assert fake.measures == [False, False]


def test_the_generated_command_builds_the_task_folders_with_their_timeouts(tmp_path):
    task = make_task(tmp_path)
    images = {image.kind: image for image in prewarm.plan([task])}
    environment = prewarm.command(images["environment"])
    verifier = prewarm.command(images["verifier"])
    assert environment[3:] == ["orl-prewarm", images["environment"].tag,
                               "tasks/a-task/environment/Dockerfile",
                               "tasks/a-task/environment", "900"]
    assert verifier[3:] == ["orl-prewarm", images["verifier"].tag,
                            "tasks/a-task/tests/Dockerfile", "tasks/a-task/tests", "600"]
    script = environment[2]
    # Existing tag (same digest) is a no-op; anything else builds. The
    # verifier build is what runs grade.py --warm-cache inside the image.
    assert 'docker image inspect "$tag"' in script
    assert 'timeout "$limit" docker build --tag "$tag"' in script


def test_an_unchanged_image_is_a_cached_no_op(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    fake = FakeBench(monkeypatch, tmp_path, cached=set(tags(task).values()))
    report = prewarm.warm([task])
    assert [r.status for r in report.results] == ["cached", "cached"]
    assert "0 built, 2 cached" in str(report)
    assert "0s build/warmup" in str(report)


def test_a_changed_digest_rebuilds_only_the_changed_image(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    warm_tags = set(tags(task).values())
    (task / "tests/Dockerfile").write_text("FROM base\nCOPY . /tests\nRUN warm\n")
    FakeBench(monkeypatch, tmp_path, cached=warm_tags)
    report = prewarm.warm([task])
    assert {r.image.kind: r.status for r in report.results} == {
        "environment": "cached", "verifier": "built"}


def test_tasks_sharing_folder_content_share_one_build(monkeypatch, tmp_path):
    one = make_task(tmp_path, "one")
    two = make_task(tmp_path, "two")  # identical environment/ and tests/
    fake = FakeBench(monkeypatch, tmp_path)
    report = prewarm.warm([one, two, one])
    assert len(report.results) == 2 and len(fake.order) == 2
    assert all(r.image.tasks == ("one", "two") for r in report.results)
    assert "one,two" in str(report)


def test_a_failed_build_stops_new_builds_and_fails_loudly(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    failing = {tags(task)["environment"]}
    fake = FakeBench(monkeypatch, tmp_path, failing=failing)
    with pytest.raises(prewarm.PrewarmError, match="the install exploded"):
        prewarm.warm([task], parallel=1)
    # The verifier build never started: failure is a pre-flight, not a
    # mid-round surprise, and the failed job was still discarded.
    assert len(fake.order) == 1 and fake.jobs == {}


def test_build_parallelism_is_bounded_and_configurable(monkeypatch, tmp_path):
    tasks = [make_task(tmp_path, f"task-{i}", environment=f"FROM base-{i}\n",
                       tests=f"FROM base-{i}\nCOPY . /tests\n") for i in range(3)]
    fake = FakeBench(monkeypatch, tmp_path, delay=0.05)
    report = prewarm.warm(tasks, parallel=2)
    assert len(report.results) == 6
    assert fake.max_concurrent == 2


@pytest.mark.parametrize("parallel,env", [(0, None), (None, "0"), (None, "many")])
def test_bad_parallelism_is_refused_before_the_bench(monkeypatch, tmp_path, parallel, env):
    task = make_task(tmp_path)
    fake = FakeBench(monkeypatch, tmp_path)
    if env is not None:
        monkeypatch.setenv("ORL_PREWARM_PARALLEL", env)
    with pytest.raises(ValueError, match="(?i)parallel"):
        prewarm.warm([task], parallel=parallel)
    assert fake.pushes == 0 and fake.order == []


def test_parallelism_comes_from_the_environment(monkeypatch, tmp_path):
    tasks = [make_task(tmp_path, f"task-{i}", environment=f"FROM base-{i}\n",
                       tests=f"FROM base-{i}\nCOPY . /tests\n") for i in range(2)]
    fake = FakeBench(monkeypatch, tmp_path, delay=0.05)
    monkeypatch.setenv("ORL_PREWARM_PARALLEL", "1")
    prewarm.warm(tasks)
    assert fake.max_concurrent == 1


def test_a_missing_dockerfile_fails_before_any_bench_contact(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    (task / "tests/Dockerfile").unlink()
    fake = FakeBench(monkeypatch, tmp_path)
    with pytest.raises(prewarm.PrewarmError, match=r"a-task/tests/Dockerfile"):
        prewarm.warm([task])
    assert fake.pushes == 0 and fake.order == []


def test_a_broken_task_toml_fails_the_preflight(tmp_path):
    task = make_task(tmp_path, toml="[environment\n")
    with pytest.raises(prewarm.PrewarmError, match="task.toml"):
        prewarm.plan([task])
    task = make_task(tmp_path / "b", toml='[environment]\nbuild_timeout_sec = "soon"\n')
    with pytest.raises(prewarm.PrewarmError, match="build_timeout_sec"):
        prewarm.plan([task])


def test_standalone_command_via_the_cli(monkeypatch, tmp_path, capsys):
    task = make_task(tmp_path)
    FakeBench(monkeypatch, tmp_path)
    monkeypatch.setattr(evidence, "REPO", tmp_path)
    cli.main(["prewarm", "a-task", "--parallel", "1"])
    out = capsys.readouterr().out
    assert "prewarm setup (not attempt time)" in out
    cli.main(["--help"])
    assert "prewarm" in capsys.readouterr().out


def test_standalone_failure_exits_nonzero(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    FakeBench(monkeypatch, tmp_path, failing=set(tags(task).values()))
    monkeypatch.setattr(evidence, "REPO", tmp_path)
    with pytest.raises(SystemExit, match="prewarm failed"):
        prewarm.main(["a-task"])


def calibrate_fake(monkeypatch, tmp_path, **kwargs):
    task = make_task(tmp_path)
    fake = FakeBench(monkeypatch, tmp_path, **kwargs)
    monkeypatch.setattr(bench, "jobs", lambda prefix: [])
    monkeypatch.setattr(calibrate, "containers", lambda: "")
    monkeypatch.setattr(calibrate, "host_memory_kb", lambda: calibrate.MIN_HOST_KB)
    vault_calls = []
    monkeypatch.setattr(calibrate, "vault",
                        lambda name: vault_calls.append(name) or "secret-value")
    return task, fake, vault_calls


def test_calibrate_prewarm_builds_everything_before_the_first_attempt(
        monkeypatch, tmp_path, capsys):
    task, fake, _vault = calibrate_fake(monkeypatch, tmp_path)
    calibrate.run([task], 1, agents=[PI], prewarm_first=True)
    assert [job.split("-")[0] for job in fake.order] == ["prewarm", "prewarm", "a"]
    out = capsys.readouterr().out
    # Setup and attempt time are separate lines, setup first.
    assert out.index("prewarm setup (not attempt time)") < out.index("a-task")
    assert "1/1 pass" in out


def test_a_failed_prewarm_aborts_calibration_before_any_quota(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    _task, fake, vault_calls = calibrate_fake(
        monkeypatch, tmp_path, failing=set(tags(task).values()))
    with pytest.raises(Stop, match="prewarm failed, no attempt started"):
        calibrate.run([task], 1, agents=[PI], prewarm_first=True, prewarm_parallel=1)
    assert vault_calls == []  # no credential read, no attempt, no quota
    assert all(job.startswith("prewarm-") for job in fake.order)
    assert evidence.load_all(evidence.EVIDENCE) == []


def test_duplicate_task_names_from_different_roots_are_refused(tmp_path):
    one = make_task(tmp_path, "same")
    two = make_task(tmp_path / "elsewhere", "same", environment="FROM other\n")
    with pytest.raises(prewarm.PrewarmError, match="duplicate task name"):
        prewarm.plan([one, two])


def run_script(tmp_path, *, inspect_code, build_code=0):
    """Executes the generated bench script with fake docker/timeout on PATH."""
    task = make_task(tmp_path)
    image = prewarm.plan([task])[0]
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls.log"
    (bindir / "docker").write_text(
        "#!/bin/sh\n"
        f'echo "docker $@" >> {calls}\n'
        f'case "$1 $2" in "image inspect") exit {inspect_code};; esac\n'
        f"exit {build_code}\n")
    (bindir / "timeout").write_text(
        "#!/bin/sh\n"
        f'echo "timeout $@" >> {calls}\n'
        'limit=$1; shift; exec "$@"\n')
    for fake in ("docker", "timeout"):
        (bindir / fake).chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    done = subprocess.run(prewarm.command(image), capture_output=True, text=True, env=env)
    return image, done, calls.read_text() if calls.exists() else ""


def test_the_script_reports_cached_without_building(tmp_path):
    image, done, calls = run_script(tmp_path, inspect_code=0)
    assert done.returncode == 0
    assert done.stdout.strip() == f"orl-prewarm cached {image.tag}"
    assert "docker build" not in calls and "timeout" not in calls


def test_the_script_builds_a_missing_image_under_the_timeout(tmp_path):
    image, done, calls = run_script(tmp_path, inspect_code=1)
    assert done.returncode == 0
    assert done.stdout.strip() == f"orl-prewarm built {image.tag}"
    assert f"timeout {image.timeout} docker build --tag {image.tag} " \
           f"--file {image.context}/Dockerfile {image.context}" in calls


def test_the_script_fails_loudly_when_the_build_fails(tmp_path):
    _image, done, _calls = run_script(tmp_path, inspect_code=1, build_code=3)
    assert done.returncode == 3
    assert "orl-prewarm built" not in done.stdout


def test_a_failed_fetch_keeps_the_job_and_its_build_log(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    fake = FakeBench(monkeypatch, tmp_path)
    discarded = []
    monkeypatch.setattr(bench, "discard", discarded.append)

    def fetch(job, dest):
        raise bench.BenchError("connection lost")

    monkeypatch.setattr(bench, "fetch", fetch)
    with pytest.raises(prewarm.PrewarmError, match="connection lost"):
        prewarm.warm([task], parallel=1)
    assert discarded == [] and fake.jobs  # still on the bench to inspect


def test_directory_modes_and_symlink_targets_move_the_digest(tmp_path):
    task = make_task(tmp_path)
    (task / "tests/data").mkdir()
    (task / "tests/data/a.txt").write_text("same")
    (task / "tests/data/b.txt").write_text("same")
    (task / "tests/link.txt").symlink_to("data/a.txt")
    (task / "tests/data").chmod(0o755)
    before = tags(task)
    (task / "tests/data").chmod(0o700)
    assert tags(task)["verifier"] != before["verifier"]
    (task / "tests/data").chmod(0o755)
    (task / "tests/link.txt").unlink()
    (task / "tests/link.txt").symlink_to("data/b.txt")  # same bytes, new target
    assert tags(task)["verifier"] != before["verifier"]


def test_editing_a_task_during_the_push_fails_the_preflight(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    fake = FakeBench(monkeypatch, tmp_path)
    push = fake.push

    def edit_during_push(repo):
        push(repo)
        (task / "tests/Dockerfile").write_text("FROM changed\n")

    monkeypatch.setattr(bench, "push", edit_during_push)
    with pytest.raises(prewarm.PrewarmError, match="changed while prewarming"):
        prewarm.warm([task])
    assert fake.order == []  # no build ran against a stale plan


def test_a_failed_mirror_is_a_clean_prewarm_failure(monkeypatch, tmp_path):
    task = make_task(tmp_path)
    fake = FakeBench(monkeypatch, tmp_path)

    def push(repo):
        raise bench.BenchError("rsync connection refused")

    monkeypatch.setattr(bench, "push", push)
    with pytest.raises(prewarm.PrewarmError, match="could not mirror.*connection refused"):
        prewarm.warm([task])
    assert fake.order == []  # no build started against an unmirrored bench
