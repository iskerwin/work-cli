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
INSTALL = {"不计": "不算安装费（默认）", "比例": "按材料报价的百分比（如 比例=15%）", "单位": "按每个单位多少元（如 单位=50/台，几种单位用分号隔开）", "固定": "整单一笔（如 固定=3000）"}
ROUNDING = {"分": "单价不取整，行合计四舍五入到分（默认）", "元": "报价单价先取整到元（与 doc 底价单一致，列出差额）"}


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
        avg, _, unknown = stock_price(db, it["id"])
        return (None, None, f"库存里 {base.q(unknown)} {it['unit']}价格未知") if unknown else (avg, None, "库存平均")  # 只按已知部分算的均价不能当全部的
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


def exact_price(v: int | None) -> str:
    """单价 × 系数的精确值（不取整），乘上数量就是行报价；至少两位小数。"""
    if v is None:
        return "未知"
    whole, _, rest = f"{Decimal(v) / (base.PRICE * 10000):f}".partition(".")
    return f"{whole}.{rest.rstrip('0').ljust(2, '0')}"


def doc_price(per: int, k: int) -> int:
    """doc 底价单的报价单价：=ROUND(进价×系数,0)，强制整元。"""
    return div(per * k, 10000 * base.PRICE) * base.PRICE


def install_fee(how: str, rows: list[tuple[str, int]], sale: int | None) -> tuple[int | None, str]:
    """安装费 → （金额，算法说明）。按单位算时只累加同一种单位：有几种单位就必须写明算哪种，如 单位=50/台;2/米。"""
    way, _, v = (how or "不计").partition("=")
    if way not in INSTALL or (way != "不计") != bool(v.strip()):
        raise StockError(f"安装费「{how}」不对，写成 不计、比例=15%、单位=50/台 或 固定=3000")
    if way == "不计":
        return 0, "不计"
    if way == "固定":
        fee = base.money(v, "安装费")
        if fee < 0:
            raise StockError("安装费不能是负数")
        return fee, "整单一笔"
    if way == "比例":
        return None if sale is None else div(sale * base.rate(v, "安装费比例"), 10000), f"材料报价 × {base.r(base.rate(v))}"
    sums: dict[str, int] = {}
    for unit, n in rows:
        sums[unit] = sums.get(unit, 0) + n
    total, why, seen = 0, [], set()
    for part in v.replace("；", ";").split(";"):
        money, slash, unit = (x.strip() for x in part.partition("/"))
        if not slash:
            if len(sums) > 1:
                raise StockError(f"明细有几种单位（{'、'.join(sums)}），不能加在一起算安装费；写明算哪种，如 单位={money or 50}/{next(iter(sums))}，几种用分号隔开")
            unit = next(iter(sums))
        if unit not in sums:
            raise StockError(f"明细里没有单位「{unit}」，有：{'、'.join(sums)}")
        if unit in seen:
            raise StockError(f"安装费的「{unit}」写了两次")
        per = base.price(money, "安装费")
        if per is None or per < 0:
            raise StockError(f"安装费「{part}」要写成 金额/单位，如 50/台")
        seen.add(unit)
        total += base.amount(sums[unit], per)
        why.append(f"{base.q(sums[unit])} {unit} × {p(per)}")
    if left := [u for u in sums if u not in seen]:
        why.append(f"{'、'.join(left)} 不计")
    return total, "；".join(why)


