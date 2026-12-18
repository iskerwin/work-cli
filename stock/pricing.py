"""价格：采购历史和报价、多供应商同口径比较、内部成本和报价测算。"""
from __future__ import annotations

import sqlite3
from decimal import Decimal, InvalidOperation

from . import base, buying, ledger, master
from .base import StockError, div, p
from .db import Db
from .master import title

BASIS = {"含税": "都换成含税单价比较（默认）", "不含税": "都换成不含税单价比较，税率未知的不参与"}
SOURCE = {"库存价": "在库的平均成本", "最近价": "最近一次有效的含税进价（默认）", "最低价": "历史最低含税进价", "参考价": "物品资料里的参考价"}
INSTALL = {"不计": "不算安装费（默认）", "比例": "按材料报价的百分比（如 比例=15%）", "单位": "按每个单位多少元（如 单位=50）", "固定": "整单一笔（如 固定=3000）"}


def history(db: Db, item: int) -> list[dict]:
    """已下单的采购价和报价，新的在前。报价过了有效期就不算有效。"""
    out = [{"供应商": x["supplier"], "日期": x["date"], "来源": x["no"], "price": x["price"], "tax": x["tax"], "有效": True, "数量": x["qty"], "报价": False}
           for x in db.all("""SELECT l.price, l.tax, l.qty, d.date, d.no, d.id, s.name supplier FROM po_line l JOIN doc d ON d.id=l.po_id JOIN po p ON p.id=l.po_id
               JOIN supplier s ON s.id=p.supplier_id WHERE l.item_id=? AND l.price IS NOT NULL AND d.status='有效' AND p.state<>'计划' ORDER BY d.date DESC, d.id DESC""", item)]
    for x in db.all("""SELECT q.*, d.no, s.name supplier FROM quote q JOIN doc d ON d.id=q.doc_id JOIN supplier s ON s.id=q.supplier_id WHERE q.item_id=? AND d.status='有效'
            ORDER BY q.date DESC, q.id DESC""", item):
        out.append({"供应商": x["supplier"], "日期": x["date"], "来源": x["no"], "price": x["price"], "tax": x["tax"], "有效": not x["until"] or x["until"] >= base.today(),
                    "数量": x["min_qty"], "报价": True})
    return sorted(out, key=lambda x: x["日期"], reverse=True)


def to_basis(price: int, tax: int | None, basis: str) -> int | None:
    return price if basis == "含税" else None if tax is None else div(price * 10000, 10000 + tax)


def stock_price(db: Db, item: int, owner: int | None = None) -> tuple[int | None, int, int]:
    """（在库平均单价，价格已知的数量，价格未知的数量）。客户提供的不算。"""
    it = db.get("item", item)
    who, args = ("AND s.owner_id=?", (item, owner)) if owner else ("", (item,))
    rows = db.all(f"""SELECT s.*, b.value bvalue FROM stock s JOIN batch b ON b.id=s.batch_id JOIN company c ON c.id=s.owner_id
        WHERE s.item_id=? {who} AND s.qty>0 AND c.kind='本公司'""", *args)
    known = sum(x["qty"] for x in rows if x["bvalue"] is not None)
    unknown = sum(x["qty"] for x in rows if x["bvalue"] is None)
    if it["costing"] == "加权":
        value = sum(x["value"] for x in db.all("SELECT * FROM pool WHERE item_id=?", item) if x["owner_id"] in {r["owner_id"] for r in rows})
    else:
        value = sum(x["value"] for x in rows if x["bvalue"] is not None)
    return base.unit_price(value, known), known, unknown


def add_quote(db: Db, supplier: str, lines: list[dict], date: str | None = None, until: str | None = None, note: str = "", source: str | None = None) -> int:
    sup = master.named(db, "supplier", supplier)
    if not lines:
        raise StockError("要写报价：--line 物品=…,单价=…")
    doc = db.doc("报价", date, note, source, f"{sup['name']} 报价 {len(lines)} 项")
    when = db.get("doc", doc)["date"]
    for x in lines:
        it = master.item(db, x.get("物品", ""))
        least, _, factor = master.quantity(db, it, x["数量"]) if x.get("数量") else (0, "", None)
        per, tax, unit = buying._price(db, it, x, None)
        if per is None:
            raise StockError(f"{title(it)} 的报价要写单价")
        one = div(per * base.QTY, unit)
        db.insert("quote", doc_id=doc, supplier_id=sup["id"], item_id=it["id"], price=one, tax=tax, date=when, until=base.day(until, "有效期"), min_qty=least)
        db.say(f"{sup['name']} 报 {title(it)} 含税 {p(one)} / {it['unit']}" + (f"，税率 {base.r(tax)}" if tax is not None else "，税率未知") + (f"，有效到 {base.day(until)}" if until else ""))
    return doc


