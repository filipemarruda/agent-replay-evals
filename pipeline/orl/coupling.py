"""Refuses a task whose hidden tests reference golden-only symbols (#112).

The batch-2 Same-Wall Check quarantined tasks whose hidden tests were
coupled to names only the golden patch introduces: an agent that fixes
the bug a different way fails because it did not guess the golden
patch's internal names, so the task measures name-guessing, not
engineering. The alternative-solution gate cannot catch that on its
own — a restructured-oracle alternative shares the names by
construction. This gate can, lexically and before any bench spend:

- the golden patch's added lines define names (definition-shaped
  lines: functions, classes, types, exported/top-level bindings,
  methods) that the parent side of the same file's hunks — context and
  removed lines — does not already provide;
- the hidden tests (``tests/suites/`` plus the probe/structure
  scripts ``tests/expected.json`` names) reference such a name;
- and the instruction does not declare the name, which would make it
  a stated requirement an agent can legitimately be held to.

A reference the author can justify — the parent provides the name
elsewhere in the tree, outside the patch hunks this check can see —
goes in ``coupling-allowlist.json`` at the task root, symbol to
reason. The reason is required and stale entries fail: an allowlist
nobody prunes becomes a blanket bypass. An ``alternative/`` that
applies the golden patch is also refused: it is not a second
solution and proves nothing.

Honest limits: this is a lexical check over definition-shaped lines,
not a type checker or a whole-parent-tree index. It cannot see
coupling through re-exports or renamed imports, dynamic access
(``obj["newHelper"]``), names built from strings, or behaviour-only
coupling (exact error text, ordering, internal state shape), a name
mentioned in the instruction only to forbid it (any mention reads as
declared), or a reference hiding in a trailing comment — and a
name the parent provides in a file the golden patch never touches
needs the allowlist, because the parent tree is not in the task
folder. The human Same-Wall Check remains the backstop for all of
that; this gate only makes the common, mechanical case fail early.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

_NAME = r"[A-Za-z_$][A-Za-z0-9_$]*"
# Definition-shaped lines, matched against the line with its leading
# whitespace kept: several patterns require top level (no indent) so a
# local variable inside a function body is not an "introduced symbol"
# the tests could be coupled to. Exported bindings count at any
# indent a formatter might produce inside a namespace/module block.
_DEFINITIONS = [
    # JS/TS declarations; exported ones count at any indent a
    # namespace/module block might produce, unexported at top level.
    re.compile(rf"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
               rf"(?:async\s+)?function\*?\s+({_NAME})", re.M),
    re.compile(rf"^\s*(?:export\s+)?(?:declare\s+)?(?:abstract\s+)?"
               rf"(?:class|interface|enum|namespace|record|trait|struct)\s+({_NAME})", re.M),
    # Java/C# type declarations carry access modifiers.
    re.compile(rf"^\s*(?:(?:public|private|protected|internal|sealed|abstract|"
               rf"final|static)\s+)+(?:class|interface|enum|record|struct)\s+({_NAME})", re.M),
    re.compile(rf"^\s*(?:export\s+)?(?:declare\s+)?type\s+({_NAME})\s*[=<]", re.M),
    re.compile(rf"^\s*export\s+(?:declare\s+)?(?:const|let|var)\s+({_NAME})\s*[:=]", re.M),
    re.compile(rf"^(?:const|let|var)\s+({_NAME})\s*[:=]", re.M),
    # A method definition: indented name, argument list, body brace on
    # the same line. A call ends in `);`, so it does not match.
    re.compile(rf"^\s+(?:(?:public|private|protected|static|async|override|"
               rf"readonly|abstract|final|get|set)\s+)*({_NAME})\s*"
               rf"\([^)]*\)\s*(?::\s*[^{{;]+)?\{{", re.M),
    # A declaration-only member (TS interface / abstract class): a
    # return-type annotation and a semicolon instead of a body. A
    # plain call has no `: Type;` tail, so it does not match.
    re.compile(rf"^\s+(?:(?:public|private|protected|static|async|override|"
               rf"readonly|abstract|get|set)\s+)*({_NAME})\s*"
               rf"\([^)]*\)\s*:\s*[^{{;]+;", re.M),
    # A Java/C#-shaped method: optional modifiers, a return type
    # (primitive, void, or capitalised/generic), then the name. The
    # return type is what separates a package-private method from a
    # call; `return foo() {` and friends are not valid declarations.
    re.compile(rf"^\s+(?:(?:public|private|protected|static|async|override|"
               rf"readonly|abstract|final|virtual|sealed|internal|synchronized)\s+)*"
               rf"(?:void|boolean|byte|short|int|long|float|double|char|"
               rf"[A-Z][\w]*(?:<[^>]*>)?(?:\[\])?)\s+({_NAME})\s*"
               rf"\([^)]*\)\s*(?:throws\s+[\w, ]+)?(?:\{{|;)", re.M),
    # Python, top level and methods alike: an indented `def` is a
    # method a hidden test can call on an instance.
    re.compile(rf"^\s*(?:async\s+)?def\s+({_NAME})", re.M),
    re.compile(rf"^\s*class\s+({_NAME})", re.M),
    re.compile(rf"^({_NAME})\s*(?::[^=]+)?=(?!=)", re.M),
    # Go.
    re.compile(rf"^func\s+(?:\([^)]*\)\s+)?({_NAME})", re.M),
    re.compile(rf"^type\s+({_NAME})\s", re.M),
    re.compile(rf"^(?:var|const)\s+({_NAME})\s", re.M),
    # Rust, top level and impl-block methods alike.
    re.compile(rf"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+({_NAME})", re.M),
    re.compile(rf"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type|const|static)\s+({_NAME})", re.M),
]
# Words the method patterns would otherwise read as definitions.
_NOT_METHODS = frozenset({
    "if", "for", "while", "switch", "catch", "return", "else", "do",
    "constructor",  # every class has one; tests cannot couple to it
})
# Names a parent-side import provides to the agent, in the shapes the
# scaffolded stacks use. Only used for the parent side of the patch:
# a name the parent already imports exists in the parent tree.
_IMPORTS = [
    re.compile(rf"^\s*import\s+{{([^}}]+)}}", re.M),
    re.compile(rf"^\s*import\s+({_NAME})\s*(?:,|from)", re.M),
    re.compile(rf"^\s*from\s+[\w.]+\s+import\s+\(?([^)]+)\)?", re.M),
    re.compile(rf"^\s*(?:const|let|var)\s+{{([^}}]+)}}\s*=\s*require\(", re.M),
]


@dataclass(frozen=True)
class Finding:
    symbol: str
    defined_in: str  # file in the golden patch that introduces it
    referenced_in: str  # hidden-test file that references it

    def __str__(self) -> str:
        return (f"{self.referenced_in} references {self.symbol!r}, which only "
                f"the golden patch introduces ({self.defined_in}); declare it "
                f"in instruction.md, decouple the test, or allowlist it with "
                f"a reason in coupling-allowlist.json")


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    allowed: list[tuple[str, str]] = field(default_factory=list)
    stale_allowlist: list[str] = field(default_factory=list)
    alternative_applies_golden: bool = False
    checked: bool = True  # False when there is no golden.patch to check

    @property
    def ok(self) -> bool:
        return (not self.findings and not self.stale_allowlist
                and not self.alternative_applies_golden)


def _defined(text: str) -> set[str]:
    """Names defined in a block of lines (one patch side, or a file).

    Patterns anchor at line starts and argument lists may span lines,
    so a declaration split across parameter lines still counts.
    """
    names = set()
    for pattern in _DEFINITIONS:
        for match in pattern.finditer(text):
            if match[1] not in _NOT_METHODS:
                names.add(match[1])
    return names


def _imported(text: str) -> set[str]:
    names = set()
    for pattern in _IMPORTS:
        for match in pattern.finditer(text):
            for part in match[1].split(","):
                name = part.strip().split(" as ")[-1].strip()
                if re.fullmatch(_NAME, name):
                    names.add(name)
    return names


def _patch_sides(patch: str) -> dict[str, tuple[set[str], set[str]]]:
    """Per file: (names the added lines define, names the parent provides).

    The parent side is the hunks' context and removed lines — the only
    parent text inside the task folder. Only what it defines or
    imports counts as provided: a mention in a comment, string, or
    call the parent already made does not prove the name exists for
    the agent (it may be defined by the golden patch in a file the
    hunks do not show). Such a name is allowlisted with its reason
    instead. A name defined in added lines and nowhere provided by
    the parent side of its file is golden-only.
    """
    sides: dict[str, tuple[list[str], list[str]]] = {}
    current: tuple[list[str], list[str]] | None = None
    for line in patch.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip().removeprefix("b/")
            current = sides.setdefault(path, ([], []))
        elif current is None or line.startswith(("--- ", "diff ", "index ",
                                                  "@@", "new file", "deleted file",
                                                  "similarity", "rename", "Binary")):
            continue
        elif line.startswith("+"):
            current[0].append(line[1:])
        elif line.startswith(("-", " ")):
            current[1].append(line[1:])
    return {path: (_defined("\n".join(added)),
                   _defined("\n".join(parent)) | _imported("\n".join(parent)))
            for path, (added, parent) in sides.items()}


# The verifier's own files are not hidden tests; everything else
# under tests/ is scanned, including helpers a probe imports (the
# verifier runs probes with tests/ on PYTHONPATH, so a helper there
# is part of what grades the agent).
_NOT_TESTS = frozenset({"grade.py", "test.sh", "expected.json", "Dockerfile"})


def _hidden_tests(task: Path) -> list[Path]:
    tests = task / "tests"
    if not tests.is_dir():
        return []
    return [p for p in sorted(tests.rglob("*"))
            if p.is_file() and not p.is_symlink() and p.name not in _NOT_TESTS]


def _allowlist(task: Path) -> dict[str, str]:
    path = task / "coupling-allowlist.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except ValueError as error:
        raise ValueError(f"{path} does not parse: {error}") from error
    if not isinstance(data, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and v.strip()
            for k, v in data.items()):
        raise ValueError(f"{path} must map each symbol to a non-empty reason")
    return data


_APPLIES_GOLDEN = re.compile(
    r"(?:git\s+apply|patch\b|cp\b|install\b|cat\b)[^\n]*golden\.patch")


def _alternative_applies_golden(task: Path, golden: bytes) -> bool:
    alternative = task / "alternative"
    if not alternative.is_dir():
        return False
    for path in sorted(p for p in alternative.rglob("*")
                       if p.is_file() and not p.is_symlink()):
        data = path.read_bytes()
        if data == golden:
            return True
        if path.suffix == ".sh":
            # A mention is not an application: only a command-shaped
            # line (comments stripped) counts.
            lines = [line for line in data.decode(errors="replace").splitlines()
                     if not line.lstrip().startswith("#")]
            if _APPLIES_GOLDEN.search("\n".join(lines)):
                return True
    return False


def _without_comments(text: str) -> str:
    """Block comments and whole-line comments removed.

    A comment mentioning a golden-only name is not a reference the
    agent must satisfy. Trailing comments and comment markers inside
    strings are beyond a lexical check; both are documented limits.
    """
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith(("//", "#", "*")))


def check(task: Path) -> Report:
    """The coupling report for one task folder; spends nothing."""
    golden_path = task / "solution/golden.patch"
    if not golden_path.is_file():
        # A hand-built task with file-copy solutions has no patch to
        # read definitions from. Say so (checked=False) instead of
        # silently passing as if the gate had run.
        return Report(checked=False)
    golden = golden_path.read_bytes()
    sides = _patch_sides(golden.decode(errors="replace"))
    introduced = {name: path for path, (defined, parent) in sides.items()
                  for name in defined - parent}
    instruction = ""
    if (task / "instruction.md").is_file():
        instruction = (task / "instruction.md").read_text(errors="replace")
    declared = {name for name in introduced
                if re.search(rf"(?<![A-Za-z0-9_$]){re.escape(name)}"
                             rf"(?![A-Za-z0-9_$])", instruction)}
    allowlist = _allowlist(task)
    report = Report(alternative_applies_golden=_alternative_applies_golden(task, golden))
    used_allowlist = set()
    for test_file in _hidden_tests(task):
        text = _without_comments(test_file.read_text(errors="replace"))
        # Only a top-level definition in the test file itself exempts
        # a reference: a same-named helper inside one scope says
        # nothing about a reference in another.
        local = set()
        for line in text.splitlines():
            if line and not line[0].isspace():
                # `const helper = require("./cart").helper` defines a
                # local name by referencing the golden one; that is an
                # import, not an independent implementation, and does
                # not exempt the reference.
                local.update(name for name in _defined(line)
                             if len(re.findall(
                                 rf"(?<![A-Za-z0-9_$]){re.escape(name)}"
                                 rf"(?![A-Za-z0-9_$])", line)) == 1)
        for name in sorted(set(re.findall(_NAME, text)) & set(introduced)):
            if name in declared or name in local:
                continue
            if name in allowlist:
                used_allowlist.add(name)
                continue
            report.findings.append(Finding(
                name, introduced[name],
                test_file.relative_to(task).as_posix()))
    report.allowed = [(name, allowlist[name]) for name in sorted(used_allowlist)]
    report.stale_allowlist = sorted(set(allowlist) - used_allowlist)
    return report
