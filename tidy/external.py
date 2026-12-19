"""和别的工具打交道：只看它公开的命令说明，只给提示，不替它运行，也不调用它的内部代码。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from . import protect
from .config import Config


def offers(tool: str, command: str) -> bool:
    """tool 的 --describe-commands 里有没有 command。没装、旧版、没有说明都当没有。"""
    path = shutil.which(tool)
    if not path:
        return False
    try:
        done = subprocess.run([path, "--describe-commands"], capture_output=True, text=True, timeout=20, check=False, stdin=subprocess.DEVNULL,
                              env={k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"})
        return any(c["path"] == command for c in json.loads(done.stdout)["commands"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return False


def after(cfg: Config, touched: list[Path]) -> list[str]:
    """动过的文件所在的公司有项目库时，提示更新项目库。"""
    tops = {s.path / protect.company(cfg, p) for p in touched if (s := cfg.of(p)) and protect.company(cfg, p)}
    if not any(d.is_dir() and any(protect.KB.match(protect.nfc(x.name)) for x in protect.entries(d)) for d in tops):
        return []
    if offers("kb", "kb refresh"):
        return ["项目库的索引和链接还没有跟着更新：运行 kb refresh"]
    return ["这家公司有项目库，本机的 kb 没有公开 kb refresh：请手动核对项目库里的链接"]


def notify(text: str) -> None:
    """本机通知，只有个数，没有文件名。"""
    script = ["-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "tidy"', "-e", "end run"]
    if path := shutil.which("osascript"):
        subprocess.run([path, *script, text], check=False, capture_output=True, timeout=20)
