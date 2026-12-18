"""库存流水：入、出、退、借、调、盘。数量和金额的每次变化都写流水，现存只由流水推动。

成本：非加权物品的金额跟着现存行走；加权物品的金额在成本池里，内部移动不改金额；未知价格的批次金额是 NULL。"""
from __future__ import annotations

import sqlite3

from . import base, master
from .base import Conflict, StockError, div, q
from .db import Db
from .master import USABLE, fmt, title

OUT = ("领用", "消耗", "报废", "盘亏")  # 离开库存、产生成本的流水
BORN = ("入库", "期初", "盘盈")  # 新批次进入库存的流水


def row_sql(where: str = "1") -> str:
    return f"""SELECT s.*, b.code batch, b.lot, b.value bvalue, b.estimated, b.date bdate, b.pack, b.factor, b.source, b.supplier_id, b.warranty_until,
        i.code icode, i.name, i.brand, i.model, i.spec, i.unit, i.tracking, i.costing, l.name location, l.kind lkind, c.name owner, c.kind okind, p.name project
        FROM stock s JOIN batch b ON b.id=s.batch_id JOIN item i ON i.id=s.item_id JOIN location l ON l.id=s.location_id
        JOIN company c ON c.id=s.owner_id LEFT JOIN project p ON p.id=s.project_id WHERE {where}"""


def row(db: Db, pk: int) -> sqlite3.Row:
    return db.one(row_sql("s.id=?"), pk)


def worth(db: Db, s: sqlite3.Row, qty: int | None = None) -> int | None:
    """从这一行取走 qty 时的成本；取完时把零头一并带走。"""
    qty = s["qty"] if qty is None else qty
    if s["bvalue"] is None:
        return None
    if s["costing"] == "加权":
        pool = db.one("SELECT * FROM pool WHERE item_id=? AND owner_id=?", s["item_id"], s["owner_id"])
        return div(pool["value"] * qty, pool["qty"]) if pool and pool["qty"] else 0
    return div(s["value"] * qty, s["qty"]) if s["qty"] else 0


def post(db: Db, doc: int, kind: str, stock: int, qty: int, value: int | None, inner: bool = False, project: int | None = None,
         user: int | None = None, person: str = "", src: int | None = None) -> int:
    """写一条流水并更新现存。inner 是库内移动：加权物品不动成本池。"""
    s = row(db, stock)
    pooled = s["costing"] == "加权" and s["bvalue"] is not None
    if s["qty"] + qty < 0:
        raise StockError(f"{title(s)} 在 {s['location']} 只有 {fmt(db, s, s['qty'])}，不够 {fmt(db, s, -qty)}")
    if pooled:
        value = 0 if inner else value
        db.con.execute("UPDATE stock SET qty=qty+? WHERE id=?", (qty, stock))
        if not inner:
            to_pool(db, s["item_id"], s["owner_id"], qty, value)
    elif s["bvalue"] is None:
        value = None
        db.con.execute("UPDATE stock SET qty=qty+? WHERE id=?", (qty, stock))
    else:
        db.con.execute("UPDATE stock SET qty=qty+?, value=value+? WHERE id=?", (qty, value, stock))
    db.touched.add((s["item_id"], s["owner_id"]))
    return db.insert("move", doc_id=doc, kind=kind, stock_id=stock, item_id=s["item_id"], batch_id=s["batch_id"], owner_id=s["owner_id"],
                     location_id=s["location_id"], qty=qty, value=value, pooled=int(pooled and not inner), project_id=project, user_id=user, person=person, src_id=src)


def to_pool(db: Db, item: int, owner: int, qty: int, value: int) -> None:
    db.con.execute("INSERT OR IGNORE INTO pool VALUES(?,?,0,0)", (item, owner))
    db.con.execute("UPDATE pool SET qty=qty+?, value=value+? WHERE item_id=? AND owner_id=?", (qty, value, item, owner))


def place(db: Db, batch: sqlite3.Row, owner: int, location: int, keeper: str = "", project: int | None = None, cond: str = "良品",
          serial: str = "", segment: int = 0, parent: int | None = None, ref: int | None = None) -> int:
    """找到或新建一行现存（数量 0）。分段的每段、每个序列号单独一行。segment 是这一段的长度。"""
    if serial:
        old = db.one("SELECT id FROM stock WHERE item_id=? AND serial=? AND batch_id=?", batch["item_id"], serial, batch["id"])
    elif segment:
        old = None
    else:
        old = db.one("""SELECT id FROM stock WHERE item_id=? AND batch_id=? AND owner_id=? AND location_id=? AND keeper=? AND ifnull(project_id,0)=?
            AND cond=? AND ifnull(ref_id,0)=? AND segment=0 AND serial=''""", batch["item_id"], batch["id"], owner, location, keeper, project or 0, cond, ref or 0)
    if old:
        return old["id"]
    it = db.get("item", batch["item_id"])
    return db.insert("stock", code=db.number("KC", "stock", "code"), item_id=it["id"], batch_id=batch["id"], owner_id=owner, location_id=location, keeper=keeper,
                     project_id=project, cond=cond, serial=serial, segment=int(bool(segment)), orig=segment or 0, parent_id=parent, ref_id=ref, qty=0,
                     value=None if batch["value"] is None or it["costing"] == "加权" else 0)


def shift(db: Db, doc: int, kind: str, s: sqlite3.Row, qty: int, src: int | None = None, **to) -> tuple[int, int]:
    """库内移动：所有者和成本不变。整段、整台移动时还是原来那一行（标签不变），剪下一部分时新开一段。返回（新行，转入的流水）。"""
    dest = {k: s[k] for k in ("location_id", "keeper", "project_id", "cond", "ref_id")} | to
    value = worth(db, s, qty)
    if (s["segment"] or s["serial"]) and qty == s["qty"]:
        post(db, doc, kind, s["id"], -qty, None if value is None else -value, inner=True)
        db.update(doc, "stock", s["id"], **dest)
        new = s["id"]
    else:
        batch = db.get("batch", s["batch_id"])
        new = place(db, batch, s["owner_id"], dest["location_id"], dest["keeper"], dest["project_id"], dest["cond"], segment=qty if s["segment"] else 0,
                    parent=s["id"] if s["segment"] else None, ref=dest["ref_id"])
        if new == s["id"]:
            raise StockError(f"{title(s)} 已经在那里，没有变化")
        post(db, doc, kind, s["id"], -qty, None if value is None else -value, inner=True)
    return new, post(db, doc, kind, new, qty, value, inner=True, src=src)


