"""只读报表和提醒。每张报表返回一组行（中文列名），命令行、Excel 和 JSON 用同一份。"""
from __future__ import annotations

import json
from datetime import date, timedelta

from . import base, buying, ledger, master, money, pricing
from .base import StockError, m, q
from .db import Db
from .master import title

REPORT = {
    "提醒": "缺货、逾期、待付、待开票、预留到期等待处理事项", "库存": "按位置、所有者、保管人的现存分布", "流水": "物品或项目的出入库流水", "项目": "项目成本明细和合计",
    "预算": "项目需求、预算和实际对比", "供应商": "供应商往来汇总", "对账": "某供应商的对账单（需 --supplier）", "采购": "采购单及交付、付款、发票状态", "付款": "付款和退款记录",
    "发票": "发票和关联的采购单", "往来": "代付、跨公司使用的金额（不改变所有权）", "垫付": "个人垫付和报销关联", "借还": "借出未还的物品", "预留": "项目预留和剩余数量", "盘点": "盘点差异记录",
    "呆滞": "长期没有动过的库存", "交接": "领用、退库的交接记录（供 device 登记）", "质保": "在库和已领用批次的质保到期日", "自检": "核对现存、流水和成本池是否一致"}
LIST = {"物品": "物品和可用数量（默认）", "库存": "每一行现存，含分段、序列号和批次", "供应商": "供应商和未付金额", "采购": "采购单和状态", "公司": "公司", "位置": "存放位置", "项目": "项目", "单据": "最近的单据"}


def _filter(db: Db, alias: str, f: dict) -> tuple[str, list]:
    """公共筛选 → SQL 条件。"""
    sql, args = [], []
    for key, column, table in (("owner", "owner_id", "company"), ("location", "location_id", "location"), ("project", "project_id", "project")):
        if f.get(key):
            sql.append(f"{alias}.{column}=?")
            args.append(master.named(db, table, f[key], active=False)["id"])
    if f.get("item"):
        sql.append(f"{alias}.item_id=?")
        args.append(master.item(db, f["item"], active=False)["id"])
    return "".join(" AND " + x for x in sql), args


def _period(f: dict, column: str = "d.date") -> tuple[str, list]:
    sql, args = "", []
    for key, op in (("since", ">="), ("until", "<=")):
        if f.get(key):
            sql += f" AND {column}{op}?"
            args.append(base.day(f[key]))
    return sql, args


def packs(db: Db, s) -> str:
    """整包装和余料：915 米 = 3箱；230 米 = 余 230。"""
    factor, name = s["factor"], s["pack"]
    if not factor:
        row = db.one("SELECT * FROM pack WHERE item_id=? ORDER BY factor DESC LIMIT 1", s["item_id"])
        factor, name = (row["factor"], row["name"]) if row else (None, "")
    if not factor:
        return ""
    if s["segment"] and s["qty"] != factor:
        return "余料"
    n, rest = divmod(s["qty"], factor)
    return " ".join(x for x in (f"{n}{name}" if n else "", f"余 {q(rest)}" if rest else "") if x)


def stock_rows(db: Db, f: dict) -> list[dict]:
    cond, args = _filter(db, "s", f)
    out = []
    for s in db.all(ledger.row_sql(f"s.qty>0{cond}") + " ORDER BY i.code, c.name, l.name, b.date, s.id", *args):
        v = None if s["bvalue"] is None else ledger.worth(db, s)
        out.append({"编号": s["code"], "物品": f"{s['icode']} {title(s)}", "数量": q(s["qty"]), "单位": s["unit"], "包装": packs(db, s), "所有者": s["owner"], "位置": s["location"], "保管人": s["keeper"],
                    "项目": s["project"] or "", "状态": s["cond"], "序列号": s["serial"], "批次": s["batch"], "批号": s["lot"], "来源": s["source"], "入库": s["bdate"], "成本": m(v)})
    return out


def listing(db: Db, what: str, words: str = "", f: dict | None = None) -> list[dict]:
    f = f or {}
    if what == "库存":
        rows = stock_rows(db, f)
    elif what == "采购":
        rows = orders(db, f)
    elif what == "单据":
        rows = history(db, f, 100)
    elif what == "供应商":
        rows = suppliers(db)
    elif what == "物品":
        rows = []
        cond, args = _filter(db, "s", {k: v for k, v in f.items() if k != "project"})
        for it in db.all("SELECT * FROM item WHERE status='启用' ORDER BY code"):
            have = db.val(f"""SELECT ifnull(sum(s.qty),0) FROM stock s JOIN location l ON l.id=s.location_id WHERE s.item_id=? AND s.cond='良品' AND s.project_id IS NULL
                AND l.kind IN {master.USABLE}{cond}""", it["id"], *args)
            held = db.val(f"SELECT ifnull(sum(remain),0) FROM ({ledger.RESV} WHERE r.item_id=?)", it["id"])
            every = db.val(f"SELECT ifnull(sum(s.qty),0) FROM stock s WHERE s.item_id=?{cond}", it["id"], *args)
            rows.append({"编号": it["code"], "物品": title(it), "分类": it["category"], "可用": q(have - held), "预留": q(held), "全部": q(every), "单位": it["unit"], "管理": it["tracking"],
                         "最低库存": q(it["min_qty"]) if it["min_qty"] else "", "提醒": "缺货" if it["min_qty"] and have - held < it["min_qty"] else ""})
    else:
        table = {v: k for k, v in master.LABEL.items()}[what]
        kinds = " WHERE kind NOT IN ('在途','借出')" if table == "location" else ""
        rows = [{k: v for k, v in master.show(db, table, x).items() if k != "版本"} for x in db.all(f"SELECT * FROM {table}{kinds} ORDER BY name")]
    want = words.lower().split()
    return [x for x in rows if all(any(w in str(v).lower() for v in x.values()) for w in want)]


