"""生成合同模板（.dotx / .docx）。字体只写在主题里，版式只写在样式里。

用法：uv run build_contract_template.py [输出目录]      默认写到 ../templates/合同：通用合同、购销合同、项目合同
购销合同、项目合同的条款在 contract_clauses.py。
也可 import build() 生成测试变体：只换主题字体、字段值或增加条款。
"""
import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from .contract_clauses import KINDS

STORE_ID = "{7C1E5A10-3B7D-4C55-9E21-6A4F0D2B8C11}"
NS = "urn:contract-template"
TEXT_WIDTH = 8312  # A4 宽 11906 - 左右边距各 1797，取偶数
BASE_FONTS = dict(major_ea="黑体", minor_ea="宋体", major_latin="Times New Roman", minor_latin="Times New Roman")

FIELDS = {
    "name": ("合同名称", "【合同名称】"),
    "no": ("合同编号", "【合同编号】"),
    "party_a": ("甲方名称", "【甲方名称】"),
    "party_b": ("乙方名称", "【乙方名称】"),
    "credit_a": ("甲方统一社会信用代码", "【统一社会信用代码】"),
    "credit_b": ("乙方统一社会信用代码", "【统一社会信用代码】"),
    "addr_a": ("甲方地址", "【地址】"),
    "addr_b": ("乙方地址", "【地址】"),
    "contact_a": ("甲方联系人及电话", "【联系人及电话】"),
    "contact_b": ("乙方联系人及电话", "【联系人及电话】"),
    "sign_date": ("签订日期", "【YYYY年M月D日】"),
    "sign_place": ("签订地点", "【签订地点】"),
    "amount_cn": ("合同总价（大写）", "【大写金额】"),
    "amount_num": ("合同总价（小写）", "【小写金额】"),
}

