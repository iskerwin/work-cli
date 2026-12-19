"""Give a Word document one set of styles: classify each paragraph, drop its direct formatting, apply the style.

Usage: uv run restyle_docx.py IN.docx [OUT.docx] [--json REPORT.json]

Without OUT.docx the result goes next to the input as IN_排版.docx; an existing file there is left alone.

Roles: 标题 1-4 (heading styles, outline levels, or short typed-number lines such as 一、 / （一） / 1.1),
正文段落, 表格文字 and 表格文字居中 (inside tables, by the cell's alignment), 图片 (paragraphs holding only a picture) and 题注 (图1 / 表1 lines).
Bold, italic, underline, colour highlights and run styles are kept because they carry meaning; fonts, sizes,
alignment, spacing and indents set directly are removed so the styles decide them. Fonts go into the theme
(headings 黑体, body 宋体, Latin Times New Roman), so 设计 → 字体 changes the whole document.
Text is never changed: the script stops if the text, or the number of paragraphs carrying list numbering,
differs before and after. Paragraphs numbered through their own style (条, 款, List Number) keep that style. Typed numbers stay typed and are
reported, because turning them into list numbering needs a reading of the document.
"""
import argparse
import collections
import copy
import json
import re
import sys
import zipfile
from pathlib import Path

from lxml import etree

from .legacy import modern

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS = {"w": W, "a": A}
q = lambda tag: f"{{{W}}}{tag}"

HEADING_NUMBER = [  # typed numbering → outline level (0 is 标题 1), for short lines only
    (re.compile(r"^第[一二三四五六七八九十百]+[章部分篇]"), 0),
    (re.compile(r"^[一二三四五六七八九十]+[、.．]"), 0),
    (re.compile(r"^（[一二三四五六七八九十]+）"), 1),
    (re.compile(r"^\d+\.\d+\.\d+(?![\d.])"), 2),
    (re.compile(r"^\d+\.\d+(?![\d.])"), 1),
    (re.compile(r"^\d+[、.．](?!\d)"), 2),
]
CAPTION = re.compile(r"^\s*[图表]\s*\d+([-.－]\d+)?")
STRIP_RPR = ("rFonts", "sz", "szCs", "kern", "spacing", "w", "position")
STRIP_PPR = ("jc", "spacing", "ind", "snapToGrid", "adjustRightInd", "wordWrap", "autoSpaceDE", "autoSpaceDN", "outlineLvl", "keepNext", "keepLines", "widowControl")

# 字号: 三号 16pt, 四号 14pt, 小四 12pt, 五号 10.5pt. Sizes are half-points.
STYLES = {
    # Normal stays plain because header, footer and other styles inherit from it; body paragraphs get 正文段落.
    "Normal": dict(name="Normal", font="minor", size=24, line=240),
    "Body": dict(name="正文段落", font="minor", size=24, jc="both", line=360, first_line=True, custom=True),
    "Heading1": dict(name="heading 1", font="major", size=32, bold=True, level=0, before=240, after=120, line=360),
    "Heading2": dict(name="heading 2", font="major", size=28, bold=True, level=1, before=200, after=100, line=360),
    "Heading3": dict(name="heading 3", font="major", size=24, bold=True, level=2, before=120, after=60, line=360),
    "Heading4": dict(name="heading 4", font="major", size=24, level=3, before=120, after=60, line=360),
    "TableText": dict(name="表格文字", font="minor", size=21, line=240, custom=True),
    "TableCenter": dict(name="表格文字居中", font="minor", size=21, jc="center", line=240, custom=True),
    "Picture": dict(name="图片", font="minor", size=21, jc="center", line=240, custom=True),
    "Caption": dict(name="caption", font="minor", size=21, jc="center", line=240, after=120),
}
THEME_FONTS = dict(major_ea="黑体", minor_ea="宋体", latin="Times New Roman")


def text_of(el):
    return "".join(el.itertext()) if el is not None else ""


def body_text(root):
    return "".join(t.text or "" for t in root.iter(q("t")))


def style_ids(styles):
    """Map a style's lowercase name to its id: WPS names headings 'heading 1' but gives them ids such as '2'."""
    return {s.find("w:name", NS).get(q("val")).lower(): s.get(q("styleId")) for s in styles.iterfind("w:style", NS) if s.find("w:name", NS) is not None}


