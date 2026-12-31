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
    monkeypatch.setattr(evidence, "EVIDENCE", tmp_path / "evidence")
    monkeypatch.setattr(validate, "VARIANTS", tmp_path / ".variants")
    pushes = []
    monkeypatch.setattr(bench, "push", pushes.append)
    monkeypatch.setattr(bench, "wait", lambda job, every=10: 0)
    monkeypatch.setattr(bench, "discard", lambda _: None)
    saved = []
    starts = []

    def save(run, output):
        # Like evidence.save: run.json plus the trial output, so a second
        # battery can read the proof back (incremental validation, #75).
        saved.append(run)
        stamp = run.started_at[:19].replace("-", "").replace(":", "") + "Z"
        folder = evidence.EVIDENCE / run.task / run.phase / f"{stamp}-{run.attempt}"
        # The fake bench reuses timestamps; real evidence never replaces a
        # run, so a re-run lands beside the first, not over it.
        suffix = 1
        while folder.exists():
            suffix += 1
            folder = folder.with_name(f"{stamp}-{run.attempt}-r{suffix}")
        (folder / "output").mkdir(parents=True)
        problems = results[run.phase.removeprefix("validate-")][2]
        (folder / "output/verifier").mkdir()
        (folder / "output/verifier/grade.json").write_text(json.dumps({"problems": problems}))
        from dataclasses import asdict
        (folder / "run.json").write_text(json.dumps(asdict(run)))

    monkeypatch.setattr(evidence, "save", save)
    commands = {}
    def start(job, argv, secrets):
        starts.append(job)
        commands[job] = argv

    monkeypatch.setattr(bench, "start", start)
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
    return type("Lab", (), {"results": results, "saved": saved, "starts": starts, "pushes": pushes, "task": task_dir})


def verdict(lab):
    return {c.name: c.ok for c in validate.run(lab.task)}


def test_a_sound_task_passes_every_check(lab):
    assert verdict(lab) == dict.fromkeys(["coupling", "lint", "nop", "oracle", "alternative", "cheat-one"], True)
    # One clean run of each gate by default (#75): nop, oracle, alternative,
    # one cheat. Repetitions are opt-in, below.
    assert len(lab.saved) == 1 + 1 + 1 + 1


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


def test_repeat_is_opt_in(lab):
    checks = validate.run(lab.task, repeat=3)
    assert all(c.ok for c in checks)
    assert len(lab.saved) == 3 + 3 + 1 + 1


def test_a_proven_battery_reruns_nothing(lab):
    verdict(lab)
    lab.starts.clear()
    lab.pushes.clear()
    checks = validate.run(lab.task)
    # The coupling gate is local and always runs; every bench check is
    # read back from evidence.
    assert all(c.ok and c.cached for c in checks if c.name != "coupling")
    assert lab.starts == [] and lab.pushes == []  # no bench contact at all


def test_force_reruns_a_proven_battery(lab):
    verdict(lab)
    lab.starts.clear()
    checks = validate.run(lab.task, force=True)
    assert all(c.ok and not c.cached for c in checks)
    assert len([j for j in lab.starts if "-lint-" not in j]) == 4


def test_editing_an_attack_reruns_only_that_check(lab):
    verdict(lab)
    lab.starts.clear()
    (lab.task / "cheats/one/solve.sh").write_text("a different attack")
    checks = {c.name: c for c in validate.run(lab.task)}
    assert checks["cheat-one"].ok and not checks["cheat-one"].cached
    assert all(checks[n].cached for n in ("nop", "oracle", "alternative"))


def test_editing_the_task_reruns_everything(lab):
    verdict(lab)
    (lab.task / "instruction.md").write_text("a different instruction")
    checks = validate.run(lab.task)
    assert all(c.ok and not c.cached for c in checks if c.name != "lint")


def test_repeat_against_one_saved_run_reruns_the_gates(lab):
    verdict(lab)
    checks = {c.name: c for c in validate.run(lab.task, repeat=3)}
    assert not checks["nop"].cached and not checks["oracle"].cached
    assert checks["alternative"].cached and checks["cheat-one"].cached
    assert checks["nop"].rewards == [0.0, 0.0, 0.0]


def test_a_cached_nop_needs_its_saved_grade(lab):
    # A bare saved 0 is not proof: if the kept grade.json no longer shows
    # exactly the fixed tests failing, nop runs again.
    verdict(lab)
    for grade in evidence.EVIDENCE.glob("a-task/validate-nop/*/output/verifier/grade.json"):
        grade.write_text(json.dumps({"problems": ["no runner report"]}))
    checks = {c.name: c for c in validate.run(lab.task)}
    assert not checks["nop"].cached and checks["oracle"].cached


def test_variant_images_are_byte_identical(lab):
    # Harbor tags images by a hash of environment/ and tests/; variants
    # reuse the built image only while those folders match byte for byte,
    # modes included (#75).
    for name, solution in (("nop", None), ("cheat-one", lab.task / "cheats/one")):
        copy = validate.variant(lab.task, name, solution)
        for folder in ("environment", "tests"):
            mine = sorted(p.relative_to(copy / folder) for p in (copy / folder).rglob("*") if p.is_file())
            theirs = sorted(p.relative_to(lab.task / folder) for p in (lab.task / folder).rglob("*") if p.is_file())
            assert mine == theirs
            for rel in mine:
                assert (copy / folder / rel).read_bytes() == (lab.task / folder / rel).read_bytes()
                assert (copy / folder / rel).stat().st_mode == (lab.task / folder / rel).stat().st_mode


