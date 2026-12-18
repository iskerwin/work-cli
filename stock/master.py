"""资料：公司、位置、项目、供应商、物品。按编号、条码、名称查找，认不准时报出候选，不猜。"""
from __future__ import annotations

import re
import sqlite3

from . import base
from .base import Conflict, StockError
from .db import Db

USABLE = ("仓库", "办公室", "个人")  # 可以领用、可以预留的位置
TRACKING = {"数量": "只记数量，先进先出", "批次": "按批次管理，领用时列出批次", "分段": "线缆等按段管理，记每段余长", "序列号": "逐台管理，每台一个序列号"}
COSTING = {"逐台": "每台实际进价（配合序列号）", "批次": "按所属批次的实际进价", "加权": "移动加权平均，适合普通材料", "原价": "工具按购入原价，借还不变"}
LOCATION = {"仓库": "公司仓库", "办公室": "办公室存放", "个人": "个人保管", "现场": "项目现场，不参与其他项目领用"}
COMPANY = {"本公司": "自己的公司，可采购、付款和持有", "客户": "客户提供的物品归客户所有"}
TERMS = {"现款": "货到或下单即付", "账期": "按天数计算应付日", "月结": "次月起按天数计算应付日", "预付": "先付款后发货"}
STATUS = {"启用": "正常使用", "停用": "保留历史，新单据不能选"}
# 字段 → （列名，说明，固定取值，取值方式）
FIELDS: dict[str, dict[str, tuple]] = {
    "item": {"名称": ("name", "物品名称", None, str), "分类": ("category", "物品分类（如 线缆、工具）", None, str), "规格": ("spec", "规格", None, str),
             "品牌": ("brand", "品牌", None, str), "型号": ("model", "型号", None, str), "单位": ("unit", "基本单位（如 米、台）", None, str),
             "管理": ("tracking", "库存管理方式", TRACKING, str), "成本": ("costing", "成本计算方式", COSTING, str), "最低库存": ("min_qty", "低于此数量时提醒", None, base.number),
             "质保": ("warranty", "质保月数", None, int), "供应商": ("supplier_id", "默认供应商", None, "supplier"), "参考价": ("ref_price", "含税参考单价", None, base.price),
             "备注": ("note", "其他说明", None, str), "状态": ("status", "是否使用", STATUS, str)},
    "supplier": {"名称": ("name", "供应商全称", None, str), "联系人": ("contact", "联系人姓名", None, str), "电话": ("phone", "联系电话", None, str),
                 "结算": ("terms", "结算方式", TERMS, str), "账期": ("days", "账期天数", None, int), "收款账户": ("account", "收款账户的引用（不存密码）", None, str),
                 "供货": ("supplies", "供货范围", None, str), "备注": ("note", "其他说明", None, str), "状态": ("status", "是否使用", STATUS, str)},
    "company": {"名称": ("name", "公司名称", None, str), "类型": ("kind", "公司类型", COMPANY, str), "备注": ("note", "其他说明", None, str),
                "状态": ("status", "是否使用", STATUS, str)},
    "location": {"名称": ("name", "位置名称", None, str), "类型": ("kind", "位置类型", LOCATION, str), "公司": ("company_id", "所属公司", None, "company"),
                 "保管人": ("keeper", "默认保管人", None, str), "备注": ("note", "其他说明", None, str), "状态": ("status", "是否使用", STATUS, str)},
    "project": {"名称": ("name", "项目名称", None, str), "公司": ("company_id", "所属公司", None, "company"), "来源": ("source", "项目文件夹或编号", None, str),
                "备注": ("note", "其他说明", None, str), "状态": ("status", "是否使用", STATUS, str)},
}
LABEL = {"item": "物品", "supplier": "供应商", "company": "公司", "location": "位置", "project": "项目"}


def describe(table: str) -> dict[str, str]:
    return {k: v[1] for k, v in FIELDS[table].items()}


def title(it) -> str:
    """物品的完整叫法：名称 品牌 型号 规格。"""
    return " ".join(x for x in (it["name"], it["brand"], it["model"], it["spec"]) if x)


