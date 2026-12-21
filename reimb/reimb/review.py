"""Monthly Excel review. Only explicit decisions in the yellow column can become picks."""
from __future__ import annotations

from datetime import datetime
import io
import os
import re

from . import book, claims, suggest, config
from .base import CLAIM, Stop, file_sha, sha, tilde
from .home import find, key, ref, sound, POOL

HEADER = ["原行", "日期", "用途", "金额", "凭证", "核实结果", "候选票号（每行一组）", "说明"]


def path(st, month):
    if not config.LEGACY:
        return st.home / config.OPEN / month / "配票核对.xlsx"
    return st.home / month / f"{month}配票核对.xlsx"


def available(st, month):
    if not config.LEGACY:
        used = claims.bound(st)
        return {i: st.invoices[i] for i in st.used_for(CLAIM, month) if i not in used and sound(st.invoices[i])}
    return {i: v for i, v in st.invoices.items() if v["use"] == POOL and sound(v)
            and v.get("reserve") in (None, claims.ANY, month)}


def fixed(r):
    return [r["line"], datetime.fromisoformat(r["day"]), r["note"] or r["type"] or "—", r["amount"] / 100, r["voucher"] or "—"]


def render(month, rows, invoices, model):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "核对"
    pool = wb.create_sheet("待分配" if config.LEGACY else "已选发票")
    for sheet, title, hint, headers, widths in [
        (ws, f"{month} 实报核对", "只填黄色列，填票号、多张用逗号隔开，或填 收据 / 无。未确定留空。保存关闭后运行 reimb sort。",
         HEADER, [9, 15, 25, 13, 10, 29, 34, 32]),
        (pool, f"{month} 可用发票", "按日期和金额筛选，复制票号到核对页。金额合计必须等于对应支出。",
         ["票号", "日期", "类别", "金额", "文件名"], [30, 16, 22, 14, 58]),
    ]:
        if not config.LEGACY:
            hint = hint.replace("reimb sort", f"reimb check {month}")
            title = title.replace("可用发票", "已选发票")
        sheet.sheet_view.showGridLines = False
        sheet.freeze_panes = "C4"
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        sheet.page_setup.orientation = "landscape"
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        sheet.print_title_rows = "1:3"
        for j, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(j)].width = width
        for n, text in enumerate((title, hint), 1):
            sheet.merge_cells(start_row=n, end_row=n, start_column=1, end_column=len(headers))
            sheet.cell(n, 1, text)
        sheet.append(headers)
        for n in range(1, 4):
            sheet.row_dimensions[n].height = 30
            for c in sheet[n]:
                c.fill = PatternFill("solid", fgColor=["173451", "E5EFF5", "166B72"][n-1])
                c.font = Font(name="PingFang SC", bold=n != 2, size=15 if n == 1 else 11,
                              color="173451" if n == 2 else "FFFFFF")
                c.alignment = Alignment(vertical="center", horizontal="center" if n == 3 else "left", indent=0 if n == 3 else 1)
    for r in rows:
        groups = suggest.options(r, invoices)
        best = suggest.rank(model, r, invoices, groups)
        choices = ["、".join(ref(i) for i in g) + ("  (AI 建议)" if j == best else "") for j, g in enumerate(groups)]
        ws.append([*fixed(r), None, "\n".join(choices) or "暂无", r["basis"]])
    for i, v in sorted(invoices.items(), key=lambda pair: pair[1]["day"] or ""):
        pool.append([i, datetime.fromisoformat(v["day"]) if v["day"] else None, v["category"], v["amount"] / 100,
                     "、".join(f["path"].split("/")[-1] for f in v["files"])])
    for sheet in wb:
        sheet.auto_filter.ref = f"A3:{get_column_letter(sheet.max_column)}{sheet.max_row}"
        for cells in sheet.iter_rows(min_row=4):
            height = 2
            for c in cells:
                if isinstance(c.value, str):
                    c.data_type = "s"
                    height = max(height, sum(1 + len(t)//15 for t in c.value.splitlines()))
                edit = sheet == ws and c.column == 6
                c.font = Font(name="PingFang SC", size=11)
                c.alignment = Alignment(vertical="center", wrap_text=True)
                if c.column == 2:
                    c.number_format = "yyyy-mm-dd"
                c.fill = PatternFill("solid", fgColor="FFF0B8" if edit else ("EFF5F8" if c.row % 2 == 0 else "FFFFFF"))
                if c.column == 4:
                    c.number_format = '#,##0.00'
                if edit or (sheet == pool and c.column == 1):
                    c.number_format = "@"
            sheet.row_dimensions[cells[0].row].height = min(360, height * 18)
    data = io.BytesIO()
    wb.save(data)
    return data.getvalue()


def read_answers(w, month=None):
    from openpyxl import load_workbook
    st = w.st
    used = set()
    for m, claim in st.claims.items():
        if month and month != m:
            continue
        meta = claim.get("review")
        src = path(st, m)
        if not meta or not src.is_file() or file_sha(src) == meta["sha"]:
            continue
        try:
            raw = src.read_bytes()
            wb = load_workbook(io.BytesIO(raw), read_only=True)
            try:
                rows = list(wb["核对"].values)
            finally:
                wb.close()
        except Exception as e:
            raise Stop(f"请检查核对表 {src}，无法读取 {e}") from None
        expected = {r["line"]: r for r in claim["rows"] if r["state"] == "wait"}
        if len(rows) < 3 or rows[0][0] != f"{m} 实报核对" or list(rows[2][:8]) != HEADER:
            raise Stop(f"{src.name} 表头不符，请只填黄色列")
        for cells in rows[3:]:
            if not any(cells):
                continue
            r = expected.pop(cells[0], None)
            if not r or list(cells[:5]) != fixed(r):
                raise Stop(f"{src.name} 明细已变化，请核对原行 {cells[0]}，只填黄色列")
            answer = str(cells[5] or "").strip()
            if not answer:
                continue
            if (m, r["line"]) in w.ans.picks:
                raise Stop(f"第 {r['line']} 行已经填表，不要同时指定 --pick")
            if answer in ("收据", "无"):
                ids = [answer]
            else:
                ids = [find(st, x) for x in re.split(r"[,，、\s]+", answer)]
                if any(i not in available(st, m) or i in used for i in ids) or len(set(ids)) != len(ids):
                    raise Stop(f"第 {r['line']} 行票号重复或不可用，请检查票号清单")
                if sum(st.invoices[i]["amount"] for i in ids) != r["amount"]:
                    raise Stop(f"第 {r['line']} 行发票合计与支出不符，请改核对表")
                used.update(ids)
            w.ans.picks[m, r["line"]] = ids
        if expected:
            raise Stop(f"{src.name} 缺少明细，请保留所有行")
        meta["sha"] = sha(raw)
        meta["version"] = ""


def sync(w, month):
    st = w.st
    c = st.claims[month]
    if key(month, CLAIM) in st.packages:
        return
    rows = [r for r in c["rows"] if r["state"] == "wait"]
    meta = c.get("review")
    dst = path(st, month)
    if not rows and not meta:
        return
    action = "reimb sort" if config.LEGACY else f"reimb check {month}"
    if dst.is_symlink() or dst.exists() and (not meta or file_sha(dst) != meta["sha"]):
        raise Stop(f"核对表有改动，先运行 {action} 读取，未覆盖 {dst}")
    invoices = available(st, month)
    model = os.getenv("REIMB_OLLAMA_MODEL", "")
    version = sha(repr((book.rows_hash(rows), [(r["line"], r["basis"]) for r in rows], sorted(invoices), model)).encode())
    if rows:
        w.lines.append(f"核对表  {tilde(dst)}")
        w.lines.append("黄色列填票号（多张用逗号隔开）、收据或无，未确定留空")
        if meta and meta["version"] == version and dst.exists():
            return
    if dst.exists():
        w.txn.aside(dst)
    if rows:
        data = render(month, rows, invoices, model)
        w.txn.put(lambda: data, dst)
        c["review"] = {"sha": sha(data), "version": version}
    else:
        c.pop("review", None)