def heading_level(p, styles_by_id):
    ppr = p.find("w:pPr", NS)
    sid = ppr.find("w:pStyle", NS).get(q("val")) if ppr is not None and ppr.find("w:pStyle", NS) is not None else None
    name = styles_by_id.get(sid, "")
    m = re.match(r"(?:heading|标题)\s*(\d)", name, re.I)
    if m:
        return min(int(m.group(1)), 4) - 1
    lvl = ppr.find("w:outlineLvl", NS) if ppr is not None else None
    if lvl is not None and int(lvl.get(q("val"))) < 9:
        return min(int(lvl.get(q("val"))), 3)
    text = text_of(p).strip()
    if 0 < len(text) <= 40 and not re.search(r"[。；;：:，,]$", text):
        for pattern, level in HEADING_NUMBER:
            # Below 一、 a typed number also starts list items and steps ("1. 打开 APP"), so ask for a bold line too.
            if pattern.match(text) and (level == 0 or all_bold(p)):
                return level
    return None


def all_bold(p):
    runs = [r for r in p.iter(q("r")) if text_of(r.find("w:t", NS)).strip()]
    def bold(r):
        b = r.find("w:rPr/w:b", NS)
        return b is not None and b.get(q("val"), "1") not in ("0", "false")
    return bool(runs) and all(bold(r) for r in runs)


def numbered_styles(styles):
    """Paragraph style ids whose own definition or basedOn chain attaches list numbering."""
    defs = {s.get(q("styleId")): s for s in styles.iterfind("w:style", NS)}
    def has(sid, seen=()):
        s = defs.get(sid)
        if s is None or sid in seen:
            return False
        if s.find("w:pPr/w:numPr", NS) is not None:
            return True
        base = s.find("w:basedOn", NS)
        return base is not None and has(base.get(q("val")), seen + (sid,))
    return {sid for sid in defs if has(sid)}


def pstyle(p):
    el = p.find("w:pPr/w:pStyle", NS)
    return el.get(q("val")) if el is not None else None


def numbered_count(doc, styles):
    """Paragraphs that show list numbering, directly or through their style."""
    styled = numbered_styles(styles)
    return sum(1 for p in doc.iter(q("p")) if p.find("w:pPr/w:numPr", NS) is not None or pstyle(p) in styled)


def classify(p, styles_by_id):
    ppr = p.find("w:pPr", NS)
    sid = ppr.find("w:pStyle", NS).get(q("val")) if ppr is not None and ppr.find("w:pStyle", NS) is not None else ""
    if re.match(r"(toc|目录)", styles_by_id.get(sid, sid), re.I) or p.find(".//w:instrText", NS) is not None and "TOC" in text_of(p.find(".//w:instrText", NS)):
        return "keep"
    text = text_of(p).strip()
    has_picture = p.find(".//w:drawing", NS) is not None or p.find(".//w:pict", NS) is not None
    if has_picture and not text:
        return "Picture"
    if p.xpath("ancestor::w:tbl", namespaces=NS):
        jc = ppr.find("w:jc", NS) if ppr is not None else None
        return "TableCenter" if jc is not None and jc.get(q("val")) == "center" else "TableText"
    if CAPTION.match(text) and len(text) <= 60:
        return "Caption"
    level = heading_level(p, styles_by_id)
    if level is not None:
        return f"Heading{level + 1}"
    return "Body"


def strip(parent, tags):
    if parent is None:
        return
    for tag in tags:
        for el in parent.findall(f"w:{tag}", NS):
            parent.remove(el)


def set_style(p, sid):
    ppr = p.find("w:pPr", NS)
    if ppr is None:
        ppr = etree.Element(q("pPr"))
        p.insert(0, ppr)
    old = ppr.find("w:pStyle", NS)
    if old is not None:
        ppr.remove(old)
    el = etree.Element(q("pStyle"))
    el.set(q("val"), sid)
    ppr.insert(0, el)


