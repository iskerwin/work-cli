"""选择界面：有 zsh 和够新的 fzf 就用 tui.zsh（zsh-ui 外观），否则用编号菜单。动作都走 cli 的同一套命令，照样先预览再确认。"""
from __future__ import annotations

import contextlib
import io
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import DocError, archive, books, bundle, clauses, cli, config, convert, db, finalize, library, quotes
from .config import Config

SCRIPT = Path(__file__).with_name("tui.zsh")
VIEWS = ("档案", "报价", "合同", "待处理", "模板")


def fzf_ready() -> bool:
    if not shutil.which("zsh") or not shutil.which("fzf"):
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_DEFAULT")}
    out = subprocess.run(["fzf", "--version"], capture_output=True, text=True, env=env, check=False).stdout
    m = re.match(r"(\d+)\.(\d+)", out)
    return bool(m) and (int(m[1]), int(m[2])) >= (0, 58)


def first_view() -> str:
    return "档案" if archive.search() else "模板"


def status(cfg: Config) -> dict[str, str]:
    """现状和下一步：只数数、看设置，不列标题和客户，也不翻项目文件夹。"""
    root = cfg.root
    out = {"根目录": str(root) + ("" if root.is_dir() else "（不存在）") if root else "还没有设置"}
    n = due = 0
    if not db.path().is_file():
        out["档案"] = "还没有，第一次登记时创建"
    else:
        try:
            n, due = db.one("SELECT count(*) n FROM archive")["n"], len(archive.reminders(cfg))
            out["档案"] = f"{n} 份，{due} 份待处理"
        except (DocError, sqlite3.DatabaseError) as e:
            return out | {"档案": f"读不了：{e}", "下一步": "doc config restore <备份文件>（从备份恢复）"}
    if not root or not root.is_dir():
        step = "doc config set 根目录=~/Work（换成放各公司文件夹的目录；不设置也能看模板 doc list）"
    elif not all(books.path(cfg, role).is_file() for role in books.FILES):
        step = "doc config base init（新建公司、客户等基础资料表）"
    elif due:
        step = "doc list --due（查看到期和久未签署的档案）"
    elif not n:
        step = "doc quote new <标题>（新建报价），或 doc adopt --project <项目>（登记历史文件）"
    else:
        step = "doc list --archive（查看档案），或 doc quote new <标题>（新建报价）"
    return out | {"下一步": step}


def head(cfg: Config) -> str:
    """界面顶部的两行：现状；下一步。没配置好时指出界面里的入口。"""
    got = status(cfg)
    key = {"doc config set": "^G 设置根目录", "doc config base": "^G 新建基础资料", "doc list --due": "⇥ 待处理", "doc quote new": "^N 新建报价"}
    tip = next((v for k, v in key.items() if got["下一步"].startswith(k)), "")
    return f"根目录 {got['根目录']} · 档案 {got['档案']}\n下一步 {got['下一步']}" + (f" · {tip}" if tip else "")


def run(cfg: Config) -> int:
    if not fzf_ready():
        return menu(cfg)
    with tempfile.TemporaryDirectory(prefix="doc-tui-") as state:
        env = os.environ | {"DOC_PYTHON": sys.executable, "DOC_TUI_STATE": state, **({"DOC_WORK": str(cfg.root)} if cfg.root else {})}
        (Path(state) / "view").write_text(first_view(), encoding="utf-8")
        # ^C 会同时发给整组进程：这里接住不管，界面和动作各自处理。不用 SIG_IGN，它会传给子进程
        old = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            return subprocess.run(["zsh", "-f", str(SCRIPT)], env=env, check=False).returncode
        finally:
            signal.signal(signal.SIGINT, old)


# ── 列表和预览 ──────────────────────────────────────────

