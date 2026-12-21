"""给 can 读的自我说明，以及 zsh 补全。补全、-h 和校验用同一份命令定义，不另写一份。"""
from __future__ import annotations

import argparse
from . import usage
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
# 只读的命令。list、report 的 --export 和 price calc --doc 只在写明时另存一个新文件，主要用途仍是查看
READS = {"list", "show", "report", "history", "price compare", "price calc", "scan code", "config show"}
# 会写，但 undo 冲销不了：没有单据
NO_UNDO = {"undo", "item label", "config backup", "config restore"}
# 每个命令的示例：-h 和 --describe-commands 同一份
EXAMPLES = {
    "stock": ["stock", "stock list", "stock report", "stock purchase add 网线 5箱 --price 610 --supplier 示例供应商", "stock inventory issue 网线 380米 --project 滨江"],
    "stock list": ["stock list", "stock list 库存 网线 --location 主仓", "stock list 采购 --supplier 示例供应商", "stock list 物品 --export 物品.xlsx"],
    "stock show": ["stock show 网线", "stock show CG-20261218-A2B3-0001"],
    "stock item": ["stock item add 网线 --set 单位=米,管理=分段 --pack 箱=305", "stock item label 网线 --out 标签.html"],
    "stock item add": ["stock item add 网线 --set 单位=米,管理=分段 --pack 箱=305", "stock item add 水晶头 --set 单位=个,最低库存=50 -n"],
    "stock item edit": ["stock item edit 网线 --set 最低库存=305", "stock item edit 网线 --barcode 690001 -n"],
    "stock item label": ["stock item label 网线 水晶头 --out 标签.html", "stock item label 网线 --out 标签.png -n"],
    "stock supplier": ["stock supplier add 示例供应商 --set 结算=账期,账期=30"],
    "stock supplier add": ["stock supplier add 示例供应商 --set 结算=账期,账期=30"],
    "stock supplier edit": ["stock supplier edit 示例供应商 --set 电话=020-12345678 -n"],
    "stock purchase": ["stock purchase add 网线 5箱 --price 610 --supplier 示例供应商", "stock purchase plan 滨江 -n"],
    "stock purchase add": ["stock purchase add 网线 5箱 --price 610 --supplier 示例供应商 --fee 运费=60", "stock purchase add 水晶头 100 --price 0.5 --supplier 示例供应商 --kind 快速 --paid 全部 -n"],
    "stock purchase need": ["stock purchase need 网线 380米 --project 滨江"],
    "stock purchase plan": ["stock purchase plan 滨江 -n", "stock purchase plan 滨江 --no-reserve"],
    "stock purchase order": ["stock purchase order CG-20261218-A2B3-0001"],
    "stock purchase price": ["stock purchase price CG-20261218-A2B3-0001 --row 1 --price 600/箱 --tax 13%"],
    "stock purchase return": ["stock purchase return CG-20261218-A2B3-0001 --line 行=1,数量=1箱 --mode 换货", "stock purchase return CG-20261218-A2B3-0001 --line 行=1,数量=1箱 -n"],
    "stock purchase close": ["stock purchase close CG-20261218-A2B3-0001 --note 剩余不要了"],
    "stock inventory": ["stock inventory receive CG-20261218-A2B3-0001", "stock inventory issue 网线 380米 --project 滨江"],
    "stock inventory receive": ["stock inventory receive CG-20261218-A2B3-0001", "stock inventory receive CG-20261218-A2B3-0001 --line 行=1,数量=3箱 --location 主仓 -n"],
    "stock inventory add": ["stock inventory add 网线 700米 --price 2 --location 主仓"],
    "stock inventory issue": ["stock inventory issue 网线 380米 --project 滨江", "stock inventory issue 水晶头 20 --person 张三 -n"],
    "stock inventory consume": ["stock inventory consume 水晶头 20 --project 滨江"],
    "stock inventory return": ["stock inventory return 网线 '20;10' --from LY-20261218-A2B3-0001"],
    "stock inventory lend": ["stock inventory lend 网线钳 1 --person 张三 --due 2026-12-31"],
    "stock inventory giveback": ["stock inventory giveback --from JC-20261218-A2B3-0001"],
    "stock inventory transfer": ["stock inventory transfer 网线 1箱 --to 分仓", "stock inventory transfer 网线 1箱 --to 分仓 --transit -n"],
    "stock inventory arrive": ["stock inventory arrive DB-20261218-A2B3-0001"],
    "stock inventory inspect": ["stock inventory inspect 水晶头 20 --result 良品"],
    "stock inventory scrap": ["stock inventory scrap 水晶头 5 --note 进水"],
    "stock inventory count": ["stock inventory count 盘点表.xlsx --export", "stock inventory count 盘点表.xlsx -n"],
    "stock inventory adjust": ["stock inventory adjust KC-A2B3-0001 300 --note 量错"],
    "stock inventory reserve": ["stock inventory reserve 网线 380米 --project 滨江 --until 2026-12-31"],
    "stock inventory release": ["stock inventory release --project 滨江", "stock inventory release --expired -n"],
    "stock settle": ["stock settle pay 6000 --order CG-20261218-A2B3-0001", "stock settle invoice 24440001 6000 --order CG-20261218-A2B3-0001"],
    "stock settle pay": ["stock settle pay 6000 --order CG-20261218-A2B3-0001 --method 对公转账", "stock settle pay 9000 --order CG-20261218-A2B3-0001 --order CG-20261218-A2B3-0002=3000 -n"],
    "stock settle apply": ["stock settle apply FK-20261218-A2B3-0001 --order CG-20261218-A2B3-0001"],
    "stock settle refund": ["stock settle refund FK-20261218-A2B3-0001 500"],
    "stock settle invoice": ["stock settle invoice 24440001 6000 --order CG-20261218-A2B3-0001 --tax 690.27"],
    "stock settle match": ["stock settle match 24440001 --order CG-20261218-A2B3-0001"],
    "stock settle reimburse": ["stock settle reimburse FK-20261218-A2B3-0001 --ref 202612"],
    "stock price": ["stock price compare 网线", "stock price calc --project 滨江"],
    "stock price quote": ["stock price quote --supplier 示例供应商 --line 物品=网线,单价=600/箱,税率=13% --until 2026-12-31"],
    "stock price compare": ["stock price compare 网线 --basis 含税"],
    "stock price calc": ["stock price calc 网线 380米 --factor 1.2", "stock price calc --project 滨江 --install '单位=50/台'", "stock price calc --project 滨江 --rounding 元 --doc 底价.json"],
    "stock price batch": ["stock price batch PC-A2B3-0001 2 --estimate"],
    "stock scan": ["stock scan add 送货单.pdf", "stock scan confirm SM-20261218-A2B3-0001"],
    "stock scan add": ["stock scan add 送货单.pdf -n", "stock scan add 付款截图.png --order CG-20261218-A2B3-0001"],
    "stock scan confirm": ["stock scan confirm SM-20261218-A2B3-0001 --set 金额=100 -n"],
    "stock scan ignore": ["stock scan ignore SM-20261218-A2B3-0001"],
    "stock scan code": ["stock scan code 690001", "stock scan code 条码照片.jpg"],
    "stock report": ["stock report", "stock report 项目 --project 滨江", "stock report 对账 --supplier 示例供应商 --export 对账.xlsx"],
    "stock adopt": ["stock adopt 物品 物品.xlsx --template", "stock adopt 物品 物品.xlsx -n", "stock adopt 期初 期初.xlsx --location 主仓"],
    "stock config": ["stock config show", "stock config company 示例公司"],
    "stock config show": ["stock config show"],
    "stock config set": ["stock config set 默认公司 示例公司", "stock config set 报价系数 1.2 -n"],
    "stock config company": ["stock config company 示例公司", "stock config company 示例客户 --set 类型=客户"],
    "stock config location": ["stock config location 主仓"],
    "stock config project": ["stock config project 滨江 --set 公司=示例公司"],
    "stock config backup": ["stock config backup", "stock config backup 库存备份.db -y"],
    "stock config restore": ["stock config restore 库存备份.db -n", "stock config restore 库存备份.db"],
    "stock history": ["stock history", "stock history --kind 采购 --since 2026-12-01"],
    "stock undo": ["stock undo CG-20261218-A2B3-0001 -n", "stock undo CG-20261218-A2B3-0001 --note 重复登记"],
}


