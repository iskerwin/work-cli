"""Read-only check of a Word file against the doc skill's conventions.

Usage: uv run check_docx.py FILE.docx [--profile general|contract|notice|report] [--json OUT.json]
Exit codes: 0 no errors, 1 errors found, 2 file can't be read.
"""
import argparse
import collections
import json
import re
import sys
import zipfile
from pathlib import Path

from .legacy import modern

TYPED_NUMBER = re.compile(r"^\s*(第[一二三四五六七八九十百]+条|[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|\d+(\.\d+)*(、|[.．](?!\d))|\d+(\.\d+)+\s+\D|（\d+）)")
NOTICE_MARGINS = dict(top=2098, bottom=1984, left=1588, right=1474)
# Layout properties that belong in a style. pStyle, sectPr and their children are structural.
SYMBOL_FONTS = {"Wingdings", "Wingdings 2", "Wingdings 3", "Webdings", "Symbol", "Marlett", "MT Extra"}  # glyph fonts for ☐ ☑ and the like
DIRECT_PPR = ("w:jc", "w:spacing", "w:ind", "w:numPr", "w:tabs", "w:pBdr", "w:keepNext", "w:pageBreakBefore")


def read_parts(path):
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith((".xml", ".rels"))}


def paragraphs(xml):
    return re.findall(r"<w:p(?: [^>]*)?>.*?</w:p>", xml, re.S)


def para_text(p):
    return "".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", p))


def notice_given(p):
    """Whether every clause in paragraph `p` that limits liability or bears heavily on the other side is in runs set
    bold or underlined: a bold heading elsewhere in the paragraph does not draw attention to the clause."""
    spans, at = [], 0
    for run in re.findall(r"<w:r[ >].*?</w:r>", p, re.S):
        text = "".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", run))
        props = (re.search(r"<w:rPr>.*?</w:rPr>", run, re.S) or [""])[0]
        marked = bool(re.search(r"<w:b(?: w:val=\"(?:1|true|on)\")?/>|<w:u w:val=\"(?!none)", props))
        spans.append((at, at + len(text), marked))
        at += len(text)
    whole = para_text(p)
    for rx in (LIMITING, HEAVY):
        for m in rx.finditer(whole):
            if not all(marked for s, e, marked in spans if s < m.end() and e > m.start()):
                return False
    return True


def field_codes(xml):
    return " ".join(re.findall(r"<w:instrText[^>]*>([^<]*)</w:instrText>", xml)) + " " + " ".join(re.findall(r'w:instr="([^"]*)"', xml))


