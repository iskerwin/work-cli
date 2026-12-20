"""Build the generic sign-off forms in templates/<category>/: one fixed-layout table on an A4 page each, labels in the table
text style, blanks left empty for handwriting, signature cells at least 2.5 cm high (word.md, "Forms and acceptance
sheets"). They carry no company name; the layout is this skill's convention, not a national form.

Usage: uv run build_forms.py [OUT_DIR]      (default: ../templates/<category>)

Each form is a spec below: head rows of label and blank, then either free-text sections or an item list, then the
parties who sign. To change a form, change its spec and rebuild; test_templates.py checks what they all share."""

from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

HERE = Path(__file__).resolve().parent
CATEGORY = {"开工报告": "施工", "隐蔽工程验收记录": "施工", "变更签证": "施工", "培训验收单": "验收", "竣工验收单": "验收",
            "移交清单": "清单", "会议纪要": "行政"}
WIDTH = 17.0  # cm inside 2 cm margins on A4
DATE = "日期：　　年　　月　　日"

# head: rows of (label, blank) pairs; a row with one pair spans the width
# sections: (label, height cm) of free text; items: columns and the number of empty rows
FORMS = {
    "开工报告": dict(
        head=[[("工程名称", "")], [("建设单位", ""), ("施工单位", "")], [("合同编号", ""), ("计划开工日期", "")],
              [("计划竣工日期", ""), ("项目负责人", "")]],
        sections=[("开工准备\n（人员、设备材料、施工方案、现场条件）", 8.0), ("存在问题和处理", 4.0), ("建设单位意见", 3.0)],
        sign=["施工单位", "建设单位", "监理单位（如有）"]),
    "隐蔽工程验收记录": dict(
        head=[[("工程名称", "")], [("隐蔽部位", ""), ("验收日期", "")], [("施工单位", ""), ("图纸编号", "")]],
        sections=[("隐蔽内容\n（管线规格、敷设方式、长度、接地）", 7.0), ("检查结果", 5.0),
                  ("验收结论", "☐ 同意隐蔽　　☐ 整改后复查", 1.2)],
        sign=["施工单位", "建设（监理）单位"]),
    "变更签证": dict(
        head=[[("工程名称", "")], [("签证编号", ""), ("提出单位", "")], [("合同编号", ""), ("提出日期", "")]],
        sections=[("变更原因", 4.0), ("变更内容", 6.0), ("工程量和费用变化\n（增减金额，大写和数字）", 3.5), ("工期影响", 2.0)],
        sign=["施工单位", "建设单位", "监理单位（如有）"]),
    "培训验收单": dict(
        head=[[("项目名称", "")], [("培训单位", ""), ("接收单位", "")], [("培训时间", ""), ("培训地点", "")], [("讲师", ""), ("参训人数", "")]],
        items=(["序号", "培训内容", "培训方式", "掌握情况", "备注"], [1.2, 6.3, 3.9, 4.1, 1.5],
               ["平台登录、账号和权限", "设备状态、报警查看和处理", "系统日常操作和数据导出", "常见故障判断和报修流程", "资料和账号移交说明", "", ""],
               {"培训方式": "☐ 讲解　☐ 实操", "掌握情况": "☐ 合格　☐ 需补训"}),
        sections=[("参训人员签名", 3.2), ("遗留问题\n和补训安排", 1.8), ("验收结论", "☐ 培训合格，同意验收　　☐ 补训后再验收", 1.1)],
        sign=["培训单位", "接收单位"]),
    "竣工验收单": dict(
        head=[[("工程名称", "")], [("工程地点", ""), ("合同编号", "")], [("建设单位", ""), ("施工单位", "")],
              [("开工日期", ""), ("竣工日期", "")], [("监理单位\n（如有）", ""), ("验收日期", "")], [("验收范围", "")],
              [("验收依据", "合同和变更签证、设计文件、设备清单、国家现行相关标准")]],
        items=(["序号", "验收内容", "验收情况", "说明"], [1.2, 7.2, 4.4, 4.2],
               ["设备的型号、规格、数量与清单一致", "设备安装和布线质量", "单机和系统功能调试", "系统连续试运行", "竣工资料、说明书和账号移交", "使用培训", "", ""],
               {"验收情况": "☐ 合格　☐ 不合格"}),
        sections=[("遗留问题\n和整改要求", 2.4), ("验收结论", "☐ 验收合格　　☐ 整改后复验　　☐ 验收不合格", 1.1)],
        sign=["施工单位", "建设单位", "监理单位（如有）"]),
    "移交清单": dict(
        head=[[("项目名称", "")], [("移交单位", ""), ("接收单位", "")], [("移交日期", ""), ("移交地点", "")]],
        items=(["序号", "名称", "规格型号", "单位", "数量", "备注"], [1.4, 5, 4, 1.5, 1.5, 3], 14),
        sections=[("说明", 1.5)],
        sign=["移交单位", "接收单位"]),
    "会议纪要": dict(
        head=[[("项目名称", "")], [("会议时间", ""), ("会议地点", "")], [("主持人", ""), ("记录人", "")], [("参会人员", "")]],
        sections=[("议题", 3.0), ("讨论和决定事项", 8.0), ("待办\n（事项、负责人、完成时间）", 5.0)],
        sign=["记录人", "参会单位确认"]),
}


