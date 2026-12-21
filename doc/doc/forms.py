"""标准化输出。对外明细只使用指定字段，合同数量与现场实收分开。"""
from __future__ import annotations

import io
import re
from copy import copy, deepcopy
from decimal import Decimal
from pathlib import Path

import openpyxl
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from openpyxl.styles import Alignment, Font, PatternFill

from . import DocError, library, money
from .engine import make_xlsx
from .engine.fill_docx import Template

ACCEPT = {
    "验收单": "综合验收项目和设备明细", "设备验收单": "核对设备型号和数量",
    "软件验收单": "核对软件交付和授权", "工程验收单": "核对施工与调试",
    "资料移交单": "核对资料移交", "培训验收单": "核对培训要求", "竣工验收单": "核对竣工要求",
}
TYPES = {**ACCEPT, "报价单": "以含税单价生成对外报价", "设备清单": "整理设备明细，不带价格",
         "施工方案": "统一 Word 方案样式", "技术方案": "统一 Word 技术文档样式",
         "验收资料": "按提取结果生成一组验收草稿"}
ITEMS = ["序号", "名称", "品牌", "规格型号", "单位", "合同数量", "实收数量", "验收结果"]
TERMS = ["序号", "验收项目", "验收要求", "验收结果"]


def saved(doc):
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def blank(name):
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(1.9)
    section.top_margin = section.bottom_margin = Cm(2)
    style = doc.styles["Normal"]
    style.font.name, style.font.size = "Arial", Pt(10)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    style.paragraph_format.space_after = Pt(3)
    title = doc.add_paragraph()
    title.alignment = 1
    run = title.add_run(name)
    run.bold, run.font.size = True, Pt(18)
    doc.add_paragraph("项目名称：【项目名称】        合同编号：【合同编号】")
    doc.add_paragraph("甲方：【甲方】        乙方：【乙方】")

    def grid(labels, widths):
        table = doc.add_table(rows=2, cols=len(labels))
        table.style, table.autofit = "Table Grid", False
        table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for i, w in enumerate(widths):
            table.columns[i].width = Cm(w)
            for n in range(2):
                cell = table.cell(n, i)
                cell.width = Cm(w)
                cell.vertical_alignment = 1
                p = cell.paragraphs[0]
                p.alignment = 1
                p.paragraph_format.space_before = Pt(4)
                p.add_run(labels[i] if not n else "1" if not i else "").bold = not n
                if not n:
                    bg = OxmlElement("w:shd")
                    bg.set(qn("w:fill"), "DFEAF2")
                    cell._tc.get_or_add_tcPr().append(bg)
        table.rows[1].height = Cm(0.9)

    if name in ("验收单", "设备验收单", "软件验收单"):
        grid(ITEMS, [1.2, 3, 2, 3.5, 1.2, 2.1, 2.1, 2.1])
        doc.add_paragraph()
    grid(TERMS, [1.4, 2.8, 10.2, 2.8])
    doc.add_paragraph("现场记录：")
    doc.add_paragraph("验收结论：")
    table = doc.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    table.rows[0].height = Cm(2.7)
    for i, role in enumerate(("甲方", "乙方")):
        table.cell(0, i).text = role + "签字（盖章）\n\n日期："
    return saved(doc)


def set_cell(cell, val):
    p = cell.paragraphs[0]
    for par in cell.paragraphs:
        for r in par.runs:
            r.clear()
    (p.runs[0] if p.runs else p.add_run()).text = str(val)


def acceptance(name, src, raw=None):
    doc = Document(io.BytesIO(raw or blank(name)))
    for p in doc.paragraphs:
        for r in p.runs:
            for k, v in src.信息.items():
                if "【" + k + "】" in r.text:
                    r.text = r.text.replace("【" + k + "】", v["值"])
    has_data = False
    for table in doc.tables:
        if len(table.rows) < 2:
            continue
        head = [c.text.strip() for c in table.rows[0].cells]
        if "验收要求" in head:
            kind = {"资料移交单": "交付", "培训验收单": "培训"}.get(name, "验收")
            entries = [{"验收项目": "、".join(r["类型"]), "验收要求": r["原文"]} for r in src.select(kind)
                       if not re.search(r"单价|总价|成本|毛利|采购价|付款|价款|金额|账号密码|[￥¥]|\d\s*元", r["原文"])]
            if len(entries) < len(src.select(kind)):
                src.异常.append("含金额、付款或敏感词的条款未印入验收单，请核对原文")
        elif "合同数量" in head and "名称" in head:
            entries = [{k: r.get(k, "") for k in ("名称", "品牌", "规格型号", "单位")} | {"合同数量": r.get("数量", "")}
                       for r in src.明细]
        else:
            continue
        prototype = deepcopy(table.rows[1]._tr)
        for tr in list(table.rows)[1:]:
            table._tbl.remove(tr._tr)
        for n, row in enumerate(entries or [{}], 1):
            table._tbl.append(deepcopy(prototype))
            for label, cell in zip(head, table.rows[-1].cells):
                set_cell(cell, n if label == "序号" else row.get(label, ""))
        has_data |= bool(entries)
    if not has_data:
        raise DocError(f"{name} 没有可填的项目，请先 doc extract 核对来源和模板表头")
    return saved(doc)