def new_batch(db: Db, doc: int, it: sqlite3.Row, qty: int, value: int | None, source: str, date: str, line: int | None = None, supplier: int | None = None,
              lot: str = "", estimated: bool = False, pack: str = "", factor: int | None = None) -> sqlite3.Row:
    until = None
    if it["warranty"]:
        y, mo = divmod(int(date[:4]) * 12 + int(date[5:7]) - 1 + it["warranty"], 12)
        last = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][mo]
        until = f"{y}-{mo + 1:02d}-{min(int(date[8:]), last):02d}"
    pk = db.insert("batch", doc, code=db.number("PC", "batch", "code"), doc_id=doc, item_id=it["id"], line_id=line, supplier_id=supplier, lot=lot, source=source,
                   qty=qty, value=value, estimated=int(estimated), pack=pack, factor=factor, date=date, warranty_until=until)
    return db.get("batch", pk)


def fill(db: Db, doc: int, kind: str, batch: sqlite3.Row, parts: list[dict]) -> list[int]:
    """把一个新批次放进库存。parts 每份：qty、owner、location、keeper、project、cond、serials、segments。"""
    it = db.get("item", batch["item_id"])
    flat = []
    for x in parts:
        base_args = {k: x.get(k) for k in ("owner", "location", "project")} | {"keeper": x.get("keeper") or "", "cond": x.get("cond") or "良品"}
        if it["tracking"] == "序列号":
            serials = x.get("serials") or []
            if len(serials) * base.QTY != x["qty"] or len(set(serials)) != len(serials) or not all(serials):
                raise StockError(f"{title(it)} 按台管理：{q(x['qty'])} {it['unit']}要写 {q(x['qty'])} 个不同的序列号，现在是 {len(set(serials))} 个")
            for n in serials:
                if db.val("""SELECT sum(m.qty) FROM move m JOIN stock s ON s.id=m.stock_id WHERE s.item_id=? AND s.serial=? AND m.kind IN ('入库','期初','盘盈','采购退货')""",
                          it["id"], n):
                    raise Conflict(f"序列号 {n} 已经入过库，用 stock show {n} 查看")
                if not db.val("SELECT 1 FROM serialno WHERE item_id=? AND serial=?", it["id"], n):
                    db.insert("serialno", item_id=it["id"], serial=n)
                flat.append((base.QTY, base_args | {"serial": n}))
        elif x.get("serials"):
            raise StockError(f"{title(it)} 不按序列号管理")
        elif it["tracking"] == "分段":
            segs = x.get("segments") or cut_packs(x["qty"], batch["factor"])
            if sum(segs) != x["qty"] or min(segs) <= 0:
                raise StockError(f"{title(it)} 的分段合计 {q(sum(segs))}，和数量 {q(x['qty'])} {it['unit']}不一致")
            flat += [(n, base_args | {"segment": n}) for n in segs]
        else:
            if x.get("segments"):
                raise StockError(f"{title(it)} 不按分段管理")
            flat.append((x["qty"], base_args))
    if sum(n for n, _ in flat) != batch["qty"]:
        raise StockError("入库数量和批次数量不一致")
    values = [None] * len(flat) if batch["value"] is None else base.split(batch["value"], [n for n, _ in flat])
    out = []
    for (n, args), v in zip(flat, values):
        pk = place(db, batch, **args)
        post(db, doc, kind, pk, n, v)
        out.append(pk)
    return out


def cut_packs(qty: int, factor: int | None) -> list[int]:
    """整包装各算一段，零头单独一段。"""
    if not factor:
        return [qty]
    whole, rest = divmod(qty, factor)
    return [factor] * whole + ([rest] if rest else [])


# ── 选货 ──

def owner_of(db: Db, it: sqlite3.Row, owner: sqlite3.Row | None, prefer: int | None, where: str, args: tuple) -> int:
    """没写所有者时：只有一家有货就用它，使用公司自己有就用自己的，否则要写明。"""
    if owner:
        return owner["id"]
    got = db.all(f"SELECT s.owner_id id, c.name, sum(s.qty) qty FROM stock s JOIN location l ON l.id=s.location_id JOIN company c ON c.id=s.owner_id WHERE s.qty>0 AND s.item_id=? AND {where} GROUP BY 1", it["id"], *args)
    if prefer in [x["id"] for x in got]:
        return prefer
    if len(got) == 1:
        return got[0]["id"]
    if not got:
        raise StockError(f"{title(it)} 没有可用库存")
    raise StockError(f"{title(it)} 有几家公司的库存，请用 --owner 写明从哪家领：" + "、".join(f"{x['name']} {fmt(db, it, x['qty'])}" for x in got))


