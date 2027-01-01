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


def test_push_skips_an_unchanged_tree(fake_ssh, tmp_path):
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks/a.txt").write_text("same")
    fake_ssh.replies = [(0, bench.repo_digest(tmp_path) + "\n")]
    assert bench.push(tmp_path) is False
    assert fake_ssh.calls == 1  # one marker read, no rsync


def test_push_mirrors_and_records_the_digest(fake_ssh, tmp_path):
    (tmp_path / "a.txt").write_text("new")
    fake_ssh.replies = [(0, "stale\n"), (0, ""), (0, "")]
    assert bench.push(tmp_path) is True
    assert fake_ssh.calls == 3  # marker read, rsync, marker write
    assert bench.repo_digest(tmp_path) in fake_ssh.stdin


def test_repo_digest_ignores_what_the_mirror_ignores(tmp_path):
    (tmp_path / "tasks/t").mkdir(parents=True)
    (tmp_path / "tasks/t/AUTHORING.md").write_text("notes")
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence/run.json").write_text("{}")
    before = bench.repo_digest(tmp_path)
    (tmp_path / "tasks/t/AUTHORING.md").write_text("other notes")
    (tmp_path / "evidence/run.json").write_text('{"x": 1}')
    assert bench.repo_digest(tmp_path) == before
    (tmp_path / "tasks/t/solve.sh").write_text("echo hi")
    assert bench.repo_digest(tmp_path) != before


def test_wait_polls_fast_then_backs_off(fake_ssh, monkeypatch):
    sleeps = []
    monkeypatch.setattr(bench.time, "sleep", sleeps.append)
    fake_ssh.replies = [(0, "running\n")] * 4 + [(0, "exit 0\n")]
    assert bench.wait("j") == 0
    # Capped at 4 s (#82): the interval is dead time between trials.
    assert sleeps == [2.0, 4, 4, 4]


def test_repo_digest_survives_a_dangling_symlink(tmp_path):
    (tmp_path / "link").symlink_to("nowhere/at/all")
    before = bench.repo_digest(tmp_path)
    (tmp_path / "link").unlink()
    (tmp_path / "link").symlink_to("somewhere/else")
    assert bench.repo_digest(tmp_path) != before


def test_repo_digest_sees_directories(tmp_path):
    before = bench.repo_digest(tmp_path)
    (tmp_path / "empty").mkdir()
    assert bench.repo_digest(tmp_path) != before


def test_repo_digest_tells_an_empty_file_from_an_empty_directory(tmp_path):
    # Same path, same mode, same empty bytes: without the entry kind
    # in the fingerprint, replacing one with the other would skip
    # the push that mirrors the change (Greptile, PR #77).
    (tmp_path / "thing").write_text("")
    (tmp_path / "thing").chmod(0o755)
    before = bench.repo_digest(tmp_path)
    (tmp_path / "thing").unlink()
    (tmp_path / "thing").mkdir()
    (tmp_path / "thing").chmod(0o755)
    assert bench.repo_digest(tmp_path) != before


def test_local_lock_serializes_across_handles():
    import threading

    order = []
    with bench.local_lock("test-serializes"):
        def second():
            with bench.local_lock("test-serializes"):
                order.append("second")
        thread = threading.Thread(target=second)
        thread.start()
        thread.join(timeout=0.3)
        assert thread.is_alive()  # still waiting its turn
        order.append("first")
    thread.join(timeout=5)
    assert order == ["first", "second"]


def test_local_lock_windows_fallback(monkeypatch):
    # fcntl is Unix-only; on Windows the lock must go through msvcrt
    # and importing bench must not break the CLI (Greptile, PR #77).
    import sys
    import types

    calls = []
    fake = types.SimpleNamespace(
        LK_LOCK=1, LK_UNLCK=2,
        locking=lambda fd, mode, size: calls.append(mode))
    monkeypatch.setitem(sys.modules, "fcntl", None)  # import raises
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    with bench.local_lock("test-windows"):
        pass
    assert calls == [1, 2]


def _tarball(members):
    import io
    import tarfile
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _no_rsync(monkeypatch):
    monkeypatch.setattr(bench.shutil, "which", lambda _: None)