def simple(rows, title):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    keys = list(dict.fromkeys(k for r in rows for k in r))
    ws.append(keys)
    for row in rows:
        ws.append(["、".join(v) if isinstance(v, list) else str(v) for v in (row.get(k, "") for k in keys)])
    for n, col in enumerate(ws.columns, 1):
        ws.column_dimensions[col[0].column_letter].width = min(64, max(13, max(len(str(c.value)) for c in col) * 2 + 3))
        for cell in col:
            cell.data_type = "s"
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            if cell.row == 1:
                cell.font = Font(name="微软雅黑", bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="244564")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    ws.print_title_rows = "1:1"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    return saved(wb)


def check_template(name, raw, suffix):
    if name in ("报价单", "设备清单") and suffix != ".xlsx":
        raise DocError("清单和报价单需要 xlsx 样板")
    if name in ACCEPT and suffix != ".docx":
        raise DocError("验收表需要 docx 样板")
    if suffix == ".xlsx":
        wb = openpyxl.load_workbook(io.BytesIO(raw))
        ws = wb.worksheets[0]
        if name in ("报价单", "设备清单"):
            labels = make_xlsx.QUOTE if name == "报价单" else make_xlsx.LIST
            if not any([c.value for c in row[:len(labels)]] == labels for row in ws.iter_rows(max_row=12)):
                raise DocError(f"表头缺失或列序已变，请保留 {'、'.join(labels)}")
            if name == "报价单" and not any(c.data_type == "f" and "ROUND(F" in c.value.upper() for c in ws["H"]):
                raise DocError("报价单缺少金额公式，请恢复样板的数量乘单价公式")
        if any(ws.sheet_state != "visible" for ws in wb):
            raise DocError("请先核对并移除模板中的隐藏工作表")
    elif name in ACCEPT and name not in ("培训验收单", "竣工验收单"):
        doc = Document(io.BytesIO(raw))
        heads = [[c.text.strip() for c in t.rows[0].cells] for t in doc.tables if len(t.rows) >= 2]
        if TERMS not in heads or (name in ("验收单", "设备验收单", "软件验收单") and ITEMS not in heads):
            raise DocError("验收样板需保留明细和验收要求的标准列及首行样式")
    elif suffix == ".docx":
        Document(io.BytesIO(raw))


def workbook(name, src, company, project, tax, template=None):
    if not src.明细:
        raise DocError("没有可用明细，检查表头中的名称和数量")
    lines = []
    parts = {}
    for row in src.明细:
        def text(key):
            v = str(row.get(key, ""))
            if v.startswith("="):
                raise DocError(f"{row['来源']} {key} 包含公式，先核对原件")
            return v
        item = [text(k) for k in ("名称", "品牌", "规格型号")]
        n = money.num(row.get("数量"))
        unit = text("单位")
        if n is None:
            raise DocError(f"{row['来源']} 没有有效数量")
        if name == "设备清单":
            lines.append([*item, text("技术参数"), unit, n, text("安装位置"), ""])
            continue
        price = money.num(row.get("单价"))
        if price is None:
            raise DocError(f"{row['来源']} 缺含税单价，请补充或用 --map 单价=原列名，不能用进价代替")
        rate = row.get("税率") or tax
        if rate == "":
            src.异常.append("未指定税率，税率栏留空，定稿前请核实")
        pct = money.rate(rate) if rate != "" else None
        parts.setdefault((text("分项") or "设备、材料", pct), []).append([*item, unit, n, price, ""])
    if len(parts) > 10:
        raise DocError("分项超过 10 组，请分表处理")
    values = ({"项目名称": project, "编制单位": company, "明细": lines} if lines else
              {"项目": project, "报价单位": company, "分项": [
                  {"名称": k, "税率": rate, "明细": rows} for (k, rate), rows in parts.items()]})
    wb = make_xlsx.make(name, values)
    ws = wb.active
    if name == "报价单":
        for c in ws["A"]:
            if str(c.value).startswith("其中增值税") and ws.cell(c.row, 7).value is None:
                ws.cell(c.row, 8).value = None
    if template:
        check_template(name, template, ".xlsx")
        master = openpyxl.load_workbook(io.BytesIO(template)).worksheets[0]
        for col, dim in master.column_dimensions.items():
            ws.column_dimensions[col].width = dim.width
        def role(r):
            x = str(r[0].value or "")
            if r[0].data_type == "f":
                return "明细"
            if x.startswith("其中增值税"):
                return "税额"
            if x.startswith("说明"):
                return "说明"
            return x
        sample = {role(row): row for row in master.iter_rows()}
        for row in ws.iter_rows():
            proto = sample.get(role(row))
            if not proto:
                continue
            ws.row_dimensions[row[0].row].height = max(master.row_dimensions[proto[0].row].height or 0,
                                                       ws.row_dimensions[row[0].row].height or 0) or None
            for c, old in zip(row, proto):
                for attr in ("font", "fill", "alignment", "border", "number_format"):
                    setattr(c, attr, copy(getattr(old, attr)))
        ws.page_margins = copy(master.page_margins)
        ws.page_setup.orientation = master.page_setup.orientation
        for image in master._images:
            ws.add_image(image)
    return make_xlsx.to_bytes(wb)