def style_xml(sid, spec):
    s = etree.Element(q("style"))
    s.set(q("type"), "paragraph")
    s.set(q("styleId"), sid)
    if spec.get("custom"):
        s.set(q("customStyle"), "1")
    if sid == "Normal":
        s.set(q("default"), "1")
    etree.SubElement(s, q("name")).set(q("val"), spec["name"])
    if sid != "Normal":
        etree.SubElement(s, q("basedOn")).set(q("val"), "Normal")
        etree.SubElement(s, q("next")).set(q("val"), "Body")
    etree.SubElement(s, q("qFormat"))
    ppr = etree.SubElement(s, q("pPr"))
    if "level" in spec:
        etree.SubElement(ppr, q("keepNext"))
        etree.SubElement(ppr, q("keepLines"))
    spacing = etree.SubElement(ppr, q("spacing"))
    spacing.set(q("before"), str(spec.get("before", 0)))
    spacing.set(q("after"), str(spec.get("after", 0)))
    spacing.set(q("line"), str(spec["line"]))
    spacing.set(q("lineRule"), "auto")
    ind = etree.SubElement(ppr, q("ind"))
    if spec.get("first_line"):
        ind.set(q("firstLineChars"), "200")
    else:
        ind.set(q("firstLineChars"), "0")
        ind.set(q("firstLine"), "0")
    etree.SubElement(ppr, q("jc")).set(q("val"), spec.get("jc", "left"))
    if "level" in spec:
        etree.SubElement(ppr, q("outlineLvl")).set(q("val"), str(spec["level"]))
    rpr = etree.SubElement(s, q("rPr"))
    fonts = etree.SubElement(rpr, q("rFonts"))
    for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(q(attr + "Theme"), f"{spec['font']}{'EastAsia' if attr == 'eastAsia' else 'HAnsi' if attr != 'cs' else 'Bidi'}")
    if spec.get("bold"):
        etree.SubElement(rpr, q("b"))
        etree.SubElement(rpr, q("bCs"))
    etree.SubElement(rpr, q("sz")).set(q("val"), str(spec["size"]))
    etree.SubElement(rpr, q("szCs")).set(q("val"), str(spec["size"]))
    return s


def apply_styles(styles):
    """Replace or add the role styles, reusing an existing id when the name matches (WPS heading ids)."""
    ids = style_ids(styles)
    used = {}
    for sid, spec in STYLES.items():
        real = ids.get(spec["name"].lower(), sid)
        taken = styles.xpath(f'w:style[@w:styleId="{real}"]/w:name/@w:val', namespaces=NS)
        if taken and taken[0].lower() != spec["name"].lower():
            real = f"{sid}Restyled"  # the id belongs to another style, such as a template's 表格居中; leave that one alone
        new = style_xml(real, spec)
        for old in styles.xpath(f'w:style[@w:styleId="{real}"]', namespaces=NS):
            num = old.find("w:pPr/w:numPr", NS)
            if num is not None:  # a heading bound to a multilevel list keeps its numbering
                new.find("w:pPr", NS).insert(0, copy.deepcopy(num))
            styles.remove(old)
        styles.append(new)
        used[sid] = real
    for s in styles.iterfind("w:style", NS):  # only one default paragraph style
        if s.get(q("type")) == "paragraph" and s.get(q("default")) == "1" and s.get(q("styleId")) != used["Normal"]:
            del s.attrib[q("default")]
    for el in styles.xpath("w:style/w:basedOn|w:style/w:next", namespaces=NS):  # basedOn Normal must point at the real id
        if el.get(q("val")) in ("Normal", "Body"):
            el.set(q("val"), used[el.get(q("val"))])
    # Fonts come from the theme, so remove literal fonts from the document defaults.
    for fonts in styles.xpath("w:docDefaults/w:rPrDefault/w:rPr/w:rFonts", namespaces=NS):
        fonts.getparent().remove(fonts)
    return used


def set_theme(theme):
    for kind, ea in (("major", THEME_FONTS["major_ea"]), ("minor", THEME_FONTS["minor_ea"])):
        font = theme.find(f".//a:{kind}Font", NS)
        if font is None:
            continue
        font.find("a:latin", NS).set("typeface", THEME_FONTS["latin"])
        font.find("a:ea", NS).set("typeface", ea)
        for alt in font.findall("a:font", NS):  # a per-script override would win over the ea slot
            if alt.get("script") in ("Hans", "Hant"):
                alt.set("typeface", ea)


