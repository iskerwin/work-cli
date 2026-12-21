"""命令行：14 个一级命令。写入都先预览再确认：-n 只看，-y 直接执行，--json 给脚本和 AI。"""
from __future__ import annotations

import argparse
from . import usage
import json
import sys
from pathlib import Path

from . import base, buying, excel, label, ledger, master, money, pricing, reports, scan, undo
from . import db as D
from .base import Conflict, StockError

DONE, PENDING, FAILED, NOT_RUN, CANCELLED = 0, 1, 2, 3, 130
YES = ("y", "yes", "是")  # 其他回答和回车都算不同意
COMMANDS = {
    "list": "列出物品、库存、采购单和资料", "show": "查看物品、单据、批次、设备或项目详情", "item": "管理物品、条码、包装换算和标签", "supplier": "管理供应商档案", "purchase": "管理需求、计划、采购单和供应商退货",
    "inventory": "办理入库、领用、退库、借还、调拨和盘点", "settle": "登记付款、退款、发票和报销", "price": "登记报价，比价和测算成本", "scan": "识别单据和条码，确认后入账", "report": "查看报表和提醒，导出 Excel",
    "adopt": "导入 Excel 资料、期初和历史采购", "config": "管理公司、位置、项目、设置和备份", "history": "查看操作历史", "undo": "冲销指定单据（有后续单据时先列出）"}
SETTING = {"默认公司": "没写公司时使用的公司", "默认位置": "没写位置时使用的仓库", "操作人": "记在单据上的操作人", "报价系数": "测算报价用的系数（默认 1.15）", "提前提醒天数": "到期前几天开始提醒（默认 7）", "盘点周期": "多少天没盘点时提醒（默认 90）",
           "涨价提醒": "单价和上次相差百分之几时提醒（默认 20）"}
NEED = {"物品": "物品编号、条码或名称", "数量": "数量和单位（如 5箱）", "需要日期": "什么时候要（如 2026-12-31）", "预算单价": "含税预算单价"}
OUT = {"物品": "物品编号、条码或名称", "数量": "数量和单位（如 380米）", "根数": "要几段同样长的（分段物品）", "批次": "指定批次", "库存": "指定库存行编号（如某一段线）", "序列号": "序列号，分号隔开", "所有者": "从哪家公司的库存取", "位置": "从哪个位置取"}
BACK = {"物品": "物品编号、条码或名称", "数量": "数量（多段余料用分号隔开，如 20;15）", "批次": "指定批次", "序列号": "序列号，分号隔开"}
RETURNED = {"行": "采购单的行号（单行时可省略）", "数量": "退回数量", "批次": "指定批次", "序列号": "序列号，分号隔开"}
OPEN = {k: v for k, v in excel.COLUMNS["期初"].items()}
QUOTE = {"物品": "物品编号、条码或名称", "单价": "含税单价（如 600/箱）", "不含税单价": "不含税单价（要写税率）", "税率": "税率（如 13%）", "数量": "起订数量"}
CALC = {"物品": "物品编号、条码或名称", "数量": "数量", "单价": "手工指定成本单价", "税率": "税率（如 13%）", "系数": "这一行单独用的系数"}
COND = {"良品": "可以正常领用", "待检": "等待质检，不能领用", "损坏": "已损坏，等待退换或报废"}


GROUPS = {  # 顶层 -h 和 Tab 按做事的顺序分组
    "查询与报表": ("list", "show", "report"), "采购与库存": ("purchase", "inventory", "scan"), "结算与价格": ("settle", "price"),
    "基础资料": ("item", "supplier", "adopt"), "系统设置": ("config",), "操作记录": ("history", "undo")}
ACTION_GROUPS = {  # Tab 里二级动作的分组；没列出的只有一种用途，不分组
    "purchase": {"采购计划": ("need", "plan"), "采购订单": ("add", "order", "price", "close"), "退货与换货": ("return",)},
    "inventory": {"入库与质检": ("receive", "add", "inspect"), "领用与退库": ("issue", "consume", "return"), "借还与调拨": ("lend", "giveback", "transfer", "arrive"),
                  "库存预留": ("reserve", "release"), "盘点与调整": ("count", "adjust", "scrap")},
    "scan": {"单据识别": ("add", "confirm", "ignore"), "物品查找": ("code",)},
    "settle": {"付款与退款": ("pay", "apply", "refund"), "发票与报销": ("invoice", "match", "reimburse")},
    "price": {"报价与比价": ("quote", "compare"), "成本测算": ("calc", "batch")},
    "config": {"系统设置": ("show", "set"), "基础资料": ("company", "location", "project"), "备份与恢复": ("backup", "restore")},
}


COMMANDS.update(usage.COMMANDS)
GROUPS["使用说明"] = tuple(usage.COMMANDS)


class Parser(argparse.ArgumentParser):
    def format_help(self) -> str:
        """中文标题，按显示宽度对齐；末尾是示例和写入的约定。"""
        from .describe import EXAMPLES

        tail = ["", "示例：", *(f"  {x}" for x in EXAMPLES[self.prog])]
        if self.prog == "stock":
            out = ["用法：stock [命令] [选项]", "", self.description, "", f"  {base.pad('stock', 12)}显示现状、下一步和常用任务"]
            for name, names in GROUPS.items():
                out += ["", f"{name}：", *(f"  {base.pad(n, 14)}{COMMANDS[n]}" for n in names)]
            out += ["", "选项：", *(f"  {base.pad(', '.join(x.option_strings), 24)}{x.help}" for x in self._actions if x.option_strings), *tail, "",
                    "写入先列预览再确认：-n 仅预览，-y 跳过确认（照样检查）；非交互时没有 -y 不执行。",
                    "退出码：0 完成或仅预览，1 冲突、重复或结果不完整，2 出错，3 没有确认、没有执行，130 取消。"]
            return "\n".join(out) + "\n"
        subs = [x for x in self._actions if isinstance(x, argparse._SubParsersAction)]
        opts = [x for x in self._actions if x.option_strings]
        args = [x for x in self._actions if not x.option_strings and x not in subs]
        marks = [f"[{x.metavar}]" if x.nargs in ("?", "*") else f"<{x.metavar}>…" if x.nargs == "+" else f"<{x.metavar}>" for x in args]
        need = [f"{x.option_strings[-1]} <{x.metavar}>" for x in opts if x.required]
        out = [" ".join(["用法：" + self.prog, *(f"<{x.metavar}>" for x in subs), *marks, *need, *(["[选项]"] if len(opts) > 1 else [])]), "", self.description or ""]

        def block(name, rows):
            if rows:
                size = min(34, max(base.width(a) for a, _ in rows) + 2)
                out.extend(["", f"{name}："])
                out.extend(f"  {base.pad(a, size)}{b}" if base.width(a) < size else f"  {a}\n  {' ' * size}{b}" for a, b in rows)

        for x in subs:
            block(x.metavar, [(c.dest, c.help) for c in x._choices_actions])
        block("参数", [(x.metavar, x.help) for x in args])
        block("选项", [(", ".join(x.option_strings) + ("" if x.nargs == 0 else f" <{x.metavar}>"), x.help % {"prog": self.prog}) for x in opts])
        if self.epilog:
            out += ["", self.epilog]
        out += tail
        if any("--yes" in x.option_strings for x in opts):
            out += ["", "写入前先列预览再确认；-n 不执行，返回 0；非交互时没有 -y 不执行，返回 3"]
        return "\n".join(out) + "\n"

    def error(self, message):
        for a, b in (("the following arguments are required: ", "缺少："), ("unrecognized arguments: ", "不认识的参数："), ("expected one argument", "后面要写内容"), ("expected at least one argument", "后面要写内容"), ("argument ", "参数 "),
                     ("invalid choice: ", "没有这个选择 "), ("choose from ", "可用："), ("invalid int value: ", "要写整数："), ("not allowed with ", "不能同时用 "), ("ambiguous option: ", "选项写得不完整：")):
            message = message.replace(a, b)
        raise StockError(f"{message}；用 {self.prog} -h 看用法")


