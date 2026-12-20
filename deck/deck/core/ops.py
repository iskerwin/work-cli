from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from ..common import in_flight, rename


@dataclass(frozen=True)
class Op:
    kind: str  # mkdir or move
    src: Path
    dst: Path


def apply(ops: Iterable[Op], log: Path) -> list[tuple[Path, str]]:
    """Run the ops in order, appending each done op to `log`; return the skipped ones. The op being done is noted
    beside the log first, so a run that was cut off can still be undone whole.

    Skip existing targets.
    """
    skipped: list[tuple[Path, str]] = []
    log.parent.mkdir(parents=True, exist_ok=True)
    doing = in_flight(log)
    with log.open("a", encoding="utf-8") as out:
        for op in ops:
            line = f"{op.kind}\t{op.src}\t{op.dst}\n"
            if op.kind == "mkdir":
                if op.dst.exists():
                    skipped.append((op.dst, "文件夹已存在"))
                    continue
                doing.write_text(line, encoding="utf-8")
                op.dst.mkdir()
            else:
                why = None
                if not op.src.exists() and not op.src.is_symlink():
                    why = "源文件已不在"
                elif op.dst.exists() and not os.path.samefile(op.src, op.dst):
                    why = f"目标已存在：{op.dst}"
                else:
                    doing.write_text(line, encoding="utf-8")
                    try:
                        rename(op.src, op.dst)
                    except OSError as e:
                        why = f"移动失败：{e.strerror}"
                if why:
                    skipped.append((op.src, why))
                    continue
            out.write(line)
            out.flush()
    doing.unlink(missing_ok=True)
    return skipped
