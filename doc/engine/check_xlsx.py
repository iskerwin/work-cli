"""Read-only audit of an Excel workbook against the doc skill's conventions.

Usage: uv run check_xlsx.py FILE.xlsx [--json OUT.json]
Exit codes: 0 no errors, 1 errors found, 2 file can't be read.
Findings are candidates to check in context. The workbook is never saved.
Repeats of one rule in one column are reported once, with every cell listed under "cells" in the JSON.
A sheet whose title names a form (验收单, 申请表, 报销单) or whose table ends in a signature block is
checked as a printed form: merges, missing filters and frozen panes aren't reported there.
"""
import argparse
import bisect
import collections
import datetime as dt
import json
import re
import sys
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter

from .legacy import modern

ERROR_VALUES = {"#REF!", "#N/A", "#VALUE!", "#DIV/0!", "#NAME?", "#NUM!", "#NULL!", "#SPILL!", "#CALC!"}
TOTAL_WORDS = ("合计", "总计", "小计", "税金", "税费", "total", "subtotal")
GRAND_WORDS = ("合计", "总计", "total")  # a total that ends the table, unlike a 小计
SECTION = re.compile(r"^\s*[一二三四五六七八九十]+\s*[、.．]")
# Rows that start a signature, party or note block below a form's table.
FOOTER = re.compile(r"^\s*((甲|乙|丙)\s*方|建设单位|施工单位|监理单位|验收单位|使用单位|采购人|供应商|项目负责人|负责人|经办人|审核人?|审批人?|制表人?|签字|签章|盖章)"
                    r"|^\s*(日\s*期|备\s*注|说\s*明|注)\s*[：:]")  # short words need the colon, or 说明书 would end the table
COST = re.compile(r"底价|成本|进价|利润|毛利")
QUOTE = re.compile(r"报价|报价单|quotation", re.I)
FORM_TITLE = re.compile(r"(验收|申请|审批|签收|确认|报销|委托|登记|交接|巡检|巡查)(单|表)")
CODE_WORDS = ("编号", "代码", "账号", "帐号", "身份证", "电话", "手机", "邮编", "code", "id", "no.")
CJK = "一-鿿"
SPACING = re.compile(rf"[{CJK}][A-Za-z0-9]|[A-Za-z0-9][{CJK}]")
DATE_TEXT = re.compile(r"^\s*\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*日?\s*$")
NUMERIC_TEXT = re.compile(r"^\s*-?[\d,]+(\.\d+)?%?\s*$")
A1_REF = re.compile(r"(?<![A-Za-z0-9_.!])(\$?)([A-Z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_(])")
SHEET_REF = re.compile(r"(?:'((?:[^']|'')+)'|([^\s'!=(),+\-*/&<>^:]+))!")
STRING_LIT = re.compile(r'"(?:[^"]|"")*"')
SUM_RANGE = re.compile(r"^=SUM\(\$?([A-Z]{1,3})\$?(\d+):\$?([A-Z]{1,3})\$?(\d+)\)$", re.I)
NUM_LIT = re.compile(r"(?<![A-Za-z0-9_.$:])(\d+\.?\d*)(?![A-Za-z0-9_.:(])")
ROW_FORMULA = re.compile(r"^=ROW\(\s*(?:\$?[A-Z]{1,3}\$?(?P<ref>\d+))?\s*\)-(?P<offset>\d+)$", re.I)
STRUCTURAL = re.compile(r"(?<![A-Z.])(VLOOKUP|HLOOKUP|INDEX|OFFSET|LEFT|RIGHT|MID|ROUND|ROUNDUP|ROUNDDOWN|LARGE|SMALL|CHOOSE)\(")
RATE = re.compile(r"\*\s*(0?\.\d+)(?![\d.])|(?<![\d.])(0?\.\d+)\s*\*")  # a fraction used as a multiplier: a tax or discount rate
TRIVIAL_NUMBERS = {0.0, 1.0, 2.0, 12.0, 100.0, 1000.0}
EDGE_BUDGET = 2_000_000  # running totals make dependencies grow with the square of the row count
REF = re.compile(
    r"(?:(?P<sheet>'(?:[^']|'')+'|[^\s'!=(),+\-*/&<>^:;{}]+)!)?(?<![A-Za-z0-9_.])"
    r"\$?(?P<c1>[A-Z]{1,3})\$?(?P<r1>\d+)(?::\$?(?P<c2>[A-Z]{1,3})\$?(?P<r2>\d+))?(?![A-Za-z0-9_(])"
)


class OverBudget(Exception):
    pass


COLLAPSE_AT = 3  # this many findings of one rule in one column become a single finding
CELL = re.compile(r"^(?P<sheet>.+)!(?P<col>[A-Z]{1,3})(?P<row>\d+)$")


