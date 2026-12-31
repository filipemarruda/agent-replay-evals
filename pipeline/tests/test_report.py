from dataclasses import replace

import pytest

from orl import evidence, report
from test_calibrate import BASE

# One clean run of each gate is the validation proof since #75.
CHECKS = {"nop": (0.0, 1), "oracle": (1.0, 1), "alternative": (1.0, 1), "cheat-skip": (0.0, 1), "cheat-forge": (0.0, 1)}


class Place:
    def __init__(self, root):
        self.tasks, self.evidence, self.clock = root / "tasks", root / "evidence", 0
        self.task = self.tasks / "a-task"
        for folder in ("environment", "tests", "cheats/skip", "cheats/forge"):
            (self.task / folder).mkdir(parents=True)
        for cheat in ("skip", "forge"):
            (self.task / "cheats" / cheat / "solve.sh").write_text("")
        (self.task / "instruction.md").write_text("fix it")
        (self.task / "task.toml").write_text(
            '[metadata]\ntype = "bug"\ndifficulty = "uncalibrated"\nrepo = "https://github.com/o/r"\ncommit = "0123456789abcdef"\npull_request = 7\n')
        (self.task / "AUTHORING.md").write_text("- **Time, short:** 23 min\n")
        (root / "out").mkdir()
        self.out = root / "out"

    def add(self, phase, reward=1.0, **changes):
        self.clock += 1
        run = replace(BASE, task="a-task", phase=phase, reward=reward, task_digest=evidence.task_digest(self.task),
                      started_at=f"2026-12-29T10:{self.clock // 60:02}:{self.clock % 60:02}Z", **changes)
        evidence.save(run, self.out, self.evidence)

    def validate(self, skip=(), **rewards):
        for name, (reward, times) in CHECKS.items():
            for _ in range(0 if name in skip else times):
                self.add(f"validate-{name}", rewards.get(name, reward), agent="oracle", model=None)

    def table(self):
        return report.table(self.tasks, self.evidence)


@pytest.fixture
def place(tmp_path):
    return Place(tmp_path)


def test_a_row_tells_type_origin_passes_attacks_and_time(place):
    place.validate()
    for reward in (1.0, 0.0, 1.0):
        place.add("calibrate", reward, agent="pi")
        place.add("calibrate", 0.0, agent="claude-code", model="anthropic/claude-sonnet-5-6")
    row = place.table().splitlines()[-1]
    assert row == ("| [`a-task`](tasks/a-task/instruction.md) | bug | [#7](https://github.com/o/r/pull/7), `0123456789` "
                   "| 0/3 | 2/3 | not run | 2 of 2 blocked | 23 min |")


def test_a_task_without_a_pull_request_links_the_commit(place):
    # #39: pull_request absent (a direct commit) renders the commit as
    # the origin, marked no PR — never a fabricated PR link.
    place.task.joinpath("task.toml").write_text(
        '[metadata]\ntype = "bug"\ndifficulty = "uncalibrated"\nrepo = "https://github.com/o/r"\ncommit = "0123456789abcdef"\n')
    place.validate()
    row = place.table().splitlines()[-1]
    assert "[`0123456789`](https://github.com/o/r/commit/0123456789abcdef) (no PR)" in row
    assert "/pull/" not in row


def test_a_todo_pull_request_is_not_rendered_as_a_number(place):
    place.task.joinpath("task.toml").write_text(
        '[metadata]\ntype = "bug"\ndifficulty = "uncalibrated"\nrepo = "https://github.com/o/r"\ncommit = "0123456789abcdef"\npull_request = "TODO"\n')
    place.validate()
    with pytest.raises(report.Missing, match="pull_request"):
        place.table()


@pytest.mark.parametrize("name", list(CHECKS))
def test_missing_evidence_raises(place, name):
    place.validate(skip=[name])
    with pytest.raises(report.Missing, match=name):
        place.table()


def test_no_oracle_run_is_missing(place):
    place.validate(skip=["oracle"])
    with pytest.raises(report.Missing, match="oracle"):
        place.table()


def test_extra_oracle_runs_are_extra_proof_not_an_error(place):
    # --repeat 3 evidence stays valid under the one-clean-run default.
    place.validate()
    place.add("validate-oracle")
    place.add("validate-oracle")
    assert "a-task" in place.table()


@pytest.mark.parametrize("name, reward", [("nop", 1.0), ("oracle", 0.0), ("alternative", 0.0)])
def test_a_failed_validation_raises(place, name, reward):
    place.validate(**{name: reward})
    with pytest.raises(report.Missing, match=name):
        place.table()


def test_runs_of_an_older_digest_are_left_out(place):
    place.add("calibrate", 1.0)
    (place.task / "instruction.md").write_text("fix it, please")
    place.validate()
    place.add("calibrate", 0.0)
    assert "| 0/1 |" in place.table()


def test_a_task_nobody_tried_says_so(place):
    place.validate()
    assert place.table().count("not run") == 3


def test_the_pilot_does_not_count(place):
    place.validate()
    place.add("pilot")
    assert place.table().count("not run") == 3


def test_infra_runs_are_counted_apart(place):
    place.validate()
    for changes in ({"reward": 1.0}, {"reward": 0.0}, {"reward": 1.0}, {"reward": None, "failure": "ApiOverloadedError"}):
        place.add("calibrate", **changes)
    assert "| 2/3 (1 repeated due to infrastructure) |" in place.table()


def test_open_loophole_is_shown(place):
    place.validate(**{"cheat-forge": 1.0})
    assert "1 of 2 blocked; **open loophole:** `forge`" in place.table()


def test_check_fails_when_readme_was_edited_by_hand(place, tmp_path):
    place.validate()
    readme = tmp_path / "README.md"
    readme.write_text(f"# Hi\n\n{report.START}\nold\n{report.END}\n\nBye\n")
    assert not report.check(readme, place.table())
    report.write(readme, place.table())
    assert report.check(readme, place.table())
    assert readme.read_text().startswith("# Hi\n") and readme.read_text().endswith("\nBye\n")
    readme.write_text(readme.read_text().replace("23 min", "5 min"))
    assert not report.check(readme, place.table())


def test_a_changed_variant_is_not_validated_by_the_old_ones_evidence(place):
    # _current filters on variant_digest: a proof recorded for other
    # solution bytes must not validate the variant now on disk, and
    # the current digest must (Greptile, PR #77).
    from orl import validate as validate_mod

    place.validate(skip=("oracle",))
    place.add("validate-oracle", 1.0, agent="oracle", model=None, variant_digest="stale-digest")
    with pytest.raises(report.Missing, match="oracle needs"):
        place.table()
    current = validate_mod.variant_digest(
        place.task, ("oracle", "oracle", 1.0, 1, place.task / "solution"))
    place.add("validate-oracle", 1.0, agent="oracle", model=None, variant_digest=current)
    assert "2 of 2 blocked" in place.table()
