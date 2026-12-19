"""Build templates/方案/施工实施方案.dotx: cover, contents, numbered chapters, tables, and 【】 for what each project fills in.

Usage: uv run build_plan_template.py [OUT_DIR]      (default: ../templates/方案)

The text is PLAN below: "# " and "## " are headings (numbered by their styles), a dict is a table, anything else a
paragraph. The styles are restyle_docx.py's, so a plan made from this looks like a restyled one."""

from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt
from lxml import etree

HERE = Path(__file__).resolve().parent
from . import restyle_docx

NAME = "施工实施方案"
WIDTH = 16.0  # cm inside the margins
COVER = ["建设单位", "施工单位", "编制", "审核", "批准", "编制日期"]

PLAN = [
    "# 工程概况",
    "## 项目信息",
    {"labels": [["工程地点"], ["合同编号"], ["计划工期"], ["项目负责人"]]},
    "## 施工范围",
    "本工程的施工内容为：【施工内容】。设备、材料的型号和数量以合同清单和经确认的图纸为准。",
    "不在本工程范围内的内容：【不含内容】。现场需要增加或改变的，先办理变更签证，再施工。",
    "## 编制依据",
    "合同及其附件、设计文件和现场勘查记录；【适用标准】；设备厂家的安装说明书。标准以施工时的现行版本为准。",
    "# 施工部署",
    "## 人员和职责",
    {"head": ["岗位", "姓名或人数", "职责"], "widths": [3.2, 3.4, 9.4], "center": [0, 1], "rows": [
        ["项目负责人", "【项目经理】", "统筹进度、质量、安全和对外协调，签认变更和验收资料"],
        ["技术负责人", "【技术负责】", "图纸深化、技术交底、调试方案和技术问题处理"],
        ["安全员", "【安全负责】", "安全交底、现场巡查、动火和高处作业的审批与监护"],
        ["施工人员", "【施工人数】", "按图纸和交底施工，做好自检和施工记录"],
        ["调试人员", "【调试人数】", "单机调试、系统联调、试运行记录和使用培训"]]},
    "电工、焊工和高处作业人员持有效的特种作业操作证上岗，证件复印件在进场前交建设单位备查。",
    "## 现场协调",
    "建设单位负责提供施工场地、用电、网络和进场手续，并协调物业及相关单位。停电、停水、断网或影响消防、安防系统运行的作业，提前【提前通知时间】书面申请，经建设单位同意后在批准的时间内进行。",
    "# 进度计划",
    {"head": ["序号", "阶段", "计划时间", "工作内容", "完成标志"], "widths": [1.3, 2.7, 3.2, 5.0, 3.8], "center": [0, 2], "list": True, "rows": [
        ["1", "勘查和深化", "【勘查时间】", "复核点位、路由、供电和网络，完成图纸深化", "图纸经双方确认"],
        ["2", "进场准备", "【进场时间】", "人员、机具和首批材料进场，完成交底", "开工报告签认"],
        ["3", "管线施工", "【管线时间】", "管槽安装、线缆敷设、标识和线路测试", "隐蔽工程验收"],
        ["4", "设备安装", "【安装时间】", "设备就位、接线、接地和通电检查", "安装自检合格"],
        ["5", "调试和试运行", "【调试时间】", "单机调试、系统联调、连续试运行", "试运行记录签认"],
        ["6", "验收和移交", "【验收时间】", "培训、资料移交、竣工验收", "竣工验收单签认"]]},
    "工期受设备到货、场地移交和停机时间影响。条件不具备时，当天书面通知建设单位，并提出调整后的计划。",
    "# 施工准备",
    "## 现场勘查",
    "核对每个点位的安装位置、安装面、供电、网络和线缆路由，拍照并标注在图纸上。图纸与现场不一致的，先确认再施工。",
    "## 技术和安全交底",
    "开工前由技术负责人向全体施工人员交底，内容包括图纸、工艺要求、质量标准、危险部位和应急措施。交底有书面记录，参加人员签名。",
    "## 设备、材料和机具",
    "设备材料到场后，与建设单位共同核对品牌、型号、数量、外观和合格证，填写到货验收记录。不合格的单独存放并退换。测量仪表在检定或校准有效期内，电动工具使用前检查绝缘。",
    "# 主要施工方法",
    "## 管槽和线缆",
    "管槽安装横平竖直、固定牢固，转弯处满足线缆的弯曲半径。强电和弱电分开敷设，间距按设计和标准执行。穿墙、穿楼板处加套管，穿越防火分区的孔洞用防火材料封堵。",
    "线缆敷设前核对型号，敷设中不扭绞、不硬拉，中间不做接头。两端贴永久标签，编号与图纸一致。封闭前测试通断和绝缘，并完成隐蔽工程验收。",
    "## 设备安装",
    "设备按图纸定位，固定方式与安装面和设备重量相适应。留出散热、检修和操作空间，避开漏水、强震动和强电磁干扰的位置。室外和潮湿场所的设备及接头，防护等级与环境相适应。",
    "## 接线和接地",
    "断电并验电后接线，端子压接牢固，线号清晰。供电电压、极性和容量与设备说明书一致。机柜、金属管槽和需要接地的设备可靠接地，接地电阻按设计要求测量并记录。",
    "## 接入既有系统",
    "接入的既有系统：【既有系统】。接入前确认接口、协议和授权，备份原有参数，并由原系统的维护单位到场配合。接入不得影响原系统的报警、联动和就地操作；出现异常时立即断开新接入的部分，恢复原状。",
    "## 系统调试",
    "先单机、后系统。逐台检查供电、通信和基本功能，再按点位表逐点核对设备编号、安装位置、平台名称和信号。联动和远程控制功能经建设单位同意后再测试，测试前做好现场监护，结束后恢复正常状态。",
    "# 质量控制",
    {"head": ["检查项目", "检查方法", "合格条件"], "widths": [3.6, 5.8, 6.6], "center": [0], "rows": [
        ["设备材料", "核对清单、合格证和外观", "型号、数量与合同一致，外观完好"],
        ["隐蔽工程", "封闭前双方到场检查并拍照", "符合图纸，验收记录已签认"],
        ["线路", "通断、绝缘和链路测试", "测试值符合设计和标准，标签齐全"],
        ["设备安装", "观察、手扳和测量", "位置正确、牢固，接线和接地可靠"],
        ["系统功能", "按点位表逐点测试", "功能符合合同，点位与平台一致"],
        ["试运行", "连续运行【试运行时长】并记录", "运行稳定，故障已处理并复测"]]},
    "每道工序先自检，合格后再进入下一道。检查出的问题记录位置、原因、整改人和完成时间，复查合格后关闭。",
    "# 安全和文明施工",
    "## 用电、高处和动火作业",
    "临时用电由电工接设，配漏电保护，做到人走断电。在坠落高度基准面 2 米及以上作业时，系好安全带，使用稳固的梯具或脚手架，下方设警戒并有人监护。动火前办理审批，清理周围可燃物，配备灭火器和看火人，作业后检查，确认没有火种再离开。",
    "## 消防和安防设施",
    "不遮挡疏散通道、消火栓和报警设备。需要临时停用消防设施的，由建设单位按规定办理手续，并落实值守和替代措施；作业完成后立即恢复，双方共同确认。",
    "## 现场管理",
    "材料分类堆放，通道保持畅通，当天清理垃圾。噪声和粉尘较大的作业安排在建设单位允许的时段。对已完成的设备和装修做好保护，造成损坏的及时修复。",
    "## 应急处理",
    "发生触电、坠落、火灾或误动作时，立即停止作业、切断电源、抢救人员，并报告项目负责人和建设单位。现场应急联系人：【应急联系人及电话】。",
    "# 试运行、验收和移交",
    "## 试运行",
    "系统联调合格后，连续试运行【试运行时长】。每天记录设备在线、报警、数据和故障情况。因施工或设备原因中断的，处理后按双方约定重新计时。",
    "## 竣工验收",
    "自检合格并整理好资料后，书面申请竣工验收。验收提出的问题在约定时间内整改并复验，双方签署竣工验收单。",
    "## 资料移交和培训",
    "移交的资料包括：竣工图、设备清单和点位表、合格证和说明书、隐蔽工程和调试记录、系统账号和配置。对使用和维护人员进行现场培训，内容包括日常操作、报警处理和常见故障，培训后签署培训验收单。",
]