def _convert(db: Db, table: str, values: dict[str, str]) -> dict:
    out = {}
    for k, v in values.items():
        if k not in FIELDS[table]:
            raise StockError(f"{LABEL[table]}没有字段「{k}」，可用：{'、'.join(FIELDS[table])}")
        column, _, words, how = FIELDS[table][k]
        v = str(v).strip()
        if words and v not in words:
            raise StockError(f"{k}「{v}」不对，可用：{'、'.join(words)}")
        if isinstance(how, str):
            out[column] = named(db, how, v)["id"] if v else None
        elif how is int:
            if v and not v.isdigit():
                raise StockError(f"{k}「{v}」要写整数")
            out[column] = int(v or 0)
        elif how is base.number:
            out[column] = base.number(v, k) if v else 0
        else:
            out[column] = how(v)
    if "name" in out and not out["name"]:
        raise StockError("名称不能空")
    if out.get("account") and re.search(r"密码|口令|password", out["account"], re.I):
        raise StockError("收款账户只写引用（如 vault:某供应商对公户 或 尾号 1234），不存密码")
    return out


def named(db: Db, table: str, text: str, active: bool = True) -> sqlite3.Row:
    """按名称找公司、位置、项目、供应商；写一部分时要唯一。"""
    text = (text or "").strip()
    row = db.one(f"SELECT * FROM {table} WHERE name=?", text)
    if not row:
        got = [x for x in db.all(f"SELECT * FROM {table} ORDER BY name") if text and text in x["name"]]
        if len(got) != 1:
            what = LABEL[table]
            how = {"supplier": f"stock supplier add {text}", "item": ""}.get(table) or f"stock config {table} {text}"
            raise StockError(f"没有{what}「{text}」；先添加：{how}" if not got else f"「{text}」对得上多个{what}：" + "、".join(x["name"] for x in got[:8]))
        row = got[0]
    if active and row["status"] != "启用":
        raise StockError(f"{LABEL[table]}「{row['name']}」已停用")
    return row


def company(db: Db, text: str | None, what: str = "公司", own: bool = False) -> sqlite3.Row:
    """没写时用默认公司；只有一家本公司时就是它。"""
    text = text or db.setting("默认公司")
    if not text:
        got = db.all("SELECT * FROM company WHERE kind='本公司' AND status='启用'")
        if len(got) != 1:
            raise StockError(f"要写{what}" + ("；还没有公司，先 stock config company <名称>" if not got else f"：{'、'.join(x['name'] for x in got)}；或设默认：stock config set 默认公司 <名称>"))
        return got[0]
    row = named(db, "company", text)
    if own and row["kind"] != "本公司":
        raise StockError(f"{what}「{row['name']}」是客户，这里要写自己的公司")
    return row


def location(db: Db, text: str | None, default: bool = True) -> sqlite3.Row:
    text = text or (db.setting("默认位置") if default else "")
    if not text:
        got = db.all("SELECT * FROM location WHERE kind='仓库' AND status='启用'")
        if len(got) != 1:
            raise StockError("要写位置" + ("；还没有仓库，先 stock config location <名称>" if not got else f"：{'、'.join(x['name'] for x in got)}；或设默认：stock config set 默认位置 <名称>"))
        return got[0]
    row = named(db, "location", text)
    if row["kind"] in ("在途", "借出"):
        raise StockError(f"「{row['name']}」由借出和在途调拨自动使用，不能直接指定")
    return row


def virtual(db: Db, kind: str) -> int:
    """在途、借出这两个内部位置，用到时才建。"""
    return db.val("SELECT id FROM location WHERE kind=?", kind) or db.insert("location", name=f"（{kind}）", kind=kind)


def item(db: Db, text: str, active: bool = True) -> sqlite3.Row:
    """按编号、条码、二维码内容、名称、型号找物品。"""
    text = (text or "").strip()
    if not text:
        raise StockError("要写物品")
    text = re.sub(r"^stock:item:", "", text)
    row = db.one("SELECT * FROM item WHERE code=?", text.upper()) or db.one("SELECT i.* FROM item i JOIN barcode b ON b.item_id=i.id WHERE b.code=?", text)
    if not row and (m := re.fullmatch(r"stock:seg:(.+)", text)):
        row = db.one("SELECT i.* FROM item i JOIN stock s ON s.item_id=i.id WHERE s.code=?", m[1])
    if not row:
        every = db.all("SELECT * FROM item ORDER BY code")
        got = [x for x in every if text in (x["name"], x["model"], title(x))] or \
              [x for x in every if all(w.lower() in title(x).lower() for w in text.split())]
        live = [x for x in got if x["status"] == "启用"]
        got = live or got
        if len(got) != 1:
            raise StockError(f"没有物品「{text}」；先添加：stock item add {text}" if not got else
                             f"「{text}」对得上 {len(got)} 种物品，请写编号：" + "、".join(f"{x['code']} {title(x)}" for x in got[:8]))
        row = got[0]
    if active and row["status"] != "启用":
        raise StockError(f"物品 {row['code']} {title(row)} 已停用")
    return row


