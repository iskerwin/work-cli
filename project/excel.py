"""项目汇总 Excel 和已有公司台账的「项目表」。"""
from __future__ import annotations

import io
import posixpath
import re
import warnings
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from openpyxl import Workbook, load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter, range_boundaries
from openpyxl.utils.datetime import to_excel

from . import ProjectError
from .model import DATES, MONEY, Project
from .progress import put_rows, safe, to_bytes

SUMMARY = ("所属公司", "城市", "项目名称", "项目类别", "状态", "管理模式", "客户", "联系人", "电话", "地址", "项目经理", "项目编号",
           "创建日期", "计划开始", "计划结束", "实际竣工", "报价金额", "合同金额", "签约日期")
SHEET, TABLE, FOLDER = "项目表", "项目清单", "项目文件夹"
LEDGER = {"竣工日期": "实际竣工", "客户名称": "客户", "客户单位": "客户", "联系电话": "电话", "项目地址": "地址", "负责人": "项目经理"}


def summary(projects: list[Project], issues: dict[Path, int]) -> bytes:
    book = Workbook()
    ws = book.active
    ws.title = "项目汇总"
    head = (*SUMMARY, "待处理", FOLDER)
    put_rows(ws, head, [[*(p.get(k) for k in SUMMARY), issues.get(p.folder, 0), p.name] for p in projects],
             {"项目名称": 30, "地址": 30, "客户": 24, FOLDER: 34})
    for c, k in enumerate(head, 1):
        if k in MONEY:
            for r in range(2, ws.max_row + 1):
                ws.cell(r, c).number_format = "#,##0.00"
    return to_bytes(book)


@dataclass
class LedgerDiff:
    path: Path
    adds: list[Project] = field(default_factory=list)
    updates: list[tuple[int, int, str, str, object, object]] = field(default_factory=list)  # 行 列 项目 列名 旧 新
    notes: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        return ([f"新增行 {p.name}" for p in self.adds]
                + [f"{who} 的{col}：{'空' if a is None else a} → {b}" for _, _, who, col, a, b in self.updates]
                + [f"提示：{n}" for n in self.notes])


def _bounds(ws) -> tuple[int, int, int, int, str, bool]:
    """表头和数据范围（左、上、右、下、表格名、有没有汇总行）：有 Excel 表格对象就用它，否则找带「项目名称」的表头行。"""
    for t in ws.tables.values():
        left, top, right, bottom = range_boundaries(t.ref)
        if "项目名称" in [ws.cell(top, c).value for c in range(left, right + 1)]:
            totals = bool(t.totalsRowCount)
            return left, top, right, bottom - totals, t.name, totals
    for r in range(1, min(ws.max_row, 20) + 1):
        if "项目名称" in (row := [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]):
            last = max(i for i, v in enumerate(row, 1) if v is not None)
            return 1, r, last, ws.max_row, "", False
    raise ProjectError(f"「{ws.title}」里找不到「项目名称」表头")


def compare(path: Path, projects: list[Project], overwrite: bool = False) -> tuple[LedgerDiff, object]:
    """台账里空着的补上、缺的项目加行；已有不同内容是人工填的，默认只提示，overwrite 时才改。"""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # openpyxl 提醒它不认的扩展；这里只读，写回时不经过它
            book = load_workbook(path)
    except Exception as e:  # 打不开的原因五花八门，都原样告诉用户
        raise ProjectError(f"{path} 打不开：{e}") from e
    if SHEET not in book.sheetnames:
        raise ProjectError(f"{path.name} 没有「{SHEET}」；有：{'、'.join(book.sheetnames)}")
    ws = book[SHEET]
    left, top, right, bottom, _, _ = _bounds(ws)
    cols = {str(ws.cell(top, c).value).strip(): c for c in range(left, right + 1) if ws.cell(top, c).value}
    diff = LedgerDiff(path)
    rows: dict[str, int] = {}
    for r in range(top + 1, bottom + 1):
        ident = ws.cell(r, cols[FOLDER]).value if FOLDER in cols else ws.cell(r, cols["项目名称"]).value
        if ident:
            if str(ident).strip() in rows:
                raise ProjectError(f"「{SHEET}」里「{ident}」有两行，先处理重复")
            rows[str(ident).strip()] = r
    for p in projects:
        r = rows.get(p.name) if FOLDER in cols else rows.get(str(p.get("项目名称")))
        if r is None:
            diff.adds.append(p)
            continue
        for col, c in cols.items():
            v = _ledger_value(p, col)
            old = ws.cell(r, c).value
            if v is None or _plain(old) == _plain(v) or (isinstance(old, str) and old.startswith("=")):
                continue
            if old in (None, "") or overwrite:
                diff.updates.append((r, c, p.name, col, old, v))
            else:
                diff.notes.append(f"{p.name} 的{col}：台账是 {_plain(old)}，项目里是 {_plain(v)}，保留台账的（--overwrite 才改）")
    return diff, book


