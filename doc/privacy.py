"""外发前的检查：文件里页面上看不见、或不该给客户看的内容。每条是 (级别, 说明)。"""
from __future__ import annotations

import io
import re
import zipfile
from decimal import Decimal
from pathlib import Path

import openpyxl
from lxml import etree

from . import DocError

INSIDE = re.compile(r"底价|进价|成本价|采购价|成本合计|毛利|利润|报价系数|加价率|供应商报价|内部资料|不外发")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CORE = {"creator": "作者", "lastModifiedBy": "最后修改人", "description": "备注", "keywords": "关键词", "subject": "主题", "category": "类别"}


def secrets(q: dict) -> dict:
    """报价模型里不能外传的内容：供应商、内部备注，和没有出现在对外明细里的进价。"""
    from . import money, quote

    got = quote.compute(q)
    shown = {Decimal(str(v)).normalize() for r in got["行"] for k in ("单价", "金额", "数量", "未税金额", "税额", "税率") if (v := r[k]) not in (None, "")}
    shown |= {v.normalize() for t in got["税"] for v in t.values()} | {v.normalize() for v in (got["总价"], got["未税合计"], got["税额合计"]) if v is not None}
    public = " ".join(str(r[k]) for r in got["行"] for k in ("名称", "品牌", "规格型号", "备注")) + " ".join([q["标题"], q["客户"], q["报价单位"], q["项目"], *q["说明"]])
    words = {str(c[k]).strip() for c in q["成本项"] for k in ("供应商", "备注") if len(str(c.get(k) or "").strip()) > 1}
    plans = [v for p in q["方案"].values() for v in p.values()]
    words |= {str(v[k]).strip() for v in plans for k in ("供应商", "备注") if len(str(v.get(k) or "").strip()) > 1}
    prices = {p.normalize() for c in [*q["成本项"], *plans] if (p := money.num(c.get("进价"))) and p.normalize() not in shown and p != p.to_integral() or (p and p >= 100 and p.normalize() not in shown)}
    return {"文字": sorted(w for w in words if w not in public), "数": prices}


def scan(data: bytes | Path, suffix: str = "", inside: dict | None = None) -> list[tuple[str, str]]:
    suffix = suffix or data.suffix
    raw = data.read_bytes() if isinstance(data, Path) else data
    inside = inside or {"文字": [], "数": set()}
    try:
        if suffix.lower() in (".xlsx", ".xlsm", ".xltx"):
            out = _xlsx(raw, inside)
        elif suffix.lower() in (".docx", ".dotx"):
            out = _docx(raw, inside)
        elif suffix.lower() == ".pdf":
            out = _pdf(raw, inside)
        else:
            raise DocError(f"不会检查 {suffix} 文件")
    except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError) as e:
        raise DocError(f"文件读不了：{e}") from None
    return list(dict.fromkeys(out))


def _words(text: str, where: str, inside: dict) -> list[tuple[str, str]]:
    out = [("严重", f"{where} 有内部用语「{m[0]}」")] if (m := INSIDE.search(text)) else []
    return out + [("严重", f"{where} 有内部内容「{w[:20]}」") for w in inside["文字"] if w in text]


def _package(z: zipfile.ZipFile) -> list[tuple[str, str]]:
    """Office 文件共有的：元数据、外部链接、嵌入对象、自定义 XML。"""
    out = []
    for name in z.namelist():
        if name == "docProps/core.xml":
            for el in etree.fromstring(z.read(name)):
                tag = etree.QName(el).localname
                if tag in CORE and (el.text or "").strip():
                    out.append(("重要", f"文件属性里有{CORE[tag]}「{el.text.strip()[:30]}」"))
        elif name == "docProps/custom.xml":
            out.append(("重要", "有自定义文件属性"))
        elif name == "docProps/app.xml":
            for el in etree.fromstring(z.read(name)):
                if etree.QName(el).localname in ("Company", "Manager") and (el.text or "").strip():
                    out.append(("重要", f"文件属性里有单位或主管「{el.text.strip()[:30]}」"))
        elif re.search(r"embeddings/|activeX|vbaProject|oleObject", name):
            out.append(("严重", f"有嵌入对象或宏 {name}"))
        elif name.endswith(".rels"):
            for el in etree.fromstring(z.read(name)):
                if el.get("TargetMode") == "External":
                    target = el.get("Target") or ""
                    bad = not re.match(r"(https?|mailto|tel):", target)
                    out.append(("严重" if bad else "重要", f"有{'指向本机文件的' if bad else ''}链接 {target[:60]}"))
    return out