def rows(cfg: Config, view: str) -> list[tuple[str, str]]:
    """(键, 一行文字)。键是 t:模板名 或 a:档案 ID。"""
    if view == "模板":
        return [(f"t:{t.name}", f"{cli.pad(t.name, 22)}{cli.group_label(t.group)}") for t in library.load() if t.builtin]
    if view == "待处理":
        return [(f"a:{a['id']}", f"{_line(a)}  {why}") for a, why in archive.reminders(cfg)]
    kinds = {"报价": ("报价",), "合同": ("合同", "协议")}.get(view)
    return [(f"a:{a['id']}", _line(a)) for a in archive.search() if not kinds or a["kind"] in kinds]


def _line(a: dict) -> str:
    return f"{cli.pad(archive.label(a), 16)}{cli.pad(cli.cut(a['title'], 36), 38)}{cli.pad(a['state'], 8)}{cli.cut(a['party_name'], 24)}"


def preview(key: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        cli.main(["show", key[2:]])
    return out.getvalue()


# ── 动作：问几个问题，拼成一条命令 ──────────────────────────

Flow = Callable[[Config, str], "list[str] | None"]


def need(question: str) -> str:
    if not (got := cli.ask(question)):
        raise EOFError
    return got


def pick(question: str, words: dict[str, str] | list[str]) -> str:
    """选一个固定词；取消就回到列表。"""
    if isinstance(words, dict):
        show = {f"{cli.pad(k, 16)}{v}": k for k, v in words.items()}
        got = show.get(cli.choose(question, list(show)), "")
    else:
        got = cli.choose(question, words)
    if not got:
        raise EOFError
    return got


def option(flag: str, value: str) -> list[str]:
    return [flag, value] if value else []


def which(cfg: Config, must: bool = False) -> str:
    """选项目，返回文件夹的完整路径。"""
    every = {f"{p.company}/{p.name}": str(p.folder) for p in archive.projects(cfg)}
    if not every:
        if must:
            raise DocError("根目录里没有项目；先设置 doc config set 根目录=<文件夹>")
        return ""
    skip = [] if must else ["不放进项目"]
    return every.get(pick("哪个项目", [*skip, *every]), "")


def simple(*args: str) -> Flow:
    return lambda cfg, x: [*args, x] if x else list(args)


def file_of(question: str) -> str:
    return need(question).strip("'\"").replace("\\ ", " ")


def quote_new(cfg: Config, _: str) -> list[str]:
    where = which(cfg)
    title = need("报价标题")
    customer, source = cli.ask("客户，可以留空"), cli.ask("客户清单或底价单文件，可以留空").strip("'\"").replace("\\ ", " ")
    items = []
    while not source and (got := cli.ask("明细（名称=网线,数量=380,单位=米,进价=2），留空结束")):
        items += ["--item", got]
    return ["quote", "new", title, *option("--project", where), *option("--customer", customer), *option("--from", source), *items]


def quote_set(cfg: Config, x: str) -> list[str]:
    key = pick("改哪项设置", quotes.HEAD)
    return ["quote", "edit", x, "--set", f"{key}={cli.ask(f'{key}，留空清除')}"]


def contract_new(cfg: Config, _: str, quote: str = "") -> list[str]:
    kind = pick("哪种合同", {k: v[2] for k, v in clauses.TYPES.items()})
    if quote:
        return ["contract", "new", kind, "--quote", quote]
    where = which(cfg)
    return ["contract", "new", kind, *option("--project", where), "--party", need("对方名称")]


def contract_fill(cfg: Config, x: str) -> list[str]:
    values = []
    while got := cli.ask("要填的空（质保期=24 个月），留空结束"):
        values += ["--fill", got]
    if not values:
        raise EOFError
    return ["contract", "edit", x, *values]


def state(cfg: Config, x: str) -> list[str]:
    return ["edit", x, "--state", pick("改成什么状态", archive.states(archive.find(x)["kind"]))]


def final(cfg: Config, x: str) -> list[str]:
    if Path(x).is_absolute() or not x:
        return ["finalize", file_of("文件"), "--kind", pick("按哪种定稿", finalize.DESC)]
    return ["finalize", x]


def pdf(cfg: Config, _: str) -> list[str]:
    what = pick("怎么处理", {"转换格式": "Word、Excel、PDF 和旧 doc、xls 互转", **convert.PDF})
    files = [file_of("文件")]
    if what == "转换格式":
        return ["convert", *files, *option("-o", cli.ask("输出文件，留空为同名 PDF"))]
    while what in ("合并", "图片转 PDF") and (got := cli.ask("下一个文件，留空结束")):
        files.append(got.strip("'\"").replace("\\ ", " "))
    extra = ["--text", need("水印文字")] if what == "水印" else ["--pages", need("页码（如 1-3,5）")] if what == "提取" else []
    return ["convert", *files, "--pdf", what, *extra]


def pack(action: str) -> Flow:
    def go(cfg: Config, _: str) -> list[str]:
        where = which(cfg, True)
        return ["bundle", action, where, "--type", pick("项目类型", bundle.TYPE), *(["--stage", pick("哪个阶段", bundle.STAGE)] if action == "make" else [])]
    return go


TEMPLATE: dict[str, tuple[str, Flow]] = {
    "show": ("查看要求", simple("show")), "use": ("复制到项目", lambda cfg, x: ["use", x, which(cfg, True)]), "new": ("让模型起草", lambda cfg, x: ["new", x, need("给谁、做什么、数量和金额")]),
    "preview": ("另存预览", simple("template", "preview"))}
COMMON: dict[str, tuple[str, Flow]] = {"show": ("查看详情", simple("show")), "open": ("打开文件", simple("edit"))}
QUOTE: dict[str, tuple[str, Flow]] = {
    "detail": ("查看明细和毛利", simple("quote", "show")), "open": COMMON["open"],
    "item": ("添加明细", lambda cfg, x: ["quote", "edit", x, "--item", need("明细（名称=网线,数量=380,单位=米,进价=2）")]),
    "change": ("修改明细", lambda cfg, x: ["quote", "edit", x, "--change", need("改哪项（L1:单价=560 或 C1:进价=480）")]),
    "set": ("修改设置", quote_set), "sync": ("合并手工改动", simple("quote", "sync")), "compare": ("比较上一版", simple("quote", "compare")),
    "final": ("定稿", final), "contract": ("起草合同", lambda cfg, x: contract_new(cfg, "", x)), "state": ("改状态", state), "show": COMMON["show"]}
CONTRACT: dict[str, tuple[str, Flow]] = {
    **COMMON, "fill": ("填空", contract_fill), "review": ("检查合同", simple("contract", "review")), "compare": ("和修订稿比较", lambda cfg, x: ["contract", "compare", x, file_of("修订稿文件")]),
    "final": ("定稿", final), "sign": ("登记签署件", lambda cfg, x: ["contract", "sign", x, file_of("双方签署的扫描件")]), "state": ("改状态", state)}
OTHER: dict[str, tuple[str, Flow]] = {**COMMON, "final": ("定稿", final), "state": ("改状态", state)}
GLOBAL: dict[str, tuple[str, Flow]] = {
    "quote": ("新建报价", quote_new), "contract": ("起草合同", contract_new), "bundle": ("查看项目缺哪些资料", pack("check")), "make": ("补齐资料草稿", pack("make")),
    "check": ("检查文件", lambda cfg, _: ["check", file_of("文件")]), "convert": ("转换格式和处理 PDF", pdf), "final": ("定稿文件", lambda cfg, _: final(cfg, "")),
    "price": ("查进价历史", lambda cfg, _: ["quote", "price", need("名称、品牌、规格或供应商")]), "adopt": ("登记项目里的历史文件", lambda cfg, _: ["adopt", "--project", which(cfg, True)]),
    "ask": ("让模型处理文件", lambda cfg, _: ["ask", need("要做什么"), *[f for f in [cli.ask("文件，可以留空").strip("'\"").replace("\\ ", " ")] if f]]),
    "base": ("查看基础资料", simple("config", "base")), "config": ("查看设置", simple("config", "show")),
    "root": ("设置根目录", lambda cfg, _: ["config", "set", f"根目录={file_of('放各公司文件夹的目录（如 ~/Work）')}"]), "init": ("新建基础资料", simple("config", "base", "init")), "history": ("操作历史", simple("history")),
    "undo": ("撤销最近一次操作", simple("undo"))}


def actions(key: str) -> dict[str, tuple[str, Flow]]:
    if not key:
        return GLOBAL
    if key.startswith("t:"):
        return TEMPLATE
    kind = archive.find(key[2:])["kind"]
    return QUOTE if kind == "报价" else CONTRACT if kind in ("合同", "协议") else OTHER


def act(cfg: Config, what: str, key: str) -> int:
    """执行一个动作；^C、空回答只取消这个动作。"""
    try:
        table = actions(key)
        if what not in table:
            raise DocError(f"没有动作 {what}")
        args = table[what][1](cfg, key[2:])
    except (KeyboardInterrupt, EOFError):
        print("\n已取消")
        return 130
    except DocError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2
    return cli.main(args)


# ── 给 tui.zsh 调用的：python -m doc _tui <动作> ──────────────

def _state(name: str, default: str = "") -> str:
    try:
        return (Path(os.environ["DOC_TUI_STATE"]) / name).read_text(encoding="utf-8").strip() or default
    except FileNotFoundError:
        return default


def helper(argv: list[str]) -> int:
    cfg, (what, *rest) = config.load(), argv
    if what == "rows":
        (Path(os.environ["DOC_TUI_STATE"]) / "head").write_text(head(cfg), encoding="utf-8")  # 每次回到列表都重新看现状
        for key, text in rows(cfg, _state("view", "模板")):
            print(f"{key}\t{text}")
    elif what == "preview":
        print(preview(rest[0]) if rest and rest[0] else "没有符合条件的文档")
    elif what == "view":
        at = (VIEWS.index(_state("view", "模板")) + int(rest[0])) % len(VIEWS)
        (Path(os.environ["DOC_TUI_STATE"]) / "view").write_text(VIEWS[at], encoding="utf-8")
    elif what == "actions":
        for k, (label, _) in actions(rest[0] if rest else "").items():
            print(f"{k}\t{label}")
    elif what == "act":
        return act(cfg, rest[0], rest[1] if len(rest) > 1 else "")
    return 0


# ── 没有 fzf 时的编号菜单 ─────────────────────────────

def menu(cfg: Config) -> int:
    view, query = first_view(), ""
    while True:
        got = [(k, t) for k, t in rows(cfg, view) if query.lower() in t.lower()]
        print(f"\n{head(config.load())}\n\n{view}{f'  搜索：{query}' if query else ''}")
        for n, (_, text) in enumerate(got, 1):
            print(f"{n:>3}  {text}".rstrip())
        answer = cli.ask("编号选文档，v 视图，/ 搜索，g 更多，u 撤销，q 退出")
        if answer in ("q", ""):
            return 0
        if answer == "v":
            view = cli.choose("视图", list(VIEWS)) or view
        elif answer.startswith("/"):
            query = answer[1:].strip() or cli.ask("搜索，留空清除")
        elif answer == "u":
            act(cfg, "undo", "")
        elif answer == "g" or answer.isdigit() and 1 <= int(answer) <= len(got):
            key = "" if answer == "g" else got[int(answer) - 1][0]
            table = actions(key)
            if what := cli.choose("做什么", [label for label, _ in table.values()]):
                act(cfg, next(k for k, (label, _) in table.items() if label == what), key)