def orders(db: Db, f: dict) -> list[dict]:
    cond, args = _period(f)
    if f.get("supplier"):
        cond += " AND p.supplier_id=?"
        args.append(master.named(db, "supplier", f["supplier"], active=False)["id"])
    if f.get("project"):
        cond += " AND EXISTS(SELECT 1 FROM po_line l JOIN po_split t ON t.line_id=l.id WHERE l.po_id=p.id AND t.project_id=?)"
        args.append(master.named(db, "project", f["project"], active=False)["id"])
    out = []
    for x in db.all(f"""SELECT p.*, d.no, d.date, s.name supplier, c.name buyer, y.name payer FROM po p JOIN doc d ON d.id=p.id JOIN supplier s ON s.id=p.supplier_id JOIN company c ON c.id=p.buyer_id
            JOIN company y ON y.id=p.payer_id WHERE d.status='有效'{cond} ORDER BY d.date DESC, d.id DESC""", *args):
        s = buying.state(db, x["id"])
        out.append({"单号": x["no"], "日期": x["date"], "供应商": x["supplier"], "采购公司": x["buyer"], "付款公司": x["payer"], "方式": x["kind"], "阶段": x["state"], "应付": m(s["应付"]), "已付": m(s["已付"]), "已开票": m(s["已开票"]),
                    "交付": s["交付"], "付款": s["付款"], "发票": s["发票"], "应付日": x["due"] or ""})
    return out


def suppliers(db: Db) -> list[dict]:
    out = []
    for x in db.all("SELECT * FROM supplier ORDER BY name"):
        ss = [buying.state(db, p["id"]) for p in db.all("SELECT p.id FROM po p JOIN doc d ON d.id=p.id WHERE p.supplier_id=? AND d.status='有效' AND p.state<>'计划'", x["id"])]
        known = [s for s in ss if s["应付"] is not None]
        left = sum(money.balance(db, p["id"]) for p in db.all("SELECT p.id FROM pay p JOIN doc d ON d.id=p.id WHERE p.supplier_id=? AND p.amount>0 AND d.status='有效'", x["id"]))
        out.append({"名称": x["name"], "联系人": x["contact"], "电话": x["phone"], "结算": x["terms"] + (f" {x['days']} 天" if x["days"] else ""), "供货": x["supplies"], "采购": base.partial(sum(s["应付"] for s in known), len(ss) - len(known)),
                    "未付": base.partial(sum(s["未付"] for s in known if s["未付"] > 0), len(ss) - len(known)), "待退": base.partial(-sum(s["未付"] for s in known if s["未付"] < 0), len(ss) - len(known)), "未开票": base.partial(sum(s["未开票"] for s in known), len(ss) - len(known)), "预付余额": m(left),
                    "未定价": len(ss) - len(known) or "", "状态": x["status"]})
    return out