READS.update(usage.COMMANDS)
EXAMPLES.update({f"stock {key}": lines for key, lines in usage.EXAMPLES.items()})


def tasks() -> list[dict]:
    here = Path(__file__)
    source = "~/" + str(here.relative_to(Path.home())) if here.is_relative_to(Path.home()) else str(here)
    return [{"group": "采购库存", "task": t, "how": "run", "run": run, "keywords": k, **({"then": then} if then else {}), "source": f"{source}:{n}"} for n, (t, run, k, then) in enumerate(TASKS, 11)]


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
        out.append({"path": path, "parent": path.rpartition(" ")[0], "usage": " ".join([path, *marks]), "desc": text, "help": p.format_help(), "examples": EXAMPLES[path],
                    "options": [{"flag": x.option_strings[-1] if x.option_strings else "", "value": "" if x.nargs == 0 else str(x.metavar), "required": bool(x.required), "type": "str", "default": None,
                                 "choices": list(x.choices or []), "desc": x.help % {}} for x in real],
                    "effect": "write" if leaf and name not in READS else "read", "undo": leaf and name not in READS | NO_UNDO})
    return {"version": 1, "commands": out, "moved": {}}


# ── zsh 补全 ──

def quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def entries(table: dict[str, str]) -> str:
    return " ".join(quote(f"{k.replace(':', chr(92) + ':')}:{v}") for k, v in table.items())


