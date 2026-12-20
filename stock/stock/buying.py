"""采购：计划、下单、收货、质检、退换，以及项目需求 → 预留 → 缺口 → 按供应商出计划。"""
from __future__ import annotations

import sqlite3

from . import base, ledger, master
from .base import StockError, amount, div, m, q
from .db import Db
from .master import fmt, title

KIND = {"正式": "先下单，再分批收货、付款", "快速": "下单、收货（可加付款）一次完成", "历史": "补录以前的采购，只进价格历史，不动库存"}
FEE = {"金额": "按各行金额比例分摊（默认）", "数量": "按各行数量比例分摊", "指定": "按写明的各行金额分摊（如 1=150;2=50）", "单独": "不进物品成本，单独列为费用"}
RETURN = {"退款": "减少应付，已付的转为待退", "换货": "应付不变，等供应商补货后再收"}
LINE = {"物品": "物品编号、条码或名称", "数量": "数量和单位（如 5箱、380米）", "单价": "含税单价（按数量所用单位；空为未知）", "不含税单价": "不含税单价（要写税率）",
        "税率": "税率（如 13%）", "项目": "按项目分配（如 甲项目:3箱;乙项目:2箱）"}
SORT = """SELECT l.*, i.name, i.brand, i.model, i.spec, i.unit, i.code icode, i.tracking, i.costing, i.warranty FROM po_line l JOIN item i ON i.id=l.item_id"""


def po(db: Db, no: str) -> sqlite3.Row:
    doc = db.find_doc(no, ("采购",))
    return db.one("""SELECT p.*, d.no, d.date, d.note, s.name supplier, s.terms, s.days, b.name buyer, y.name payer, o.name owner FROM po p JOIN doc d ON d.id=p.id
        JOIN supplier s ON s.id=p.supplier_id JOIN company b ON b.id=p.buyer_id JOIN company y ON y.id=p.payer_id JOIN company o ON o.id=p.owner_id WHERE p.id=?""", doc["id"])


def line_state(db: Db, line: sqlite3.Row) -> dict:
    """一行的净收货：退货冲减；换货的可以再收，退款的不再收。"""
    got = db.val("SELECT ifnull(sum(b.qty),0) FROM batch b JOIN doc d ON d.id=b.doc_id WHERE b.line_id=? AND d.status='有效'", line["id"])
    back = {x["mode"]: x for x in db.all("""SELECT r.mode, sum(r.qty) qty, sum(r.credit) credit FROM po_return r JOIN doc d ON d.id=r.doc_id
        WHERE r.line_id=? AND d.status='有效' GROUP BY r.mode""", line["id"])}
    n = {k: back[k]["qty"] if k in back else 0 for k in (*RETURN, "少收")}
    net, cut = got - n["退款"] - n["换货"], n["退款"] + n["少收"]
    return {"收": got, "净收": net, "减少": cut, "退款额": sum(x["credit"] for x in back.values()), "待收": line["qty"] - cut - net}


def state(db: Db, po_id: int) -> dict:
    """采购单的三种状态分开算：交付、付款、发票。价格有未知的，应付就是未知。"""
    lines = db.all("SELECT * FROM po_line WHERE po_id=? ORDER BY n", po_id)
    each = [line_state(db, x) for x in lines]
    head = db.one("SELECT p.kind, p.state, p.need_invoice FROM po p WHERE p.id=?", po_id)
    fees = db.val("SELECT ifnull(sum(amount),0) FROM po_fee WHERE po_id=?", po_id)
    credit = db.val("SELECT ifnull(sum(r.credit),0) FROM po_return r JOIN doc d ON d.id=r.doc_id JOIN po_line l ON l.id=r.line_id WHERE l.po_id=? AND d.status='有效'", po_id)
    total = None if any(x["amount"] is None for x in lines) else sum(x["amount"] for x in lines) + fees - credit
    paid = db.val("SELECT ifnull(sum(a.amount),0) FROM pay_alloc a JOIN doc d ON d.id=a.doc_id WHERE a.po_id=? AND d.status='有效'", po_id)
    billed = db.val("SELECT ifnull(sum(a.amount),0) FROM inv_alloc a JOIN doc d ON d.id=a.doc_id WHERE a.po_id=? AND d.status='有效'", po_id)
    net, due = sum(x["净收"] for x in each), sum(x["待收"] for x in each)
    sent = "历史" if head["kind"] == "历史" else "计划" if head["state"] == "计划" else "已收齐" if not due and net else "已退清" if not due else "部分收货" if net else "未收货"

    def how(done: int, words: tuple[str, str, str, str]) -> str:
        if total is None:
            return words[1] if done else words[0]
        return words[3] if done > total else words[2] if done == total else words[1] if done else words[0]

    return {"应付": total, "已付": paid, "未付": None if total is None else total - paid, "已开票": billed, "未开票": None if total is None else total - billed,
            "交付": sent, "付款": how(paid, ("未付", "部分付款", "已付清", "多付待退")),
            "发票": "不需要" if not head["need_invoice"] and not billed else how(billed, ("未开", "部分开票", "已开齐", "多开待红冲")), "费用": fees, "退货": credit}