def compare(db: Db, name: str, basis: str = "含税") -> dict:
    """每家供应商最近一次有效价，同一税务口径排序；另列历史最低、库存价和参考价。"""
    it = master.item(db, name, active=False)
    rows, seen = [], history(db, it["id"])
    for sup in dict.fromkeys(x["供应商"] for x in seen):
        mine = [x for x in seen if x["供应商"] == sup]
        live = next((x for x in mine if x["有效"]), None)
        low = min(mine, key=lambda x: x["price"])
        rows.append({"供应商": sup, "price": to_basis(live["price"], live["tax"], basis) if live else None, "日期": live["日期"] if live else "", "来源": live["来源"] if live else "报价已过期",
                     "税率": base.r(live["tax"]) if live else "", "历史最低": p(to_basis(low["price"], low["tax"], basis)), "最低日期": low["日期"]})
    rows.sort(key=lambda x: (x["price"] is None, x["price"] or 0))
    for x in rows:
        x["最近有效价"] = p(x.pop("price")) if x["日期"] else "无"
    known = [x for x in seen if to_basis(x["price"], x["tax"], basis) is not None]
    low = min(known, key=lambda x: to_basis(x["price"], x["tax"], basis), default=None)
    live = next((x for x in known if x["有效"]), None)
    avg, have, unknown = stock_price(db, it["id"])
    return {"物品": f"{it['code']} {title(it)}", "单位": it["unit"], "口径": basis, "最近有效价": p(to_basis(live["price"], live["tax"], basis)) if live else "未知", "最近日期": live["日期"] if live else "",
            "最近供应商": live["供应商"] if live else "", "历史最低": p(to_basis(low["price"], low["tax"], basis)) if low else "未知", "最低日期": low["日期"] if low else "", "最低供应商": low["供应商"] if low else "",
            "库存价": p(avg), "库存价口径": "含税实际成本（含分摊的附加费）", "在库数量": base.q(have), "价格未知数量": base.q(unknown), "参考价": p(it["ref_price"]),
            "供应商": [{k: x[k] for k in ("供应商", "最近有效价", "日期", "税率", "历史最低", "最低日期", "来源")} for x in rows]}


def cost_of(db: Db, it: sqlite3.Row, source: str) -> tuple[int | None, int | None, str]:
    """（含税单价，税率，依据）。"""
    if source == "库存价":
        return stock_price(db, it["id"])[0], None, "库存平均"
    if source == "参考价":
        return it["ref_price"], None, "参考价"
    seen = [x for x in history(db, it["id"]) if x["有效"]]
    if not seen:
        return it["ref_price"], None, "参考价"
    x = min(seen, key=lambda x: x["price"]) if source == "最低价" else seen[0]
    return x["price"], x["tax"], f"{x['供应商']} {x['日期']}"


def estimate_factor(text: str) -> int:
    """系数存万分之一。"""
    try:
        v = Decimal(text)
    except InvalidOperation:
        raise StockError(f"系数「{text}」不是数字") from None
    if not v.is_finite() or not 0 <= v <= 100 or v * 10000 != int(v * 10000):
        raise StockError(f"系数「{text}」要在 0 到 100 之间，最多 4 位小数")
    return int(v * 10000)