def restyle(src, dst):
    with zipfile.ZipFile(src) as z:
        parts = {n: z.read(n) for n in z.namelist()}
        infos = {i.filename: i for i in z.infolist()}
    doc = etree.fromstring(parts["word/document.xml"])
    styles = etree.fromstring(parts["word/styles.xml"])
    before = body_text(doc)
    by_id = {s.get(q("styleId")): (s.find("w:name", NS).get(q("val")) if s.find("w:name", NS) is not None else "") for s in styles.iterfind("w:style", NS)}
    numbered_before = numbered_count(doc, styles)
    listed = numbered_styles(styles)
    heading_ids = {sid for sid, name in by_id.items() if re.match(r"(heading|标题)\s*\d", name or "", re.I)}
    roles, typed = collections.Counter(), []
    plan = []
    for p in doc.iter(q("p")):
        # A paragraph numbered through its own style (条, 款, List Number) keeps that style, or its numbers go.
        role = "keep" if pstyle(p) in listed - heading_ids else classify(p, by_id)
        roles[role] += 1
        plan.append((p, role))
        if role.startswith("Heading") and re.match(r"^\s*(第[一二三四五六七八九十]+|[一二三四五六七八九十]+[、.．]|（[一二三四五六七八九十]+）|\d+(\.\d+)*[、.．\s])", text_of(p)):
            typed.append(text_of(p).strip()[:30])
    used = apply_styles(styles)
    for p, role in plan:
        if role == "keep":  # table-of-contents lines keep their TOC style and tabs; only run fonts go
            for rpr in p.xpath("w:pPr/w:rPr|.//w:r/w:rPr", namespaces=NS):
                strip(rpr, STRIP_RPR)
            continue
        ppr = p.find("w:pPr", NS)
        for off in ppr.xpath('w:pageBreakBefore[@w:val="0" or @w:val="false"]', namespaces=NS) if ppr is not None else []:
            ppr.remove(off)  # WPS writes an explicit "no page break" on every paragraph
        strip(ppr, STRIP_PPR)
        if ppr is not None:
            strip(ppr.find("w:rPr", NS), STRIP_RPR)
        set_style(p, used[role])
        for r in p.iter(q("r")):
            strip(r.find("w:rPr", NS), STRIP_RPR)
    # A picture stays with the caption under it; a style-wide keep-with-next would also tie it to the next heading.
    for (p, role), (_, nxt) in zip(plan, plan[1:]):
        if role == "Picture" and nxt == "Caption":
            etree.SubElement(p.find("w:pPr", NS), q("keepNext"))
    after = body_text(doc)
    if before != after:
        raise SystemExit("text changed during restyling; nothing written")
    numbered_after = numbered_count(doc, styles)
    if numbered_after != numbered_before:
        raise SystemExit(f"list numbering would change ({numbered_before} numbered paragraphs before, {numbered_after} after); nothing written")
    parts["word/document.xml"] = etree.tostring(doc, xml_declaration=True, encoding="UTF-8", standalone=True)
    parts["word/styles.xml"] = etree.tostring(styles, xml_declaration=True, encoding="UTF-8", standalone=True)
    theme_name = next((n for n in parts if re.match(r"word/theme/theme\d*\.xml$", n)), None)
    if theme_name:
        theme = etree.fromstring(parts[theme_name])
        set_theme(theme)
        parts[theme_name] = etree.tostring(theme, xml_declaration=True, encoding="UTF-8", standalone=True)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(infos[name], data)
    return dict(roles=dict(roles), typed_numbers=typed, theme=bool(theme_name))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path, nargs="?")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args(argv)
    if args.dst is None:
        args.dst = args.src.with_name(args.src.stem + "_排版.docx")
        if args.dst.exists():
            sys.exit(f"{args.dst} already exists; name the output file to replace it")
    if args.src.resolve() == args.dst.resolve():
        sys.exit("write to a new file; the original stays untouched")
    try:
        report = restyle(modern(args.src), args.dst)   # an old .doc is read through Word's .docx copy
    except (KeyError, zipfile.BadZipFile, etree.XMLSyntaxError) as exc:
        print(f"Can't read {args.src}: {exc}", file=sys.stderr)
        return 2
    print(f"{args.dst}: " + ", ".join(f"{k} {v}" for k, v in sorted(report["roles"].items())))
    if report["typed_numbers"]:
        print(f"{len(report['typed_numbers'])} headings keep typed numbers, e.g. {report['typed_numbers'][:3]}")
    if not report["theme"]:
        print("No theme part, so fonts fall back to the application defaults; add literal fonts if that matters")
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
