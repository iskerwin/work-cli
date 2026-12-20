"""One way for every command that changes files: show what will change, then ask 「执行？」 in a terminal.
`--yes` does it without asking (scripts, agents); `--dry-run` only shows it. Outside a terminal and without
--yes nothing is written, so an agent or a job never waits on a question nobody sees."""

from __future__ import annotations

import argparse

from . import hint


def add_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("-y", "--yes", action="store_true", help="跳过确认，直接执行")
    p.add_argument("-n", "--dry-run", action="store_true", help="仅预览改动，不执行")


def go(a: argparse.Namespace, what: str = "执行") -> bool:
    """Whether to go ahead, after the preview has been printed."""
    if getattr(a, "dry_run", False):
        print("（只看，没执行）")
        return False
    if getattr(a, "yes", False):
        return True
    if not hint.terminal():
        print("没执行：不在终端里，要执行加 -y")
        return False
    try:
        answer = input(f"{what}？[y/N] ").strip().lower()
    except EOFError:
        answer = ""
    if answer in ("y", "yes", "是"):
        return True
    print("没执行")
    return False
