"""-y / -n flags for every command that changes files. The question itself, its messages and the exit codes are
the shared ones in deck/confirm.py (synced from tools/confirm.py): show what will change, ask 「执行？」 in a terminal,
`--yes` does it without asking, `--dry-run` only shows it, and outside a terminal without --yes nothing is written."""

from __future__ import annotations

import argparse

from .. import confirm
from . import hint


def add_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("-y", "--yes", action="store_true", help="跳过确认，直接执行")
    p.add_argument("-n", "--dry-run", action="store_true", help="仅预览改动，不执行")


def go(a: argparse.Namespace, what: str = "执行") -> bool:
    """Whether to go ahead, after the preview has been printed."""
    return confirm.agree(a, what, hint.terminal())


def stopped(a: argparse.Namespace) -> int:
    """Exit code when nothing was done: 0 for --dry-run, 3 when it was not confirmed."""
    return confirm.stopped(a)
