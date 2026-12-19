"""Convert a printed Excel form (验收单, 验收清单, 申请表) into a Word form, text unchanged.

Usage: uv run xlsx_form_to_docx.py IN.xlsx [OUT.docx] [--sheet NAME] [--columns A,B,F:H]
       uv run xlsx_form_to_docx.py LIST.xlsx [OUT.docx] --acceptance equipment|software
                                   [--parties 甲,乙,丙] [--title 标题] [--columns A:G|序号,名称,数量]
       uv run xlsx_form_to_docx.py LIST.xlsx [OUT.docx] --template FORM.docx [--title 标题]

--acceptance turns a plain item list into an acceptance form before converting it:
  equipment (设备)  施工单位调试记录 符合/不符合/说明, 检测、验收结果 合格/不合格/说明, 文件资料;
                    signed by 建设单位, 施工单位, 检测、验收单位
  software (软件)   乙方调试记录, 甲方验收结果, 交付资料 资料名称, a 整体验收结论 row;
                    signed by 甲方（采购及验收单位）, 乙方（供货及部署单位）
The list keeps its title (with 验收 added unless it has it), header, rows, merges and widths,
leaving out rows of totals (总计, 小计, 其中：…, 税额);
the check columns go on its right and the form is fitted to one page where it can be.
--parties replaces the signing parties, --title the title, and --columns keeps only the
columns named (A:G, or A,B,F,H,J,O), in sheet order, e.g. to leave out prices and notes.
--columns also takes header names (名称 finds 产品名称 or 设备名称, see FIELDS). --template fills an
existing Word form instead: its header, check columns and signature block stay, the list's items go
into its item rows by header name, and totals are left out. An old .xls is read through Excel.
Without OUT.docx the form goes next to the list, as IN.docx or, with --acceptance, IN_验收单.docx;
an existing file there is left alone and the script stops.

The sheet is read inside its print area and split into:
  title    rows above the 序号 header row, written as centred paragraphs;
  table    the header (repeated on every page), item rows and full-width rows such as
           结论 / 备注, with the source merges, alignment, bold and sizes. Rows with
           text start at 18 pt (less when the type is shrunk) and grow to fit; empty rows keep their height for writing;
  sign     the trailing rows whose merges split the width into k >= 2 party blocks.
           In Word these become k equal cells, at least 2.5 cm high, whatever the
           column widths above them — Excel cannot do this because the block shares
           its columns with the table. They are kept on one page with the row above.
Everything is one fixed-layout table. Column widths keep the sheet's proportions,
with a floor so short labels (单位, 符合, 不合格) stay on one line. When the sheet is
set to print on one page, the script narrows the top and bottom margins to 1 cm and
then shrinks table type (to 70 %, never below 7 pt) until its height estimate fits;
render the result to confirm. `=ROW()-n` numbering becomes the number it shows.
Text is copied verbatim, line by line.
"""
import argparse
import datetime as dt
from copy import copy
import re
import sys
from pathlib import Path
import unicodedata
from dataclasses import dataclass, field

import openpyxl
from openpyxl.utils import column_index_from_string, get_column_letter, range_boundaries
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from .legacy import modern

LATIN = "Times New Roman"
CELL_PAD_CM = 0.38          # Word's default left + right cell margins
SIGN_MIN_PT = 71            # 2.5 cm, room for a seal
SHORT_LABEL = 4             # labels up to this many characters must fit on one line
FLOOR_SLACK_CM = 0.2        # bold type and font metrics run wider than the estimate
TEXT_ROW_PT = 18            # minimum for a row that holds text; Word grows it to fit
LINE = 1.35                 # Word single spacing for CJK fonts, measured on 仿宋 and 宋体
ROW_PAD_PT = 4
MIN_MARGIN_CM = 1.0         # vertical margin a one-page form may shrink to
MIN_SCALE = 0.7             # floor; Excel fit-to-page usually prints smaller than this


def scaled(size, f):
    return max(7.0, round(size * f * 2) / 2)


HALIGN = {"center": WD_ALIGN_PARAGRAPH.CENTER, "centerContinuous": WD_ALIGN_PARAGRAPH.CENTER,
          "right": WD_ALIGN_PARAGRAPH.RIGHT, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
          "distributed": WD_ALIGN_PARAGRAPH.DISTRIBUTE, "left": WD_ALIGN_PARAGRAPH.LEFT}
VALIGN = {"center": "center", "top": "top", "justify": "center", "distributed": "center"}


@dataclass
class Sheet:
    ws: object
    vals: object
    c1: int
    r1: int
    c2: int
    r2: int
    owner: dict = field(default_factory=dict)   # (r, c) -> (r1, c1, r2, c2) of its merge or itself
    warnings: list = field(default_factory=list)

    def span(self, r, c):
        return self.owner.get((r, c), (r, c, r, c))

    def text(self, r, c):
        cell = self.ws.cell(r, c)
        v = self.vals.cell(r, c).value
        f = cell.value
        if v is None and isinstance(f, str) and f.startswith("="):
            m = re.fullmatch(r"=ROW\(\)-(\d+)", f.replace(" ", ""), re.I)
            if m:
                v = r - int(m.group(1))
            else:
                self.warnings.append(f"{cell.coordinate}: formula {f} has no cached value; left blank")
        if v is None:
            return ""
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        if isinstance(v, (dt.datetime, dt.date)):
            return v.strftime("%Y-%m-%d")
        return str(v)


def load(path, sheet, columns=None):
    """columns: letters and ranges such as "A:G" or "A,B,F,H,J,O" keep only those columns."""
    wb = openpyxl.load_workbook(path)
    vals = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet else wb.active
    s = sheet_from(ws, vals[ws.title])
    return select_columns(s, parse_columns(columns, s)) if columns else s