def grouped(groups, about: dict[str, str], quote, pad: str = "    ") -> list[str]:
    """按组列出命令的 zsh 语句，结果放在 ret。自己排版：_describe 每组各自对齐，组间会错开；
    local-ordered 是 dotfiles 里 fzf-tab 不重排的上下文。有候选要返回 0，否则 zsh 换匹配规则重跑，顺序会乱。"""
    wide = max(map(len, about))
    out = ['local curcontext="${curcontext%:*}:local-ordered"', "local -a found labels"]
    for title, names in groups:
        out += [f"found=( {' '.join(names)} )", f"labels=( {' '.join(quote(f'{n:<{wide}}  -- {about[n]}') for n in names)} )",
                f"compadd -V {quote(title)} -X {quote(title)} -l -d labels -a found && ret=0"]
    return [pad + x for x in out]


def complete(kind):
    """读取本机已登记的名称和有效单号，不建库，不写入价格和账户信息。"""
    import sqlite3
    from contextlib import closing
    from . import db

    path = db.db_path()
    if not path.is_file():
        return 0
    tables = {"物品": "item", "公司": "company", "位置": "location", "供应商": "supplier", "项目": "project"}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as con:
        for key, table in tables.items():
            if key == kind or kind == "编号" and key in ("物品", "项目", "供应商"):
                for name, in con.execute(f"SELECT name FROM {table} WHERE status='启用' ORDER BY name"):
                    if name.isprintable():
                        print(name)
        if kind in ("采购单", "编号", "单号"):
            for no, in con.execute("SELECT no FROM doc WHERE status='有效' AND (? != '采购单' OR kind='采购') ORDER BY id DESC LIMIT 200", (kind,)):
                print(no)
    return 0


def completion(top) -> str:
    from . import cli

    bodies: dict[str, str] = {}  # 补全函数体 → 函数名，相同的只写一份

    def func(body: str) -> str:
        return bodies.setdefault(body, f"_stock_{len(bodies) + 1}")

    def values(x) -> str:
        if x.dest == "topic":
            return func(f"  local -a found=( {entries(usage.TOPICS)} )\n  _describe -V -t tasks 任务 found")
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
        if x.metavar in ("物品", "公司", "位置", "供应商", "项目", "采购单", "编号", "单号"):
            return func('  local -a vals; vals=(${(f)"$(command stock _complete ' + x.metavar + ' 2>/dev/null)"}); compadd -a vals')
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
        groups = cli.GROUPS if path == "stock" else cli.ACTION_GROUPS.get(path.partition(" ")[2], {s.metavar: tuple(table)})
        out = [f"{depth}if (( CURRENT == 2 )); then", f"{depth}  if [[ $PREFIX == -* ]]; then _arguments {' '.join(specs)}; return; fi",
               f"{depth}  local ret=1", *grouped(groups.items(), table, quote, depth + "  "), f"{depth}  return ret", f"{depth}fi", f"{depth}shift words; (( CURRENT-- ))", f"{depth}case $words[1] in"]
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