def fonts(run_or_style, ea="宋体", latin="Times New Roman", size=10.5, bold=False):
    font = run_or_style.font
    font.name, font.size, font.bold = latin, Pt(size), bold
    rpr = run_or_style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for k in ("w:ascii", "w:hAnsi", "w:cs"):
        rfonts.set(qn(k), latin)
    rfonts.set(qn("w:eastAsia"), ea)


def styles(doc):
    normal = doc.styles["Normal"]
    fonts(normal)
    normal.paragraph_format.space_before = normal.paragraph_format.space_after = Pt(0)
    normal.paragraph_format.line_spacing = 1.0
    title = doc.styles.add_style("表单标题", 1)
    title.base_style = normal
    fonts(title, ea="黑体", size=18)
    title.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.space_after = Pt(12)
    text = doc.styles.add_style("表格文字", 1)
    text.base_style = normal
    fonts(text)
    label = doc.styles.add_style("表格标签", 1)
    label.base_style = text
    fonts(label, bold=True)
    label.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    centred = doc.styles.add_style("表格居中", 1)
    centred.base_style = text
    centred.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    signed = doc.styles.add_style("签署日期", 1)
    signed.base_style = text
    signed.paragraph_format.space_before = Pt(48)
    settings = doc.settings.element
    for tag in ("w:autoSpaceDE", "w:autoSpaceDN"):
        if settings.find(qn(tag)) is None:
            settings.append(OxmlElement(tag))


def fixed(table, widths):
    tbl = table._tbl
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tbl.tblPr.append(layout)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    grid = tbl.tblGrid
    for col, w in zip(grid.findall(qn("w:gridCol")), widths):
        col.set(qn("w:w"), str(int(Cm(w).twips)))
    for tr in tbl.tr_lst:  # each cell as wide as the grid columns it spans
        i = 0
        for tc in tr.tc_lst:
            span = tc.grid_span
            tc.width = Cm(sum(widths[i:i + span]))
            i += span


def row(table, spans, height=0.9, exact=False):
    """A new row whose cells cover `spans` (text, grid columns, style)."""
    r = table.add_row()
    trpr = r._tr.get_or_add_trPr()
    trpr.append(OxmlElement("w:cantSplit"))
    r.height = Cm(height)
    r.height_rule = WD_ROW_HEIGHT_RULE.EXACTLY if exact else WD_ROW_HEIGHT_RULE.AT_LEAST
    i = 0
    for text, span, style in spans:
        cell = r.cells[i]
        if span > 1:
            cell = cell.merge(r.cells[i + span - 1])
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER if style == "表格标签" or height <= 1.2 else WD_CELL_VERTICAL_ALIGNMENT.TOP
        lines = text.split("\n")
        p = cell.paragraphs[0]
        p.style = style
        p.text = lines[0]
        for more in lines[1:]:
            cell.add_paragraph(more, style="签署日期" if more == DATE else style)
        i += span
    return r