# What a list calls each field. A column is found by any of these names, so 名称 finds 产品名称 or
# 设备名称 and 规格 finds 规格型号 or 技术参数. 说明 is not an alias of 备注: acceptance forms use it
# for their own check columns.
FIELDS = {
    "序号": ["序号", "编号", "No", "No."],
    "系列": ["产品系列", "系列", "类别", "分类", "产品类别", "设备类别", "设备类型"],
    "名称": ["产品名称", "设备名称", "名称", "品名", "材料名称", "货物名称", "项目名称"],
    "品牌": ["品牌", "厂家", "生产厂家", "制造商"],
    "规格": ["规格型号", "型号规格", "产品型号", "型号", "产品规格", "规格", "规格参数", "技术参数", "参数",
             "产品规格/参数摘要", "产品描述"],
    "单位": ["单位"],
    "数量": ["数量"],
    "单价": ["单价", "单价（元）"],
    "合价": ["合价", "合价（元）", "金额", "金额（元）", "总价"],
    "备注": ["备注", "备注说明", "备注2"],
}


def norm(text):
    return re.sub(r"\s", "", str(text)).replace("(", "（").replace(")", "）")


def field_of(text):
    """The FIELDS key a header or a name given on the command line stands for, or None."""
    t = norm(text)
    for key, names in FIELDS.items():
        if t == key or t in map(norm, names):
            return key
    return None


def header_names(s):
    """Column number -> the texts in its header rows (a merged label counts for every column under it)."""
    header = find_header(s)
    header_end = max(s.span(header, c)[2] for c in range(s.c1, s.c2 + 1))
    out = {c: [] for c in range(s.c1, s.c2 + 1)}
    for r in range(header, header_end + 1):
        for c in range(s.c1, s.c2 + 1):
            b = s.span(r, c)
            t = norm(s.text(b[0], b[1]))
            if t and t not in out[c]:
                out[c].append(t)
    return out


def find_column(names, want):
    """The column whose header is want, or stands for the same field (名称 -> 产品名称); None if there is none."""
    hits = [c for c, ts in names.items() if norm(want) in ts]
    key = field_of(want)
    if not hits and key:
        hits = [c for c, ts in names.items() if any(field_of(t) == key for t in ts)]
    if len(hits) > 1:
        letters = ", ".join(f"{get_column_letter(c)} {'/'.join(names[c])}" for c in hits)
        raise SystemExit(f"--columns: {want} matches several columns ({letters}); use the column letter")
    return hits[0] if hits else None


def parse_columns(spec, s=None):
    """"A,B,F:H,o" -> [1, 2, 6, 7, 8, 15]: column numbers in sheet order, each once.

    A part that is not a letter or a range is a header name such as 名称 or 规格型号; common other
    names for the same field are found too (see FIELDS)."""
    out, names = set(), None
    for part in re.split(r"[,，、\s]+", spec.strip()):
        if not part:
            continue
        m = re.fullmatch(r"([A-Za-z]{1,3})(?::([A-Za-z]{1,3}))?", part)
        if m:
            a = column_index_from_string(m.group(1).upper())
            b = column_index_from_string((m.group(2) or m.group(1)).upper())
            out.update(range(min(a, b), max(a, b) + 1))
            continue
        if s is None or re.fullmatch(r"[\x21-\x7e]+", part) and not field_of(part):
            raise SystemExit(f"--columns takes column letters, ranges such as A,B,F:H or header names, not {part!r}")
        names = names or header_names(s)
        c = find_column(names, part)
        if c is None:
            have = "、".join(dict.fromkeys(t for ts in names.values() for t in ts))
            raise SystemExit(f"--columns: no column called {part}; the header has {have}")
        out.add(c)
    return sorted(out)


def select_columns(s, cols):
    """A new sheet holding only cols of s (values, fonts, alignment, widths, row heights, merges)."""
    from copy import copy
    src = s.ws
    pos = {c: i + 1 for i, c in enumerate(cols)}           # source column -> new column
    wb = openpyxl.Workbook()
    ws = wb.active
    widths = column_widths(src, 1, max(cols))
    for c, i in pos.items():
        ws.column_dimensions[get_column_letter(i)].width = widths[c - 1]
    for r in range(s.r1, s.r2 + 1):
        ws.row_dimensions[r - s.r1 + 1].height = src.row_dimensions[r].height
    done = set()
    for r in range(s.r1, s.r2 + 1):
        for c in cols:
            box = s.span(r, c)
            kept = [pos[x] for x in range(box[1], box[3] + 1) if x in pos]
            if (box, r) in done or box[0] != r:
                continue
            done.add((box, r))
            anchor = src.cell(box[0], box[1])
            v = s.vals.cell(box[0], box[1]).value
            if v is None:
                t = s.text(box[0], box[1])
                v = int(t) if t.isdigit() else (t or None)
            cell = ws.cell(r - s.r1 + 1, kept[0], v)
            cell.font = copy(anchor.font)
            cell.alignment = copy(anchor.alignment)
            if box[2] > box[0] or len(kept) > 1:   # what is left of a merge is consecutive in the new sheet
                ws.merge_cells(start_row=r - s.r1 + 1, start_column=kept[0],
                               end_row=box[2] - s.r1 + 1, end_column=kept[-1])
    ws.page_setup.orientation = src.page_setup.orientation
    if src.sheet_properties.pageSetUpPr is not None and src.sheet_properties.pageSetUpPr.fitToPage:
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToHeight = src.page_setup.fitToHeight
    ws.page_margins = copy(src.page_margins)
    out = sheet_from(ws, ws, (1, 1, len(cols), s.r2 - s.r1 + 1))
    out.warnings = s.warnings
    return out