def field(paragraph, code, shown="1", dirty=False):
    for kind in ("begin", None, "separate", "text", "end"):
        r = paragraph.add_run()
        if kind is None:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = f" {code} "
            r._r.append(el)
        elif kind == "text":
            r.text = shown
        else:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
            if dirty and kind == "begin":
                el.set(qn("w:dirty"), "true")
            r._r.append(el)


def styles(doc):
    """restyle_docx's style set with headings numbered 1, 1.1, and the few styles a plan needs besides."""
    numbering = doc.part.numbering_part.element
    levels = "".join(
        f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:pStyle w:val="Heading{i + 1}"/><w:suff w:val="space"/>'
        f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="0" w:firstLine="0"/></w:pPr></w:lvl>'
        for i, text in enumerate(("%1", "%1.%2", "%1.%2.%3")))
    numbering.insert(0, parse_xml(f'<w:abstractNum {nsdecls("w")} w:abstractNumId="90"><w:multiLevelType w:val="multilevel"/>{levels}</w:abstractNum>'))
    numbering.append(parse_xml(f'<w:num {nsdecls("w")} w:numId="90"><w:abstractNumId w:val="90"/></w:num>'))
    for i in range(3):
        ppr = doc.styles[f"Heading {i + 1}"].element.get_or_add_pPr()
        ppr.insert(0, parse_xml(f'<w:numPr {nsdecls("w")}><w:ilvl w:val="{i}"/><w:numId w:val="90"/></w:numPr>'))
    root = etree.fromstring(etree.tostring(doc.styles.element))
    restyle_docx.apply_styles(root)
    for s in root.iterfind("w:style", restyle_docx.NS):  # numPr goes after keepNext and keepLines
        ppr = s.find("w:pPr", restyle_docx.NS)
        num = ppr.find("w:numPr", restyle_docx.NS) if ppr is not None else None
        if num is not None and (keep := ppr.find("w:keepLines", restyle_docx.NS)) is not None:
            keep.addnext(num)
    doc.styles.element[:] = list(parse_xml(etree.tostring(root)))
    for rel in doc.part.package.iter_parts():
        if "/theme/" in str(rel.partname):
            theme = etree.fromstring(rel.blob)
            restyle_docx.set_theme(theme)
            rel._blob = etree.tostring(theme, xml_declaration=True, encoding="UTF-8", standalone=True)

    def add(name, base, *, align=None, size=None, bold=None, before=0, after=0, major=False):
        st = doc.styles.add_style(name, 1)
        st.base_style = doc.styles[base]
        if align is not None:
            st.paragraph_format.alignment = align
        st.paragraph_format.space_before, st.paragraph_format.space_after = Pt(before), Pt(after)
        st.font.size, st.font.bold = Pt(size) if size else None, bold
        if major:
            f = OxmlElement("w:rFonts")
            for k, v in (("ascii", "majorHAnsi"), ("hAnsi", "majorHAnsi"), ("eastAsia", "majorEastAsia")):
                f.set(qn(f"w:{k}Theme"), v)
            st.element.get_or_add_rPr().insert(0, f)
        return st

    centre = WD_ALIGN_PARAGRAPH.CENTER
    add("表格标签", "表格文字居中", align=centre, bold=True)
    add("封面项目", "Normal", align=centre, size=22, before=150, after=12, major=True)
    add("封面标题", "Normal", align=centre, size=30, after=170, major=True)
    add("目录标题", "Normal", align=centre, size=16, after=12, major=True)
    add("表后正文", "正文段落", align=WD_ALIGN_PARAGRAPH.JUSTIFY, before=8)
    for i in (1, 2):
        toc = add(f"toc {i}", "Normal", after=4)
        toc.paragraph_format.left_indent = Pt(24 * (i - 1))
        toc.paragraph_format.tab_stops.add_tab_stop(Cm(WIDTH), 2, 1)  # right, dotted