def check(path, profile):
    items = []
    def add(level, rule, message, basis=None):
        items.append(dict(level=level, rule=rule, message=message, **({"basis": basis} if basis else {})))
    # Direct formatting and typed numbers break a template's one-step changes, so they are errors there;
    # in an ordinary document they are clean-up work.
    strict = "error" if profile in ("contract", "notice") else "review"
    parts = read_parts(path)
    doc = parts["word/document.xml"]
    styles = parts.get("word/styles.xml", "")
    stories = {n: x for n, x in parts.items() if re.match(r"word/(document|header\d*|footer\d*)\.xml$", n)}

    for name, xml in stories.items():
        for tag, label, rule in (("<w:rFonts", "fonts", "DIRECT_FONT"), ("<w:sz ", "sizes", "DIRECT_SIZE")):
            n = len(re.findall(rf"{tag}", re.sub(r"<w:sdtPr>.*?</w:sdtPr>", "", xml, flags=re.S)))
            if n:
                add(strict, rule, f"{name} sets {label} directly {n} times; move them into styles")

    hidden = []
    for name, xml in parts.items():
        if re.match(r"customXml/item\d+\.xml$", name) and "urn:contract-template" not in xml:
            if words := "".join(re.findall(r"[\u4e00-\u9fff]+", xml)):
                hidden.append(f"{name} holds text no page shows ({words[:40]})")
        elif name == "word/comments.xml" and (n := len(re.findall(r"<w:comment ", xml))):
            hidden.append(f"{n} comments")
        elif name == "docProps/core.xml":
            who = sorted(set(filter(None, re.findall(r"<(?:dc:creator|cp:lastModifiedBy)>([^<]*)<", xml))))
            hidden += [f"author names {who}"] if who else []
    if n := len(re.findall(r"<w:(?:ins|del) ", doc)):
        hidden.append(f"{n} tracked changes")
    if hidden:
        add("review", "HIDDEN_DATA", "Goes out with the file; clear it before sending outside: " + "; ".join(hidden))

    numbered_styles = set()
    for m in re.finditer(r'<w:style [^>]*w:styleId="([^"]+)"[^>]*>(.*?)</w:style>', styles, re.S):
        if "<w:numPr>" in m.group(2):
            numbered_styles.add(m.group(1))

    direct, unstyled, typed, spaced = collections.Counter(), 0, [], []
    blanks = len(re.findall(r"<w:p(?: [^>]*)?/>", doc))
    for p in paragraphs(doc):
        ppr = re.search(r"<w:pPr>(.*?)</w:pPr>", p, re.S)
        body = ppr.group(1) if ppr else ""
        body = re.sub(r"<w:sectPr.*?</w:sectPr>", "", body, flags=re.S)
        style = re.search(r'<w:pStyle w:val="([^"]+)"', body)
        for tag in DIRECT_PPR:
            if f"<{tag}" in body:
                direct[tag] += 1
        text = para_text(p)
        if not text.strip():
            if not re.search(r"<w:(sectPr|drawing|pict|tab|fldChar|br)\b", p) and not (style and style.group(1) in numbered_styles):
                blanks += 1
            continue
        if not style:
            unstyled += 1
        if TYPED_NUMBER.match(text) and "<w:numPr>" not in body:
            typed.append(text[:24])
        if re.search(r"[ 　]{2,}", text.strip("　 ")) and "　　" not in text[:2]:
            spaced.append(text[:24])
    if direct:
        add(strict, "DIRECT_PARAGRAPH_FORMAT", f"Paragraph formatting set directly instead of in styles: {dict(direct)}")
    if unstyled:
        add("review", "UNSTYLED", f"{unstyled} paragraphs have no named style")
    if blanks:
        add("review", "BLANK_PARAGRAPHS", f"{blanks} empty paragraphs may be used for spacing")
    if typed:
        add(strict, "TYPED_NUMBERS", f"{len(typed)} paragraphs have typed numbers, e.g. {typed[:3]}")
    if spaced:
        add("review", "SPACE_RUNS", f"Runs of spaces used for layout, e.g. {spaced[:3]}")

    literal = [f for f in re.findall(r'<w:rFonts[^>]*w:(?:eastAsia|ascii|hAnsi)="([^"]+)"', styles) if f not in SYMBOL_FONTS]
    if profile == "general" and "w:eastAsiaTheme" not in styles and 'w:eastAsia="' not in styles:
        add("info", "NO_EAST_ASIAN_FONT", "Styles set no East Asian font")
    pppr = re.search(r"<w:pPrDefault>.*?</w:pPrDefault>", styles, re.S)
    if pppr and ('<w:autoSpaceDE w:val="0"' in pppr.group(0) or '<w:autoSpaceDN w:val="0"' in pppr.group(0)):
        add("review", "AUTOSPACE_OFF", "Automatic CJK-Latin spacing is off")

    footers = " ".join(x for n, x in parts.items() if re.match(r"word/footer\d*\.xml$", n))
    fields = field_codes(footers)
    if profile == "contract":
        sections = doc.count("<w:sectPr")
        if sections < 2:
            add("error", "NO_COVER_SECTION", "The cover should be its own section")
        if literal:
            add("error", "LITERAL_FONT_IN_STYLE", f"Styles name fonts directly, so a theme change won't reach them: {sorted(set(literal))}")
        if "w:eastAsiaTheme" not in styles:
            add("error", "NO_THEME_FONT", "Styles don't reference theme fonts")
        if "<w:dataBinding" not in doc:
            add("review", "NO_BOUND_FIELDS", "No bound content controls, so names and numbers are entered more than once")
        if "PAGE" not in fields or "SECTIONPAGES" not in fields:
            add("error", "PAGE_FIELDS", "Footer needs PAGE and SECTIONPAGES fields")
        if not re.search(r'w:lineRule="exact"', styles):
            add("review", "LINE_SPACING", "Exact line spacing keeps layout stable when fonts change")
        text = "".join(para_text(p) for p in paragraphs(doc))
        if "以下无正文" not in text:
            add("review", "NO_END_MARK", "Missing （以下无正文）")
        if "签署页" not in text:
            add("review", "NO_SIGN_MARK", "Missing the 签署页 marker")
        marks = re.findall(r"【[^】]{0,40}】", text)
        choices = [m for m in marks if re.search(r"[／/|]", m)]
        blanks = [m for m in marks if m not in choices]
        if blanks:
            add("review", "UNFILLED", f"{len(blanks)} placeholders are unfilled, e.g. {sorted(set(blanks))[:5]}")
        if choices:
            add("review", "UNCHOSEN", f"{len(choices)} options still list every choice; keep one, e.g. {sorted(set(choices))[:3]}")
    if profile == "notice":
        last = re.findall(r"<w:pgMar [^>]*/>", doc)
        if last:
            for side, want in NOTICE_MARGINS.items():
                m = re.search(rf'w:{side}="(-?\d+)"', last[-1])
                if m and abs(int(m.group(1)) - want) > 20:
                    add("error", "NOTICE_MARGIN", f"{side} margin is {int(m.group(1)) / 56.7:.1f} mm; GB/T 9704 uses {want / 56.7:.0f} mm")
        size = re.search(r'<w:rPrDefault>.*?<w:sz w:val="(\d+)"', styles, re.S)
        if size and size.group(1) != "32":
            add("review", "NOTICE_BODY_SIZE", f"Default size is {int(size.group(1)) / 2:g} pt; body should be 三号 (16 pt)")
        if "PAGE" not in fields:
            add("error", "PAGE_FIELDS", "Footer needs a PAGE field")
        if "<w:evenAndOddHeaders" not in parts.get("word/settings.xml", ""):
            add("info", "PAGE_POSITION", "GB/T 9704 places page numbers right on odd pages and left on even pages")
    if profile == "report":
        check_report(doc, styles, add)
    check_content(paragraphs(doc), profile, add)
    check_wps(parts, add)
    return items


