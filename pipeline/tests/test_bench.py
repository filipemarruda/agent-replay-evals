import pytest

from orl import bench


def test_secret_values_never_reach_argv(fake_ssh):
    bench.start("j", ["harbor", "run"], {"K": "s3cr3t"})
    assert "s3cr3t" not in " ".join(fake_ssh.argv)
    assert "s3cr3t" in fake_ssh.stdin


def test_a_failed_start_does_not_show_the_secret(fake_ssh):
    fake_ssh.replies = [(1, "")]
    with pytest.raises(bench.BenchError) as error:
        bench.start("j", ["harbor", "run"], {"K": "s3cr3t"})
    assert "s3cr3t" not in str(error.value)


def test_a_job_name_cannot_carry_shell(fake_ssh):
    with pytest.raises(ValueError):
        bench.start("j; rm -rf /", ["true"], {})
    assert fake_ssh.calls == 0


def test_wait_survives_a_dropped_connection(fake_ssh):
    fake_ssh.replies = [(0, "running\n"), (255, ""), (0, "exit 3\n")]
    assert bench.wait("j") == 3


def test_wait_reports_a_job_that_died_without_an_exit_code(fake_ssh):
    fake_ssh.replies = [(0, "gone\n")]
    with pytest.raises(bench.BenchError):
        bench.wait("j")


def test_lists_the_jobs_of_a_prefix(fake_ssh):
    fake_ssh.replies = [(0, "a-task-pi-1\na-task-pi-2\nother-1\n")]
    assert bench.jobs("a-task-pi-") == ["a-task-pi-1", "a-task-pi-2"]
