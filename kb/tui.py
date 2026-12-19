"""选择界面：有 zsh 和够新的 fzf 就用 tui.zsh（zsh-ui 外观），否则用编号菜单。动作都走 cli 的同一套命令，范围固定为进入时的。"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from . import KbError, cli, config, guard, notes, search
from .store import Item, View

SCRIPT = Path(__file__).with_name("tui.zsh")
VIEWS = list(cli.VIEW)
ask, choose = cli.ask, cli.choose


def fzf_ready() -> bool:
    if not shutil.which("zsh") or not shutil.which("fzf"):
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_DEFAULT")}
    m = re.match(r"(\d+)\.(\d+)", subprocess.run(["fzf", "--version"], capture_output=True, text=True, env=env, check=False).stdout)
    return bool(m) and (int(m[1]), int(m[2])) >= (0, 58)


def scope_args() -> list[str]:
    """进入界面时的范围：界面里每个动作都带上，不会落回默认公司。"""
    return shlex.split(os.environ.get("KB_TUI_SCOPE", ""))


def run(a) -> int:
    if not a.cfg.libraries:
        print("还没有库。先建一个（目录可以是 Obsidian 库里的文件夹）：")
        return act("library", "", a.cfg)
    scope = shlex.join([*(x for c in a.scope.companies for x in ("--company", c)), "--level", a.scope.level])
    os.environ["KB_TUI_SCOPE"] = scope
    if not fzf_ready():
        return menu(a.cfg)
    with tempfile.TemporaryDirectory(prefix="kb-tui-") as state:
        env = os.environ | {"KB_PYTHON": sys.executable, "KB_TUI_STATE": state, "KB_TUI_NAME": "、".join(a.scope.companies) or "共享"}
        old = signal.signal(signal.SIGINT, lambda *_: None)  # ^C 会发给整组进程：界面和动作各自处理
        try:
            return subprocess.run(["zsh", "-f", str(SCRIPT)], env=env, check=False).returncode
        finally:
            signal.signal(signal.SIGINT, old)


def home(a) -> list[str]:
    """界面上方的现状和下一步；库多时只列前几个。"""
    s = cli.status(a)
    *libs, step = cli.home_lines(s)
    more = [f"… 共 {len(libs)} 个库"] if len(libs) > 4 else []
    return [*libs[:4], *more, step + ("（^G 更多里也有）" if s["下一步"]["命令"].endswith((" refresh", " check")) else "")]


def go(command: str, *args: str) -> int:
    return cli.main([command, *scope_args(), *args])


# ── 给 tui.zsh 调用的：python -m kb _tui <动作> ─────────────

def _state(name: str, value: str | None = None) -> str:
    at = Path(os.environ["KB_TUI_STATE"]) / name
    if value is not None:
        at.write_text(value, encoding="utf-8")
        return value
    return at.read_text(encoding="utf-8").strip() if at.is_file() else ""


def _view(cfg) -> View:
    a = cli.arguments(["list", *scope_args()])
    return View(cfg.scope(a.company, a.level), cfg.libraries)


def rows(v: View, name: str, text: str, limit: int = 300) -> list[Item]:
    ok = cli.VIEWS[name]
    if text.strip():
        return [h.item for h in search.find(v, text, limit=limit).hits if ok(h.item)]
    return sorted((i for i in search.keep(v.items(), {}) if ok(i)), key=lambda i: (i.date, i.title), reverse=True)[:limit]


def line(i: Item) -> str:
    color = {"产品": 34, "故障案例": 33, "安装指南": 36, "调试指南": 36}.get(i.type, 90)
    tail = " ".join(x for x in (i.get("型号") if i.get("型号") not in i.title else "", *(i.get("项目") or []), i.status if i.status not in ("", "在用") else "", "机密" if i.level == "机密" else "") if x)
    return f"{i.id}\t\033[{color}m{cli.pad(i.type, 9)}\033[0m{i.title}  \033[90m{tail}\033[0m".replace("\n", " ")


def helper(argv: list[str]) -> int:
    cfg, (what, *rest) = config.load(), argv
    if what == "rows":
        # 每行末尾带着它是哪个视图、哪句查询的结果：输入比搜索快时，界面据此不动旧结果
        text, view = rest[0] if rest else "", _state("view") or VIEWS[0]
        of = f"{view}:{text}".replace("\t", " ")
        with _view(cfg) as v:
            found = rows(v, view, text)
        for i in found:
            print(f"{line(i)}\t{of}")
        if not found:
            print(f"\t\033[90m没有符合条件的内容\033[0m\t{of}")
    elif what == "preview":
        if rest and rest[0]:
            with _view(cfg) as v:
                i = v.by_id(rest[0])
                print(cli.details(v, i, 200) if i else "内容已改动，按 ^R 重新载入")
        else:
            print("^A 记一条，^N 按模板新建，^G 收录文件")
    elif what == "home":
        a = cli.arguments(["list", *scope_args()])
        a.cfg, a.scope = cfg, cfg.scope(a.company, a.level)
        print("\n".join(home(a)))
    elif what == "view":
        _state("view", VIEWS[(VIEWS.index(_state("view") or VIEWS[0]) + int(rest[0])) % len(VIEWS)])
    elif what == "actions":
        for k, label in (ITEM if rest and rest[0] else MORE).items():
            print(f"{k}\t{label}")
    elif what == "act":
        return act(rest[0], rest[1] if len(rest) > 1 else "", cfg)
    return 0


# ── 动作：问清参数，再走 cli 的同一条命令 ─────────────

ITEM = {"open": "打开", "reveal": "在访达中定位", "edit": "编辑笔记或资料卡", "field": "修改字段", "link": "关联其他内容", "ai": "分类、标签和摘要", "organize": "整理正文", "version": "版本", "lookup": "查询库存、设备、项目和文档",
        "export": "脱敏导出"}
MORE = {"new": "新建产品、案例或指南", "file": "收录文件", "refresh": "扫描来源并更新索引", "check": "检查问题", "library": "新建库", "source": "添加扫描来源", "config": "查看设置", "undo": "撤销最近的操作"}


def pick(question: str) -> str:
    """选另一条：输关键词再选编号；回车取消。"""
    text = ask(f"{question}（关键词，回车取消）")
    if not text:
        return ""
    with _view(config.load()) as v:
        found = rows(v, VIEWS[0], text, 15)
    for n, i in enumerate(found, 1):
        print(f"{n:>3}) {i.type}  {i.title}")
    got = ask("选编号，回车取消") if found else print("没有找到") or ""
    return found[int(got) - 1].id if got.isdigit() and 1 <= int(got) <= len(found) else ""


def act(what: str, id_: str, cfg) -> int:
    try:
        return _act(what, id_, cfg)
    except (KeyboardInterrupt, EOFError):
        print("\n已取消")
        return 130
    except KbError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2


def _library(cfg) -> list[str]:
    a = cli.arguments(["list", *scope_args()])
    found = cfg.scope(a.company, a.level).libraries
    if len(found) < 2:
        return []
    got = choose("写到哪个库", [x.name for x in found])
    if not got:
        raise KeyboardInterrupt
    return ["--library", got]


def _act(what: str, id_: str, cfg) -> int:
    if what in ("open", "lookup", "export"):
        return go(what, id_)
    if what == "reveal":
        return go("open", id_, "--reveal")
    if what == "edit":
        return go("edit", id_)
    if what == "field":
        key = choose("字段", list(notes.FIELD))
        if not key:
            return 0
        value = choose(key, list(notes.VALUES[key])) if key in notes.VALUES else ask(f"{key}，留空清除")
        return go("edit", id_, "--set", f"{key}={value}") if value or key not in notes.VALUES else 0
    if what == "link":
        kind = choose("关系", list(notes.RELATION))
        other = pick("对方") if kind else ""
        return go("link", id_, kind, other) if other else 0
    if what in ("ai", "organize"):
        model = choose("用什么处理", ["本地规则", *cli.ai.MODELS], "本地规则")
        return go("ai", id_, *(["--do", "整理"] if what == "organize" else []), *(["--model", model] if model != "本地规则" else []))
    if what == "version":
        go("version", id_)
        do = choose("版本", ["存为新版本", "和现在比较", "改用某个版本"])
        if do == "存为新版本":
            why = ask("变更说明，回车取消")
            return go("version", id_, "save", "--note", why) if why else 0
        if do:
            n = ask("版本号，回车取消")
            return go("version", id_, "diff" if do == "和现在比较" else "use", n) if n else 0
        return 0
    if what == "note":
        text = ask("记什么，回车取消")
        return go("add", *_library(cfg), text) if text else 0
    if what == "file":
        got = [str(Path(f).expanduser().absolute()) for f in shlex.split(ask("文件（可以拖进来，回车取消）"))]
        return go("add", *_library(cfg), *got) if got else 0
    if what == "new":
        kind = choose("类型", list(notes.TYPES))
        title = ask("标题，回车取消") if kind else ""
        if not title:
            return 0
        extra = [x for k in ("品牌", "型号") if (v := ask(f"{k}，可留空")) for x in ("--set", f"{k}={v}")] if kind == "产品" else []
        return go("new", *_library(cfg), kind, title, *extra)
    if what == "library":
        name = ask("库名，回车取消")
        if not name:
            return 0
        at, owner = ask("目录（完整路径）"), ask("所属公司，留空为共享")
        return cli.main(["config", "library", name, "--dir", at, *(["--owner", owner] if owner else [])])
    if what == "source":
        a = cli.arguments(["list", *scope_args()])
        name = choose("哪个库", [x.name for x in cfg.scope(a.company, a.level).libraries])
        at = ask("扫描的目录（完整路径，只读）") if name else ""
        return cli.main(["config", "source", name, "--dir", at]) if at else 0
    if what in ("refresh", "check", "undo"):
        return go(what)
    if what == "config":
        return cli.main(["config"])
    raise KbError(f"没有动作 {what}")


# ── 没有 fzf 时的编号菜单 ─────────────────────────────

def menu(cfg) -> int:
    name, text = VIEWS[0], ""
    a = cli.arguments(["list", *scope_args()])
    while True:
        a.cfg, a.scope = cfg, cfg.scope(a.company, a.level)
        print("\n" + "\n".join(cli.home_lines(cli.status(a))))
        with _view(cfg) as v:
            found = rows(v, name, text, 30)
        print(f"\n{name}{f'  搜索：{guard.shown(text)}' if text else ''}")
        for n, i in enumerate(found, 1):
            print(f"{n:>3}  {cli.pad(i.type, 10)}{i.title}")
        got = ask("编号选一条，/ 搜索，v 视图，a 速记，g 更多，q 退出")
        if got in ("", "q"):
            return 0
        if got.startswith("/"):
            text = got[1:].strip() or ask("搜索，留空清除")
        elif got == "v":
            name = choose("视图", VIEWS) or name
        elif got == "a":
            act("note", "", cfg)
        elif got == "g" or (got.isdigit() and 1 <= int(got) <= len(found)):
            table, id_ = (MORE, "") if got == "g" else (ITEM, found[int(got) - 1].id)
            if what := choose("操作", list(table.values())):
                act(next(k for k, label in table.items() if label == what), id_, cfg)
                cfg = config.load()