def span(cells, noun="cells"):
    """Name a group of findings: Sheet!A6 for one, Sheet (A6…A64, 48 cells) for many."""
    if len(cells) == 1:
        return cells[0]
    sheet, short = cells[0].rsplit("!", 1)[0], [c.rsplit("!", 1)[-1] for c in cells]
    return f"{sheet} ({len(cells)} {noun})" if noun == "ranges" else f"{sheet} ({short[0]}…{short[-1]}, {len(cells)} {noun})"


class Report:
    def __init__(self):
        self.items = []
        self.seen = set()
        self.rates = collections.defaultdict(lambda: collections.defaultdict(list))

    def add(self, level, rule, where, message, cells=None):
        item = dict(level=level, rule=rule, where=where, message=message)
        if cells:
            item["cells"] = cells
        self.items.append(item)

    def collapsed(self):
        """Merge repeats of one rule in one column (or, for ranges, one sheet) so a long table yields one line."""
        groups = collections.defaultdict(list)
        for i in self.items:
            m = CELL.match(i["where"])
            ranged = i["rule"] in ("MERGE_IN_DATA", "HEADER_ALIGN")  # grouped per sheet, not per column
            key = (i["level"], i["rule"], m["sheet"], m["col"]) if m and not ranged else (i["level"], i["rule"], i["where"].rsplit("!", 1)[0] if ranged else id(i))
            groups[key].append(i)
        out = []
        for key, items in groups.items():
            if len(items) < COLLAPSE_AT:
                out += items
                continue
            cells = [c for i in items for c in i.get("cells", [i["where"]])]
            short = [c.rsplit("!", 1)[-1] for c in cells]
            more = f" and {len(short) - 8} more" if len(short) > 8 else ""
            out.append(dict(level=key[0], rule=key[1], where=span(cells, "ranges" if key[1] == "MERGE_IN_DATA" else "cells"),
                            message=f"{', '.join(short[:8])}{more}. First: {items[0]['message']}", cells=cells))
        return out


def split_args(text):
    """Split the text inside a function call on its top-level commas."""
    args, depth, cur = [], 0, []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            args.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    args.append("".join(cur))
    return args


def calls(formula, name):
    """Yield the argument lists of every call to `name`, including nested ones."""
    for m in re.finditer(rf"(?<![A-Za-z0-9_.]){name}\(", formula, re.I):
        depth, i = 1, m.end()
        while i < len(formula) and depth:
            depth += {"(": 1, ")": -1}.get(formula[i], 0)
            i += 1
        yield split_args(formula[m.end():i - 1])


def relative(formula, row, col):
    """Rewrite A1 references as offsets so a filled-down column compares equal."""
    def sub(m):
        c = openpyxl.utils.column_index_from_string(m.group(2))
        cs = m.group(2) if m.group(1) else f"C[{c - col}]"
        rs = m.group(4) if m.group(3) else f"R[{int(m.group(4)) - row}]"
        return f"{rs}{cs}"
    out = A1_REF.sub(sub, formula)
    # =H6*G6 and =G6*H6 are the same formula: sort the operands of a plain product or sum of references.
    for op in "*+":
        parts = out[1:].split(op)
        if len(parts) > 1 and all(re.fullmatch(r"R(\[-?\d+\]|\d+)C(\[-?\d+\]|[A-Z]{1,3})", p) for p in parts):
            return "=" + op.join(sorted(parts))
    return out


def formula_text(value):
    text = getattr(value, "text", value)  # array formulas carry their text on .text
    return text if isinstance(text, str) and text.startswith("=") else None


def find_header(ws):
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 15)):
        texts = [c for c in row if isinstance(c.value, str) and c.value.strip() and not c.value.startswith("=")]
        if any(c.value.strip() == "序号" for c in texts) or len(texts) >= 3:
            return row[0].row
    return None


def text_of(v):
    return v.strip() if isinstance(v, str) else ""


def is_total_row(ws, row, words=TOTAL_WORDS, columns=range(1, 4)):
    """A total label in the first three columns, or a short one further right (合计 beside the amount)."""
    for col in columns:
        v = ws.cell(row, col).value
        if isinstance(v, str) and any(w in v.lower() for w in words) and (col <= 3 or len(v.replace(" ", "")) <= 8):
            return True
    return False