def statement(db: Db, f: dict) -> list[dict]:
    """对账单：应付增加和减少逐笔列出，余额正数是欠供应商的。冲销过的不列。"""
    if not f.get("supplier"):
        raise StockError("对账要写 --supplier 供应商")
    sup = master.named(db, "supplier", f["supplier"], active=False)["id"]
    company, rows = master.named(db, "company", f["owner"], active=False)["id"] if f.get("owner") else None, []
    for x in db.all("SELECT p.*, d.no, d.date, d.note FROM po p JOIN doc d ON d.id=p.id WHERE p.supplier_id=? AND d.status='有效' AND p.state<>'计划' AND (? IS NULL OR p.payer_id=?)", sup, company, company):
        s = buying.state(db, x["id"])
        rows.append((x["date"], x["no"], "采购", None if s["应付"] is None else s["应付"] + s["退货"], x["note"]))
    for x in db.all("""SELECT d.no, d.date, r.mode, sum(r.credit) v, p.payer_id FROM po_return r JOIN doc d ON d.id=r.doc_id JOIN po_line l ON l.id=r.line_id JOIN po p ON p.id=l.po_id
            WHERE p.supplier_id=? AND d.status='有效' AND (? IS NULL OR p.payer_id=?) GROUP BY d.id, r.mode HAVING v<>0""", sup, company, company):
        rows.append((x["date"], x["no"], x["mode"], -x["v"], ""))
    for x in db.all("SELECT p.*, d.no, d.date, d.note FROM pay p JOIN doc d ON d.id=p.id WHERE p.supplier_id=? AND d.status='有效' AND (? IS NULL OR p.company_id=?)", sup, company, company):
        rows.append((x["date"], x["no"], x["kind"], -x["amount"], x["ref"] or x["note"]))
    rows.sort(key=lambda x: (x[0], x[1]))
    since, until = base.day(f.get("since")), base.day(f.get("until"))
    total, out = sum(x[3] or 0 for x in rows if since and x[0] < since), []
    short = any(x[3] is None for x in rows if since and x[0] < since)  # 有未定价的采购之后，余额都不完整
    if since:
        out.append({"日期": since, "单号": "", "类型": "期初余额", "应付增加": "", "应付减少": "", "余额": base.partial(total, short), "说明": ""})
    for d, no, kind, v, note in rows:
        if (since and d < since) or (until and d > until):
            continue
        total, short = total + (v or 0), short or v is None
        out.append({"日期": d, "单号": no, "类型": kind, "应付增加": "未知" if v is None else m(v) if v >= 0 else "", "应付减少": m(-v) if v is not None and v < 0 else "", "余额": base.partial(total, short), "说明": note})
    return out


def flow(db: Db, f: dict) -> list[dict]:
    cond, args = _filter(db, "m", f)
    when, more = _period(f)
    if f.get("doc"):
        cond += " AND m.doc_id=?"
        args.append(f["doc"])
    return [{"日期": x["date"], "单号": x["no"], "类型": ("冲销 " if x["reverses"] else "") + x["kind"], "物品": f"{x['icode']} {title(x)}", "数量": q(x["qty"]), "单位": x["unit"], "金额": m(x["value"]), "位置": x["location"],
             "所有者": x["owner"], "使用公司": x["user"] or "", "项目": x["project"] or "", "批次": x["batch"], "序列号": x["serial"], "经手": x["operator"]}
            for x in db.all(f"""SELECT m.*, d.no, d.date, d.operator, d.reverses, i.code icode, i.name, i.brand, i.model, i.spec, i.unit, l.name location, c.name owner, u.name user, p.name project, b.code batch, s.serial
                FROM move m JOIN doc d ON d.id=m.doc_id JOIN item i ON i.id=m.item_id JOIN location l ON l.id=m.location_id JOIN company c ON c.id=m.owner_id JOIN batch b ON b.id=m.batch_id
                JOIN stock s ON s.id=m.stock_id LEFT JOIN company u ON u.id=m.user_id LEFT JOIN project p ON p.id=m.project_id WHERE 1{cond}{when} ORDER BY d.date, m.id""", *args, *more)]


def fees(db: Db, project: int | None = None) -> list:
    return db.all("SELECT f.*, d.no, d.date, p.name project FROM po_fee f JOIN doc d ON d.id=f.po_id JOIN po o ON o.id=f.po_id LEFT JOIN project p ON p.id=f.project_id WHERE f.mode='单独' AND d.status='有效' AND o.state<>'计划' AND (? IS NULL OR f.project_id=?)",
                  project, project)


def project_rows(db: Db, f: dict) -> list[dict]:
    """写了项目时列明细，没写时每个项目一行。只算物料和单独列支的采购费用，不做项目财务。"""
    if not f.get("project"):
        out = []
        for pj in db.all("SELECT * FROM project ORDER BY name"):
            _, value, unknown = pricing.project_cost(db, pj["id"])
            extra = sum(x["amount"] for x in fees(db, pj["id"]))
            if value or unknown or extra:
                out.append({"项目": pj["name"], "物料成本": base.partial(value, unknown), "单独费用": m(extra), "合计": base.partial(value + extra, unknown), "价格未知项": db.val(
                    "SELECT count(DISTINCT m.item_id) FROM move m JOIN doc d ON d.id=m.doc_id JOIN batch b ON b.id=m.batch_id WHERE m.project_id=? AND b.value IS NULL AND d.status='有效' AND d.reverses IS NULL", pj["id"]) if unknown else ""})
        return out
    pj = master.named(db, "project", f["project"], active=False)
    out, total = [], 0
    for x in db.all("SELECT DISTINCT item_id, owner_id FROM move WHERE project_id=? ORDER BY 1,2", pj["id"]):
        it, used, value, unknown = db.get("item", x["item_id"]), 0, 0, 0
        for mv in db.all("SELECT m.* FROM move m JOIN doc d ON d.id=m.doc_id WHERE m.project_id=? AND m.item_id=? AND m.owner_id=? AND m.kind IN ('领用','消耗') AND m.qty<0 AND d.status='有效'", pj["id"], it["id"], x["owner_id"]):
            took, v, back, back_value = ledger.effective(db, mv)
            used, value, unknown = used + took - back, value + (v or 0) - back_value, unknown + (took - back if v is None else 0)
        if used or value:
            owner = db.get("company", x["owner_id"])
            out.append({"物品": f"{it['code']} {title(it)}", "净领用": q(used), "单位": it["unit"], "成本": base.partial(value, unknown) if used != unknown else "未知", "价格未知": q(unknown) if unknown else "", "所有者": owner["name"],
                        "说明": "客户提供，不计采购支出" if owner["kind"] == "客户" else ""})
            total += value
    for x in fees(db, pj["id"]):
        out.append({"物品": f"费用：{x['name']}", "净领用": "", "单位": "", "成本": m(x["amount"]), "价格未知": "", "所有者": "", "说明": x["no"]})
        total += x["amount"]
    if out:
        short = any(x["价格未知"] for x in out)
        out.append({"物品": "合计", "净领用": "", "单位": "", "成本": base.partial(total, short), "价格未知": "有" if short else "", "所有者": "", "说明": ""})
    return out