def estimate(db: Db, lines: list[dict], source: str = "最近价", factor: str = "", install: str = "不计", rounding: str = "分") -> dict:
    """内部成本和报价测算：报价 = 数量 × 成本 × 系数（默认 1.15），只在行合计四舍五入到分，单价不先取整。

    rounding=元 时单价先取整到元（和 doc 底价单的算法一致），并列出和精确值差多少。有未知成本时合计就是未知。"""
    common = estimate_factor(factor or db.setting("报价系数", "1.15"))
    if rounding not in ROUNDING:
        raise StockError(f"取整「{rounding}」不对，可用：{'、'.join(ROUNDING)}")
    if not lines:
        raise StockError("要写测算内容：--line 物品=…,数量=…，或 --project 用项目的物料需求")
    rows, detail, gaps = [], [], []
    cost = sale = exact = in_doc = 0
    unknown: list[str] = []

    def compare(what: str, ours: int, theirs: int, zero: bool) -> None:
        if ours != theirs or zero:
            gaps.append({"名称": what, "精确报价": base.m(ours), "整元报价": base.m(theirs), "差额": base.m(theirs - ours), "变成零": zero})

    for x in lines:
        it = master.item(db, x.get("物品", ""), active=False)
        qty, *_ = master.quantity(db, it, x.get("数量", ""))
        per, tax, why = (base.price(x["单价"]), None, "手工填写") if x.get("单价") else cost_of(db, it, source)
        if per is not None and per < 0:
            raise StockError(f"{title(it)} 的单价不能是负数")
        tax = base.rate(x["税率"]) if x.get("税率") else tax
        k = estimate_factor(x["系数"]) if x.get("系数") else common
        a = b = quoted = None
        if per is None:
            unknown.append(title(it))
        else:
            a, whole = base.amount(qty, per), doc_price(per, k)
            fine, rough = div(qty * per * k * base.MONEY, base.QTY * base.PRICE * 10000), base.amount(qty, whole)
            compare(title(it), fine, rough, whole == 0 and per * k > 0)
            quoted, b = (whole * 10000, rough) if rounding == "元" else (per * k, fine)
            cost, sale, exact, in_doc = cost + a, sale + b, exact + fine, in_doc + rough
        detail.append((it["unit"], qty))
        rows.append({"编号": it["code"], "名称": it["name"], "规格型号": " ".join(v for v in (it["brand"], it["model"], it["spec"]) if v), "单位": it["unit"], "数量": base.q(qty),
                     "成本单价": p(per), "税率": base.r(tax), "成本": base.m(a), "系数": str(Decimal(k) / 10000), "报价单价": exact_price(quoted), "报价": base.m(b), "依据": why})
    fee, how = install_fee(install, detail, None if unknown else sale)
    if fee is not None:
        whole = div(fee, base.MONEY) * base.MONEY
        if not (install or "").startswith("比例"):
            compare("安装调试", fee, whole, whole == 0 and fee > 0)
            exact, in_doc = exact + fee, in_doc + whole
        else:  # 比例安装费跟着材料报价走，精确值按精确的材料报价算
            fine = install_fee(install, detail, exact)[0]
            compare("安装调试", fine, whole, whole == 0 and fee > 0)
            exact, in_doc = exact + fine, in_doc + whole
        fee = whole if rounding == "元" else fee
    short = len(unknown)
    out = {"明细": rows, "取整": rounding, "材料成本": base.partial(cost, short), "材料报价": base.partial(sale, short), "安装费": base.m(fee), "安装费方式": install or "不计", "安装费算法": how,
           "报价合计": base.partial(sale + (fee or 0), short), "价格未知": unknown, "完整": not short}
    if rounding == "元":
        out |= {"精确合计": base.partial(exact, short), "取整差额": base.partial(in_doc - exact, short), "取整影响": gaps}
    return out | {"底价单差异": {"本次合计": base.partial(sale + (fee or 0), short), "底价单合计": base.partial(in_doc, short), "差额": base.partial(in_doc - sale - (fee or 0), short), "明细": gaps},
                  "底价单数据": doc_values(rows, fee, how)}


def doc_values(rows: list[dict], fee: int | None, how: str) -> dict:
    num = lambda text: "" if text == "未知" else float(text)
    out = {"标题": "底价单", "分项": [{"名称": "设备、材料", "销项税率": 0.13, "明细": [
        [r["名称"], r["规格型号"], r["单位"], num(r["数量"]), num(r["成本单价"]), "" if r["税率"] == "未知" else float(r["税率"][:-1]) / 100, float(r["系数"]), "进项税率未知，不含税成本和毛利待核" if r["税率"] == "未知" else ""] for r in rows]}]}
    if fee:
        out["分项"].append({"名称": "安装、调试", "销项税率": 0.09, "明细": [["安装调试", how, "项", 1, fee / 100, "", 1, "按测算的安装费，内部成本请另填"]]})
    return out


def check_doc(got: dict) -> None:
    """导出给 doc 前核对：底价单会把单价强制取整到元，和这次测算不一样就不导出，不让它悄悄报错价。"""
    if not got["完整"]:
        raise StockError(f"{'、'.join(got['价格未知'])} 没有价格，合计不完整，没有导出底价单数据；先补价格，或在 --line 里写 单价=")
    gaps = got["底价单差异"]["明细"]
    each = "；".join(f"{x['名称']} {x['精确报价']} → {x['整元报价']}" for x in gaps[:8]) + (f"；等 {len(gaps)} 项" if len(gaps) > 8 else "")
    if any(x["变成零"] for x in gaps):
        raise StockError(f"没有导出：doc 底价单把报价单价取整到元，这些会变成 0：{'、'.join(x['名称'] for x in gaps if x['变成零'])}（{each}）；"
                         "低价物料请换成更大的单位（如 箱、百个）测算，或不用底价单模板")
    if gaps and got["取整"] != "元":
        raise StockError(f"没有导出：doc 底价单把报价单价取整到元，合计会从 {got['底价单差异']['本次合计']} 变成 {got['底价单差异']['底价单合计']}（{each}）；"
                         "接受整元单价时加 --rounding 元，测算和底价单就一致")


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
        out.append({"物品": f"{it['code']} {title(it)}", "需求": base.q(sum(n["qty"] for n in needs)), "预算": base.m(plan) if needs else "无预算", "实际领用": base.q(used), "实际成本": base.partial(real, unknown),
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