def shape(table, widths, height=0.9):
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    table._tbl.tblPr.append(layout)
    for col, w in zip(table._tbl.tblGrid.findall(qn("w:gridCol")), widths):
        col.set(qn("w:w"), str(int(Cm(w).twips)))
    for r in table.rows:
        r.height = Cm(height)
        r._tr.get_or_add_trPr().insert(0, OxmlElement("w:cantSplit"))
        for c, w in zip(r.cells, widths):
            c.width, c.vertical_alignment = Cm(w), WD_CELL_VERTICAL_ALIGNMENT.CENTER
    for r in table.rows[:-1]:  # these tables are short: move one to the next page rather than split it
        for c in r.cells:
            c.paragraphs[0].paragraph_format.keep_with_next = True


def put(cell, text, style):
    cell.paragraphs[0].style, cell.paragraphs[0].text = style, text


def labelled(doc, rows, widths, height=0.9):
    t = doc.add_table(len(rows), 2)
    for r, (name, *value) in zip(t.rows, rows):
        put(r.cells[0], name, "表格标签"), put(r.cells[1], value[0] if value else f"【{name}】", "表格文字")
    shape(t, widths, height)


def build(out: Path) -> Path:
    doc = Document()
    styles(doc)
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.5)
    sec.top_margin = sec.bottom_margin = Cm(2.5)
    doc.add_paragraph("【项目名称】", style="封面项目")
    doc.add_paragraph(NAME, style="封面标题")
    labelled(doc, [[c] for c in COVER], [3.5, 8.5], 1.0)
    sec = doc.add_section(WD_SECTION.NEW_PAGE)
    start = OxmlElement("w:pgNumType")
    start.set(qn("w:start"), "1")
    sec._sectPr.append(start)
    sec.header.is_linked_to_previous = sec.footer.is_linked_to_previous = False
    sec.header.paragraphs[0].style = sec.footer.paragraphs[0].style = "表格文字居中"
    sec.header.paragraphs[0].text = f"【项目名称】{NAME}"
    foot = sec.footer.paragraphs[0]
    foot.add_run("第 "), field(foot, "PAGE"), foot.add_run(" 页 共 "), field(foot, "SECTIONPAGES"), foot.add_run(" 页")

    doc.add_paragraph("目录", style="目录标题")
    field(doc.add_paragraph(style="toc 1"), 'TOC \\o "1-2" \\h \\z \\u', "打开后更新域，生成目录", dirty=True)
    first, before = True, None
    for item in PLAN:
        if isinstance(item, dict) and "labels" in item:
            labelled(doc, item["labels"], [3.5, WIDTH - 3.5])
        elif isinstance(item, dict):
            t = doc.add_table(1 + len(item["rows"]), len(item["head"]))
            for c, text in zip(t.rows[0].cells, item["head"]):
                put(c, text, "表格标签")
            for r, row in zip(t.rows[1:], item["rows"]):
                for i, (c, text) in enumerate(zip(r.cells, row)):
                    put(c, text, "表格文字居中" if i in item["center"] else "表格文字")
            shape(t, item["widths"])
            if item.get("list"):  # the one table `fill` takes rows for (「表格」)
                t.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        elif item.startswith("#"):
            level = item.index(" ")
            p = doc.add_paragraph(item[level + 1:], style=f"Heading {level}")
            if first:
                p.paragraph_format.page_break_before = True
                first = False
        else:
            doc.add_paragraph(item, style="表后正文" if isinstance(before, dict) else "正文段落")
        before = item
    doc.core_properties.author, doc.core_properties.title, doc.core_properties.comments = "", NAME, ""
    doc.part._content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{NAME}.dotx"
    doc.save(path)
    return path


if __name__ == "__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent / "data/templates/方案"))