def payments(db: Db, f: dict, only_person: bool = False) -> list[dict]:
    cond, args = _period(f)
    if f.get("supplier"):
        cond += " AND p.supplier_id=?"
        args.append(master.named(db, "supplier", f["supplier"], active=False)["id"])
    if only_person:
        cond += " AND p.person<>''"
    return [{"日期": x["date"], "单号": x["no"], "供应商": x["supplier"], "类型": x["kind"], "金额": m(x["amount"]), "余额": m(money.balance(db, x["id"])) if x["amount"] > 0 else "", "付款公司": x["company"], "方式": x["method"],
             "流水号": x["ref"], "垫付人": x["person"], "报销": x["reimb"] or ("待报销" if x["person"] and x["amount"] > 0 else ""), "采购单": "、".join(a["no"] for a in db.all(
                 "SELECT DISTINCT o.no FROM pay_alloc a JOIN doc d ON d.id=a.doc_id JOIN doc o ON o.id=a.po_id WHERE a.pay_id=? AND d.status='有效'", x["id"]))}
            for x in db.all(f"""SELECT p.*, d.no, d.date, s.name supplier, c.name company FROM pay p JOIN doc d ON d.id=p.id JOIN supplier s ON s.id=p.supplier_id JOIN company c ON c.id=p.company_id
                WHERE d.status='有效'{cond} ORDER BY d.date, d.id""", *args)]


def invoices(db: Db, f: dict) -> list[dict]:
    cond, args = _period(f)
    if f.get("supplier"):
        cond += " AND i.supplier_id=?"
        args.append(master.named(db, "supplier", f["supplier"], active=False)["id"])
    out = []
    for x in db.all(f"""SELECT i.*, d.no, d.date, s.name supplier, c.name company FROM invoice i JOIN doc d ON d.id=i.id JOIN supplier s ON s.id=i.supplier_id JOIN company c ON c.id=i.company_id
            WHERE d.status='有效'{cond} ORDER BY d.date, d.id""", *args):
        to = db.all("SELECT o.no, sum(a.amount) v FROM inv_alloc a JOIN doc d ON d.id=a.doc_id JOIN doc o ON o.id=a.po_id WHERE a.inv_id=? AND d.status='有效' GROUP BY 1", x["id"])
        out.append({"日期": x["date"], "单号": x["no"], "发票号": x["number"], "供应商": x["supplier"], "抬头": x["company"], "金额": m(x["amount"]), "税额": m(x["tax"]), "采购单": "、".join(f"{a['no']} {m(a['v'])}" for a in to),
                    "未关联": m(x["amount"] - sum(a["v"] for a in to))})
    return out


def between(db: Db, f: dict) -> list[dict]:
    """代付和跨公司使用，按两家公司汇总。"""
    out = []
    for x in db.all("""SELECT c.name a, y.name b, sum(l.amount) v FROM pay_alloc l JOIN doc d ON d.id=l.doc_id JOIN pay p ON p.id=l.pay_id JOIN po o ON o.id=l.po_id JOIN company c ON c.id=p.company_id
            JOIN company y ON y.id=o.payer_id WHERE d.status='有效' AND p.company_id<>o.payer_id GROUP BY 1,2"""):
        out.append({"类型": "代付", "出方": x["a"], "受益方": x["b"], "金额": m(x["v"]), "价格未知": ""})
    sums: dict = {}
    for mv in db.all("""SELECT m.* FROM move m JOIN doc d ON d.id=m.doc_id JOIN company o ON o.id=m.owner_id WHERE m.user_id IS NOT NULL AND m.user_id<>m.owner_id AND o.kind='本公司'
            AND m.kind IN ('领用','消耗') AND m.qty<0 AND d.status='有效'"""):
        took, v, back, back_value = ledger.effective(db, mv)
        s = sums.setdefault((mv["owner_id"], mv["user_id"]), [0, 0])
        s[0] += 0 if v is None else v - back_value
        s[1] += v is None and took > back
    for (a, b), (v, unknown) in sums.items():
        if v or unknown:
            out.append({"类型": "使用物料", "出方": db.get("company", a)["name"], "受益方": db.get("company", b)["name"], "金额": base.partial(v, unknown), "价格未知": unknown or ""})
    return out