def _ledger_value(p: Project, col: str) -> object:
    return p.name if col == FOLDER else p.get(LEDGER.get(col, col)) if LEDGER.get(col, col) in (*SUMMARY, *DATES) else None


def _plain(v: object) -> str:
    if isinstance(v, datetime):
        v = v.date()
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str("" if v is None else v).strip()


# ── 写台账：只改「项目表」的单元格和表格范围，其余部分逐字节照抄。整本用 openpyxl 重存会丢动态数组、图表、扩展下拉 ──

ROW = r'<row\b(?=[^>]*\br="{}")[^>]*?(?:/>|>.*?</row>)'
CELL = r'<c\b(?=[^>]*\br="{}")[^>]*?(?:/>|>.*?</c>)'


def _attr(tag: str, name: str) -> str:
    m = re.search(rf'\b{name}="([^"]*)"', tag[: tag.index(">")])
    return m.group(1) if m else ""


class _Sheet:
    def __init__(self, files: dict[str, bytes], title: str):
        rel = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        self.files = files
        node = next(n for n in ET.fromstring(files["xl/workbook.xml"]).iter() if n.tag.endswith("}sheet") and n.get("name") == title)
        self.part = self._targets("xl/workbook.xml")[node.get(rel)]
        self.xml = files[self.part].decode("utf-8")
        if "<sheetData" not in self.xml:
            raise ProjectError("台账的工作表写法认不出，没有处理；用 Excel 另存一次再试")
        self.xml = re.sub(r"<sheetData\s*/>", "<sheetData></sheetData>", self.xml)
        self.dates: dict[str, str] = {}

    def _targets(self, part: str) -> dict[str, str]:
        at, name = posixpath.split(part)
        rels = self.files.get(f"{at}/_rels/{name}.rels")
        return {} if rels is None else {
            n.get("Id"): posixpath.normpath(posixpath.join("/" + at, n.get("Target"))).lstrip("/")
            for n in ET.fromstring(rels) if n.get("TargetMode") != "External"}

    def _row(self, r: int) -> re.Match | None:
        return re.search(ROW.format(r), self.xml, re.S)

    def style(self, r: int, c: int) -> str:
        row = self._row(r)
        m = re.search(CELL.format(f"{get_column_letter(c)}{r}"), row.group(0), re.S) if row else None
        return _attr(m.group(0), "s") if m else ""

    def date_style(self, base: str) -> str:
        """和 base 一样、但显示成日期的样式编号；没有就在 styles.xml 末尾加一个。"""
        if base not in self.dates:
            text = self.files["xl/styles.xml"].decode("utf-8")
            block = re.search(r"<cellXfs\b[^>]*>(.*?)</cellXfs>", text, re.S)
            xfs = re.findall(r"<xf\b[^>]*?/>|<xf\b[^>]*?>.*?</xf>", block.group(1), re.S)
            xf = xfs[int(base or 0)]
            head = xf[: xf.index(">")]
            new = re.sub(r'\s(?:numFmtId|applyNumberFormat)="[^"]*"', "", head).replace("<xf", '<xf numFmtId="14" applyNumberFormat="1"', 1) + xf[xf.index(">"):]
            fresh = re.sub(r'count="\d+"', f'count="{len(xfs) + 1}"', block.group(0).replace("</cellXfs>", new + "</cellXfs>"), count=1)
            self.files["xl/styles.xml"] = text.replace(block.group(0), fresh, 1).encode()
            self.dates[base] = str(len(xfs))
        return self.dates[base]

    def put(self, r: int, c: int, value: object, style: str, is_date: bool = False, formula: str = "") -> None:
        """写一格。value 为 None 时只留样式。"""
        ref = f"{get_column_letter(c)}{r}"
        if isinstance(value, date):
            value, style = int(to_excel(value)), style if is_date else self.date_style(style)
        head = f'<c r="{ref}"' + (f' s="{style}"' if style else "")
        if formula:
            cell = f"{head}><f>{escape(formula)}</f><v>{value}</v></c>"
        elif value is None:
            cell = head + "/>"
        elif isinstance(value, (int, float)):
            cell = f"{head}><v>{value}</v></c>"
        else:
            text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(safe(value)))
            cell = f'{head} t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'
        row = self._row(r)
        if row is None:
            after = [m for m in re.finditer(r'<row\b[^>]*?\br="(\d+)"', self.xml) if int(m.group(1)) > r]
            at = after[0].start() if after else self.xml.index("</sheetData>")
            self.xml = f'{self.xml[:at]}<row r="{r}">{cell}</row>{self.xml[at:]}'
            return
        text = row.group(0)
        if text.endswith("/>"):
            text = text[:-2] + "></row>"
        if old := re.search(CELL.format(ref), text, re.S):
            text = text[: old.start()] + cell + text[old.end():]
        else:
            right = [m for m in re.finditer(r'<c\b[^>]*?\br="([A-Z]+)\d+"', text) if column_index_from_string(m.group(1)) > c]
            at = right[0].start() if right else text.rindex("</row>")
            text = text[:at] + cell + text[at:]
        text = re.sub(r'^(<row\b[^>]*?)\sspans="[^"]*"', r"\1", text)  # 可省的提示，列变多后会不准
        self.xml = self.xml[: row.start()] + text + self.xml[row.end():]

    def resize(self, table: str, ref: str) -> None:
        for part in self._targets(self.part).values():
            if part.startswith("xl/tables/") and ET.fromstring(self.files[part]).get("displayName") == table:
                text = self.files[part].decode("utf-8")
                old = re.search(r'<table\b[^>]*?\bref="([^"]+)"', text).group(1)
                self.files[part] = text.replace(f'ref="{old}"', f'ref="{ref}"').encode()

    def save(self) -> None:
        self.files[self.part] = self.xml.encode("utf-8")
        book = self.files["xl/workbook.xml"].decode("utf-8")  # 打开时重算，引用项目表的公式才是新的
        if "fullCalcOnLoad" not in book:
            self.files["xl/workbook.xml"] = re.sub(r"<calcPr\b", '<calcPr fullCalcOnLoad="1"', book, count=1).encode("utf-8")