def _price(db: Db, it: sqlite3.Row, x: dict, factor: int | None) -> tuple[int | None, int | None, int]:
    """含税单价、税率、这个单价是每多少基本单位的。没写单价的单位时，和数量用的单位相同。"""
    tax = base.rate(x.get("税率"))
    if not base.blank(x.get("不含税单价")):
        if not base.blank(x.get("单价")):
            raise StockError("单价和不含税单价只写一个")
        if tax is None:
            raise StockError("写不含税单价时要写税率")
        got = div(base.price(x["不含税单价"]) * (10000 + tax), 10000)
    else:
        got = base.price((x.get("单价") or "").split("/")[0])
        unit = (x.get("单价") or "").partition("/")[2].strip()
        if unit and unit == it["unit"]:
            return got, tax, base.QTY
        if unit:
            factor = db.val("SELECT factor FROM pack WHERE item_id=? AND name=?", it["id"], unit)
            if not factor:
                raise StockError(f"{title(it)} 没有单位「{unit}」")
    return got, tax, factor or base.QTY


def _money(qty: int, per: int | None, unit: int) -> tuple[int | None, int | None]:
    """（按基本单位的单价，金额）；金额直接从原单价算，不经过四舍五入后的单价。"""
    return (None, None) if per is None else (div(per * base.QTY, unit), div(qty * per * base.MONEY, unit * base.PRICE))


def create(db: Db, supplier: str, lines: list[dict], kind: str = "正式", buyer: str = "", payer: str = "", owner: str = "", plan: bool = False, fees: list[str] | None = None,
           dues: list[str] | None = None, due: str | None = None, expect: str | None = None, invoice: bool = True, date: str | None = None, note: str = "",
           source: str | None = None) -> int:
    """开采购单。每行可按项目分配；附加费默认按金额分摊进成本；分期写明每期金额和日期。"""
    sup = master.named(db, "supplier", supplier)
    buy = master.company(db, buyer, "采购公司", own=True)
    pay = master.company(db, payer or buy["name"], "付款公司", own=True)
    own = master.company(db, owner or buy["name"], "所有者")
    if kind not in KIND:
        raise StockError(f"采购方式「{kind}」不对，可用：{'、'.join(KIND)}")
    if not lines:
        raise StockError("采购单至少要一行，用 --line 物品=…,数量=…,单价=…")
    doc = db.doc("采购", date, note, source, f"{sup['name']}{'（计划）' if plan else ''}")
    when = db.get("doc", doc)["date"]
    due = base.day(due, "应付日") or _due(sup, when)
    db.insert("po", doc, id=doc, kind=kind, supplier_id=sup["id"], buyer_id=buy["id"], payer_id=pay["id"], owner_id=own["id"], state="计划" if plan else "已下单",
              due=due, expect=base.day(expect, "预计到货"), need_invoice=int(invoice))
    made = []
    for n, x in enumerate(lines, 1):
        it = master.item(db, x.get("物品", ""))
        qty, pack, factor = master.quantity(db, it, x.get("数量", ""))
        per, tax, unit = _price(db, it, x, factor)
        one, value = _money(qty, per, unit)
        pk = db.insert("po_line", doc, po_id=doc, n=n, item_id=it["id"], qty=qty, price=one, tax=tax, amount=value)
        made.append((pk, qty, value))
        _splits(db, pk, it, qty, x.get("项目", ""))
        db.say(f"{n}. {title(it)} {fmt(db, it, qty)}{f'（{q(qty * base.QTY // factor)} {pack}）' if factor else ''}  含税单价 {base.p(one)}  金额 {m(value)}"
               + (f"  → {x['项目']}" if x.get("项目") else ""))
        _price_check(db, it, one, tax)
    _fees(db, doc, made, fees or [])
    total = state(db, doc)["应付"]
    if dues:
        if total is None:
            raise StockError("有未知单价时不能定分期")
        got = [_parse_due(t, total) for t in dues]
        if sum(x[1] for x in got) != total:
            raise StockError(f"分期合计 {m(sum(x[1] for x in got))}，和应付 {m(total)} 不一致")
        for name, money, d in got:
            db.insert("po_due", po_id=doc, name=name, amount=money, due=d)
            db.say(f"分期 {name} {m(money)}，{d}")
    db.say(f"{sup['name']}  应付 {m(total)}  采购 {buy['name']}，付款 {pay['name']}，所有者 {own['name']}" + (f"，应付日 {due}" if due else ""))
    return doc


