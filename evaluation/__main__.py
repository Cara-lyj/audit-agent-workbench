"""统一 CLI：python -m evaluation [core|diagnostic|conclusion] [args...]。"""
from __future__ import annotations

import sys

from evaluation import conclusion, core, diagnostic

COMMANDS = {
    "core": core.main,
    "diagnostic": diagnostic.main,
    "conclusion": conclusion.main,
}


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] in COMMANDS:
        cmd, rest = argv[0], argv[1:]
    else:
        cmd, rest = "core", argv
    sys.argv = [sys.argv[0], *rest]
    return COMMANDS[cmd]()


if __name__ == "__main__":
    sys.exit(main())
