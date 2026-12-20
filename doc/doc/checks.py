"""分级检查：严重（阻断定稿）、重要（要确认）、一般（建议）。Word 和 Excel 的规则在 engine/，这里归级、译成中文，再加外发和版面的检查。
修复只在副本上做，只动排版；数字、条款、日期和名称从不自动改。"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import openpyxl

from . import DocError, library, money, privacy
from .engine import check_docx, check_xlsx, restyle_docx
from .engine.legacy import modern

GRADE = {"严重": "阻断定稿，必须处理", "重要": "需要人工确认", "一般": "排版等建议"}
PROFILE = {"general": "通用文档", "contract": "合同（条款、金额、当事人、签署页）", "notice": "通知和公文（版式）", "report": "方案书和手册（标题、目录、图）"}
# 规则 → (级别, 中文说明)；英文细节留在后面，便于定位
RULES = {
    "AMOUNT_MISMATCH": ("严重", "大写金额和数字不一致"), "CLAUSE_SEQUENCE": ("严重", "条款编号跳号或重复"), "PARTY_NAME": ("严重", "同一方有几种名称"), "IMAGE_TOO_WIDE": ("重要", "图片超出版心"),
    "LITERAL_FONT_IN_STYLE": ("一般", "样式里写死了字体"), "NOTICE_MARGIN": ("重要", "页边距不符合公文版式"), "NO_COVER_SECTION": ("一般", "封面没有单独分节"), "NO_HEADINGS": ("重要", "没有用标题样式，生成不了目录"),
    "NO_THEME_FONT": ("一般", "没有用主题字体"), "PAGE_FIELDS": ("重要", "没有页码"), "NO_EAST_ASIAN_FONT": ("一般", "没有指定中文字体"), "PAGE_POSITION": ("一般", "页码位置"), "WPS_COMPAT": ("一般", "WPS 里要看一下"),
    "AUTOSPACE_OFF": ("一般", "关掉了中西文间距"), "BLANK_PARAGRAPHS": ("一般", "用空行排版"), "DATE_STYLES": ("重要", "日期有几种写法"), "FORMAT_CLAUSE_NOTICE": ("重要", "免责或加重责任的条款没有醒目提示"),
    "HIDDEN_DATA": ("重要", "有页面上看不到的文字"), "LINE_SPACING": ("一般", "行距"), "MISSING_TERM": ("重要", "没有找到合同一般要有的内容"), "MISSING_WORKS_TERM": ("重要", "没有找到供货安装合同一般要有的内容"),
    "NOTICE_BODY_SIZE": ("一般", "正文字号"), "NO_BOUND_FIELDS": ("一般", "没有联动字段，同名内容要逐处改"), "NO_END_MARK": ("一般", "没有「以下无正文」"), "NO_SIGNATURE_BLOCK": ("重要", "没有签字盖章的位置"),
    "NO_SIGN_MARK": ("一般", "签署页没有标记"), "NO_TOC": ("重要", "没有目录"), "SPACE_RUNS": ("一般", "用空格对齐"), "UNCAPTIONED": ("一般", "图片没有图号"), "UNCHOSEN": ("严重", "有选项没选"), "UNFILLED": ("严重", "还有空没填"),
    "UNSTYLED": ("一般", "没有用样式"), "DIRECT_FONT": ("一般", "直接设置了字体"), "DIRECT_SIZE": ("一般", "直接设置了字号"), "DIRECT_PARAGRAPH_FORMAT": ("一般", "直接设置了段落格式"), "TYPED_NUMBERS": ("一般", "编号是手打的"),
    "APPROX_LOOKUP": ("重要", "查找用了近似匹配"), "BROKEN_NAME": ("严重", "命名区域已失效"), "BROKEN_REF": ("严重", "公式引用已失效"), "COLUMN_DRIFT": ("严重", "公式和同列其他行不一致"), "DOUBLE_COUNT": ("严重", "合计重复计算"),
    "ERROR_VALUE": ("严重", "单元格是错误值"), "LONG_DIGITS": ("严重", "长数字存成了数值，末尾会丢"), "MISSING_SHEET": ("严重", "公式引用的工作表不存在"), "NUMBER_AS_TEXT": ("严重", "数字存成了文本，不会参与计算"),
    "SERIAL_SEQUENCE": ("重要", "序号不连续"), "SUBTOTAL_IN_RANGE": ("严重", "合计把小计也加进去了"), "SUM_MISSES_ROWS": ("严重", "合计漏了行"), "TOTAL_MISMATCH": ("严重", "合计和明细不一致"), "TYPED_OVER_FORMULA": ("严重", "公式被手填的数覆盖"),
    "BETTER_FORMULA": ("一般", "公式可以更稳妥"), "HEADER_ALIGN": ("一般", "表头没有居中"), "NO_FILTER": ("一般", "没有筛选"), "NO_FREEZE": ("一般", "没有冻结表头"), "PRINT_FIT": ("一般", "打印没有按页宽缩放"), "PRINT_PAPER": ("一般", "纸张不是 A4"),
    "PRINT_TITLES": ("一般", "打印没有重复表头"), "CHECK_SKIPPED": ("重要", "有的内容没有检查"), "CJK_SPACING": ("一般", "中英文之间没有空格"), "COST_DATA": ("严重", "报价里有成本内容"), "DATE_AS_TEXT": ("一般", "日期存成了文本"),
    "DATE_FORMAT": ("一般", "日期格式不一致"), "ERROR_MASK": ("重要", "公式掩盖了错误"), "EXTERNAL_LINK": ("严重", "引用了别的工作簿"), "HARDCODED_NUMBER": ("重要", "公式里写死了数字"), "HIDDEN_INPUT": ("重要", "公式引用了隐藏内容"),
    "HIDDEN_SHEET": ("重要", "有隐藏的工作表"), "MERGE_IN_DATA": ("一般", "数据区有合并单元格"), "MIXED_FONTS": ("一般", "字体不统一"), "MIXED_NUMBER_FORMAT": ("一般", "数字格式不统一"), "MIXED_SIZES": ("一般", "字号不统一"),
    "NEWER_FUNCTION": ("重要", "用了旧版 Excel 或 WPS 没有的函数"), "NO_CACHED_VALUES": ("重要", "公式还没有结果，用 Excel 打开保存一次"), "RATE_MISMATCH": ("重要", "公式里有几种税率或折扣"), "SECTION_VALUE_IN_SUM": ("重要", "分项行有数字"),
    "SERIAL_BLANK": ("一般", "序号有空"), "SERIAL_TYPED": ("一般", "序号是手填的"), "STRAY_SPACE": ("一般", "多余空格"), "TYPED_TOTAL": ("重要", "合计是手填的数"),
}
CN = re.compile(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+[元圆](?:[零壹贰叁肆伍陆柒捌玖][角分]){0,2}整?")


def run(path: Path, profile: str = "general", outgoing: bool = False, inside: dict | None = None) -> list[tuple[str, str]]:
    """outgoing：要发给对方，查隐藏内容、元数据和内部信息。"""
    try:
        at = modern(path)
    except SystemExit as e:
        raise DocError(str(e)) from None
    kind = at.suffix.lower()
    out: list[tuple[str, str]] = []
    try:
        if kind in (".docx", ".dotx"):
            out += [_name(i["rule"], i["message"], i.get("basis")) for i in check_docx.check(at, profile)]
            out += _layout(at)
        elif kind in (".xlsx", ".xlsm"):
            out += [_name(i["rule"], f"{i['where']}：{i['message']}", None) for i in check_xlsx.audit(at).collapsed()]
            out += _sheet(at)
        elif kind != ".pdf":
            raise DocError(f"不会检查 {path.suffix or '没有扩展名的'} 文件")
        if outgoing or kind == ".pdf":
            out += privacy.scan(at, inside=inside)
    except DocError:
        raise
    except Exception as e:  # 坏文件、加密文件：引擎抛各种错
        raise DocError(f"{path.name} 读不了：{e}") from None
    order = list(GRADE)
    return sorted(dict.fromkeys(out), key=lambda x: order.index(x[0]))


def _name(rule: str, text: str, basis: str | None) -> tuple[str, str]:
    grade, name = RULES.get(rule, ("重要", rule))
    return grade, f"{name}（{text}）" + (f" 依据：{basis}" if basis else "")


def blocking(found: list[tuple[str, str]]) -> list[str]:
    return [t for g, t in found if g == "严重"]


def _sheet(path: Path) -> list[tuple[str, str]]:
    """大写金额和合计、行金额、打印页数。"""
    out = []
    wb = openpyxl.load_workbook(path, data_only=True)
    for ws in wb.worksheets:
        area = library.items_of(ws)
        numbers = set()
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, (int, float)) and not isinstance(c.value, bool):
                    numbers.add(money.cents(money.num(c.value)))
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and (m := CN.search(c.value)) and (v := check_docx.cn_amount(m[0])) is not None and money.cents(money.num(round(v, 2))) not in numbers:
                    out.append(("严重", f"{ws.title}!{c.coordinate} 的大写「{m[0]}」在表里找不到相同的数字"))
        if area:
            head, first, last, cols = area
            where = {name: i + 1 for i, name in cols.items()}
            if {"数量", "单价", "金额"} <= set(where):
                for r in range(first, last + 1):
                    n, p, a = (ws.cell(r, where[k]).value for k in ("数量", "单价", "金额"))
                    if all(isinstance(x, (int, float)) for x in (n, p, a)) and abs(money.cents(money.num(n) * money.num(p)) - money.cents(money.num(a))) > money.Decimal("0.01"):
                        out.append(("严重", f"{ws.title} 第 {r} 行：{n} × {p} ≠ {a}"))
        pages = len(ws.row_breaks.brk) + 1 if ws.row_breaks else 1
        if ws.max_row > 2000 or pages > 30:
            out.append(("一般", f"{ws.title} 有 {ws.max_row} 行，打印页数较多"))
        if ws.print_area and area and not any(int(re.findall(r"\d+", str(a).split(":")[-1])[-1]) >= area[2] for a in str(ws.print_area).split(",")):
            out.append(("重要", f"{ws.title} 的打印区域没有包含全部明细"))
    return out


def _layout(path: Path) -> list[tuple[str, str]]:
    """纸张大小和没接受的修订、批注。"""
    out = []
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    for w, h in {(int(a), int(b)) for a, b in re.findall(r'<w:pgSz [^>]*w:w="(\d+)"[^>]*w:h="(\d+)"', xml)}:
        if sorted((abs(w - 11906), abs(h - 16838)))[1] > 40 and sorted((abs(w - 16838), abs(h - 11906)))[1] > 40:
            out.append(("重要", f"纸张不是 A4（{w / 56.7:.0f} × {h / 56.7:.0f} 毫米）"))
    if re.search(r"<w:(ins|del|moveFrom|moveTo) ", xml):
        out.append(("严重", "有没接受的修订"))
    if "<w:commentReference" in xml:
        out.append(("重要", "有批注没处理"))
    return out


# ── 修复（只动排版，存副本） ─────────────────────────────

def fix(path: Path) -> tuple[bytes, str, list[str]]:
    """返回 (内容, 扩展名, 做了什么)。修完核对文字、数字和公式，变了就不给。"""
    try:
        at = modern(path)
    except SystemExit as e:
        raise DocError(str(e)) from None
    if at.suffix.lower() in (".docx", ".dotx"):
        return _fix_docx(at)
    if at.suffix.lower() == ".xlsx":
        return _fix_xlsx(at)
    raise DocError(f"不会修复 {path.suffix} 文件")


def _fix_docx(at: Path) -> tuple[bytes, str, list[str]]:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="doc-fix-") as tmp:
        out = Path(tmp) / "a.docx"
        restyle_docx.restyle(at, out)
        if library.plain(at) != library.plain(out):
            raise DocError("统一样式后文字变了，没有另存；请手工改排版")
        return out.read_bytes(), ".docx", ["统一了字体、字号、行距和标题样式，文字没有变"]


def _fix_xlsx(at: Path) -> tuple[bytes, str, list[str]]:
    from collections import Counter
    from copy import copy

    from . import books

    raw = at.read_bytes()
    books.lossless(raw, at.name)
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    before = {(ws.title, c.coordinate): c.value for ws in wb.worksheets for r in ws.iter_rows() for c in r if c.value is not None}
    done = []
    fonts = Counter(c.font.name for ws in wb.worksheets for r in ws.iter_rows() for c in r if c.value not in (None, ""))
    main = fonts.most_common(1)[0][0] if fonts else None
    if len(fonts) > 1:
        for ws in wb.worksheets:
            for r in ws.iter_rows():
                for c in r:
                    if c.value not in (None, "") and c.font.name != main:
                        f = copy(c.font)
                        f.name, f.scheme = main, None
                        c.font = f
        done.append(f"字体统一为 {main}")
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            continue
        area = library.items_of(ws)
        if area and not ws.freeze_panes:
            ws.freeze_panes = f"A{area[0] + 1}"
            done.append(f"{ws.title}：冻结表头")
        if area and not ws.print_title_rows:
            ws.print_title_rows = f"{area[0]}:{area[0]}"
            done.append(f"{ws.title}：每页打印表头")
        if not ws.sheet_properties.pageSetUpPr or not ws.sheet_properties.pageSetUpPr.fitToPage:
            ws.sheet_properties.pageSetUpPr = openpyxl.worksheet.properties.PageSetupProperties(fitToPage=True)
            ws.page_setup.fitToWidth, ws.page_setup.fitToHeight, ws.page_setup.paperSize = 1, 0, 9
            done.append(f"{ws.title}：按 A4 页宽打印")
    after = {(ws.title, c.coordinate): c.value for ws in wb.worksheets for r in ws.iter_rows() for c in r if c.value is not None}
    if before != after:
        raise DocError("修复后内容变了，没有另存")
    if not done:
        raise DocError("没有可以自动修复的排版问题")
    out = io.BytesIO()
    wb.calculation.fullCalcOnLoad = True
    wb.save(out)
    return out.getvalue(), ".xlsx", done + ["公式的结果要用 Excel 打开后重算"]


def recognise(path: Path) -> str:
    """按内容猜检查规则。"""
    name = path.stem
    if path.suffix.lower() not in (".docx", ".dotx", ".doc"):
        return "general"
    if re.search(r"合同|协议", name):
        return "contract"
    if re.search(r"通知|公告|函$", name):
        return "notice"
    if re.search(r"方案|手册", name):
        return "report"
    return "general"