def loans(db: Db) -> list[dict]:
    out = []
    for s in db.all(ledger.row_sql("s.qty>0 AND l.kind='借出'") + " ORDER BY s.ref_id, s.id"):
        x = db.one("SELECT n.*, d.no, d.date, c.name company FROM loan n JOIN doc d ON d.id=n.id LEFT JOIN company c ON c.id=n.company_id WHERE n.id=?", s["ref_id"])
        out.append({"单号": x["no"], "日期": x["date"], "借用人": x["borrower"], "借用公司": x["company"] or "", "物品": f"{s['icode']} {title(s)}", "未还": q(s["qty"]), "单位": s["unit"], "序列号": s["serial"], "所有者": s["owner"],
                    "应还": x["due"] or "", "逾期": "逾期" if x["due"] and x["due"] < base.today() else ""})
    return out


def reservations(db: Db) -> list[dict]:
    return [{"单号": x["no"], "项目": x["project"], "物品": x["name"], "预留": q(x["qty"]), "剩余": q(x["remain"]), "单位": x["unit"], "所有者": x["owner"], "到期": x["until"] or "", "逾期": "逾期" if x["until"] and x["until"] < base.today() else ""}
            for x in db.all(f"SELECT * FROM ({ledger.RESV}) WHERE remain>0 ORDER BY ifnull(until,'9999'), id")]


def counts(db: Db, f: dict) -> list[dict]:
    when, args = _period(f)
    return [{"日期": x["date"], "单号": x["no"], "库存": x["code"], "物品": title(x), "账面": q(x["book"]), "实盘": q(x["actual"]), "差异": q(x["actual"] - x["book"]), "原因": x["note"]} for x in db.all(
        f"""SELECT n.*, d.no, d.date, d.note, s.code, i.name, i.brand, i.model, i.spec FROM count_line n JOIN doc d ON d.id=n.doc_id JOIN stock s ON s.id=n.stock_id JOIN item i ON i.id=s.item_id
            WHERE d.status='有效' AND n.book<>n.actual{when} ORDER BY d.date, n.id""", *args)]


def idle(db: Db, days: int) -> list[dict]:
    limit = (date.fromisoformat(base.today()) - timedelta(days=days)).isoformat()
    return [{"物品": f"{x['icode']} {title(x)}", "编号": x["code"], "数量": q(x["qty"]), "单位": x["unit"], "位置": x["location"], "最后变动": x["last"], "成本": m(ledger.worth(db, x))} for x in db.all(
        f"SELECT * FROM (SELECT t.*, (SELECT max(d.date) FROM move m JOIN doc d ON d.id=m.doc_id WHERE m.stock_id=t.id) last FROM ({ledger.row_sql('s.qty>0')}) t) WHERE last<=? ORDER BY last", limit)]


def handoff(db: Db, f: dict) -> list[dict]:
    """领用、消耗、直发和退库，每条流水一个固定的交接记录编号，device 按编号去重。退库数量是负数。"""
    cond, args = _filter(db, "m", {k: v for k, v in f.items() if k in ("project", "item")})
    when, more = _period(f)
    out = []
    for x in db.all(f"""SELECT m.*, d.no, d.date, i.code icode, i.name, i.brand, i.model, i.spec, i.unit, p.name project, s.serial, n.device FROM move m JOIN doc d ON d.id=m.doc_id JOIN item i ON i.id=m.item_id
            JOIN project p ON p.id=m.project_id JOIN stock s ON s.id=m.stock_id LEFT JOIN serialno n ON n.item_id=m.item_id AND n.serial=s.serial AND s.serial<>''
            WHERE m.kind IN ('领用','消耗','退库') AND d.status='有效' AND d.reverses IS NULL{cond}{when} ORDER BY m.id""", *args, *more):
        n = db.val("SELECT count(*) FROM move WHERE doc_id=? AND id<=? AND kind IN ('领用','消耗','退库')", x["doc_id"], x["id"])
        out.append({"交接记录编号": f"{x['no']}-{n}", "日期": x["date"], "动作": x["kind"], "项目": x["project"], "名称": x["name"], "规格型号": " ".join(v for v in (x["brand"], x["model"], x["spec"]) if v),
                    "数量": q(-x["qty"]), "单位": x["unit"], "序列号": x["serial"], "设备编号": x["device"] or ""})
    return out


