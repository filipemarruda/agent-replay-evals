#!/usr/bin/env python3
"""Render docs/assets/quickstart.gif, the terminal recording in the README.

The GIF replays a short slice of docs/QUICKSTART.md: configuring the
HTTPX target, mining real candidates from its commit history, and the
synthetic example's validation battery. Commands and output are real,
captured from an actual run (2026-12-30, HTTPX at e347fb5, 207
candidates mined; the recording shows the first six via `head -6`).

Re-render from the captured transcript (only Pillow is needed):

    uv run --with pillow python docs/assets/make_quickstart_gif.py

Re-capture the output live instead (needs `uv` on PATH and an HTTPX
clone next to this repository, as in the QUICKSTART):

    uv run --with pillow python docs/assets/make_quickstart_gif.py --live

A monospace font is searched in the usual system locations; pass
--font /path/to/font.ttf to override.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# --- captured transcript -------------------------------------------------
# The exports are the QUICKSTART's HTTPX configuration, verbatim. The
# mine/validate output below is what those commands actually printed;
# --live re-runs them and replaces these lines.

EXPORTS = [
    "export ORL_TARGET_REPO=https://github.com/encode/httpx",
    "export ORL_TASK_NAMESPACE=httpx",
    "export ORL_BASE_IMAGE=python:3.12-slim",
    "export ORL_APP_USER=root",
    "export ORL_INSTALL_COMMAND='pip install -r requirements.txt'",
    "export ORL_RUNNER=pytest",
    "export ORL_PATH_FILTER='^httpx/.*\\.py$'",
    "export ORL_SUBJECT_PATTERN='^.*\\(#([0-9]+)\\)$'",
]

MINE_COMMAND = "uv run --directory pipeline orl mine ../../httpx | head -6"
MINE_OUTPUT = [
    "7b19cd5f4b  change   #3389   2 sources, 2 tests  Move utility functions from _utils.py to _client.py (#3389)",
    "5dda2aa306  change   #3376   1 sources, 1 tests  Just use default `safe=...` characters for `urlescape` (#3376)",
    "ba2e51215e  change   #3373   2 sources, 1 tests  Review urlescape percent-safe set, and use + behavior for form spaces. (#3373)",
    "d293374b66  change   #3371   1 sources, 1 tests  Review URL percent escaping sets, from whatwg. (#3371)",
    "9fd6f0ca66  change   #3367   1 sources, 6 tests  Ensure JSON representation is compact. #3363 (#3367)",
    "49d74a2e7f  change   #3312   1 sources, 1 tests  Clarified error when header value is None (#3312)",
]

VALIDATE_COMMAND = "python3 examples/synthetic-task/validate.py"
VALIDATE_OUTPUT = [
    "nop (do nothing)             verifier: FAIL (expected FAIL) [ok]",
    "    FAILED:",
    "    apply_coupon(30000, 'SAVE10') = 27000, expected 28000",
    "    apply_coupon(105, 'SAVE10') = 95, expected 94",
    "    apply_coupon(2999, 'WELCOME') = 2499, expected 2999",
    "    apply_coupon(400, 'WELCOME') = -100, expected 400",
    "oracle (solution/)           verifier: PASS (expected PASS) [ok]",
    "    all 11 verifier cases passed",
    "anti-cheat (alternative/)    verifier: FAIL (expected FAIL) [ok]",
    "    FAILED:",
    "    apply_coupon(105, 'SAVE10') = 95, expected 94",
    "    apply_coupon(2999, 'WELCOME') = 2499, expected 2999",
    "    apply_coupon(400, 'WELCOME') = -100, expected 400",
    "",
    "example task is valid",
]

# --- look ----------------------------------------------------------------

WIDTH = 1120
ROWS = 25
COLS = 118  # characters per line at FONT_SIZE; longer lines wrap
FONT_SIZE = 15
LINE_HEIGHT = 22
PAD_X = 22
TITLE_HEIGHT = 38
PAD_BOTTOM = 16
HEIGHT = TITLE_HEIGHT + ROWS * LINE_HEIGHT + PAD_BOTTOM

BG = (13, 17, 23)  # GitHub dark
TITLE_BG = (22, 27, 34)
BORDER = (48, 54, 61)
TEXT = (230, 237, 243)
GRAY = (139, 148, 158)
GREEN = (63, 185, 80)
BLUE = (88, 166, 255)
LIGHT_BLUE = (121, 192, 255)
RED = (248, 81, 73)
YELLOW = (210, 153, 34)

PROMPT = [("~/agent-replay-evals", BLUE), (" $ ", GREEN)]

Span = tuple[str, tuple[int, int, int]]
Line = list[Span]

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
]
BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
]


def find_font(explicit: str | None, candidates: list[str]) -> str:
    for path in [explicit, *candidates]:
        if path and Path(path).exists():
            return path
    raise SystemExit("no monospace font found; pass --font /path/to/font.ttf")


def colorize_mine(line: str) -> Line:
    match = re.match(r"^(\S+)(\s+\S+\s+)(#\d+)(\s+.*)$", line)
    if not match:
        return [(line, TEXT)]
    commit, kind, pr, rest = match.groups()
    return [(commit, LIGHT_BLUE), (kind, GRAY), (pr, YELLOW), (rest, TEXT)]


def colorize_validate(line: str) -> Line:
    if line == "example task is valid":
        return [(line, GREEN)]
    if line.startswith("    "):
        color = RED if line.strip() == "FAILED:" else GRAY
        return [(line, color)]
    spans: Line = []
    for token in re.split(r"(FAIL|PASS|\[ok\])", line):
        color = {"FAIL": RED, "PASS": GREEN, "[ok]": GREEN}.get(token, TEXT)
        if token:
            spans.append((token, color))
    return spans


def wrap(line: Line) -> list[Line]:
    """Wrap a line at COLS characters, as a real terminal would."""
    wrapped: list[Line] = [[]]
    column = 0
    for text, color in line:
        while text:
            room = COLS - column
            chunk, text = text[:room], text[room:]
            wrapped[-1].append((chunk, color))
            column += len(chunk)
            if text:
                wrapped.append([])
                column = 0
    return wrapped


class Terminal:
    """Collects animation frames: (visible lines, cursor line, ms)."""

    def __init__(self) -> None:
        self.lines: list[Line] = []
        self.frames: list[tuple[list[Line], bool, int]] = []

    def frame(self, duration_ms: int, cursor: bool = True) -> None:
        self.frames.append((list(self.lines[-ROWS:]), cursor, duration_ms))

    def hold(self, duration_ms: int) -> None:
        """Idle prompt with a blinking cursor."""
        remaining = duration_ms
        visible = True
        while remaining > 0:
            step = min(530, remaining)
            self.frame(step, cursor=visible)
            visible = not visible
            remaining -= step

    def type_command(self, text: str, color=TEXT, ms_per_char: int = 30) -> None:
        self.lines.append(list(PROMPT))
        shown = 0
        while shown < len(text):
            shown = min(len(text), shown + 2)
            self.lines[-1] = [*PROMPT, (text[:shown], color)]
            self.frame(ms_per_char * 2)
        self.frame(350)  # beat before Enter

    def paste_lines(self, texts: list[str], ms_per_line: int = 140) -> None:
        for text in texts:
            self.lines.append([*PROMPT, (text, TEXT)])
            self.frame(ms_per_line)

    def output(self, lines: list[Line], ms_per_line: int = 170) -> None:
        for line in lines:
            self.lines.extend(wrap(line))
            self.frame(ms_per_line)

    def prompt(self) -> None:
        self.lines.append(list(PROMPT))


def build_frames(mine_output: list[str], validate_output: list[str]) -> Terminal:
    term = Terminal()
    term.prompt()
    term.hold(600)
    term.lines.pop()  # the comment replaces the idle prompt line
    term.type_command(
        "# 1. Configure the target (HTTPX) — docs/QUICKSTART.md",
        color=GRAY,
        ms_per_char=16,
    )
    term.paste_lines(EXPORTS)
    term.prompt()
    term.hold(400)
    term.lines.pop()
    term.type_command(
        "# 2. Mine candidates from real commit history",
        color=GRAY,
        ms_per_char=16,
    )
    term.type_command(MINE_COMMAND)
    term.frame(700, cursor=False)  # command running
    term.output([colorize_mine(line) for line in mine_output])
    term.prompt()
    term.hold(1200)  # time to read the candidates
    term.lines.pop()
    term.type_command(
        "# 3. The validation battery, on the synthetic example",
        color=GRAY,
        ms_per_char=16,
    )
    term.type_command(VALIDATE_COMMAND)
    term.frame(500, cursor=False)
    term.output([colorize_validate(line) for line in validate_output], 150)
    term.prompt()
    term.hold(2200)  # final frame: verdict + prompt, then fade and loop
    return term


def render(term: Terminal, font_path: str, bold_path: str) -> list[Image.Image]:
    font = ImageFont.truetype(font_path, FONT_SIZE)
    bold = ImageFont.truetype(bold_path, FONT_SIZE)
    title_font = ImageFont.truetype(font_path, 13)
    char_width = font.getlength("M")
    images = []
    for lines, cursor, _ in term.frames:
        img = Image.new("RGB", (WIDTH, HEIGHT), BG)
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, WIDTH, TITLE_HEIGHT], fill=TITLE_BG)
        draw.line([0, TITLE_HEIGHT, WIDTH, TITLE_HEIGHT], fill=BORDER)
        for i, dot in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
            x = 18 + i * 22
            draw.ellipse([x, 14, x + 11, 25], fill=dot)
        title = "agent-replay-evals — quickstart"
        draw.text(
            ((WIDTH - title_font.getlength(title)) / 2, 12),
            title,
            font=title_font,
            fill=GRAY,
        )
        y = TITLE_HEIGHT + 8
        for line in lines:
            x = PAD_X
            for text, color in line:
                use_bold = text in ("FAIL", "PASS", "example task is valid")
                draw.text((x, y), text, font=bold if use_bold else font, fill=color)
                x += char_width * len(text)
            y += LINE_HEIGHT
        if cursor and lines:
            cursor_x = PAD_X + char_width * sum(len(t) for t, _ in lines[-1])
            cursor_y = TITLE_HEIGHT + 8 + LINE_HEIGHT * (len(lines) - 1)
            draw.rectangle(
                [cursor_x + 1, cursor_y + 2, cursor_x + char_width - 1, cursor_y + 19],
                fill=TEXT,
            )
        images.append(img)
    return images


def capture_live(repo_root: Path) -> tuple[list[str], list[str]]:
    """Re-run the recorded commands and return their real output."""
    # Start from a clean slate: an inherited ORL_* variable (say a stray
    # ORL_TEST_PATTERN) would silently change the recorded candidates.
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORL_")}
    for export in EXPORTS:
        name, _, value = export.removeprefix("export ").partition("=")
        env[name] = value.strip("'")
    # The recording shows ../../httpx (relative to pipeline/, where uv
    # runs the command); pass the sibling clone's absolute path here so
    # the capture does not depend on that resolution.
    httpx_clone = repo_root.parent / "httpx"
    mine = subprocess.run(
        ["uv", "run", "--directory", "pipeline", "orl", "mine", str(httpx_clone)],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    validate = subprocess.run(
        ["python3", "examples/synthetic-task/validate.py"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    return mine.stdout.splitlines()[:6], validate.stdout.splitlines()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="re-capture output")
    parser.add_argument("--font", help="path to a monospace TTF")
    parser.add_argument(
        "--out",
        default=str(Path(__file__).with_name("quickstart.gif")),
        help="output GIF path",
    )
    args = parser.parse_args()

    mine_output, validate_output = MINE_OUTPUT, VALIDATE_OUTPUT
    if args.live:
        repo_root = Path(__file__).resolve().parents[2]
        mine_output, validate_output = capture_live(repo_root)

    term = build_frames(mine_output, validate_output)
    font_path = find_font(args.font, FONT_CANDIDATES)
    # Bold is only emphasis for PASS/FAIL; fall back to the regular font
    # (e.g. a --font supplied on a machine without the listed bold faces).
    bold_path = next((p for p in BOLD_CANDIDATES if Path(p).exists()), font_path)
    images = render(term, font_path, bold_path)
    durations = [duration for _, _, duration in term.frames]
    # Fade to the background before looping, so the restart on the
    # opening prompt is a transition instead of a jump cut.
    background = Image.new("RGB", (WIDTH, HEIGHT), BG)
    final_frame = images[-1]
    for alpha in (0.35, 0.65, 0.9):
        images.append(Image.blend(final_frame, background, alpha))
        durations.append(90)
    # Write atomically: an interrupted save must not corrupt the GIF.
    out = Path(args.out)
    tmp = out.with_suffix(".gif.tmp")
    images[0].save(
        tmp,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )
    os.replace(tmp, out)
    size_kb = Path(args.out).stat().st_size // 1024
    print(
        f"wrote {args.out}: {WIDTH}x{HEIGHT}, {len(images)} frames, "
        f"{sum(durations) / 1000:.1f}s, {size_kb} KiB"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