def write(diff: LedgerDiff, book) -> bytes:
    ws = book[SHEET]
    left, top, right, bottom, table, totals = _bounds(ws)
    cols = {str(ws.cell(top, c).value).strip(): c for c in range(left, right + 1) if ws.cell(top, c).value}
    with zipfile.ZipFile(diff.path) as z:
        entries = z.infolist()
        files = {e.filename: z.read(e) for e in entries}
    sheet, want = _Sheet(files, SHEET), {}

    def put(r: int, c: int, v: object, like: int = 0) -> None:
        sheet.put(r, c, v, sheet.style(like or r, c), ws.cell(like or r, c).is_date or bool(re.search("[yd]", ws.cell(like or r, c).number_format.lower())))
        want[r, c] = _plain(v)

    for r, c, _, _, _, v in diff.updates:
        put(r, c, v)
    key = cols["项目名称"]
    last = max([top, *(r for r in range(top + 1, bottom + 1) if ws.cell(r, key).value)])
    for p in diff.adds:
        above, last = last, last + 1
        grown = last > bottom
        if grown:
            if totals or any(ws.cell(last, c).value is not None for c in range(left, right + 1)):
                raise ProjectError(f"「{SHEET}」第 {last} 行有汇总行或别的内容，没法加行；先在表格里插入 {len(diff.adds)} 个空行")
            bottom = last
        like = above if grown and above > top else 0  # 表格里预留的空行有自己的格式，新长出来的行跟上一行
        values = {c: v for col, c in cols.items() if (v := _ledger_value(p, col)) is not None}
        for c in range(left, right + 1):
            old = ws.cell(last, c).value
            number = ws.cell(above, c).value if above > top else None
            if c in values and not (isinstance(old, str) and old.startswith("=")):
                put(last, c, values[c], like)
            elif old is None and isinstance(number, str) and (m := re.fullmatch(r"=(ROW\(\)(?:-(\d+))?)", number)):
                sheet.put(last, c, last - int(m.group(2) or 0), sheet.style(like or last, c), formula=m.group(1))
                want[last, c] = number
            elif like:
                sheet.put(last, c, None, sheet.style(like, c))
            if grown:  # 再加一行时，这一行就是上一行
                ws.cell(last, c)._style = ws.cell(above, c)._style
                ws.cell(last, c).value = number if (last, c) in want and want[last, c] == number else values.get(c)
    if table and diff.adds:
        sheet.resize(table, f"{get_column_letter(left)}{top}:{get_column_letter(right)}{bottom + totals}")
    sheet.save()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for e in entries:
            z.writestr(e, files[e.filename])
    _verify(out.getvalue(), want)
    return out.getvalue()


def _verify(data: bytes, want: dict[tuple[int, int], str]) -> None:
    """写完再读一遍，每格都要是想写的值，否则不落盘。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ws = load_workbook(io.BytesIO(data))[SHEET]
    wrong = [ws.cell(r, c).coordinate for (r, c), v in want.items() if _plain(ws.cell(r, c).value) != v]
    if wrong:
        raise ProjectError(f"台账新版核对不上（{'、'.join(wrong[:5])}），没有写入")


def next_version(path: Path, today: date) -> Path:
    """台账新版放在原文件旁边，原文件不动。"""
    stem = re.sub(r"_更新\d{8}(_\d+)?$", "", path.stem)
    for n in range(1, 100):
        target = path.with_name(f"{stem}_更新{today:%Y%m%d}{'' if n == 1 else f'_{n}'}{path.suffix}")
        if not target.exists():
            return target
    raise ProjectError("今天的台账新版太多了，先清理")
