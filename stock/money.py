"""结算：付款、退款、预付余额、发票、垫付报销。付款和发票都按金额分配到采购单，一笔可以对多单，一单可以分多笔。"""
from __future__ import annotations

import sqlite3

from . import base, buying, master
from .base import StockError, m
from .db import Db

PAY = {"定金": "下单时先付的部分", "尾款": "付清余下的部分", "预付款": "先付给供应商，以后再核销到采购单", "现款": "货到即付", "分期": "按约定分次付", "月结": "按月合并付款"}
METHOD = {"对公转账": "公司账户转账", "个人转账": "个人账户转账", "微信": "微信支付", "支付宝": "支付宝付款", "现金": "现金支付", "承兑": "承兑汇票"}


def _allocs(db: Db, texts: list[str], total: int, left_key: str, sup: int) -> list[tuple[sqlite3.Row, int]]:
    """采购单[=金额]。没写金额时，按顺序把剩余金额分给没写的单，每单不超过它的未付（未开票）。"""
    got, rest = [], total
    for t in texts:
        no, eq, money = t.partition("=")
        x = buying.po(db, no)
        if x["supplier_id"] != sup:
            raise StockError(f"{x['no']} 是 {x['supplier']} 的，不能和别的供应商合并")
        if x["id"] in [y["id"] for y, _ in got]:
            raise StockError(f"{x['no']} 写了两次")
        if x["state"] == "计划":
            raise StockError(f"{x['no']} 还是计划，先下单")
        v = base.money(money) if eq else None
        if eq and (v is None or v <= 0):
            raise StockError(f"「{t}」要写成 采购单=金额，金额大于 0")
        got.append((x, v))
        rest -= v or 0
    if rest < 0:
        raise StockError(f"分配合计 {m(total - rest)} 超过金额 {m(total)}")
    out = []
    for x, v in got:
        left = buying.state(db, x["id"])[left_key]
        if v is None:
            v = rest if left is None else min(rest, max(left, 0))
            rest -= v
        elif left is not None and v > left:
            raise StockError(f"{x['no']} {left_key} {m(left)}，分配 {m(v)} 超额")
        if v:
            out.append((x, v))
        else:
            raise StockError(f"{x['no']} 没有可分配的金额（{left_key} {m(left)}）")
    return out


def balance(db: Db, pay_id: int) -> int:
    """一笔付款还没核销的余额：付款 − 分配 − 已退回。"""
    return db.val("""SELECT p.amount - ifnull((SELECT sum(a.amount) FROM pay_alloc a JOIN doc d ON d.id=a.doc_id WHERE a.pay_id=p.id AND d.status='有效'),0)
        + ifnull((SELECT sum(r.amount) FROM pay r JOIN doc d ON d.id=r.id WHERE r.origin_id=p.id AND d.status='有效'),0) FROM pay p WHERE p.id=?""", pay_id)


