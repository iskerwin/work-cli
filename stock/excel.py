"""Excel 和 CSV：导出、模板、受控导入、盘点表。导出的文字都防公式注入，导入时还原。"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from . import base, buying, ledger, master, pricing
from .base import StockError, q
from .db import Db, sha256
from .master import title

RISK = ("=", "+", "-", "@", "\t", "\r", "\n")
NUMERIC = re.compile(r"-?\d{1,12}(\.\d{1,4})?")
MONEYISH = {"金额", "成本", "应付", "已付", "未付", "已开票", "未开票", "余额", "应付增加", "应付减少", "数量", "单价", "含税单价", "采购", "待退", "预付余额", "税额", "账面", "实盘", "差异", "合计", "物料成本", "单独费用",
            "净领用", "预留", "剩余", "可用", "全部", "实际成本", "预算", "差额", "需求", "实际领用", "未关联", "未还", "最低库存", "成本单价", "报价单价", "报价"}


def safe(v):
    """会被表格软件当成公式的文字前面加单引号。"""
    return "'" + v if isinstance(v, str) and v.startswith(RISK) else v


def unsafe(v):
    return v[1:] if isinstance(v, str) and len(v) > 1 and v[0] == "'" and v[1:].startswith(RISK) else v


def cell(column: str, v):
    """数量和金额写成数字，其余一律按文字（编号、条码不丢前导零）。"""
    if v is None:
        return ""
    if column in MONEYISH and isinstance(v, str) and NUMERIC.fullmatch(v):
        return float(v) if "." in v else int(v)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else safe(str(v))


def check_new(path: Path) -> Path:
    """能不能存成这个新文件；不动磁盘，预览也用它。"""
    path = path.expanduser()
    if path.exists():
        raise StockError(f"{path} 已存在，不覆盖；换个文件名")
    if path.suffix.lower() not in (".xlsx", ".csv"):
        raise StockError("导出文件要以 .xlsx 或 .csv 结尾")
    return path


def write(path: Path, rows: list[dict], name: str = "报表", columns: list[str] | None = None, hidden: tuple[str, ...] = ()) -> Path:
    path = check_new(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = columns or (list(rows[0]) if rows else ["没有记录"])
    data = [[cell(c, r.get(c)) for c in columns] for r in rows]
    if path.suffix.lower() == ".csv":
        buf = io.StringIO()
        csv.writer(buf).writerows([[safe(c) for c in columns], *data])
        with open(path, "x", encoding="utf-8-sig", newline="") as f:
            f.write(buf.getvalue())
        return path
    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\[\]:*?/\\]", " ", name)[:31]
    for r, line in enumerate([[safe(c) for c in columns], *data], 1):
        for c, v in enumerate(line, 1):
            x = ws.cell(r, c, v)
            if isinstance(v, str):
                x.data_type = "s"
                x.number_format = "@"
            x.alignment = Alignment(vertical="center")
            if r == 1:
                x.font = Font(bold=True)
    for n, c in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(n)].width = min(48, max([base.width(c), *(base.width(str(x[n - 1])) for x in data[:200])]) + 3)
        ws.column_dimensions[get_column_letter(n)].hidden = c in hidden
    ws.freeze_panes = "A2"
    with open(path, "xb") as f:
        wb.save(f)
    return path


def grid(path: Path, sheet: str = "") -> list[list]:
    """一张表的全部格子。有公式但没有计算结果的报错，不当成空。"""
    path = path.expanduser()
    if not path.is_file():
        raise StockError(f"没有文件 {path}")
    if path.suffix.lower() == ".csv":
        try:
            text = path.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            text = path.read_bytes().decode("gb18030", errors="strict")
        return [list(x) for x in csv.reader(io.StringIO(text))]
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        try:
            values, raw = load_workbook(path, data_only=True), load_workbook(path)
        except Exception as e:
            raise StockError(f"{path.name} 打不开：{e}") from None
        if sheet and sheet not in values.sheetnames:
            raise StockError(f"{path.name} 没有工作表「{sheet}」，有：{'、'.join(values.sheetnames)}")
        ws, rs = values[sheet or values.sheetnames[0]], raw[sheet or values.sheetnames[0]]
        out = []
        for a, b in zip(ws.iter_rows(), rs.iter_rows()):
            for x, y in zip(a, b):
                if x.value is None and y.data_type == "f":
                    raise StockError(f"{path.name} 的 {y.coordinate} 是公式，没有计算结果；用 Excel 打开保存一次再导入")
            out.append([x.value for x in a])
        return out
    raise StockError(f"只能读 .xlsx 和 .csv：{path.name}；旧的 .xls 请先另存为 .xlsx")


def read(path: Path, sheet: str = "", known: dict[str, str] | None = None, names: dict[str, str] | None = None) -> list[dict]:
    """读一张表：前 20 行里认得字段最多的那行当表头。"""
    cells = grid(path, sheet)
    names, known = names or {}, known or {}

    def field(v) -> str:
        t = re.sub(r"[\s*＊]|[（(].*?[）)]", "", str(unsafe(v) if v is not None else ""))
        return names.get(str(v).strip() if v is not None else "", names.get(t, t))

    best = max(range(min(20, len(cells))), key=lambda i: len({field(v) for v in cells[i]} & set(known)), default=None)
    if best is None or (known and not {field(v) for v in cells[best]} & set(known)):
        raise StockError(f"{path.name} 没有认得的表头；可用列：{'、'.join(known)}，别的列名用 --map 对应")
    head = [field(v) for v in cells[best]]
    twice = {h for h in head if h in known and head.count(h) > 1}
    if twice:
        raise StockError(f"{path.name} 有重复的列：{'、'.join(twice)}")
    out = []
    for n, line in enumerate(cells[best + 1:], best + 2):
        row = {h: text_of(v) for h, v in zip(head, line) if h in known or not known}
        if any(row.values()):
            out.append(row | {"_行": n})
    return out


def text_of(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else repr(round(v, 8))
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(unsafe(v)).strip()


KIND = {"物品": "物品资料（按编号或名称规格更新，没有的新增）", "供应商": "供应商资料", "项目": "项目（Excel 或 project show --json 的结果）", "期初": "期初库存和暂估", "历史采购": "以前的采购，只进价格历史", "采购": "采购明细，按供应商各开一单",
        "报价": "供应商报价", "需求": "项目物料需求", "设备编号": "把 device 的永久编号对到序列号"}
ITEM_EXTRA = {"编号": "已有物品的编号（更新时用）", "条码": "条码，多个用分号隔开", "包装": "包装换算（如 箱=305）"}
COLUMNS: dict[str, dict[str, str]] = {
    "物品": ITEM_EXTRA | master.describe("item"), "供应商": master.describe("supplier"), "项目": master.describe("project"),
    "期初": {"物品": "物品编号或名称", "数量": "数量（如 5箱）", "单价": "含税单价，空为未知", "暂估": "单价是估计的写 是", "所有者": "所属公司或客户", "位置": "存放位置", "保管人": "保管人", "项目": "指定给哪个项目", "批号": "供应商批号",
             "序列号": "分号隔开", "分段": "各段长度，分号隔开", "供应商": "来源供应商", "入库日期": "原入库日期"},
    "历史采购": {"供应商": "供应商", "日期": "采购日期", "物品": "物品编号或名称", "数量": "数量", "单价": "含税单价", "不含税单价": "不含税单价", "税率": "税率", "项目": "用在哪个项目", "单号": "原单号，同号的合成一单"},
    "报价": {"供应商": "供应商", "物品": "物品编号或名称", "单价": "含税单价", "不含税单价": "不含税单价", "税率": "税率", "日期": "报价日期", "有效期": "有效到哪天", "数量": "起订数量"},
    "需求": {"项目": "项目", "物品": "物品编号或名称", "数量": "数量", "需要日期": "什么时候要", "预算单价": "含税预算单价"},
    "设备编号": {"物品": "物品编号或名称", "序列号": "序列号", "设备编号": "device 的永久编号（SB- 开头）"}}
COLUMNS["采购"] = {k: v for k, v in COLUMNS["历史采购"].items() if k != "单号"}
NEED = {"期初": ("物品", "数量"), "历史采购": ("供应商", "日期", "物品", "数量"), "采购": ("供应商", "物品", "数量"), "报价": ("供应商", "物品"), "需求": ("物品", "数量"), "设备编号": ("序列号", "设备编号"),
        "物品": ("名称",), "供应商": ("名称",), "项目": ("名称",)}


def template(kind: str, path: Path) -> Path:
    return write(path, [], kind, list(COLUMNS[kind]))


def load(db: Db, kind: str, rows: list[dict], digest: str, args: dict) -> int | None:
    """导入：同一份文件不重复入账；资料类逐字段列差异；任何一行有错整批不写。"""
    for r in rows:
        if miss := [k for k in NEED[kind] if not r.get(k) and not (k == "名称" and r.get("编号"))]:
            raise StockError(f"第 {r['_行']} 行缺少：{'、'.join(miss)}")
    if not rows:
        raise StockError("表里没有数据")
    body = [{k: v for k, v in r.items() if v and k != "_行"} for r in rows]
    source = f"import:{kind}:{digest}"
    if kind in ("物品", "供应商", "项目"):
        return _masters(db, {v: k for k, v in master.LABEL.items()}[kind], rows)

    def each(work):
        """逐行执行并在出错时写明行号。"""
        for r, x in zip(rows, body):
            try:
                work(x)
            except StockError as e:
                raise type(e)(f"第 {r['_行']} 行：{e}") from None

    each(lambda x: master.item(db, x["物品"]) if x.get("物品") else None)
    if kind == "期初":
        return ledger.opening(db, body, args.get("owner") or "", args.get("location") or "", args.get("date"), args.get("note") or "期初导入", source)
    if kind == "设备编号":
        return link_devices(db, body, source)
    groups: dict = {}
    for x in body:
        key = {"需求": (x.get("项目") or args.get("project") or "",), "报价": (x.get("供应商"), x.get("日期"), x.get("有效期"))}.get(kind, (x.get("供应商"), x.get("日期"), x.get("单号")))
        groups.setdefault(key, []).append(x)
    doc = None
    for n, (key, lines) in enumerate(groups.items(), 1):
        src = f"{source}:{n}"
        if kind == "需求":
            doc = buying.need(db, key[0], lines, args.get("note") or "", src)
        elif kind == "报价":
            doc = pricing.add_quote(db, key[0], lines, key[1], key[2], args.get("note") or "", src)
        else:
            no = key[2] or ""
            if kind == "历史采购" and no:
                src = f"old-po:{master.named(db, 'supplier', key[0])['id']}:{no}"
            doc = buying.create(db, key[0], lines, "历史" if kind == "历史采购" else "正式", args.get("company") or "", owner=args.get("owner") or "", plan=kind == "采购", date=key[1], invoice=kind == "采购",
                                note=" ".join(x for x in (args.get("note") or "", f"原单号 {no}" if no else "") if x), source=src)
    return doc


def _masters(db: Db, table: str, rows: list[dict]) -> int | None:
    doc, new, changed, same, seen = db.doc("资料", summary=""), 0, 0, 0, {}
    for r in rows:
        try:
            values = {k: v for k, v in r.items() if k in master.FIELDS[table] and v}
            codes = [x for x in (r.get("条码") or "").replace("；", ";").split(";") if x] if table == "item" else None
            packs = [x for x in (r.get("包装") or "").replace("；", ";").split(";") if x] if table == "item" else None
            if table == "item":
                old = db.one("SELECT * FROM item WHERE code=?", r["编号"].upper()) if r.get("编号") else db.one(
                    "SELECT * FROM item WHERE name=? AND spec=? AND brand=? AND model=?", *(values.get(k, "") for k in ("名称", "规格", "品牌", "型号")))
                if r.get("编号") and not old:
                    raise StockError(f"没有编号 {r['编号']}；新增的不要写编号")
            else:
                old = db.one(f"SELECT * FROM {table} WHERE name=?", values["名称"])
            if old and old["id"] in seen:
                raise StockError(f"和第 {seen[old['id']]} 行是同一项")
            if old:
                seen[old["id"]] = r["_行"]
                if packs:
                    packs = [x for x in packs if not db.val("SELECT 1 FROM pack WHERE item_id=? AND name=? AND factor=?", old["id"], x.partition("=")[0].strip(), base.number(x.partition("=")[2] or "0"))]
                done = master.edit(db, table, old, values, codes, packs, doc=doc)
                changed, same = changed + done, same + (not done)
            else:
                seen[master.add(db, table, values, codes, packs, doc=doc)] = r["_行"]
                new += 1
        except StockError as e:
            raise type(e)(f"第 {r['_行']} 行：{e}") from None
    text = f"导入{master.LABEL[table]}：新增 {new}，修改 {changed}，没有变化 {same}"
    db.summary(doc, text)
    db.say(text)
    if not new and not changed:
        raise base.Duplicate(f"{text}；没有要写入的")
    return doc


def link_devices(db: Db, rows: list[dict], source: str | None = None) -> int:
    """device 的永久编号对到序列号。同一编号不能给两台，已对过的不能悄悄换掉。"""
    doc, n = db.doc("资料", source=source, summary=""), 0
    for x in rows:
        got = db.all("SELECT n.*, i.name FROM serialno n JOIN item i ON i.id=n.item_id WHERE n.serial=?" + (" AND n.item_id=?" if x.get("物品") else ""), x["序列号"], *([master.item(db, x["物品"], active=False)["id"]] if x.get("物品") else []))
        if len(got) != 1:
            raise StockError(f"序列号 {x['序列号']} " + ("没有入过库" if not got else "对得上几种物品，请写物品"))
        s, code = got[0], x["设备编号"].strip()
        if s["device"] == code:
            continue
        if s["device"]:
            raise base.Conflict(f"{x['序列号']} 已对到设备 {s['device']}，不换成 {code}")
        db.update(doc, "serialno", s["id"], device=code)
        db.say(f"{s['name']} {x['序列号']} → {code}")
        n += 1
    if not n:
        raise base.Duplicate("这些设备编号都已登记过")
    db.summary(doc, f"关联 {n} 台设备编号")
    return doc


COUNT = {"编号": "库存行编号", "物品": "物品", "位置": "位置", "所有者": "所有者", "保管人": "保管人", "状态": "状态", "序列号": "序列号", "批次": "批次", "单位": "单位", "账面": "导出时的数量", "实盘": "填实际数量，空的不盘", "原因": "差异原因"}


def count_rows(db: Db, f: dict) -> list[dict]:
    """盘点表的内容：在途和借出的不盘。"""
    from . import reports

    rows = [x | {"账面": x["数量"], "实盘": "", "原因": ""} for x in reports.stock_rows(db, f) if x["位置"] not in ("（在途）", "（借出）")]
    if not rows:
        raise StockError("没有要盘的库存")
    return rows


def count_entries(db: Db, path: Path) -> tuple[list[dict], str, str]:
    entries, why, seen = [], [], set()
    for r in read(path, known=COUNT):
        if r.get("实盘", "") == "":
            continue
        s = db.one("SELECT id FROM stock WHERE code=?", r.get("编号", ""))
        if not s:
            raise StockError(f"第 {r['_行']} 行没有库存编号「{r.get('编号', '')}」")
        if s["id"] in seen:
            raise StockError(f"第 {r['_行']} 行的 {r['编号']} 重复了")
        seen.add(s["id"])
        if r.get("账面", "") == "":
            raise StockError(f"第 {r['_行']} 行的账面被删了，不能核对盘点期间有没有变动；请重新导出")
        entries.append({"stock": s["id"], "book": base.number(r["账面"], "账面"), "actual": base.number(r["实盘"], "实盘")})
        if r.get("原因"):
            why.append(r["原因"])
    if not entries:
        raise StockError("实盘一列都没填")
    return entries, "；".join(dict.fromkeys(why)), f"count:{sha256(path.expanduser())}"