def sheet_from(ws, vals, bounds=None):
    """A Sheet over ws inside bounds (c1, r1, c2, r2) or its print area; vals is the same sheet with cached values."""
    area = ws.print_area
    if bounds:
        c1, r1, c2, r2 = bounds
    elif area:
        ref = area[0] if isinstance(area, (list, tuple)) else str(area).split(",")[0]
        c1, r1, c2, r2 = range_boundaries(ref.split("!")[-1].replace("$", ""))
    else:
        c1, r1, c2, r2 = range_boundaries(ws.dimensions)
    if not bounds and ws.print_title_rows:
        # rows set to print at the top of every page (顶端标题行) belong to the form even above the print area
        top = int(str(ws.print_title_rows).split(":")[0].replace("$", ""))
        r1 = min(r1, top)
    s = Sheet(ws, vals, c1, r1, c2, r2)
    for m in list(ws.merged_cells.ranges):
        if m.max_col < c1 or m.min_col > c2 or m.max_row < r1 or m.min_row > r2:
            continue
        box = (max(m.min_row, r1), max(m.min_col, c1), m.max_row, min(m.max_col, c2))   # clipped to the area
        if box[:2] != (m.min_row, m.min_col):
            # the merge starts outside the area: its text and style move to the corner that is inside
            # (in memory only; the workbook on disk is not touched)
            ref = m.coord
            for sheet in {id(ws): ws, id(vals): vals}.values():
                if ref in sheet.merged_cells:
                    sheet.unmerge_cells(ref)   # merged cells other than the corner are read-only
                src, dst = sheet.cell(m.min_row, m.min_col), sheet.cell(box[0], box[1])
                dst.value = src.value
                if sheet is ws:
                    dst.font, dst.alignment = copy(src.font), copy(src.alignment)
        for r in range(box[0], m.max_row + 1):
            for c in range(box[1], box[3] + 1):
                s.owner[(r, c)] = box
    while s.r2 > s.r1 and all(not s.text(s.r2, c) for c in range(c1, c2 + 1)) \
            and all(s.span(s.r2, c)[0] == s.r2 for c in range(c1, c2 + 1)):
        s.r2 -= 1
    if not bounds and not area:
        # without a print area the used range can run past the form into formatted but empty columns
        while s.c2 > s.c1 and all(not s.text(r, s.c2) for r in range(s.r1, s.r2 + 1)) \
                and all(s.span(r, s.c2)[1] == s.c2 for r in range(s.r1, s.r2 + 1)):
            s.c2 -= 1
    return s


def column_widths(ws, c1, c2):
    """Excel widths in characters, expanding grouped <col min max> ranges; hidden columns are 0."""
    default = ws.sheet_format.defaultColWidth or (ws.sheet_format.baseColWidth or 8) + 0.71
    out = {c: default for c in range(c1, c2 + 1)}
    for key, dim in ws.column_dimensions.items():
        lo = dim.min or column_index_from_string(key)   # sheets built in memory have no min / max yet
        hi = dim.max or lo
        for c in range(lo, hi + 1):
            if c in out:
                out[c] = 0 if dim.hidden else (dim.width if dim.width else default)
    return [out[c] for c in range(c1, c2 + 1)]


def text_width_cm(text, size_pt):
    units = sum(1 if unicodedata.east_asian_width(ch) in "WF" else 0.55 for ch in text)
    return units * size_pt * 2.54 / 72 + CELL_PAD_CM


def find_header(s):
    for r in range(s.r1, s.r2 + 1):
        if any(s.text(r, c).strip() == "序号" for c in range(s.c1, s.c2 + 1)):
            return r
    for r in range(s.r1, s.r2 + 1):   # no 序号: first row with three or more filled cells
        if sum(bool(s.text(r, c)) and s.span(r, c)[:2] == (r, c) for c in range(s.c1, s.c2 + 1)) >= 3:
            return r
    sys.exit("no header row found (expected a 序号 cell)")


def segments(s, r):
    """Column spans that make up row r, left to right."""
    out, c = [], s.c1
    while c <= s.c2:
        b = s.span(r, c)
        out.append((b[1], b[3]))
        c = b[3] + 1
    return out


def find_signature(s, header_end):
    rows, k = [], None
    for r in range(s.r2, header_end, -1):
        seg = segments(s, r)
        if len(seg) >= 2 and all(b - a >= 1 for a, b in seg) and k in (None, len(seg)):
            rows.insert(0, r); k = len(seg)
        else:
            break
    return rows, (k or 0)


def fit_widths(src, floors, usable):
    px = [w * 7 + 5 if w else 0 for w in src]
    fixed = {}
    while True:
        free = [i for i in range(len(px)) if i not in fixed and px[i]]
        room = usable - sum(fixed.values())
        total = sum(px[i] for i in free) or 1
        w = {i: room * px[i] / total for i in free}
        low = [i for i in free if w[i] < floors[i]]
        if not low:
            break
        for i in low:
            fixed[i] = floors[i]
    out = [fixed.get(i, w.get(i, 0)) for i in range(len(px))]
    if sum(fixed.values()) > usable:
        raise SystemExit("short labels alone are wider than the page; use landscape or smaller type")
    return out


def body_font(s, first_row):
    names = [s.ws.cell(r, c).font.name for r in range(first_row, s.r2 + 1) for c in range(s.c1, s.c2 + 1)
             if s.ws.cell(r, c).value is not None and s.ws.cell(r, c).font.name]
    cjk = [n for n in names if any(ord(ch) > 127 for ch in n)]
    return max(set(cjk), key=cjk.count) if cjk else "宋体"



# ---------- plain list -> acceptance form ----------

TEMPLATES = {
    "equipment": {
        "groups": [("施工单位调试记录", ["符合", "不符合", "说明"]), ("检测、验收结果", ["合格", "不合格", "说明"]),
                   ("文件资料", ["提供产品合格证、安装使用说明及检测报告"])],
        "widths": [5, 6.5, 8.7, 5, 6.5, 8.7, 18],
        "notes": [],
        "parties": ["建设单位", "施工单位", "检测、验收单位"],
        "sign": "项目负责人（签字）\n年　月　日",
    },
    "software": {
        "groups": [("乙方调试记录", ["符合", "不符合", "说明"]), ("甲方验收结果", ["合格", "不合格", "说明"]),
                   ("交付资料", ["资料名称"])],
        "widths": [5.5, 6.5, 8.5, 5.5, 6.5, 8.5, 14],
        "notes": ["整体验收结论及待整改事项"],
        "parties": ["甲方（采购及验收单位）", "乙方（供货及部署单位）"],
        "sign": "代表签字：\n年　月　日",
    },
}
TEMPLATE_NAMES = {"equipment": "equipment", "设备": "equipment", "software": "software", "软件": "software"}


