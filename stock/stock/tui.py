"""选择界面：有 zsh 和够新的 fzf 就用 tui.zsh（zsh-ui 外观），否则用编号菜单。问清以后都调用 cli 的同一条命令，预览和确认也是同一套。"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from . import base, buying, cli, db as D, excel, ledger, master, money, pricing, reports, scan
from .base import StockError

SCRIPT = Path(__file__).with_name("tui.zsh")
NEW = "＋"  # 选择列表里的「新增」


class Cancel(Exception):
    pass


def fzf_ready() -> bool:
    if not shutil.which("zsh") or not shutil.which("fzf"):
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_DEFAULT")}
    m = re.match(r"(\d+)\.(\d+)", subprocess.run(["fzf", "--version"], capture_output=True, text=True, env=env, check=False).stdout)
    return bool(m) and (int(m[1]), int(m[2])) >= (0, 58)


# ── 提问 ──

def ask(label: str, optional: bool = False, default: str = "") -> str:
    while True:
        got = input(f"{label}{f'（默认 {default}）' if default else '（可空）' if optional else ''}：").strip() or default
        if got or optional:
            return got
        print("这一项要填；^C 取消")


def yes(label: str, default: bool = False) -> bool:
    got = input(f"{label}？[{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not got else got in cli.YES


def pick(label: str, options: list[tuple[str, str]], optional: bool = False, multi: bool = False):
    """从（值，说明）里选；可空时多一项「跳过」。fzf 可用时弹出列表，否则按编号。"""
    if not options and not optional:
        raise StockError(f"没有可选的{label}")
    rows = ([("", "（跳过）")] if optional else []) + options
    if os.environ.get("STOCK_FZF"):
        text = "\n".join(f"{n}\t{t}" for n, (_, t) in enumerate(rows))
        args = [*os.environ["STOCK_FZF"].split("\x1f"), "--height=80%", "--delimiter=\t", "--with-nth=2", f"--input-label= {label} ", *(["--multi", "--list-label= ⇥ 多选  ↵ 确定  esc 取消 "] if multi else ["--list-label= ↵ 选择  esc 取消 "])]
        done = subprocess.run(["fzf", *args], input=text, stdout=subprocess.PIPE, text=True, check=False)
        if done.returncode:
            raise Cancel
        got = [rows[int(x.partition("\t")[0])][0] for x in done.stdout.splitlines()]
    else:
        print(f"\n{label}")
        for n, (_, t) in enumerate(rows, 1):
            print(f"{n:>3}  {t}")
        while True:
            raw = input("编号" + ("（多个用空格隔开）" if multi else "") + "：").split()
            if not raw:
                raise Cancel
            if all(x.isdigit() and 1 <= int(x) <= len(rows) for x in raw) and (multi or len(raw) == 1):
                got = [rows[int(x) - 1][0] for x in raw]
                break
            print("没有这个编号")
    print(f"{label}：{'、'.join(dict(rows)[x].split('  ')[0] for x in got)}")
    return got if multi else got[0]


def query(work, *args):
    db = D.read()
    try:
        return work(db, *args)
    finally:
        db.con.close()


def word(label: str, table: dict[str, str], optional: bool = False) -> str:
    return pick(label, [(k, f"{base.pad(k, 10)}  {v}") for k, v in table.items()], optional)


def name(table: str, label: str = "", optional: bool = False, own: bool = False) -> str:
    """选公司、位置、项目、供应商、物品；列表最上面可以当场新增。"""
    label = label or master.LABEL[table]
    while True:
        if table == "item":
            rows = [(x["编号"], f"{base.pad(x['物品'], 30)}  可用 {x['可用']} {x['单位']}  {x['编号']}") for x in query(reports.listing, "物品")]
        else:
            where = " AND kind='本公司'" if own else " AND kind NOT IN ('在途','借出')" if table == "location" else ""
            rows = [(x["name"], x["name"]) for x in query(lambda db: db.all(f"SELECT name FROM {table} WHERE status='启用'{where} ORDER BY name"))]
        got = pick(label, [(NEW, f"{NEW} 新增{master.LABEL[table]}"), *rows], optional)
        if got != NEW:
            return got
        run(f"new-{table}")


def docs(label: str, kinds: tuple[str, ...], optional: bool = False, keep=None) -> str:
    def work(db):
        rows = db.all(f"SELECT * FROM doc WHERE status='有效' AND kind IN ({','.join('?' * len(kinds))}) ORDER BY id DESC LIMIT 200", *kinds)
        return [(x["no"], f"{x['no']}  {x['date']}  {x['summary']}") for x in rows if not keep or keep(db, x)]
    return pick(label, query(work), optional)


def order(label: str = "采购单", optional: bool = False, keep=lambda s: True, multi: bool = False):
    def work(db):
        out = []
        for x in reports.orders(db, {}):
            if keep(x):
                out.append((x["单号"], f"{x['单号']}  {base.pad(x['供应商'], 16)}  应付 {x['应付']}  {x['交付']} / {x['付款']} / {x['发票']}"))
        return out
    return pick(label, query(work), optional, multi)


def opt(flag: str, value) -> list[str]:
    return [f"{flag}={value}"] if value else []


def joined_fields(values: dict[str, str]) -> str:
    """字段=值,字段=值；值里的逗号加反斜杠。"""
    return ",".join(f"{k}={v.replace(',', chr(92) + ',').replace('，', chr(92) + '，')}" for k, v in values.items() if v)


def line(values: dict[str, str]) -> list[str]:
    return [f"--line={joined_fields(values)}"]


def out_lines() -> list[str]:
    """出库类的明细：按台管理的选序列号，分段的问要不要连续几根。"""
    out, joined = [], False
    while True:
        code = name("item", "物品")
        it = query(master.item, code)
        row = {"物品": code}
        if it["tracking"] == "序列号":
            have = query(lambda db: db.all(ledger.row_sql("s.item_id=? AND s.qty>0 AND l.kind IN ('仓库','办公室','个人','现场')"), it["id"]))
            row["序列号"] = ";".join(pick("序列号", [(x["serial"], f"{x['serial']}  {x['location']}  {x['owner']}  {x['cond']}") for x in have], multi=True))
        else:
            if it["tracking"] == "分段":
                have = query(lambda db: db.all(ledger.row_sql("s.item_id=? AND s.qty>0 AND s.cond='良品' AND l.kind IN ('仓库','办公室','个人')") + " ORDER BY s.qty DESC", it["id"]))
                print("现有各段：" + "、".join(base.q(x["qty"]) for x in have[:20]) + f" {it['unit']}")
            row["数量"] = ask(f"数量（如 10{it['unit']}，也可用包装单位）")
            if it["tracking"] == "分段":
                row["根数"] = ask("要几根这样长的", default="1")
                joined = joined or yes("没有够长的单段时，可以用几段拼")
        owners = query(lambda db: db.all("SELECT DISTINCT c.name FROM stock s JOIN company c ON c.id=s.owner_id WHERE s.item_id=? AND s.qty>0", it["id"]))
        if len(owners) > 1:
            row["所有者"] = pick("从哪家公司的库存取", [(x["name"], x["name"]) for x in owners])
        out += line(row)
        if not yes("再加一种物品"):
            return out + (["--multi"] if joined else [])


def in_lines(price: str = "单价", need: bool = False, stock: bool = False) -> list[str]:
    out = []
    while True:
        code = name("item", "物品")
        it = query(master.item, code)
        row = {"物品": code, "数量": ask(f"数量（如 10{it['unit']}，也可用包装单位）")}
        row[price] = ask(f"含税{price}（按上面用的单位，空为未知）", True)
        if need:
            row["需要日期"] = ask("需要日期", True)
        elif not stock:
            row["税率"] = ask("税率（如 13%）", True)
            if pj := name("project", "用在哪个项目", True):
                row["项目"] = pj
        if stock and it["tracking"] == "序列号":
            row["序列号"] = ask("序列号（分号隔开）")
        if stock and it["tracking"] == "分段":
            row["分段"] = ask("各段长度（分号隔开，空为按整包装）", True)
        out += line(row)
        if not yes("再加一种物品"):
            return out


# ── 动作 ──

def buy() -> list[str]:
    kind = word("采购方式", buying.KIND)
    sup = name("supplier")
    out = ["purchase", "add", f"--kind={kind}", f"--supplier={sup}", *in_lines()]
    companies = query(lambda db: db.all("SELECT name FROM company WHERE kind='本公司' AND status='启用'"))
    if len(companies) > 1:
        out += opt("--buyer", name("company", "采购公司（跳过用默认）", True, own=True)) + opt("--payer", name("company", "付款公司（跳过同采购公司）", True, own=True)) + opt(
            "--owner", name("company", "所有者（跳过同采购公司）", True))
    if fee := ask("附加费（如 运费=100，默认按金额分摊）", True):
        out += [f"--fee={fee}"]
    if kind == "快速":
        out += opt("--location", name("location", "收到哪里（跳过用默认）", True))
        if paid := ask("同时登记付款金额（全额写 全部）", True):
            out += [f"--paid={paid}"] + opt("--person", ask("垫付人", True))
    elif kind == "历史":
        out += opt("--date", ask("采购日期"))
    else:
        while term := ask("分期（如 定金=30%@2026-12-20，没有或写完直接回车）", True):
            out += [f"--term={term}"]
        out += opt("--arrive", ask("预计到货日期", True))
    return out


def receive() -> list[str]:
    no = order("待收货的采购单", keep=lambda x: x["阶段"] == "已下单" and x["交付"] in ("未收货", "部分收货") and x["方式"] != "历史")
    rows = query(lambda db: [(l, buying.line_state(db, l)["待收"]) for l in db.all(buying.SORT + " WHERE l.po_id=? ORDER BY l.n", buying.po(db, no)["id"])])
    rows = [(l, left) for l, left in rows if left]
    for l, left in rows:
        print(f"{l['n']}. {master.title(l)}  待收 {base.q(left)} {l['unit']}")
    out = ["inventory", "receive", no]
    if any(l["tracking"] == "序列号" for l, _ in rows) or not yes("全部收齐，没有损坏", True):
        for l, left in rows:
            n = ask(f"{l['n']}. {master.title(l)} 实收（这次没到写 0）", default=base.q(left))
            if n == "0":
                continue
            row = {"行": str(l["n"]), "数量": n}
            if l["tracking"] == "序列号":
                row["序列号"] = ask("序列号（分号隔开，可用扫码枪）")
            if l["tracking"] == "分段":
                row["换算"] = ask("这一批每包装的实际数量和资料不同时填写（如 箱=300）", True)
            row["损坏"], row["待检"] = ask("其中损坏", True), ask("其中待检", True)
            out += line(row)
    if pj := name("project", "厂家直发到项目（跳过为入仓）", True):
        return [*out, f"--project={pj}"]
    return out + opt("--location", name("location", "收到哪里（跳过用默认）", True))


def give_back() -> list[str]:
    no = docs("原领用单", ("领用", "消耗", "直发"))
    moves = query(lambda db: [(m, db.get("item", m["item_id"]), db.get("stock", m["stock_id"])["serial"], ledger.effective(db, m)) for m in db.all(
        "SELECT m.* FROM move m JOIN doc d ON d.id=m.doc_id WHERE d.no=? AND m.kind IN ('领用','消耗')", no)])
    left: dict = {}
    for _, it, serial, (took, _, back, _) in moves:
        if took > back:
            x = left.setdefault(it["code"], [it, 0, []])
            x[1] += took - back
            x[2] += [serial] if serial else []
    out = ["inventory", "return", f"--from={no}"]
    for code in pick("退哪些物品", [(c, f"{master.title(it)}  还可退 {base.q(n)} {it['unit']}") for c, (it, n, _) in left.items()], multi=True):
        it, n, serials = left[code]
        if serials:
            out += line({"物品": code, "序列号": ";".join(pick("退回的序列号", [(s, s) for s in serials], multi=True))})
        else:
            out += line({"物品": code, "数量": ask(f"{master.title(it)} 退回数量，最多 {base.q(n)} {it['unit']}" + ("，几段余料用分号隔开" if it["tracking"] == "分段" else ""))})
    return out + opt("--location", name("location", "退到哪里（跳过用默认）", True)) + [f"--state={word('状态', cli.COND)}"]


def pay() -> list[str]:
    nos = order("付哪几张采购单（跳过为预付款）", True, lambda x: x["付款"] in ("未付", "部分付款") and x["阶段"] != "计划", multi=True)
    nos = [x for x in nos if x]
    total = query(lambda db: [buying.state(db, buying.po(db, n)["id"])["未付"] for n in nos])
    due = base.m(sum(total)) if total and None not in total else ""
    out = ["settle", "pay", ask("付款金额", default=due), *(f"--order={n}" for n in nos)]
    if not nos:
        out += [f"--supplier={name('supplier')}"]
    out += opt("--kind", word("付款类型", money.PAY, True)) + opt("--method", word("付款方式", money.METHOD, True)) + opt("--ref", ask("流水号", True))
    return out + opt("--person", ask("垫付人（公司付款直接回车）", True)) + opt("--company", name("company", "付款公司（跳过按采购单）", True, own=True))


def bill() -> list[str]:
    nos = [x for x in order("关联哪几张采购单（可跳过）", True, lambda x: x["发票"] in ("未开", "部分开票"), multi=True) if x]
    out = ["settle", "invoice", ask("发票号码"), ask("价税合计"), *(f"--order={n}" for n in nos)]
    return out + ([] if nos else [f"--supplier={name('supplier')}"]) + opt("--tax", ask("税额", True)) + opt("--date", ask("开票日期", True))


def spend(act: str) -> list[str]:
    pj = name("project", "用在哪个项目（办公自用可跳过）", True)
    out = ["inventory", act, *out_lines(), *opt("--project", pj)]
    if not pj:
        out += opt("--person", ask("领用人"))
    return out


def new_item() -> list[str]:
    out, sets = ["item", "add", ask("物品名称")], {"单位": ask("基本单位（如 米、台、个）"), "管理": word("库存管理方式", master.TRACKING)}
    for k in ("分类", "品牌", "型号", "规格", "最低库存"):
        sets[k] = ask(k, True)
    out += ["--set=" + joined_fields(sets)]
    return out + opt("--pack", ask("包装换算（如 箱=305）", True)) + opt("--barcode", ask("条码（可用扫码枪）", True))


def new_master(table: str) -> list[str]:
    n, sets = ask(f"{master.LABEL[table]}名称"), {}
    if table in ("company", "location"):
        sets["类型"] = word("类型", master.COMPANY if table == "company" else master.LOCATION)
    if table == "supplier":
        sets = {"联系人": ask("联系人", True), "电话": ask("电话", True), "结算": word("结算方式", master.TERMS), "收款账户": ask("收款账户引用（不存密码）", True)}
        if sets["结算"] in ("账期", "月结"):
            sets["账期"] = ask("账期天数", default="30")
    if table in ("location", "project"):
        sets["公司"] = name("company", "所属公司", table == "location", own=True)
    body = ["--set=" + joined_fields(sets)] if any(sets.values()) else []
    return (["supplier", "add", n] if table == "supplier" else ["config", table, n]) + body


def edit_item() -> list[str]:
    code, field = name("item"), word("修改哪一项", master.describe("item"))
    table = master.FIELDS["item"][field][2]
    value = word(field, table) if table else name("supplier") if field == "供应商" else ask(f"{field}改成", True)
    return ["item", "edit", code, "--set=" + joined_fields({field: value}) if value else f"--set={field}="]


def edit_supplier() -> list[str]:
    n, field = name("supplier"), word("修改哪一项", master.describe("supplier"))
    table = master.FIELDS["supplier"][field][2]
    return ["supplier", "edit", n, f"--set={field}={word(field, table) if table else ask(f'{field}改成', True)}"]


def path(label: str) -> str:
    return (shlex.split(ask(label)) or [""])[0]  # 从访达拖进来的路径带转义


def report() -> list[str]:
    which = word("报表", reports.REPORT)
    out = ["report", which]
    if which in ("对账",):
        out += [f"--supplier={name('supplier')}"]
    if which in ("预算", "项目", "交接"):
        out += opt("--project", name("project", "项目", which != "预算"))
    return out + opt("--export", ask("导出到文件（空为只看）", True))


def confirm_scan() -> list[str]:
    code = docs("待确认的识别结果", ("扫描",), keep=lambda db, x: db.get("scan", x["id"])["state"] == "待确认")
    print(cli.details(query(reports.show, code)))
    out = ["scan", "confirm", code] + opt("--kind", word("种类不对时更正", scan.KIND, True)) + opt("--order", order("关联采购单（可跳过）", True))
    while fix := ask("更正内容（如 金额=100，没有直接回车）", True):
        out += [f"--set={fix}"]
    return out


def calc() -> list[str]:
    pj = name("project", "按哪个项目的物料需求测算（跳过为手工填写）", True)
    out = ["price", "calc", *(opt("--project", pj) if pj else in_lines(stock=False))]
    out += [f"--source={word('成本来源', pricing.SOURCE)}", f"--factor={ask('报价系数', default=query(lambda db: db.setting('报价系数', '1.15')))}"]
    how = word("安装费", pricing.INSTALL)
    out += [f"--install={how}={ask('安装费数值（比例写 15%，按单位写 50/台）')}"] if how != "不计" else []
    out += [f"--rounding={word('报价取整', pricing.ROUNDING)}"]
    return out + opt("--doc", ask("导出底价单数据到（.json，空为只看）", True))


def alive_loan(db, x) -> bool:
    return bool(db.val("SELECT 1 FROM stock WHERE ref_id=? AND qty>0", x["id"]))


ENTRIES: dict[str, tuple[str, str, str, object]] = {
    # 键: (视图, 名称, 说明, 问出命令的函数)
    "buy": ("采购", "采购", "新建采购单：正式、快速或历史补录", buy),
    "receive": ("库存", "入库", "按采购单收货，可分批，可直发项目", receive),
    "issue": ("库存", "领用", "领用到项目或办公使用", lambda: spend("issue")),
    "return": ("库存", "退库", "按原领用单退回，余料按段入库", give_back),
    "pay": ("结算", "付款", "合并付多单、分次付、预付款或个人垫付", pay),
    "find": ("查询", "查库存", "按名称查物品、数量和位置", lambda: ["show", name("item")]),
    "todo": ("查询", "待处理", "缺货、逾期、待付款和待开票", lambda: ["report", "提醒"]),
    "need": ("采购", "登记需求", "登记项目要用的物料和预算", lambda: ["purchase", "need", f"--project={name('project')}", *in_lines("预算单价", need=True)]),
    "plan": ("采购", "生成采购计划", "先预留可用库存，缺口按供应商出计划", lambda: ["purchase", "plan", name("project"), *opt("--until", ask("预留到期日", True))]),
    "order": ("采购", "计划下单", "把核对过的计划转为已下单", lambda: ["purchase", "order", order("采购计划", keep=lambda x: x["阶段"] == "计划")]),
    "reprice": ("采购", "补单价", "单价定下来后补录，成本同步补差", lambda: ["purchase", "price", order(), f"--row={ask('第几行', default='1')}", f"--price={ask('含税单价（可写 600/箱）')}"]),
    "sendback": ("采购", "退换货", "退款、换货给供应商", lambda: ["purchase", "return", order(keep=lambda x: x["交付"] in ("已收齐", "部分收货")), f"--mode={word('方式', buying.RETURN)}", *line({"行": ask("第几行", default="1"), "数量": ask("退回数量", True), "序列号": ask("序列号（按台管理时填）", True)})]),
    "close": ("采购", "关闭采购单", "剩下没到的不再收", lambda: ["purchase", "close", order(keep=lambda x: x["阶段"] != "已关闭"), f"--note={ask('原因')}"]),
    "add-stock": ("库存", "期初和其他入库", "期初库存、客户提供的物品", lambda: ["inventory", "add", *opt("--owner", name("company", "所有者（跳过用默认）", True)), *opt("--location", name("location", "存放位置（跳过用默认）", True)), *in_lines(stock=True)]),
    "consume": ("库存", "消耗", "登记现场或办公消耗", lambda: spend("consume")),
    "transfer": ("库存", "调拨", "换位置、保管人或发到现场", lambda: ["inventory", "transfer", *out_lines(), f"--to={name('location', '调到哪里')}", *opt("--project", name("project", "项目（调到现场时必选）", True)), *(["--transit"] if yes("先记为在途") else [])]),
    "arrive": ("库存", "在途到货", "在途调拨到货入位", lambda: ["inventory", "arrive", docs("在途的调拨单", ("调拨",), keep=lambda db, x: alive_loan(db, x))]),
    "lend": ("库存", "借出", "工具和设备借出，所有权不变", lambda: ["inventory", "lend", *out_lines(), f"--person={ask('借用人')}", *opt("--due", ask("应还日期", True))]),
    "giveback": ("库存", "归还", "归还借出的全部物品", lambda: ["inventory", "giveback", f"--from={docs('借出单', ('借出',), keep=alive_loan)}", *opt("--location", name("location", "还到哪里（跳过用默认）", True))]),
    "reserve": ("库存", "预留", "把库存留给项目", lambda: ["inventory", "reserve", f"--project={name('project')}", *line({"物品": name("item"), "数量": ask("数量")}), *opt("--until", ask("到期日", True))]),
    "release": ("库存", "释放预留", "放开不再需要的预留", lambda: ["inventory", "release", docs("预留单", ("预留",))]),
    "inspect": ("库存", "质检", "待检改为良品或损坏", lambda: ["inventory", "inspect", *out_lines(), f"--state={word('现在的状态', cli.COND)}", f"--result={word('质检结果', cli.COND)}"]),
    "scrap": ("库存", "报废", "报废并记下原因", lambda: ["inventory", "scrap", *out_lines(), f"--state={word('报废哪种状态的', cli.COND)}", f"--note={ask('原因')}"]),
    "count-out": ("库存", "导出盘点表", "导出 Excel，填实盘数量", lambda: ["inventory", "count", path("保存为（.xlsx）"), "--export", *opt("--location", name("location", "只盘哪个位置（跳过为全部）", True))]),
    "count-in": ("库存", "登记盘点", "按填好的盘点表登记差异", lambda: ["inventory", "count", path("填好的盘点表")]),
    "adjust": ("库存", "差异调整", "调整单行库存并写明原因", lambda: ["inventory", "adjust", pick("库存行", [(x["编号"], f"{x['物品']}  {x['数量']} {x['单位']}  {x['位置']}  {x['编号']}") for x in query(reports.stock_rows, {})]), ask("实际数量"), f"--note={ask('原因')}"]),
    "invoice": ("结算", "登记发票", "一张发票可对多单，也可分次开", bill),
    "apply": ("结算", "抵扣", "用预付款余额或多付金额抵扣采购单", lambda: ["settle", "apply", docs("付款单", ("付款",)), f"--order={order('抵扣哪张采购单', keep=lambda x: x['付款'] in ('未付', '部分付款'))}"]),
    "refund": ("结算", "供应商退款", "登记收到的退款", lambda: ["settle", "refund", docs("原付款单", ("付款",)), ask("退款金额"), *opt("--order", order("退哪张单多付的（跳过为预付款余额）", True, lambda x: x["付款"] == "多付待退"))]),
    "match": ("结算", "发票补关联", "先到的发票关联采购单", lambda: ["settle", "match", ask("发票号码"), f"--order={order(keep=lambda x: x['发票'] in ('未开', '部分开票'))}"]),
    "reimburse": ("结算", "垫付报销", "关联 reimb 的报销编号", lambda: ["settle", "reimburse", docs("垫付的付款单", ("付款",), keep=lambda db, x: db.get("pay", x["id"])["person"] and not db.get("pay", x["id"])["reimb"]), f"--ref={ask('报销月份、票号或编号')}"]),
    "quote": ("价格", "登记报价", "记录供应商报价和有效期", lambda: ["price", "quote", f"--supplier={name('supplier')}", *line({"物品": name("item"), "单价": ask("含税单价（可写 600/箱）"), "税率": ask("税率（如 13%）", True)}), *opt("--until", ask("有效期", True))]),
    "compare": ("价格", "比价", "各供应商最近价、历史最低和库存价", lambda: ["price", "compare", name("item"), f"--basis={word('口径', pricing.BASIS)}"]),
    "calc": ("价格", "成本和报价测算", "按系数和安装费测算，可给 doc 制表", calc),
    "batch": ("价格", "批次补价", "期初和盘盈批次补单价", lambda: ["price", "batch", pick("批次", [(x["code"], f"{x['code']}  {x['name']}  {base.q(x['qty'])} {x['unit']}  {base.m(x['value'])}") for x in query(lambda db: db.all(
        "SELECT b.*, i.name, i.unit FROM batch b JOIN item i ON i.id=b.item_id JOIN doc d ON d.id=b.doc_id WHERE b.line_id IS NULL AND d.status='有效' AND b.source<>'客户提供'"))]), ask("含税单价")]),
    "report": ("查询", "报表", "项目成本、对账、借还等，可导出 Excel", report),
    "list": ("查询", "列表", "物品、库存、采购单和资料", lambda: ["list", word("内容", reports.LIST), *ask("关键词", True).split()]),
    "code": ("查询", "扫码", "扫码枪输入，或识别照片里的条码", lambda: ["scan", "code", path("条码内容或照片")]),
    "scan": ("查询", "识别单据", "本机识别送货单、发票、付款截图", lambda: ["scan", "add", path("文件（可从访达拖入）"), *opt("--kind", word("种类（跳过为自动判断）", scan.KIND, True))]),
    "confirm": ("查询", "确认识别结果", "核对后入账", confirm_scan),
    "ignore": ("查询", "忽略识别结果", "不入账，原件不动", lambda: ["scan", "ignore", docs("待确认的识别结果", ("扫描",), keep=lambda db, x: db.get("scan", x["id"])["state"] == "待确认")]),
    "history": ("查询", "操作历史", "最近的单据", lambda: ["history"]),
    "undo": ("查询", "冲销", "冲销一张单据，有后续单据时先列出", lambda: ["undo", docs("冲销哪张单据", tuple(k for k in D.PREFIX if k not in ("冲销", "恢复"))), *opt("--note", ask("原因", True))]),
    "new-company": ("资料", "添加公司", "自己的公司或提供物品的客户", lambda: new_master("company")),
    "new-location": ("资料", "添加位置", "仓库、办公室、个人或现场", lambda: new_master("location")),
    "new-supplier": ("资料", "添加供应商", "联系人、结算方式和收款账户引用", lambda: new_master("supplier")),
    "new-item": ("资料", "添加物品", "单位、管理方式、包装换算和条码", new_item),
    "new-project": ("资料", "添加项目", "领用和预留要选项目", lambda: new_master("project")),
    "edit-item": ("资料", "修改物品", "改资料、最低库存或停用", edit_item),
    "edit-supplier": ("资料", "修改供应商", "改资料或停用", edit_supplier),
    "label": ("资料", "打印标签", "生成二维码标签", lambda: ["item", "label", *pick("哪些物品", [(x["编号"], f"{x['物品']}  {x['编号']}") for x in query(reports.listing, "物品")], multi=True), f"--out={path('保存为（.html）')}"]),
    "adopt": ("资料", "导入 Excel", "物品、期初、历史采购、报价等", lambda: ["adopt", word("种类", excel.KIND), path("Excel 文件")]),
    "template": ("资料", "导入模板", "生成空白模板", lambda: ["adopt", word("种类", excel.KIND), path("保存为（.xlsx）"), "--template"]),
    "config": ("资料", "设置", "默认公司、位置、报价系数和提醒天数", lambda: ["config", "set", word("设置项", cli.SETTING), ask("改成")]),
    "info": ("资料", "数据位置", "数据库位置、设置和基础资料", lambda: ["config", "show"]),
    "backup": ("资料", "备份", "备份数据库", lambda: ["config", "backup"]),
    "restore": ("资料", "恢复", "从备份恢复，先备份现在的库", lambda: ["config", "restore", path("备份文件")]),
}
COMMON = ("buy", "receive", "issue", "return", "pay", "find", "todo")
VIEWS = ("常用", "采购", "库存", "结算", "价格", "查询", "资料")


def empty() -> list[str]:
    """空库还缺什么，按顺序。"""
    return query(lambda db: [k for k, sql in (("new-company", "SELECT 1 FROM company WHERE kind='本公司'"), ("new-location", "SELECT 1 FROM location WHERE kind='仓库'"), ("new-supplier", "SELECT 1 FROM supplier"), ("new-item", "SELECT 1 FROM item"))
                             if not db.val(sql)])


# 新库按顺序要补的资料 → 命令
FIRST = {"new-company": "stock config company <公司名>（先登记自己的公司）", "new-location": "stock config location <仓库名>（先登记仓库）",
         "new-supplier": "stock supplier add <供应商>（先登记供应商）", "new-item": "stock item add <物品> --set 单位=个（先登记物品）"}


def status() -> dict[str, str]:
    """现状和下一步：只数数，不列物品、供应商和金额。"""
    if not D.db_path().is_file():
        return {"数据库": "还没有，第一次登记时创建", "下一步": FIRST["new-company"]}
    try:
        missing, pending = empty(), len(query(reports.reminders))
        out = {"库存": query(lambda db: f"{db.val('SELECT count(*) FROM item')} 种物品，{db.val('SELECT count(*) FROM supplier')} 家供应商"), "待处理": f"{pending} 项"}
    except (StockError, sqlite3.DatabaseError) as e:
        return {"数据库": f"读不了：{e}", "下一步": "stock config restore <备份文件>（从备份恢复）"}
    step = FIRST[missing[0]] if missing else "stock report（查看缺货、逾期、待付款和待开票）" if pending else "stock purchase add <物品> <数量> --supplier <供应商>（新建采购单）"
    return out | {"下一步": step}


def head() -> str:
    """界面顶部的两行：现状；下一步和它在界面里的入口。"""
    got = status()
    step = got.pop("下一步")
    tip = " · 直接 ↵ 选第一行" if step in FIRST.values() else " · 选「待处理」" if step.startswith("stock report") else " · 选「采购」" if step.startswith("stock purchase") else ""
    return " · ".join(f"{k} {v}" for k, v in got.items()) + f"\n下一步 {step}{tip}"


def rows(view: str) -> list[str]:
    if view == "常用":
        return [*dict.fromkeys([*empty(), *(("adopt", "template") if empty() else ()), *COMMON])]
    return [k for k, x in ENTRIES.items() if x[0] == view]


def text(key: str, missing: list[str]) -> str:
    _, label, why, _ = ENTRIES[key]
    return f"{'先 ' if key in missing else ''}{base.pad(label, 18 - (3 if key in missing else 0))}{why}"


def preview(key: str) -> str:
    if key not in ENTRIES:
        return ""
    missing = empty()
    out = [ENTRIES[key][1], "", ENTRIES[key][2], ""]
    if missing:
        out += ["新库还缺：" + "、".join(ENTRIES[k][1].removeprefix("添加") for k in missing), "也可以用「导入模板」填好后一次导入", ""]
    db = D.read()
    try:
        table = []
        if key in ("receive", "close"):
            table = [{k: x[k] for k in ("单号", "供应商", "交付")} for x in reports.orders(db, {}) if x["交付"] in ("未收货", "部分收货")]
        elif key in ("pay", "apply"):
            table = [{k: x[k] for k in ("单号", "供应商", "应付", "已付")} for x in reports.orders(db, {}) if x["付款"] in ("未付", "部分付款") and x["阶段"] != "计划"]
        elif key == "invoice":
            table = [{k: x[k] for k in ("单号", "供应商", "应付", "已开票")} for x in reports.orders(db, {}) if x["发票"] in ("未开", "部分开票")]
        elif key in ("issue", "find", "consume", "transfer", "reserve", "lend", "buy"):
            table = [{k: x[k] for k in ("物品", "可用", "单位", "提醒")} for x in reports.listing(db, "物品")]
        elif key == "giveback":
            table = [{k: x[k] for k in ("借用人", "物品", "未还", "应还", "逾期")} for x in reports.loans(db)]
        elif key in ("return", "undo", "history"):
            table = [{k: x[k] for k in ("单号", "类型", "内容")} for x in reports.history(db, {"kind": "领用" if key == "return" else None}, 15)]
        elif key == "todo":
            table = [{k: x[k] for k in ("事项", "对象", "说明")} for x in reports.reminders(db)]
        if table:
            out.append(base.table(table[:25]))
        elif not missing:
            out.append("现在没有相关记录")
    finally:
        db.con.close()
    return "\n".join(out)


def run(key: str) -> int:
    """问出参数，显示等价命令，再交给 cli（它会预览和确认）。"""
    print(f"\n{ENTRIES[key][1]}")
    argv = ENTRIES[key][3]()
    print("\nstock " + " ".join(shlex.quote(x) for x in argv) + "\n")
    return cli.main(argv)


def act(key: str) -> int:
    try:
        return run(key)
    except (KeyboardInterrupt, EOFError, Cancel):
        print("\n已取消")
        return cli.CANCELLED
    except (StockError, ValueError) as e:
        print(f"✗ {e}", file=sys.stderr)
        return cli.FAILED


def run_menu() -> int:
    view = "常用"
    while True:
        missing, keys = empty(), rows(view)
        print(f"\n{head()}\n\n采购库存 · {view}" + (f" · 待处理 {len(query(reports.reminders))}" if not missing else " · 新库，先添加下面标着「先」的资料"))
        for n, k in enumerate(keys, 1):
            print(f"{n:>3}  {text(k, missing)}")
        try:
            got = input("编号执行，v 换分组，q 退出：").strip()
        except (KeyboardInterrupt, EOFError):
            return cli.DONE
        if got in ("q", ""):
            return cli.DONE
        if got == "v":
            try:
                view = pick("分组", [(v, v) for v in VIEWS])
            except (Cancel, KeyboardInterrupt, EOFError):
                pass
        elif got.isdigit() and 1 <= int(got) <= len(keys):
            act(keys[int(got) - 1])
        else:
            print("没有这个编号")


def start() -> int:
    if not fzf_ready():
        return run_menu()
    with tempfile.TemporaryDirectory(prefix="stock-tui-") as state:
        env = os.environ | {"STOCK_PYTHON": sys.executable, "STOCK_TUI_STATE": state}
        old = signal.signal(signal.SIGINT, lambda *_: None)  # ^C 由界面和动作各自处理；不用 SIG_IGN，它会传给子进程
        try:
            return subprocess.run(["zsh", "-f", str(SCRIPT)], env=env, check=False).returncode
        finally:
            signal.signal(signal.SIGINT, old)


def helper(argv: list[str]) -> int:
    """给 tui.zsh 调用：rows、preview、view、act、pending。"""
    what, *rest = argv
    state = Path(os.environ["STOCK_TUI_STATE"]) / "view"
    view = state.read_text(encoding="utf-8").strip() if state.is_file() else "常用"
    if what == "rows":
        missing = empty()
        for k in rows(view):
            print(f"{k}\t{text(k, missing)}")
    elif what == "preview":
        print(preview(rest[0] if rest else ""))
    elif what == "view":
        state.write_text(VIEWS[(VIEWS.index(view) + int(rest[0])) % len(VIEWS)], encoding="utf-8")
    elif what == "pending":
        state.with_name("head").write_text(head(), encoding="utf-8")  # 每次回到列表都重新看现状
        print(len(query(reports.reminders)))
    elif what == "act":
        signal.signal(signal.SIGINT, signal.default_int_handler)
        return act(rest[0])
    return cli.DONE