def words(x, table: dict[str, str]):
    """固定取值：-h 末尾和 Tab 都逐个列出说明，写错时报出可用的。"""
    x.words = table
    x.choices = list(table)
    return x


def fields(x, table: dict[str, str]):
    """字段=值,字段=值：-h 和 Tab 列出字段，有固定取值的字段继续补值。"""
    x.fields = table
    return x


def files(x):
    x.files = True
    return x


def _add(sub, name: str, text: str, run=None) -> Parser:
    p = sub.add_parser(name, help=text, description=text, add_help=False, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    p.add_argument("-h", "--help", action="help", help="显示用法")
    if run:
        p.set_defaults(run=run)
        p.add_argument("--json", action="store_true", help="输出 JSON")
    return p


def _asks(p: Parser, yes: bool = True) -> Parser:
    """yes=False：只在写明时另存一个新文件的查询命令，不问，但可以先看。"""
    p.add_argument("-n", "--dry-run", action="store_true", help="仅预览改动，不执行")
    if yes:
        p.add_argument("-y", "--yes", action="store_true", help="跳过确认，直接执行")
    return p


def _writes(p: Parser, dated: bool = True, attach: bool = True) -> Parser:
    _asks(p)
    p.add_argument("--expect", type=int, metavar="版本", help="指定预览时的库版本（之后有改动就停止）")
    if dated:
        p.add_argument("--date", metavar="日期", help="指定业务日期（默认今天）")
        p.add_argument("--note", metavar="备注", default="", help="填写备注或原因")
    if attach:
        files(p.add_argument("--attach", metavar="文件", action="append", default=[], help="关联原始资料（仅记录路径，不移动文件）"))
    return p


def _lines(p: Parser, table: dict[str, str], quick: bool = True) -> Parser:
    if quick:
        p.add_argument("item", nargs="?", metavar="物品", help="物品编号、条码或名称（多种物品时用 --line）")
        p.add_argument("qty", nargs="?", metavar="数量", help="数量和单位（如 5箱、380米）")
    fields(p.add_argument("--line", action="append", default=[], metavar="字段=值,…", help="添加一行明细（可重复）"), table)
    p.set_defaults(table=table)
    return p


def _opts(p: Parser, *names: str, **other: str) -> Parser:
    table = {"owner": ("公司", "指定所有者公司"), "location": ("位置", "指定存放位置"), "project": ("项目", "指定项目"), "supplier": ("供应商", "指定供应商"), "company": ("公司", "指定公司"), "person": ("姓名", "指定人员"),
             "keeper": ("姓名", "指定保管人"), "since": ("日期", "指定起始日期"), "until": ("日期", "指定截止日期"), "handoff": ("编号", "填写交接记录编号（同一编号只入账一次）")}
    for n in names:
        meta, text = table[n]
        p.add_argument(f"--{n}", metavar=meta, default="", help=other.get(n, text))
    return p


def _group(sub, name: str):
    p = _add(sub, name, COMMANDS[name])
    return p.add_subparsers(dest="action", metavar="动作", title="动作", required=True, parser_class=Parser)


def build() -> Parser:
    top = Parser(prog="stock", description="采购、库存、结算和内部成本", add_help=False, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    top.add_argument("-h", "--help", action="help", help="显示用法")
    top.add_argument("--json", action="store_true", help="输出 JSON")
    top.add_argument("--describe", action="store_true", help="输出登记的任务（供 can 读取）")
    top.add_argument("--describe-commands", action="store_true", help="输出命令结构 JSON（供 can 读取）")
    top.add_argument("--print-completion", action="store_true", help="输出 zsh 补全脚本")
    sub = top.add_subparsers(dest="command", metavar="命令", title="命令", parser_class=Parser)

    p = _asks(_add(sub, "list", COMMANDS["list"], do_list), yes=False)
    words(p.add_argument("what", nargs="?", metavar="内容", default="物品", help="要列出的内容（默认物品）"), reports.LIST)
    p.add_argument("words", nargs="*", metavar="关键词", help="筛选关键词（需同时匹配）")
    _opts(p, "owner", "location", "project", "supplier")
    files(p.add_argument("--export", metavar="文件", help="导出为 Excel 或 CSV（不覆盖已有文件）"))

    p = _add(sub, "show", COMMANDS["show"], do_show)
    p.add_argument("name", metavar="编号", help="单号、物品、批次、库存编号、序列号、条码、项目或供应商")

    g = _group(sub, "item")
    p = _writes(_add(g, "add", "新增物品", do_master("item", True)), dated=False)
    p.add_argument("name", metavar="名称", help="物品名称")
    _master(p, "item")
    p = _writes(_add(g, "edit", "修改物品、条码或包装换算", do_master("item", False)), dated=False)
    p.add_argument("name", metavar="物品", help="物品编号、条码或名称")
    _master(p, "item", True)
    p = _asks(_add(g, "label", "生成二维码标签（不改库存）", do_label))
    p.add_argument("names", nargs="+", metavar="编号", help="物品编号，或库存行编号（每段线、每台设备单独一张）")
    files(p.add_argument("--out", metavar="文件", required=True, help="保存为 .html（可打印多张）或 .png（单张）"))

    g = _group(sub, "supplier")
    for act, text in (("add", "新增供应商"), ("edit", "修改供应商")):
        p = _writes(_add(g, act, text, do_master("supplier", act == "add")), dated=False)
        p.add_argument("name", metavar="名称", help="供应商名称")
        _master(p, "supplier", act == "edit")

    g = _group(sub, "purchase")
    p = _lines(_writes(_add(g, "add", "新建采购单（正式、快速或历史补录）", do_purchase)), buying.LINE)
    _opts(p, "supplier")
    p.add_argument("--price", metavar="单价", default="", help="填写含税单价（单行时用，不写为未知）")
    words(p.add_argument("--kind", metavar="方式", default="正式", help="指定采购方式（默认正式）"), buying.KIND)
    p.add_argument("--buyer", metavar="公司", default="", help="指定采购公司（默认取设置）")
    p.add_argument("--payer", metavar="公司", default="", help="指定付款公司（默认同采购公司）")
    p.add_argument("--owner", metavar="公司", default="", help="指定所有者公司（默认同采购公司）")
    p.add_argument("--plan", action="store_true", help="存为采购计划（确认后再下单）")
    p.add_argument("--fee", metavar="名称=金额:方式", action="append", default=[], help="添加附加费（默认按金额分摊，如 运费=100:数量）").words_tail = buying.FEE
    p.add_argument("--term", metavar="名称=金额@日期", action="append", default=[], help="添加分期（如 定金=30%%@2026-12-20，合计需等于应付）")
    p.add_argument("--due", metavar="日期", default="", help="指定应付日（默认按供应商结算方式计算）")
    p.add_argument("--arrive", metavar="日期", default="", help="指定预计到货日期")
    p.add_argument("--no-invoice", action="store_true", help="标记为不需要发票")
    p.add_argument("--location", metavar="位置", default="", help="指定收货位置（快速采购时用）")
    p.add_argument("--serials", metavar="序列号", default="", help="填写序列号（快速采购单行时用，分号隔开）")
    p.add_argument("--paid", metavar="金额", default="", help="同时登记付款（快速采购时用，全额写 全部）")
    p.add_argument("--person", metavar="姓名", default="", help="填写垫付人（个人垫付时）")
    p = _lines(_writes(_add(g, "need", "登记项目物料需求", do_need)), NEED)
    _opts(p, "project")
    p = _writes(_add(g, "plan", "按需求预留库存，缺口按供应商生成采购计划", do_plan), dated=False, attach=False)
    p.add_argument("project", metavar="项目", help="项目名称")
    p.add_argument("--no-reserve", action="store_true", help="只生成采购计划（不预留库存）")
    p.add_argument("--until", metavar="日期", default="", help="指定预留到期日")
    p.add_argument("--buyer", metavar="公司", default="", help="指定采购公司（默认取项目所属公司）")
    p.add_argument("--owner", metavar="公司", default="", help="指定所有者公司（默认同采购公司）")
    p = _writes(_add(g, "order", "确认采购计划并下单", do_order), dated=False)
    p.add_argument("no", metavar="采购单", help="采购单号（可写末尾几位）")
    p.add_argument("--version", type=int, metavar="版本", help="指定查看时的单据版本（已变化时停止）")
    p = _writes(_add(g, "price", "补录或修改单价，已领用的成本同步补差", do_reprice))
    p.add_argument("no", metavar="采购单", help="采购单号（可写末尾几位）")
    p.add_argument("--row", type=int, metavar="行号", default=1, help="指定第几行（默认第 1 行）")
    p.add_argument("--price", metavar="单价", required=True, help="填写新的含税单价（如 600/箱）")
    p.add_argument("--tax", metavar="税率", default="", help="填写税率（如 13%%）")
    p = _lines(_writes(_add(g, "return", "退货或换货给供应商", do_send_back)), RETURNED, quick=False)
    p.add_argument("no", metavar="采购单", help="采购单号（可写末尾几位）")
    words(p.add_argument("--mode", metavar="方式", default="退款", help="指定退货方式（默认退款）"), buying.RETURN)
    p.add_argument("--amount", metavar="金额", help="指定退款金额（默认按单价计算，可部分退款）")
    p.add_argument("--short", action="store_true", help="登记少收（没收到的不要了，只减少应付）")
    p = _writes(_add(g, "close", "关闭采购单，不再收货", do_close))
    p.add_argument("no", metavar="采购单", help="采购单号（可写末尾几位）")
    p.add_argument("--version", type=int, metavar="版本", help="指定查看时的单据版本（已变化时停止）")

    g = _group(sub, "inventory")
    p = _lines(_writes(_add(g, "receive", "按采购单收货，可分批", do_receive)), buying.RECEIVE, quick=False)
    p.add_argument("no", metavar="采购单", help="采购单号（不写 --line 时收齐全部待收）")
    _opts(p, "location", "project", "keeper", project="登记为厂家直发并计入该项目")
    p = _lines(_writes(_add(g, "add", "登记期初、客户提供等其他入库", do_opening)), OPEN)
    p.add_argument("--price", metavar="单价", default="", help="填写含税单价（不写为未知）")
    _opts(p, "owner", "location", owner="指定所有者（写客户名称时为客户提供，不计采购支出）")
    for act, text in (("issue", "领用出库，成本计入项目"), ("consume", "登记现场或办公消耗")):
        p = _lines(_writes(_add(g, act, text, do_spend)), OUT)
        _opts(p, "project", "company", "person", "owner", "location", "handoff", company="指定使用公司（可与所有者不同）", person="指定领用人")
        p.add_argument("--multi", action="store_true", help="允许用几段拼够长度（默认每段必须连续）")
    p = _lines(_writes(_add(g, "return", "退库，余料按段退回原批次", do_give_back)), BACK)
    p.add_argument("--from", dest="no", metavar="领用单", required=True, help="指定原领用单（不能超过未退数量）")
    _opts(p, "location", "keeper", "handoff")
    words(p.add_argument("--state", metavar="状态", default="良品", help="指定退回时的状态（默认良品）"), COND)
    p = _lines(_writes(_add(g, "lend", "借出（所有权不变）", do_lend)), OUT)
    _opts(p, "person", "company", "project", "owner", "location", person="指定借用人", company="指定借用公司", project="指定项目（可借该项目专用的库存）")
    p.add_argument("--due", metavar="日期", default="", help="指定应还日期")
    p.add_argument("--multi", action="store_true", help="允许用几段拼够长度（默认每段必须连续）")
    p = _lines(_writes(_add(g, "giveback", "归还借出的物品（默认全部归还）", do_returned)), BACK)
    p.add_argument("--from", dest="no", metavar="借出单", required=True, help="指定原借出单")
    _opts(p, "location")
    words(p.add_argument("--state", metavar="状态", default="良品", help="指定归还时的状态（默认良品）"), COND)
    p = _lines(_writes(_add(g, "transfer", "调拨位置、保管人或指定给项目（所有权不变）", do_transfer)), OUT)
    p.add_argument("--to", metavar="位置", required=True, help="指定调入位置")
    _opts(p, "project", "keeper", "owner", "location", location="指定调出位置", project="指定项目（调到现场时必填）")
    p.add_argument("--transit", action="store_true", help="先记为在途（到货后用 arrive 入位）")
    p.add_argument("--arrive", metavar="日期", default="", help="指定预计到货日期（配合 --transit）")
    p.add_argument("--multi", action="store_true", help="允许用几段拼够长度（默认每段必须连续）")
    p = _writes(_add(g, "arrive", "登记在途调拨到货", do_arrive))
    p.add_argument("no", metavar="调拨单", help="在途的调拨单号")
    p = _lines(_writes(_add(g, "inspect", "登记质检结果", do_inspect)), OUT)
    words(p.add_argument("--result", metavar="结果", required=True, help="指定质检后的状态"), COND)
    words(p.add_argument("--state", metavar="状态", default="待检", help="指定质检前的状态（默认待检）"), COND)
    _opts(p, "location")
    p = _lines(_writes(_add(g, "scrap", "报废（需用 --note 写明原因）", do_scrap)), OUT)
    words(p.add_argument("--state", metavar="状态", default="良品", help="指定报废哪种状态的库存（默认良品）"), COND)
    _opts(p, "owner", "location")
    p = _writes(_add(g, "count", "导出盘点表，或按填好的表登记差异", do_count))
    files(p.add_argument("file", metavar="文件", help="填好的盘点表（配合 --export 时为新文件）"))
    p.add_argument("--export", action="store_true", help="导出盘点表（不改库存）")
    _opts(p, "owner", "location")
    p = _writes(_add(g, "adjust", "调整单行库存差异（需用 --note 写明原因）", do_adjust))
    p.add_argument("code", metavar="库存编号", help="库存行编号（KC- 开头）")
    p.add_argument("actual", metavar="实际数量", help="实际数量（按基本单位）")
    p = _lines(_writes(_add(g, "reserve", "预留库存给项目", do_reserve), attach=False), {k: OUT[k] for k in ("物品", "数量", "所有者")})
    _opts(p, "project", "owner", "until", until="指定预留到期日（到期提醒，不自动释放）")
    p = _writes(_add(g, "release", "释放预留", do_release), attach=False)
    p.add_argument("no", nargs="?", default="", metavar="预留单", help="预留单号（或用 --project、--expired）")
    _opts(p, "project")
    p.add_argument("--expired", action="store_true", help="释放全部已到期的预留")

    g = _group(sub, "settle")
    p = _writes(_add(g, "pay", "登记付款，可合并多单或分次付", do_pay))
    p.add_argument("amount", metavar="金额", help="付款金额")
    p.add_argument("--order", metavar="采购单[=金额]", action="append", default=[], help="分配到采购单（可重复，不写金额时按顺序付清）")
    _opts(p, "supplier", "company", "person", company="指定付款公司（与采购单不同时为代付）", person="填写垫付人（个人垫付时）", supplier="指定供应商（预付款未写采购单时必填）")
    words(p.add_argument("--kind", metavar="类型", default="", help="指定付款类型（默认有采购单为现款，没有为预付款）"), money.PAY)
    words(p.add_argument("--method", metavar="方式", default="", help="指定付款方式"), money.METHOD)
    p.add_argument("--ref", metavar="流水号", default="", help="填写付款流水号（用于防重）")
    p.add_argument("--repeat-ok", action="store_true", help="确认同日同额的是另一笔付款")
    p = _writes(_add(g, "apply", "用预付款余额或多付金额抵扣采购单", do_apply))
    p.add_argument("no", metavar="付款单", help="付款单号")
    p.add_argument("--order", metavar="采购单[=金额]", action="append", default=[], help="抵扣到采购单（可重复）")
    p = _writes(_add(g, "refund", "登记供应商退款", do_refund))
    p.add_argument("no", metavar="付款单", help="原付款单号")
    p.add_argument("amount", metavar="金额", help="退款金额（不能超过可退金额）")
    p.add_argument("--order", metavar="采购单", default="", help="指定多付的采购单（默认退预付款余额）")
    p.add_argument("--ref", metavar="流水号", default="", help="填写退款流水号（用于防重）")
    p = _writes(_add(g, "invoice", "登记发票，可合并多单或分次开", do_invoice))
    p.add_argument("number", metavar="发票号", help="发票号码（不能重复）")
    p.add_argument("amount", metavar="金额", help="价税合计（红字发票写负数，如 -100）")
    p.add_argument("--order", metavar="采购单[=金额]", action="append", default=[], help="关联采购单（可重复，不写金额时按顺序分配）")
    p.add_argument("--tax", metavar="税额", default="", help="填写税额")
    _opts(p, "supplier", "company", company="指定发票抬头公司（默认采购公司）")
    p = _writes(_add(g, "match", "将已登记的发票关联到采购单", do_match), dated=False, attach=False)
    p.add_argument("number", metavar="发票号", help="发票号码")
    p.add_argument("--order", metavar="采购单[=金额]", action="append", default=[], help="关联采购单（可重复）")
    p = _writes(_add(g, "reimburse", "关联垫付款的报销编号（不重复计成本）", do_reimburse))
    p.add_argument("numbers", nargs="+", metavar="付款单", help="个人垫付的付款单号")
    p.add_argument("--ref", metavar="编号", required=True, help="填写 reimb 的报销月份、票号或编号")

    g = _group(sub, "price")
    p = _lines(_writes(_add(g, "quote", "登记供应商报价", do_quote)), QUOTE, quick=False)
    _opts(p, "supplier", "until", until="指定报价有效期")
    p = _add(g, "compare", "比较各供应商价格、历史最低和库存价", do_compare)
    p.add_argument("item", metavar="物品", help="物品编号、条码或名称")
    words(p.add_argument("--basis", metavar="口径", default="含税", help="指定比较口径（默认含税）"), pricing.BASIS)
    p = _lines(_asks(_add(g, "calc", "测算内部成本和报价（不改库存）", do_calc), yes=False), CALC)
    _opts(p, "project", project="按项目的物料需求测算")
    words(p.add_argument("--source", metavar="来源", default="最近价", help="指定成本来源（默认最近价）"), pricing.SOURCE)
    p.add_argument("--factor", metavar="系数", default="", help="指定报价系数（默认 1.15）")
    x = p.add_argument("--install", metavar="方式", default="不计", help="指定安装费算法（默认不计）")
    x.words_lead = pricing.INSTALL
    words(p.add_argument("--rounding", metavar="取整", default="分", help="指定报价取整方式（默认分）"), pricing.ROUNDING)
    files(p.add_argument("--doc", metavar="文件", help="导出 doc 底价单数据（.json，金额不一致时不导出）"))
    p = _writes(_add(g, "batch", "补录期初、盘盈批次的单价", do_batch))
    p.add_argument("code", metavar="批次", help="批次编号（PC- 开头）")
    p.add_argument("price", metavar="单价", help="含税单价（按基本单位）")
    p.add_argument("--estimate", action="store_true", help="标记为暂估")

    g = _group(sub, "scan")
    p = _writes(_add(g, "add", "识别单据，存为待确认（不入账）", do_scan), dated=False, attach=False)
    files(p.add_argument("files", nargs="+", metavar="文件", help="Excel、Word、PDF、截图或照片"))
    words(p.add_argument("--kind", metavar="种类", default="", help="指定单据种类（默认按内容判断）"), scan.KIND)
    p.add_argument("--order", metavar="采购单", default="", help="关联采购单")
    words(p.add_argument("--model", metavar="渠道", default="local", help="指定识别渠道（默认 local）"), scan.MODEL)
    p.add_argument("--allow-send", action="store_true", help="确认将原件发送给所选模型（-y 不代替此确认）")
    p = _writes(_add(g, "confirm", "核对识别结果并入账", do_confirm), dated=False, attach=False)
    _lines(p, scan.LINE, quick=False)
    p.add_argument("code", metavar="识别单", help="识别单号（SM- 开头）")
    p.add_argument("--order", metavar="采购单", default="", help="关联采购单")
    _sets(p, scan.FIELD, "更正识别出的内容（可重复）")
    words(p.add_argument("--kind", metavar="种类", default="", help="更正单据种类"), scan.KIND)
    _opts(p, "location", "company")
    p = _writes(_add(g, "ignore", "忽略识别结果（不删除原件）", do_ignore), attach=False)
    p.add_argument("code", metavar="识别单", help="识别单号（SM- 开头）")
    p = _add(g, "code", "用扫码枪内容或照片查找物品", do_code)
    files(p.add_argument("text", metavar="条码", help="条码、二维码内容，或含条码的照片"))

    p = _asks(_add(sub, "report", COMMANDS["report"], do_report), yes=False)
    words(p.add_argument("name", nargs="?", metavar="报表", default="提醒", help="要查看的报表（默认提醒）"), reports.REPORT)
    _opts(p, "owner", "location", "project", "supplier", "since", "until")
    p.add_argument("--item", metavar="物品", default="", help="指定物品")
    p.add_argument("--days", type=int, metavar="天数", help="指定天数（呆滞默认 180，质保默认 30）")
    files(p.add_argument("--export", metavar="文件", help="导出为 Excel 或 CSV（不覆盖已有文件）"))

    p = _writes(_add(sub, "adopt", COMMANDS["adopt"], do_adopt))
    words(p.add_argument("kind", metavar="种类", help="要导入的种类"), excel.KIND)
    files(p.add_argument("file", metavar="文件", help="Excel 或 CSV 文件（项目可用 JSON，- 为标准输入）"))
    p.add_argument("--template", action="store_true", help="生成空白模板到该文件（不导入）")
    p.add_argument("--sheet", metavar="工作表", default="", help="指定工作表（默认第一张）")
    p.add_argument("--map", metavar="列名=字段", action="append", default=[], help="指定列名对应的字段（可重复）")
    _opts(p, "owner", "location", "project", "company", company="指定采购公司")

    g = _group(sub, "config")
    p = _add(g, "show", "查看设置、公司、位置和数据文件", do_config)
    p = _writes(_add(g, "set", "修改设置", do_set), dated=False, attach=False)
    words(p.add_argument("key", metavar="设置项", help="要修改的设置"), SETTING)
    p.add_argument("value", metavar="值", help="设置的值")
    for t in ("company", "location", "project"):
        p = _writes(_add(g, t, f"新增或修改{master.LABEL[t]}", do_place(t)), dated=False, attach=False)
        p.add_argument("name", metavar="名称", help=f"{master.LABEL[t]}名称（已有时修改）")
        _master(p, t, True)
    p = _asks(_add(g, "backup", "备份数据库（不覆盖已有文件）", do_backup))
    files(p.add_argument("file", nargs="?", metavar="文件", help="备份文件（默认存到数据目录的 backup）"))
    p = _asks(_add(g, "restore", "从备份恢复（先自动备份现在的库）", do_restore))
    files(p.add_argument("file", metavar="文件", help="备份文件"))

    p = _add(sub, "history", COMMANDS["history"], do_history)
    words(p.add_argument("--kind", metavar="类型", default="", help="仅列出该类型的单据"), {k: f"{k}单" for k in D.PREFIX})
    _opts(p, "since", "until")
    p.add_argument("--limit", type=int, metavar="条数", default=30, help="指定条数（默认 30）")

    p = _writes(_add(sub, "undo", COMMANDS["undo"], do_undo), dated=False, attach=False)
    p.add_argument("no", metavar="单号", help="要冲销的单号（可写末尾几位）")
    p.add_argument("--note", metavar="原因", default="", help="填写冲销原因")
    _epilogs(top)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-h", "--help", action="help", help="显示用法")
    common.add_argument("--json", action="store_true", help="输出 JSON")
    usage.register(sub, [common])
    return top


def _sets(p: Parser, table: dict[str, str], text: str):
    p.set_defaults(set_table=table)
    return fields(p.add_argument("--set", metavar="字段=值,…", action="append", default=[], help=text), table)


def _master(p: Parser, table: str, edit: bool = False) -> None:
    _sets(p, master.describe(table), "填写字段（可重复）").table = table
    if table == "item":
        p.add_argument("--barcode", metavar="条码", action="append", default=[], help="添加条码（可重复）")
        p.add_argument("--pack", metavar="包装=数量", action="append", default=[], help="设置包装换算（如 箱=305，已入库批次不变）")
    if edit:
        p.add_argument("--version", type=int, metavar="版本", help="指定查看时的版本（已变化时停止）")


def _epilogs(p: Parser) -> None:
    """把固定取值和字段的说明写在 -h 末尾；和 Tab 用同一份字典。"""
    out = []
    for x in p._actions:
        if isinstance(x, argparse._SubParsersAction):
            for q in dict.fromkeys(x.choices.values()):
                _epilogs(q)
        for attr, what in (("words", "可用"), ("fields", "字段"), ("words_tail", "分摊方式"), ("words_lead", "算法")):
            if table := getattr(x, attr, None):
                name = x.option_strings[0] if x.option_strings else x.metavar
                out += ["", f"{name} {what}：", *(f"  {base.pad(k, 14)}{v}" for k, v in table.items())]
                for k in table:
                    if attr == "fields" and (deep := field_words(x, k)):
                        out += ["", f"{name} {k}= 可用：", *(f"  {base.pad(a, 14)}{b}" for a, b in deep.items())]
    if out:
        p.epilog = "\n".join(out[1:])


def field_words(x, name: str) -> dict[str, str] | None:
    """某个字段的固定取值。"""
    if t := getattr(x, "table", None):
        return master.FIELDS[t][name][2]
    return {"是": "单价是估计的，以后再补实际价"} if name == "暂估" else None


# ── 输出和确认 ──

def tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def dump(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def agree(a, question: str = "执行以上改动") -> bool:
    """写入前唯一的确认。没同意时不动任何东西，退出码由 declined 给出。"""
    if a.dry_run or a.yes:
        return not a.dry_run
    if a.json or not tty():
        if not a.json:
            print("没有执行；确认无误后加 -y", file=sys.stderr)
        return False
    if input(f"{question}？[y/N] ").strip().lower() in YES:
        return True
    print("已取消，没有执行")
    return False


def declined(a) -> int:
    return DONE if a.dry_run else NOT_RUN


def save_new(a, title: str, path: Path, write, facts: dict | None = None) -> int:
    """另存一个新文件：预览 → 确认 → write(path)。不覆盖，也不记单据，不要了直接删。"""
    path = path.expanduser()
    if path.exists() or path.is_symlink():
        raise StockError(f"{path} 已存在，不覆盖；换个文件名")
    if not a.json:
        print(f"{title}\n  新建 {path}")
    go = agree(a)
    if go:
        path.parent.mkdir(parents=True, exist_ok=True)
        write(path)
    if a.json:
        dump({"已执行": go, "文件": str(path)} | (facts or {}) | ({"sha256": D.sha256(path)} if go else {}))
    elif go:
        print(f"✓ 完成：{path}")
    return DONE if go else declined(a)


def commit(a, work) -> int:
    """写入的唯一入口：预览（真做一遍再回滚）→ 确认 → 核对库没变过 → 执行。"""
    def whole(db):
        work(db)
        if getattr(a, "attach", None) and db.docs:
            scan.attach(db, db.find_doc(db.docs[0]["单号"], alive=False)["id"], [Path(f) for f in a.attach])

    seen = D.execute(whole, False, a.expect)
    if not a.json and (a.dry_run or not a.yes):
        _show(seen, "预览")
    if not seen.docs and not a.yes:  # 没有变化，不用确认
        if a.json:
            dump(_result(seen, False))
        return DONE
    if agree(a):
        done = D.execute(whole, True, seen.data["库版本"])
        if a.json:
            dump(_result(done, True))
        elif a.yes:
            _show(done, "已执行")
        else:
            print("✓ 已执行：" + "、".join(d["单号"] for d in done.docs))
        return DONE
    if a.json:
        dump(_result(seen, False))
    return declined(a)


def _result(db: D.Db, done: bool) -> dict:
    return {"已执行": done, "单据": db.docs, "内容": db.lines, "提醒": db.warnings} | db.data


def _show(db: D.Db, how: str) -> None:
    print("\n".join([*db.lines, *(f"! {w}" for w in db.warnings)]))
    print(f"{how}：" + ("、".join(f"{d['类型']} {d['单号']}" for d in db.docs) or "没有要写入的"))


def view(a, work, empty: str = "没有记录") -> int:
    """只读命令：表格、JSON 或导出。"""
    db = D.read()
    try:
        got = work(db)
    finally:
        db.con.close()
    if getattr(a, "export", None) and a.dry_run:
        path = excel.check_new(Path(a.export))
        dump({"已执行": False, "文件": str(path), "行数": len(got)}) if a.json else print(f"导出 {len(got)} 行\n  新建 {path}")
    elif getattr(a, "export", None):
        path = excel.write(Path(a.export), got, getattr(a, "name", None) or getattr(a, "what", "报表"))
        dump({"文件": str(path), "行数": len(got)}) if a.json else print(f"✓ 导出 {len(got)} 行到 {path}")
    elif a.json:
        dump(got)
    elif isinstance(got, dict):
        print(details(got))
    else:
        print(base.table(got) if got else empty)
    return DONE


def details(d: dict) -> str:
    out, size = [], max(base.width(k) for k, v in d.items() if not isinstance(v, list)) + 2
    for k, v in d.items():
        if isinstance(v, list):
            if v:
                out += ["", f"[{k}]", base.table(v)] if isinstance(v[0], dict) else [f"{base.pad(k, size)}{'、'.join(map(str, v))}"]
        elif isinstance(v, dict):
            out += ["", f"[{k}]", *(f"{base.pad(x, 12)}{y}" for x, y in v.items())]
        elif v not in ("", None):
            out.append(f"{base.pad(k, size)}{v}")
    return "\n".join(out)


def lines(a, extra: dict[str, str] | None = None) -> list[dict]:
    """--line 和「物品 数量」快捷写法 → 明细行。"""
    out = [base.pairs(t, a.table, "--line ") for t in a.line]
    if getattr(a, "item", None):
        out.insert(0, {"物品": a.item} | ({"数量": a.qty} if a.qty else {}) | {k: v for k, v in (extra or {}).items() if v})
    return out


def sets(a) -> dict[str, str]:
    """--set 的字段表由参数定义带来（和 -h、Tab 同一份），没有默认表可以误用。"""
    out: dict[str, str] = {}
    for t in a.set:
        out |= base.pairs(t, a.set_table, "--set ")
    return out


def filters(a) -> dict:
    return {k: getattr(a, k, None) for k in ("owner", "location", "project", "supplier", "since", "until", "item", "days", "kind")}


# ── 各命令 ──

def do_list(a):
    return view(a, lambda db: reports.listing(db, a.what, " ".join(a.words), filters(a)), f"没有{a.what}；新库先添加：stock config company、stock config location、stock item add")


def do_show(a):
    return view(a, lambda db: reports.show(db, a.name))


def do_master(table: str, new: bool):
    def run(a):
        values, more = sets(a), {"codes": a.barcode, "packs": a.pack} if table == "item" else {}
        if new:
            return commit(a, lambda db: master.add(db, table, {"名称": a.name} | values, **more))

        def work(db):
            row = master.item(db, a.name, False) if table == "item" else master.named(db, table, a.name, False)
            if not master.edit(db, table, row, values, version=a.version, **more):
                db.docs.clear()
                db.say("没有变化")
        return commit(a, work)
    return run


def do_place(table: str):
    def run(a):
        values = sets(a)

        def work(db):
            row = db.one(f"SELECT * FROM {table} WHERE name=?", a.name)
            if not row:
                master.add(db, table, {"名称": a.name} | values)
            elif not master.edit(db, table, row, values, version=a.version):
                db.docs.clear()
                db.say("没有变化")
        return commit(a, work)
    return run


def do_label(a):
    db = D.read()
    try:
        found = label.find(db, a.names)
    finally:
        db.con.close()
    raw = label.render(found, Path(a.out))
    return save_new(a, f"生成 {len(found)} 张标签", Path(a.out), put(raw), {"标签": found})


def put(raw: bytes):
    def write(path: Path) -> None:
        with open(path, "xb") as f:  # 预览之后才出现的同名文件也不覆盖
            f.write(raw)
    return write


def do_purchase(a):
    rows = lines(a, {"单价": a.price})

    def work(db):
        if not a.supplier:
            raise StockError("要写 --supplier 供应商")
        if a.kind != "快速" and (a.paid or a.location or a.serials):
            raise StockError("--paid、--location、--serials 只用于 --kind 快速")
        if a.kind != "正式" and a.plan:
            raise StockError("只有正式采购可以存为计划")
        doc = buying.create(db, a.supplier, rows, a.kind, a.buyer, a.payer, a.owner, a.plan, a.fee, a.term, a.due or None, a.arrive or None, not a.no_invoice, a.date, a.note)
        if a.kind == "快速":
            no = db.get("doc", doc)["no"]
            buying.receive(db, no, [{"行": "1", "序列号": a.serials}] if a.serials else [], a.location, date=a.date)
            if a.paid:
                due = buying.state(db, doc)["应付"]
                if a.paid == "全部" and not due:
                    raise StockError("应付未知或为 0，不能写 --paid 全部")
                money.pay(db, base.m(due) if a.paid == "全部" else a.paid, [no], person=a.person, date=a.date, repeat=True)
        elif a.person:
            raise StockError("--person 只用于 --kind 快速；正式采购用 stock settle pay --person")
    return commit(a, work)


def do_need(a):
    return commit(a, lambda db: buying.need(db, a.project, lines(a), a.note))


def do_plan(a):
    return commit(a, lambda db: buying.plan(db, a.project, not a.no_reserve, a.until or None, a.buyer, a.owner))


def do_order(a):
    return commit(a, lambda db: buying.order(db, a.no, a.version))


def do_close(a):
    return commit(a, lambda db: buying.close(db, a.no, a.note, a.version))


def do_reprice(a):
    return commit(a, lambda db: buying.reprice(db, a.no, a.row, a.price, a.tax, a.date, a.note))


def do_send_back(a):
    return commit(a, lambda db: buying.send_back(db, a.no, lines(a), a.mode, a.date, a.note, a.amount, a.short))


def do_receive(a):
    return commit(a, lambda db: buying.receive(db, a.no, lines(a), a.location, a.project, a.keeper, a.date, a.note))


def do_opening(a):
    return commit(a, lambda db: ledger.opening(db, lines(a, {"单价": a.price}), a.owner, a.location, a.date, a.note))


def do_spend(a):
    kind = "领用" if a.action == "issue" else "消耗"
    return commit(a, lambda db: ledger.spend(db, kind, lines(a), a.project, a.company, a.owner, a.location, a.person, a.date, a.note, a.handoff, a.multi))


def do_give_back(a):
    return commit(a, lambda db: ledger.give_back(db, a.no, lines(a), a.location, a.state, a.date, a.note, a.handoff, a.keeper))


def do_lend(a):
    return commit(a, lambda db: ledger.lend(db, lines(a), a.person, a.company, a.project, a.due or None, a.owner, a.location, a.date, a.note, a.multi))


def do_returned(a):
    return commit(a, lambda db: ledger.returned(db, a.no, lines(a), a.location, a.state, a.date, a.note))


def do_transfer(a):
    return commit(a, lambda db: ledger.transfer(db, lines(a), a.to, a.owner, a.location, a.keeper, a.project, a.transit, a.arrive or None, a.date, a.note, a.multi))


def do_arrive(a):
    return commit(a, lambda db: ledger.arrive(db, a.no, a.date, a.note))


def do_inspect(a):
    return commit(a, lambda db: ledger.inspect(db, lines(a), a.result, a.state, a.location, a.date, a.note))


def do_scrap(a):
    return commit(a, lambda db: ledger.scrap(db, lines(a), a.note, a.owner, a.location, a.state, a.date))


def do_count(a):
    if a.export:
        db = D.read()
        try:
            rows = excel.count_rows(db, {"owner": a.owner, "location": a.location})
        finally:
            db.con.close()
        excel.check_new(Path(a.file))
        return save_new(a, f"导出盘点表 {len(rows)} 行；填好「实盘」后 stock inventory count {a.file}", Path(a.file), lambda p: excel.write(p, rows, "盘点表", list(excel.COUNT)), {"行数": len(rows)})

    def work(db):
        entries, why, source = excel.count_entries(db, Path(a.file))
        ledger.count(db, entries, a.note or why, source, a.date)
    return commit(a, work)


def do_adjust(a):
    return commit(a, lambda db: ledger.adjust(db, a.code, a.actual, a.note, a.date))


def do_reserve(a):
    return commit(a, lambda db: ledger.reserve(db, a.project, lines(a), a.owner, a.until or None, a.note))


def do_release(a):
    return commit(a, lambda db: ledger.release(db, a.no, a.project, a.expired, a.note))


def do_pay(a):
    return commit(a, lambda db: money.pay(db, a.amount, a.order, a.supplier, a.kind, a.company, a.method, a.ref, a.person, a.date, a.note, a.repeat_ok))


def do_apply(a):
    return commit(a, lambda db: money.apply(db, a.no, a.order, a.date, a.note))


def do_refund(a):
    return commit(a, lambda db: money.refund(db, a.no, a.amount, a.order, a.ref, a.date, a.note))


def do_invoice(a):
    return commit(a, lambda db: money.invoice(db, a.number, a.amount, a.order, a.supplier, a.company, a.tax or None, a.date, a.note))


def do_match(a):
    return commit(a, lambda db: money.match(db, a.number, a.order))


def do_reimburse(a):
    return commit(a, lambda db: money.reimburse(db, a.numbers, a.ref, a.date, a.note))


def do_quote(a):
    return commit(a, lambda db: pricing.add_quote(db, a.supplier, lines(a), a.date, a.until or None, a.note))


def do_compare(a):
    return view(a, lambda db: pricing.compare(db, a.item, a.basis))


def do_calc(a):
    def work(db):
        rows = lines(a)
        if a.project:
            pid = master.named(db, "project", a.project, active=False)["id"]
            rows += [{"物品": g["item"]["code"], "数量": base.q(g["需求"])} for g in buying.gaps(db, pid)]
        return pricing.estimate(db, rows, a.source, a.factor, a.install, a.rounding)

    db = D.read()
    try:
        got = work(db)
    finally:
        db.con.close()
    if a.doc:
        path = Path(a.doc).expanduser()
        if path.suffix.lower() != ".json":
            raise StockError("--doc 的文件要以 .json 结尾")
        pricing.check_doc(got)
        if path.exists():
            raise StockError(f"{path} 已存在，不覆盖")
        got["底价单文件"] = str(path)
    if a.doc and not a.dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(path, "x", encoding="utf-8") as f:
                json.dump(got["底价单数据"], f, ensure_ascii=False, indent=1)
        except FileExistsError:
            raise StockError(f"{path} 已存在，不覆盖") from None
    if a.json:
        dump(got)
    else:
        print(details({k: v for k, v in got.items() if k not in ("底价单数据", "底价单差异", "完整")}))
        if got["价格未知"]:
            print(f"! {'、'.join(got['价格未知'])} 没有价格，没有完整合计")
    return DONE if a.dry_run or got["完整"] else PENDING


def do_batch(a):
    return commit(a, lambda db: buying.settle_batch(db, a.code, a.price, a.estimate, a.note))


def do_scan(a):
    paths = [Path(f) for f in a.files]
    if a.model != "local" and (a.dry_run or not a.allow_send):
        names = "、".join(p.name for p in paths)
        if a.dry_run or a.json or not tty():
            print(f"将发送 {len(paths)} 个文件给 {a.model}：{names}；确认后加 --allow-send" + ("" if a.dry_run else "，现在没有发送"), file=sys.stderr if a.json else sys.stdout)
            return DONE if a.dry_run else NOT_RUN
        if input(f"把 {names} 发送给 {a.model}？只认 y [y/N] ").strip().lower() != "y":  # 外发原件，-y 不代替
            print("已取消，没有发送")
            return NOT_RUN
        a.allow_send = True
    db = D.read()
    try:
        for p in paths:
            if p.expanduser().is_file() and (old := db.val("SELECT no FROM doc WHERE source_key=? AND status='有效'", f"scan:{D.sha256(p.expanduser())}")):
                raise base.Duplicate(f"{p.name} 已识别过：{old}")
        known = [x["name"] for x in db.all("SELECT name FROM supplier")]
        if a.order:
            buying.po(db, a.order)
    finally:
        db.con.close()
    found = scan.prepare(paths, a.kind, a.model, a.allow_send, known)
    return commit(a, lambda db: scan.save(db, found, a.order))


def do_confirm(a):
    return commit(a, lambda db: scan.confirm(db, a.code, a.order, sets(a), lines(a), a.kind, {"location": a.location, "company": a.company}))


def do_ignore(a):
    return commit(a, lambda db: scan.ignore(db, a.code, a.note))


def do_code(a):
    found = scan.codes(a.text)
    if len(found) == 1:
        return view(a, lambda db: reports.show(db, found[0]))
    return view(a, lambda db: [{"条码": c, "物品": _try(db, c)} for c in found])


def _try(db, code: str) -> str:
    try:
        x = reports.show(db, code)
        return x.get("物品") or " ".join(v for v in (x.get("编号"), x.get("名称")) if v)
    except StockError:
        return "没有登记"


def do_report(a):
    return view(a, lambda db: reports.run(db, a.name, filters(a)), {"提醒": "没有要处理的事项", "自检": "✓ 现存、流水和成本池一致"}.get(a.name, "没有记录"))


def do_adopt(a):
    path = Path(a.file)
    if a.template:
        excel.check_new(path)
        return save_new(a, f"生成{a.kind}导入模板", path, lambda p: excel.template(a.kind, p))
    names = {}
    for t in a.map:
        k, eq, v = t.partition("=")
        if not eq or v not in excel.COLUMNS[a.kind]:
            raise StockError(f"--map「{t}」要写成 列名=字段，字段可用：{'、'.join(excel.COLUMNS[a.kind])}")
        names[k] = v
    if a.kind == "项目" and (a.file == "-" or path.suffix.lower() == ".json"):
        text = sys.stdin.read() if a.file == "-" else path.expanduser().read_text(encoding="utf-8")
        rows, digest = project_json(text), ""
    else:
        rows, digest = excel.read(path, a.sheet, excel.COLUMNS[a.kind], names), D.sha256(path.expanduser())
    return commit(a, lambda db: excel.load(db, a.kind, rows, digest, vars(a)))


def project_json(text: str) -> list[dict]:
    """project show --json 的一份或几份结果 → 项目行。所属公司要先建好。"""
    try:
        data = json.loads(text)
    except ValueError as e:
        raise StockError(f"不是 JSON：{e}") from None
    out = []
    for n, x in enumerate(data if isinstance(data, list) else [data], 1):
        meta = x.get("数据") if isinstance(x, dict) else None
        if not isinstance(meta, dict) or not x.get("文件夹"):
            raise StockError("格式不对：要 project show <项目> --json 的输出")
        row = {"名称": str(meta.get("项目名称") or Path(x["文件夹"]).name), "来源": x["文件夹"], "_行": n}
        out.append(row | ({"公司": str(meta["所属公司"])} if meta.get("所属公司") else {}))
    return out


def do_config(a):
    def work(db):
        return {"数据库": str(D.db_path()) + ("" if D.db_path().is_file() else "（还没有，第一次写入时创建）"), "备份目录": str(D.home() / "backup"), "本机编号": D.device_id(False), "库版本": db.rev,
                "设置": {k: db.setting(k) or "（默认）" for k in SETTING}, "公司": reports.listing(db, "公司"), "位置": reports.listing(db, "位置"), "项目": reports.listing(db, "项目")}
    return view(a, work)


def do_set(a):
    def work(db):
        v = a.value.strip()
        if a.key == "默认公司":
            v = master.company(db, v, own=True)["name"]
        elif a.key == "默认位置":
            v = master.location(db, v)["name"]
        elif a.key == "报价系数":
            pricing.estimate_factor(v)
        elif a.key in ("提前提醒天数", "盘点周期", "涨价提醒") and not v.isdigit():
            raise StockError(f"{a.key}要写整数")
        old = db.setting(a.key)
        if old == v:
            db.say("没有变化")
            return
        doc = db.doc("资料", summary=f"设置 {a.key}：{old or '默认'} → {v}")
        if pk := db.val("SELECT id FROM setting WHERE key=?", a.key):
            db.update(doc, "setting", pk, value=v)
        else:
            db.insert("setting", doc, key=a.key, value=v)
        db.say(f"{a.key}：{old or '默认'} → {v}")
    return commit(a, work)


def do_backup(a):
    import re

    target = Path(a.file) if a.file else D.home() / "backup" / f"manual-{re.sub(r'[^0-9]', '', base.now())[:14]}.db"
    if not D.db_path().is_file():
        raise StockError("还没有库，没有可备份的内容")
    return save_new(a, "备份数据库", target, D.backup)


def do_restore(a):
    seen = D.restore(Path(a.file), False)
    if not a.json:
        print(f"备份里有 {seen['备份单据数']} 张单据，最后一张 {seen['备份最后单据'] or '无'}；" + ("现在的库已损坏，会原样另存后替换" if seen["主库损坏"] else "会先备份现在的库，再整库换成备份"))
    go = agree(a, "用这份备份替换现在的库")
    out = D.restore(Path(a.file), True, seen["现在的库"], seen["备份指纹"]) if go else seen
    if a.json:
        dump({"已执行": go} | out)
    elif go:
        print("✓ 已恢复" + (f"；恢复前的库：{out.get('恢复前备份') or out.get('损坏的库')}" if out.get("恢复前备份") or out.get("损坏的库") else ""))
    return DONE if go else declined(a)


def do_history(a):
    if a.limit < 1:
        raise StockError("--limit 要大于 0")
    return view(a, lambda db: reports.history(db, filters(a), a.limit))


def do_undo(a):
    return commit(a, lambda db: undo.reverse(db, a.no, a.note))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    from . import describe

    try:
        if argv[:1] == ["_complete"] and len(argv) == 2:
            return describe.complete(argv[1])
        top = build()
        if argv in (["--describe"], ["--describe-commands"], ["--print-completion"], ["--print-completion", "zsh"]):
            describe.emit(argv[0], top)
            return DONE
        if argv[:1] == ["_tui"]:
            from . import tui
            return tui.helper(argv[1:])
        if argv in ([], ["--json"]):
            from . import tui
            if not argv and tty():
                print(usage.overview(), end="\n\n")
            got = tui.status()
            dump(got) if argv else print("\n".join(f"{base.pad(k, 10)}{v}" for k, v in got.items()))
            return DONE
        a = top.parse_args(argv)
        a.json = a.json or argv[0] == "--json"
        if a.command in usage.COMMANDS:
            return usage.render(a, describe.commands(top))
        if not hasattr(a, "run"):
            raise StockError("要写命令；用 stock -h 看用法")
        return a.run(a)
    except (KeyboardInterrupt, EOFError):
        print("\n已取消")
        return CANCELLED
    except SystemExit as e:  # -h
        return int(e.code or 0)
    except BrokenPipeError:
        sys.stderr.close()
        return DONE
    except (StockError, OSError) as e:
        code = e.code if isinstance(e, StockError) else FAILED
        if "--json" in argv:
            dump({"已执行": False, "错误": str(e), "冲突": isinstance(e, Conflict)})
        else:
            print(f"✗ {e}", file=sys.stderr)
        return code
