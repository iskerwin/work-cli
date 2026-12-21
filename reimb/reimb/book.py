"""The 报销表: read one exported by Ledger X (or an earlier YYYYMM报销.xlsx), and write the month's own from the template.

Reading never changes the file. Writing fills a copy of the template: its row styles, as many rows as there are, live
formulas with their results stored too (so a preview that doesn't calculate still shows them), summaries by 支出类型 and
凭证类型 as formulas instead of pivot tables, and is read back before it is kept."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from .base import Stop, cents, sha, yuan

HEADS = ["序号", "日期", "收入", "支出", "余额", "备注/详见报销清单", "支出类型", "凭证类型"]
TYPES = ["高速费", "停车费", "油费", "打车", "高铁票", "公交地铁", "五金材料", "快递", "餐饮", "住宿", "其他"]
VOUCHERS = ["发票", "收据", "无"]
BLANK = "（未填）"
ALIAS = {"日期": "day", "date": "day", "收入": "income", "支出": "spent", "金额": "spent", "amount": "spent", "备注": "note",
         "备注/详见报销清单": "note", "说明": "note", "description": "note", "商户": "payee", "merchant": "payee", "支出类型": "type",
         "凭证类型": "voucher", "凭证": "voucher", "附件": "docs", "attachments": "docs", "币种": "currency", "currency": "currency"}


@dataclass
class Sheet:
    rows: list[dict] = field(default_factory=list)
    csv: bool = False  # no 凭证类型, no income rows

    @property
    def spent(self) -> int:
        return sum(r["amount"] for r in self.rows if not r["income"])

    @property
    def received(self) -> int:
        return sum(r["amount"] for r in self.rows if r["income"])


def wants_invoice(r: dict) -> bool:
    return not r["income"] and r["amount"] > 0 and r["voucher"] not in ("收据", "无")


def identity(r: dict) -> tuple:
    """What makes two rows the same expense; which of several like ones is told apart by order."""
    return r["day"], r["amount"], r["income"], r["note"]


def _day(v, line: int) -> str:
    if isinstance(v, datetime):
        return f"{v:%Y-%m-%d}"
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (int, float)) and 20000 < v < 90000:
        return (date(1899, 12, 30) + timedelta(days=int(v))).isoformat()
    if m := re.match(r"\s*(20\d\d)\D(\d{1,2})\D(\d{1,2})", str(v or "")):
        try:
            return date(*map(int, m.groups())).isoformat()
        except ValueError:
            pass
    raise Stop(f"第 {line} 行的日期读不了：{v}")


def read(p: Path) -> Sheet:
    if not p.is_file():
        raise Stop(f"没有这个文件：{p}")
    ext = p.suffix.lower()
    if ext == ".xlsx":
        grid = _xlsx(p)
    elif ext == ".csv":
        try:
            grid = list(csv.reader(io.StringIO(p.read_bytes().decode("utf-8-sig"))))
        except UnicodeDecodeError:
            raise Stop(f"{p.name} 不是 UTF-8 编码的 CSV") from None
    else:
        raise Stop("只能导入 xlsx 或 csv")
    for top, head in enumerate(grid):
        cols = {}
        for i, h in enumerate(head):
            if (k := ALIAS.get(str(h or "").strip().lower())) and k not in cols:
                cols[k] = i
        if "day" in cols and "spent" in cols:
            break
    else:
        raise Stop(f"{p.name} 里没有「日期」和「支出」（或「金额」）这两列，不是 Ledger X 导出的报销单")
    sheet = Sheet(csv=ext == ".csv")
    stated: list[tuple[object, object]] = []
    for line, cells in enumerate(grid[top + 1:], top + 2):
        get = lambda k: cells[cols[k]] if k in cols and cols[k] < len(cells) else None
        text = lambda k: re.sub(r"\s+", " ", str(get(k) if get(k) is not None else "")).strip()
        if str(next((c for c in cells if c not in (None, "")), "")).strip() in ("合计", "Total"):
            stated.append((get("income"), get("spent")))
            if not sheet.csv:
                break
            continue
        if not text("day") and not text("income") and not text("spent"):
            continue
        if (cur := text("currency")) and cur != "CNY":
            raise Stop(f"第 {line} 行是 {cur}，只能导入人民币报销单")
        try:
            got, paid = (cents(text(k)) if text(k) else 0 for k in ("income", "spent"))
        except ValueError as e:
            raise Stop(f"第 {line} 行{e}") from None
        if bool(got) == bool(paid):
            raise Stop(f"第 {line} 行的收入和支出应该只有一个有数")
        sheet.rows.append({"line": line, "day": _day(get("day"), line), "amount": got or paid, "income": bool(got),
                           "note": text("note") or text("payee"), "type": text("type"), "voucher": text("voucher"), "said": text("voucher"), "docs": text("docs"),
                           "inv": [], "basis": "", "state": "none"})
    if not sheet.rows:
        raise Stop(f"{p.name} 里没有报销行")
    for what, at, total in (("收入", 0, sheet.received), ("支出", 1, sheet.spent)):
        values = [s[at] for s in stated if s[at] not in (None, "")]
        if values and (said := sum(cents(v) for v in values)) != total:
            raise Stop(f"{p.name} 的{what}合计写着 {yuan(said)}，逐行加起来是 {yuan(total)}，先核对")
    return sheet


def _xlsx(p: Path) -> list[list]:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(p.read_bytes()), data_only=True)
    except Exception as e:
        raise Stop(f"{p.name} 打不开：{e}") from None
    return [list(r[:8]) for r in wb.worksheets[0].iter_rows(values_only=True)]  # past H are the summaries


def row_month(row: dict) -> str:
    return row["day"][:7].replace("-", "")


def guess_month(p: Path, rows: list[dict]) -> str:
    """A multi-month statement closes with the last transaction, regardless of export name."""
    found = {row_month(r) for r in rows}
    if len(found) == 1 and (m := re.search(r"(?<!\d)(20\d\d)[-_.年]?(0[1-9]|1[0-2])(?!\d)", p.stem)):
        return "".join(m.groups())
    return max(found)


# ── writing ──


def _summary_labels(ws, col):
    """A formula-based template has a category list followed by 未填 and 总计."""
    names = []
    for r in range(2, ws.max_row):
        name = ws[f"{col}{r}"].value
        if name == BLANK and ws[f"{col}{r + 1}"].value == "总计":
            return names
        if not isinstance(name, str) or not name.strip() or name in names:
            break
        names.append(name)
    return []


def _resize_rules(ws, rules, old_total, total, summary_rows):
    """Move the template's detail ranges and summary warnings with their formulas."""
    from copy import deepcopy

    def move(match):
        col, row = match.groups()
        letter = col.strip("$")
        if letter in "ABCDEFGH":
            row = {old_total - 1: total - 1, old_total: total}.get(int(row), row)
        else:
            row = summary_rows.get((letter, int(row)), row)
        return f"{col}{row}"

    def resize(text):
        return re.sub(r"(?<![A-Z])(\$?[A-HJKMN]\$?)([0-9]+)", move, text)

    for area in rules:
        for source in rules[area]:
            rule = deepcopy(source)
            rule.formula = [resize(f) for f in rule.formula]
            ws.conditional_formatting.add(resize(str(area.sqref)), rule)


