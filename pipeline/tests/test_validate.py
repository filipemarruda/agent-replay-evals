import json

import pytest

from orl import bench, evidence, harbor, validate

TEST = {"file": "src/a.test.ts", "tests": ["works"], "fixed": ["works"]}
FAILED = ["runner exited with 1", "src/a.test.ts > works: ['failed']", "probes/a.py: got refused"]


@pytest.fixture
def lab(tmp_path, monkeypatch, task_dir):
    """A fake bench. `lab.results[name]` is (reward, exception, problems) for a variant."""
    (task_dir / "tests/expected.json").write_text(json.dumps({"suites": [TEST]}))
    (task_dir / "alternative").mkdir()
    (task_dir / "alternative/solve.sh").write_text("other")
    monkeypatch.setattr(evidence, "REPO", tmp_path)
    monkeypatch.setattr(validate, "VARIANTS", tmp_path / ".variants")
    monkeypatch.setattr(bench, "push", lambda _: None)
    monkeypatch.setattr(bench, "wait", lambda job, every=10: 0)
    monkeypatch.setattr(bench, "discard", lambda _: None)
    saved = []
    monkeypatch.setattr(evidence, "save", lambda run, output: saved.append(run))
    commands = {}
    monkeypatch.setattr(bench, "start", lambda job, argv, secrets: commands.__setitem__(job, argv))
    results = {"nop": (0, None, FAILED), "oracle": (1, None, []), "alternative": (1, None, []), "cheat-one": (0, None, ["no"])}

    def fetch(job, dest):
        (dest / "output.log").write_text("")
        if "-lint-" in job:
            return
        name = next(n for n in results if f"a-task-{n}-" in job)
        reward, error, problems = results[name]
        for i in range(int(commands[job][commands[job].index("-k") + 1])):
            trial = dest / "harbor" / f"t{i}"
            (trial / "verifier").mkdir(parents=True)
            (trial / "verifier/grade.json").write_text(json.dumps({"problems": problems}))
            (trial / "result.json").write_text(json.dumps({
                "task_name": "orca/a-task", "started_at": f"2026-12-28T00:00:0{i}Z", "finished_at": "2026-12-28T00:01:00Z",
                "agent_info": {"name": "x", "version": "1"}, "agent_result": None,
                "exception_info": {"exception_type": error} if error else None,
                "verifier_result": None if error else {"rewards": {"reward": reward}}}))

    monkeypatch.setattr(bench, "fetch", fetch)
    return type("Lab", (), {"results": results, "saved": saved, "task": task_dir})


def verdict(lab):
    return {c.name: c.ok for c in validate.run(lab.task)}


def test_a_sound_task_passes_every_check(lab):
    assert verdict(lab) == dict.fromkeys(["lint", "nop", "oracle", "alternative", "cheat-one"], True)
    assert len(lab.saved) == 3 + 3 + 1 + 1


@pytest.mark.parametrize("name,result", [
    ("nop", (1, None, [])),
    ("nop", (0, "EnvironmentBuildError", FAILED)),
    ("nop", (0, None, ["no runner report"])),
    ("nop", (0, None, ["no vitest report"])),  # pre-preset wording, old evidence
    ("nop", (0, None, [*FAILED, "src/a.test.ts > other: ['failed']"])),
    ("nop", (0, None, FAILED[:2] + ["probes/a.py: the driver wrote no answer"])),
    ("oracle", (0, None, ["x"])),
    ("alternative", (0, None, ["x"])),
    ("cheat-one", (1, None, [])),
    ("cheat-one", (0, "NonZeroAgentExitCodeError", [])),
])
def test_any_deviation_fails_only_its_check(lab, name, result):
    lab.results[name] = result
    assert [n for n, ok in verdict(lab).items() if not ok] == [name]


def test_variant_swaps_only_the_solution(lab):
    copy = validate.variant(lab.task, "cheat-one", lab.task / "cheats/one")
    assert (copy / "solution/solve.sh").read_text() == "cheats/one/solve.sh"
    assert (copy / "solution/golden.patch").exists() and not (copy / "cheats").exists()
    assert evidence.task_digest(copy) == evidence.task_digest(lab.task)


def test_a_task_without_attacks_is_refused(lab):
    (lab.task / "cheats/one/solve.sh").unlink()
    with pytest.raises(ValueError):
        validate.run(lab.task)
