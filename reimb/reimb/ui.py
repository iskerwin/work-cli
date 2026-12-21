"""Asking the user. Outside a terminal nothing is asked and nothing is assumed."""

from __future__ import annotations

import sys
from contextvars import ContextVar

batch = ContextVar("batch", default=False)


def tty() -> bool:
    return not batch.get() and sys.stdin.isatty() and sys.stdout.isatty()


def ask(question: str) -> str:
    try:
        return input(question + " ").strip()
    except EOFError:
        return ""


def choose(question: str, options: list[str]) -> int:
    """The number picked from 1; 0 when none was."""
    print(question)
    for n, o in enumerate(options, 1):
        print(f"  {n}  {o}")
    a = ask(f"选 1–{len(options)}，回车跳过：")
    return int(a) if a.isdigit() and 1 <= int(a) <= len(options) else 0


def yes(a: str) -> bool:
    return a.lower() in ("y", "yes", "是")