class Table:
    """The header block and the rows under it, split into data, section, total and footer rows."""

    def __init__(self, ws, header):
        self.ws, self.header = ws, header
        merges = [m for m in ws.merged_cells.ranges if m.size["rows"] * m.size["columns"] <= 10_000]
        self.anchor = {}  # (row, col) of every merged cell that isn't its range's top-left
        for m in merges:
            for r in range(m.min_row, m.max_row + 1):
                for c in range(m.min_col, m.max_col + 1):
                    if (r, c) != (m.min_row, m.min_col):
                        self.anchor[(r, c)] = (m.min_row, m.min_col)
        # A header merged down over two rows (序号 over 符合 / 不符合) makes a two-row header.
        self.header_end = max([m.max_row for m in merges if m.min_row == header and m.max_row <= header + 2] or [header])
        self.columns = {}
        for col in range(1, (ws.max_column or 1) + 1):
            title = None
            for r in range(self.header_end, header - 1, -1):
                v = ws.cell(*self.anchor.get((r, col), (r, col))).value
                if text_of(v) or isinstance(v, (int, float)):
                    title = str(v).strip()
                    break
            if title is None:
                if self.columns:
                    break
                continue
            self.columns[col] = title
        self.serial = next((c for c, t in self.columns.items() if t == "序号"), None)
        self.rows, self.sections, self.totals, self.footer = [], [], [], None
        self.last = self.header_end
        grand = False
        for row in range(self.header_end + 1, ws.max_row + 1):
            values = [ws.cell(row, c).value for c in self.columns]
            if not any(v not in (None, "") for v in values):
                break
            lead = next((text_of(v) for v in values if v not in (None, "")), "")
            if FOOTER.match(lead) and not isinstance(ws.cell(row, self.serial or 1).value, (int, float)):
                self.footer = row
                break
            kind = self.kind(row, values)
            if kind != "total" and grand:
                break  # a second table or notes below the grand total
            self.last = row
            if kind == "total":
                self.totals.append(row)
                grand = grand or (is_total_row(ws, row, GRAND_WORDS, self.columns) and not is_total_row(ws, row, ("小计", "subtotal"), self.columns))
            elif kind == "section":
                self.sections.append(row)
            else:
                self.rows.append(row)

    def kind(self, row, values):
        ws = self.ws
        if is_total_row(ws, row, columns=self.columns):
            return "total"
        serial = ws.cell(row, self.serial).value if self.serial else None
        texts = (text_of(ws.cell(row, c).value) for c in self.columns if c != self.serial)
        label = next((x for x in texts if x and not x.startswith("=")), "")
        if isinstance(serial, str) and re.fullmatch(r"\s*[A-Z]\s*", serial) and not label:
            return "total"  # a lettered summary line (A, B, C) with no item name
        filled = [v for c, v in zip(self.columns, values) if v not in (None, "") and c != self.serial]
        if SECTION.match(text_of(serial) or label) or (len(filled) == 1 and isinstance(filled[0], str) and not formula_text(filled[0])):
            return "section"
        if not filled and len(text_of(serial)) > 2 and not text_of(serial).isdigit() and not formula_text(serial):
            return "section"  # a heading typed into the 序号 cell and merged across the row
        return "data"

    @property
    def is_form(self):
        title = " ".join(text_of(self.ws.cell(r, 1).value) for r in range(1, self.header))
        return self.footer is not None or bool(FORM_TITLE.search(title + self.ws.title))


def serial_value(t, vs, row):
    """The number a 序号 cell shows, or None when it can't be known without recalculating."""
    c = t.ws.cell(row, t.serial)
    f = formula_text(c.value)
    if f:
        m = ROW_FORMULA.match(f)
        if m:
            return int(m["ref"] or row) - int(m["offset"])
        v = vs.cell(row, t.serial).value
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if isinstance(c.value, (int, float)) and not isinstance(c.value, bool):
        return c.value
    if isinstance(c.value, str) and c.value.strip().isdigit():
        return int(c.value)
    return None


def check_serial(rep, t, vs):
    ws, col = t.ws, t.serial
    letter = get_column_letter(col)
    sheet_cell = lambda r: f"{ws.title}!{letter}{r}"
    typed, blank = [], []
    prev, section_starts = None, set()
    for s in t.sections:
        nxt = next((r for r in t.rows if r > s), None)
        if nxt:
            section_starts.add(nxt)
    for row in t.rows:
        if (row, col) in t.anchor:
            continue  # the lower part of a merged 序号, so one item spans several rows
        v = ws.cell(row, col).value
        if v in (None, ""):
            blank.append(sheet_cell(row))
            continue
        if not formula_text(v):
            typed.append(sheet_cell(row))
        n = serial_value(t, vs, row)
        if n is None:
            if not isinstance(v, str) or formula_text(v):
                prev = None  # unknown value; restart the comparison at the next known one
            continue
        restart = row in section_starts and n == 1
        if prev is not None and not restart and n != prev + 1:
            hint = f"; {formula_text(v)} gives {n:g}" if formula_text(v) else ""
            if n == prev:
                rep.add("error", "SERIAL_SEQUENCE", sheet_cell(row), f"序号 {n:g} repeats the row above{hint}")
            else:
                rep.add("error", "SERIAL_SEQUENCE", sheet_cell(row), f"序号 jumps from {prev:g} to {n:g}{hint}")
        prev = n
    grouped = bool(t.sections) or any((r, col) in t.anchor for r in range(t.header_end + 1, t.last + 1))
    fix = "=MAX($%s$%d:%s%d)+1 or =N(%s%d)+1" % (letter, t.header_end, letter, t.rows[0] - 1, letter, t.rows[0] - 1) if grouped else f"=ROW()-{t.rows[0] - 1}"
    if typed:
        rep.add("review", "SERIAL_TYPED", span(typed),
                f"序号 is typed, so it won't renumber when rows change; use {fix}", cells=typed)
    if blank:
        rep.add("review", "SERIAL_BLANK", span(blank),
                "Data rows without a 序号; number them or mark them as part of the item above", cells=blank)