def candidates(db: Db, it: sqlite3.Row, owner: sqlite3.Row | None = None, location: sqlite3.Row | None = None, project: int | None = None, batch: str = "",
               code: str = "", cond: str = "良品", prefer: int | None = None, site: bool = False) -> list[sqlite3.Row]:
    """可以取的现存行：先用本项目专用的，再按入库日期先进先出。site 时含现场。"""
    kinds = USABLE + (("现场",) if site else ())
    where, args = f"s.cond=? AND (s.project_id IS NULL OR s.project_id=?) AND l.kind IN ({','.join('?' * len(kinds))})", [cond, project or 0, *kinds]
    if location:
        where += " AND s.location_id=?"
        args.append(location["id"])
    if code:
        where += " AND s.code=?"
        args.append(code.removeprefix("stock:seg:").upper())
    if batch:
        b = db.all("SELECT * FROM batch WHERE item_id=? AND (code=? OR lot=?)", it["id"], batch.upper(), batch)
        if len(b) != 1:
            raise StockError(f"{title(it)} 没有批次 {batch}" if not b else f"批号 {batch} 对得上多个批次，请写批次编号：{'、'.join(x['code'] for x in b)}")
        where += " AND s.batch_id=?"
        args.append(b[0]["id"])
    own = owner_of(db, it, owner, prefer, where, tuple(args))
    order = " ORDER BY (s.project_id IS NULL), (l.kind<>'现场'), b.date, b.id, s.id"
    return db.all(row_sql(f"s.qty>0 AND s.item_id=? AND s.owner_id=? AND {where}") + order, it["id"], own, *args)


def choose(db: Db, it: sqlite3.Row, rows: list[sqlite3.Row], qty: int, serials: list[str], multi: bool = False, pieces: int = 1) -> list[tuple[sqlite3.Row, int]]:
    """决定从哪几行各取多少。分段物品默认每份要一整段连续的，用够用的最短段；凑不成单段时不拿几段冒充。"""
    if it["tracking"] == "序列号":
        if len(serials) * base.QTY != qty * pieces:
            raise StockError(f"{title(it)} 按台管理，请用 序列号= 写明是哪 {q(qty * pieces)} 台；在库：" + "、".join(x["serial"] for x in rows[:12]))
        by = {x["serial"]: x for x in rows}
        if bad := [n for n in serials if n not in by]:
            raise StockError(f"序列号 {'、'.join(bad)} 不在可用库存里")
        if len(set(serials)) != len(serials):
            raise StockError("序列号重复了")
        return [(by[n], base.QTY) for n in serials]
    if serials:
        raise StockError(f"{title(it)} 不按序列号管理")
    total = sum(x["qty"] for x in rows)
    if total < qty * pieces:
        raise StockError(f"{title(it)} 可用 {fmt(db, it, total)}，不够 {fmt(db, it, qty * pieces)}")
    if it["tracking"] != "分段":
        out, need = [], qty * pieces
        for x in rows:
            if need:
                out.append((x, min(need, x["qty"])))
                need -= out[-1][1]
        return out
    left = {x["id"]: x["qty"] for x in rows}
    by, taken = {x["id"]: x for x in rows}, {}
    longest = max([x["factor"] or 0 for x in rows] + [db.val("SELECT max(factor) FROM pack WHERE item_id=?", it["id"]) or 0])
    for _ in range(pieces):
        need = qty
        while need:
            fit = sorted((n, i) for i, n in left.items() if n >= need)
            if fit:
                pk, got = fit[0][1], need
            elif multi or (longest and qty > longest):  # 比整包装还长，本来就不可能是一段
                got, pk = max((n, -i) for i, n in left.items())
                pk = -pk
                if not got:
                    raise StockError(f"{title(it)} 不够 {fmt(db, it, qty * pieces)}")
            else:
                raise StockError(f"{title(it)} 没有够 {fmt(db, it, qty)} 的单段（各段：{'、'.join(q(n) for n in sorted(left.values(), reverse=True)[:12] if n)}）；"
                                 "可以接头时加 --multi 用几段凑")
            left[pk] -= got
            taken[pk] = taken.get(pk, 0) + got
            need -= got
    return [(by[k], n) for k, n in taken.items()]


