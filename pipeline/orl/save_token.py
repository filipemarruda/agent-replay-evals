"""Stores the token of `claude setup-token` in the vault. It is typed hidden and never shown.

    python3 pipeline/orl/save_token.py
"""

import os
import re
import sys
from getpass import getpass
from pathlib import Path

NAME = "ORCA_RL_TASKS_CLAUDE_TOKEN"
VAULT = Path(os.environ.get("ORL_VAULT", Path.home() / ".orl-vault"))  # local secrets module, outside this repo


def main() -> None:
    token = "".join(getpass("Cole o token (nada aparece na tela) e tecle Enter: ").split())
    if not re.fullmatch(r"sk-ant-oat01-[A-Za-z0-9_-]{80,}", token):
        sys.exit(f"Não gravei: li {len(token)} caracteres, e o token começa com sk-ant-oat01- e tem mais de 90. "
                 "Se ele apareceu em duas linhas, alargue a janela e copie de novo.")
    sys.path.insert(0, str(VAULT))
    import secrets
    secrets.put(NAME, token)  # reads it back and fails if it differs
    print(f"Gravado no cofre local como {NAME} e conferido.")


if __name__ == "__main__":
    main()
