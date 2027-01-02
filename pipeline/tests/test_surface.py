"""Surface rows (#111/#114): identity, counting, and snapshot guards.

The surface pairs share (agent, model) with the clean Pi + Sonnet
pair by design, so these tests pin the thing that keeps their
attempts apart — the surface label and digest in the recorded
command — and the refusals that keep a missing or changed snapshot
from being scored as the frozen row.
"""

import io
import json
import tarfile
from dataclasses import replace
from pathlib import Path

import pytest

from orl import bench, calibrate, evidence, surface
from orl.calibrate import PI_SONNET, PI_SONNET_CUSTOM, PI_SONNET_PRUNED, Stop
from orl.evidence import Run
from tests.test_calibrate import FakeBench

BASE = Run(task="t", phase="calibrate", attempt=1, agent="pi",
           model="anthropic/claude-sonnet-5-6", agent_version="1.12.0",
           harbor_version="0.32.0", task_digest="d", command=[],
           started_at="2027-01-02T10:00:00Z", finished_at="2027-01-02T10:09:00Z",
           reward=1.0, failure=None, cost_usd=0.50)


def surface_run(label="custom-surface", digest="a" * 64, **changes):
    command = ["env", "PYTHONPATH=pipeline", "uvx", "--from", "harbor==0.32.0",
               "harbor", "run", "-a", surface.IMPORT_PATH,
               "-m", "anthropic/claude-sonnet-5-6",
               "--agent-kwarg", f"surface_label={label}",
               "--agent-kwarg", f"surface_tarball={surface.tarball_path(label)}",
               "--agent-kwarg", f"surface_digest={digest}"]
    return replace(BASE, command=command, **changes)


def make_tarball(root: Path, label: str) -> Path:
    path = root / surface.tarball_path(label)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tar:
        for name, data in [("SURFACE.json", json.dumps({"label": label}).encode()),
                           ("agent/settings.json", b"{}")]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def test_surface_pairs_change_only_the_surface():
    for pair in (PI_SONNET_CUSTOM, PI_SONNET_PRUNED):
        assert pair.name == PI_SONNET.name == "pi"
        assert pair.model == PI_SONNET.model
        assert pair.version == PI_SONNET.version
        assert pair.hosts == PI_SONNET.hosts
        assert pair.secrets == PI_SONNET.secrets
        assert pair.billing == PI_SONNET.billing == "subscription"
        assert pair.reasoning_effort == PI_SONNET.reasoning_effort
        # The one declared difference besides the snapshot itself:
        # no startup network requests beyond the model host.
        assert pair.extra == [*PI_SONNET.extra, "--agent-env", "PI_OFFLINE=1"]
    assert PI_SONNET_CUSTOM.surface == "custom-surface"
    assert PI_SONNET_PRUNED.surface == "pruned-custom-surface"
    # Opt-in only: the default round is unchanged.
    assert [a.key for a in calibrate.AGENTS] == [
        "claude-code+claude-sonnet-5-6", "pi+deepseek-v4.1-flash",
        "pi+claude-sonnet-5-6"]


def test_surface_runs_match_only_their_own_pair():
    clean = replace(BASE, command=["harbor", "run", "-a", "pi",
                                   "-m", "anthropic/claude-sonnet-5-6"])
    full = surface_run()
    pruned = surface_run("pruned-custom-surface")
    assert PI_SONNET.matches(clean)
    assert not PI_SONNET.matches(full) and not PI_SONNET.matches(pruned)
    assert PI_SONNET_CUSTOM.matches(full)
    assert not PI_SONNET_CUSTOM.matches(clean)
    assert not PI_SONNET_CUSTOM.matches(pruned)
    assert PI_SONNET_PRUNED.matches(pruned)
    assert calibrate._commanded_pair(clean) == PI_SONNET.key
    assert calibrate._commanded_pair(full) == PI_SONNET_CUSTOM.key
    assert calibrate._commanded_pair(pruned) == PI_SONNET_PRUNED.key
    # Subscription billing follows the pair, not the pi harness:
    # surface costs are nominal and never charge the prepaid guard.
    assert not calibrate.is_prepaid(full)
    assert calibrate.spent([full, pruned]) == 0


def test_snapshot_marker_and_digest(tmp_path):
    path = make_tarball(tmp_path, "custom-surface")
    assert surface.marker_label(path) == "custom-surface"
    assert surface.digest_of(path) == surface.digest_of(path)
    assert len(surface.digest_of(path)) == 64
    script = surface.install_script("/tmp/orl-surface.tgz")
    assert 'cp -a /tmp/orl-surface-extract/agent "$HOME/.pi/agent"' in script
    assert "test -f /tmp/orl-surface-extract/agent/settings.json" in script
    # The uploaded tarball may be root-owned in the container; its
    # cleanup is best-effort and must not fail a landed install.
    assert script.endswith("rm -f /tmp/orl-surface.tgz || true")


def _surface_bench(monkeypatch, tmp_path, outcomes):
    """FakeBench, with Harbor recording the agent name as pi."""
    fake = FakeBench(monkeypatch, tmp_path, outcomes)
    fetch = fake.fetch

    def fetch_as_pi(job, dest):
        fetch(job, dest)
        result = dest / "harbor/a-task__1/result.json"
        data = json.loads(result.read_text())
        data["agent_info"]["name"] = "pi"  # PiSurface.name() inherits "pi"
        result.write_text(json.dumps(data))

    monkeypatch.setattr(bench, "fetch", fetch_as_pi)
    monkeypatch.setattr(evidence, "REPO", tmp_path)
    return fake


def test_surface_attempt_records_label_and_digest(monkeypatch, tmp_path):
    make_tarball(tmp_path, "custom-surface")
    fake = _surface_bench(monkeypatch, tmp_path, [{}])
    calibrate.run([fake.task], 1, agents=[PI_SONNET_CUSTOM])
    (run,) = evidence.load_all(evidence.EVIDENCE)
    assert PI_SONNET_CUSTOM.matches(run)
    assert run.command[:2] == ["env", "PYTHONPATH=pipeline"]
    assert surface.IMPORT_PATH in run.command
    digest = surface.digest_of(tmp_path / surface.tarball_path("custom-surface"))
    assert f"surface_digest={digest}" in run.command
    # Counted separately from the clean pair: a clean round on the
    # same task still owes its own attempt.
    assert not PI_SONNET.matches(run)


def test_missing_snapshot_stops_before_spending(monkeypatch, tmp_path):
    fake = _surface_bench(monkeypatch, tmp_path, [{}])
    with pytest.raises(Stop, match="no frozen snapshot"):
        calibrate.run([fake.task], 1, agents=[PI_SONNET_CUSTOM])
    assert fake.secrets == [] and fake.outcomes == [{}]


def test_changed_snapshot_is_a_new_row_not_a_resume(monkeypatch, tmp_path):
    path = make_tarball(tmp_path, "custom-surface")
    fake = _surface_bench(monkeypatch, tmp_path, [{}, {}])
    calibrate.run([fake.task], 1, agents=[PI_SONNET_CUSTOM])
    # The surface changed after freezing: topping up to 2 attempts
    # would blend two snapshots into one row.
    with tarfile.open(path, "w:gz") as tar:
        data = json.dumps({"label": "custom-surface", "v": 2}).encode()
        info = tarfile.TarInfo("SURFACE.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(Stop, match="different surface snapshot"):
        calibrate.run([fake.task], 2, agents=[PI_SONNET_CUSTOM])
    assert len(fake.secrets) == 1  # nothing more spent
