"""选择界面：有 zsh 和够新的 fzf 就用 tui.zsh（zsh-ui 外观），否则用编号菜单。动作都走 cli 的同一套命令，改动照样先预览再问。"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from . import TidyError, cli, config, find, journal, store

SCRIPT = Path(__file__).with_name("tui.zsh")


def fzf_ready() -> bool:
    if not shutil.which("zsh") or not shutil.which("fzf"):
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_DEFAULT")}
    m = re.match(r"(\d+)\.(\d+)", subprocess.run(["fzf", "--version"], capture_output=True, text=True, env=env, check=False).stdout)
    return bool(m) and (int(m[1]), int(m[2])) >= (0, 58)


def choose(title: str, rows: list[str], do: str = "选择", back: str = "返回", note: str = "") -> int | None:
    """选一行，返回序号；取消为 None。note 一直显示在列表上方（现状和下一步）。"""
    rows, note = [cli.clean(r) for r in rows], "\n".join(cli.clean(x) for x in note.split("\n"))
    if fzf_ready():
        text = "".join(f"{n}\t{r}\n" for n, r in enumerate(rows))
        r = subprocess.run(["zsh", "-f", str(SCRIPT), title, do, back, note], input=text, stdout=subprocess.PIPE, text=True, check=False)
        return int(r.stdout) if r.returncode == 0 and r.stdout.strip().isdigit() else None
    show = list(range(len(rows)))
    while True:
        print(f"\n{title}" + (f"\n{note}\n" if note else ""))
        for n in show[:60]:
            print(f"{n + 1:>3}  {rows[n]}")
        if len(show) > 60:
            print(f"     … 共 {len(show)} 项，用 /词 缩小")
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


def _find() -> int:
    cfg = config.load()
    where = choose("在哪里找", [s.title for s in cfg.scopes.values()] + ["全部范围"])
    if where is None:
        return 0
    scopes = list(cfg.scopes.values())[where:where + 1] or list(cfg.scopes.values())
    found = find.search(scopes, cli.ask("文件名里的词（空格隔开，回车列出全部）").split())
    if not found:
        raise TidyError("没有找到")
    while (n := choose(f"{len(found)} 个文件", [cli.tilde(p) for p in found], "打开或定位")) is not None:
        how = choose(found[n].name, ["打开", "在访达中定位"])
        if how is not None:
            cli.show_file(found[n], reveal=how == 1)
    return 0


def _ask() -> int:
    while True:
        cfg = config.load()
        asks = cli.open_asks(cfg)
        if not asks:
            print("没有待定问题")
            return 0
        n = choose("待定问题", [q.title for q in asks], "回答")
        if n is None:
            return 0
        q = asks[n]
        keys = [*cli.choices(cfg, q), *(["to"] if q.kind == "place" else [])]
        what = choose(q.title, [{**cli.CHOICE, "to": "指定目录"}[k] for k in keys])
        if what is None:
            continue
        cli.main(["ask", str(q.id), "--to", path("放到哪个目录")] if keys[what] == "to" else ["ask", str(q.id), keys[what]])


def _undo() -> int:
    ops = [o for o in journal.operations() if journal.undoable(o)]
    n = choose("撤销哪一次", [f"{o['time'][:16].replace('T', ' ')}  {o['title']}" for o in ops], "撤销") if ops else None
    if not ops:
        print("没有可以撤销的操作")
    return 0 if n is None else cli.main(["undo", ops[n]["id"]])


ACTIONS = {
    "sort": ("整理下载、桌面和散落的文件", lambda: cli.main(["sort"])),
    "ask": ("处理待定问题", _ask),
    "rename": ("按命名规则改名", lambda: cli.main(["rename"])),
    "find": ("查找文件", _find),
    "dupes": ("查找重复文件（只看不动）", lambda: cli.main(["dupes"])),
    "archive": ("归档一个文件", lambda: cli.main(["archive", "--to", path("目标目录"), "--", path("要归档的文件")])),
    "undo": ("撤销", _undo),
    "history": ("查看操作记录", lambda: cli.main(["history"])),
}


def run() -> int:
    while True:
        cfg = config.load()
        s, keys = cli.status(cfg), list(ACTIONS)
        n = choose(f"整理文件 · 待定 {s['待定问题']} · 固定 {len(store.kept('name') | store.kept('place'))}", [ACTIONS[k][0] for k in keys], "执行", "退出",
                   "\n".join(cli.home_lines(s)))
        if n is None:
            return 0
        act(keys[n])
        try:
            cli.ask("回车返回")
        except (KeyboardInterrupt, EOFError):
            return 0


def act(what: str) -> int:
    """执行一个动作；^C 只取消这个动作。"""
    try:
        return ACTIONS[what][1]()
    except (KeyboardInterrupt, EOFError):
        print("\n已取消")
        return 130
    except (TidyError, OSError) as e:
        print(f"✗ {cli.clean(e)}")
        return 2