def _due(sup: sqlite3.Row, when: str) -> str | None:
    from datetime import date, timedelta

    d = date.fromisoformat(when)
    if sup["terms"] == "账期":
        return (d + timedelta(days=sup["days"])).isoformat()
    if sup["terms"] == "月结":
        first = date(d.year + d.month // 12, d.month % 12 + 1, 1)
        return (first + timedelta(days=max(sup["days"] - 1, 0))).isoformat()
    return when


def _parse_due(text: str, total: int) -> tuple[str, int, str]:
    head, at, d = text.partition("@")
    name, eq, money = head.partition("=")
    if not at or not eq or not name.strip():
        raise StockError(f"分期「{text}」要写成 名称=金额@日期（如 定金=30%@2026-12-20、尾款=余款@2027-01-20）")
    money = money.strip()
    if money.endswith("%"):
        got = div(total * (base.rate(money) if money != "100%" else 10000), 10000)
    else:
        got = base.money(money)
    return name.strip(), got, base.day(d)


def _splits(db: Db, line: int, it: sqlite3.Row, qty: int, text: str) -> None:
    if not text:
        return
    parts = [x for x in text.replace("；", ";").replace("：", ":").split(";") if x.strip()]
    used = 0
    for x in parts:
        name, sep, n = x.rpartition(":")
        if not sep:
            name, got = x, qty if len(parts) == 1 else 0
        else:
            got = master.quantity(db, it, n)[0]
        if not got:
            raise StockError(f"分配「{x}」要写数量（如 {x}:3）")
        db.insert("po_split", line_id=line, project_id=master.named(db, "project", name)["id"], qty=got)
        used += got
    if used > qty:
        raise StockError(f"分给项目的 {q(used)} 超过这一行的 {q(qty)} {it['unit']}")


def _fees(db: Db, po_id: int, made: list[tuple], fees: list[str]) -> None:
    """名称=金额[:方式[:各行金额或项目]]"""
    for t in fees:
        head, _, rest = t.replace("：", ":").partition(":")
        name, eq, money = head.partition("=")
        mode, _, extra = rest.partition(":")
        mode, money = mode or "金额", base.money(money) if eq else None
        if not money or money < 0 or mode not in FEE:
            raise StockError(f"附加费「{t}」要写成 名称=金额:方式（方式：{'、'.join(FEE)}）")
        project = None
        if mode == "单独":
            project = master.named(db, "project", extra)["id"] if extra else None
        elif mode == "指定":
            want = {}
            for x in extra.replace("；", ";").split(";"):
                k, _, v = x.partition("=")
                if not k.strip().isdigit() or not 1 <= int(k) <= len(made) or base.money(v) is None or base.money(v) < 0:
                    raise StockError(f"指定分摊「{x}」要写成 行号=金额")
                want[int(k)] = base.money(v)
            if sum(want.values()) != money:
                raise StockError(f"指定分摊合计 {m(sum(want.values()))}，和 {name} {m(money)} 不一致")
            shares = [want.get(i, 0) for i in range(1, len(made) + 1)]
        elif mode == "数量":
            if len({db.get("item", db.get("po_line", pk)["item_id"])["unit"] for pk, *_ in made}) > 1:
                raise StockError("各行单位不同，不能按数量分摊；改用 金额 或 指定")
            shares = base.split(money, [x[1] for x in made])
        else:
            if any(x[2] is None for x in made):
                raise StockError("有未知单价时不能按金额分摊；改用 数量、指定 或 单独")
            shares = base.split(money, [x[2] for x in made])
        db.insert("po_fee", po_id=po_id, name=name.strip(), amount=money, mode=mode, project_id=project)
        if mode != "单独":
            for (pk, *_), v in zip(made, shares):
                db.con.execute("UPDATE po_line SET fee=fee+? WHERE id=?", (v, pk))
        db.say(f"{name.strip()} {m(money)}，" + ("单独列为费用" if mode == "单独" else f"按{mode}分摊：{'、'.join(m(v) for v in shares)}"))


def _price_check(db: Db, it: sqlite3.Row, one: int | None, tax: int | None) -> None:
    """比最近一次含税进价高出太多时提醒。"""
    last = db.one("""SELECT l.price, d.date FROM po_line l JOIN doc d ON d.id=l.po_id JOIN po p ON p.id=l.po_id WHERE l.item_id=? AND l.price>0 AND d.status='有效' AND p.state<>'计划'
        AND d.id<>(SELECT max(id) FROM doc) ORDER BY d.date DESC, d.id DESC LIMIT 1""", it["id"])
    limit = int(db.setting("涨价提醒", "20"))
    if one is not None and last and abs(one - last["price"]) * 100 > last["price"] * limit:
        db.warn(f"{title(it)} 单价 {base.p(one)}，上次 {base.p(last['price'])}（{last['date']}），相差超过 {limit}%，请核对")


def order(db: Db, no: str, version: int | None = None) -> int:
    """计划确认下单。"""
    x = po(db, no)
    if x["state"] != "计划":
        raise StockError(f"{x['no']} 已经{x['state']}")
    _same(x, version)
    doc = db.doc("资料", summary=f"下单 {x['no']}")
    db.depend(doc, x["id"])
    db.update(doc, "po", x["id"], state="已下单")
    db.say(f"{x['no']} 已下单：{x['supplier']}")
    return doc


def close(db: Db, no: str, reason: str, version: int | None = None) -> int:
    """不再收货：剩下没到的不等了。已付多于已收的，用退款或核销处理。"""
    x = po(db, no)
    _same(x, version)
    if x["state"] == "已关闭":
        raise StockError(f"{x['no']} 已经关闭")
    if not reason:
        raise StockError("关闭要写原因：--note 原因")
    doc = db.doc("资料", note=reason, summary=f"关闭 {x['no']}：{reason}")
    db.depend(doc, x["id"])
    db.update(doc, "po", x["id"], state="已关闭")
    for l in db.all(SORT + " WHERE l.po_id=?", x["id"]):
        left = line_state(db, l)["待收"]
        if left and l["amount"] is not None and l["amount"] + l["fee"]:
            db.warn(f"{title(l)} 还有 {fmt(db, l, left)} 没收；应付仍是整单金额，供应商少收的钱用 stock purchase return --short 登记")
    db.say(f"{x['no']} 已关闭，不再收货")
    return doc


def _same(x: sqlite3.Row, version: int | None) -> None:
    if version is not None and version != x["version"]:
        raise base.Conflict(f"{x['no']} 已被改过（版本 {version} → {x['version']}），请重新查看")


def reprice(db: Db, no: str, n: int, price: str, tax: str | None = None, date: str | None = None, note: str = "") -> int:
    """补价或改价：未知、暂估的单价定下来后，已收的批次和已领用的成本跟着补差。"""
    x = po(db, no)
    l = db.one(SORT + " WHERE l.po_id=? AND l.n=?", x["id"], n)
    if not l:
        raise StockError(f"{x['no']} 没有第 {n} 行")
    if db.val("SELECT 1 FROM po_due WHERE po_id=?", x["id"]):
        raise StockError(f"{x['no']} 定了分期，改价会和分期对不上；先冲销这张单重开")
    if db.val("SELECT 1 FROM po_return r JOIN doc d ON d.id=r.doc_id WHERE r.line_id=? AND d.status='有效'", l["id"]):
        raise StockError("这一行有退货，不能改价；差额用退款或新单处理")
    per, _, unit = _price(db, db.get("item", l["item_id"]), {"单价": price, "税率": tax or ""}, None)
    if per is None:
        raise StockError("要写新的单价")
    one, value = _money(l["qty"], per, unit)
    doc = db.doc("改价", date, note, summary=f"{x['no']} 第 {n} 行改价")
    db.depend(doc, x["id"])
    db.update(doc, "po_line", l["id"], price=one, amount=value, **({"tax": base.rate(tax)} if tax else {}))
    db.say(f"{title(l)} 金额 {m(l['amount'])} → {m(value)}")
    total, done = value + l["fee"], 0
    for b in db.all("SELECT b.* FROM batch b JOIN doc d ON d.id=b.doc_id WHERE b.line_id=? AND d.status='有效' ORDER BY b.id", l["id"]):
        upto = done + b["qty"]
        v = div(total * upto, l["qty"]) - div(total * done, l["qty"])
        if v != b["value"] or b["estimated"]:
            ledger.reprice(db, doc, b, v)
            db.depend(doc, b["doc_id"])
        done = upto
    s = state(db, x["id"])
    if s["已付"] > s["应付"] or s["已开票"] > s["应付"]:
        db.warn(f"改价后应付 {m(s['应付'])}，已付 {m(s['已付'])}、已开票 {m(s['已开票'])}，请核对")
    return doc


def settle_batch(db: Db, code: str, value: str, estimated: bool = False, note: str = "") -> int:
    """期初、盘盈等没有采购单的批次补价。"""
    b = db.one("SELECT b.*, d.status dstatus FROM batch b JOIN doc d ON d.id=b.doc_id WHERE b.code=?", code.upper())
    if not b or b["dstatus"] != "有效":
        raise StockError(f"没有批次 {code}")
    if b["line_id"]:
        raise StockError(f"{b['code']} 来自采购单，请改采购单的单价：stock purchase price <采购单> --row 行号 --price 单价")
    if b["source"] == "客户提供":
        raise StockError("客户提供的物品不计采购支出，不能改价")
    doc = db.doc("改价", note=note, summary=f"批次 {b['code']} 补价")
    db.depend(doc, b["doc_id"])
    ledger.reprice(db, doc, b, amount(b["qty"], base.price(value)), estimated)
    return doc


# ── 收货和退货 ──

RECEIVE = {"行": "采购单的行号（默认第 1 行，单行时可省略）", "数量": "实收数量（默认全部待收；可按箱，如 5箱）", "损坏": "其中损坏的数量", "待检": "其中待检的数量",
           "批号": "供应商批号", "换算": "这一批每包装的实际数量（如 箱=300）", "序列号": "序列号，分号隔开", "分段": "各段长度，分号隔开（如 305;200）"}


def receive(db: Db, no: str, lines: list[dict], location: str = "", project: str = "", keeper: str = "", date: str | None = None, note: str = "", source: str | None = None) -> int:
    """分批收货：每次每行一个批次。写 project 就是厂家直发现场并直接计入项目。"""
    x = po(db, no)
    if x["kind"] == "历史":
        raise StockError(f"{x['no']} 是历史补录，不收货")
    if x["state"] != "已下单":
        raise StockError(f"{x['no']} 是{x['state']}，不能收货" + ("；先 stock purchase order " + x["no"] if x["state"] == "计划" else ""))
    pj = master.named(db, "project", project) if project else None
    if location or not pj:
        loc = master.location(db, location)
    else:
        pk = db.val("SELECT id FROM location WHERE name='厂家直发'") or db.insert("location", name="厂家直发", kind="现场")
        loc = db.get("location", pk)
    if loc["kind"] == "现场" and not pj:
        raise StockError("收到现场要写 --project")
    every = db.all(SORT + " WHERE l.po_id=? ORDER BY l.n", x["id"])
    if not lines:
        lines = [{"行": str(l["n"])} for l in every if line_state(db, l)["待收"] > 0]
        if not lines:
            raise StockError(f"{x['no']} 已收齐")
    doc = db.doc("直发" if pj else "入库", date, note, source, f"收货 ← {x['no']} {x['supplier']}")
    db.depend(doc, x["id"])
    when = db.get("doc", doc)["date"]
    for a in lines:
        n = a.get("行") or ("1" if len(every) == 1 else "")
        l = next((l for l in every if str(l["n"]) == n), None)
        if not l:
            raise StockError(f"要写收的是第几行（行=1 到 {len(every)}）")
        st = line_state(db, l)
        name, _, factor = (a.get("换算") or "").partition("=")
        own = {"pack": name.strip(), "factor": base.number(factor, "换算")} if name else None
        it = db.get("item", l["item_id"])
        serials = [s for s in (a.get("序列号") or "").replace("；", ";").split(";") if s]
        if a.get("数量"):
            qty, pack, fac = master.quantity(db, it, a["数量"], own)
            if not fac and not a.get("分段"):
                pack, fac = master.natural_pack(db, it, qty)
        elif serials:
            qty, pack, fac = len(serials) * base.QTY, "", None
        else:
            only = db.all("SELECT * FROM pack WHERE item_id=?", it["id"])
            qty, pack, fac = st["待收"], *((only[0]["name"], only[0]["factor"]) if len(only) == 1 else ("", None))
        if own:
            pack, fac = own["pack"], own["factor"]
        if qty > st["待收"]:
            raise StockError(f"{title(it)} 待收 {fmt(db, it, st['待收'])}，这次收 {fmt(db, it, qty)} 超出；多送的另开采购单或退回")
        value = None
        if l["amount"] is not None:
            # 按累计数量算这一批的金额，最后一批带走尾差；退款退掉的部分不再计入
            total, size = l["amount"] + l["fee"], l["qty"]
            gone = db.val("""SELECT ifnull(sum(CASE WHEN r.mode='换货' THEN r.qty ELSE 0 END),0) FROM po_return r JOIN doc d ON d.id=r.doc_id WHERE r.line_id=? AND d.status='有效'""", l["id"])
            done = st["收"] - gone
            value = div(total * (done + qty), size) - div(total * done, size)
        batch = ledger.new_batch(db, doc, it, qty, value, "采购", when, l["id"], x["supplier_id"], a.get("批号", ""), pack=pack, factor=fac)
        bad, wait = (master.quantity(db, it, a[k], own)[0] if a.get(k) and a[k] != "0" else 0 for k in ("损坏", "待检"))
        good = qty - bad - wait
        if good < 0:
            raise StockError("损坏和待检的数量超过实收")
        if pj and (bad or wait):
            raise StockError("直发现场时损坏的请先不收，或收到后用退货处理")
        segs = [base.number(s) for s in (a.get("分段") or "").replace("；", ";").split(";") if s]
        if segs and (bad or wait):
            raise StockError("写了分段时，损坏和待检请收货后用 stock inventory inspect 标记")
        common, parts, at = {"owner": x["owner_id"], "location": loc["id"], "keeper": keeper or loc["keeper"], "project": pj["id"] if pj else None}, [], 0
        for size_, cond in ((good, "良品"), (bad, "损坏"), (wait, "待检")):
            if size_:
                mine = serials[at:at + size_ // base.QTY]
                at += size_ // base.QTY
                parts.append({"qty": size_, "cond": cond, "serials": mine, "segments": segs} | common)
        rows = ledger.fill(db, doc, "入库", batch, parts)
        if pj:
            for pk in rows:
                s = ledger.row(db, pk)
                v = ledger.worth(db, s) if s["costing"] != "加权" else None if batch["value"] is None else base.split(batch["value"], [ledger.row(db, r)["qty"] for r in rows])[rows.index(pk)]
                ledger.post(db, doc, "领用", pk, -s["qty"], None if v is None else -v, project=pj["id"], user=x["buyer_id"], person="厂家直发")
        db.say(f"收 {title(it)} {fmt(db, it, qty)}{f'（{pack} 按 {q(fac)} {it['unit']} 算）' if fac else ''} 到 {loc['name']}  批次 {batch['code']}  成本 {m(value)}"
               + (f"  损坏 {q(bad)}" if bad else "") + (f"  待检 {q(wait)}" if wait else "") + (f"  直接计入 {pj['name']}" if pj else ""))
    ledger.guard(db)
    s = state(db, x["id"])
    db.say(f"{x['no']} {s['交付']}")
    return doc


def send_back(db: Db, no: str, lines: list[dict], mode: str = "退款", date: str | None = None, note: str = "", credit: str | None = None, short: bool = False) -> int:
    """退给供应商。退款减少应付；换货等补发后再收一次。short 是没收到的部分不要了，只减应付。"""
    if mode not in RETURN:
        raise StockError(f"退货方式「{mode}」不对，可用：{'、'.join(RETURN)}")
    x = po(db, no)
    every = db.all(SORT + " WHERE l.po_id=? ORDER BY l.n", x["id"])
    if not lines:
        raise StockError("要写退什么：--line 行=1,数量=…")
    if credit is not None and len(lines) != 1:
        raise StockError("写退款金额时一次只退一行")
    doc = db.doc("采购退货", date, note, summary=f"{'少收' if short else mode} → {x['no']} {x['supplier']}")
    db.depend(doc, x["id"])
    for a in lines:
        n = a.get("行") or ("1" if len(every) == 1 else "")
        l = next((l for l in every if str(l["n"]) == n), None)
        if not l:
            raise StockError(f"要写退的是第几行（行=1 到 {len(every)}）")
        it, st = db.get("item", l["item_id"]), line_state(db, l)
        serials = [s for s in (a.get("序列号") or "").replace("；", ";").split(";") if s]
        qty = master.quantity(db, it, a.get("数量") or str(len(serials) or ""))[0]
        left = l["qty"] - st["减少"]
        money = 0
        if mode == "退款" or short:
            if l["amount"] is None and credit is None:
                raise StockError(f"{title(it)} 的单价未知，请用 --amount 写退款金额")
            rest = (l["amount"] or 0) - st["退款额"]
            money = base.money(credit) if credit is not None else div(rest * qty, left) if left else 0
            if money < 0 or (l["amount"] is not None and money > rest):
                raise StockError(f"退款 {m(money)} 超过这一行还剩的 {m(rest)}")
        if short:
            if qty > st["待收"]:
                raise StockError(f"{title(it)} 待收只有 {fmt(db, it, st['待收'])}")
            b = db.one("SELECT b.* FROM batch b JOIN doc d ON d.id=b.doc_id WHERE b.line_id=? AND d.status='有效' LIMIT 1", l["id"])
            db.insert("po_return", doc_id=doc, line_id=l["id"], batch_id=b["id"] if b else None, qty=qty, mode="少收", credit=money)
            db.say(f"{title(it)} 少收 {fmt(db, it, qty)}，应付减 {m(money)}")
            continue
        rows = db.all(ledger.row_sql("b.line_id=? AND s.qty>0 AND l.kind NOT IN ('在途','借出') AND s.owner_id=?") + " ORDER BY (s.cond='良品'), s.id", l["id"], x["owner_id"])
        if a.get("批次"):
            rows = [s for s in rows if s["batch"] == a["批次"].upper()]
        for s, k in ledger.choose(db, it, rows, qty, serials, multi=True):
            v = ledger.worth(db, s, k) if s["costing"] != "加权" else batch_share(db, s, k)
            ledger.post(db, doc, "采购退货", s["id"], -k, None if v is None else -v)
            db.insert("po_return", doc_id=doc, line_id=l["id"], batch_id=s["batch_id"], qty=k, mode=mode, credit=0)
            db.say(f"退 {title(it)} {fmt(db, it, k)} 给 {x['supplier']}  {s['cond']}  批次 {s['batch']}  成本 {m(v)}")
        if money:
            pk = db.val("SELECT max(id) FROM po_return WHERE doc_id=?", doc)
            db.con.execute("UPDATE po_return SET credit=? WHERE id=?", (money, pk))
    ledger.guard(db)
    s = state(db, x["id"])
    db.say(f"{mode if not short else '少收'}后应付 {m(s['应付'])}，已付 {m(s['已付'])}" + (f"，供应商应退 {m(s['已付'] - s['应付'])}" if s["应付"] is not None and s["已付"] > s["应付"] else ""))
    return doc


def batch_share(db: Db, s: sqlite3.Row, qty: int) -> int | None:
    """加权物品退回供应商：按这一批的进价退出成本池；池里不够时按池内余额。"""
    b, pool = db.get("batch", s["batch_id"]), db.one("SELECT * FROM pool WHERE item_id=? AND owner_id=?", s["item_id"], s["owner_id"])
    if b["value"] is None:
        return None
    return pool["value"] if pool["qty"] == qty else min(div(b["value"] * qty, b["qty"]), pool["value"])


# ── 需求和计划 ──

def need(db: Db, project: str, lines: list[dict], note: str = "", source: str | None = None) -> int:
    pj = master.named(db, "project", project)
    if not lines:
        raise StockError("要写需求：--line 物品=…,数量=…")
    doc = db.doc("需求", note=note, source=source, summary=f"{pj['name']} 的物料需求 {len(lines)} 项")
    for x in lines:
        it = master.item(db, x.get("物品", ""))
        qty, _, factor = master.quantity(db, it, x.get("数量", ""))
        budget = base.price(x.get("预算单价"))
        db.insert("need", doc_id=doc, project_id=pj["id"], item_id=it["id"], qty=qty, due=base.day(x.get("需要日期")),
                  budget=div(budget * base.QTY, factor) if factor and budget is not None else budget)
        db.say(f"{pj['name']} 需要 {title(it)} {fmt(db, it, qty)}" + (f"，{base.day(x['需要日期'])} 前" if x.get("需要日期") else "") + (f"，预算单价 {base.p(budget)}" if budget is not None else ""))
    return doc


def gaps(db: Db, project: int) -> list[dict]:
    """每种物品：需求 − 已领用 − 项目专用 − 已预留 − 已下单在途的 = 缺口；可用是公共库存里没被预留的。"""
    out = []
    for x in db.all("""SELECT n.item_id, sum(n.qty) qty, min(n.due) due FROM need n JOIN doc d ON d.id=n.doc_id WHERE n.project_id=? AND d.status='有效' GROUP BY 1 ORDER BY 1""", project):
        it = db.get("item", x["item_id"])
        used = -(db.val("SELECT sum(qty) FROM move WHERE project_id=? AND item_id=? AND kind IN ('领用','消耗','退库')", project, it["id"]) or 0)
        own = db.val("SELECT ifnull(sum(qty),0) FROM stock WHERE project_id=? AND item_id=? AND cond<>'损坏'", project, it["id"])
        held = db.val(f"SELECT ifnull(sum(remain),0) FROM ({ledger.RESV} WHERE r.project_id=? AND r.item_id=?)", project, it["id"])
        coming = 0
        for s in db.all("""SELECT l.*, t.qty part FROM po_split t JOIN po_line l ON l.id=t.line_id JOIN po p ON p.id=l.po_id JOIN doc d ON d.id=p.id
                WHERE t.project_id=? AND l.item_id=? AND d.status='有效' AND p.state IN ('计划','已下单') AND p.kind<>'历史'""", project, it["id"]):
            coming += min(s["part"], div(line_state(db, s)["待收"] * s["part"], s["qty"]) if s["qty"] else 0)
        short = max(0, x["qty"] - used - own - held - coming)
        companies = db.all("SELECT DISTINCT s.owner_id id, c.name FROM stock s JOIN company c ON c.id=s.owner_id WHERE s.item_id=? AND s.qty>0 AND c.kind='本公司'", it["id"])
        can = {c["id"]: (c["name"], max(0, ledger.free(db, it["id"], c["id"]))) for c in companies}
        out.append({"item": it, "需求": x["qty"], "已领用": used, "专用": own, "已预留": held, "在途采购": coming, "缺口": short, "可用": can, "due": x["due"]})
    return out


def plan(db: Db, project: str, do_reserve: bool = True, until: str | None = None, buyer: str = "", owner: str = "") -> list[int]:
    """先从可用库存预留，剩下的按供应商各开一张计划。没有供应商的列出来，不猜。"""
    pj = master.named(db, "project", project)
    rows = gaps(db, pj["id"])
    if not rows:
        raise StockError(f"{pj['name']} 还没有物料需求，先 stock purchase need --project {pj['name']}")
    prefer, docs, buy = master.company(db, owner or buyer, "采购公司")["id"] if owner or buyer else pj["company_id"], [], {}
    resv = {}
    for r in rows:
        left = r["缺口"]
        db.say(f"{title(r['item'])}：需求 {q(r['需求'])}，已领用 {q(r['已领用'])}，专用 {q(r['专用'])}，已预留 {q(r['已预留'])}，在途 {q(r['在途采购'])}，缺口 {fmt(db, r['item'], left)}")
        if do_reserve:
            for cid, (name, can) in sorted(r["可用"].items(), key=lambda kv: kv[0] != prefer):
                got = min(left, can)
                if got and (prefer is None or cid == prefer or len(r["可用"]) == 1):
                    resv.setdefault(name, []).append({"物品": r["item"]["code"], "数量": q(got)})
                    left -= got
        if left:
            best = best_supplier(db, r["item"])
            buy.setdefault(best[0] if best else "", []).append((r, left, best))
    for name, lines in resv.items():
        docs.append(ledger.reserve(db, pj["name"], lines, name, until))
    for sup, lines in sorted(buy.items()):
        if not sup:
            for r, left, _ in lines:
                db.warn(f"{title(r['item'])} 缺 {fmt(db, r['item'], left)}，没有供应商：先 stock item edit {r['item']['code']} --set 供应商=…")
            continue
        db.say(f"计划向 {sup} 采购：")
        docs.append(create(db, sup, [{"物品": r["item"]["code"], "数量": q(left), "单价": base.p(best[1]) if best[1] is not None else "", "税率": str(best[2] / 100) + "%" if best[2] is not None else "",
                                      "项目": f"{pj['name']}:{q(left)}"} for r, left, best in lines], buyer=buyer or (db.get("company", pj["company_id"])["name"] if pj["company_id"] else ""),
                           owner=owner, plan=True, expect=min((r["due"] for r, *_ in lines if r["due"]), default=None), note=f"{pj['name']} 缺口"))
    if not docs and not any(r["缺口"] for r in rows):
        db.say("没有缺口")
    return docs


def best_supplier(db: Db, it: sqlite3.Row) -> tuple[str, int | None, int | None] | None:
    """默认供应商；没有就用最近一次采购或有效报价的。附带它最近的单价和税率。"""
    from . import pricing

    seen = pricing.history(db, it["id"])
    if it["supplier_id"]:
        name = db.get("supplier", it["supplier_id"])["name"]
        mine = next((x for x in seen if x["供应商"] == name), None)
        return name, mine["price"] if mine else it["ref_price"], mine["tax"] if mine else None
    live = [x for x in seen if x["有效"]]
    return (live[0]["供应商"], live[0]["price"], live[0]["tax"]) if live else None