def warranty(db: Db, days: int) -> list[dict]:
    limit = (date.fromisoformat(base.today()) + timedelta(days=days)).isoformat()
    return [{"物品": f"{x['icode']} {x['name']}", "批次": x["code"], "供应商": x["supplier"] or "", "入库": x["date"], "质保到": x["warranty_until"], "状态": "已过保" if x["warranty_until"] < base.today() else "在保"} for x in db.all(
        """SELECT b.*, i.code icode, i.name, s.name supplier FROM batch b JOIN doc d ON d.id=b.doc_id JOIN item i ON i.id=b.item_id LEFT JOIN supplier s ON s.id=b.supplier_id
            WHERE d.status='有效' AND b.warranty_until IS NOT NULL AND b.warranty_until<=? ORDER BY b.warranty_until""", limit)]


def reminders(db: Db) -> list[dict]:
    now, out = base.today(), []
    soon = (date.fromisoformat(now) + timedelta(days=int(db.setting("提前提醒天数", "7")))).isoformat()

    def add(kind, what, why, when=""):
        out.append({"事项": kind, "对象": what, "说明": why, "日期": when or ""})

    for x in listing(db, "物品"):
        if x["提醒"]:
            add("缺货", f"{x['编号']} {x['物品']}", f"可用 {x['可用']} {x['单位']}，最低 {x['最低库存']}")
    for x in reservations(db):
        if x["到期"] and x["到期"] <= soon:
            add("预留到期", x["单号"], f"{x['项目']} {x['物品']} 还剩 {x['剩余']} {x['单位']}", x["到期"])
    for x in loans(db):
        if x["应还"] and x["应还"] <= soon:
            add("借用逾期" if x["逾期"] else "借用将到期", x["单号"], f"{x['借用人']} {x['物品']} {x['未还']} {x['单位']}", x["应还"])
    for x in db.all("SELECT p.*, d.no, d.date, s.name supplier FROM po p JOIN doc d ON d.id=p.id JOIN supplier s ON s.id=p.supplier_id WHERE d.status='有效'"):
        s = buying.state(db, x["id"])
        if x["state"] == "计划":
            add("待下单", x["no"], x["supplier"], x["expect"])
            continue
        if s["应付"] is None:
            add("价格未知", x["no"], f"{x['supplier']} 有未定单价")
        elif s["未付"] < 0:
            add("待退款", x["no"], f"{x['supplier']} 多付 {m(-s['未付'])}")
        elif s["未付"] > 0:
            dues, paid = db.all("SELECT * FROM po_due WHERE po_id=? ORDER BY due, id", x["id"]), s["已付"]
            for d in dues:
                left, paid = d["amount"] - min(paid, d["amount"]), max(paid - d["amount"], 0)
                if left and d["due"] <= soon:
                    add("逾期未付" if d["due"] < now else "待付款", x["no"], f"{x['supplier']} {d['name']} {m(left)}", d["due"])
            if not dues and (not x["due"] or x["due"] <= soon):
                add("逾期未付" if x["due"] and x["due"] < now else "待付款", x["no"], f"{x['supplier']} 未付 {m(s['未付'])}", x["due"])
        if s["应付"] is not None and x["need_invoice"] and s["已付"] and s["未开票"] > 0:
            add("待开票", x["no"], f"{x['supplier']} 未开票 {m(s['未开票'])}")
        if s["应付"] is not None and s["未开票"] < 0:
            add("金额异常", x["no"], f"多开票 {m(-s['未开票'])}")
        if x["kind"] != "历史" and x["state"] == "已下单" and x["expect"] and x["expect"] < now and s["交付"] in ("未收货", "部分收货"):
            add("到货逾期", x["no"], f"{x['supplier']} {s['交付']}", x["expect"])
    for x in db.all("SELECT t.*, d.no FROM transit t JOIN doc d ON d.id=t.id WHERE d.status='有效' AND t.expect<? AND EXISTS(SELECT 1 FROM stock s WHERE s.ref_id=t.id AND s.qty>0)", now):
        add("在途逾期", x["no"], "调拨还没到货", x["expect"])
    for x in db.all("SELECT b.code, i.name, b.value FROM batch b JOIN doc d ON d.id=b.doc_id JOIN item i ON i.id=b.item_id WHERE d.status='有效' AND b.line_id IS NULL AND (b.value IS NULL OR b.estimated=1) AND b.source<>'盘盈'"):
        add("待定价", x["code"], f"{x['name']} {'价格未知' if x['value'] is None else '暂估'}")
    for x in payments(db, {}, only_person=True):
        if x["报销"] == "待报销":
            add("垫付待报销", x["单号"], f"{x['垫付人']} {x['金额']}", x["日期"])
    for x in db.all("SELECT s.code, i.name, s.qty, i.unit, s.cond FROM stock s JOIN item i ON i.id=s.item_id WHERE s.qty>0 AND s.cond<>'良品'"):
        add("待质检" if x["cond"] == "待检" else "损坏待处理", x["code"], f"{x['name']} {q(x['qty'])} {x['unit']}")
    limit = (date.fromisoformat(now) - timedelta(days=int(db.setting("盘点周期", "90")))).isoformat()
    for x in db.all(f"""SELECT l.name, (SELECT max(d.date) FROM count_line n JOIN doc d ON d.id=n.doc_id JOIN stock t ON t.id=n.stock_id WHERE t.location_id=l.id AND d.status='有效') last,
            (SELECT min(d.date) FROM move m JOIN doc d ON d.id=m.doc_id WHERE m.location_id=l.id) first FROM location l WHERE l.kind IN {master.USABLE} AND EXISTS(SELECT 1 FROM stock s WHERE s.location_id=l.id AND s.qty>0)"""):
        if (x["last"] or x["first"]) < limit:
            add("盘点逾期", x["name"], f"上次盘点 {x['last'] or '从未'}", x["last"] or x["first"])
    for x in db.all("SELECT s.code, s.kind, s.path FROM scan s JOIN doc d ON d.id=s.doc_id WHERE s.state='待确认' AND d.status='有效'"):
        add("识别待确认", x["code"], f"{x['kind']} {x['path'].rpartition('/')[2]}")
    return out