def check_formula(rep, ws, cell, f, sheets, cached):
    where = f"{ws.title}!{cell.coordinate}"
    bare = STRING_LIT.sub('""', f)
    upper = bare.upper()
    if "#REF!" in upper:
        rep.add("error", "BROKEN_REF", where, f"Formula holds a deleted reference: {f}")
    if isinstance(cached, str) and cached in ERROR_VALUES:
        rep.add("error", "ERROR_VALUE", where, f"Evaluates to {cached}: {f}")
    for m in SHEET_REF.finditer(bare):
        name = (m.group(1) or m.group(2) or "").replace("''", "'")
        if name.startswith("["):
            rep.add("review", "EXTERNAL_LINK", where, f"Links to another workbook: {f}")
        elif name and name not in sheets and name != "#REF":
            rep.add("error", "MISSING_SHEET", where, f"Refers to missing sheet {name}: {f}")
    newer = sorted(set(re.findall(r"_XLFN\.(?:_XLWS\.)?([A-Z][A-Z0-9.]*)\(", upper)))
    if newer:
        # Excel writes functions newer than Excel 2007 with an _xlfn. prefix; older Excel and older WPS show #NAME?
        rep.add("review", "NEWER_FUNCTION", where,
                f"Uses {', '.join(newer)}, which older Excel and WPS versions can't calculate (#NAME?); "
                f"fine if every reader has Excel 2021/365 or a current WPS: {f}")
    if re.search(r"(?<![A-Z.])(IFERROR|IFNA)\(", upper):
        rep.add("review", "ERROR_MASK", where, f"Check this isn't hiding a real fault: {f}")
    for args in calls(bare, "VLOOKUP"):
        if len(args) < 4 or args[3].strip().upper() in ("TRUE", "1"):
            rep.add("error", "APPROX_LOOKUP", where, f"VLOOKUP is on approximate match: {f}")
    upgrades = [
        (r"(?<![A-Z.])(VLOOKUP|HLOOKUP)\(", "XLOOKUP (Excel 2021/365 or a current WPS)"),
        (r"INDEX\(.*MATCH\(", "XLOOKUP (Excel 2021/365 or a current WPS)"),
        (r"(?<![A-Z.])CONCATENATE\(", "CONCAT or TEXTJOIN"),
        (r"(?<![A-Z.])(OFFSET|INDIRECT)\(", "INDEX or table references"),
        (r"(?<![A-Z.])SUMPRODUCT\(.*[<>=]", "SUMIFS or COUNTIFS"),
        (r"(?<![A-Z.$])\$?[A-Z]{1,3}:\$?[A-Z]{1,3}(?![A-Z0-9])", "a table reference or bounded range"),
    ]
    for pattern, better in upgrades:
        if re.search(pattern, upper):
            rep.add("info", "BETTER_FORMULA", where, f"Consider {better}: {f}")
    if upper.count("IF(") - upper.count("IFERROR(") - upper.count("SUMIF(") - upper.count("COUNTIF(") >= 3:
        rep.add("info", "BETTER_FORMULA", where, f"Consider IFS or SWITCH for nested IF: {f}")
    for m in RATE.finditer(A1_REF.sub("R", bare)):
        rep.rates[ws.title][float(m[1] or m[2])].append(cell.coordinate)
    # Lookup and range functions take structural numbers such as a column index.
    if not ROW_FORMULA.match(f) and not STRUCTURAL.search(upper):
        # SUBTOTAL 和 AGGREGATE 的第一个参数是功能号，不是写死的数据
        literals = [float(x) for x in NUM_LIT.findall(re.sub(r"(?i)\b(SUBTOTAL|AGGREGATE)\(\s*\d+", r"\1(", A1_REF.sub("", bare)))]
        odd = [x for x in literals if x not in TRIVIAL_NUMBERS]
        key = (ws.title, cell.column, odd[0]) if odd else None
        if odd and key not in rep.seen:
            rep.seen.add(key)
            rep.add("review", "HARDCODED_NUMBER", where, f"Constant {odd[0]:g} inside a formula, here and possibly further down the column: {f}")