def estimate(db: Db, lines: list[dict], source: str = "最近价", factor: str = "", install: str = "不计") -> dict:
    """内部成本和报价测算：报价 = 成本 × 系数（默认 1.15）。逐行可另写单价和系数；安装费单独一行。结果含 doc 底价单的数据。"""
    common = estimate_factor(factor or db.setting("报价系数", "1.15"))
    rows, cost, sale, unknown, units = [], 0, 0, [], 0
    if not lines:
        raise StockError("要写测算内容：--line 物品=…,数量=…，或 --project 用项目的物料需求")
    for x in lines:
        it = master.item(db, x.get("物品", ""), active=False)
        qty, *_ = master.quantity(db, it, x.get("数量", ""))
        per, tax, why = (base.price(x["单价"]), None, "手工填写") if x.get("单价") else cost_of(db, it, source)
        tax = base.rate(x["税率"]) if x.get("税率") else tax
        k = estimate_factor(x["系数"]) if x.get("系数") else common
        units += qty
        if per is None:
            unknown.append(title(it))
        a, quoted = base.amount(qty, per), None if per is None else div(per * k, 10000 * base.PRICE) * base.PRICE  # 取整到元，和 doc 底价单一致
        b = base.amount(qty, quoted)
        cost, sale = cost + (a or 0), sale + (b or 0)
        rows.append({"编号": it["code"], "名称": it["name"], "规格型号": " ".join(v for v in (it["brand"], it["model"], it["spec"]) if v), "单位": it["unit"], "数量": base.q(qty),
                     "成本单价": p(per), "税率": base.r(tax), "成本": base.m(a), "系数": base.q(k // 10) if k % 10 == 0 else str(k / 10000), "报价单价": p(quoted), "报价": base.m(b), "依据": why})
    how, _, v = (install or "不计").partition("=")
    if how not in INSTALL or (how != "不计") != bool(v):
        raise StockError(f"安装费「{install}」不对，写成 不计、比例=15%、单位=50 或 固定=3000")
    fee = 0 if how == "不计" else div(sale * base.rate(v), 10000) if how == "比例" else base.amount(units, base.price(v)) if how == "单位" else base.money(v)
    if fee < 0:
        raise StockError("安装费不能是负数")

    def num(text):
        return "" if text == "未知" else float(text)

    doc = {"标题": "底价单", "分项": [{"名称": "设备、材料", "销项税率": 0.13, "明细": [
        [r["名称"], r["规格型号"], r["单位"], num(r["数量"]), num(r["成本单价"]), "" if r["税率"] == "未知" else float(r["税率"][:-1]) / 100, float(r["系数"]), "" if r["成本单价"] != "未知" else "进价未知"] for r in rows]}]}
    if fee:
        doc["分项"].append({"名称": "安装、调试", "销项税率": 0.09, "明细": [["安装调试", how, "项", 1, fee / 100, "", 1, "按测算的安装费，内部成本请另填"]]})
    return {"明细": rows, "材料成本": base.m(cost), "材料报价": base.m(sale), "安装费": base.m(fee), "安装费方式": install or "不计", "报价合计": base.m(sale + fee),
            "价格未知": unknown, "完整": not unknown, "底价单数据": doc}


def budget(db: Db, project: str) -> list[dict]:
    """预算和实际：预算 = 需求 × 预算单价；实际 = 计入项目的成本。"""
    pj = master.named(db, "project", project, active=False)
    ids = {x[0] for x in db.all("SELECT n.item_id FROM need n JOIN doc d ON d.id=n.doc_id WHERE n.project_id=? AND d.status='有效' UNION SELECT item_id FROM move WHERE project_id=?", pj["id"], pj["id"])}
    out = []
    for i in sorted(ids):
        it = db.get("item", i)
        needs = db.all("SELECT n.* FROM need n JOIN doc d ON d.id=n.doc_id WHERE n.project_id=? AND n.item_id=? AND d.status='有效'", pj["id"], i)
        plan = None if not needs or any(n["budget"] is None for n in needs) else sum(base.amount(n["qty"], n["budget"]) for n in needs)
        used, real, unknown = project_cost(db, pj["id"], i)
        if not needs and not used and not real and not unknown:
            continue
        out.append({"物品": f"{it['code']} {title(it)}", "需求": base.q(sum(n["qty"] for n in needs)), "预算": base.m(plan) if needs else "无预算", "实际领用": base.q(used), "实际成本": base.m(real),
                    "差额": base.m(real - plan) if plan is not None and not unknown else "未知", "价格未知": base.q(unknown)})
    return out


def project_cost(db: Db, project: int, item: int | None = None) -> tuple[int, int, int]:
    """（净领用数量，已知成本，其中价格未知的数量）。"""
    used, value, unknown = 0, 0, 0
    cond = "AND m.item_id=?" if item else ""
    for mv in db.all(f"""SELECT m.* FROM move m JOIN doc d ON d.id=m.doc_id WHERE m.project_id=? {cond} AND m.kind IN ('领用','消耗') AND m.qty<0 AND d.status='有效'""",
                     *([project, item] if item else [project])):
        took, v, back, back_value = ledger.effective(db, mv)
        used += took - back
        if v is None:
            unknown += took - back
        else:
            value += v - back_value
    return used, value, unknown
