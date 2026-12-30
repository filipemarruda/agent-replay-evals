import pytest

from orl import mine

GOOD = "a" * 40 + "\tfix(git): keep it (#1)\n\nM\tsrc/main/a.ts\nM\tsrc/main/a.test.ts\n"


def picked(text):
    return [c.commit[0] for c in mine.select(text.replace("\n\n", "\n"))]


def test_takes_a_small_tested_change():
    [found] = mine.select(GOOD)
    assert (found.kind, found.pull_request, found.sources, found.tests) == ("fix", 1, ["src/main/a.ts"], ["src/main/a.test.ts"])


@pytest.mark.parametrize("old, new", [
    ("M\tsrc/main/a.test.ts\n", ""),
    ("src/main/a.ts", "src/renderer/a.tsx"),
    ("src/main/a.ts", "native/mac/a.swift"),
    ("fix(git)", "docs(git)"),
    ("M\tsrc/main/a.ts\n", "".join(f"M\tsrc/main/{n}.ts\n" for n in range(6))),
], ids=["no test", "interface", "native", "docs", "too many files"])
def test_leaves_out(old, new):
    assert picked(GOOD.replace(old, new)) == []


def test_reads_many_commits():
    assert picked(GOOD + "\n" + GOOD.replace("a" * 40, "b" * 40)) == ["a", "b"]