def references(bare, own_sheet):
    """Parse a string-free formula into (sheet, min_col, min_row, max_col, max_row) ranges."""
    out = []
    for m in REF.finditer(bare):
        sheet = m["sheet"]
        if sheet:
            sheet = sheet.strip("'").replace("''", "'")
            if "[" in sheet:  # another workbook
                continue
        col = openpyxl.utils.column_index_from_string
        c1, r1, c2, r2 = col(m["c1"]), int(m["r1"]), col(m["c2"] or m["c1"]), int(m["r2"] or m["r1"])
        out.append((sheet or own_sheet, min(c1, c2), min(r1, r2), max(c1, c2), max(r1, r2)))
    return out


def overlaps(a, b):
    return a[0] == b[0] and a[1] <= b[3] and b[1] <= a[3] and a[2] <= b[4] and b[2] <= a[4]


def without_sums(bare):
    """Replace each outermost SUM(...) with a placeholder, keeping the rest of the formula."""
    out, i = [], 0
    for m in re.finditer(r"(?<![A-Za-z0-9_.])SUM\(", bare, re.I):
        if m.start() < i:
            continue
        depth, j = 1, m.end()
        while j < len(bare) and depth:
            depth += {"(": 1, ")": -1}.get(bare[j], 0)
            j += 1
        out += [bare[i:m.start()], "§"]
        i = j
    return "".join(out) + bare[i:]


