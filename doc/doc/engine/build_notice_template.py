"""生成公告模板（.dotx / .docx）。版式参照 GB/T 9704-2012，不含红头。

用法：uv run build_notice_template.py [输出文件]
"""
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from .build_contract_template import W_NS, XML, line, pstyle, theme_xml

NS = "urn:notice-template"
STORE_ID = "{2E8A4C93-61B0-4D7E-A5F2-9C3D1E7B6A20}"
BASE_FONTS = dict(major_ea="黑体", minor_ea="仿宋", major_latin="Times New Roman", minor_latin="Times New Roman")
FIELDS = {
    "title": ("标题", "关于【事项】的公告"),
    "to": ("主送单位", "【主送单位】"),
    "org": ("发布单位", "【发布单位】"),
    "date": ("发布日期", "【YYYY年M月D日】"),
}
# 版心 156mm × 225mm：22 行需要 225mm÷22≈28.9pt
LINE = 578
# 三号 16pt 排 28 字超过 156mm，用字符网格压到每字约 15.8pt
SECTION = (
    '<w:pgSz w:w="11906" w:h="16838"/>'
    '<w:pgMar w:top="2098" w:right="1474" w:bottom="1984" w:left="1588" w:header="851" w:footer="1304" w:gutter="0"/>'
    f'<w:docGrid w:type="linesAndChars" w:linePitch="{LINE}" w:charSpace="-860"/>'
)
THEME_MAJOR = '<w:rFonts w:asciiTheme="majorHAnsi" w:eastAsiaTheme="majorEastAsia" w:hAnsiTheme="majorHAnsi" w:cstheme="majorBidi"/>'


def literal(ea):
    return f'<w:rFonts w:ascii="Times New Roman" w:eastAsia="{ea}" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>'


class Body:
    def __init__(self):
        self.sdt = 3000

    def run(self, text):
        return f'<w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r>'

    def field(self, key):
        self.sdt += 1
        title, value = FIELDS[key]
        return (
            f'<w:sdt><w:sdtPr><w:alias w:val="{title}"/><w:tag w:val="{key}"/><w:id w:val="{self.sdt}"/><w:lock w:val="sdtLocked"/>'
            f'<w:dataBinding w:prefixMappings="xmlns:n=\'{NS}\'" w:xpath="/n:notice[1]/n:{key}[1]" w:storeItemID="{STORE_ID}"/><w:text/></w:sdtPr>'
            f"<w:sdtContent>{self.run(value)}</w:sdtContent></w:sdt>"
        )

    def p(self, style, content):
        return f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{content}</w:p>'


def document(sample=""):
    b = Body()
    text = [
        b.p("NoticeTitle", b.field("title")),
        b.p("NoticeTo", b.field("to") + b.run("：")),
        b.p("BodyText", b.run("【公告正文。说明公告的依据、目的和主要事项。】" + sample)),
        b.p("Heading1", b.run("【一级标题】")),
        b.p("BodyText", b.run("【正文内容。】")),
        b.p("Heading2", b.run("【二级标题】")),
        b.p("BodyText", b.run("【正文内容。】")),
        b.p("Heading3", b.run("【三级标题】")),
        b.p("BodyText", b.run("【正文内容。】")),
        b.p("Heading4", b.run("【四级标题】")),
        b.p("BodyText", b.run("【正文内容。】")),
        b.p("Heading1", b.run("【一级标题】")),
        b.p("BodyText", b.run("特此公告。")),
        b.p("SignOrg", b.field("org")),
        b.p("SignDate", b.field("date")),
    ]
    return f'{XML}<w:document {W_NS}><w:body>{"".join(text)}<w:sectPr><w:footerReference w:type="default" r:id="rIdFooterOdd"/><w:footerReference w:type="even" r:id="rIdFooterEven"/>{SECTION}</w:sectPr></w:body></w:document>'