def acceptance_title(text):
    """A list's title as an acceptance title: 设备清单 -> 设备验收清单, 设备 -> 设备验收单."""
    if "验收" in text:
        return text
    return text[:-2] + "验收清单" if text.endswith("清单") else text + "验收单"


TOTAL_ROW = re.compile(r"\s*(总计|合计|小计|其中|税额|税金|总价|总金额)")


def is_total_row(s, r):
    """A row of totals: its first filled cell starts with 总计, 合计, 小计, 其中, 税额 ...; an item row starts with a number."""
    for a, _ in segments(s, r):
        t = s.text(r, a)
        if t.strip():
            return bool(TOTAL_ROW.match(t))
    return False


def title_from_name(stem, template):
    """A title from a file name when the list has none: 黄埔海关采购清单_20261116 -> 黄埔海关设备验收清单."""
    base = re.sub(r"[_\-\s]*(v?\d[\d.]*|\d{8})$", "", stem)                       # _20261116, _v1.0
    base = re.sub(r"(采购|报价|设备|材料|软件|物资)*(清单|明细|单|表)$", "", base)    # 采购清单, 报价单, 设备材料清单
    return base + ("软件" if template == "software" else "设备") + "验收清单"


def build_acceptance(s, template, parties=None, title=None, name=None):
    """Lay a plain item list out as an acceptance form on a new sheet and return a Sheet over it.

    Keeps the title, header, item rows, merges, fonts and widths of the list, drops a signature
    block it already has, then adds the template's check columns on the right, its note rows
    and one signature block per party."""
    from copy import copy
    from openpyxl.styles import Alignment, Font

    tpl = TEMPLATES[template]
    parties = parties or tpl["parties"]
    src = s.ws
    header = find_header(s)
    header_end = max(s.span(header, c)[2] for c in range(s.c1, s.c2 + 1))
    old_sign, _ = find_signature(s, header_end)
    last = (old_sign[0] - 1) if old_sign else s.r2
    if any(s.text(r, c) in ("合格", "符合") for r in range(header, header_end + 1) for c in range(s.c1, s.c2 + 1)):
        s.warnings.append("the list already has 合格 / 符合 columns; it may be an acceptance form already")

    n_items = s.c2 - s.c1 + 1
    subs = [sub for _, group in tpl["groups"] for sub in group]
    ncols = n_items + len(subs)
    if ncols < 2 * len(parties):
        raise SystemExit(f"{len(parties)} parties need at least {2 * len(parties)} columns")
    font_name = body_font(s, header)
    hdr_font = copy(src.cell(header, s.c1).font)
    hdr_size = hdr_font.sz or 10
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "验收单"
    r = 1
    lines = []
    for rr in range(s.r1, header):
        for a, _ in segments(s, rr):
            t = s.text(rr, a)
            if s.span(rr, a)[0] == rr and t:
                lines.append((t, src.cell(rr, a)))
    if title:
        t0 = title
    elif lines:
        t0 = acceptance_title(lines[0][0])
    else:
        t0 = title_from_name(name or "", template)
        s.warnings.append(f"the list has no title row; titled {t0} from the file name (use --title to change it)")
    ws.cell(r, 1, t0).font = Font(name=font_name, size=(lines[0][1].font.sz if lines else 14) or 14, bold=True)
    ws.cell(r, 1).alignment = center
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncols)
    for t, cell in lines[1:]:
        r += 1
        ws.cell(r, 1, t).font = copy(cell.font)
        ws.cell(r, 1).alignment = copy(cell.alignment)
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncols)

    # header: the list's own rows, at least two, with the template groups above their columns
    h0 = r + 1
    src_h = header_end - header + 1
    hh = max(2, src_h)
    off = h0 - header
    for rr in range(header, header_end + 1):
        ws.row_dimensions[rr + off].height = src.row_dimensions[rr].height
        for c in range(s.c1, s.c2 + 1):
            if s.span(rr, c)[:2] == (rr, c):
                cell = ws.cell(rr + off, c - s.c1 + 1, s.text(rr, c) or None)
                cell.font = copy(src.cell(rr, c).font)
                a = src.cell(rr, c).alignment
                cell.alignment = copy(a) if a.horizontal else center
    # source merges move with the header; cells reaching its last row stretch to the new last row
    for rr in range(header, header_end + 1):
        for c in range(s.c1, s.c2 + 1):
            b = s.span(rr, c)
            if b[:2] != (rr, c):
                continue
            end_r = h0 + hh - 1 if b[2] == header_end else b[2] + off
            if end_r > rr + off or b[3] > b[1]:
                ws.merge_cells(start_row=rr + off, start_column=c - s.c1 + 1, end_row=end_r, end_column=b[3] - s.c1 + 1)
    col = n_items + 1
    for group, items in tpl["groups"]:
        g = ws.cell(h0, col, group)
        g.font = Font(name=font_name, size=hdr_size, bold=True); g.alignment = center
        if len(items) > 1 or hh > 2:
            ws.merge_cells(start_row=h0, start_column=col, end_row=h0 + hh - 2, end_column=col + len(items) - 1)
        for i, sub in enumerate(items):
            c = ws.cell(h0 + hh - 1, col + i, sub)
            c.font = Font(name=font_name, size=hdr_size if len(sub) <= 4 else max(7, hdr_size - 1), bold=True)
            c.alignment = center
        col += len(items)
    r = h0 + hh - 1

    # item rows; totals (总计, 小计, 其中：设备费, 税额) are left out, since nothing is checked against them
    kept = [rr for rr in range(header_end + 1, last + 1) if not is_total_row(s, rr)]
    if len(kept) < last - header_end:
        s.warnings.append(f"left out {last - header_end - len(kept)} total rows (总计, 小计, 其中, 税额)")
    new_row = {rr: r + 1 + i for i, rr in enumerate(kept)}
    for rr in kept:
        ws.row_dimensions[new_row[rr]].height = src.row_dimensions[rr].height
        for c in range(s.c1, s.c2 + 1):
            if s.span(rr, c)[:2] != (rr, c):
                continue
            v = s.vals.cell(rr, c).value
            if v is None:
                t = s.text(rr, c)
                v = int(t) if t.isdigit() else (t or None)
            cell = ws.cell(new_row[rr], c - s.c1 + 1, v)
            cell.font = copy(src.cell(rr, c).font)
            cell.alignment = copy(src.cell(rr, c).alignment)
    for b in set(s.owner.values()):
        # a merge is kept when all its rows are, so it stays one consecutive block
        rows = range(b[0], b[2] + 1)
        if all(x in new_row for x in rows) and (b[2] > b[0] or b[3] > b[1]):
            ws.merge_cells(start_row=new_row[b[0]], start_column=b[1] - s.c1 + 1,
                           end_row=new_row[b[2]], end_column=b[3] - s.c1 + 1)
    r += len(kept)

    # note rows: a label, then an empty row to write in
    for note in tpl["notes"]:
        r += 1
        c = ws.cell(r, 1, note); c.font = Font(name=font_name, size=hdr_size, bold=True); c.alignment = center
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncols)
        r += 1
        ws.row_dimensions[r].height = 40
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncols)

    # signature block: one block per party, columns split as evenly as they go
    k = len(parties)
    cuts = [round(i * ncols / k) for i in range(k + 1)]
    for i, party in enumerate(parties):
        a, b = cuts[i] + 1, cuts[i + 1]
        c = ws.cell(r + 1, a, party); c.font = Font(name=font_name, size=hdr_size, bold=True); c.alignment = center
        c = ws.cell(r + 2, a, tpl["sign"]); c.font = Font(name=font_name, size=hdr_size)
        c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        ws.merge_cells(start_row=r + 1, start_column=a, end_row=r + 1, end_column=b)
        ws.merge_cells(start_row=r + 2, start_column=a, end_row=r + 2, end_column=b)
    ws.row_dimensions[r + 2].height = 50
    r += 2

    for i, w in enumerate(column_widths(src, s.c1, s.c2) + tpl["widths"]):
        ws.column_dimensions[get_column_letter(i + 1)].width = w
    ws.page_setup.orientation = "landscape"
    # an acceptance form is meant for one page: the converter shrinks it that far and no further
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToHeight = 1
    ws.page_margins = copy(src.page_margins)
    ws.print_area = f"A1:{get_column_letter(ncols)}{r}"
    out = sheet_from(ws, ws)
    out.warnings = s.warnings
    return out


