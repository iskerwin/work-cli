"""本地识别图片和扫描的 PDF：macOS 自带的 Vision，不联网。图片从标准输入传，不在磁盘上留临时文件。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

from . import KbError, config

SOURCE = Path(__file__).with_name("ocr.swift")
IMAGES = (".png", ".jpg", ".jpeg", ".heic", ".tif", ".tiff", ".bmp", ".webp", ".gif")


enabled = True


@cache
def binary() -> Path | None:
    """编译好的识别程序；这台机器不能识别时为 None。"""
    if os.environ.get("KB_OCR_OFF") or sys.platform != "darwin":
        return None
    at = config.state_dir() / "bin" / f"ocr-{hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:12]}"
    if at.is_file():
        return at
    if not shutil.which("swiftc"):
        return None
    at.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=at.parent) as tmp:
        made = Path(tmp) / "ocr"
        try:
            done = subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(made)], capture_output=True, check=False, timeout=300)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode or not made.is_file():
            return None
        os.replace(made, at)
    return at


def available() -> bool:
    return enabled and binary() is not None


def read(data: bytes, pages: list[int] | None = None, timeout: int = 600) -> dict[int, str]:
    """图片或 PDF 的内容 → {页: 文字}；页从 1 起。pages 只识别这几页。"""
    exe = binary()
    if exe is None:
        raise KbError("这台机器没有本地识别")
    done = subprocess.run([str(exe), ",".join(map(str, pages or []))], input=data, capture_output=True, check=False, timeout=timeout)
    out: dict[int, str] = {}
    for line in done.stdout.splitlines():
        row = json.loads(line)
        if row.get("error"):
            raise KbError("识别失败")
        out[row["page"]] = "\n".join(" ".join(t["s"] for t in group) for group in _lines([t for t in row["text"] if t["c"] >= 0.3]))
    if done.returncode or not out:
        raise KbError("识别失败")
    return out


def _lines(found: list[dict]) -> list[list[dict]]:
    """按高度归成行，行内从左到右。"""
    out: list[list[dict]] = []
    for t in sorted(found, key=lambda t: t["y"] + t["h"] / 2):
        mid = t["y"] + t["h"] / 2
        if out and abs(mid - sum(x["y"] + x["h"] / 2 for x in out[-1]) / len(out[-1])) < t["h"] * 0.6:
            out[-1].append(t)
        else:
            out.append([t])
    return [sorted(row, key=lambda t: t["x"]) for row in out]