def check_structure(rep, wb, formulas):
    """Checks that need every formula: circular references, double counting, hidden inputs and broken names."""
    name = lambda key: f"{key[0]}!{get_column_letter(key[2])}{key[1]}"

    def column_index(keep=lambda bare: True):
        index = {}
        for sheet, cells in formulas.items():
            columns = index.setdefault(sheet, {})
            for (row, col), bare in cells.items():
                if keep(bare):
                    columns.setdefault(col, []).append(row)
            for rows in columns.values():
                rows.sort()
        return index

    def cells_in(index, ref, budget):
        """Yield the indexed cells inside a range, spending one unit of budget per cell."""
        sheet, c1, r1, c2, r2 = ref
        for col, rows in index.get(sheet, {}).items():
            if c1 <= col <= c2:
                lo, hi = bisect.bisect_left(rows, r1), bisect.bisect_right(rows, r2)
                budget[0] -= hi - lo
                if budget[0] < 0:
                    raise OverBudget
                for row in rows[lo:hi]:
                    yield (sheet, row, col)

    # Circular references: peel off cells with no dependencies, then cells nothing depends on; what's left is a cycle.
    deps, users = {}, collections.defaultdict(set)
    all_formulas, budget = column_index(), [EDGE_BUDGET]
    try:
        for sheet, cells in formulas.items():
            for (row, col), bare in cells.items():
                key = (sheet, row, col)
                deps[key] = {p for ref in references(bare, sheet) for p in cells_in(all_formulas, ref, budget)}
                for p in deps[key]:
                    users[p].add(key)
    except OverBudget:
        deps, users = {}, collections.defaultdict(set)
        rep.add("review", "CHECK_SKIPPED", "workbook", "Too many formula dependencies to trace, so circular references were not checked. Excel reports them when the file opens.")
    for edges, reverse in ((deps, users), (users, deps)):
        left = {k: len(edges.get(k, ()) & deps.keys()) for k in deps}
        queue = [k for k, n in left.items() if n == 0]
        removed = set()
        while queue:
            k = queue.pop()
            removed.add(k)
            for other in reverse.get(k, ()):
                if other in left and other not in removed:
                    left[other] -= 1
                    if left[other] == 0:
                        queue.append(other)
        for k in removed:
            for other in deps.pop(k, set()):
                users[other].discard(k)
            for other in users.pop(k, set()):
                if other in deps:
                    deps[other].discard(k)
    pending = set(deps)
    iterative = bool(wb.calculation and wb.calculation.iterate)
    while pending:
        stack, group = [pending.pop()], []
        while stack:
            k = stack.pop()
            group.append(k)
            for other in deps.get(k, set()) | users.get(k, set()):
                if other in pending:
                    pending.remove(other)
                    stack.append(other)
        cells = sorted(group, key=lambda k: (k[0], k[1], k[2]))
        note = " Iterative calculation is on, so this may be deliberate." if iterative else ""
        rep.add("review" if iterative else "error", "CIRCULAR_REFERENCE", name(cells[0]), f"Circular reference through {', '.join(name(k) for k in cells[:8])}.{note}")

    # Double counting.
    sum_cells, budget = column_index(lambda bare: "SUM(" in bare.upper()), [EDGE_BUDGET]
    for sheet, cells in formulas.items():
        for (row, col), bare in cells.items():
            where = name((sheet, row, col))
            sums = [[r for arg in args for r in references(arg, sheet)] for args in calls(bare, "SUM")]
            ranges = [r for group in sums for r in group]
            stripped = without_sums(bare)
            added = False
            for m in REF.finditer(stripped):
                before = stripped[:m.start()].rstrip()[-1:]
                after = stripped[m.end():].lstrip()[:1]
                if "+" in (before, after) and any(overlaps(r, ref) for ref in references(m[0], sheet) for r in ranges):
                    added = True
            added = added or any(overlaps(a, b) for group in sums for i, a in enumerate(group) for b in group[i + 1:])
            if added:
                rep.add("error", "DOUBLE_COUNT", where, f"Adds a cell its SUM range already covers: {bare}")
            subtotal = False
            for ref in ranges:
                if ref[1:3] == ref[3:] or budget[0] < 0:
                    continue
                try:
                    inside = list(cells_in(sum_cells, ref, budget))
                except OverBudget:
                    rep.add("review", "CHECK_SKIPPED", "workbook", "Too many SUM ranges to trace, so some subtotal double counting was not checked.")
                    continue
                for inner in inside:
                    if inner == (sheet, row, col) or inner[0] != sheet:
                        continue
                    inner_sums = [r for args in calls(formulas[sheet][inner[1:]], "SUM") for arg in args for r in references(arg, sheet)]
                    if any(overlaps(i, r) for i in inner_sums for r in ranges):
                        subtotal = name(inner)
            if subtotal:
                rep.add("error", "SUBTOTAL_IN_RANGE", where, f"Range includes subtotal {subtotal} and the rows it adds, so they count twice: {bare}")

    # Inputs the reader can't see.
    hidden_rows, hidden_cols = {}, {}
    for ws in wb.worksheets:
        hidden_rows[ws.title] = {r for r, d in ws.row_dimensions.items() if d.hidden}
        hidden_cols[ws.title] = {
            c for key, d in ws.column_dimensions.items() if d.hidden
            for c in range(d.min or openpyxl.utils.column_index_from_string(key), (d.max or openpyxl.utils.column_index_from_string(key)) + 1)
        }
    visible = {ws.title: ws.sheet_state == "visible" for ws in wb.worksheets}
    reported = set()
    for sheet, cells in formulas.items():
        if not visible[sheet]:
            continue
        for (row, col), bare in cells.items():
            if row in hidden_rows[sheet] or col in hidden_cols[sheet]:
                continue
            for ref in references(bare, sheet):
                target, c1, r1, c2, r2 = ref
                if target not in visible:
                    continue
                kind = None
                if not visible[target]:
                    kind = f"hidden sheet {target}"
                elif any(r1 <= r <= r2 for r in hidden_rows[target]):
                    kind = f"hidden rows on {target}"
                elif any(c1 <= c <= c2 for c in hidden_cols[target]):
                    kind = f"hidden columns on {target}"
                if kind and (sheet, kind) not in reported:
                    reported.add((sheet, kind))
                    rep.add("review", "HIDDEN_INPUT", name((sheet, row, col)), f"Visible formula reads {kind}: {bare}")

    # Defined names that point at nothing.
    scoped = [(None, wb.defined_names)] + [(ws.title, ws.defined_names) for ws in wb.worksheets]
    for scope, names in scoped:
        for label, dn in names.items():
            if "#REF!" not in (dn.attr_text or ""):
                continue
            rep.add("error", "BROKEN_NAME", f"{scope or 'workbook'}: {label}", f"Defined name {label} points at {dn.attr_text}")
            pattern = re.compile(rf"(?<![\w.]){re.escape(label)}(?![\w.(])")
            for sheet, cells in formulas.items():
                if scope and sheet != scope:
                    continue
                for (row, col), bare in cells.items():
                    if pattern.search(bare):
                        rep.add("error", "BROKEN_NAME", name((sheet, row, col)), f"Uses broken name {label}: {bare}")


