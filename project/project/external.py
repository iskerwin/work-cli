"""调用已安装的 doc / device / tidy 公开命令：先看 --help 确认有这个子命令，结果记入历史，不代它撤销。

它们的工作目录用 TIDY_WORK 指到当前根目录。根目录不是配置里的那个时（演练），它们的记录和产物也放到本工具的
状态目录里，会整理「文稿」等其他目录的 tidy 子命令不运行。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import ProjectError, config, journal
from .config import Config

TOOLS = ("doc", "device", "tidy")


def _env(cfg: Config) -> dict[str, str]:
    root = str(cfg.need_root())
    env = os.environ | {"TIDY_WORK": root, "PROJECT_ROOT": root}
    if not cfg.main:
        env |= {"XDG_STATE_HOME": str(rehearsal()), "TIDY_OUTPUT": str(rehearsal() / "Outputs/_general")}
    return env


def rehearsal() -> Path:
    """演练时外部命令的记录和产物。"""
    return config.state_dir() / "演练"


def probe(cfg: Config, tool: str, args: list[str]) -> str:
    """命令的路径；没有这个命令或子命令时报错。"""
    return _ask(cfg, tool, args)[0]


def offers(cfg: Config, tool: str, command: str, option: str) -> bool:
    """这个子命令的 --help 里有没有某个选项。"""
    return bool(re.search(rf"(?<![\w-]){re.escape(option)}(?![\w-])", _ask(cfg, tool, [command])[1]))


def _ask(cfg: Config, tool: str, args: list[str]) -> tuple[str, str]:
    """→ (命令的路径, 子命令的帮助)。"""
    if tool not in TOOLS:
        raise ProjectError(f"只能调用 {'、'.join(TOOLS)}")
    if tool == "tidy" and not cfg.main and args[:1] != ["find"]:
        raise ProjectError(f"当前根目录 {cfg.root} 不是配置里的，tidy 还会动这之外的目录，所以只能用 tidy find")
    path = shutil.which(tool)
    if not path:
        raise ProjectError(f"本机没有 {tool} 命令；这一步要手工做，其他功能不受影响")
    if not args or args[0].startswith("-"):
        raise ProjectError(f"要写 {tool} 的子命令，例如 project open <项目> --tool {tool} -- <子命令> …")
    try:
        ready = subprocess.run([path, args[0], "--help"], env=_env(cfg), capture_output=True, text=True, timeout=60, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ProjectError(f"{tool} 运行不了：{e}") from e
    if ready.returncode:
        raise ProjectError(f"{tool} 没有子命令「{args[0]}」：\n{(ready.stderr or ready.stdout).strip()[:500]}")
    return path, ready.stdout


def capture(cfg: Config, at: Path, tool: str, args: list[str]) -> tuple[int, str]:
    """不交互地运行，拿回输出。"""
    done = subprocess.run([probe(cfg, tool, args), *args], cwd=at, env=_env(cfg), check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return done.returncode, done.stdout + done.stderr


def run(cfg: Config, project: Path, tool: str, args: list[str]) -> tuple[int, str, str]:
    """在项目目录里运行；返回 (退出码, 输出, 历史编号)。终端里直接交给它交互，输出不截留。"""
    if sys.stdin.isatty() and sys.stdout.isatty():
        command = [probe(cfg, tool, args), *args]
        code, out = subprocess.run(command, cwd=project, env=_env(cfg), check=False).returncode, ""
    else:
        code, out = capture(cfg, project, tool, args)
    return code, out, journal.external(f"外部命令 {tool} {args[0]}", project, [tool, *args], code, out)
