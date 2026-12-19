"""一个文件的预览：是什么、要放到哪里、那里有什么，和开头几行文字。只读；像密钥的文件不看内容。"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from . import paths, protect

LISTED, PEEK = 14, 12
TEXT = {".txt", ".md", ".csv", ".tsv", ".json", ".log"}
CONVERT = {".doc", ".docx", ".rtf", ".odt"}


def size(n: int) -> str:
    return f"{n / 1048576:.1f}MB" if n >= 1048576 else f"{max(1, round(n / 1024))}KB"


def _peek(p: Path) -> list[str]:
    ext = p.suffix.lower()
    if paths.dataless(os.lstat(p)) or any(protect.secret(q.name) or q.name.startswith(".") for q in protect.above((paths.real_dir(p.parent) or p.parent) / p.name)):
        return []
    try:
        if ext in TEXT:
            with p.open(encoding="utf-8", errors="replace") as f:
                raw = f.read(20000)
        elif ext in CONVERT:
            raw = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(p)], capture_output=True, text=True, timeout=10, check=False).stdout
        else:
            return []
    except (OSError, subprocess.SubprocessError):
        return []
    return [x.strip()[:80] for x in raw.splitlines() if x.strip()][:PEEK]


def text(src: Path, dst: str = "") -> str:
    if not paths.lexists(src):
        return f"{src.name}\n已不在 {src.parent}/"
    st = os.lstat(src)
    what = "软链接" if src.is_symlink() else "文件夹" if src.is_dir() else size(st.st_size)
    lines = [src.name, f"{what} · {time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))}", f"{src.parent}/"]
    if dst == "TRASH":
        lines += ["", "→ 隔离区"]
    elif dst:
        to = Path(dst)
        lines += ["", f"→ {to.parent}/", *([f"  {to.name}"] if to.name != src.name else [])]
        if paths.lexists(to):
            lines.append("已有同名文件")
        kids = protect.entries(to.parent) if to.parent.is_dir() else None
        lines += ["", "目标文件夹："] + (["（新建文件夹）"] if kids is None else [("● " if c.name == to.name else "  ") + c.name + ("/" if c.is_dir() else "") for c in kids[:LISTED]] or ["（空）"])
        if kids and len(kids) > LISTED:
            lines.append(f"  … 共 {len(kids)} 项")
    peek = _peek(src) if src.is_file() and not src.is_symlink() else []
    return "\n".join([*lines, *(["", "内容：", *peek] if peek else [])])