def styles():
    return "".join([
        XML, f"<w:styles {W_NS}>",
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:asciiTheme="minorHAnsi" w:eastAsiaTheme="minorEastAsia" w:hAnsiTheme="minorHAnsi" w:cstheme="minorBidi"/>'
        '<w:kern w:val="2"/><w:sz w:val="32"/><w:szCs w:val="32"/><w:lang w:val="en-US" w:eastAsia="zh-CN" w:bidi="ar-SA"/>'
        '</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:widowControl/><w:autoSpaceDE/><w:autoSpaceDN/>'
        f'<w:spacing w:before="0" w:after="0" {line(LINE)}/></w:pPr></w:pPrDefault></w:docDefaults>',
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>',
        '<w:style w:type="character" w:default="1" w:styleId="DefaultParagraphFont"><w:name w:val="Default Paragraph Font"/><w:uiPriority w:val="1"/><w:semiHidden/></w:style>',
        '<w:style w:type="numbering" w:default="1" w:styleId="NoList"><w:name w:val="No List"/><w:uiPriority w:val="99"/><w:semiHidden/></w:style>',
        pstyle("NoticeTitle", "公文标题", f'<w:spacing w:after="{LINE}" w:line="720" w:lineRule="exact"/><w:jc w:val="center"/>', literal("方正小标宋简体") + '<w:sz w:val="44"/><w:szCs w:val="44"/>', next_="NoticeTo"),
        pstyle("NoticeTo", "主送单位", "", next_="BodyText"),
        pstyle("BodyText", "公文正文", '<w:ind w:firstLineChars="200" w:firstLine="640"/><w:jc w:val="both"/>'),
        pstyle("Heading1", "heading 1", '<w:keepNext/><w:numPr><w:numId w:val="1"/></w:numPr><w:outlineLvl w:val="0"/>', THEME_MAJOR, next_="BodyText", custom=False, extra='<w:aliases w:val="一级标题"/>'),
        pstyle("Heading2", "heading 2", '<w:keepNext/><w:numPr><w:ilvl w:val="1"/><w:numId w:val="1"/></w:numPr><w:outlineLvl w:val="1"/>', literal("楷体"), next_="BodyText", custom=False, extra='<w:aliases w:val="二级标题"/>'),
        pstyle("Heading3", "heading 3", '<w:keepNext/><w:numPr><w:ilvl w:val="2"/><w:numId w:val="1"/></w:numPr><w:outlineLvl w:val="2"/>', next_="BodyText", custom=False, extra='<w:aliases w:val="三级标题"/>'),
        pstyle("Heading4", "heading 4", '<w:keepNext/><w:numPr><w:ilvl w:val="3"/><w:numId w:val="1"/></w:numPr><w:outlineLvl w:val="3"/>', next_="BodyText", custom=False, extra='<w:aliases w:val="四级标题"/>'),
        pstyle("SignOrg", "落款单位", '<w:keepNext/><w:spacing w:before="1156"/><w:ind w:rightChars="400" w:right="1280"/><w:jc w:val="right"/>', next_="SignDate"),
        pstyle("SignDate", "落款日期", '<w:ind w:rightChars="400" w:right="1280"/><w:jc w:val="right"/>'),
        pstyle("Footer", "footer", f'<w:spacing {line(360)}/>', literal("宋体") + '<w:sz w:val="28"/><w:szCs w:val="28"/>', custom=False, ui=False),
        pstyle("FooterOdd", "页码单页", '<w:ind w:right="280"/><w:jc w:val="right"/>', based="Footer", ui=False),
        pstyle("FooterEven", "页码双页", '<w:ind w:left="280"/><w:jc w:val="left"/>', based="Footer", ui=False),
        "</w:styles>",
    ])


def numbering():
    def lvl(i, fmt, text, style):
        return (
            f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:pStyle w:val="{style}"/><w:suff w:val="nothing"/>'
            f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:firstLineChars="200" w:firstLine="640"/></w:pPr></w:lvl>'
        )
    levels = (
        lvl(0, "chineseCountingThousand", "%1、", "Heading1")
        + lvl(1, "chineseCountingThousand", "（%2）", "Heading2")
        + lvl(2, "decimal", "%3.", "Heading3")
        + lvl(3, "decimal", "（%4）", "Heading4")
    )
    return f'{XML}<w:numbering {W_NS}><w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="multilevel"/>{levels}</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num></w:numbering>'


