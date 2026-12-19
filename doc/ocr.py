"""按需的本地识别：第一次用时把 ocr.swift 编译好放进本机目录，以后直接用。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import DocError, config

SOURCE = Path(__file__).with_name("ocr.swift")
IMAGES = (".png", ".jpg", ".jpeg", ".heic", ".tif", ".tiff", ".bmp", ".webp")


def binary() -> Path:
    if sys.platform != "darwin":
        raise DocError("识别用的是 macOS 自带的 Vision，这台机器不能用")
    out = config.home() / "bin" / f"ocr-{hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:12]}"
    if out.is_file():
        return out
    if not shutil.which("swiftc"):
        raise DocError("识别要先装 Xcode 命令行工具：xcode-select --install")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        made = Path(tmp) / "ocr"
        got = subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(made)], capture_output=True, text=True, check=False)
        if got.returncode:
            raise DocError(f"识别程序编译失败：{got.stderr.strip()[-500:]}")
        os.replace(made, out)
    return out


def read(path: Path) -> list[dict]:
    """每页一个 {page, text: [{s, c, x, y, w, h}]}。"""
    got = subprocess.run([str(binary()), str(path)], capture_output=True, text=True, check=False)
    pages = [json.loads(line) for line in got.stdout.splitlines() if line.startswith("{")]
    if got.returncode or not pages:
        raise DocError(f"识别不了 {path.name}：{got.stderr.strip()[-300:]}")
    if bad := [p["error"] for p in pages if p.get("error")]:
        raise DocError(f"识别不了 {path.name}：{bad[0]}")
    return pages


def lines(page: dict) -> list[list[dict]]:
    """按高度把文字归成行，行内从左到右。"""
    out: list[list[dict]] = []
    for t in sorted(page["text"], key=lambda t: t["y"] + t["h"] / 2):
        mid = t["y"] + t["h"] / 2
        if out and abs(mid - sum(x["y"] + x["h"] / 2 for x in out[-1]) / len(out[-1])) < t["h"] * 0.6:
            out[-1].append(t)
        else:
            out.append([t])
    return [sorted(row, key=lambda t: t["x"]) for row in out]


def text(path: Path) -> str:
    return "\n\n".join("\n".join("  ".join(t["s"] for t in row) for row in lines(p)) for p in read(path))