def pay(db: Db, amount: str, orders: list[str], supplier: str = "", kind: str = "", company: str = "", method: str = "", ref: str = "", person: str = "",
        date: str | None = None, note: str = "", repeat: bool = False, source: str | None = None) -> int:
    """付款。分配不完的留作预付款余额；person 是垫付人。付款公司和采购单不同就是代付，会提醒。"""
    total = base.money(amount)
    if not total or total < 0:
        raise StockError("付款金额要大于 0")
    sup = master.named(db, "supplier", supplier, active=False) if supplier else db.get("supplier", buying.po(db, orders[0].partition("=")[0])["supplier_id"]) if orders else None
    if not sup:
        raise StockError("要写付给谁：--supplier 供应商 或 --order 采购单")
    first = buying.po(db, orders[0].partition("=")[0]) if orders else None
    com = master.company(db, company or (first["payer"] if first else ""), "付款公司", own=True)
    if ref and (old := db.one("SELECT d.no FROM pay p JOIN doc d ON d.id=p.id WHERE p.ref=? AND p.amount>0 AND d.status='有效'", ref)):
        raise base.Duplicate(f"流水号 {ref} 已登记为 {old['no']}，没有重复入账")
    when = base.day(date) or base.today()
    if not repeat and (old := db.one("SELECT d.no, p.ref FROM pay p JOIN doc d ON d.id=p.id WHERE p.supplier_id=? AND p.amount=? AND d.date=? AND d.status='有效'", sup["id"], total, when)):
        if not (ref and old["ref"]):
            raise base.Duplicate(f"同一天已付过 {sup['name']} {m(total)}（{old['no']}）；确实是另一笔时加 --repeat-ok，或写不同的流水号")
    picked = _allocs(db, orders, total, "未付", sup["id"])
    rest = total - sum(v for _, v in picked)
    kind = kind or ("预付款" if not picked else "现款")
    if kind not in PAY:
        raise StockError(f"付款类型「{kind}」不对，可用：{'、'.join(PAY)}")
    doc = db.doc("付款", date, note, source, f"{sup['name']} {m(total)}（{kind}）")
    db.insert("pay", doc, id=doc, kind=kind, supplier_id=sup["id"], company_id=com["id"], amount=total, method=method, ref=ref, person=person)
    db.say(f"付 {sup['name']} {m(total)}，{kind}，{com['name']}{f'（{person} 垫付，待报销）' if person else ''}")
    for x, v in picked:
        db.insert("pay_alloc", doc_id=doc, pay_id=doc, po_id=x["id"], amount=v)
        db.depend(doc, x["id"])
        s = buying.state(db, x["id"])
        db.say(f"  {x['no']} 付 {m(v)}，累计 {m(s['已付'])} / {m(s['应付'])}，{s['付款']}")
        if x["payer_id"] != com["id"]:
            db.warn(f"代付：{x['no']} 的付款公司是 {x['payer']}，这笔由 {com['name']} 付")
    if rest:
        db.say(f"  留作预付款余额 {m(rest)}")
        if orders:
            db.warn(f"付款比采购单未付的多 {m(rest)}，多出的记为预付款余额")
    db.data["余额"] = m(rest)
    return doc


def _pay(db: Db, no: str) -> sqlite3.Row:
    return db.one("SELECT p.*, d.no, s.name supplier, c.name company FROM pay p JOIN doc d ON d.id=p.id JOIN supplier s ON s.id=p.supplier_id JOIN company c ON c.id=p.company_id WHERE p.id=?",
                  db.find_doc(no, ("付款",))["id"])


def apply(db: Db, no: str, orders: list[str], date: str | None = None, note: str = "") -> int:
    """核销：把预付款余额、多付待退的金额用到采购单上（退款抵扣也走这里）。"""
    p = _pay(db, no)
    if not orders:
        raise StockError("要写核销到哪张采购单：--order 采购单=金额")
    doc = db.doc("核销", date, note, summary=f"{p['no']} → 采购单")
    db.depend(doc, p["id"])
    freed = 0
    for a in db.all("SELECT a.po_id, sum(a.amount) v FROM pay_alloc a JOIN doc d ON d.id=a.doc_id WHERE a.pay_id=? AND d.status='有效' GROUP BY 1 HAVING v>0", p["id"]):
        s = buying.state(db, a["po_id"])
        over = min(a["v"], s["已付"] - s["应付"]) if s["应付"] is not None else 0
        if over > 0:  # 退货后多付的，先放回余额再抵扣
            db.insert("pay_alloc", doc_id=doc, pay_id=p["id"], po_id=a["po_id"], amount=-over)
            db.depend(doc, a["po_id"])
            freed += over
            db.say(f"从 {db.get('doc', a['po_id'])['no']} 转出多付的 {m(over)}")
    left = balance(db, p["id"])
    if left <= 0:
        raise StockError(f"{p['no']} 没有余额可核销")
    for x, v in _allocs(db, orders, left, "未付", p["supplier_id"]):
        db.insert("pay_alloc", doc_id=doc, pay_id=p["id"], po_id=x["id"], amount=v)
        db.depend(doc, x["id"])
        s = buying.state(db, x["id"])
        db.say(f"{x['no']} 抵扣 {m(v)}，{s['付款']}")
        if x["payer_id"] != p["company_id"]:
            db.warn(f"代付：{x['no']} 的付款公司是 {x['payer']}，这笔款是 {p['company']} 付的")
    db.say(f"{p['no']} 余额 {m(balance(db, p['id']))}")
    return doc