def check_table(rep, ws, header, vs):
    t = Table(ws, header)
    rows, columns = t.rows, t.columns
    if not rows:
        return
    first, final = rows[0], rows[-1]
    if t.serial:
        check_serial(rep, t, vs)

    for col, title in columns.items():
        if col == t.serial:
            continue
        letter = get_column_letter(col)
        cells = [ws.cell(r, col) for r in rows]
        is_code = any(w in title.lower() for w in CODE_WORDS)

        patterns = collections.Counter()
        for c in cells:
            f = formula_text(c.value)
            if f:
                patterns[relative(f, c.row, c.column)] += 1
        if patterns and sum(patterns.values()) * 2 >= len(cells):
            main, count = patterns.most_common(1)[0]
            if count * 2 > len(cells):
                for c in cells:
                    f = formula_text(c.value)
                    if f and relative(f, c.row, c.column) != main:
                        rep.add("error", "COLUMN_DRIFT", f"{ws.title}!{c.coordinate}", f"Differs from the rest of column {letter} ({title}): {f}")
                    elif not f and c.value not in (None, ""):
                        rep.add("error", "TYPED_OVER_FORMULA", f"{ws.title}!{c.coordinate}", f"Typed value {c.value!r} in a formula column ({title})")

        numbers = sum(isinstance(c.value, (int, float)) or bool(formula_text(c.value)) for c in cells)
        for c in cells:
            v = c.value
            where = f"{ws.title}!{c.coordinate}"
            if isinstance(v, str) and not formula_text(v):
                if NUMERIC_TEXT.match(v) and not is_code and not re.match(r"^0\d", v.strip()) and numbers * 2 >= len(cells) - 1:
                    rep.add("error", "NUMBER_AS_TEXT", where, f"Number stored as text: {v!r}")
                if DATE_TEXT.match(v):
                    rep.add("review", "DATE_AS_TEXT", where, f"Date stored as text: {v!r}")
            if isinstance(v, (dt.date, dt.datetime)) and c.number_format.lower() not in ("yyyy-mm-dd", "yyyy-mm-dd;@"):
                rep.add("review", "DATE_FORMAT", where, f"Date format is {c.number_format}, expected yyyy-mm-dd")

        formats = collections.Counter(c.number_format for c in cells if isinstance(c.value, float | int) and not isinstance(c.value, bool))
        if len(formats) > 1:
            rep.add("review", "MIXED_NUMBER_FORMAT", f"{ws.title}!{letter}{first}:{letter}{final}", f"Column {title} mixes formats: {list(formats)}")

        for row in [r for r in t.totals if r > final]:
            c = ws.cell(row, col)
            where = f"{ws.title}!{c.coordinate}"
            if isinstance(c.value, int | float) and not isinstance(c.value, bool):
                details = [vs.cell(r, col).value for r in rows]
                filled = [v for v in details if v not in (None, "")]
                comparable = len(t.totals) == 1 and None not in details and filled and all(isinstance(v, int | float) for v in filled)
                if comparable and abs(sum(filled) - c.value) > 0.005:
                    rep.add("error", "TOTAL_MISMATCH", where, f"Typed total {c.value:g} but the rows above add up to {sum(filled):g}")
                else:
                    rep.add("review", "TYPED_TOTAL", where, f"Total {c.value:g} is typed; use a SUM formula")
            f = formula_text(c.value)
            m = SUM_RANGE.match(f) if f else None
            if m and m.group(1).upper() == letter and m.group(3).upper() == letter:
                lo, hi = int(m.group(2)), int(m.group(4))
                start = first
                if is_total_row(ws, row, ("小计", "subtotal"), columns) and t.sections:
                    # a 小计 adds up only its own section: the data rows after the last section row above it
                    head = max((s for s in t.sections if s < row), default=None)
                    start = next((r for r in rows if head is None or r > head), first)
                if lo > start or hi < final:
                    rep.add("error", "SUM_MISSES_ROWS", where, f"{f} doesn't cover rows {start}-{final}")
                for s in t.sections:
                    v = ws.cell(s, col).value
                    if lo <= s <= hi and isinstance(v, int | float) and not isinstance(v, bool) and v:
                        rep.add("review", "SECTION_VALUE_IN_SUM", f"{ws.title}!{letter}{s}",
                                f"Section row holds a typed {v:g} that {f} at {c.coordinate} also adds; check it isn't a subtotal of rows already counted")

    if not t.is_form:
        skip = set(t.totals) | set(t.sections)
        for merged in ws.merged_cells.ranges:
            if merged.min_row > t.header_end and merged.max_row <= t.last and merged.min_row not in skip:
                rep.add("review", "MERGE_IN_DATA", f"{ws.title}!{merged.coord}", "Merged cells in the data area break sorting and filtering")

    for r in range(header, t.header_end + 1):
        for col in columns:
            c = ws.cell(r, col)
            if c.value not in (None, "") and c.alignment.horizontal not in ("center", "centerContinuous"):
                rep.add("info", "HEADER_ALIGN", f"{ws.title}!{c.coordinate}", "Header isn't centred")
    if not t.is_form:
        if ws.freeze_panes is None:
            rep.add("info", "NO_FREEZE", ws.title, f"Freeze the header on row {t.header_end}")
        if not ws.auto_filter.ref:
            rep.add("info", "NO_FILTER", ws.title, "No autofilter on the table")
    if ws.page_setup.paperSize not in (ws.PAPERSIZE_A4, 9, "9"):
        rep.add("info", "PRINT_PAPER", ws.title, "Paper isn't set to A4")
    if not ws.sheet_properties.pageSetUpPr or not ws.sheet_properties.pageSetUpPr.fitToPage:
        rep.add("info", "PRINT_FIT", ws.title, "Not set to fit one page wide")
    if not ws.print_title_rows and not t.is_form:
        rep.add("info", "PRINT_TITLES", ws.title, "Header row doesn't repeat when printed")


