"""按名字找文件。只看名字、日期和类型，不读内容，不写任何东西；搜正文用 kb find。"""
from __future__ import annotations

import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import TidyError, protect
from .config import Scope, key

TYPES = {
    "文档": ("Word、Pages、文本", {".doc", ".docx", ".dotx", ".pages", ".rtf", ".rtfd", ".txt", ".md", ".odt", ".wps"}),
    "表格": ("Excel、Numbers、CSV", {".xls", ".xlsx", ".xlsm", ".numbers", ".csv", ".et"}),
    "演示": ("PowerPoint、Keynote", {".ppt", ".pptx", ".key", ".dps"}),
    "PDF": ("PDF 文件", {".pdf"}),
    "图片": ("照片、截图、设计稿", {".jpg", ".jpeg", ".png", ".heic", ".gif", ".webp", ".tif", ".tiff", ".bmp", ".svg", ".ai", ".psd", ".raw", ".dng"}),
    "图纸": ("CAD、Visio、draw.io", {".dwg", ".dxf", ".vsd", ".vsdx", ".drawio"}),
    "音视频": ("录音、音乐、视频", {".mp3", ".m4a", ".wav", ".flac", ".aac", ".mp4", ".mov", ".mkv", ".avi", ".m4v"}),
    "压缩包": ("zip、rar、7z 等", {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"}),
    "安装包": ("dmg、pkg、exe、msi", {".dmg", ".pkg", ".exe", ".msi"}),
}


def day(text: str) -> float:
    """2026-12-01，或几天内（7d）。"""
    if m := re.fullmatch(r"(\d{1,4})d", text):
        return datetime.combine(date.today() - timedelta(days=int(m[1])), datetime.min.time()).timestamp()
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
            return time.mktime(time.strptime(text, "%Y-%m-%d"))
    except (ValueError, OverflowError):
        pass
    raise TidyError(f"日期「{text}」看不懂，写成 2026-12-01 或 7d（7 天内）")


def extensions(types: list[str]) -> set[str]:
    out: set[str] = set()
    for t in types:
        if t in TYPES:
            out |= TYPES[t][1]
        elif re.fullmatch(r"\.?[A-Za-z0-9]{1,12}", t):
            out.add("." + t.lower().lstrip("."))
        else:
            raise TidyError(f"没有类型「{t}」；可以写 {'、'.join(TYPES)}，或扩展名如 .dwg")
    return out


def files(root: Path) -> list[tuple[float, Path]]:
    """目录下所有文件 → (修改时间, 路径)。软件包算一个文件，隐藏的不算。"""
    out = []
    for d, dirs, names in os.walk(root):
        here = Path(d)
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        packages = [x for x in dirs if protect.is_package(Path(x))]
        dirs[:] = [x for x in dirs if x not in packages]
        for n in [*packages, *(n for n in names if not n.startswith(".") and n != "Icon\r")]:
            try:
                out.append((os.lstat(here / n).st_mtime, here / n))
            except OSError:
                continue
    return out


def search(scopes: list[Scope], words: list[str], types: list[str] | None = None, since: str = "", until: str = "") -> list[Path]:
    """名字（含范围内的路径）里有全部关键词的，最近改的在前。"""
    want, exts = [key(w) for w in words], extensions(types or [])
    start = day(since) if since else None
    if until and until.endswith("d"):
        raise TidyError("--until 要写日期，如 2026-12-01")
    end = day(until) + 86400 if until else None
    hits: dict[Path, float] = {}
    for s in scopes:
        for at, p in files(s.path):
            if (all(w in key(p.relative_to(s.path).as_posix()) for w in want) and (not exts or p.suffix.lower() in exts)
                    and (start is None or at >= start) and (end is None or at < end)):
                hits[p] = at
    return sorted(hits, key=lambda p: -hits[p])