def refund(db: Db, no: str, amount: str, order: str = "", ref: str = "", date: str | None = None, note: str = "", source: str | None = None) -> int:
    """收到供应商退款：写采购单时退那张单多付的，不写时退预付款余额。不能超过可退的。"""
    p, v = _pay(db, no), base.money(amount)
    if not v or v < 0:
        raise StockError("退款金额要大于 0")
    if ref and (old := db.one("SELECT d.no FROM pay p JOIN doc d ON d.id=p.id WHERE p.ref=? AND p.amount<0 AND d.status='有效'", ref)):
        raise base.Duplicate(f"流水号 {ref} 已登记为 {old['no']}")
    doc = db.doc("退款", date, note, source, f"{p['supplier']} 退回 {m(v)}")
    db.depend(doc, p["id"])
    if order:
        x = buying.po(db, order)
        s = buying.state(db, x["id"])
        paid = db.val("SELECT ifnull(sum(a.amount),0) FROM pay_alloc a JOIN doc d ON d.id=a.doc_id WHERE a.pay_id=? AND a.po_id=? AND d.status='有效'", p["id"], x["id"])
        can = min(paid, s["已付"] - s["应付"]) if s["应付"] is not None else 0
        if v > can:
            raise StockError(f"超退：{x['no']} 多付 {m(max(can, 0))}，不能退 {m(v)}；先登记退货（stock purchase return）")
        db.insert("pay_alloc", doc_id=doc, pay_id=p["id"], po_id=x["id"], amount=-v)
        db.depend(doc, x["id"])
    elif v > (left := balance(db, p["id"])):
        raise StockError(f"超退：{p['no']} 的余额 {m(left)}，不能退 {m(v)}；退采购单多付的要写 --order")
    db.insert("pay", doc, id=doc, kind="退款", supplier_id=p["supplier_id"], company_id=p["company_id"], amount=-v, ref=ref, person=p["person"], origin_id=p["id"])
    db.say(f"{p['supplier']} 退回 {m(v)}（原付款 {p['no']}）")
    if p["reimb"]:
        db.warn(f"原付款已报销（{p['reimb']}），退款要退给公司")
    return doc


def reimburse(db: Db, numbers: list[str], ref: str, date: str | None = None, note: str = "") -> int:
    """垫付报销：只关联报销编号，不新增付款和成本。"""
    if not numbers or not ref:
        raise StockError("要写垫付的付款单和 --ref 报销编号")
    doc = db.doc("报销", date, note, summary=f"报销 {ref}")
    total = 0
    for no in numbers:
        p = _pay(db, no)
        if not p["person"]:
            raise StockError(f"{p['no']} 不是个人垫付")
        if p["reimb"]:
            raise base.Duplicate(f"{p['no']} 已关联报销 {p['reimb']}")
        db.update(doc, "pay", p["id"], reimb=ref)
        db.depend(doc, p["id"])
        back = -(db.val("SELECT sum(r.amount) FROM pay r JOIN doc d ON d.id=r.id WHERE r.origin_id=? AND d.status='有效'", p["id"]) or 0)
        total += p["amount"] - back
        db.say(f"{p['no']} {p['person']} 垫付 {m(p['amount'] - back)} → 报销 {ref}")
    db.say(f"合计 {m(total)}；只关联，不重复计成本")
    return doc


