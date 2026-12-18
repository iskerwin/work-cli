"""给 can 读的自我说明，以及 zsh 补全。补全、-h 和校验用同一份命令定义，不另写一份。"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

TASKS = [
    ("打开采购库存选择界面", "stock", ["采购", "库存", "仓库", "进销存", "物料"], ""),
    ("新建采购单或登记零星采购", "stock purchase add <物品> <数量> --supplier <供应商>", ["采购单", "下单", "买东西", "历史采购"], "到货后 stock inventory receive <采购单>"),
    ("按项目需求预留库存并生成采购计划", "stock purchase plan <项目>", ["物料需求", "缺料", "采购计划", "预留"], "核对后 stock purchase order <采购单>"),
    ("登记采购到货入库", "stock inventory receive <采购单>", ["收货", "入库", "到货", "直送现场"], ""),
    ("领用材料到项目", "stock inventory issue <物品> <数量> --project <项目>", ["领料", "出库", "领用", "网线", "线缆"], "没用完的 stock inventory return --from <领用单>"),
    ("退回没用完的材料和线缆余料", "stock inventory return <物品> <数量> --from <领用单>", ["退库", "退料", "余料"], ""),
    ("登记工具和设备借出", "stock inventory lend <物品> <数量> --person <借用人>", ["借用", "归还", "工具"], "归还 stock inventory giveback --from <借出单>"),
    ("盘点库存并登记差异", "stock inventory count <盘点表.xlsx> --export", ["盘库", "盘点表", "差异"], "填好后 stock inventory count <盘点表.xlsx>"),
    ("登记供应商付款，合并付或分期付", "stock settle pay <金额> --order <采购单>", ["付款", "定金", "尾款", "预付款", "月结"], ""),
    ("登记供应商发票并关联采购单", "stock settle invoice <发票号> <金额> --order <采购单>", ["进项发票", "开票", "合并开票"], ""),
    ("核对供应商对账单", "stock report <内容> --supplier <供应商>", ["对账", "欠款", "未付"], "内容选「对账」，导出加 --export 对账.xlsx"),
    ("比较供应商价格", "stock price compare <物品>", ["比价", "历史最低", "进价"], ""),
    ("测算内部成本和报价", "stock price calc --project <项目>", ["成本", "底价", "报价系数", "1.15"], "导出给 doc：--doc <底价.json>"),
    ("识别送货单、发票和付款截图", "stock scan add <文件>", ["扫描", "OCR", "送货单", "回单"], "核对后 stock scan confirm <识别单>"),
    ("查看缺货、待付款、待开票和逾期提醒", "stock report", ["提醒", "缺货", "逾期", "待付款"], ""),
    ("备份采购库存数据库", "stock config backup", ["备份", "恢复"], ""),
]
READS = {"list", "show", "report", "history", "item label", "price compare", "price calc", "scan code", "config show", "config backup"}


def tasks() -> list[dict]:
    here = Path(__file__)
    source = "~/" + str(here.relative_to(Path.home())) if here.is_relative_to(Path.home()) else str(here)
    return [{"group": "采购库存", "task": t, "how": "run", "run": run, "keywords": k, **({"then": then} if then else {}), "source": f"{source}:10"} for t, run, k, then in TASKS]


def subs(p: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    return next((x for x in p._actions if isinstance(x, argparse._SubParsersAction)), None)


def walk(p: argparse.ArgumentParser, path: str = "stock", text: str = ""):
    """（路径，说明，解析器），从上到下。"""
    yield path, text or p.description, p
    if s := subs(p):
        for c in s._choices_actions:
            yield from walk(s.choices[c.dest], f"{path} {c.dest}", c.help)


def commands(top) -> dict:
    out = []
    for path, text, p in walk(top):
        real = [x for x in p._actions if not isinstance(x, (argparse._HelpAction, argparse._SubParsersAction))]
        name = path.partition(" ")[2]
        marks = [f"[{x.metavar}]" if x.nargs in ("?", "*") else f"<{x.metavar}>" for x in real if not x.option_strings]
        leaf = not subs(p)
        out.append({"path": path, "parent": path.rpartition(" ")[0], "usage": " ".join([path, *marks]), "desc": text, "help": p.format_help(), "examples": [],
                    "options": [{"flag": x.option_strings[-1] if x.option_strings else "", "value": "" if x.nargs == 0 else str(x.metavar), "required": bool(x.required), "type": "str", "default": None,
                                 "choices": list(x.choices or []), "desc": x.help % {}} for x in real],
                    "effect": "write" if leaf and name not in READS else "read", "undo": leaf and name not in READS and name not in ("undo", "config restore")})
    return {"version": 1, "commands": out, "moved": {}}


# ── zsh 补全 ──

def quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def entries(table: dict[str, str]) -> str:
    return " ".join(quote(f"{k.replace(':', chr(92) + ':')}:{v}") for k, v in table.items())


def completion(top) -> str:
    from . import cli

    bodies: dict[str, str] = {}  # 补全函数体 → 函数名，相同的只写一份

    def func(body: str) -> str:
        return bodies.setdefault(body, f"_stock_{len(bodies) + 1}")

    def values(x) -> str:
        if t := getattr(x, "words", None):
            return func(f"  local -a found=( {entries(t)} )\n  _describe -V -t values {quote(x.metavar)} found")
        if t := getattr(x, "fields", None):
            out = ["  compset -P '*[,，]'"]
            for k in t:
                if deep := cli.field_words(x, k):
                    out += [f"  if compset -P {quote(k + '=')}; then", f"    local -a found=( {entries(deep)} )", f"    _describe -V -t values {quote(k)} found; return", "  fi"]
            return func("\n".join([*out, "  if compset -P '*='; then _message 值; return; fi", f"  local -a found=( {entries(t)} )", "  _describe -V -t fields 字段 found -S '='"]))
        if t := getattr(x, "words_tail", None):
            return func(f"  if compset -P '*:*:'; then _message 分摊; elif compset -P '*=*:'; then\n    local -a found=( {entries(t)} )\n    _describe -V -t values 分摊方式 found\n  else _message '名称=金额'; fi")
        if t := getattr(x, "words_lead", None):
            return func(f"  if compset -P '*='; then _message 数值; return; fi\n  local -a found=( {entries(t)} )\n  _describe -V -t values 算法 found")
        return "_files" if getattr(x, "files", False) else " "

    def esc(text: str) -> str:
        return re.sub(r"([\[\]:\\])", r"\\\1", text % {})

    def node(path: str, p, depth: str) -> list[str]:
        specs = []
        for x in p._actions:
            if isinstance(x, argparse._SubParsersAction):
                continue
            tail = "" if x.nargs == 0 else f":{esc(x.metavar)}:{values(x)}"
            if x.option_strings:
                star = "*" if isinstance(x, argparse._AppendAction) else f"({' '.join(x.option_strings)})"
                specs += [quote(f"{star}{o}[{esc(x.help)}]{tail}") for o in x.option_strings]
            else:
                specs.append(quote({"*": "*", "+": "*", "?": ":"}.get(x.nargs, "") + tail))
        s = subs(p)
        if not s:
            return [f"{depth}_arguments -s -S " + f" \\\n{depth}  ".join(specs)]
        table = {c.dest: c.help for c in s._choices_actions}
        out = [f"{depth}if (( CURRENT == 2 )); then", f"{depth}  if [[ $PREFIX == -* ]]; then _arguments {' '.join(specs)}; return; fi",
               f"{depth}  local -a found=( {entries(table)} )", f"{depth}  _describe -V -t commands {s.metavar} found; return", f"{depth}fi", f"{depth}shift words; (( CURRENT-- ))", f"{depth}case $words[1] in"]
        for name in table:
            out += [f"{depth}  {name})", *node(f"{path} {name}", s.choices[name], depth + "    "), f"{depth}    ;;"]
        return [*out, f"{depth}esac"]

    main = node("stock", top, "  ")
    head = ["#compdef stock", "# 由 stock --print-completion 生成，不要手改；改了命令后重新生成（tests 会核对）", ""]
    helpers = [f"{name}() {{\n{body}\n}}" for body, name in bodies.items()]
    return "\n".join([*head, *helpers, "", "_stock() {", *main, "}", "", "if [[ ${funcstack[1]-} == _stock ]]; then", '  _stock "$@"', "else", "  compdef _stock stock", "fi"])


def emit(flag: str, top) -> None:
    if flag == "--describe":
        print("\n".join(json.dumps(t, ensure_ascii=False) for t in tasks()))
    elif flag == "--describe-commands":
        print(json.dumps(commands(top), ensure_ascii=False))
    else:
        print(completion(top))
