"""Stores the token of `claude setup-token` in the vault. It is typed hidden and never shown.

    python3 pipeline/orl/save_token.py
"""

import os
import re
import sys
from getpass import getpass
from pathlib import Path

NAME = os.environ.get("ORL_CLAUDE_VAULT_NAME", "AGENT_REPLAY_EVALS_CLAUDE_TOKEN")
VAULT = Path(os.environ.get("ORL_VAULT", Path.home() / ".orl-vault"))  # local secrets module, outside this repo


def main() -> None:
    token = "".join(getpass("Paste the token (nothing appears on screen) and press Enter: ").split())
    if not re.fullmatch(r"sk-ant-oat01-[A-Za-z0-9_-]{80,}", token):
        sys.exit(f"Not saved: I read {len(token)} characters, and the token starts with sk-ant-oat01- "
                 "and is more than 90 characters long. "
                 "If it appeared on two lines, widen the window and copy it again.")
    sys.path.insert(0, str(VAULT))
    import secrets
    secrets.put(NAME, token)  # reads it back and fails if it differs
    print(f"Saved in the local vault as {NAME} and verified.")


if __name__ == "__main__":
    main()