def test_settings_come_from_flag_then_env(lab, monkeypatch):
    monkeypatch.setenv("ORL_VALIDATE_PARALLEL", "5")
    assert validate._setting(None, "ORL_VALIDATE_PARALLEL", 2) == 5
    assert validate._setting(3, "ORL_VALIDATE_PARALLEL", 2) == 3
    with pytest.raises(ValueError):
        validate._setting(0, "ORL_VALIDATE_PARALLEL", 2)


def test_an_unknown_check_is_refused_not_cached(lab):
    with pytest.raises(ValueError, match="unknown check"):
        validate.run(lab.task, ["nope"])


def test_editing_the_golden_patch_reruns_attacks_that_inherit_it(lab):
    # The attack folder is unchanged, but variant() copies it over the
    # original solution/: a new golden.patch is a new effective attack.
    verdict(lab)
    (lab.task / "solution/golden.patch").write_text("a different golden patch")
    checks = {c.name: c for c in validate.run(lab.task)}
    assert not checks["cheat-one"].cached and not checks["oracle"].cached
    assert checks["nop"].cached


def test_a_recent_failure_blocks_the_cache(lab):
    verdict(lab)
    lab.results["oracle"] = (0, None, ["x"])
    validate.run(lab.task, ["oracle"], force=True)  # now the latest oracle run failed
    lab.results["oracle"] = (1, None, [])
    checks = {c.name: c for c in validate.run(lab.task)}
    assert not checks["oracle"].cached and checks["oracle"].ok
    assert checks["nop"].cached


def test_failed_lint_is_never_cached_as_success(lab, monkeypatch):
    monkeypatch.setattr(bench, "wait", lambda job, every=10: 1 if "-lint-" in job else 0)
    checks = {c.name: c for c in validate.run(lab.task)}
    assert not checks["lint"].ok
    assert all(c.ok for name, c in checks.items() if name != "lint")
    # Checks are saved and proven, but lint has no proof: it runs again
    # and still fails, instead of reporting cached success.
    lab.starts.clear()
    checks = {c.name: c for c in validate.run(lab.task)}
    assert not checks["lint"].ok and not checks["lint"].cached
    assert [j for j in lab.starts if "-lint-" in j]
    assert all(c.cached for name, c in checks.items()
               if name not in ("lint", "coupling"))


def test_proof_from_another_harbor_version_does_not_count(lab):
    verdict(lab)
    for run_json in evidence.EVIDENCE.glob("a-task/*/*/run.json"):
        data = json.loads(run_json.read_text())
        data["harbor_version"] = "0.0.0-old"
        run_json.write_text(json.dumps(data))
    checks = validate.run(lab.task)
    assert all(not c.cached for c in checks if c.name not in ("lint", "coupling"))


def test_a_coupled_task_fails_before_any_bench_contact(lab):
    # #112: hidden tests referencing a golden-only symbol quarantine
    # the task locally; no bench run is spent proving it.
    (lab.task / "solution/golden.patch").write_text(
        "diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n"
        "@@ -1,1 +1,4 @@\n export function works() { return 1; }\n"
        "+export function goldenOnlyHelper() { return 2; }\n")
    suite = lab.task / "tests/suites/src/a.test.ts"
    suite.parent.mkdir(parents=True)
    suite.write_text("import { goldenOnlyHelper } from './a';\n")
    checks = validate.run(lab.task)
    assert [(c.name, c.ok) for c in checks] == [("coupling", False)]
    assert lab.starts == [] and lab.pushes == []
    # Selecting bench checks by name is not a way around the gate,
    # and naming only the gate runs just it.
    assert [c.name for c in validate.run(lab.task, ["oracle"])] == ["coupling"]
    assert [c.name for c in validate.run(lab.task, ["coupling"])] == ["coupling"]
    assert lab.starts == [] and lab.pushes == []


def test_a_cached_battery_still_runs_the_coupling_gate(lab):
    # Editing the golden patch does not change the task digest, so a
    # fully proven battery must still re-run the local gate: coupling
    # introduced after the proofs were recorded quarantines the task
    # without bench contact.
    suite = lab.task / "tests/suites/src/a.test.ts"
    suite.parent.mkdir(parents=True)
    suite.write_text("import { goldenOnlyHelper } from './a';\n")
    verdict(lab)
    (lab.task / "solution/golden.patch").write_text(
        "diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n"
        "@@ -1,1 +1,4 @@\n export function works() { return 1; }\n"
        "+export function goldenOnlyHelper() { return 2; }\n")
    lab.starts.clear()
    lab.pushes.clear()
    checks = validate.run(lab.task)
    assert [(c.name, c.ok) for c in checks] == [("coupling", False)]
    assert lab.starts == [] and lab.pushes == []