def picked(db: Db, line: dict, project: int | None = None, prefer: int | None = None, owner=None, location=None, site: bool = False, cond: str = "良品",
           multi: bool = False) -> tuple[sqlite3.Row, list[tuple[sqlite3.Row, int]]]:
    """一行输入（物品、数量、批次、序列号、库存、根数）→ 物品和要取的各行。"""
    it = master.item(db, line.get("物品") or line.get("库存") and f"stock:seg:{line['库存']}" or "")
    serials = [x for x in (line.get("序列号") or "").replace("；", ";").split(";") if x]
    owner = master.named(db, "company", line["所有者"]) if line.get("所有者") else owner
    location = master.location(db, line["位置"]) if line.get("位置") else location
    rows = candidates(db, it, owner, location, project, line.get("批次", ""), line.get("库存", ""), cond, prefer, site or bool(line.get("位置")))
    if not rows:
        raise StockError(f"{title(it)} 没有可用库存")
    n = line.get("数量") or (str(len(serials)) if serials else "")
    if not n:
        raise StockError(f"{title(it)} 要写数量")
    batch = db.get("batch", rows[0]["batch_id"]) if line.get("批次") or line.get("库存") else None
    pieces = line.get("根数") or "1"
    if not pieces.isdigit() or int(pieces) < 1:
        raise StockError("根数要写正整数")
    if pieces != "1" and it["tracking"] != "分段":
        raise StockError("根数只用于分段管理的物品")
    qty, name, factor = master.quantity(db, it, n, batch)
    if it["tracking"] == "分段" and factor and qty > factor and pieces == "1" and qty % factor == 0:
        qty, pieces = factor, str(qty // factor)  # 「2箱」是两个整段，不是一段
    return it, choose(db, it, rows, qty, serials, multi, int(pieces))


# ── 预留 ──

RESV = """SELECT r.*, i.name, i.unit, p.name project, c.name owner, d.no, r.qty-ifnull((SELECT sum(u.qty) FROM resv_use u JOIN doc x ON x.id=u.doc_id
    WHERE u.resv_id=r.id AND x.status='有效'),0) remain FROM resv r JOIN doc d ON d.id=r.doc_id AND d.status='有效' JOIN item i ON i.id=r.item_id
    JOIN project p ON p.id=r.project_id JOIN company c ON c.id=r.owner_id"""


def reserved(db: Db, item: int, owner: int) -> list[sqlite3.Row]:
    return db.all(f"SELECT * FROM ({RESV} WHERE r.item_id=? AND r.owner_id=?) WHERE remain>0 ORDER BY ifnull(until,'9999'), id", item, owner)


def on_hand(db: Db, item: int, owner: int) -> int:
    """没指定给项目、能用的良品。"""
    return db.val(f"""SELECT ifnull(sum(s.qty),0) FROM stock s JOIN location l ON l.id=s.location_id WHERE s.item_id=? AND s.owner_id=? AND s.cond='良品'
        AND s.project_id IS NULL AND l.kind IN {USABLE}""", item, owner)


def free(db: Db, item: int, owner: int) -> int:
    return on_hand(db, item, owner) - sum(x["remain"] for x in reserved(db, item, owner))


def guard(db: Db, strict: bool = True) -> None:
    """每次写入的最后一步：动过的物品，现存不能少于已预留的。盘点是事实，只提醒。"""
    for item, owner in sorted(db.touched):
        if (short := free(db, item, owner)) < 0 and reserved(db, item, owner):
            it, who = db.get("item", item), "、".join(f"{x['project']} {q(x['remain'])}" for x in reserved(db, item, owner))
            text = f"{title(it)}（{db.get('company', owner)['name']}）已预留给 {who}，还差 {fmt(db, it, -short)}"
            if strict:
                raise StockError(text + "；先释放预留或减少数量")
            db.warn(text)
    db.touched.clear()


def use_reserved(db: Db, doc: int, project: int, taken: list[tuple[sqlite3.Row, int]]) -> None:
    """项目领用公共库存时，先冲掉它自己的预留。"""
    sums: dict[tuple[int, int], int] = {}
    for s, n in taken:
        if s["project_id"] is None:
            sums[s["item_id"], s["owner_id"]] = sums.get((s["item_id"], s["owner_id"]), 0) + n
    for (item, owner), n in sums.items():
        for r in reserved(db, item, owner):
            if n and r["project_id"] == project:
                got = min(n, r["remain"])
                db.insert("resv_use", doc_id=doc, resv_id=r["id"], qty=got, kind="领用")
                db.depend(doc, r["doc_id"])
                n -= got


def reserve(db: Db, project: str, lines: list[dict], owner: str | None = None, until: str | None = None, note: str = "") -> int:
    pj, until = master.named(db, "project", project), base.day(until, "到期日")
    doc = db.doc("预留", note=note, summary=f"预留给 {pj['name']}")
    for x in lines:
        it = master.item(db, x.get("物品", ""))
        qty, *_ = master.quantity(db, it, x.get("数量", ""))
        own = master.named(db, "company", x.get("所有者") or owner)["id"] if x.get("所有者") or owner else owner_of(db, it, None, pj["company_id"], "s.cond='良品' AND s.project_id IS NULL AND l.kind IN ('仓库','办公室','个人')", ())
        if (can := free(db, it["id"], own)) < qty:
            raise StockError(f"{title(it)}（{db.get('company', own)['name']}）可预留 {fmt(db, it, max(can, 0))}，不够 {fmt(db, it, qty)}")
        db.insert("resv", doc_id=doc, project_id=pj["id"], item_id=it["id"], owner_id=own, qty=qty, until=until)
        db.say(f"预留 {title(it)} {fmt(db, it, qty)} 给 {pj['name']}（{db.get('company', own)['name']}的）{f'，{until} 到期' if until else ''}")
    return doc


def release(db: Db, no: str = "", project: str = "", expired: bool = False, note: str = "") -> int:
    if not (no or project or expired):
        raise StockError("要写预留单号，或 --project、--expired")
    rows = [x for x in db.all(f"SELECT * FROM ({RESV}) WHERE remain>0 ORDER BY id")]
    if no:
        pk = db.find_doc(no, ("预留",))["id"]
        rows = [x for x in rows if x["doc_id"] == pk]
    if project:
        pid = master.named(db, "project", project, active=False)["id"]
        rows = [x for x in rows if x["project_id"] == pid]
    if expired:
        rows = [x for x in rows if x["until"] and x["until"] < base.today()]
    if not rows:
        raise StockError("没有可释放的预留")
    doc = db.doc("释放", note=note, summary=f"释放 {len(rows)} 项预留")
    for x in rows:
        db.insert("resv_use", doc_id=doc, resv_id=x["id"], qty=x["remain"], kind="释放")
        db.depend(doc, x["doc_id"])
        db.say(f"释放 {x['project']} 预留的 {x['name']} {q(x['remain'])} {x['unit']}")
    return doc


# ── 出库、退库 ──

def spend(db: Db, kind: str, lines: list[dict], project: str = "", user: str = "", owner: str = "", location: str = "", person: str = "", date: str | None = None,
          note: str = "", handoff: str = "", multi: bool = False) -> int:
    """领用（从仓库）或消耗（优先现场和项目专用）。成本计入项目；使用公司和所有者可以不同，所有权不变。"""
    pj = master.named(db, "project", project) if project else None
    use = master.named(db, "company", user) if user else db.get("company", pj["company_id"]) if pj and pj["company_id"] else None
    if not pj and not use and not person:
        raise StockError(f"{kind}要写用在哪：--project 项目、--user 使用公司或 --person 领用人")
    if not lines:
        raise StockError("没有要出库的物品，用 --line 物品=…,数量=…")
    doc = db.doc(kind, date, note, f"handoff:{handoff}" if handoff else None, f"{kind} → {pj['name'] if pj else use['name'] if use else person}")
    own = master.named(db, "company", owner) if owner else None
    loc = master.location(db, location) if location else None
    total, unknown = 0, 0
    for x in lines:
        it, got = picked(db, x, pj["id"] if pj else None, use["id"] if use else None, own, loc, site=kind == "消耗" or bool(loc), multi=multi)
        if pj:
            use_reserved(db, doc, pj["id"], got)
        for s, n in got:
            v = worth(db, s, n)
            post(db, doc, kind, s["id"], -n, None if v is None else -v, project=pj["id"] if pj else None, user=use["id"] if use else None, person=person)
            total, unknown = total + (v or 0), unknown + (v is None)
            rest = f"，这段剩 {q(s['qty'] - n)}" if s["segment"] else ""
            db.say(f"{title(it)} {fmt(db, it, n)}  批次 {s['batch']}{'  ' + s['serial'] if s['serial'] else ''}{'  ' + s['code'] if s['segment'] else ''}"
                   f"  {s['location']}  成本 {base.m(v)}{rest}")
            if use and use["id"] != s["owner_id"]:
                db.warn(f"跨公司使用：{s['owner']} 的 {title(it)} 给 {use['name']} 用，所有权没有自动变更")
    db.say(f"成本合计 {base.partial(total, unknown)}" + (f"，{unknown} 项价格未知" if unknown else ""))
    db.data["成本"] = base.partial(total, unknown)
    guard(db)
    return doc


def effective(db: Db, move: sqlite3.Row) -> tuple[int, int | None, int, int]:
    """一条出库流水：（数量，补价后的成本，已退数量，已退成本）。"""
    back = db.one("SELECT ifnull(sum(m.qty),0) n, ifnull(sum(m.value),0) v FROM move m JOIN doc d ON d.id=m.doc_id WHERE m.src_id=? AND m.kind='退库' AND d.status='有效' AND d.reverses IS NULL", move["id"])
    fix = db.one("SELECT count(*) n, sum(m.value) v FROM move m JOIN doc d ON d.id=m.doc_id WHERE m.src_id=? AND m.kind='改价' AND d.status='有效' AND d.reverses IS NULL", move["id"])
    value = None if move["value"] is None and not fix["n"] else -((move["value"] or 0) + (fix["v"] or 0))
    return -move["qty"], value, back["n"], back["v"]


def give_back(db: Db, no: str, lines: list[dict], location: str = "", cond: str = "良品", date: str | None = None, note: str = "", handoff: str = "", keeper: str = "") -> int:
    """退库：只能退原单领走的，超过就拒绝；成本按原单的成本退回，余料继承原批次，每段单独一段。"""
    src = db.find_doc(no, ("领用", "消耗", "直发"))
    loc = master.location(db, location)
    doc = db.doc("退库", date, note, f"handoff:{handoff}" if handoff else None, f"退库 ← {src['no']}")
    db.depend(doc, src["id"])
    moves = [m for m in db.all("SELECT * FROM move WHERE doc_id=? AND kind IN ('领用','消耗') ORDER BY id DESC", src["id"])]
    if not lines:
        raise StockError("要写退什么：--line 物品=…,数量=…")
    for x in lines:
        it = master.item(db, x.get("物品", ""), active=False)
        serials = [n for n in (x.get("序列号") or "").replace("；", ";").split(";") if n]
        pool = [m for m in moves if m["item_id"] == it["id"]]
        if not pool:
            raise StockError(f"{src['no']} 没有领过 {title(it)}")
        if x.get("批次"):
            pool = [m for m in pool if db.get("batch", m["batch_id"])["code"] == x["批次"].upper()]
        if it["tracking"] == "序列号":
            by = {db.get("stock", m["stock_id"])["serial"]: m for m in pool}
            if not serials or set(serials) - set(by) or len(set(serials)) != len(serials):
                raise StockError(f"请用 序列号= 写明退哪几台；{src['no']} 领走的：{'、'.join(by)}")
            if x.get("数量") and master.quantity(db, it, x["数量"])[0] != len(serials) * base.QTY:
                raise StockError("数量和序列号个数不一致")
            parts = [(by[n], base.QTY) for n in serials]
        else:
            # 分段物品可写 数量=20;15，每段单独退回
            parts = []
            used: dict[int, int] = {}
            for text in (x.get("数量") or "").replace("；", ";").split(";"):
                need, *_ = master.quantity(db, it, text)
                if it["tracking"] == "分段":  # 一段余料来自同一条流水
                    fit = [m for m in pool if effective(db, m)[0] - effective(db, m)[2] - used.get(m["id"], 0) >= need]
                    if not fit:
                        raise StockError(f"退回的这段 {fmt(db, it, need)} 超过 {src['no']} 任何一段还没退的长度")
                    parts.append((fit[0], need))
                    used[fit[0]["id"]] = used.get(fit[0]["id"], 0) + need
                    continue
                for m in pool:
                    n = min(need, effective(db, m)[0] - effective(db, m)[2] - used.get(m["id"], 0))
                    if n > 0:
                        parts.append((m, n))
                        used[m["id"]] = used.get(m["id"], 0) + n
                        need -= n
                if need:
                    raise StockError(f"超退：{title(it)} 在 {src['no']} 里没退的比要退的少 {fmt(db, it, need)}")
        for m, n in parts:
            took, value, back, back_value = effective(db, m)
            if back + n > took:
                raise StockError(f"超退：{title(it)} 这一笔领了 {q(took)}，已退 {q(back)}，不能再退 {q(n)}")
            v = None if value is None else div(value * (back + n), took) - back_value
            old, batch = db.get("stock", m["stock_id"]), db.get("batch", m["batch_id"])
            if old["serial"]:
                db.update(doc, "stock", old["id"], location_id=loc["id"], cond=cond, keeper=keeper, project_id=None, ref_id=None)
                pk = old["id"]
            else:
                pk = place(db, batch, m["owner_id"], loc["id"], keeper, None, cond, segment=n if old["segment"] else 0, parent=old["id"] if old["segment"] else None)
            post(db, doc, "退库", pk, n, v, project=m["project_id"], user=m["user_id"], src=m["id"])
            db.say(f"退回 {title(it)} {fmt(db, it, n)} 到 {loc['name']}  批次 {batch['code']}{'  ' + old['serial'] if old['serial'] else ''}  成本 {base.m(v)}{'' if cond == '良品' else '  ' + cond}")
    return doc


# ── 移动、借还 ──

def transfer(db: Db, lines: list[dict], to: str, owner: str = "", location: str = "", keeper: str = "", project: str = "", transit: bool = False, expect: str | None = None,
             date: str | None = None, note: str = "", multi: bool = False) -> int:
    """调拨：换位置、保管人或指定给项目；所有权和成本不变。transit 时先进在途，到货再入位。"""
    dest = master.location(db, to, default=False) if to else None
    pj = master.named(db, "project", project) if project else None
    if not dest:
        raise StockError("要写调到哪里：--to 位置")
    if dest["kind"] == "现场" and not pj:
        raise StockError("调到现场要写 --project，说明是哪个项目的")
    if transit and pj and dest["kind"] != "现场":
        raise StockError("在途调拨只把项目用于现场；先到货，再指定给项目")
    doc = db.doc("调拨", date, note, summary=f"调拨 → {dest['name']}{'（在途）' if transit else ''}")
    if transit:
        db.insert("transit", id=doc, location_id=dest["id"], keeper=keeper or dest["keeper"], expect=base.day(expect, "预计到货"))
    own, loc = master.named(db, "company", owner) if owner else None, master.location(db, location) if location else None
    for x in lines:
        it, got = picked(db, x, pj["id"] if pj else None, None, own, loc, site=bool(loc), multi=multi)
        if pj:
            use_reserved(db, doc, pj["id"], got)
        for s, n in got:
            if transit:
                shift(db, doc, "调拨", s, n, location_id=master.virtual(db, "在途"), keeper=keeper or dest["keeper"], project_id=pj["id"] if pj else None, ref_id=doc)
            else:
                shift(db, doc, "调拨", s, n, location_id=dest["id"], keeper=keeper or dest["keeper"], project_id=pj["id"] if pj else None, ref_id=None)
            db.say(f"{title(it)} {fmt(db, it, n)}  {s['location']} → {dest['name']}{'（在途）' if transit else ''}  所有者仍是 {s['owner']}")
    guard(db)
    return doc


def arrive(db: Db, no: str, date: str | None = None, note: str = "") -> int:
    """在途调拨到货：全部入到目的位置。损坏或短少到货后再用质检、盘点处理。"""
    src = db.find_doc(no, ("调拨",))
    t = db.one("SELECT * FROM transit WHERE id=?", src["id"])
    rows = db.all(row_sql("s.ref_id=? AND s.qty>0 AND l.kind='在途'"), src["id"])
    if not t or not rows:
        raise StockError(f"{src['no']} 没有在途的物品")
    doc = db.doc("到货", date, note, summary=f"到货 ← {src['no']}")
    db.depend(doc, src["id"])
    for s in rows:
        shift(db, doc, "到货", s, s["qty"], location_id=t["location_id"], keeper=t["keeper"], ref_id=None)
        db.say(f"{title(s)} {fmt(db, s, s['qty'])} 到 {db.get('location', t['location_id'])['name']}")
    return doc


def lend(db: Db, lines: list[dict], borrower: str, company: str = "", project: str = "", due: str | None = None, owner: str = "", location: str = "", date: str | None = None,
         note: str = "", multi: bool = False) -> int:
    """借出：仍是所有者的资产，成本不变；到期提醒。"""
    if not borrower:
        raise StockError("要写借给谁：--person 借用人")
    com = master.named(db, "company", company) if company else None
    pj = master.named(db, "project", project) if project else None
    doc = db.doc("借出", date, note, summary=f"借出 → {borrower}")
    db.insert("loan", id=doc, borrower=borrower, company_id=com["id"] if com else None, due=base.day(due, "应还日期"))
    own, loc = master.named(db, "company", owner) if owner else None, master.location(db, location) if location else None
    for x in lines:
        it, got = picked(db, x, pj["id"] if pj else None, None, own, loc, site=bool(loc), multi=multi)
        for s, n in got:
            shift(db, doc, "借出", s, n, location_id=master.virtual(db, "借出"), keeper=borrower, project_id=s["project_id"], ref_id=doc)
            db.say(f"借出 {title(it)} {fmt(db, it, n)}{'  ' + s['serial'] if s['serial'] else ''} 给 {borrower}，所有者仍是 {s['owner']}")
    guard(db)
    return doc


def returned(db: Db, no: str, lines: list[dict], location: str = "", cond: str = "良品", date: str | None = None, note: str = "") -> int:
    """归还：不写物品时全部归还；不能超过还没还的。"""
    src, loc = db.find_doc(no, ("借出",)), master.location(db, location)
    rows = db.all(row_sql("s.ref_id=? AND s.qty>0 AND l.kind='借出'") + " ORDER BY s.id", src["id"])
    if not rows:
        raise StockError(f"{src['no']} 已全部归还")
    doc = db.doc("归还", date, note, summary=f"归还 ← {src['no']}")
    db.depend(doc, src["id"])
    if not lines:
        got = [(s, s["qty"]) for s in rows]
    else:
        got = []
        for x in lines:
            it = master.item(db, x.get("物品", ""), active=False)
            mine = [s for s in rows if s["item_id"] == it["id"] and x.get("批次", "").upper() in ("", s["batch"])]
            serials = [n for n in (x.get("序列号") or "").replace("；", ";").split(";") if n]
            n = x.get("数量") or str(len(serials) or "")
            if not mine:
                raise StockError(f"{src['no']} 没有借出 {title(it)}，或已还清")
            got += choose(db, it, mine, master.quantity(db, it, n)[0], serials, multi=True)
    for s, n in got:
        shift(db, doc, "归还", s, n, location_id=loc["id"], keeper=loc["keeper"], cond=cond, ref_id=None)
        db.say(f"归还 {title(s)} {fmt(db, s, n)}{'  ' + s['serial'] if s['serial'] else ''} 到 {loc['name']}")
    return doc


def scrap(db: Db, lines: list[dict], reason: str, owner: str = "", location: str = "", cond: str = "良品", date: str | None = None, multi: bool = False) -> int:
    if not reason:
        raise StockError("报废要写原因：--note 原因")
    doc = db.doc("报废", date, reason, summary=f"报废：{reason}")
    own, loc = master.named(db, "company", owner) if owner else None, master.location(db, location) if location else None
    for x in lines:
        it, got = picked(db, x, None, None, own, loc, site=bool(loc), cond=cond, multi=multi)
        for s, n in got:
            v = worth(db, s, n)
            post(db, doc, "报废", s["id"], -n, None if v is None else -v)
            db.say(f"报废 {title(it)} {fmt(db, it, n)}  {s['location']}  损失 {base.m(v)}")
    guard(db)
    return doc


def inspect(db: Db, lines: list[dict], result: str, source: str = "待检", location: str = "", date: str | None = None, note: str = "") -> int:
    """质检：把待检的改成良品或损坏，也可把良品改成损坏。"""
    if source == result:
        raise StockError(f"已经是{result}")
    doc = db.doc("质检", date, note, summary=f"质检：{source} → {result}")
    loc = master.location(db, location) if location else None
    for x in lines:
        it, got = picked(db, x, None, None, None, loc, site=bool(loc), cond=source, multi=True)
        for s, n in got:
            shift(db, doc, "质检", s, n, cond=result)
            db.say(f"{title(it)} {fmt(db, it, n)}  {source} → {result}")
    guard(db)
    return doc


# ── 期初、盘点 ──

def opening(db: Db, lines: list[dict], owner: str = "", location: str = "", date: str | None = None, note: str = "", source: str | None = None) -> int:
    """期初和其他来源直接入库（含客户提供）。没写金额就是未知，暂估要标明。"""
    if not lines:
        raise StockError("没有要入库的物品")
    doc = db.doc("期初", date, note, source, f"期初入库 {len(lines)} 项")
    when = db.get("doc", doc)["date"]
    for x in lines:
        it = master.item(db, x.get("物品", ""))
        own = master.company(db, x.get("所有者") or owner, "所有者")
        loc = master.location(db, x.get("位置") or location)
        pj = master.named(db, "project", x["项目"]) if x.get("项目") else None
        if loc["kind"] == "现场" and not pj:
            raise StockError("放在现场的物品要写项目")
        serials = [n for n in (x.get("序列号") or "").replace("；", ";").split(";") if n]
        qty, pack, factor = master.quantity(db, it, x.get("数量") or str(len(serials) or ""))
        price = base.price(x.get("单价"))
        value = base.amount(qty * base.QTY // factor if factor else qty, price)  # 数量按箱写时，单价也是每箱的
        if not factor and not x.get("分段"):
            pack, factor = master.natural_pack(db, it, qty)
        kind, est = "期初", x.get("暂估") in ("是", "1", "true", "暂估")
        if own["kind"] == "客户":
            if price:
                raise StockError(f"「{own['name']}」是客户：客户提供的物品不计采购支出，不写单价")
            kind, value = "客户提供", 0
        if est and value is None:
            raise StockError("暂估要写单价")
        batch = new_batch(db, doc, it, qty, value, kind, x.get("入库日期") and base.day(x["入库日期"]) or when, lot=x.get("批号", ""), estimated=est, pack=pack, factor=factor,
                          supplier=master.named(db, "supplier", x["供应商"])["id"] if x.get("供应商") else None)
        segs = [base.number(n) for n in (x.get("分段") or "").replace("；", ";").split(";") if n]
        fill(db, doc, "期初", batch, [{"qty": qty, "owner": own["id"], "location": loc["id"], "keeper": x.get("保管人") or loc["keeper"], "project": pj["id"] if pj else None,
                                       "serials": serials, "segments": segs}])
        db.say(f"{kind} {title(it)} {fmt(db, it, qty)} 到 {loc['name']}（{own['name']}的）  批次 {batch['code']}  金额 {base.m(value)}{'（暂估）' if est else ''}")
    return doc


def count(db: Db, entries: list[dict], note: str = "", source: str | None = None, date: str | None = None) -> int:
    """盘点：entries 每项 stock（行 id）、book（盘点时的账面数）、actual。账面之后变过的是冲突，不覆盖。盘盈另立批次，成本按同批单价。"""
    doc = db.doc("盘点", date, note, source, "")
    diff, when = 0, db.get("doc", doc)["date"]
    for x in entries:
        s = row(db, x["stock"])
        if s["qty"] != x["book"]:
            raise Conflict(f"{title(s)}（{s['code']}）账面在盘点期间变过：{q(x['book'])} → {q(s['qty'])}，请重新导出这一行再盘")
        if x["actual"] < 0:
            raise StockError(f"{s['code']} 的实盘数不能是负数")
        db.insert("count_line", doc_id=doc, stock_id=s["id"], book=x["book"], actual=x["actual"])
        d = x["actual"] - x["book"]
        if not d:
            continue
        diff += 1
        if d < 0:
            v = worth(db, s, -d)
            post(db, doc, "盘亏", s["id"], d, None if v is None else -v)
        else:
            if s["serial"]:
                raise StockError(f"{s['code']} 是一台有序列号的设备，多出来的请用 stock inventory add 写明序列号")
            it = db.get("item", s["item_id"])
            v = None if s["bvalue"] is None else worth(db, s) if not s["qty"] else div(worth(db, s) * d, s["qty"])
            if s["bvalue"] is not None and not s["qty"]:
                old = db.get("batch", s["batch_id"])
                v = div(old["value"] * d, old["qty"])
            b = new_batch(db, doc, it, d, v, "盘盈", when, supplier=s["supplier_id"], lot=s["lot"], estimated=v is not None)
            fill(db, doc, "盘盈", b, [{"qty": d, "owner": s["owner_id"], "location": s["location_id"], "keeper": s["keeper"], "project": s["project_id"], "cond": s["cond"]}])
        db.say(f"{title(s)}  {s['location']}  {s['code']}  账面 {q(x['book'])}，实盘 {q(x['actual'])}，{'盘盈' if d > 0 else '盘亏'} {fmt(db, s, abs(d))}（{base.m(v)}）")
    db.summary(doc, f"盘点 {len(entries)} 行，差异 {diff} 行")
    db.say(f"盘点 {len(entries)} 行，差异 {diff} 行")
    guard(db, strict=False)
    return doc


def adjust(db: Db, code: str, actual: str, reason: str, date: str | None = None) -> int:
    """单行差异调整：等于只盘这一行。"""
    if not reason:
        raise StockError("调整要写原因：--note 原因")
    s = db.one("SELECT * FROM stock WHERE code=?", code.removeprefix("stock:seg:").upper())
    if not s:
        raise StockError(f"没有库存行 {code}；用 stock list 库存 查")
    return count(db, [{"stock": s["id"], "book": s["qty"], "actual": base.number(actual)}], reason, date=date)


# ── 改价 ──

def reprice(db: Db, doc: int, batch: sqlite3.Row, value: int, estimated: bool = False) -> None:
    """批次金额改成 value：还在库的改现存成本，已领用的补差到原来的项目，已退供应商的不动。"""
    it = db.get("item", batch["item_id"])
    was = batch["value"]
    if was == value and batch["estimated"] == int(estimated):
        raise StockError(f"{batch['code']} 的金额没有变化")
    pooled = it["costing"] == "加权"
    parts = [("stock", s, s["qty"], s["value"]) for s in db.all("SELECT * FROM stock WHERE batch_id=? AND qty>0", batch["id"])]
    for m in db.all(f"SELECT m.* FROM move m JOIN doc d ON d.id=m.doc_id WHERE m.batch_id=? AND m.kind IN {OUT} AND m.qty<0 AND d.status='有效' ORDER BY m.id", batch["id"]):
        took, cost, back, back_value = effective(db, m)
        if took > back:
            parts.append(("move", m, took - back, None if cost is None else cost - back_value))
            db.depend(doc, m["doc_id"])
    left = sum(x[2] for x in parts)
    db.update(doc, "batch", batch["id"], value=value, estimated=int(estimated))
    if not left:
        return
    share = base.split(div(value * left, batch["qty"]), [x[2] for x in parts])
    if pooled and was is not None:  # 已知价的加权批次：只把差额按数量分给在库和已领用的
        delta = base.split(div(value * left, batch["qty"]) - div(was * left, batch["qty"]), [x[2] for x in parts])
    for n, (kind, x, qty, old) in enumerate(parts):
        if kind == "stock":
            d = delta[n] if pooled and was is not None else share[n] - (old or 0)
            if pooled:
                to_pool(db, x["item_id"], x["owner_id"], qty if was is None else 0, d)
            else:
                db.con.execute("UPDATE stock SET value=? WHERE id=?", (share[n], x["id"]))
            db.insert("move", doc_id=doc, kind="改价", stock_id=x["id"], item_id=it["id"], batch_id=batch["id"], owner_id=x["owner_id"], location_id=x["location_id"],
                      qty=0, value=d, pooled=int(pooled))
        else:
            d = delta[n] if pooled and was is not None else share[n] - (old or 0)
            db.insert("move", doc_id=doc, kind="改价", stock_id=x["stock_id"], item_id=it["id"], batch_id=batch["id"], owner_id=x["owner_id"], location_id=x["location_id"],
                      qty=0, value=-d, project_id=x["project_id"], user_id=x["user_id"], src_id=x["id"])
    db.say(f"{title(it)} 批次 {batch['code']} 金额 {base.m(was)} → {base.m(value)}{'（暂估）' if estimated else ''}；已领用的差额补到原来的项目")


def audit(db: Db) -> list[str]:
    """账实自检：现存等于流水合计，成本池等于池内流水，预留不超过现存。返回问题，空的就是没有问题。"""
    bad = [f"{x['code']} 数量 {q(x['qty'])} 和流水 {q(x['n'])} 不一致" for x in
           db.all("SELECT s.code, s.qty, ifnull(sum(m.qty),0) n FROM stock s LEFT JOIN move m ON m.stock_id=s.id GROUP BY s.id HAVING s.qty<>n")]
    bad += [f"批次 {x['code']} 在库金额 {base.m(x['v'])} 和流水 {base.m(x['n'])} 不一致" for x in db.all("""SELECT * FROM (SELECT b.code,
        (SELECT ifnull(sum(value),0) FROM stock WHERE batch_id=b.id) v,
        (SELECT ifnull(sum(CASE WHEN m.kind='改价' AND m.src_id IS NOT NULL THEN 0 ELSE m.value END),0) FROM move m WHERE m.batch_id=b.id) n
        FROM batch b JOIN item i ON i.id=b.item_id WHERE i.costing<>'加权' AND b.value IS NOT NULL) WHERE v<>n""")]
    bad += [f"{x['code']} 的成本池和流水不一致" for x in db.all("""SELECT i.code, p.qty, p.value, (SELECT ifnull(sum(s.qty),0) FROM stock s JOIN batch b ON b.id=s.batch_id
        WHERE s.item_id=p.item_id AND s.owner_id=p.owner_id AND b.value IS NOT NULL) q, (SELECT ifnull(sum(m.value),0) FROM move m WHERE m.item_id=p.item_id
        AND m.owner_id=p.owner_id AND m.pooled=1) v FROM pool p JOIN item i ON i.id=p.item_id""") if x["qty"] != x["q"] or x["value"] != x["v"]]
    for x in db.all("SELECT DISTINCT item_id, owner_id FROM resv"):
        if reserved(db, x["item_id"], x["owner_id"]) and free(db, x["item_id"], x["owner_id"]) < 0:
            bad.append(f"{title(db.get('item', x['item_id']))} 的预留超过现存")
    for no in db.all("SELECT d.no FROM doc d WHERE d.status='已冲销' AND NOT EXISTS(SELECT 1 FROM doc r WHERE r.reverses=d.id)"):
        bad.append(f"{no['no']} 已冲销但没有冲销单")
    return bad