def audit(path):
    rep = Report()
    wb = openpyxl.load_workbook(path)
    values = openpyxl.load_workbook(path, data_only=True)
    sheets = set(wb.sheetnames)
    fonts, sizes = collections.Counter(), collections.Counter()
    uncached = 0
    formulas = {}
    for ws in wb.worksheets:
        vs = values[ws.title]
        if ws.sheet_state != "visible":
            rep.add("review", "HIDDEN_SHEET", ws.title, f"Sheet is {ws.sheet_state}; it was checked too")
        for row in ws.iter_rows():
            for c in row:
                if c.value in (None, ""):
                    continue
                where = f"{ws.title}!{c.coordinate}"
                fonts[c.font.name] += 1
                if isinstance(c.value, int | float) and not isinstance(c.value, bool) and abs(c.value) >= 10**15:
                    rep.add("error", "LONG_DIGITS", where, f"Digit string stored as a number loses digits past the 15th: {c.value}")
                f = formula_text(c.value)
                if f:
                    cached = vs[c.coordinate].value
                    uncached += cached is None
                    check_formula(rep, ws, c, f, sheets, cached)
                    formulas.setdefault(ws.title, {})[(c.row, c.column)] = STRING_LIT.sub('""', f)
                elif isinstance(c.value, str):
                    sizes[c.font.sz] += 1
                    v = c.value
                    if v in ERROR_VALUES:
                        rep.add("error", "ERROR_VALUE", where, f"Holds {v}")
                    if not re.search(r"https?://|@", v) and SPACING.search(v):
                        rep.add("review", "CJK_SPACING", where, f"Add a space between Chinese and Latin or digits: {v!r}")
                    if v != v.strip() or "  " in v or " " in v:
                        rep.add("review", "STRAY_SPACE", where, f"Stray or non-breaking spaces: {v!r}")
        header = find_header(ws)
        if header:
            check_table(rep, ws, header, vs)
    check_structure(rep, wb, formulas)
    if len(fonts) > 1:
        rep.add("review", "MIXED_FONTS", path.name, f"Workbook uses several fonts: {dict(fonts)}")
    if len(sizes) > 3:
        rep.add("review", "MIXED_SIZES", path.name, f"Text uses many sizes: {dict(sizes)}")
    if uncached:
        rep.add("review", "NO_CACHED_VALUES", path.name, f"{uncached} formula cells have no cached result, so error values weren't checked for them. Recalculate and re-run.")
    cost = [n for n in wb.sheetnames if COST.search(n)] + sorted({f"{ws.title}!{c.coordinate}" for ws in wb.worksheets
            for row in ws.iter_rows(max_row=min(ws.max_row, 15)) for c in row if isinstance(c.value, str) and COST.search(c.value) and len(c.value) <= 12})
    if cost and QUOTE.search(path.stem + " ".join(wb.sheetnames)):
        rep.add("review", "COST_DATA", path.name, f"A quotation that also holds cost data ({', '.join(cost[:6])}). Delete it, not hide it, in any copy that goes to a customer")
    for sheet, rates in rep.rates.items():
        if len(rates) > 1:
            where = "; ".join(f"{r:g} at {', '.join(cells[:4])}" for r, cells in sorted(rates.items()))
            rep.add("review", "RATE_MISMATCH", sheet, f"Formulas multiply by different rates ({where}). If they are tax or discount rates, check each is intended and move them into labelled cells")
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("workbook", type=Path)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args(argv)
    try:
        rep = audit(modern(args.workbook))   # an old .xls is checked as Excel's .xlsx copy
    except Exception as exc:  # unreadable, encrypted or non-xlsx input
        print(f"Can't read {args.workbook}: {str(exc).rstrip('.')}.", file=sys.stderr)
        return 2
    order = {"error": 0, "review": 1, "info": 2}
    items = sorted(rep.collapsed(), key=lambda x: order[x["level"]])
    counts = collections.Counter(i["level"] for i in items)
    print(f"{args.workbook.name}: {counts['error']} error, {counts['review']} review, {counts['info']} info")
    for i in items:
        print(f"[{i['level']}] {i['rule']} {i['where']}: {i['message']}")
    if args.json:
        args.json.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if counts["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