def history(db: Db, f: dict, limit: int = 30) -> list[dict]:
    cond, args = _period(f)
    if f.get("kind"):
        cond += " AND d.kind=?"
        args.append(f["kind"])
    return [{"单号": x["no"], "日期": x["date"], "类型": x["kind"], "内容": x["summary"], "状态": x["status"], "操作人": x["operator"], "设备": x["device"], "时间": x["created_at"], "备注": x["note"]}
            for x in db.all(f"SELECT d.* FROM doc d WHERE 1{cond} ORDER BY d.id DESC LIMIT ?", *args, limit)]


def run(db: Db, name: str, f: dict) -> list[dict]:
    days = f.get("days")
    table = {"提醒": lambda: reminders(db), "库存": lambda: stock_rows(db, f), "流水": lambda: flow(db, f), "项目": lambda: project_rows(db, f), "供应商": lambda: suppliers(db), "对账": lambda: statement(db, f),
             "采购": lambda: orders(db, f), "付款": lambda: payments(db, f), "发票": lambda: invoices(db, f), "往来": lambda: between(db, f), "垫付": lambda: payments(db, f, True), "借还": lambda: loans(db),
             "预留": lambda: reservations(db), "盘点": lambda: counts(db, f), "呆滞": lambda: idle(db, days or 180), "交接": lambda: handoff(db, f), "质保": lambda: warranty(db, days or 30),
             "自检": lambda: [{"问题": x} for x in ledger.audit(db)]}
    if name == "预算":
        if not f.get("project"):
            raise StockError("预算要写 --project 项目")
        return pricing.budget(db, f["project"])
    return table[name]()


def show(db: Db, text: str) -> dict:
    """按编号、条码、序列号或名称看详情：单据、物品、库存行、批次、设备、供应商、项目。"""
    text = text.strip()
    code = text.removeprefix("stock:seg:").upper()
    if s := db.one("SELECT * FROM scan WHERE code=?", code):
        return {"类型": "识别", "单号": s["code"], "种类": s["kind"], "状态": s["state"] if db.get("doc", s["doc_id"])["status"] == "有效" else "已冲销", "原件": s["path"], "方式": s["engine"], "内容": json.loads(s["data"]), "原文": s["text"][:2000]}
    if doc := db.one("SELECT * FROM doc WHERE no=?", code):
        return document(db, doc)
    if s := db.one("SELECT s.id, s.item_id FROM stock s LEFT JOIN serialno n ON n.item_id=s.item_id AND n.serial=s.serial WHERE s.code=? OR (s.serial<>'' AND (s.serial=? OR n.device=?)) ORDER BY s.qty DESC, s.id DESC", code, text, text):
        x = ledger.row(db, s["id"])
        return {"类型": "库存", "编号": x["code"], "物品": f"{x['icode']} {title(x)}", "数量": q(x["qty"]), "位置": x["location"], "所有者": x["owner"], "保管人": x["keeper"], "状态": x["cond"], "序列号": x["serial"],
                "设备编号": db.val("SELECT device FROM serialno WHERE item_id=? AND serial=?", x["item_id"], x["serial"]) or "", "批次": x["batch"], "批号": x["lot"], "质保到": x["warranty_until"] or "", "原长": q(x["orig"]) if x["segment"] else "",
                "流水": [{k: r[k] for k in ("日期", "单号", "类型", "数量", "位置", "项目")} for r in flow(db, {"item": x["icode"]}) if r["批次"] == x["batch"] and r["序列号"] == x["serial"]]}
    if b := db.one("SELECT * FROM batch WHERE code=?", code):
        it = db.get("item", b["item_id"])
        return {"类型": "批次", "编号": b["code"], "物品": f"{it['code']} {title(it)}", "来源": b["source"], "入库单": db.get("doc", b["doc_id"])["no"], "数量": q(b["qty"]), "金额": m(b["value"]) + ("（暂估）" if b["estimated"] else ""),
                "单价": base.p(base.unit_price(b["value"], b["qty"])), "换算": f"1 {b['pack']} = {q(b['factor'])} {it['unit']}" if b["factor"] else "", "质保到": b["warranty_until"] or "",
                "现存": [x for x in stock_rows(db, {"item": it["code"]}) if x["批次"] == b["code"]]}
    for table in ("project", "supplier", "location", "company"):
        if x := db.one(f"SELECT * FROM {table} WHERE name=?", text):
            out = {"类型": master.LABEL[table]} | master.show(db, table, x)
            if table == "project":
                out |= {"物料": [{"物品": title(g["item"]), **{k: q(g[k]) for k in ("需求", "已领用", "专用", "已预留", "在途采购", "缺口")}} for g in buying.gaps(db, x["id"])], "成本": project_rows(db, {"project": text})}
            if table == "supplier":
                out["采购"] = [{k: r[k] for k in ("单号", "日期", "应付", "已付", "交付", "付款", "发票")} for r in orders(db, {"supplier": text})]
            if table in ("location", "company"):
                out["库存"] = stock_rows(db, {"location" if table == "location" else "owner": text})
            return out
    it = master.item(db, text, active=False)
    cond = {"item": it["code"]}
    return {"类型": "物品"} | master.show(db, "item", it) | {"条码": "、".join(x["code"] for x in db.all("SELECT code FROM barcode WHERE item_id=?", it["id"])),
            "包装": "、".join(f"1 {x['name']} = {q(x['factor'])} {it['unit']}" for x in db.all("SELECT * FROM pack WHERE item_id=?", it["id"])),
            "现存": [{k: r[k] for k in ("编号", "数量", "包装", "所有者", "位置", "状态", "序列号", "批次", "成本")} for r in stock_rows(db, cond)],
            "价格": [{k: r[k] for k in ("供应商", "日期", "来源")} | {"含税单价": base.p(r["price"]), "税率": base.r(r["tax"])} for r in pricing.history(db, it["id"])[:10]]}