def invoice(db: Db, number: str, amount: str, orders: list[str], supplier: str = "", company: str = "", tax: str | None = None, date: str | None = None, note: str = "",
            source: str | None = None) -> int:
    """登记发票，按金额分配到采购单；发票号不能重复。红字发票写负数，冲减对应采购单的已开票。"""
    number, total = (number or "").strip(), base.money(amount)
    if not number or not total:
        raise StockError("发票要写号码和金额")
    if old := db.one("SELECT d.no FROM invoice i JOIN doc d ON d.id=i.id WHERE i.number=? AND d.status='有效'", number):
        raise base.Duplicate(f"发票 {number} 已登记为 {old['no']}，没有重复入账")
    if not orders and not supplier:
        raise StockError("发票要写 --order 采购单 或 --supplier 供应商")
    first = buying.po(db, orders[0].partition("=")[0]) if orders else None
    sup = master.named(db, "supplier", supplier, active=False) if supplier else db.get("supplier", first["supplier_id"])
    com = master.company(db, company or (first["buyer"] if first else ""), "抬头公司", own=True)
    if total > 0:
        picked = _allocs(db, orders, total, "未开票", sup["id"])
    else:
        picked, rest = [], -total
        for t in orders:
            no, eq, v = t.partition("=")
            x = buying.po(db, no)
            if x["supplier_id"] != sup["id"]:
                raise StockError(f"{x['no']} 是 {x['supplier']} 的")
            got = abs(base.money(v)) if eq else min(rest, buying.state(db, x["id"])["已开票"])
            if not got or got > buying.state(db, x["id"])["已开票"] or got > rest:
                raise StockError(f"{x['no']} 已开票 {m(buying.state(db, x['id'])['已开票'])}，红冲 {m(got)} 超额")
            picked.append((x, -got))
            rest -= got
    rest = total - sum(v for _, v in picked)
    if rest and orders:
        raise StockError(f"发票 {m(total)} 有 {m(rest)} 分不到采购单（超过未开票金额）")
    vat = base.money(tax) if tax else None
    if vat is not None and abs(vat) >= abs(total):
        raise StockError("税额要小于价税合计")
    doc = db.doc("发票", date, note, source, f"{sup['name']} {number} {m(total)}")
    db.insert("invoice", id=doc, number=number, supplier_id=sup["id"], company_id=com["id"], amount=total, tax=vat)
    db.say(f"发票 {number}  {sup['name']} → {com['name']}  {m(total)}" + (f"，税额 {m(vat)}" if vat is not None else ""))
    for x, v in picked:
        db.insert("inv_alloc", doc_id=doc, inv_id=doc, po_id=x["id"], amount=v)
        db.depend(doc, x["id"])
        s = buying.state(db, x["id"])
        db.say(f"  {x['no']} 开票 {m(v)}，累计 {m(s['已开票'])} / {m(s['应付'])}，{s['发票']}")
        if x["buyer_id"] != com["id"]:
            db.warn(f"抬头是 {com['name']}，{x['no']} 的采购公司是 {x['buyer']}，请核对")
    if rest:
        db.warn(f"发票还没关联采购单，以后用 stock settle match {number} --order 采购单")
    return doc


def match(db: Db, number: str, orders: list[str]) -> int:
    """给先到的发票补关联采购单。"""
    i = db.one("SELECT i.*, d.no FROM invoice i JOIN doc d ON d.id=i.id WHERE (i.number=? OR d.no=?) AND d.status='有效'", number, number.upper())
    if not i:
        raise StockError(f"没有发票 {number}")
    left = i["amount"] - db.val("SELECT ifnull(sum(a.amount),0) FROM inv_alloc a JOIN doc d ON d.id=a.doc_id WHERE a.inv_id=? AND d.status='有效'", i["id"])
    if left <= 0 or not orders:
        raise StockError(f"发票 {i['number']} 已全部关联" if orders else "要写 --order 采购单")
    doc = db.doc("核销", summary=f"发票 {i['number']} → 采购单")
    db.depend(doc, i["id"])
    for x, v in _allocs(db, orders, left, "未开票", i["supplier_id"]):
        db.insert("inv_alloc", doc_id=doc, inv_id=i["id"], po_id=x["id"], amount=v)
        db.depend(doc, x["id"])
        db.say(f"{x['no']} 开票 {m(v)}，{buying.state(db, x['id'])['发票']}")
        left -= v
    if left:
        db.say(f"还有 {m(left)} 没关联")
    return doc