LABEL = 3.0  # cm: a label cell


def layout(spec) -> list[tuple[list[tuple[str, float, str]], float]]:
    """The form's rows as (cells of (text, width cm, style), height cm), every row WIDTH wide."""
    rows = []
    for pairs in spec["head"]:
        if len(pairs) == 1:
            rows.append(([(pairs[0][0], LABEL, "表格标签"), (pairs[0][1], WIDTH - LABEL, "表格文字")], 0.9))
        else:
            half = WIDTH / 2
            rows.append(([c for lab, blank in pairs
                          for c in ((lab, LABEL, "表格标签"), (blank, half - LABEL, "表格文字"))], 0.9))
    if items := spec.get("items"):
        cols, weights, n, *marks = items  # n: empty rows, or the second column's text of each row; marks: check boxes by column
        marks = marks[0] if marks else {}
        texts = n if isinstance(n, list) else [""] * n
        widths = [WIDTH * w / sum(weights) for w in weights]
        rows.append(([(c, w, "表格标签") for c, w in zip(cols, widths)], 0.9))
        rows += [([(str(i), widths[0], "表格居中"), (first, widths[1], "表格文字")]
                  + [(marks.get(c, ""), w, "表格居中" if c in marks else "表格文字") for c, w in zip(cols[2:], widths[2:])], 0.8)
                 for i, first in enumerate(texts, 1)]
    for lab, *rest in spec.get("sections", []):
        text, height = (rest[0], rest[1]) if len(rest) == 2 else ("", rest[0])
        rows.append(([(lab, LABEL, "表格标签"), (text, WIDTH - LABEL, "表格文字")], height))
    parties = spec["sign"]
    rows.append(([(f"{party}\n（签字盖章）\n{DATE}", WIDTH / len(parties), "表格文字") for party in parties], 3.0))
    return rows


def build(name, spec, out: Path):
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.left_margin = sec.right_margin = sec.top_margin = sec.bottom_margin = Cm(2.0)
    styles(doc)
    compat = doc.settings.element.find(qn("w:compat"))
    if compat is None:
        compat = OxmlElement("w:compat")
        doc.settings.element.append(compat)
    setting = OxmlElement("w:compatSetting")
    for k, v in (("w:name", "compatibilityMode"), ("w:uri", "http://schemas.microsoft.com/office/word"), ("w:val", "15")):
        setting.set(qn(k), v)
    compat.append(setting)
    doc.add_paragraph(name, style="表单标题")

    rows = layout(spec)
    # one grid for the whole table: every cell edge of every row is a grid line
    edges = sorted({round(sum(w for _, w, _ in cells[:i]), 2) for cells, _ in rows for i in range(len(cells) + 1)})
    widths = [b - a for a, b in zip(edges, edges[1:])]
    table = doc.add_table(rows=0, cols=len(widths))
    table.style = doc.styles["Table Grid"]
    header = None
    for cells, height in rows:
        spans, x = [], 0.0
        for text, w, style in cells:
            a, b = edges.index(round(x, 2)), edges.index(round(x + w, 2))
            spans.append((text, b - a, style))
            x += w
        r = row(table, spans, height=height)
        if header is None and spec.get("items") and all(s == "表格标签" for _, _, s in cells) and len(cells) > 2:
            header = r
    if header is not None:
        header._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    fixed(table, widths)
    doc.core_properties.author = ""
    doc.core_properties.title = name
    doc.save(out / f"{name}.docx")


def main(argv):
    for name, spec in FORMS.items():
        out = Path(argv[1]) if len(argv) > 1 else HERE.parent / "data/templates" / CATEGORY[name]
        out.mkdir(parents=True, exist_ok=True)
        build(name, spec, out)
        print(f"✓ {out / (name + '.docx')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