def document(db: Db, d) -> dict:
    out = {"类型": f"{d['kind']}单", "单号": d["no"], "日期": d["date"], "状态": d["status"], "内容": d["summary"], "备注": d["note"], "操作人": d["operator"], "设备": d["device"], "时间": d["created_at"]}
    if d["reverses"]:
        out["冲销的单据"] = db.get("doc", d["reverses"])["no"]
    if by := db.val("SELECT no FROM doc WHERE reverses=?", d["id"]):
        out["冲销单"] = by
    if d["kind"] == "采购":
        x = buying.po(db, d["no"]) if d["status"] == "有效" else db.one("SELECT * FROM po WHERE id=?", d["id"])
        out |= {"版本": x["version"], "阶段": x["state"], "方式": x["kind"], "应付日": x["due"] or ""}
        if d["status"] == "有效":
            s = buying.state(db, d["id"])
            out |= {"供应商": x["supplier"], "采购公司": x["buyer"], "付款公司": x["payer"], "所有者": x["owner"]} | {k: m(s[k]) if k in ("应付", "已付", "未付", "已开票", "未开票") else s[k] for k in ("应付", "已付", "未付", "已开票", "未开票", "交付", "付款", "发票")}
        lines = []
        for l in db.all(buying.SORT + " WHERE l.po_id=? ORDER BY l.n", d["id"]):
            st = buying.line_state(db, l)
            lines.append({"行": l["n"], "物品": f"{l['icode']} {title(l)}", "数量": q(l["qty"]), "单位": l["unit"], "含税单价": base.p(l["price"]), "税率": base.r(l["tax"]), "金额": m(l["amount"]), "分摊费用": m(l["fee"]), "净收": q(st["净收"]), "待收": q(st["待收"]),
                          "项目": "、".join(f"{t['name']} {q(t['qty'])}" for t in db.all("SELECT p.name, t.qty FROM po_split t JOIN project p ON p.id=t.project_id WHERE t.line_id=?", l["id"]))})
        out["明细"] = lines
        out["费用"] = [{"名称": x["name"], "金额": m(x["amount"]), "分摊": x["mode"]} for x in db.all("SELECT * FROM po_fee WHERE po_id=?", d["id"])]
        out["分期"] = [{"名称": x["name"], "金额": m(x["amount"]), "日期": x["due"]} for x in db.all("SELECT * FROM po_due WHERE po_id=? ORDER BY due", d["id"])]
    moves = flow(db, {"doc": d["id"]})
    if moves:
        out["流水"] = [{k: x[k] for k in ("类型", "物品", "数量", "单位", "金额", "位置", "所有者", "项目", "批次", "序列号")} for x in moves]
    out["后续单据"] = [{"单号": x["no"], "类型": x["kind"], "状态": x["status"]} for x in db.all("SELECT d.* FROM dep JOIN doc d ON d.id=dep.doc_id WHERE dep.on_id=? ORDER BY d.id", d["id"])]
    out["附件"] = [{"种类": x["kind"], "路径": x["path"]} for x in db.all("SELECT * FROM attach WHERE doc_id=? OR target=?", d["id"], d["no"])]
    return {k: v for k, v in out.items() if v != [] and v != ""}