def build(template: Path | None, rows: list[dict]) -> bytes:
    """The month's workbook for `rows`."""
    from copy import copy

    from openpyxl import load_workbook
    from openpyxl.cell.cell import MergedCell
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = load_workbook(template) if template else _blank()
    ws = wb.worksheets[0]
    if [str(ws.cell(1, c).value or "").strip() for c in (2, 3, 4)] != HEADS[1:4]:
        raise Stop(f"模板的表头不是「{'、'.join(HEADS)}」：{template}")
    old_total = next((r for r in range(2, ws.max_row + 1) if str(ws.cell(r, 1).value or "").strip() == "合计"), None)
    if not old_total or old_total < 3:
        raise Stop(f"模板里找不到「合计」行：{template}")
    empty = not rows
    if empty:
        rows = [dict(day="", income=False, amount=0, note="", type="", voucher="")
                for _ in range(old_total - 2 if template else 30)]
    style = lambda r: ([copy(ws.cell(r, c)._style) for c in range(1, 9)], ws.row_dimensions[r].height)
    body, foot = style(old_total - 1), style(old_total)  # the first rows of the company's template are red samples
    categories = {col: _summary_labels(ws, col) for col in ("J", "M")}
    modern = all(categories.values()) and not ws._pivots
    if modern:
        from openpyxl.formula.translate import Translator
        # Keep the template's alternating fills and formula anchors, never sample values.
        stripes = [style(r) for r in range(2, min(4, old_total))]
        anchors = {c: Translator(ws[c + "2"].value, origin=c + "2") for c in "AE"
                   if ws[c + "2"].data_type == "f"}
        rules = ws.conditional_formatting
        validations = ws.data_validations.dataValidation
        summary_rows = {}
        summary_styles = {}
        for col, names in categories.items():
            pair = (col, chr(ord(col) + 1))
            for r in range(2, len(names) + 4):
                summary_styles[col, r] = [copy(ws[f"{c}{r}"]._style) for c in pair]
    head_side = [copy(ws.cell(1, c)._style) for c in (6, 8)]
    side = [copy(ws.cell(old_total - 1, c)._style) for c in (6, 4)]
    side_foot = [copy(ws.cell(old_total, c)._style) for c in (6, 4)]
    for m in list(ws.merged_cells.ranges):
        ws.unmerge_cells(str(m))
    ws._pivots = []
    ws.data_validations.dataValidation = []
    ws.conditional_formatting = type(ws.conditional_formatting)()
    ws.delete_rows(2, ws.max_row)
    for r in list(ws.row_dimensions):
        if r > 1:
            del ws.row_dimensions[r]
    if not modern:
        for c in range(9, ws.max_column + 1):
            if not isinstance(ws.cell(1, c), MergedCell):
                ws.cell(1, c).value = None
                ws.cell(1, c)._style = copy(ws.cell(1, 9)._style)

    last, total = len(rows) + 1, len(rows) + 2
    value: dict[str, int | float | None] = {}  # results of the formulas

    def formula(ref: str, f: str, result: float) -> None:
        if modern and ref[0] in anchors and int(ref[1:]) <= last:
            f = anchors[ref[0]].translate_formula(ref)
        ws[ref] = f
        # In a hand-entry sheet the template hides sequence and balance until a row is used.
        value[ref] = None if empty and f.startswith("=IF(") and '""' in f else result

    def text(r: int, c: int, s: str) -> None:
        cell = ws.cell(r, c)
        cell.value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s) or None
        if cell.value:
            cell.data_type = "s"  # a note that starts with = stays text

    def paint(r: int, like) -> None:
        for c, s in enumerate(like[0], 1):
            ws.cell(r, c)._style = copy(s)
        ws.row_dimensions[r].height = like[1]

    balance = 0
    for r, row in enumerate(rows, 2):
        paint(r, stripes[(r - 2) % len(stripes)] if modern else body)
        formula(f"A{r}", "=ROW()-1", r - 1)
        ws.cell(r, 2).value = None if empty else date.fromisoformat(row["day"])
        if modern and ws.cell(r, 2).number_format == r"yyyy\-mm\-dd":
            ws.cell(r, 2).number_format = "yyyy-mm-dd"
        elif not modern:
            ws.cell(r, 2).number_format = ws.cell(1, 2).number_format if "y" in ws.cell(1, 2).number_format else "yyyy-mm-dd"
        ws.cell(r, 3 if row["income"] else 4).value = None if empty else row["amount"] / 100
        balance += row["amount"] if row["income"] else -row["amount"]
        formula(f"E{r}", f"=ROUND(SUM(C$2:C{r})-SUM(D$2:D{r}),2)", balance / 100)
        text(r, 6, row["note"])
        text(r, 7, row["type"])
        text(r, 8, row["voucher"])
        a = copy(ws.cell(r, 6).alignment)
        a.wrap_text = True
        ws.cell(r, 6).alignment = a
        width = sum(2 if ord(ch) > 0x2E80 else 1 for ch in row["note"])
        lines = -(-width // max(8, int((ws.column_dimensions["F"].width or 26) * 0.85)))
        if lines > 1:
            ws.row_dimensions[r].height = (body[1] or 17) * lines
    paint(total, foot)
    ws.cell(total, 1).value = "合计"
    ws.merge_cells(start_row=total, start_column=1, end_row=total, end_column=2)
    spent = sum(r["amount"] for r in rows if not r["income"])
    got = sum(r["amount"] for r in rows if r["income"])
    formula(f"C{total}", f"=ROUND(SUM(C2:C{last}),2)", got / 100)
    formula(f"D{total}", f"=ROUND(SUM(D2:D{last}),2)", spent / 100)
    formula(f"E{total}", f"=ROUND(C{total}-D{total},2)", (got - spent) / 100)

    for label, amount, by, key_, base in ((10, 11, "G", "type", TYPES), (13, 14, "H", "voucher", VOUCHERS)):
        sums: dict[str, int] = {}
        for r in rows:
            if not r["income"]:
                sums[r[key_]] = sums.get(r[key_], 0) + r["amount"]
        L, A = (ws.cell(1, c).column_letter for c in (label, amount))
        if modern:
            base = categories[L]
        names = [*base, *sorted(k for k in sums if k and k not in base)]
        if not modern:
            for c, s, st in ((label, "支出类型" if by == "G" else "凭证类型", head_side[0]), (amount, "支出", head_side[1])):
                ws.cell(1, c).value = s
                ws.cell(1, c)._style = copy(st)
        for r, name in enumerate([*names, BLANK], 2):
            text(r, label, name)
            criterion = '""' if name == BLANK else f"{L}{r}"
            f = f"=ROUND(SUMIF(${by}$2:${by}${last},{criterion},$D$2:$D${last}),2)"
            formula(f"{A}{r}", f, sums.get("" if name == BLANK else name, 0) / 100)
            ws.row_dimensions[r].height = ws.row_dimensions[r].height or body[1]
        end = len(names) + 3
        ws.cell(end, label).value = "总计"
        formula(f"{A}{end}", f"=ROUND(SUM({A}2:{A}{end - 1}),2)", spent / 100)
        ws.row_dimensions[end].height = ws.row_dimensions[end].height or body[1]
        old_end = len(base) + 3
        for r in range(2, end + 1):
            styles = side_foot if r == end else side
            if modern:
                src = old_end + r - end if r >= end - 1 else min(r, old_end - 2)
                styles = summary_styles[L, src]
            for c, fmt in zip((label, amount), styles):
                ws.cell(r, c)._style = copy(fmt)
        if modern:
            for col in (L, A):
                summary_rows[col, old_end - 1] = end - 1
                summary_rows[col, old_end] = end
        dv = DataValidation(type="list", allow_blank=True)
        if modern:
            dv = next((copy(d) for d in validations if d.type == "list" and by + "2" in d.sqref), dv)
            dv.sqref = ""
        dv.formula1 = f"${L}$2:${L}${len(names) + 1}"
        dv.add(f"{by}2:{by}{last}")
        ws.add_data_validation(dv)
        if not modern:
            ws.column_dimensions[L].width, ws.column_dimensions[A].width = 12.5, 13.5
    if modern:
        for d in validations:
            if d.type != "list" and "C2" in d.sqref:
                d.sqref = f"C2:D{last}"
                ws.add_data_validation(d)
        _resize_rules(ws, rules, old_total, total, summary_rows)
    for c in "GHJKMN":
        ws.column_dimensions[c].hidden = False
    ws.auto_filter.ref = f"A1:H{last}"
    ws.freeze_panes = "A2"
    ws.print_title_rows = "1:1"
    ws.print_area = f"A1:N{max(total, ws.max_row)}"
    if modern:
        if total > old_total or ws.max_row > old_total:
            ws.page_setup.fitToHeight = 0
    else:
        ws.page_setup.orientation, ws.page_setup.paperSize = "landscape", 9
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr = type(ws.sheet_properties.pageSetUpPr or _fit())(fitToPage=True)
        ws.print_options.horizontalCentered = True
        ws.oddFooter.center.text = "第 &P 页 / 共 &N 页"
    for v in ws.views.sheetView:
        for s in v.selection:
            s.activeCell = s.sqref = "A2"
    wb.calculation.fullCalcOnLoad = True
    buf = io.BytesIO()
    wb.save(buf)
    out = _with_results(buf.getvalue(), value)
    _verify(out, rows)
    return out


def _fit():
    from openpyxl.worksheet.properties import PageSetupProperties

    return PageSetupProperties()


def _with_results(data: bytes, value: dict[str, float | None]) -> bytes:
    """Store each formula's result beside it; openpyxl leaves them empty."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as z, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as w:
        for i in z.infolist():
            body = z.read(i)
            if i.filename == "xl/worksheets/sheet1.xml":
                s = body.decode("utf-8")
                def cached(match):
                    tag = match[1] or match[3]
                    result = value[match[2] or match[4]]
                    if result is None:
                        return tag.replace("<c ", '<c t="str" ', 1) + "<v></v>"
                    return f"{tag}<v>{result!r}</v>"

                s, n = re.subn(r'(<c r="([A-Z]+\d+)"[^>]*><f>[^<]*</f>)<v\s*/>|(<c r="([A-Z]+\d+)"[^>]*><f>[^<]*</f>)<v></v>',
                               cached, s)
                if n != len(value):
                    raise RuntimeError(f"公式结果没写全：{n}/{len(value)}")
                body = s.encode("utf-8")
            w.writestr(i, body)
    return out.getvalue()


def _verify(data: bytes, rows: list[dict]) -> None:
    """Read the workbook back: every row and both totals as imported."""
    from openpyxl import load_workbook

    ws = load_workbook(io.BytesIO(data), data_only=True).worksheets[0]
    live = load_workbook(io.BytesIO(data)).worksheets[0]
    n = len(rows)
    back = [(cents(ws.cell(r, 3).value or 0), cents(ws.cell(r, 4).value or 0)) for r in range(2, n + 2)]
    want = [(r["amount"], 0) if r["income"] else (0, r["amount"]) for r in rows]
    sums = [cents(ws.cell(n + 2, c).value or 0) for c in (3, 4, 5)]
    got, spent = sum(a for a, _ in want), sum(b for _, b in want)
    ranges = [live.cell(n + 2, c).value for c in (3, 4)] == [f"=ROUND(SUM({c}2:{c}{n + 1}),2)" for c in "CD"]
    if back != want or sums != [got, spent, got - spent] or not ranges:
        raise Stop("生成的报销表金额和导入的不一致，没有写入")


def _blank():
    """A sheet laid out like the 报销模板, for a company that has none."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "报销"
    thin, thick = Side(style="thin"), Side(style="medium")
    mid = Alignment(horizontal="center", vertical="center")
    money = '_ "￥"* #,##0.00_ ;_ "￥"* \\-#,##0.00_ ;_ "￥"* "-"??_ ;_ @_ '
    for r in (1, 2, 3):
        for c in range(1, 9):
            cell = ws.cell(r, c)
            cell.font = Font(name="微软雅黑", sz=10 if r == 1 else 11, b=r != 2)
            cell.alignment = mid
            cell.border = Border(left=thick if c == 1 else thin, right=thick if c == 8 else thin,
                                 top=thick if r == 1 else thin, bottom=thick if r == 3 else thin)
            cell.number_format = "yyyy/m/d;@" if c == 2 else money if c in (3, 4, 5) else "General"
        ws.row_dimensions[r].height = 17
    for c, h in enumerate(HEADS, 1):
        ws.cell(1, c).value = h
    ws.cell(3, 1).value = "合计"
    for c, w in zip("ABCDEFGHIJKLMN", (4.7, 12.2, 12.2, 12.2, 12.2, 26.7, 12.5, 12.5, 2.2, 12.5, 13.5, 1.5, 12.5, 13.5)):
        ws.column_dimensions[c].width = w
    return wb


def rows_hash(rows: list[dict]) -> str:
    return sha(repr([(identity(r), r["type"], r["voucher"]) for r in rows]).encode())[:16]
