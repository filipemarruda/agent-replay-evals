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
coupling (exact error text, ordering, internal state shape) — and a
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
    # JS/TS/Java-ish declarations.
    re.compile(rf"^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
               rf"(?:async\s+)?function\*?\s+({_NAME})"),
    re.compile(rf"^(?:export\s+)?(?:declare\s+)?(?:abstract\s+)?"
               rf"(?:class|interface|enum|namespace|record|trait|struct)\s+({_NAME})"),
    re.compile(rf"^(?:export\s+)?(?:declare\s+)?type\s+({_NAME})\s*[=<]"),
    re.compile(rf"^export\s+(?:declare\s+)?(?:const|let|var)\s+({_NAME})\s*[:=]"),
    re.compile(rf"^(?:const|let|var)\s+({_NAME})\s*[:=]"),
    # A method definition: indented name, argument list, body brace on
    # the same line. A call ends in `);`, so it does not match.
    re.compile(rf"^\s+(?:(?:public|private|protected|static|async|override|"
               rf"readonly|abstract|final|get|set)\s+)*({_NAME})\s*"
               rf"\([^)]*\)\s*(?::\s*[^{{;]+)?\{{"),
    # A Java/C#-shaped method: modifiers, a return type, then the name.
    re.compile(rf"^\s+(?:(?:public|private|protected|static|async|override|"
               rf"readonly|abstract|final|virtual|sealed|internal)\s+)+"
               rf"[\w<>\[\],.?]+\s+({_NAME})\s*\([^)]*\)\s*(?:throws\s+[\w, ]+)?\{{"),
    # Python.
    re.compile(rf"^(?:async\s+)?def\s+({_NAME})"),
    re.compile(rf"^class\s+({_NAME})"),
    re.compile(rf"^({_NAME})\s*(?::[^=]+)?=(?!=)"),
    # Go.
    re.compile(rf"^func\s+(?:\([^)]*\)\s+)?({_NAME})"),
    re.compile(rf"^type\s+({_NAME})\s"),
    re.compile(rf"^(?:var|const)\s+({_NAME})\s"),
    # Rust.
    re.compile(rf"^(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+({_NAME})"),
    re.compile(rf"^(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type|const|static)\s+({_NAME})"),
]
# Words the method pattern would otherwise read as definitions.
_NOT_METHODS = frozenset({
    "if", "for", "while", "switch", "catch", "return", "else", "do",
    "constructor",  # every class has one; tests cannot couple to it
})
# Names too common to indict: a golden patch defining one of these and
# a test using the word is coincidence, not coupling. Kept short on
# purpose — a long list is a silent bypass.
_COMMON = frozenset({
    "name", "value", "result", "data", "error", "options", "config",
    "state", "index", "count", "length", "type", "id", "key", "item",
    "items", "list", "text", "message", "status", "code", "path",
    "file", "test", "run", "main", "init", "setup", "close", "open",
    "read", "write", "get", "set", "add", "remove", "update", "check",
    "handle", "process", "create", "delete", "load", "save", "start",
    "stop", "reset", "clear", "build", "parse", "format", "render",
})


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


def _defined(line: str) -> set[str]:
    names = set()
    for pattern in _DEFINITIONS:
        if match := pattern.match(line):
            name = match[1]
            if name not in _NOT_METHODS and name not in _COMMON \
                    and len(name) > 2:
                names.add(name)
    return names


def _patch_sides(patch: str) -> dict[str, tuple[set[str], set[str]]]:
    """Per file: (names the added lines define, words the parent side shows).

    The parent side is the hunks' context and removed lines — the only
    parent text inside the task folder. A name appearing there already
    existed for the agent; a name defined in added lines and nowhere
    on the parent side of its file is golden-only.
    """
    files: dict[str, tuple[set[str], set[str]]] = {}
    current: tuple[set[str], set[str]] | None = None
    for line in patch.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip().removeprefix("b/")
            current = files.setdefault(path, (set(), set()))
        elif current is None or line.startswith(("--- ", "diff ", "index ",
                                                  "@@", "new file", "deleted file",
                                                  "similarity", "rename", "Binary")):
            continue
        elif line.startswith("+"):
            current[0].update(_defined(line[1:]))
        elif line.startswith(("-", " ")):
            current[1].update(re.findall(_NAME, line[1:]))
    return files


def _hidden_tests(task: Path) -> list[Path]:
    tests = task / "tests"
    files = [p for p in sorted((tests / "suites").rglob("*")) if p.is_file()]
    try:
        expected = json.loads((tests / "expected.json").read_text())
    except (OSError, ValueError):
        expected = {}
    for script in expected.get("probes", []) + expected.get("structure", []):
        if isinstance(script, str) and (tests / script).is_file():
            files.append(tests / script)
    return files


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


def _alternative_applies_golden(task: Path, golden: bytes) -> bool:
    alternative = task / "alternative"
    if not alternative.is_dir():
        return False
    for path in sorted(p for p in alternative.rglob("*") if p.is_file()):
        data = path.read_bytes()
        if data == golden or b"golden.patch" in data:
            return True
    return False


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
                if re.search(rf"\b{re.escape(name)}\b", instruction)}
    allowlist = _allowlist(task)
    report = Report(alternative_applies_golden=_alternative_applies_golden(task, golden))
    used_allowlist = set()
    for test_file in _hidden_tests(task):
        text = test_file.read_text(errors="replace")
        local = set()
        for line in text.splitlines():
            local.update(_defined(line))
            local.update(_defined(line.lstrip()))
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
