"""冲销：另开一张冲销单，流水反向，资料还原。后面的单据依赖它时先挡住，列出要先冲销哪些。"""
from __future__ import annotations

import json
import sqlite3

from . import ledger
from .base import Conflict, StockError
from .db import Db

REMOVE = {"company", "location", "project", "supplier", "item", "barcode", "pack", "setting"}  # 新增后没人引用才能撤掉的资料


def blockers(db: Db, d: sqlite3.Row) -> dict[str, str]:
    """依赖这张单据的有效单据 → 原因。"""
    out = {x["no"]: f"{x['kind']}单以它为前提" for x in db.all("SELECT r.no, r.kind FROM dep JOIN doc r ON r.id=dep.doc_id WHERE dep.on_id=? AND r.status='有效' AND r.reverses IS NULL", d["id"])}
    alive = "r.id>? AND r.status='有效' AND r.reverses IS NULL"
    batch = "SELECT id FROM batch WHERE doc_id=? UNION SELECT pk FROM change WHERE doc_id=? AND tbl='batch'"
    for x in db.all(f"SELECT DISTINCT r.no, r.kind FROM move m JOIN doc r ON r.id=m.doc_id WHERE {alive} AND m.batch_id IN ({batch})", d["id"], d["id"], d["id"]):
        out.setdefault(x["no"], f"{x['kind']}用了它入库的批次")
    for x in db.all(f"""SELECT DISTINCT r.no, r.kind FROM move m JOIN doc r ON r.id=m.doc_id JOIN stock s ON s.id=m.stock_id WHERE {alive} AND (s.segment=1 OR s.serial<>'')
            AND m.stock_id IN (SELECT stock_id FROM move WHERE doc_id=?)""", d["id"], d["id"]):
        out.setdefault(x["no"], f"{x['kind']}动过同一段或同一台")
    # 加权成本：它让成本池变大之后，又有按新均价领用的
    for x in db.all(f"""SELECT DISTINCT r.no, r.kind FROM move m JOIN doc r ON r.id=m.doc_id WHERE {alive} AND m.pooled=1 AND m.qty<0 AND EXISTS(
            SELECT 1 FROM move o WHERE o.doc_id=? AND o.pooled=1 AND (o.qty>0 OR o.kind='改价') AND o.item_id=m.item_id AND o.owner_id=m.owner_id)""", d["id"], d["id"]):
        out.setdefault(x["no"], f"{x['kind']}按它之后的加权价算了成本")
    return out


def reverse(db: Db, no: str, note: str = "") -> int:
    d = db.find_doc(no)
    if d["kind"] in ("冲销", "恢复"):
        raise StockError(f"{d['no']} 是{d['kind']}单，不能冲销；需要时重新录入")
    if stop := blockers(db, d):
        raise Conflict(f"{d['no']} 不能直接冲销，先冲销后面的：" + "；".join(f"{k}（{v}）" for k, v in stop.items()))
    doc = db.doc("冲销", note=note, summary=f"冲销 {d['no']} {d['summary']}", reverses=d["id"])
    db.con.execute("UPDATE doc SET status='已冲销', version=version+1 WHERE id=?", (d["id"],))
    changes = db.all("SELECT * FROM change WHERE doc_id=? ORDER BY id DESC", d["id"])
    moves = db.all("SELECT * FROM move WHERE doc_id=? ORDER BY id DESC", d["id"])
    unpriced = {c["pk"] for c in changes if c["tbl"] == "batch" and c["before"] and "value" in json.loads(c["before"]) and json.loads(c["before"])["value"] is None}
    for mv in moves:
        _mirror(db, doc, mv, mv["batch_id"] in unpriced)
    for c in changes:
        _restore(db, doc, c)
    for pk in unpriced:
        db.con.execute("UPDATE stock SET value=NULL WHERE batch_id=?", (pk,))
    db.say(f"冲销 {d['no']} {d['kind']}：{d['summary']}" + (f"，{len(moves)} 条流水反向" if moves else ""))
    ledger.guard(db, strict=d["kind"] != "盘点")
    return doc


def _mirror(db: Db, doc: int, mv: sqlite3.Row, unpriced: bool) -> None:
    """反向流水：数量和金额都按原来那条取反，不重新算成本。"""
    s = ledger.row(db, mv["stock_id"])
    if s["qty"] - mv["qty"] < 0:
        raise Conflict(f"{ledger.title(s)} 在 {s['location']} 只剩 {ledger.fmt(db, s, s['qty'])}，不够冲回 {ledger.fmt(db, s, mv['qty'])}；先冲销后面用掉它的单据")
    back = None if mv["value"] is None else -mv["value"]
    if mv["pooled"]:
        db.con.execute("UPDATE stock SET qty=qty-? WHERE id=?", (mv["qty"], s["id"]))
        ledger.to_pool(db, mv["item_id"], mv["owner_id"], -(s["qty"] if unpriced else mv["qty"]), back)
    elif mv["src_id"] and mv["kind"] == "改价":
        pass  # 已领用部分的补差只在流水里
    elif s["costing"] == "加权" or back is None:
        db.con.execute("UPDATE stock SET qty=qty-? WHERE id=?", (mv["qty"], s["id"]))
    else:
        db.con.execute("UPDATE stock SET qty=qty-?, value=value+? WHERE id=?", (mv["qty"], back, s["id"]))
    db.touched.add((mv["item_id"], mv["owner_id"]))
    db.insert("move", doc_id=doc, kind=mv["kind"], stock_id=mv["stock_id"], item_id=mv["item_id"], batch_id=mv["batch_id"], owner_id=mv["owner_id"], location_id=mv["location_id"],
              qty=-mv["qty"], value=back, pooled=mv["pooled"], project_id=mv["project_id"], user_id=mv["user_id"], person=mv["person"], src_id=mv["src_id"])


def _name(row: sqlite3.Row) -> str:
    return next(str(row[k]) for k in ("name", "code", "key") if k in row.keys())


def _restore(db: Db, doc: int, c: sqlite3.Row) -> None:
    if c["before"] is None:
        if c["tbl"] not in REMOVE:
            return  # 单据自己的行跟着单据状态失效
        row = db.get(c["tbl"], c["pk"])
        if row and any(row[k] != v for k, v in json.loads(c["after"]).items()):
            raise Conflict(f"「{_name(row)}」之后又改过，先冲销后面的修改")
        try:
            db.con.execute(f"DELETE FROM {c['tbl']} WHERE id=?", (c["pk"],))
        except sqlite3.IntegrityError:
            raise Conflict(f"「{_name(row)}」已有单据或资料引用，不能撤掉；不再用时改成停用") from None
        return
    before, after = json.loads(c["before"]), json.loads(c["after"])
    row = db.get(c["tbl"], c["pk"])
    if row is None or any(row[k] != v for k, v in after.items()):
        raise Conflict("这条资料之后又被改过，先冲销后面的修改")
    db.update(doc, c["tbl"], c["pk"], **before)
