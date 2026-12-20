"""隔离：每个测试一个临时主目录，放合成资料；碰真实资料目录立刻报错，不会真的打开、通知或联网。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

REAL_HOME = Path.home()  # 在改 HOME 之前算
_BLOCKED = tuple(str(REAL_HOME / x) for x in ("Library/Mobile Documents", "Downloads", "Desktop", "Documents", "Pictures", ".Trash", ".local/state", ".config/tidy", "Outputs"))
_EVENTS = {"open", "os.listdir", "os.scandir", "os.rename", "os.remove", "os.mkdir", "os.rmdir", "os.link", "os.symlink", "os.truncate", "os.chmod", "shutil.move", "sqlite3.connect"}


def _watch(event: str, args: tuple) -> None:
    if event in _EVENTS:
        for a in args[:2]:
            if isinstance(a, (str, bytes, os.PathLike)) and (p := os.path.abspath(os.fsdecode(a))) and any(p == b or p.startswith(b + "/") for b in _BLOCKED):
                raise PermissionError(f"测试碰到了真实资料：{p}")


sys.addaudithook(_watch)


@pytest.fixture
def base():
    """临时目录，名字不带测试名：测试名里的 secret 之类会被当成受保护的上层目录。"""
    with tempfile.TemporaryDirectory(prefix="tidy-t-") as d:
        yield Path(d).resolve()


@pytest.fixture
def home(base, monkeypatch):
    h = base / "home"
    for d in ("Documents", "Downloads", "Desktop", "Pictures/Screenshots", "Work/甲｜A/资料", "Work/乙｜B/资料"):
        (h / d).mkdir(parents=True)
    for k in [k for k in os.environ if k.startswith(("TIDY_", "XDG_"))]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("TIDY_WORK", str(h / "Work"))
    stubs = base / "bin"
    stubs.mkdir()
    for name in ("open", "osascript", "codex", "claude", "kb"):
        (stubs / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{base}/calls"\nexit 1\n')
        (stubs / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{stubs}:/usr/bin:/bin")
    return h


@pytest.fixture
def put():
    def make(p: Path, text: str = "内容") -> Path:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p
    return make


@pytest.fixture
def tidy(home, capfd, monkeypatch):
    """在本进程里跑命令 → (退出码, 输出)。输入不是终端。"""
    from tidy import cli

    def run(*args, code=0):
        monkeypatch.setattr(cli, "tty", lambda: False)
        got = cli.main([str(a) for a in args])
        out = "".join(capfd.readouterr())
        assert code is None or got == code, (got, out)
        return out
    return run


def tree(root: Path) -> dict:
    """目录现在的样子：路径 → (inode, 大小, 修改时间)。"""
    return {str(p.relative_to(root)): (s.st_ino, s.st_size, s.st_mtime_ns) if p.is_file() or p.is_symlink() else s.st_ino
            for p in sorted(root.rglob("*")) if (s := p.lstat()) and ".local" not in p.parts}