def _xlsx(raw: bytes, inside: dict) -> list[tuple[str, str]]:
    z = zipfile.ZipFile(io.BytesIO(raw))
    out = _package(z)
    for name in z.namelist():
        if "externalLinks/" in name and name.endswith(".xml"):
            out.append(("严重", "引用了别的工作簿"))
        elif re.search(r"comments\d*\.xml|threadedComment|persons/", name):
            out.append(("严重", "有批注"))
        elif re.search(r"pivotCache|customXml/item\d", name):
            out.append(("严重", f"有页面上看不到的数据 {name}"))
        elif name == "xl/sharedStrings.xml":
            out += _words("".join(etree.fromstring(z.read(name)).itertext()), "工作簿文字", inside)
    wb, values = openpyxl.load_workbook(io.BytesIO(raw)), openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            out.append(("严重", f"隐藏的工作表「{ws.title}」"))
        out += _words(ws.title, f"工作表名「{ws.title}」", inside)
        for r, d in ws.row_dimensions.items():
            if d.hidden or d.height == 0:
                out.append(("严重", f"{ws.title} 第 {r} 行隐藏"))
        for c, d in ws.column_dimensions.items():
            if d.hidden or d.width == 0:
                out.append(("严重", f"{ws.title} {c} 列隐藏"))
        if ws.data_validations and ws.data_validations.dataValidation:
            out.append(("重要", f"{ws.title} 有下拉或输入限制，来源可能带内部内容"))
        if ws.conditional_formatting:
            out.append(("一般", f"{ws.title} 有条件格式"))
        for part in (ws.oddHeader, ws.oddFooter, ws.evenHeader, ws.evenFooter, ws.firstHeader, ws.firstFooter):
            out += _words(" ".join(x.text or "" for x in (part.left, part.center, part.right)), f"{ws.title} 页眉页脚", inside)
        for row in ws.iter_rows():
            for c in row:
                if c.comment:
                    out.append(("严重", f"{ws.title}!{c.coordinate} 有批注"))
                if c.hyperlink:
                    out.append(("重要", f"{ws.title}!{c.coordinate} 有链接"))
                if c.value is None:
                    continue
                v = values[ws.title][c.coordinate].value
                text = getattr(c.value, "text", c.value)
                if isinstance(text, str):
                    out += _words(f"{text} {v if isinstance(v, str) else ''}", f"{ws.title}!{c.coordinate}", inside)
                    if text.startswith("=") and re.search(r"\[|\.xls|file:", re.sub(r'"[^"]*"', "", text)):
                        out.append(("严重", f"{ws.title}!{c.coordinate} 的公式引用别的文件"))
                if isinstance(v, (int, float)) and not isinstance(v, bool) and Decimal(str(v)).normalize() in inside["数"]:
                    out.append(("严重", f"{ws.title}!{c.coordinate} 的 {v} 等于内部进价"))
                if c.font and c.font.color and c.font.color.type == "rgb" and str(c.font.color.rgb).upper() == "FFFFFFFF" and not (c.fill and c.fill.fill_type):
                    out.append(("严重", f"{ws.title}!{c.coordinate} 是白色文字"))
                if c.number_format == ";;;":
                    out.append(("严重", f"{ws.title}!{c.coordinate} 用格式隐藏了内容"))
    for name, dn in wb.defined_names.items():
        out.append(("重要", f"有命名区域「{name}」"))
    return out


def _docx(raw: bytes, inside: dict) -> list[tuple[str, str]]:
    z = zipfile.ZipFile(io.BytesIO(raw))
    out = _package(z)
    for name in z.namelist():
        if name in ("word/comments.xml", "word/people.xml"):
            if len(etree.fromstring(z.read(name))):
                out.append(("严重" if "comments" in name else "重要", "有批注" if "comments" in name else "有审阅人信息"))
        elif re.fullmatch(r"customXml/item\d+\.xml", name) and b"urn:contract-template" not in z.read(name):
            if re.search(r"[一-鿿]", z.read(name).decode("utf-8", "replace")):
                out.append(("重要", f"{name} 有页面上看不到的文字"))
        elif re.fullmatch(r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml", name):
            root = etree.fromstring(z.read(name))
            if any(True for _ in root.iter(f"{W}ins", f"{W}del", f"{W}moveFrom", f"{W}moveTo")):
                out.append(("严重", "有没接受的修订"))
            for el in root.iter(f"{W}vanish"):
                if el.get(f"{W}val") not in ("0", "false"):
                    out.append(("严重", "有隐藏文字"))
            out += _words("".join(t.text or "" for t in root.iter(f"{W}t")), "正文" if "document" in name else "页眉页脚", inside)
    return out


def _pdf(raw: bytes, inside: dict) -> list[tuple[str, str]]:
    from pypdf import PdfReader

    r, out = PdfReader(io.BytesIO(raw)), []
    if r.is_encrypted:
        return [("重要", "PDF 有密码，没有检查内容")]
    for k, what in (("/Author", "作者"), ("/Subject", "主题"), ("/Keywords", "关键词")):
        if v := str((r.metadata or {}).get(k) or "").strip():
            out.append(("重要", f"PDF 属性里有{what}「{v[:30]}」"))
    if r.attachments:
        out.append(("严重", "PDF 里有附件"))
    for n, page in enumerate(r.pages, 1):
        kinds = {a.get_object().get("/Subtype") for a in page.get("/Annots") or []}
        if kinds - {"/Link", "/Widget"}:
            out.append(("严重", f"第 {n} 页有批注"))
        out += _words(page.extract_text() or "", f"第 {n} 页", inside)
    return out


