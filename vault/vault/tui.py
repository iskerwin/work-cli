"""选择界面：有 zsh 和够新的 fzf 就用 tui.zsh（zsh-ui 外观），否则用编号菜单。动作都走 cli 的同一套命令，不会自动解锁。"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from . import VaultError, actions, cli
from .tree import shown

SCRIPT = Path(__file__).with_name("tui.zsh")


def fzf_ready() -> bool:
    if not shutil.which("zsh") or not shutil.which("fzf"):
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_DEFAULT")}
    m = re.match(r"(\d+)\.(\d+)", subprocess.run(["fzf", "--version"], capture_output=True, text=True, env=env, check=False).stdout)
    return bool(m) and (int(m[1]), int(m[2])) >= (0, 58)


def choose(title: str, rows: list[str], do: str, back: str, note: str = "") -> int | None:
    """选一行，返回序号；取消为 None。note 一直显示在列表上方（现状和下一步）。"""
    if fzf_ready():
        text = "".join(f"{n}\t{r}\n" for n, r in enumerate(rows))
        r = subprocess.run(["zsh", "-f", str(SCRIPT), title, do, back, note], input=text, stdout=subprocess.PIPE, text=True, check=False)
        return int(r.stdout) if r.returncode == 0 and r.stdout.strip().isdigit() else None
    show = list(range(len(rows)))
    while True:
        print(f"\n{title}" + (f"\n{note}\n" if note else ""))
        for n in show:
            print(f"{n + 1:>3}  {rows[n]}")
        got = cli.ask(f"输入编号{do}，/词 搜索，回车{back}")
        if not got:
            return None
        if got.startswith("/"):
            show = [n for n, r in enumerate(rows) if got[1:].casefold() in r.casefold()]
        elif got.isdigit() and int(got) - 1 in show:
            return int(got) - 1


def path(question: str) -> str:
    """一个路径；可以直接把文件从访达拖进来。"""
    text = cli.ask(f"{question}（可以从访达拖进来，回车取消）")
    if not text:
        raise KeyboardInterrupt
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = []
    return parts[0] if len(parts) == 1 else text


def pick(rows: list[str]) -> str:
    if not rows:
        raise VaultError("映像是空的")
    n = choose("取回哪一个", [shown(r) for r in rows], "取回", "取消")
    if n is None:
        raise KeyboardInterrupt
    return rows[n]


def _add(run) -> int:
    src = path("要加密的文件或文件夹")
    place = cli.ask("放到映像里的位置（回车按原来的路径）")
    trash = cli.ask("核对后把原件移到废纸篓？（默认保留）[y/N]").lower() == "y"
    return run("add", *(["--trash"] if trash else []), "--", src, *([place] if place else []))


def _get(run, a: argparse.Namespace) -> int:
    p = actions.plan_get(a.image, None, path("写到哪个文件夹"))
    return cli.finish(a, p.lines(), lambda s: actions.get(p, s, pick), "解锁并选择要取回的文件？")


ACTIONS = {
    "list": ("列出文件名", lambda run, a: run("list")),
    "find": ("按文件名查找", lambda run, a: run("list", f"--find={cli.ask('文件名或路径里的词')}")),
    "add": ("加密保存文件", lambda run, a: _add(run)),
    "get": ("取回文件（得到明文）", _get),
    "open": ("解锁并在访达中打开", lambda run, a: run("open")),
    "close": ("推出映像", lambda run, a: run("close")),
    "check": ("查找散落的密钥文件（只看名字）", lambda run, a: run("check", "--", path("要查找的文件夹"))),
    "backup": ("备份映像", lambda run, a: run("backup", "--", path("备份到哪里"))),
    "restore": ("恢复为另一份映像", lambda run, a: run("restore", "--", path("备份文件"), path("新映像的路径"))),
    "status": ("查看状态", lambda run, a: run("status")),
    "create": ("新建映像", lambda run, a: run("create")),
}


def offered(s: dict) -> list[str]:
    """当前状态下做得了的动作。"""
    if "加密" not in s:
        return ["create", "restore", "check", "status"]
    if not s["可用"]:
        return ["status", "check"]
    hide = {"create", "backup" if s["打开"] else "close"}
    keys = [k for k in ACTIONS if k not in hide]
    return sorted(keys, key=lambda k: k != "close")  # 打开着时第一项就是推出


def run(a: argparse.Namespace) -> int:
    while True:
        s = actions.status(a.image)
        keys = offered(s)
        state = "没有映像" if "加密" not in s else "不可用" if not s["可用"] else "已打开" if s["打开"] else "已关闭"
        n = choose(f"加密资料 · {state}", [ACTIONS[k][0] for k in keys], "执行", "退出",
                   "\n".join(cli.home_lines(s, str(a.image) if a.given else None)))
        if n is None:
            return 0
        act(a, keys[n])
        try:
            cli.ask("回车返回")
        except (KeyboardInterrupt, EOFError):
            return 0


def act(a: argparse.Namespace, what: str) -> int:
    """执行一个动作；^C 只取消这个动作。"""
    image = ["--image", str(a.image)]
    try:
        return ACTIONS[what][1](lambda name, *rest: cli.main([name, *image, *rest]), a)
    except (KeyboardInterrupt, EOFError):
        print("\n已取消")
        return 130
    except (VaultError, OSError) as e:
        print("\n".join(f"✗ {x}" for x in cli.reasons(e)))
        return 2