# ---------- plain list -> a Word form the user supplies ----------

def tc_text(tc):
    return "".join(t.text or "" for t in tc.iter(qn("w:t"))).strip()


def set_tc_text(tc, text):
    """Replace a cell's text, keeping the first run's formatting (font, size, bold) and the paragraph's."""
    from copy import deepcopy
    ps = tc.findall(qn("w:p"))
    for p in ps[1:]:
        tc.remove(p)
    p = ps[0]
    runs = p.findall(qn("w:r"))
    proto = deepcopy(runs[0]) if runs else None
    for r in runs:
        p.remove(r)
    lines = str(text).split("\n") if text not in (None, "") else []
    for i, line in enumerate(lines):
        r = deepcopy(proto) if proto is not None else el("w:r")
        for child in list(r):
            if child.tag != qn("w:rPr"):
                r.remove(child)
        if i:
            r.append(el("w:br"))
        t = el("w:t"); t.text = line
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        r.append(t)
        p.append(r)


def grid_cells(tr):
    """[(first grid column, last grid column, tc)] for a table row."""
    out, g = [], 0
    for tc in tr.findall(qn("w:tc")):
        pr = tc.find(qn("w:tcPr"))
        span = pr.find(qn("w:gridSpan")) if pr is not None else None
        n = int(span.get(qn("w:val"))) if span is not None else 1
        out.append((g, g + n - 1, tc)); g += n
    return out


def template_layout(tbl):
    """Find the header rows, the first item row (its first cell is a number) and the item block in a Word form."""
    trs = tbl.findall(qn("w:tr"))
    first = next((i for i, tr in enumerate(trs) if tc_text(tr.findall(qn("w:tc"))[0]).isdigit()), None)
    if first is None:
        raise SystemExit("--template: no item row found in the template's table (a row whose first cell is 1)")
    shape = len(trs[first].findall(qn("w:tc")))
    last = first
    for i in range(first + 1, len(trs)):
        tcs = trs[i].findall(qn("w:tc"))
        if len(tcs) == shape and (tc_text(tcs[0]).isdigit() or not any(tc_text(tc) for tc in tcs)):
            last = i
        elif len(tcs) == 1 and i + 1 < len(trs) and tc_text(trs[i + 1].findall(qn("w:tc"))[0]).isdigit():
            last = i   # a section row between items
        else:
            break
    labels = []   # per item cell: the lowest header text above it
    for g0, _, _ in grid_cells(trs[first]):
        label = ""
        for tr in trs[:first]:
            for a, b, tc in grid_cells(tr):
                if a <= g0 <= b and tc_text(tc):
                    label = tc_text(tc)
        labels.append(label)
    return trs, first, last, labels


