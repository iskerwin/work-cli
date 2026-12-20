"""从客户清单、底价单、stock 测算和供应商报价里读明细。识别或按版面猜出来的都标「待核对」，认不出的数字留空不猜。"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import openpyxl

from . import DocError, money, ocr, quote

# 表头的各种叫法 → 字段；先写的先认
NAMES = [
    ("序号", r"序号|项次|编号|no\.?"), ("成本单价", r"进价|成本单价|采购价|底价|供货价"), ("系数", r"系数"), ("进项税率", r"进项"), ("供应商", r"供应商|供货商|厂商"),
    ("品牌", r"品牌|厂家|制造商"), ("规格型号", r"规格|型号|技术参数|参数|技术要求|描述"), ("单位", r"(计量)?单位(?!.*[元价])"), ("数量", r"数量|工程量|qty"),
    ("税率", r"税率"), ("金额", r"合价|金额|总价|小计|合计|复价"), ("单价", r"单价|报价|价格"), ("名称", r"名称|品名|物品|设备|产品|项目(内容)?|货物|内容"), ("备注", r"备注|说明|位置"),
]
STOP = re.compile(r"^\s*(合\s*计|总\s*计|小\s*计|价税合计|税金|其中增值税|人民币大写|大写|说明|备注[：:]|注[：:]|优惠)")
SECTION = re.compile(r"^\s*(?:[一二三四五六七八九十]+|（[一二三四五六七八九十]+）|\d+）)\s*[、.．]?\s*")


@dataclass
class Result:
    rows: list[dict] = field(default_factory=list)  # 名称 品牌 规格型号 单位 数量 单价 …，加 来源（位置）
    check: bool = False  # 识别来的，要人核对
    notes: list[str] = field(default_factory=list)
    head: dict = field(default_factory=dict)


def columns(cells: list) -> dict[int, str]:
    """一行表头 → {列: 字段}；至少要有名称和数量才算表头。"""
    out: dict[int, str] = {}
    for i, v in enumerate(cells):
        text = re.sub(r"[\s（(].*$|\s", "", str(v or ""), flags=re.S) or re.sub(r"\s", "", str(v or ""))
        if not text or len(text) > 12:
            continue
        for name, rx in NAMES:
            if name not in out.values() and re.search(rx, text, re.I):
                out[i] = name
                break
    return out if {"名称", "数量"} <= set(out.values()) else {}


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return re.sub(r"\s*\n\s*", " ", str(v)).strip()


def table(grid: list[list], where: str, check: bool = False) -> Result:
    """一张表：找表头，逐行读明细；只有名称的行是分项，合计以后不读。"""
    got = Result(check=check)
    head = next(((i, c) for i, row in enumerate(grid[:30]) if (c := columns(row))), None)
    if not head:
        return got
    start, cols = head
    path: list[str] = []
    for n, row in enumerate(grid[start + 1:], start + 2):
        cells = [_text(v) for v in row]
        filled = [c for c in cells if c]
        if not filled:
            continue
        r = {name: cells[i] if i < len(cells) else "" for i, name in cols.items()}
        first = filled[0]
        if STOP.match(first) or STOP.match(r["名称"]):
            if re.match(r"\s*(小\s*计)", first) or re.match(r"\s*小\s*计", r["名称"]) or first.endswith("小计"):
                continue
            if got.rows and not any(money_like(r[k]) for k in ("数量",) if k in r):
                if re.match(r"\s*(说明|人民币大写|大写|价税合计|总\s*计|合\s*计)", first):
                    break
            continue
        if columns(row):
            continue  # 续页重复的表头
        others = [k for k in r if k not in ("序号", "名称", "备注") and r[k]]
        if not others:
            mark, label = r.get("序号", ""), r["名称"] or first
            if not r["名称"] and SECTION.match(first):
                label = SECTION.sub("", first) or first
            depth = 1 if mark.startswith(("（", "(")) else 2 if re.match(r"\d+）", mark) else 0
            label = SECTION.sub("", label) or label
            if label:
                path = [*path[:depth], label.replace("/", " ")]
            continue
        if not r["名称"]:
            got.notes.append(f"{where} 第 {n} 行没有名称，没有读：{' '.join(filled)[:40]}")
            continue
        item = {k: v for k, v in r.items() if k not in ("序号", "金额")} | {"来源": f"{where} 第 {n} 行", "分项": "/".join(path)}
        amount = r.get("金额", "")
        for k in ("数量", "单价", "成本单价", "系数"):
            if item.get(k):
                try:
                    item[k] = _number(item[k], item, k)
                except DocError:
                    got.notes.append(f"{item['来源']}「{item['名称']}」的{k}「{item[k]}」不是数字，留空")
                    item[k] = ""
        for k in ("税率", "进项税率"):
            if item.get(k):
                try:
                    item[k] = "" if (t := money.rate(item[k])) is None else money.plain(t)
                except DocError:
                    got.notes.append(f"{item['来源']}「{item['名称']}」的{k}「{item[k]}」看不懂，留空")
                    item[k] = ""
        _agree(item, amount, got)
        got.rows.append(item)
    return got


def money_like(v: str) -> bool:
    return bool(re.fullmatch(r"[¥￥]?[\d,.]+元?", v or ""))


def _number(v: str, item: dict, k: str) -> str:
    """「12台」这样带单位的数量，单位列空着时补进去。"""
    m = re.fullmatch(r"([\d,.]+)\s*([一-鿿]{1,2})", v)
    if k == "数量" and m:
        item["单位"] = item.get("单位") or m[2]
        v = m[1]
    got = money.num(v, k)
    if got is None:
        return ""
    return money.plain(got if k == "数量" else got.quantize(money.Decimal("1e-8")))


def _agree(item: dict, amount: str, got: Result) -> None:
    try:
        n, p, a = money.num(item.get("数量")), money.num(item.get("单价")), money.num(amount)
    except DocError:
        return
    if None not in (n, p, a) and abs(money.cents(n * p) - money.cents(a)) > money.Decimal("0.01"):
        got.notes.append(f"{item['来源']}「{item['名称']}」数量 × 单价 = {money.show(n * p)}，表里的金额是 {money.show(a)}，请核对")


def read(path: Path, sheet: str = "") -> Result:
    path = path.expanduser()
    if not path.is_file():
        raise DocError(f"没有 {path}")
    kind = path.suffix.lower()
    if kind == ".json":
        return _json(path)
    if kind in (".xlsx", ".xlsm"):
        got = _xlsx(path, sheet)
    elif kind == ".xls":
        got = _xls(path, sheet)
    elif kind == ".csv":
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gb18030")
        got = table(list(csv.reader(io.StringIO(text))), path.name)
    elif kind in (".docx", ".doc"):
        got = _docx(path)
    elif kind == ".pdf":
        got = _pdf(path)
    elif kind in ocr.IMAGES:
        got = _scan(path)
    else:
        raise DocError(f"读不了 {kind or '没有扩展名的'} 文件；可用 xlsx、xls、csv、docx、doc、pdf、图片和 json")
    if not got.rows:
        raise DocError(f"{path.name} 里没有找到明细表：表头要有「名称」和「数量」" + ("；" + "；".join(got.notes) if got.notes else ""))
    if got.check:
        got.notes.insert(0, f"{path.name} 是识别或按版面读出来的，{len(got.rows)} 项都要核对")
    return got


def _join(parts: list[Result]) -> Result:
    out = Result()
    for p in parts:
        out.rows += p.rows
        out.notes += p.notes
        out.check |= p.check
    return out


def _xlsx(path: Path, sheet: str) -> Result:
    try:
        wb, raw = openpyxl.load_workbook(path, data_only=True), openpyxl.load_workbook(path)
    except Exception as e:  # openpyxl 对坏文件抛各种错
        raise DocError(f"{path.name} 读不了：{e}") from None
    if sheet and sheet not in wb.sheetnames:
        raise DocError(f"没有工作表「{sheet}」，有：{'、'.join(wb.sheetnames)}")
    parts = []
    for ws in wb.worksheets:
        if sheet and ws.title != sheet:
            continue
        if ws.sheet_state != "visible" and not sheet:
            parts.append(Result(notes=[f"{path.name} 的「{ws.title}」是隐藏的，没有读；要读就加 --sheet {ws.title}"]))
            continue
        empty = [c.coordinate for row in raw[ws.title].iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith("=") and ws[c.coordinate].value is None]
        got = table([list(r) for r in ws.iter_rows(values_only=True)], f"{path.name} {ws.title}")
        if got.rows and empty:
            got.notes.append(f"「{ws.title}」有 {len(empty)} 个公式没有结果（如 {empty[0]}），用 Excel 打开保存一次再读会更全")
        parts.append(got)
    return _join(parts)


def _xls(path: Path, sheet: str) -> Result:
    import xlrd

    try:
        wb = xlrd.open_workbook(path)
    except (xlrd.XLRDError, AssertionError, ValueError) as e:
        raise DocError(f"{path.name} 读不了：{e}") from None
    return _join([table([s.row_values(r) for r in range(s.nrows)], f"{path.name} {s.name}") for s in wb.sheets() if not sheet or s.name == sheet])


def _docx(path: Path) -> Result:
    from docx import Document

    from .engine.legacy import modern

    try:
        doc = Document(modern(path))
    except SystemExit as e:
        raise DocError(str(e)) from None
    except Exception as e:
        raise DocError(f"{path.name} 读不了：{e}") from None
    return _join([table([[c.text for c in row.cells] for row in t.rows], f"{path.name} 第 {n} 个表") for n, t in enumerate(doc.tables, 1)])


def _pdf(path: Path) -> Result:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        pages = [_fragments(p) for p in PdfReader(path).pages]
    except (PyPdfError, OSError, ValueError, KeyError) as e:
        raise DocError(f"{path.name} 读不了：{e}") from None
    if sum(len(t["s"]) for p in pages for t in p) < 20 * len(pages):  # 扫描件没有文字层
        return _scan(path)
    parts, cols = [], None
    for n, page in enumerate(pages, 1):
        got, cols = _columns(_glue(ocr.lines({"text": page})), f"{path.name} 第 {n} 页", cols)
        parts.append(got)
    return _join(parts)


def _fragments(page) -> list[dict]:
    """PDF 里每段文字和它的位置，单位是磅，y 从上往下。"""
    out, top = [], float(page.mediabox.height)

    def visit(text, cm, tm, font, size):
        text = text.replace("\n", "").strip()
        if text:
            x, y = tm[4] * cm[0] + tm[5] * cm[2] + cm[4], tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            high = abs(size * tm[3] * cm[3]) or size or 10
            out.append({"s": text, "x": x, "y": top - y - high, "w": _width(text) * high / 2, "h": high})

    page.extract_text(visitor_text=visit)
    return out


def _glue(rows: list[list[dict]]) -> list[list[dict]]:
    """一个字一段的 PDF，把挨着的拼回一块。"""
    out = []
    for row in rows:
        line: list[dict] = []
        for t in row:
            if line and t["x"] - line[-1]["x"] - line[-1]["w"] < t["h"] * 0.4:
                last = line[-1]
                last["s"] += t["s"]
                last["w"] = t["x"] + t["w"] - last["x"]
            else:
                line.append(dict(t))
        out.append(line)
    return out


def _width(text: str) -> int:
    return sum(2 if ord(c) > 0x2E80 else 1 for c in text)


def _scan(path: Path) -> Result:
    parts, cols = [], None
    for page in ocr.read(path):
        got, cols = _columns(ocr.lines(page), f"{path.name} 第 {page['page']} 页", cols)
        low = [t["s"] for t in page["text"] if t["c"] < 0.5]
        if low:
            got.notes.append(f"第 {page['page']} 页有 {len(low)} 处识别不清：{'、'.join(low[:6])}")
        parts.append(got)
    return _join(parts)


def _columns(rows: list[list[dict]], where: str, before: list | None) -> tuple[Result, list | None]:
    """按表头各列的位置，把每行的文字块归到最近的列；续页没有表头就沿用上一页的。"""
    at = next((i for i, row in enumerate(rows) if columns([t["s"] for t in row])), None)
    if at is None and before is None:
        return Result(), None
    heads = rows[at] if at is not None else before
    grid = [[t["s"] for t in heads]]
    for row in rows[at + 1:] if at is not None else rows:
        cells = [""] * len(heads)
        for t in row:
            mid = t["x"] + t["w"] / 2
            i = min(range(len(heads)), key=lambda i: _gap(t, heads[i], mid))
            cells[i] = f"{cells[i]} {t['s']}".strip()
        grid.append(cells)
    return table(grid, where, check=True), heads


def _gap(t: dict, h: dict, mid: float) -> float:
    """两块左右有重叠就按重叠算近，否则按中心距离。"""
    over = min(t["x"] + t["w"], h["x"] + h["w"]) - max(t["x"], h["x"])
    return -over if over > 0 else abs(mid - h["x"] - h["w"] / 2)


def _json(path: Path) -> Result:
    """stock price calc --json、它导出的底价单数据、doc fill 的底价单或报价单数据。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise DocError(f"{path.name} 不是 JSON：{e}") from None
    if not isinstance(data, dict):
        raise DocError(f"{path.name} 的格式不认识")
    got = Result(head={k: str(data[k]) for k in ("标题", "客户", "项目", "报价单位", "联系人", "报价日期", "有效期") if data.get(k)})
    if "底价单数据" in data and "明细" in data:
        for n, r in enumerate(data["明细"], 1):
            price = r.get("成本单价")
            got.rows.append({"名称": r["名称"], "规格型号": r.get("规格型号", ""), "单位": r["单位"], "数量": r["数量"], "成本单价": "" if price == "未知" else price, "系数": r["系数"],
                             "进项税率": money.plain(t) if (t := money.rate(r.get("税率"))) is not None else "", "内部备注": f"stock {r.get('编号', '')} {r.get('依据', '')}".strip(), "分项": "设备、材料", "来源": f"stock 第 {n} 项"})
        way = data.get("安装费方式", "不计")
        got.head |= {"安装": way.replace("单位=", "按台=", 1), "取整": data.get("取整", "分")}
        if data.get("价格未知"):
            got.notes.append(f"stock 里没有价格：{'、'.join(data['价格未知'])}")
        return got
    if "分项" not in data:
        raise DocError(f"{path.name} 的格式不认识：要 stock price calc --json 的结果，或底价单、报价单的数据")
    if data.get("说明"):
        got.head["说明"] = list(data["说明"])
    for k in ("取整", "最低毛利率"):
        if k in data:
            got.head[k] = str(data[k])
    for part in data["分项"]:
        inside = "销项税率" in part
        for r in part["明细"]:
            if len(r) != (8 if inside else 7):
                raise DocError(f"{path.name} 的「{part['名称']}」每行要有 {8 if inside else 7} 项，这一行 {len(r)} 项")
            if not str(r[0]).strip():
                continue
            if inside:
                name, spec, unit, n, price, tax, factor, note = r
                only = money.num(factor) == 0
                got.rows.append({"名称": name, "规格型号": spec, "单位": unit, "数量": n, "成本单价": price, "进项税率": tax, "系数": factor, "内部备注": note, "分项": part["名称"],
                                 "税率": part["销项税率"], "仅内部": only, "来源": path.name})
            else:
                name, brand, spec, unit, n, price, note = r
                got.rows.append({"名称": name, "品牌": brand, "规格型号": spec, "单位": unit, "数量": n, "单价": price, "备注": note, "分项": part["名称"], "税率": part["税率"], "来源": path.name})
    if not got.rows:
        raise DocError(f"{path.name} 里没有明细")
    return got


def into(q: dict, got: Result, taxes: dict[str, str], prices: str = "参考") -> list[str]:
    """把读到的明细加进报价。清单里的单价是谁的价由 prices 定：参考（不用）、进价 或 报价。"""
    ids = []
    q.update({k: v for k, v in got.head.items() if v not in ("", None)})
    for r in got.rows:
        unit = r.get("单价", "")
        c, l = quote.add(q, r["名称"], part=r.get("分项", ""), taxes=taxes, sale=not r.get("仅内部"), 品牌=r.get("品牌", ""), 规格型号=r.get("规格型号", ""), 单位=r.get("单位", ""), 数量=r.get("数量", ""),
                         进价=r.get("成本单价") or (unit if prices == "进价" else ""), 进项税率=r.get("进项税率", ""), 系数=r.get("系数", ""), 供应商=r.get("供应商", ""),
                         税率=r.get("税率", ""), 单价=unit if prices == "报价" or (r.get("来源", "").endswith(".json") and unit) else "", 备注=r.get("备注", ""), 内部备注=r.get("内部备注", ""))
        ids.append(l or c)
    if got.check:
        q["待核对"] += ids
    return ids