def test_fetch_without_rsync_streams_a_tarball(monkeypatch, tmp_path):
    import subprocess
    _no_rsync(monkeypatch)
    seen = {}

    def run(argv, **_):
        seen["argv"] = argv
        return subprocess.CompletedProcess(
            argv, 0, _tarball({"./output.log": "olá\n".encode(),
                               "./harbor/t1/result.json": b"{}"}), b"")

    monkeypatch.setattr(bench.subprocess, "run", run)
    bench.fetch("job-1", tmp_path / "dest")
    assert (tmp_path / "dest/output.log").read_text(encoding="utf-8") == "olá\n"
    assert (tmp_path / "dest/harbor/t1/result.json").exists()
    remote = seen["argv"][-1]
    assert "tar czf -" in remote
    assert "--exclude='harbor/*/artifacts/submission'" in remote


def test_fetch_without_rsync_refuses_a_traversing_member(monkeypatch, tmp_path):
    import subprocess
    _no_rsync(monkeypatch)
    payload = _tarball({"../escape.txt": b"pwned", "./ok.txt": b"ok"})
    monkeypatch.setattr(bench.subprocess, "run", lambda argv, **_:
                        subprocess.CompletedProcess(argv, 0, payload, b""))
    with pytest.raises(bench.BenchError):
        bench.fetch("job-1", tmp_path / "dest")
    assert not (tmp_path / "escape.txt").exists()


def test_fetch_without_rsync_reports_a_bench_failure(monkeypatch, tmp_path):
    import subprocess
    _no_rsync(monkeypatch)
    monkeypatch.setattr(bench.subprocess, "run", lambda argv, **_:
                        subprocess.CompletedProcess(argv, 2, b"", "tar: não achei".encode()))
    with pytest.raises(bench.BenchError, match="não achei"):
        bench.fetch("job-1", tmp_path / "dest")


def test_push_without_rsync_streams_exactly_the_mirrored_tree(monkeypatch, tmp_path):
    import io
    import subprocess
    import tarfile
    _no_rsync(monkeypatch)
    (tmp_path / "tasks/t").mkdir(parents=True)
    (tmp_path / "tasks/t/instruction.md").write_text("fix it")
    (tmp_path / "tasks/t/AUTHORING.md").write_text("notes")
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence/run.json").write_text("{}")
    (tmp_path / "jobs").mkdir()
    calls = []

    def run(argv, input=None, **kwargs):
        calls.append((argv, input, kwargs))
        if kwargs.get("text"):  # marker read, then marker write
            out = "stale\n" if len(calls) == 1 else ""
            return subprocess.CompletedProcess(argv, 0, out, "")
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(bench.subprocess, "run", run)
    assert bench.push(tmp_path) is True
    assert len(calls) == 3  # marker read, tar push, marker write
    argv, payload, _ = calls[1]
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
        names = tar.getnames()
    assert "tasks/t/instruction.md" in names
    assert not any("AUTHORING" in n or n.startswith(("evidence", "jobs")) for n in names)
    script = argv[-1]
    assert "rsync -a --delete" in script
    assert "--exclude=/jobs" in script and "--exclude=/evidence" in script
    assert bench.repo_digest(tmp_path) in calls[2][1]


def test_push_without_rsync_writes_no_marker_on_failure(monkeypatch, tmp_path):
    import subprocess
    _no_rsync(monkeypatch)
    (tmp_path / "a.txt").write_text("new")
    calls = []

    def run(argv, input=None, **kwargs):
        calls.append(argv)
        if kwargs.get("text"):
            return subprocess.CompletedProcess(argv, 0, "stale\n", "")
        return subprocess.CompletedProcess(argv, 1, b"", b"rsync: boom")

    monkeypatch.setattr(bench.subprocess, "run", run)
    with pytest.raises(bench.BenchError, match="boom"):
        bench.push(tmp_path)
    assert len(calls) == 2  # marker read, failed push; no marker write


def test_ssh_decodes_utf8_not_the_locale(monkeypatch):
    import subprocess
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(bench.subprocess, "run", run)
    bench.jobs("prefix-")
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace"