def fill_template(s, template, dst, title=None, name=None, kind="equipment"):
    """Put a plain list's items into a Word form (its header, check columns and signature block stay as they are).

    Template columns are matched to the list's by header name (see FIELDS); 序号 is renumbered when the
    list has none. Totals are left out and a section row becomes one merged row."""
    from copy import deepcopy
    doc = Document(template)
    tbl = doc.element.body.find(qn("w:tbl"))
    if tbl is None:
        raise SystemExit(f"--template: {template} has no table")
    trs, first, last, labels = template_layout(tbl)
    names = header_names(s)
    header = find_header(s)
    header_end = max(s.span(header, c)[2] for c in range(s.c1, s.c2 + 1))
    sign, _ = find_signature(s, header_end)
    end = (sign[0] - 1) if sign else s.r2
    src_col = [find_column(names, lab) if lab and field_of(lab) else None for lab in labels]
    missing = [lab for lab, c in zip(labels, src_col) if lab and field_of(lab) and c is None and field_of(lab) != "序号"]
    if missing:
        s.warnings.append(f"template columns with no matching list column, left empty: {'、'.join(missing)}")
    proto = trs[first]
    grid = grid_cells(proto)[-1][1] + 1
    anchor = trs[last].getnext()
    rows = [r for r in range(header_end + 1, end + 1) if not is_total_row(s, r)]
    if len(rows) < end - header_end:
        s.warnings.append(f"left out {end - header_end - len(rows)} total rows (总计, 小计, 其中, 税额)")
    n = 0
    for r in rows:
        texts = [s.text(r, a) for a, _ in segments(s, r)]
        if not any(t.strip() for t in texts):
            continue
        tr = deepcopy(proto)
        tcs = tr.findall(qn("w:tc"))
        if len(segments(s, r)) == 1:   # a section row: one cell across the table
            for tc in tcs[1:]:
                tr.remove(tc)
            pr = tcs[0].find(qn("w:tcPr"))
            if pr is None:
                pr = el("w:tcPr"); tcs[0].insert(0, pr)
            for old in pr.findall(qn("w:gridSpan")):
                pr.remove(old)
            pr.insert(0, el("w:gridSpan", **{"w:val": grid}))
            set_tc_text(tcs[0], texts[0])
            from docx.text.run import Run
            for run in tcs[0].iter(qn("w:r")):
                Run(run, None).bold = True   # python-docx keeps rPr children in schema order
        else:
            n += 1
            for tc, lab, c in zip(tcs, labels, src_col):
                if c is not None:
                    set_tc_text(tc, s.text(r, c))
                elif field_of(lab) == "序号":
                    set_tc_text(tc, n)
                else:
                    set_tc_text(tc, "")
        if anchor is not None:
            anchor.addprevious(tr)
        else:
            tbl.append(tr)
    for tr in trs[first:last + 1]:
        tbl.remove(tr)
    # title: the list's, or one from the file name, in the template's first paragraph with text
    lines = [s.text(r, a) for r in range(s.r1, header) for a, _ in segments(s, r)
             if s.span(r, a)[0] == r and s.text(r, a).strip()]
    t0 = title or (acceptance_title(lines[0]) if lines else title_from_name(name or "", kind))
    for p in doc.paragraphs:
        if p.text.strip():
            runs = p.runs
            runs[0].text = t0
            for extra in runs[1:]:
                extra._r.getparent().remove(extra._r)
            break
    doc.save(dst)
    return {"title": t0, "items": n, "columns": dict(zip(labels, [get_column_letter(c) if c else "" for c in src_col])),
            "warnings": s.warnings}


# ---------- docx helpers ----------

def el(tag, **attrs):
    e = OxmlElement(tag)
    for k, v in attrs.items():
        e.set(qn(k), str(v))
    return e


def write_lines(container_p_factory, text, cell, size, bold, default_align):
    lines = text.split("\n") if text else [""]
    h = cell.alignment.horizontal
    align = HALIGN.get(h, default_align)
    for line in lines:
        p = container_p_factory()
        p.alignment = align
        if line:
            run = p.add_run(line)
            run.bold = bold
            run.font.size = Pt(size)
            if cell.font.i:
                run.italic = True
            if cell.font.u:
                run.underline = True


