"""Writes the README's table from the saved runs. No number is typed by hand."""

import re
import sys
import tomllib
from pathlib import Path

from orl import evidence
from orl.calibrate import AGENTS, classify
from orl.evidence import Run
from orl.validate import REPEAT

START, END = "<!-- tabela gerada por `python -m orl.report --write` -->", "<!-- fim da tabela -->"
README = evidence.REPO / "README.md"


class Missing(Exception):
    pass


def _validated(task: Path, runs: list[Run], name: str, expected: float, times: int) -> None:
    rewards = [r.reward for r in runs if r.phase == f"validate-{name}" and not r.failure]
    if len(rewards) < times or set(rewards) != {expected}:
        raise Missing(f"{task.name}: {name} needs {times} runs with {expected:g} on the current task, found {rewards}")


def _attacks(task: Path, runs: list[Run]) -> str:
    names = sorted(p.parent.name for p in task.glob("cheats/*/solve.sh"))
    still_open = []
    for name in names:
        rewards = [r.reward for r in runs if r.phase == f"validate-cheat-{name}" and not r.failure]
        if not rewards:
            raise Missing(f"{task.name}: cheat-{name} was never tried on the current task")
        if any(rewards):
            still_open.append(f"`{name}`")
    text = f"{len(names) - len(still_open)} de {len(names)} barrados"
    return f"{text}; **brecha aberta:** {', '.join(still_open)}" if still_open else text


def _passes(runs: list[Run], agent: str) -> str:
    results = [classify(r) for r in runs if r.phase == "calibrate" and r.agent == agent]
    infra = results.count("infra")
    graded = len(results) - infra
    text = f"{results.count('pass')}/{graded}" if graded else "não executada"
    return f"{text} ({infra} repetida{'s' if infra > 1 else ''} por infraestrutura)" if infra else text


def _row(task: Path, every: list[Run]) -> str:
    digest = evidence.task_digest(task)
    runs = [r for r in every if r.task == task.name and r.task_digest == digest]
    _validated(task, runs, "nop", 0.0, REPEAT)
    _validated(task, runs, "oracle", 1.0, REPEAT)
    _validated(task, runs, "alternative", 1.0, 1)
    meta = tomllib.loads((task / "task.toml").read_text())["metadata"]
    time = re.search(r"^- \*\*Time, short:\*\* (.+)$", (task / "AUTHORING.md").read_text(), re.M)
    if not time:
        raise Missing(f"{task.name}: AUTHORING.md has no `Time, short`")
    number = meta["pull_request"]
    cells = [f"[`{task.name}`](tasks/{task.name}/instruction.md)", meta["type"],
             f"[#{number}]({meta['repo']}/pull/{number}), `{meta['commit'][:10]}`",
             *(_passes(runs, a.name) for a in AGENTS), _attacks(task, runs), time[1]]
    return f"| {' | '.join(cells)} |"


def table(tasks: Path, root: Path) -> str:
    every = evidence.load_all(root)
    head = ["Tarefa", "Tipo", "Origem", *(f"`{a.name}` ({a.model.split('/')[-1]})" for a in AGENTS), "Ataques", "Autoria"]
    rows = [_row(p.parent, every) for p in sorted(tasks.glob("*/task.toml"))]
    return "\n".join([f"| {' | '.join(head)} |", "|" + "---|" * len(head), *rows])


def _filled(readme: Path, text: str) -> str:
    before, rest = readme.read_text().split(START)
    return f"{before}{START}\n{text}\n{END}{rest.split(END)[1]}"


def write(readme: Path, text: str) -> None:
    readme.write_text(_filled(readme, text))


def check(readme: Path, text: str) -> bool:
    return readme.read_text() == _filled(readme, text)


def main() -> None:
    if sys.argv[1:] not in (["--write"], ["--check"]):
        sys.exit("usage: python -m orl.report --write | --check")
    try:
        text = table(evidence.REPO / "tasks", evidence.EVIDENCE)
    except Missing as missing:
        sys.exit(str(missing))
    if sys.argv[1] == "--write":
        write(README, text)
    elif not check(README, text):
        sys.exit("README.md does not match the evidence; run `python -m orl.report --write`")


if __name__ == "__main__":
    main()