def footer(style):
    def r(t):
        return f'<w:r><w:t xml:space="preserve">{t}</w:t></w:r>'
    fld = '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
    return f'{XML}<w:ftr {W_NS}><w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{r("— ")}{fld}{r(" —")}</w:p></w:ftr>'


def build(out, fonts=None, kind="dotx", sample="", values=None):
    wml = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    main = "template.main" if kind == "dotx" else "document.main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
    data = {k: v[1] for k, v in FIELDS.items()} | (values or {})
    parts = {
        "[Content_Types].xml": (
            f'{XML}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{wml}.{main}+xml"/><Override PartName="/word/styles.xml" ContentType="{wml}.styles+xml"/>'
            f'<Override PartName="/word/numbering.xml" ContentType="{wml}.numbering+xml"/><Override PartName="/word/settings.xml" ContentType="{wml}.settings+xml"/>'
            f'<Override PartName="/word/footer1.xml" ContentType="{wml}.footer+xml"/><Override PartName="/word/footer2.xml" ContentType="{wml}.footer+xml"/>'
            '<Override PartName="/word/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
            '<Override PartName="/customXml/itemProps1.xml" ContentType="application/vnd.openxmlformats-officedocument.customXmlProperties+xml"/></Types>'
        ),
        "_rels/.rels": f'{XML}<Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="{rel}/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": document(sample),
        "word/_rels/document.xml.rels": (
            f'{XML}<Relationships xmlns="{pkg}"><Relationship Id="rIdStyles" Type="{rel}/styles" Target="styles.xml"/>'
            f'<Relationship Id="rIdNumbering" Type="{rel}/numbering" Target="numbering.xml"/><Relationship Id="rIdSettings" Type="{rel}/settings" Target="settings.xml"/>'
            f'<Relationship Id="rIdTheme" Type="{rel}/theme" Target="theme/theme1.xml"/><Relationship Id="rIdFooterOdd" Type="{rel}/footer" Target="footer1.xml"/>'
            f'<Relationship Id="rIdFooterEven" Type="{rel}/footer" Target="footer2.xml"/><Relationship Id="rIdData" Type="{rel}/customXml" Target="../customXml/item1.xml"/></Relationships>'
        ),
        "word/styles.xml": styles(),
        "word/numbering.xml": numbering(),
        "word/settings.xml": (
            f'{XML}<w:settings {W_NS}><w:zoom w:percent="100"/><w:defaultTabStop w:val="640"/><w:evenAndOddHeaders/><w:characterSpacingControl w:val="doNotCompress"/>'
            '<w:compat><w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" w:val="15"/></w:compat>'
            '<w:themeFontLang w:val="en-US" w:eastAsia="zh-CN"/>'
            '<w:clrSchemeMapping w:bg1="light1" w:t1="dark1" w:bg2="light2" w:t2="dark2" w:accent1="accent1" w:accent2="accent2" w:accent3="accent3" w:accent4="accent4" w:accent5="accent5" w:accent6="accent6" w:hyperlink="hyperlink" w:followedHyperlink="followedHyperlink"/>'
            '<w:decimalSymbol w:val="."/><w:listSeparator w:val=","/></w:settings>'
        ),
        "word/footer1.xml": footer("FooterOdd"),
        "word/footer2.xml": footer("FooterEven"),
        "word/theme/theme1.xml": theme_xml(fonts or BASE_FONTS),
        "customXml/item1.xml": f'{XML}<notice xmlns="{NS}">' + "".join(f"<{k}>{escape(v)}</{k}>" for k, v in data.items()) + "</notice>",
        "customXml/itemProps1.xml": f'{XML}<ds:datastoreItem ds:itemID="{STORE_ID}" xmlns:ds="http://schemas.openxmlformats.org/officeDocument/2006/customXml"><ds:schemaRefs><ds:schemaRef ds:uri="{NS}"/></ds:schemaRefs></ds:datastoreItem>',
        "customXml/_rels/item1.xml.rels": f'{XML}<Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="{rel}/customXmlProps" Target="itemProps1.xml"/></Relationships>',
    }
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in parts.items():
            z.writestr(name, content)
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent.parent / "data/templates" / "行政" / "通知.dotx"
    print(build(target))