def add(db: Db, table: str, values: dict[str, str], codes: list[str] | None = None, packs: list[str] | None = None, doc: int | None = None) -> int:
    got = _convert(db, table, values)
    if not got.get("name"):
        raise StockError("要写名称")
    if table == "item":
        if not got.get("unit"):
            raise StockError("要写单位（如 单位=米）")
        got.setdefault("tracking", "数量")
        got.setdefault("costing", {"数量": "加权", "序列号": "逐台"}.get(got["tracking"], "批次"))
        _fits(got["tracking"], got["costing"])
        for k in ("spec", "brand", "model"):
            got.setdefault(k, "")
        if old := db.one("SELECT code FROM item WHERE name=? AND spec=? AND brand=? AND model=?", got["name"], got["spec"], got["brand"], got["model"]):
            raise Conflict(f"已有相同的物品 {old['code']}")
        got["code"] = db.number("WL", "item", "code")
    elif db.val(f"SELECT 1 FROM {table} WHERE name=?", got["name"]):
        raise Conflict(f"已有{LABEL[table]}「{got['name']}」")
    if table in ("company", "location"):
        got.setdefault("kind", "本公司" if table == "company" else "仓库")
    doc = doc or db.doc("资料", summary=f"新增{LABEL[table]} {got['name']}")
    pk = db.insert(table, doc, **got)
    db.say(f"新增{LABEL[table]} {got.get('code', '')} {title(db.get('item', pk)) if table == 'item' else got['name']}".replace("  ", " "))
    _extras(db, doc, pk, codes, packs)
    return pk


def _fits(tracking: str, costing: str) -> None:
    if costing == "逐台" and tracking != "序列号":
        raise StockError("成本按逐台计算时，管理要用 序列号")
    if costing == "加权" and tracking in ("分段", "序列号"):
        raise StockError(f"按{tracking}管理的物品不能用加权成本：余料要继承原批次，逐台要用实际进价")


def _extras(db: Db, doc: int, pk: int, codes, packs) -> None:
    for c in codes or []:
        c = c.strip()
        if owner := db.one("SELECT i.* FROM barcode b JOIN item i ON i.id=b.item_id WHERE b.code=?", c):
            if owner["id"] == pk:
                continue
            raise Conflict(f"条码 {c} 已属于 {owner['code']} {title(owner)}")
        db.insert("barcode", doc, code=c, item_id=pk)
        db.say(f"  条码 {c}")
    for t in packs or []:
        name, eq, factor = t.partition("=")
        name, factor = name.strip(), base.number(factor, "换算") if eq else 0
        unit = db.get("item", pk)["unit"]
        if not name or factor <= 0 or re.search(r"[\d.]", name) or name == unit:
            raise StockError(f"包装「{t}」要写成 包装名=多少{unit}（如 箱=305）")
        if old := db.one("SELECT * FROM pack WHERE item_id=? AND name=?", pk, name):
            db.update(doc, "pack", old["id"], factor=factor)
        else:
            db.insert("pack", doc, item_id=pk, name=name, factor=factor)
        db.say(f"  1 {name} = {base.q(factor)} {unit}（已入库批次的换算不变）")