def convert(s, dst):
    ws = s.ws
    header = find_header(s)
    header_end = max(s.span(header, c)[2] for c in range(s.c1, s.c2 + 1))
    sign_rows, k = find_signature(s, header_end)
    table_rows = [r for r in range(header, s.r2 + 1) if r not in sign_rows and not ws.row_dimensions[r].hidden]
    cjk_font = body_font(s, header)

    doc = Document()
    sec = doc.sections[0]
    src_w = column_widths(ws, s.c1, s.c2)
    landscape = ws.page_setup.orientation == "landscape" or sum(src_w) > 110
    if landscape:
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = Cm(29.7), Cm(21.0)
    else:
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    pm = ws.page_margins
    side = max(1.0, min(2.5, (pm.left or 0.7) * 2.54)) if pm else 1.5
    vert = max(1.0, min(2.5, (pm.top or 0.75) * 2.54)) if pm else 1.5
    sec.left_margin = sec.right_margin = Cm(side)
    sec.top_margin = sec.bottom_margin = Cm(vert)
    usable = (29.7 if landscape else 21.0) - 2 * side

    normal = doc.styles["Normal"]
    normal.font.name = LATIN
    normal.font.size = Pt(10)
    rpr = normal.element.get_or_add_rPr()
    rpr.rFonts.set(qn("w:eastAsia"), cjk_font)
    pf = normal.paragraph_format
    pf.space_before = pf.space_after = Pt(0)
    pf.line_spacing = 1.0
    settings = doc.settings.element
    compat = settings.find(qn("w:compat"))
    if compat is None:
        compat = el("w:compat"); settings.append(compat)
    for cs in compat.findall(qn("w:compatSetting")):
        if cs.get(qn("w:name")) == "compatibilityMode":
            compat.remove(cs)
    compat.append(el("w:compatSetting", **{"w:name": "compatibilityMode",
                                            "w:uri": "http://schemas.microsoft.com/office/word", "w:val": 15}))

    # title block
    body = doc.element.body
    for r in range(s.r1, header):
        for a, _ in segments(s, r):
            t = s.text(r, a)
            if s.span(r, a)[0] == r and t:
                cell = ws.cell(r, a)
                write_lines(doc.add_paragraph, t, cell, cell.font.sz or 10, bool(cell.font.b),
                            WD_ALIGN_PARAGRAPH.CENTER)
    if doc.paragraphs:
        doc.paragraphs[-1].paragraph_format.space_after = Pt(6)

    # column widths with one-line floors for short labels
    floors = [0.0] * len(src_w)
    for r in table_rows:
        for c in range(s.c1, s.c2 + 1):
            b = s.span(r, c)
            if b[:2] != (r, c) or b[1] != b[3]:
                continue
            t = s.text(r, c)
            if t and "\n" not in t and len(t) <= SHORT_LABEL:
                i = c - s.c1
                floors[i] = max(floors[i], text_width_cm(t, ws.cell(r, c).font.sz or 10) + FLOOR_SLACK_CM)
    widths = fit_widths(src_w, floors, usable)
    edges = [0.0]
    for w in widths:
        edges.append(edges[-1] + w)
    total = edges[-1]
    sign_edges = [total * i / k for i in range(k + 1)] if k else []
    tw = lambda cm: int(round(cm / 2.54 * 1440))
    grid = sorted({tw(x) for x in edges + sign_edges})

    def gspan(x0, x1):
        return grid.index(tw(x1)) - grid.index(tw(x0))

    tbl = el("w:tbl")
    tblPr = el("w:tblPr")
    tblPr.append(el("w:tblW", **{"w:w": grid[-1], "w:type": "dxa"}))
    tblPr.append(el("w:jc", **{"w:val": "center"}))
    borders = el("w:tblBorders")
    for side_name in ("top", "left", "bottom", "right", "insideH", "insideV"):
        borders.append(el(f"w:{side_name}", **{"w:val": "single", "w:sz": 4, "w:space": 0, "w:color": "000000"}))
    tblPr.append(borders)
    tblPr.append(el("w:tblLayout", **{"w:type": "fixed"}))
    tblPr.append(el("w:tblLook", **{"w:val": "0000"}))
    tbl.append(tblPr)
    g = el("w:tblGrid")
    prev = 0
    for x in grid[1:]:
        g.append(el("w:gridCol", **{"w:w": x - prev})); prev = x
    tbl.append(g)

    from docx.table import _Cell

    hdr_rows = set(range(header, header_end + 1))
    main_x = lambda i, a, b: (edges[a - s.c1], edges[b - s.c1 + 1])
    sign_x = lambda i, a, b: (sign_edges[i], sign_edges[i + 1])
    plan = [(r, main_x, r in hdr_rows, False) for r in table_rows]
    plan += [(r, sign_x, False, j == len(sign_rows) - 1) for j, r in enumerate(sign_rows)]

    def min_height(r, last_sign, f):
        """Floor for row r at type scale f: text rows shrink with their type, empty rows are for handwriting."""
        src = ws.row_dimensions[r].height or ws.sheet_format.defaultRowHeight or 15
        if last_sign:
            return max(src, SIGN_MIN_PT)
        has_text = any(s.span(r, a)[0] == r and s.text(r, a) for a, _ in segments(s, r))
        return min(src, TEXT_ROW_PT) * f if has_text else src

    def est_height(r, xedge, last_sign, f):
        need = min_height(r, last_sign, f)
        for idx, (a, b) in enumerate(segments(s, r)):
            box = s.span(r, a)
            t = s.text(r, a)
            if box[0] != r or box[2] != r or not t:
                continue
            x0, x1 = xedge(idx, a, b)
            size = scaled(ws.cell(r, a).font.sz or 10, f)
            room = max(x1 - x0 - CELL_PAD_CM, 0.3)
            lines = sum(max(1, -(-(text_width_cm(ln, size) - CELL_PAD_CM) // room)) for ln in t.split("\n"))
            need = max(need, lines * size * LINE + ROW_PAD_PT)
        return need

    # 适应一页：源表设了「缩放到一页」时，整体缩小表内字号直到估算高度放得下
    fit = ws.sheet_properties.pageSetUpPr is not None and ws.sheet_properties.pageSetUpPr.fitToPage \
        and (ws.page_setup.fitToHeight in (None, 1))
    title_pt = sum(scaled(p.runs[0].font.size.pt if p.runs else 10, 1) * LINE for p in doc.paragraphs) + 6
    usable_pt = lambda v: ((21.0 if landscape else 29.7) - 2 * v) / 2.54 * 72 - title_pt - 4
    total_pt = lambda f: sum(est_height(r, x, ls, f) for r, x, _, ls in plan)
    f = 1.0
    if fit:
        if total_pt(f) > usable_pt(vert) and vert > MIN_MARGIN_CM:   # narrower margins before smaller type
            vert = MIN_MARGIN_CM
            sec.top_margin = sec.bottom_margin = Cm(vert)
        while f > MIN_SCALE and total_pt(f) > usable_pt(vert):
            f = round(f - 0.05, 2)
        if total_pt(f) > usable_pt(vert):
            s.warnings.append("may not fit one page even at the smallest type; check the render")
        # subtitles (位置, 项目, 合同编号) shrink with the table; the title keeps its size
        for p in doc.paragraphs[1:]:
            for run in p.runs:
                if run.font.size:
                    run.font.size = Pt(scaled(run.font.size.pt, f))

    from docx.table import _Cell

    def add_row(r, xedge, is_header, last_sign):
        tr = el("w:tr")
        trPr = el("w:trPr")
        trPr.append(el("w:cantSplit"))
        trPr.append(el("w:trHeight", **{"w:val": int(min_height(r, last_sign, f) * 20), "w:hRule": "atLeast"}))
        if is_header:
            trPr.append(el("w:tblHeader"))
        tr.append(trPr)
        for idx, (a, b) in enumerate(segments(s, r)):
            box = s.span(r, a)
            x0, x1 = xedge(idx, a, b)
            tc = el("w:tc")
            tcPr = el("w:tcPr")
            tcPr.append(el("w:tcW", **{"w:w": tw(x1) - tw(x0), "w:type": "dxa"}))
            n = gspan(x0, x1)
            if n > 1:
                tcPr.append(el("w:gridSpan", **{"w:val": n}))
            if box[0] != box[2]:
                tcPr.append(el("w:vMerge", **({"w:val": "restart"} if box[0] == r else {})))
            anchor = ws.cell(box[0], box[1])
            tcPr.append(el("w:vAlign", **{"w:val": VALIGN.get(anchor.alignment.vertical, "bottom")}))
            tc.append(tcPr)
            tr.append(tc)
            tc.append(el("w:p"))
            if box[0] == r:
                cell = _Cell(tc, None)
                t = s.text(r, a)
                num = isinstance(s.vals.cell(r, a).value, (int, float)) or (t.isdigit() and anchor.data_type == "f")
                dflt = WD_ALIGN_PARAGRAPH.RIGHT if num else WD_ALIGN_PARAGRAPH.LEFT
                made = []
                def new_p():
                    made.append(1)
                    return cell.paragraphs[0] if len(made) == 1 else cell.add_paragraph()
                write_lines(new_p, t, anchor, scaled(anchor.font.sz or 10, f), bool(anchor.font.b), dflt)
        tbl.append(tr)

    for r, xedge, is_header, last_sign in plan:
        add_row(r, xedge, is_header, last_sign)
    # keep the signature block in one piece, together with the full-width rows just above it
    # (结论, 备注 and their writing rows) and the last item row
    rows = tbl.findall(qn("w:tr"))
    tail = 0
    for r in reversed(table_rows):
        if len(segments(s, r)) != 1:
            break
        tail += 1
    for tr in rows[len(rows) - len(sign_rows) - tail - 1:-1] if sign_rows else []:
        for p in tr.iter(qn("w:p")):
            pPr = p.find(qn("w:pPr"))
            if pPr is None:
                pPr = el("w:pPr"); p.insert(0, pPr)
            pPr.insert(0, el("w:keepNext"))

    body.insert(list(body).index(body[-1]), tbl)   # before sectPr
    # Word needs a paragraph after a table; keep it tiny
    tail = el("w:p")
    tail_pPr = el("w:pPr"); tail_rPr = el("w:rPr")
    tail_rPr.append(el("w:sz", **{"w:val": 2})); tail_pPr.append(tail_rPr); tail.append(tail_pPr)
    body.insert(list(body).index(body[-1]), tail)
    doc.save(dst)
    return {"header_rows": sorted(hdr_rows), "table_rows": len(table_rows), "parties": k,
            "signature_rows": sign_rows, "widths_cm": [round(w, 2) for w in widths],
            "font": cjk_font, "landscape": landscape, "type_scale": f, "warnings": s.warnings}


def looks_like_plain_list(s):
    """No 合格 / 符合 check columns in the header and no signature block under the table."""
    header = find_header(s)
    header_end = max(s.span(header, c)[2] for c in range(s.c1, s.c2 + 1))
    checks = any(s.text(r, c).strip() in ("合格", "符合", "不合格", "不符合")
                 for r in range(header, header_end + 1) for c in range(s.c1, s.c2 + 1))
    return not checks and not find_signature(s, header_end)[0]


def default_output(src, acceptance=None):
    """The form's path when none is given: next to the list, IN.docx or IN_验收单.docx."""
    return src.with_name(src.stem + ("_验收单" if acceptance else "") + ".docx")


def make(src, dst, *, sheet=None, acceptance=None, parties=None, title=None, columns=None, template=None):
    """Write the form to dst. Returns its title, whether a plain list was copied as is, and the layout facts."""
    name = Path(src).stem
    s = load(modern(src), sheet, columns)   # an old .xls is read through Excel's .xlsx copy
    if template:
        tpl = modern(template)
        if acceptance:
            kind = TEMPLATE_NAMES[acceptance]
        else:   # a software form names 乙方调试记录 / 甲方验收结果 in its header
            text = "".join(t.text or "" for t in Document(tpl).element.body.iter(qn("w:t")))
            kind = "software" if re.search(r"乙方调试|甲方验收|软件", text) else "equipment"
        return {"title": title, "plain": False, "info": fill_template(s, tpl, dst, title, name, kind)}
    if acceptance:
        names = [p.strip() for p in re.split(r"[,，、]", parties) if p.strip()] if parties else None
        s = build_acceptance(s, TEMPLATE_NAMES[acceptance], names, title, name)
    plain = not acceptance and looks_like_plain_list(s)
    return {"title": s.ws.cell(1, 1).value, "plain": plain, "info": convert(s, dst)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src"); ap.add_argument("dst", nargs="?"); ap.add_argument("--sheet")
    ap.add_argument("--acceptance", choices=sorted(TEMPLATE_NAMES),
                    help="turn a plain item list into an acceptance form: equipment (设备) or software (软件)")
    ap.add_argument("--parties", help="signature parties, comma-separated; replaces the template's")
    ap.add_argument("--title", help="form title; by default the list's, with 验收 added")
    ap.add_argument("--columns", help="use only these columns, as letters (A:G, A,B,F,H) or header names (序号,名称,规格,数量)")
    ap.add_argument("--template", help="a Word form to fill with the list's items, e.g. an earlier acceptance form")
    a = ap.parse_args(argv)
    if (a.parties or a.title) and not (a.acceptance or a.template):
        ap.error("--parties and --title go with --acceptance or --template")
    if a.template and (a.columns or a.parties):
        ap.error("--template takes its columns and signing parties from the Word form; leave out --columns and --parties")
    if not Path(a.src).is_file():
        ap.error(f"no such file: {a.src}")
    if a.dst is None:
        a.dst = default_output(Path(a.src), a.acceptance or a.template)
        if a.dst.exists():
            ap.error(f"{a.dst} already exists; name the output file to replace it")
    if not Path(a.dst).resolve().parent.is_dir():
        ap.error(f"output folder does not exist: {Path(a.dst).resolve().parent}")
    if a.template and not Path(a.template).is_file():
        ap.error(f"no such template: {a.template}")
    got = make(a.src, a.dst, sheet=a.sheet, acceptance=a.acceptance, parties=a.parties, title=a.title, columns=a.columns, template=a.template)
    if a.acceptance and not a.template:
        print(f"title: {got['title']}")
    print(f"output: {a.dst}")
    if got["plain"]:
        print("note: this looks like a plain list (no check columns, no signature block), so it was copied as is;"
              " add --acceptance 设备 or --acceptance 软件 to make an acceptance form", file=sys.stderr)
    for k, v in got["info"].items():
        print(f"{k}: {v}")
    if a.template:
        print("render it (office_convert.sh) to check it still fits the page", file=sys.stderr)


if __name__ == "__main__":
    main()