W_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)
XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def cn_num(n):
    d = "零一二三四五六七八九"
    if n < 10:
        return d[n]
    if n < 20:
        return "十" + (d[n % 10] if n % 10 else "")
    return d[n // 10] + "十" + (d[n % 10] if n % 10 else "")


class Doc:
    def __init__(self, data):
        self.data = data
        self.sdt_id = 1000
        self.bm_id = 0
        self.refs = {}

    def run(self, text, style=None, bold=False):
        inner = (f'<w:rStyle w:val="{style}"/>' if style else "") + ("<w:b/>" if bold else "")
        rpr = f"<w:rPr>{inner}</w:rPr>" if inner else ""
        return f'<w:r>{rpr}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'

    def field(self, key, style=None):
        """绑定字段：同一 key 的所有位置共用一个数据源，填一处全部更新。"""
        self.sdt_id += 1
        title = FIELDS[key][0]
        rpr = f'<w:rPr><w:rStyle w:val="{style}"/></w:rPr>' if style else ""
        return (
            f'<w:sdt><w:sdtPr>{rpr}<w:alias w:val="{title}"/><w:tag w:val="{key}"/><w:id w:val="{self.sdt_id}"/>'
            f'<w:lock w:val="sdtLocked"/><w:dataBinding w:prefixMappings="xmlns:c=\'{NS}\'" '
            f'w:xpath="/c:contract[1]/c:{key}[1]" w:storeItemID="{STORE_ID}"/><w:text/></w:sdtPr>'
            f"<w:sdtContent>{self.run(self.data[key], style)}</w:sdtContent></w:sdt>"
        )

    def blank(self, text):
        """不需要复用的单点填空。"""
        self.sdt_id += 1
        return (
            f'<w:sdt><w:sdtPr><w:rPr><w:rStyle w:val="Blank"/></w:rPr><w:alias w:val="{escape(text)}"/>'
            f'<w:id w:val="{self.sdt_id}"/><w:text/></w:sdtPr>'
            f'<w:sdtContent>{self.run("【" + text + "】", "Blank")}</w:sdtContent></w:sdt>'
        )

    def ref(self, key, bold=False):
        result, switch = self.refs[key]
        # Word gives a refreshed result the format of the field's own runs, so bold goes on all of them
        rpr, keep = ("<w:rPr><w:b/><w:bCs/></w:rPr>", " \\* CHARFORMAT") if bold else ("", "")
        return (
            f'<w:r>{rpr}<w:fldChar w:fldCharType="begin"/></w:r>'
            f'<w:r>{rpr}<w:instrText xml:space="preserve"> REF _Ref_{key} {switch} \\h{keep} </w:instrText></w:r>'
            f'<w:r>{rpr}<w:fldChar w:fldCharType="separate"/></w:r>'
            f"{self.run(result, bold=bold)}"
            f'<w:r>{rpr}<w:fldChar w:fldCharType="end"/></w:r>'
        )

    def inline(self, text):
        """{key} 绑定字段，[[提示]] 单点填空，<<key>> 交叉引用，整款用 **…** 包起来是加粗提示。"""
        bold = text.startswith("**") and text.endswith("**")
        text = text.strip("*") if bold else text
        out = []
        for part in re.split(r"(\{\w+\}|\[\[.+?\]\]|<<\w+>>)", text):
            if not part:
                continue
            if part.startswith("{"):
                out.append(self.field(part[1:-1], "Blank"))
            elif part.startswith("[["):
                out.append(self.blank(part[2:-2]))
            elif part.startswith("<<"):
                out.append(self.ref(part[2:-2], bold))
            else:
                out.append(self.run(part, bold=bold))
        return "".join(out)

    def p(self, style, content="", bookmark=None, sect=""):
        if bookmark:
            self.bm_id += 1
            content = (
                f'<w:bookmarkStart w:id="{self.bm_id}" w:name="_Ref_{bookmark}"/>{content}'
                f'<w:bookmarkEnd w:id="{self.bm_id}"/>'
            )
        return f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{sect}</w:pPr>{content}</w:p>'

    def t(self, style, text, **kw):
        return self.p(style, self.inline(text), **kw)


def clauses(extra_clause=False):
    """（条标题, 引用键, [(款文字, 引用键, [项文字]) 或 'TABLE']）"""
    items = [
        ("合同标的", "subject", [
            ("乙方向甲方提供[[标的名称]]，具体内容和技术要求见<<att1>>。", None, []),
            ("标的的名称、规格、数量和价格如下表所示：", None, []),
            "TABLE",
        ]),
        ("质量与验收", "quality", [
            ("标的应符合[[质量标准]]的要求；没有约定标准的，按国家标准、行业标准执行。", None, []),
            ("甲方应在收到标的后[[验收期限]]日内，按<<att2>>完成验收。验收不合格的，甲方应书面通知乙方，乙方应在[[整改期限]]日内整改或更换。", None, []),
        ]),
        ("价款与支付", "price", [
            ("合同总价为人民币{amount_cn}（¥{amount_num}），该价格[[含税或不含税]]，税率为[[税率]]。", None, []),
            ("甲方按以下进度支付价款：", "pay", [
                "合同生效后[[天数]]日内，支付合同总价的[[比例]]作为预付款；",
                "验收合格后[[天数]]日内，支付合同总价的[[比例]]；",
                "质保期届满后[[天数]]日内，支付剩余价款。",
            ]),
            ("乙方应在每次收款前开具合法有效的发票。乙方收款账户：开户名称{party_b}，开户银行[[开户银行]]，账号[[银行账号]]。", None, []),
        ]),
        ("履行期限、地点和方式", "perform", [
            ("履行期限：自[[开始日期]]起至[[结束日期]]止。", None, []),
            ("履行地点：[[履行地点]]。", None, []),
            ("履行方式：[[履行方式]]。", None, []),
        ]),
        ("双方权利义务", "duty", [
            ("甲方应按约定支付价款，并提供履行本合同所需的必要协助。", None, []),
            ("乙方应按约定的期限、质量和方式履行，并对甲方合理的询问及时作出答复。", None, []),
        ]),
        ("保密", "secret", [
            ("任何一方对履行本合同中获知的对方商业秘密负有保密义务，未经对方书面同意不得向第三方披露，法律法规另有规定的除外。", None, []),
            ("保密义务在本合同终止后继续有效，期限为[[保密年限]]年。", None, []),
        ]),
        ("违约责任", "breach", [
            ("甲方未按<<price>>第<<pay>>款约定付款的，每逾期一日，应按逾期金额的[[违约金比例]]向乙方支付违约金。", None, []),
            ("乙方未按<<perform>>约定履行的，每逾期一日，应按合同总价的[[违约金比例]]向甲方支付违约金；逾期超过[[天数]]日的，甲方有权解除本合同。", None, []),
            ("一方违约给对方造成损失的，应予赔偿；违约金不足以弥补损失的，应补足差额。", None, []),
        ]),
        ("不可抗力", "force", [
            ("因不可抗力不能履行本合同的，根据不可抗力的影响部分或全部免除责任，但法律另有规定的除外。", None, []),
            ("受影响一方应及时通知对方，并在合理期限内提供证明。", None, []),
        ]),
        ("合同的变更和解除", "change", [
            ("变更或解除本合同应经双方协商一致，并采用书面形式。", None, []),
            ("本合同解除后，不影响结算条款、争议解决条款和<<secret>>的效力。", None, []),
        ]),
        ("争议解决", "dispute", [
            ("因本合同引起的争议，双方应协商解决；协商不成的，任何一方可向[[管辖法院]]提起诉讼。", None, []),
        ]),
        ("其他", "other", [
            ("本合同自双方签字并盖章之日起生效。", None, []),
            ("本合同一式[[份数]]份，甲方执[[份数]]份，乙方执[[份数]]份，具有同等法律效力。", None, []),
            ("本合同附件是本合同不可分割的组成部分：<<att1>>、<<att2>>。", None, []),
        ]),
    ]
    if extra_clause:
        items.insert(1, ("测试插入条款", "inserted", [("用于验证编号和交叉引用是否自动更新。", None, [])]))
    return items


ATTACHMENTS = [("标的明细与技术要求", "att1"), ("验收标准", "att2")]


def cell(width, content, tc_extra=""):
    return f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{tc_extra}</w:tcPr>{content}</w:tc>'


def fixed_table(style, grid, rows, jc=""):
    gridxml = "".join(f'<w:gridCol w:w="{g}"/>' for g in grid)
    return (
        f'<w:tbl><w:tblPr><w:tblStyle w:val="{style}"/><w:tblW w:w="{sum(grid)}" w:type="dxa"/>{jc}'
        f'<w:tblLayout w:type="fixed"/><w:tblLook w:val="0420" w:firstRow="1" w:lastRow="0" '
        f'w:firstColumn="0" w:lastColumn="0" w:noHBand="0" w:noVBand="1"/></w:tblPr>'
        f"<w:tblGrid>{gridxml}</w:tblGrid>{''.join(rows)}</w:tbl>"
    )


GENERIC = dict(attachments=ATTACHMENTS, intro="依据《中华人民共和国民法典》及相关法律法规的规定，甲乙双方在平等、自愿、公平、诚信的基础上，经协商一致，订立本合同，共同遵守。")


def build_body(doc, extra_clause, kind=None):
    items = kind["clauses"] if kind else clauses(extra_clause)
    spec = kind or GENERIC
    attachments = spec["attachments"]
    for i, (_, key, subs) in enumerate(items, 1):
        doc.refs[key] = (f"第{cn_num(i)}条", "\\r")
        n = 0
        for s in subs:
            if s == "TABLE":
                continue
            n += 1
            if s[1]:
                doc.refs[s[1]] = (f"{i}.{n}", "\\r")
    for i, (_, key) in enumerate(attachments, 1):
        doc.refs[key] = (f"附件{cn_num(i)}", "\\r")

    b = []
    # 封面
    b.append(doc.p("CoverNo", doc.run("合同编号：") + doc.field("no")))
    b.append(doc.p("CoverTitle", doc.field("name")))
    line = '<w:tcBorders><w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/></w:tcBorders>'
    grid = [1500, 4500]
    rows = []
    for label, key in [("甲方", "party_a"), ("乙方", "party_b"), ("签订日期", "sign_date"), ("签订地点", "sign_place")]:
        rows.append(
            "<w:tr><w:trPr><w:cantSplit/></w:trPr>"
            + cell(grid[0], doc.p("CoverLabel", doc.run(label)))
            + cell(grid[1], doc.p("CoverInfo", doc.field(key)), line)
            + "</w:tr>"
        )
    b.append(fixed_table("CoverTable", grid, rows, '<w:jc w:val="center"/>'))
    b.append(doc.p("SectionEnd", sect=sect_cover()))

    # 当事人
    for role, s in [("甲方", "a"), ("乙方", "b")]:
        b.append(doc.p("Party", doc.run(f"{role}：") + doc.field(f"party_{s}", "Blank")))
        b.append(doc.p("PartyDetail", doc.run("统一社会信用代码：") + doc.field(f"credit_{s}", "Blank")))
        b.append(doc.p("PartyDetail", doc.run("地址：") + doc.field(f"addr_{s}", "Blank")))
        b.append(doc.p("PartyDetail", doc.run("联系人及电话：") + doc.field(f"contact_{s}", "Blank")))
    b.append(doc.t("BodyText", spec["intro"]))

    # 条款
    for title, key, subs in items:
        b.append(doc.p("Heading1", doc.run(title), bookmark=key))
        for s in subs:
            if s == "TABLE":
                b.append(kind_table(doc, *kind["table"]) if kind else subject_table(doc))
                continue
            text, sub_key, sub_items = s
            b.append(doc.t("Clause", text, bookmark=sub_key))
            for it in sub_items:
                b.append(doc.t("SubClause", it))
    b.append(doc.t("EndMark", "（以下无正文）"))

    # 签署页
    b.append(doc.p("SignMark", doc.run("（本页无正文，为《") + doc.field("name") + doc.run("》之签署页）")))
    w = TEXT_WIDTH // 2
    def party_cell(role, key):
        c = doc.p("SignBlock", doc.run(f"{role}（盖章）："))
        c += doc.p("SignBlock", doc.field(key))
        c += doc.p("SignBlock", doc.run("法定代表人或授权代表（签字）："))
        c += doc.p("SignBlock", '<w:r><w:tab/></w:r>')
        c += doc.p("SignBlock", doc.run("日期：") + doc.blank("YYYY年M月D日"))
        return cell(w, c)
    row = '<w:tr><w:trPr><w:cantSplit/><w:trHeight w:val="4800" w:hRule="atLeast"/></w:trPr>' + party_cell("甲方", "party_a") + party_cell("乙方", "party_b") + "</w:tr>"
    b.append(fixed_table("SignTable", [w, w], [row]))

    # 附件
    for i, (title, key) in enumerate(attachments):
        b.append(doc.p("Attachment", doc.run(title), bookmark=key))
        # a kind's attachment is whole paragraphs, not a blank to underline
        made = kind.get("filled", {}).get(key) if kind else None  # 附件已有内容（如报价明细）
        b.append(made(doc) if made else doc.p("BodyText", doc.run(f"【{title}】")) if kind else doc.t("BodyText", f"[[{title}内容]]"))
    return "".join(b)


def subject_table(doc):
    grid = [640, 1846, 1500, 1276, 1450, 1600]
    assert sum(grid) == TEXT_WIDTH
    head = ["序号", "名称", "规格型号", "数量", "单价（元）", "金额（元）"]
    rows = [
        '<w:tr><w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>'
        + "".join(cell(g, doc.p("TableHead", doc.run(h))) for g, h in zip(grid, head))
        + "</w:tr>"
    ]
    for _ in range(3):
        rows.append(
            "<w:tr><w:trPr><w:cantSplit/></w:trPr>"
            + cell(grid[0], doc.p("TableIndex"))
            + cell(grid[1], doc.p("TableText", doc.blank("名称")))
            + cell(grid[2], doc.p("TableCenter", doc.blank("规格")))
            + cell(grid[3], doc.p("TableNumber", doc.blank("数量")))
            + cell(grid[4], doc.p("TableNumber", doc.blank("单价")))
            + cell(grid[5], doc.p("TableNumber", doc.blank("金额")))
            + "</w:tr>"
        )
    span = sum(grid[:5])
    rows.append(
        "<w:tr><w:trPr><w:cantSplit/></w:trPr>"
        + cell(span, doc.p("TableHead", doc.run("合计")), '<w:gridSpan w:val="5"/>')
        + cell(grid[5], doc.p("TableNumber", doc.field("amount_num")))
        + "</w:tr>"
    )
    return fixed_table("ContractTable", grid, rows)


def kind_table(doc, columns, rows):
    """价格表：rows 是空行数，或每行第二列写好的内容。只有「名称」「内容」那列左对齐，金额右对齐。"""
    grid = [w for _, w in columns]
    assert sum(grid) == TEXT_WIDTH, sum(grid)
    labels = rows if isinstance(rows, list) else [None] * rows
    out = ['<w:tr><w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>'
           + "".join(cell(w, doc.p("TableHead", doc.run(h))) for h, w in columns) + "</w:tr>"]
    for label in labels:
        cells = [cell(grid[0], doc.p("TableIndex"))]
        for i, (h, w) in enumerate(columns[1:], 1):
            style = "TableText" if i == 1 else "TableNumber" if "元" in h else "TableCenter"
            cells.append(cell(w, doc.p(style, doc.run(label) if i == 1 and label else "")))
        out.append("<w:tr><w:trPr><w:cantSplit/></w:trPr>" + "".join(cells) + "</w:tr>")
    out.append("<w:tr><w:trPr><w:cantSplit/></w:trPr>"
               + cell(sum(grid[:-1]), doc.p("TableHead", doc.run("合计（含税）")), f'<w:gridSpan w:val="{len(grid) - 1}"/>')
               + cell(grid[-1], doc.p("TableNumber", doc.field("amount_num"))) + "</w:tr>")
    return fixed_table("ContractTable", grid, out)


PAGE = '<w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1797" w:bottom="1440" w:left="1797" w:header="851" w:footer="851" w:gutter="0"/>'


def sect_cover():
    return f'<w:sectPr>{PAGE}</w:sectPr>'


def sect_body():
    return (
        '<w:sectPr><w:headerReference w:type="default" r:id="rIdHeader"/><w:footerReference w:type="default" r:id="rIdFooter"/>'
        f'<w:type w:val="nextPage"/>{PAGE}<w:pgNumType w:start="1"/></w:sectPr>'
    )


MAJOR = '<w:rFonts w:asciiTheme="majorHAnsi" w:eastAsiaTheme="majorEastAsia" w:hAnsiTheme="majorHAnsi" w:cstheme="majorBidi"/>'


def pstyle(sid, name, ppr="", rpr="", based="Normal", next_=None, custom=True, ui=True, extra=""):
    c = ' w:customStyle="1"' if custom else ""
    b = f'<w:basedOn w:val="{based}"/>' if based else ""
    n = f'<w:next w:val="{next_}"/>' if next_ else ""
    q = "<w:qFormat/>" if ui else ""
    p = f"<w:pPr>{ppr}</w:pPr>" if ppr else ""
    r = f"<w:rPr>{rpr}</w:rPr>" if rpr else ""
    return f'<w:style w:type="paragraph"{c} w:styleId="{sid}"><w:name w:val="{name}"/>{extra}{b}{n}{q}{p}{r}</w:style>'


def line(twips):
    return f'w:line="{twips}" w:lineRule="exact"'


def styles_xml():
    s = [
        XML, f"<w:styles {W_NS}>",
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:asciiTheme="minorHAnsi" w:eastAsiaTheme="minorEastAsia" w:hAnsiTheme="minorHAnsi" w:cstheme="minorBidi"/>'
        '<w:kern w:val="2"/><w:sz w:val="24"/><w:szCs w:val="24"/><w:lang w:val="en-US" w:eastAsia="zh-CN" w:bidi="ar-SA"/>'
        '</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:widowControl/>'
        '<w:autoSpaceDE/><w:autoSpaceDN/><w:snapToGrid w:val="0"/>'
        f'<w:spacing w:before="0" w:after="0" {line(440)}/></w:pPr></w:pPrDefault></w:docDefaults>',
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>',
        '<w:style w:type="character" w:default="1" w:styleId="DefaultParagraphFont"><w:name w:val="Default Paragraph Font"/><w:uiPriority w:val="1"/><w:semiHidden/></w:style>',
        '<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/><w:uiPriority w:val="99"/><w:semiHidden/>'
        '<w:tblPr><w:tblInd w:w="0" w:type="dxa"/><w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:left w:w="108" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/><w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>',
        '<w:style w:type="numbering" w:default="1" w:styleId="NoList"><w:name w:val="No List"/><w:uiPriority w:val="99"/><w:semiHidden/></w:style>',
        '<w:style w:type="character" w:customStyle="1" w:styleId="Blank"><w:name w:val="填空"/><w:qFormat/><w:rPr><w:u w:val="single"/></w:rPr></w:style>',
        pstyle("CoverNo", "封面编号", '<w:jc w:val="right"/>'),
        pstyle("CoverTitle", "封面标题", f'<w:spacing w:before="2800" w:after="2400" {line(760)}/><w:jc w:val="center"/>', MAJOR + '<w:sz w:val="44"/><w:szCs w:val="44"/>'),
        pstyle("CoverInfo", "封面信息", f'<w:spacing w:before="120" w:after="120" {line(480)}/><w:jc w:val="left"/>', '<w:sz w:val="28"/><w:szCs w:val="28"/>'),
        pstyle("CoverLabel", "封面标签", '<w:jc w:val="distribute"/>', based="CoverInfo"),
        pstyle("SectionEnd", "分节符", f'<w:spacing {line(20)}/>', '<w:sz w:val="2"/><w:szCs w:val="2"/>', ui=False),
        pstyle("Party", "当事人", '<w:keepNext/><w:spacing w:before="120"/>', MAJOR, next_="PartyDetail"),
        pstyle("PartyDetail", "当事人信息"),
        pstyle("BodyText", "合同正文", '<w:spacing w:before="240"/><w:ind w:firstLineChars="200" w:firstLine="480"/><w:jc w:val="both"/>'),
        pstyle("Heading1", "heading 1", '<w:keepNext/><w:keepLines/><w:numPr><w:numId w:val="1"/></w:numPr><w:spacing w:before="240" w:after="60"/><w:outlineLvl w:val="0"/>', MAJOR, next_="Clause", custom=False, extra='<w:aliases w:val="条"/>'),
        pstyle("Clause", "款", '<w:numPr><w:ilvl w:val="1"/><w:numId w:val="1"/></w:numPr><w:jc w:val="both"/>'),
        pstyle("SubClause", "项", '<w:numPr><w:ilvl w:val="2"/><w:numId w:val="1"/></w:numPr><w:jc w:val="both"/>'),
        pstyle("EndMark", "结束标记", '<w:spacing w:before="240"/><w:jc w:val="center"/>'),
        pstyle("SignMark", "签署页标记", '<w:keepNext/><w:pageBreakBefore/><w:spacing w:after="480"/><w:jc w:val="center"/>'),
        pstyle("SignBlock", "签署栏", f'<w:tabs><w:tab w:val="right" w:leader="underscore" w:pos="3700"/></w:tabs><w:spacing w:after="360" {line(440)}/>'),
        pstyle("Attachment", "附件标题", '<w:keepNext/><w:pageBreakBefore/><w:numPr><w:numId w:val="2"/></w:numPr><w:spacing w:after="240"/><w:jc w:val="center"/><w:outlineLvl w:val="0"/>', MAJOR, next_="BodyText"),
        pstyle("TableText", "表格文字", f'<w:spacing {line(360)}/>', '<w:sz w:val="21"/><w:szCs w:val="21"/>'),
        pstyle("TableHead", "表格表头", '<w:jc w:val="center"/>', MAJOR, based="TableText"),
        pstyle("TableCenter", "表格居中", '<w:jc w:val="center"/>', based="TableText"),
        pstyle("TableNumber", "表格数字", '<w:jc w:val="right"/>', based="TableText"),
        pstyle("TableIndex", "表格序号", '<w:numPr><w:numId w:val="3"/></w:numPr><w:jc w:val="center"/>', based="TableText"),
        pstyle("Header", "header", f'<w:pBdr><w:bottom w:val="single" w:sz="4" w:space="4" w:color="auto"/></w:pBdr><w:tabs><w:tab w:val="right" w:pos="{TEXT_WIDTH}"/></w:tabs><w:spacing {line(280)}/>', '<w:sz w:val="18"/><w:szCs w:val="18"/>', custom=False, ui=False),
        pstyle("Footer", "footer", f'<w:spacing {line(280)}/><w:jc w:val="center"/>', '<w:sz w:val="18"/><w:szCs w:val="18"/>', custom=False, ui=False),
        '<w:style w:type="table" w:customStyle="1" w:styleId="ContractTable"><w:name w:val="合同表格"/><w:basedOn w:val="TableNormal"/><w:qFormat/>'
        '<w:tblPr><w:tblBorders>' + "".join(f'<w:{e} w:val="single" w:sz="4" w:space="0" w:color="auto"/>' for e in ["top", "left", "bottom", "right", "insideH", "insideV"]) + '</w:tblBorders></w:tblPr>'
        '<w:tcPr><w:vAlign w:val="center"/></w:tcPr>'
        '<w:tblStylePr w:type="firstRow"><w:tcPr><w:shd w:val="clear" w:color="auto" w:fill="F2F2F2"/></w:tcPr></w:tblStylePr></w:style>',
        '<w:style w:type="table" w:customStyle="1" w:styleId="CoverTable"><w:name w:val="封面表格"/><w:basedOn w:val="TableNormal"/></w:style>',
        '<w:style w:type="table" w:customStyle="1" w:styleId="SignTable"><w:name w:val="签署表格"/><w:basedOn w:val="TableNormal"/></w:style>',
        "</w:styles>",
    ]
    return "".join(s)


def numbering_xml():
    def lvl(i, fmt, text, ppr="", style=None, legal=False, suff=None, start=1):
        ps = f'<w:pStyle w:val="{style}"/>' if style else ""
        lg = "<w:isLgl/>" if legal else ""
        sf = f'<w:suff w:val="{suff}"/>' if suff else ""
        return (
            f'<w:lvl w:ilvl="{i}"><w:start w:val="{start}"/><w:numFmt w:val="{fmt}"/>{ps}{lg}{sf}'
            f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/><w:pPr>{ppr}</w:pPr></w:lvl>'
        )
    contract = (
        '<w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="multilevel"/>'
        + lvl(0, "chineseCountingThousand", "第%1条", '<w:ind w:left="0" w:firstLine="0"/>', "Heading1", suff="space")
        + lvl(1, "decimal", "%1.%2", '<w:tabs><w:tab w:val="num" w:pos="720"/></w:tabs><w:ind w:left="720" w:hanging="720"/>', "Clause", legal=True)
        + lvl(2, "decimal", "（%3）", '<w:tabs><w:tab w:val="num" w:pos="1440"/></w:tabs><w:ind w:left="1440" w:hanging="720"/>', "SubClause")
        + "</w:abstractNum>"
    )
    attach = (
        '<w:abstractNum w:abstractNumId="2"><w:multiLevelType w:val="singleLevel"/>'
        + lvl(0, "chineseCountingThousand", "附件%1", '<w:ind w:left="0" w:firstLine="0"/>', "Attachment", suff="space")
        + "</w:abstractNum>"
    )
    index = (
        '<w:abstractNum w:abstractNumId="3"><w:multiLevelType w:val="singleLevel"/>'
        + lvl(0, "decimal", "%1", '<w:ind w:left="0" w:firstLine="0"/>', "TableIndex", suff="nothing")
        + "</w:abstractNum>"
    )
    nums = "".join(f'<w:num w:numId="{i}"><w:abstractNumId w:val="{i}"/></w:num>' for i in (1, 2, 3))
    return f"{XML}<w:numbering {W_NS}>{contract}{attach}{index}{nums}</w:numbering>"


def theme_xml(f):
    def fonts(tag, latin, ea):
        return (
            f'<a:{tag}><a:latin typeface="{latin}"/><a:ea typeface="{ea}"/><a:cs typeface="{latin}"/>'
            f'<a:font script="Hans" typeface="{ea}"/></a:{tag}>'
        )
    colors = "".join(
        f'<a:{n}><a:srgbClr val="{v}"/></a:{n}>'
        for n, v in [("dk1", "000000"), ("lt1", "FFFFFF"), ("dk2", "44546A"), ("lt2", "E7E6E6"), ("accent1", "4472C4"), ("accent2", "ED7D31"), ("accent3", "A5A5A5"), ("accent4", "FFC000"), ("accent5", "5B9BD5"), ("accent6", "70AD47"), ("hlink", "0563C1"), ("folHlink", "954F72")]
    )
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    ln = f'<a:ln w="6350">{fill}</a:ln>'
    return (
        f'{XML}<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="合同主题"><a:themeElements>'
        f'<a:clrScheme name="合同配色">{colors}</a:clrScheme>'
        f'<a:fontScheme name="合同字体">{fonts("majorFont", f["major_latin"], f["major_ea"])}{fonts("minorFont", f["minor_latin"], f["minor_ea"])}</a:fontScheme>'
        f'<a:fmtScheme name="Office"><a:fillStyleLst>{fill * 3}</a:fillStyleLst><a:lnStyleLst>{ln * 3}</a:lnStyleLst>'
        '<a:effectStyleLst>' + '<a:effectStyle><a:effectLst/></a:effectStyle>' * 3 + '</a:effectStyleLst>'
        f'<a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>'
    )


def build(out, fonts=None, values=None, kind="dotx", extra_clause=False, contract=None):
    data = {k: v[1] for k, v in FIELDS.items()}
    spec = contract if isinstance(contract, dict) else KINDS.get(contract)  # 条款表，或 contract_clauses 里的名称
    title = spec["title"] if spec else "合同模板"
    store = dict(data)
    store.update(values or {})
    doc = Doc(data)  # 文档内缓存保持占位符：Word 打开时应从数据源刷新
    body = build_body(doc, extra_clause, spec)
    document = f"{XML}<w:document {W_NS}><w:body>{body}{sect_body()}</w:body></w:document>"

    hdr = Doc(data)
    hdr.sdt_id = 2000
    header = f'{XML}<w:hdr {W_NS}><w:p><w:pPr><w:pStyle w:val="Header"/></w:pPr>{hdr.field("name")}<w:r><w:tab/></w:r>{hdr.field("no")}</w:p></w:hdr>'

    def fld(code, cached):
        return (
            f'<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> {code} </w:instrText></w:r>'
            f'<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>{cached}</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
        )
    footer = (
        f'{XML}<w:ftr {W_NS}><w:p><w:pPr><w:pStyle w:val="Footer"/></w:pPr>'
        f'<w:r><w:t xml:space="preserve">第 </w:t></w:r>{fld("PAGE", "1")}<w:r><w:t xml:space="preserve"> 页 共 </w:t></w:r>'
        f'{fld("SECTIONPAGES", "1")}<w:r><w:t xml:space="preserve"> 页</w:t></w:r></w:p></w:ftr>'
    )
    settings = (
        f'{XML}<w:settings {W_NS}><w:zoom w:percent="100"/><w:defaultTabStop w:val="480"/>'
        '<w:characterSpacingControl w:val="doNotCompress"/>'
        '<w:compat><w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" w:val="15"/></w:compat>'
        '<w:themeFontLang w:val="en-US" w:eastAsia="zh-CN"/>'
        '<w:clrSchemeMapping w:bg1="light1" w:t1="dark1" w:bg2="light2" w:t2="dark2" w:accent1="accent1" w:accent2="accent2" w:accent3="accent3" w:accent4="accent4" w:accent5="accent5" w:accent6="accent6" w:hyperlink="hyperlink" w:followedHyperlink="followedHyperlink"/>'
        '<w:decimalSymbol w:val="."/><w:listSeparator w:val=","/></w:settings>'
    )
    main_ct = "template.main" if kind == "dotx" else "document.main"
    wml = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    types = (
        f'{XML}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/word/document.xml" ContentType="{wml}.{main_ct}+xml"/>'
        f'<Override PartName="/word/styles.xml" ContentType="{wml}.styles+xml"/>'
        f'<Override PartName="/word/numbering.xml" ContentType="{wml}.numbering+xml"/>'
        f'<Override PartName="/word/settings.xml" ContentType="{wml}.settings+xml"/>'
        f'<Override PartName="/word/header1.xml" ContentType="{wml}.header+xml"/>'
        f'<Override PartName="/word/footer1.xml" ContentType="{wml}.footer+xml"/>'
        '<Override PartName="/word/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        '<Override PartName="/customXml/itemProps1.xml" ContentType="application/vnd.openxmlformats-officedocument.customXmlProperties+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '</Types>'
    )
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    root_rels = (
        f'{XML}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '</Relationships>'
    )
    doc_rels = (
        f'{XML}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rIdStyles" Type="{rel}/styles" Target="styles.xml"/>'
        f'<Relationship Id="rIdNumbering" Type="{rel}/numbering" Target="numbering.xml"/>'
        f'<Relationship Id="rIdSettings" Type="{rel}/settings" Target="settings.xml"/>'
        f'<Relationship Id="rIdTheme" Type="{rel}/theme" Target="theme/theme1.xml"/>'
        f'<Relationship Id="rIdHeader" Type="{rel}/header" Target="header1.xml"/>'
        f'<Relationship Id="rIdFooter" Type="{rel}/footer" Target="footer1.xml"/>'
        f'<Relationship Id="rIdData" Type="{rel}/customXml" Target="../customXml/item1.xml"/>'
        '</Relationships>'
    )
    item = f'{XML}<contract xmlns="{NS}">' + "".join(f"<{k}>{escape(v)}</{k}>" for k, v in store.items()) + "</contract>"
    item_props = (
        f'{XML}<ds:datastoreItem ds:itemID="{STORE_ID}" xmlns:ds="http://schemas.openxmlformats.org/officeDocument/2006/customXml">'
        f'<ds:schemaRefs><ds:schemaRef ds:uri="{NS}"/></ds:schemaRefs></ds:datastoreItem>'
    )
    item_rels = (
        f'{XML}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/customXmlProps" Target="itemProps1.xml"/></Relationships>'
    )
    core = (
        f'{XML}<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">' f'<dc:title>{title}</dc:title></cp:coreProperties>'
    )
    parts = {
        "[Content_Types].xml": types,
        "_rels/.rels": root_rels,
        "docProps/core.xml": core,
        "word/document.xml": document,
        "word/_rels/document.xml.rels": doc_rels,
        "word/styles.xml": styles_xml(),
        "word/numbering.xml": numbering_xml(),
        "word/settings.xml": settings,
        "word/header1.xml": header,
        "word/footer1.xml": footer,
        "word/theme/theme1.xml": theme_xml(fonts or BASE_FONTS),
        "customXml/item1.xml": item,
        "customXml/itemProps1.xml": item_props,
        "customXml/_rels/item1.xml.rels": item_rels,
    }
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in parts.items():
            z.writestr(name, content)
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent.parent / "data/templates" / "合同"
    print(build(target / "通用合同.dotx"))
    for name in KINDS:
        print(build(target / f"{name}.dotx", contract=name))