def edit(db: Db, table: str, row: sqlite3.Row, values: dict[str, str], codes=None, packs=None, version: int | None = None, doc: int | None = None) -> bool:
    """修改资料；给了版本号时，别人先改过就停下。"""
    if version is not None and version != row["version"]:
        raise Conflict(f"{LABEL[table]}「{row['name']}」已被改过（版本 {version} → {row['version']}），请重新查看后再改")
    got = _convert(db, table, values)
    if table == "item":
        used = db.val("SELECT 1 FROM batch WHERE item_id=?", row["id"])
        for k, what in (("unit", "单位"), ("tracking", "管理"), ("costing", "成本")):
            if used and k in got and got[k] != row[k]:
                raise StockError(f"{row['code']} 已有库存记录，不能改{what}；新建一个物品，把旧的停用")
        _fits(got.get("tracking", row["tracking"]), got.get("costing", row["costing"]))
    if got.get("status") == "停用" and table == "item" and db.val("SELECT 1 FROM stock WHERE item_id=? AND qty>0", row["id"]):
        raise StockError(f"{row['code']} 还有库存，不能停用")
    if got.get("status") == "停用" and table == "location" and db.val("SELECT 1 FROM stock WHERE location_id=? AND qty>0", row["id"]):
        raise StockError(f"「{row['name']}」还有库存，不能停用")
    if "kind" in got and got["kind"] != row["kind"] and table in ("company", "location") and db.val(
            f"SELECT 1 FROM stock WHERE {'owner_id' if table == 'company' else 'location_id'}=?", row["id"]):
        raise StockError(f"「{row['name']}」已有库存记录，不能改类型")
    doc = doc or db.doc("资料", summary=f"修改{LABEL[table]} {row['name']}")
    changed = db.update(doc, table, row["id"], **got)
    if changed:
        db.say(f"修改{LABEL[table]}「{row['name']}」：" + "、".join(
            f"{k} {_word(db, table, k, row[FIELDS[table][k][0]]) or '空'} → {_word(db, table, k, got[FIELDS[table][k][0]]) or '空'}"
            for k in values if row[FIELDS[table][k][0]] != got[FIELDS[table][k][0]]))
    before = len(db.lines)
    if table == "item":
        _extras(db, doc, row["id"], codes, packs)
    return changed or len(db.lines) > before


def _word(db: Db, table: str, field: str, v) -> str:
    how = FIELDS[table][field][3]
    if v is None or v == "":
        return ""
    return db.get(how, v)["name"] if isinstance(how, str) else base.q(v) if how is base.number else base.p(v) if how is base.price else str(v)


def show(db: Db, table: str, row: sqlite3.Row) -> dict:
    """一行资料 → {字段: 文字}，含版本号。"""
    return ({"编号": row["code"]} if table == "item" else {}) | {k: _word(db, table, k, row[v[0]]) for k, v in FIELDS[table].items()} | {"版本": row["version"]}


def quantity(db: Db, it: sqlite3.Row, text: str, batch: sqlite3.Row | None = None) -> tuple[int, str, int | None]:
    """「5箱」「380米」「380」→（基本单位数量，包装名，每包装多少）；批次自己的换算优先。"""
    m = re.fullmatch(r"\s*(-?[\d.,]+)\s*(\D*?)\s*", str(text))
    if not m:
        raise StockError(f"数量「{text}」看不懂，写成 5箱 或 380{it['unit']}")
    n, unit = m[1], m[2].strip()
    if unit in ("", it["unit"]):
        got, name, factor = base.number(n), "", None
    else:
        factor = batch["factor"] if batch and batch["pack"] == unit else db.val("SELECT factor FROM pack WHERE item_id=? AND name=?", it["id"], unit)
        if not factor:
            known = [x["name"] for x in db.all("SELECT name FROM pack WHERE item_id=?", it["id"])]
            raise StockError(f"{title(it)} 没有单位「{unit}」，可用：{'、'.join([it['unit'], *known])}；添加换算：stock item edit {it['code']} --pack {unit}=<多少{it['unit']}>")
        whole = base.number(n) * factor
        if whole % base.QTY:
            raise StockError(f"{text} 换算后小数位太多")
        got, name = whole // base.QTY, unit
    if got <= 0:
        raise StockError(f"数量「{text}」要大于 0")
    if it["tracking"] == "序列号" and got % base.QTY:
        raise StockError(f"{title(it)} 按台管理，数量要是整数")
    return got, name, factor


def natural_pack(db: Db, it: sqlite3.Row, qty: int) -> tuple[str, int | None]:
    """分段物品按米写数量、又比整包装长时，按它唯一的包装分段：1525 米是 5 箱，不是一整根。"""
    packs = db.all("SELECT * FROM pack WHERE item_id=?", it["id"])
    return (packs[0]["name"], packs[0]["factor"]) if it["tracking"] == "分段" and len(packs) == 1 and qty > packs[0]["factor"] else ("", None)


def fmt(db: Db, it, qty: int) -> str:
    return f"{base.q(qty)} {it['unit']}"