# ---------- content checks: amounts, clause numbers, party names, dates ----------

CN_DIGIT = dict(zip("零壹贰叁肆伍陆柒捌玖", range(10)))
CN_UNIT = {"拾": 10, "佰": 100, "仟": 1000}
CN_AMOUNT = re.compile(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+[元圆](?:[零壹贰叁肆伍陆柒捌玖][角分]){0,2}整?")
NUM_AMOUNT = re.compile(r"[¥￥]\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*(万?)元")
DATE_KINDS = {"2026年1月5日": r"\d{4}年\d{1,2}月\d{1,2}日", "2026-01-05": r"\d{4}-\d{1,2}-\d{1,2}",
              "2026/1/5": r"\d{4}/\d{1,2}/\d{1,2}", "2026.01.05": r"\d{4}\.\d{1,2}\.\d{1,2}(?!\d)"}
# 甲方：, 甲方（盖章）：, 发包方(甲方):, 甲方名称：; not 甲方开户银行： or 甲方收货地址：
PARTY = re.compile(r"([甲乙丙丁])方[）)]?(?:[（(][^）)]{0,8}[）)])?(?:名称|单位名称|全称)?\s*[：:]\s*([^\s，,。；;、：:【]{2,40}?"
                   r"(?:有限公司|股份公司|公司|集团|研究院|设计院|医院|大学|学院|学校|中心|事务所|委员会|管理局|局|厂|所|站|银行))")


# 民法典第四百七十条: what a contract generally contains. Each term, and words that show the contract covers it.
ESSENTIAL_TERMS = {
    "parties' names and addresses (当事人的姓名或者名称和住所)": r"住所|地址",
    "subject matter (标的)": r"标的|工程内容|工程范围|服务内容|采购内容|项目内容|供货内容|产品名称|货物名称|承包范围",
    "quantity (数量)": r"数量|工程量|清单",
    "quality (质量)": r"质量|技术标准|验收标准|技术要求|国家标准|行业标准",
    "price or remuneration (价款或者报酬)": r"价款|合同价|总价|报酬|合同金额|费用",
    "time, place and manner of performance (履行期限、地点和方式)": r"期限|工期|交货|交付|履行地点|安装地点|施工地点|方式",
    "liability for breach (违约责任)": r"违约",
    "dispute resolution (解决争议的方法)": r"争议|仲裁|诉讼|管辖",
}
# Terms a supply-and-install or works contract needs on top (合同示范文本, 施工 and 采购 types)
WORKS = re.compile(r"施工|安装|调试|工程")
WORKS_TERMS = {"acceptance (验收)": r"验收", "warranty period (质保期／保修期)": r"质保|保修|质量保证期",
               "payment schedule (付款方式和节点)": r"付款|支付"}
# 民法典第四百九十六条: a standard term that excludes or limits one side's liability, or otherwise bears heavily on
# the other side, must be brought to its attention (bold, underline or a note), or the other side may claim it is not
# part of the contract. Force majeure excuses by law (第五百九十条), so a clause about it is not one of these.
LIMITING = re.compile(r"免除|免责|不承担(?:任何)?(?:责任|赔偿)|概不负责|最终解释权|单方(?:变更|解除)")
# ... and the terms that bear heavily on the other side: giving up a right, a cap on what can be claimed, a contract
# that renews itself
HEAVY = re.compile(r"放弃.{0,8}权|不得(?:主张|追究|要求|提出)|赔偿(?:总额|上限|限额)|最高(?:不超过|赔偿)|累计不超过|自动(?:续约|续期|续签|延续)")


def cn_amount(text):
    """壹万贰仟叁佰元伍角 -> 12300.5; the 大写 form used on contracts and invoices."""
    total = section = number = 0
    yuan, frac = None, 0.0
    for ch in text:
        if ch in CN_DIGIT:
            number = CN_DIGIT[ch]
        elif ch in CN_UNIT:
            section += (number or 1) * CN_UNIT[ch]; number = 0
        elif ch == "万":
            total += (section + number) * 10_000; section = number = 0
        elif ch == "亿":
            total = (total + section + number) * 100_000_000; section = number = 0
        elif ch in "元圆":
            yuan = total + section + number; number = 0
        elif ch == "角":
            frac += number / 10; number = 0
        elif ch == "分":
            frac += number / 100; number = 0
    return (yuan or 0) + frac


def cn_number(text):
    """十二 -> 12, 二十 -> 20, 一百零五 -> 105: the numbers in 第十二条."""
    small = dict(zip("零一二三四五六七八九", range(10)))
    total = number = 0
    for ch in text:
        if ch in small:
            number = small[ch]
        elif ch == "十":
            total += (number or 1) * 10; number = 0
        elif ch == "百":
            total += (number or 1) * 100; number = 0
    return total + number


def check_content(paras, profile, add):
    texts = [para_text(p) for p in paras]
    # 大写 amounts against the figures next to them
    wrong = []
    for t in texts:
        for m in CN_AMOUNT.finditer(t):
            words = cn_amount(m.group(0))
            near = []
            for n in NUM_AMOUNT.finditer(t):
                v = float((n.group(1) or n.group(2)).replace(",", "")) * (10_000 if n.group(3) else 1)
                near.append((min(abs(n.start() - m.end()), abs(m.start() - n.end())), v))
            if near:
                dist, v = min(near)
                if dist <= 40 and abs(v - words) > 0.005:
                    wrong.append(f"{m.group(0)} = {words:,.2f} but the figure says {v:,.2f}")
    if wrong:
        add("error", "AMOUNT_MISMATCH", f"大写 amount and figure disagree: {wrong[:3]}")
    # one date style
    kinds = {k for t in texts for k, rx in DATE_KINDS.items() if re.search(rx, t)}
    if len(kinds) > 1:
        add("review", "DATE_STYLES", f"Dates are written {len(kinds)} ways ({', '.join(sorted(kinds))}); use one")
    if profile != "contract":
        return
    whole = "".join(texts)
    law = "民法典第四百七十条"
    missing = [label for label, rx in ESSENTIAL_TERMS.items() if not re.search(rx, whole)]
    if missing:
        add("review", "MISSING_TERM", f"No wording found for {len(missing)} term(s) a contract generally contains: "
            + "; ".join(missing), law)
    if WORKS.search(whole):
        lacking = [label for label, rx in WORKS_TERMS.items() if not re.search(rx, whole)]
        if lacking:
            add("review", "MISSING_WORKS_TERM", "A supply, installation or works contract usually states: " + "; ".join(lacking),
                "合同示范文本（施工、采购类）")
    plain = [para_text(p)[:30] for p in paras if "不可抗力" not in para_text(p) and not notice_given(p)]
    if plain:
        add("review", "FORMAT_CLAUSE_NOTICE", f"{len(plain)} clause(s) exclude or limit liability, or bear heavily on the "
            f"other side, without bold or underline to bring them to its attention, e.g. {plain[:2]}", "民法典第四百九十六条")
    if not re.search(r"盖章|签章|签字|签名", whole):
        add("review", "NO_SIGNATURE_BLOCK", "No place for the parties to sign or seal")
    # typed 第N条 run 1, 2, 3 ...
    nums = [cn_number(m.group(1)) for t in texts if (m := re.match(r"\s*第([一二三四五六七八九十百零]+)条", t))]
    breaks = [f"{a} → {b}" for a, b in zip(nums, nums[1:]) if b != a + 1]
    if nums and (nums[0] != 1 or breaks):
        add("error", "CLAUSE_SEQUENCE", f"第N条 numbers skip or repeat: starts at {nums[0]}, {breaks[:5]}")
    # each party keeps one name
    names = collections.defaultdict(set)
    for t in texts:
        for m in PARTY.finditer(t):
            names[m.group(1)].add(m.group(2))
    for party, found in sorted(names.items()):
        if len(found) > 1:
            add("error", "PARTY_NAME", f"{party}方 is named {len(found)} ways: {sorted(found)}")


def check_wps(parts, add):
    """Features Word handles and WPS may not: they still open, but behave differently."""
    doc, styles = parts["word/document.xml"], parts.get("word/styles.xml", "")
    found = []
    if "<w:dataBinding" in doc:
        found.append("bound content controls (WPS shows the text but doesn't update the copies)")
    if "<w14:checkbox" in doc:
        found.append("check-box content controls (WPS shows them as plain text)")
    if "w:eastAsiaTheme" in styles or "w:asciiTheme" in styles:
        found.append("theme fonts (a font change made through the theme may not reach WPS)")
    if found:
        add("info", "WPS_COMPAT", "Check in WPS before sending: " + "; ".join(found))


def check_report(doc, styles, add):
    """方案书, 实施方案 and 操作手册: real headings, a TOC, captioned pictures that fit the page."""
    heading_ids = {m.group(1) for m in re.finditer(r'<w:style [^>]*w:styleId="([^"]+)"[^>]*>(.*?)</w:style>', styles, re.S)
                   if re.search(r'<w:outlineLvl w:val="[0-8]"', m.group(2)) or re.search(r'<w:name w:val="(heading|标题) ?\d', m.group(2), re.I)}
    paras = paragraphs(doc)
    headings = [p for p in paras if (m := re.search(r'<w:pStyle w:val="([^"]+)"', p)) and m.group(1) in heading_ids or '<w:outlineLvl w:val="' in p]
    if not headings:
        add("error", "NO_HEADINGS", "No paragraph uses a heading style, so there is no outline or TOC; run restyle_docx.py")
    elif len(headings) >= 5 and "TOC \\" not in field_codes(doc) and " TOC " not in field_codes(doc):
        add("review", "NO_TOC", f"{len(headings)} headings but no table-of-contents field")
    pics, uncaptioned = 0, 0
    for i, p in enumerate(paras):
        if "<w:drawing" not in p and "<w:pict" not in p:
            continue
        pics += 1
        near = [para_text(x).strip() for x in paras[max(0, i - 1):i + 2]]
        if not any(re.match(r"[图表]\s*\d", t) for t in near):
            uncaptioned += 1
    if uncaptioned and pics >= 3:
        add("review", "UNCAPTIONED", f"{uncaptioned} of {pics} pictures have no 图 N caption next to them")
    sect = re.findall(r"<w:sectPr.*?</w:sectPr>", doc, re.S)
    if sect:
        width = re.search(r'<w:pgSz [^>]*w:w="(\d+)"', sect[-1])
        left, right = (re.search(rf'<w:pgMar [^>]*w:{side}="(\d+)"', sect[-1]) for side in ("left", "right"))
        if width and left and right:
            text_emu = (int(width.group(1)) - int(left.group(1)) - int(right.group(1))) * 635  # twips → EMU
            wide = [int(cx) for cx in re.findall(r'<wp:extent cx="(\d+)"', doc) if int(cx) > text_emu * 1.01]
            if wide:
                add("error", "IMAGE_TOO_WIDE", f"{len(wide)} pictures are wider than the text area ({text_emu / 360000:.1f} cm); widest {max(wide) / 360000:.1f} cm")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("docx", type=Path)
    ap.add_argument("--profile", choices=["general", "contract", "notice", "report"], default="general")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args(argv)
    try:
        items = check(modern(args.docx), args.profile)   # an old .doc is checked as Word's .docx copy
    except Exception as exc:  # not a zip, or no main document part
        print(f"Can't read {args.docx}: {str(exc).rstrip('.')}.", file=sys.stderr)
        return 2
    counts = collections.Counter(i["level"] for i in items)
    print(f"{args.docx.name} [{args.profile}]: {counts['error']} error, {counts['review']} review, {counts['info']} info")
    for i in items:
        print(f"[{i['level']}] {i['rule']}: {i['message']}" + (f" （依据：{i['basis']}）" if i.get("basis") else ""))
    if args.profile == "contract":
        print("Layout rules (fonts, sections, fields) follow the doc skill's contract template, a company convention; "
              "rules marked 依据 rest on the law or model contracts.")
    if args.json:
        args.json.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if counts["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
