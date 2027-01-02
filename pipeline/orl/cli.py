"""Console entry point: `orl <command> [args...]`.

Each subcommand delegates to the matching module's main(). Modules whose
main() takes an argv list receive the arguments directly; the rest see
sys.argv shifted so they read the same arguments as `python -m orl.<module>`.
"""

import inspect
import sys

COMMANDS = {
    "mine": "List candidate commits in a target clone: orl mine <clone>",
    "scaffold": "Scaffold a task from a commit: orl scaffold <commit> --name <task> --sources <glob> --repo <clone>",
    "validate": "Run the validation battery on a task: orl validate <task> [checks...] [--repeat N] [--parallel N] [--force]",
    "prewarm": "Build/warm task images before a round: orl prewarm <task>... [--parallel N]",
    "calibrate": "Calibrate a task against agents: orl calibrate <task>... [--attempts N] [--prewarm] [--adaptive]",
    "report": "Regenerate or check the results table: orl report --write | --check",
    "leaderboard": "Render the aggregate leaderboard table: orl leaderboard <aggregate.json>",
    "status": "Status panel over saved evidence: orl status [--serve --host <private-ip> --port N | --html FILE] [--named]",
    "phase": "Declare off-bench preparation for the panel: orl phase \"preparing: ...\" [--heartbeat | --clear | --show]",
    "reproduce": "Reproduce a published validation report: orl reproduce [--workdir DIR]",
    "save-token": "Save an agent token to the local vault: orl save-token",
}

USAGE = "usage: orl <command> [args...]\n\ncommands:\n" + "\n".join(
    f"  {name:12} {help_text}" for name, help_text in COMMANDS.items())


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return
    command, rest = argv[0], argv[1:]
    if command not in COMMANDS:
        sys.exit(f"orl: unknown command {command!r}\n\n{USAGE}")
    module = __import__(f"orl.{command.replace('-', '_')}", fromlist=["main"])
    if inspect.signature(module.main).parameters:
        # No process-wide sys.argv: concurrent in-process calls cannot
        # parse each other's arguments.
        module.main(rest)
        return
    original = sys.argv
    sys.argv = [f"orl {command}", *rest]
    try:
        module.main()
    finally:
        sys.argv = original


if __name__ == "__main__":
    main()
