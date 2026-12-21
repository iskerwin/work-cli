"""模板：15 种通用模板在包里，客户、项目、公司自己的在本机私有库（DOC_HOME/templates），按 客户 > 项目 > 公司 > 通用 选。
私有模板从一份填好的代表文件做出来：单位、编号、日期、金额等换成【变量】，明细清空；每次更新是新版本，可以比较和回退。"""
from __future__ import annotations

import copy
import difflib
import io
import json
import re
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path

import openpyxl
from lxml import etree

from . import DocError, books, config, importer
from .engine import fill_docx
from .engine.restyle_docx import A
from .journal import Plan

DATA = Path(__file__).with_name("data")
SCOPE = {"客户": "只给这个客户用，最优先", "项目": "只给这个项目用", "公司": "这家公司都用", "通用": "自带的通用模板"}
STYLE = {"商务简约": "微软雅黑，浅灰表头，适合报价和清单", "正式规范": "黑体标题、宋体正文，适合合同和通知", "技术方案": "蓝色标题，适合方案书"}
FONTS = {"商务简约": ("微软雅黑", "微软雅黑", "000000"), "正式规范": ("黑体", "宋体", "000000"), "技术方案": ("微软雅黑", "宋体", "1F4E79")}
W = fill_docx.W
NS = fill_docx.NS
q = fill_docx.q


@dataclass(frozen=True)
class Template:
    name: str
    basis: str
    group: str = ""
    aliases: tuple[str, ...] = ()
    example: str = ""
    docs: tuple[str, ...] = ()
    word: str = ""
    qualifier: str = ""
    builtin: str = ""
    made_by: str = ""
    check: str = ""
    fill: tuple[str, ...] = ()
    signed: bool = False

    @property
    def path(self) -> Path | None:
        return DATA / self.builtin if self.builtin else None

    @property
    def sample(self) -> Path | None:
        return DATA / self.example if self.example else None


def load() -> list[Template]:
    data = tomllib.loads((DATA / "templates/templates.toml").read_text(encoding="utf-8"))
    return [Template(**{k: tuple(v) if isinstance(v, list) else v for k, v in t.items()}) for t in data["template"]]


def get(name: str) -> Template:
    every = load()
    got = [t for t in every if name in (t.name, *t.aliases)] or [t for t in every if name and name in t.name]
    if len(got) != 1:
        raise DocError(f"{'没有' if not got else '不止一个'}模板叫「{name}」：{'、'.join(t.name for t in (got or every))}")
    return got[0]


# ── 私有模板 ─────────────────────────────

def _home(scope: str, owner: str, name: str) -> Path:
    if scope not in SCOPE or scope == "通用":
        raise DocError("私有模板的范围是 客户、项目 或 公司")
    if not owner or owner in (".", "..") or "/" in owner:
        raise DocError(f"要写是哪个{scope}的模板：--owner <名称>")
    return config.home() / "templates" / scope / owner / name


def meta(scope: str, owner: str, name: str) -> dict:
    f = _home(scope, owner, name) / "模板.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {"当前": 0, "版本": []}


def private() -> list[dict]:
    out = []
    for f in sorted((config.home() / "templates").glob("*/*/*/模板.json")):
        m = json.loads(f.read_text(encoding="utf-8"))
        if not m["当前"]:
            continue
        scope, owner, name = f.parts[-4:-1]
        out.append({"模板": name, "范围": scope, "属于": owner, "当前": m["当前"], "版本数": len(m["版本"]), "文件": str(f.parent / m["版本"][m["当前"] - 1]["文件"])})
    return out


def file_of(scope: str, owner: str, name: str, n: int = 0) -> Path:
    m = meta(scope, owner, name)
    n = n or m["当前"]
    if not 1 <= n <= len(m["版本"]):
        raise DocError(f"「{owner}」的 {name} 没有{f'第 {n} 版' if m['版本'] else '私有模板'}")
    return _home(scope, owner, name) / m["版本"][n - 1]["文件"]


def choose(t: Template, customer: str = "", project: str = "", company: str = "", pick: str = "") -> tuple[Path, str]:
    """(文件, 来自哪一级)。pick：手选，写 通用、公司、项目、客户。"""
    if pick and pick not in SCOPE:
        raise DocError(f"手选写 {'、'.join(SCOPE)}")
    for scope, owner in (("客户", customer), ("项目", project), ("公司", company)):
        if owner and pick in ("", scope) and meta(scope, owner, t.name)["当前"]:
            return file_of(scope, owner, t.name), f"{scope} {owner}"
    if t.path and pick in ("", "通用"):
        return t.path, "通用"
    raise DocError(f"「{t.name}」没有{pick or '可用的'}模板" + (f"：由 {t.made_by} 生成" if t.made_by else f"；先存一份：doc template add <文件> --as {t.name} --scope 公司 --owner <公司>"))


def add(source: Path, name: str, scope: str, owner: str, note: str = "", keep: bool = False) -> tuple[Plan, list[str]]:
    """从代表文件存一版；keep 是原样保存，不抽变量。"""
    t = get(name)
    if source.suffix.lower() not in (".docx", ".dotx", ".xlsx"):
        raise DocError("模板要用 docx、dotx 或 xlsx；旧格式先用 doc convert 转换")
    raw = source.read_bytes()
    data, found = (raw, variables(raw, source.suffix)) if keep else anonymize(raw, source.suffix)
    home, m = _home(scope, owner, t.name), meta(scope, owner, t.name)
    n = len(m["版本"]) + 1
    name = f"v{n}{'.docx' if source.suffix.lower() != '.xlsx' else '.xlsx'}"
    m["版本"].append({"文件": name, "日期": config.today().isoformat(), "说明": note, "变量": found})
    m["当前"] = n
    plan = Plan(f"存{scope}模板 {owner} {t.name} 第 {n} 版", owner)
    plan.folder(home)
    plan.write(home / name, data)
    plan.write(home / "模板.json", json.dumps(m, ensure_ascii=False, indent=1), "设为当前版本")
    return plan, found


def rollback(name: str, scope: str, owner: str, n: int) -> Plan:
    file_of(scope, owner, name, n)
    m = meta(scope, owner, name)
    m["当前"] = n
    plan = Plan(f"{owner} 的 {name} 改用第 {n} 版", owner)
    plan.write(_home(scope, owner, name) / "模板.json", json.dumps(m, ensure_ascii=False, indent=1), f"当前 → 第 {n} 版")
    return plan


def plain(path: Path) -> list[str]:
    """文件的文字，一段或一行单元格一条，比较和预览用。"""
    if path.suffix.lower() == ".xlsx":
        wb = openpyxl.load_workbook(path)
        return [f"[{ws.title}] " + " | ".join(str(c.value) for c in r if c.value not in (None, "")) for ws in wb.worksheets for r in ws.iter_rows() if any(c.value not in (None, "") for c in r)]
    out = []
    for p in _story(path.read_bytes())[1]["word/document.xml"].iter(q("p")):
        if line := fill_docx.text(p).strip():
            out.append(line)
    return out


def diff(a: Path, b: Path) -> list[str]:
    return [x for x in difflib.unified_diff(plain(a), plain(b), a.name, b.name, lineterm="", n=0) if not x.startswith("@@")]


# ── 代表文件 → 模板 ─────────────────────────────

LABELS = ("甲方", "乙方", "丙方", "合同名称", "合同编号", "项目名称", "工程名称", "项目地点", "工程地点", "建设单位", "施工单位", "监理单位", "客户", "报价单位", "项目", "编制单位", "编制人", "联系人", "联系人及电话",
          "联系电话", "电话", "手机", "地址", "住所", "统一社会信用代码", "税号", "开户银行", "开户行", "账号", "银行账号", "法定代表人", "项目负责人", "项目经理", "签订日期", "签订地点", "报价日期", "编制日期", "开工日期",
          "竣工日期", "日期", "有效期", "合同总价", "合同金额")
LABEL = re.compile(rf"(?<![一-鿿])({'|'.join(sorted(LABELS, key=len, reverse=True))})(?:（[^）]{{0,8}}）|\([^)]{{0,8}}\))?\s*[：:]\s*([^\s：:，,；;。【】][^：:，,；;。【】\n]*)")
PATTERNS = [("统一社会信用代码", re.compile(r"(?<![0-9A-Z])[0-9A-HJ-NPQRTUWXY]{2}\d{6}[0-9A-HJ-NPQRTUWXY]{10}(?![0-9A-Z])")), ("电话", re.compile(r"(?<!\d)(?:1[3-9]\d{9}|0\d{2,3}-\d{7,8})(?!\d)")),
            ("邮箱", re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")), ("账号", re.compile(r"(?<![\d.,])\d{4}(?:\s?\d{4}){2,4}\s?\d{0,3}(?![\d.,])")),
            ("大写金额", re.compile(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{2,}[元圆](?:[零壹贰叁肆伍陆柒捌玖][角分]){0,2}整?")), ("金额", re.compile(r"(?<=[¥￥])\s*[\d,]+(?:\.\d+)?")),
            ("日期", re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}-\d{1,2}-\d{1,2}"))]
COMPANY = re.compile(r"[一-鿿（）()]{2,30}?(?:有限公司|股份公司|集团公司)")
LAW = re.compile(r"中华人民共和国|GB|DB|标准|规范")


class Masker:
    """同一个值处处换成同一个变量；同名变量的不同值加序号。"""

    def __init__(self):
        self.values: dict[str, str] = {}
        self.count: dict[str, int] = {}

    def name(self, label: str, value: str) -> str:
        value = value.strip()
        if value not in self.values:
            n = self.count[label] = self.count.get(label, 0) + 1
            self.values[value] = label if n == 1 else f"{label}{n}"
        return f"【{self.values[value]}】"

    def learn(self, text: str) -> None:
        for m in LABEL.finditer(text):
            value = m[2].strip()
            if len(value) > 1 and not set(value) <= set("_＿ 　/年月日"):
                self.name({"甲方": "甲方名称", "乙方": "乙方名称", "丙方": "丙方名称"}.get(m[1], m[1]), value)
        for m in COMPANY.finditer(text):
            if not LAW.search(m[0]) and not any(m[0] in v or v in m[0] for v in self.values if COMPANY.search(v)):
                self.name("单位", re.sub(r"^(?:甲方|乙方|由|与|和|向|为|致|是)+", "", m[0]))

    def apply(self, text: str) -> str:
        for value in sorted(self.values, key=len, reverse=True):
            if len(value) > 1:
                text = re.sub(re.escape(value) if not value.isascii() else rf"(?<![\w.]){re.escape(value)}(?![\w.])", f"【{self.values[value]}】", text)
        for label, rx in PATTERNS:
            text = "".join(p if p.startswith("【") else rx.sub(lambda m: self.name(label, m[0]), p) for p in re.split(r"(【[^】]*】)", text))
        return text


def anonymize(raw: bytes, suffix: str) -> tuple[bytes, list[str]]:
    return _mask_xlsx(raw) if suffix.lower() == ".xlsx" else _mask_docx(raw)


def _story(raw: bytes) -> tuple[dict[str, bytes], dict]:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        return parts, {n: etree.fromstring(b) for n, b in parts.items() if re.fullmatch(r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml", n)}
    except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError) as e:
        raise DocError(f"文件读不了：{e}") from None


def _mask_docx(raw: bytes) -> tuple[bytes, list[str]]:
    parts, xml = _story(raw)
    if any(True for root in xml.values() for _ in root.iter(q("ins"), q("del"))):
        raise DocError("文件里有没接受的修订，先在 Word 里接受或拒绝再存成模板")
    if any(re.search(r"media/|embeddings/", n) for n in parts):
        raise DocError("文件里有图片或嵌入对象，可能带公司标志、印章或签名；先删掉再存成模板（或 --keep 原样保存）")
    mask = Masker()
    body = xml["word/document.xml"]
    for table in body.iter(q("tbl")):
        _clear_items(table)
    for root in xml.values():
        for p in root.iter(q("p")):
            mask.learn(fill_docx.text(p))
        for tr in root.iter(q("tr")):  # 标签在左、值在右的表单
            for a, b in zip(fill_docx.cells(tr), fill_docx.cells(tr)[1:]):
                label, value = fill_docx.text(a).strip().rstrip("：:"), fill_docx.text(b).strip()
                if label in LABELS and len(value) > 1 and value not in LABELS:
                    mask.name({"甲方": "甲方名称", "乙方": "乙方名称"}.get(label, label), value)
    for root in xml.values():
        for p in root.iter(q("p")):
            old = fill_docx.text(p)
            new = mask.apply(old)
            if new != old:
                _replace(p, old, new)
    parts |= {n: etree.tostring(r, xml_declaration=True, encoding="UTF-8", standalone=True) for n, r in xml.items()}
    out = clean_package(parts)
    return out, variables(out, ".docx")


def _replace(p, old: str, new: str) -> None:
    """只改变了的那一段文字，别处的格式不动。"""
    ts = [t for t in p.iter(q("t")) if t.text]
    spans, at = [], 0
    for t in ts:
        spans.append([at, at + len(t.text), t])
        at += len(t.text)
    for a, b, c, d in _edits(old, new):
        hit = [s for s in spans if s[0] < b and s[1] > a]
        if not hit:
            continue
        first, last = hit[0], hit[-1]
        tail = last[2].text[b - last[0]:] if last is not first else ""
        head = first[2].text
        first[2].text = head[:a - first[0]] + new[c:d] + (head[b - first[0]:] if last is first else "")
        for s in hit[1:-1]:
            s[2].text = ""
        if last is not first:
            last[2].text = tail
        for s in hit:
            s[2].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _edits(old: str, new: str) -> list[tuple]:
    """按【变量】切开对齐，得到从后往前的替换；每个变量整个落在一段文字里。"""
    pieces = re.split(r"(【[^】]*】)", new)
    out, at, pos = [], 0, 0
    for i, piece in enumerate(pieces):
        if not (i % 2):
            at += len(piece)
            pos += len(piece)
            continue
        if old.startswith(piece, at):  # 原来就有的空
            at, pos = at + len(piece), pos + len(piece)
            continue
        follow = pieces[i + 1]
        j = i + 1
        if follow:
            end = old.find(follow, at)
        elif j + 1 < len(pieces):
            end = at + max(1, (len(old) - at) // 2)
        else:
            end = len(old)
        out.append((at, end, pos, pos + len(piece)))
        at, pos = end, pos + len(piece)
    return out[::-1]


def _clear_items(table) -> None:
    """明细表只留表头和一行空行；合计等后面的行留着。"""
    rows = table.findall("w:tr", NS)
    for i, tr in enumerate(rows):
        head = fill_docx.cells(tr)
        if not importer.columns([fill_docx.text(c) for c in head]):
            continue
        items = []
        for r in rows[i + 1:]:
            if len(fill_docx.cells(r)) != len(head) or importer.STOP.match(fill_docx.text(r)):
                break
            items.append(r)
        for r in items[1:]:
            table.remove(r)
        for c in fill_docx.cells(items[0]) if items else []:
            fill_docx.set_text(c, "")
        if tr.find("w:trPr/w:tblHeader", NS) is None:
            pr = tr.find("w:trPr", NS)
            if pr is None:
                pr = etree.Element(q("trPr"))
                ex = tr.find("w:tblPrEx", NS)
                tr.insert(0 if ex is None else 1, pr)
            etree.SubElement(pr, q("tblHeader"))
        return


def clean_package(parts: dict[str, bytes], title: str = "") -> bytes:
    """写回 Office 文件：去掉作者、批注、审阅人、自定义属性和缩略图。"""
    drop = [n for n in parts if re.search(r"^docProps/(custom\.xml|thumbnail)|word/(comments\w*|people|commentsIds)\.xml", n)]
    for n in drop:
        parts.pop(n)
    gone = {n.rsplit("/", 1)[-1] for n in drop}
    for n, b in list(parts.items()):
        if n == "docProps/core.xml":
            root = etree.fromstring(b)
            for el in list(root):
                if etree.QName(el).localname in ("creator", "lastModifiedBy", "description", "keywords", "subject", "category", "contentStatus"):
                    root.remove(el)
                elif etree.QName(el).localname == "title" and title:
                    el.text = title
            parts[n] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        elif n == "docProps/app.xml":
            root = etree.fromstring(b)
            for el in list(root):
                if etree.QName(el).localname in ("Company", "Manager", "HyperlinkBase"):
                    root.remove(el)
            parts[n] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        elif gone and (n.endswith(".rels") or n == "[Content_Types].xml"):
            root = etree.fromstring(b)
            for el in list(root):
                if (el.get("Target") or el.get("PartName") or "").rsplit("/", 1)[-1] in gone:
                    root.remove(el)
            parts[n] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        elif gone and re.fullmatch(r"word/(document|header\d*|footer\d*)\.xml", n):
            root = etree.fromstring(b)
            for el in list(root.iter(q("commentRangeStart"), q("commentRangeEnd"), q("commentReference"))):
                el.getparent().remove(el)
            parts[n] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        if n == "[Content_Types].xml":
            parts[n] = parts[n].replace(b"wordprocessingml.template.main+xml", b"wordprocessingml.document.main+xml")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in parts.items():
            z.writestr(n, b)
    return out.getvalue()


def _mask_xlsx(raw: bytes) -> tuple[bytes, list[str]]:
    books.lossless(raw, "这份表格")
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    mask = Masker()
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            raise DocError(f"有隐藏的工作表「{ws.title}」，先删掉再存成模板")
        area = items_of(ws)
        if area:
            head, first, last, cols = area
            for r in range(first, last + 1):
                for c, name in cols.items():
                    cell = ws.cell(r, c + 1)
                    if name != "序号" and not (isinstance(cell.value, str) and cell.value.startswith("=")) and type(cell).__name__ != "MergedCell":
                        cell.value = None
        for row in ws.iter_rows():
            for c in row:
                c.comment = None
                if isinstance(c.value, str) and not c.value.startswith("="):
                    mask.learn(c.value)
                    nxt = next((x for x in row[c.column:] if x.value not in (None, "")), None)
                    label = c.value.strip().rstrip("：:")
                    if label in LABELS and nxt is not None and not str(nxt.value).startswith("="):
                        mask.name(label, str(nxt.value))
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and not c.value.startswith("="):
                    c.value = mask.apply(c.value)
                elif c.value is not None and str(c.value) in mask.values:
                    c.value = f"【{mask.values[str(c.value)]}】"
    for k in ("creator", "lastModifiedBy", "description", "keywords", "subject", "category"):
        setattr(wb.properties, k, None)
    wb.properties.creator = ""
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue(), variables(out.getvalue(), ".xlsx")


def items_of(ws) -> tuple[int, int, int, dict[int, str]] | None:
    """(表头行, 第一行明细, 最后一行明细, {列下标: 字段})。"""
    grid = [[c.value for c in r] for r in ws.iter_rows(max_row=min(ws.max_row, 400))]
    for i, row in enumerate(grid[:30]):
        if cols := importer.columns(row):
            last = i + 1
            for j in range(i + 1, len(grid)):
                texts = [str(v) for v in grid[j] if v not in (None, "")]
                if texts and importer.STOP.match(next((t for t in texts if not t.startswith("=") and not t.isdigit()), "")):
                    break
                if not texts and not any(ws.cell(j + 1, c + 1).border.left.style for c in cols):
                    break
                last = j + 1
            return (i + 1, i + 2, last, cols) if last > i + 1 else None
    return None


def variables(raw: bytes, suffix: str) -> list[str]:
    if suffix.lower() == ".xlsx":
        wb = openpyxl.load_workbook(io.BytesIO(raw))
        return list(dict.fromkeys(m for ws in wb.worksheets for r in ws.iter_rows() for c in r if isinstance(c.value, str) for m in fill_docx.BLANK.findall(c.value)))
    return list(dict.fromkeys(m for root in _story(raw)[1].values() for p in root.iter(q("p")) for m in fill_docx.BLANK.findall(fill_docx.text(p))))


# ── 风格 ─────────────────────────────

def restyle(raw: bytes, style: str) -> bytes:
    """换主题字体和标题颜色。字体写死在文字上的文件不受影响，先用 doc restyle 统一。"""
    if style not in FONTS:
        raise DocError(f"风格可选：{'、'.join(STYLE)}")
    major, minor, colour = FONTS[style]
    parts, _ = _story(raw)
    for n in [n for n in parts if re.fullmatch(r"word/theme/theme\d*\.xml", n)]:
        root = etree.fromstring(parts[n])
        for tag, font in (("majorFont", major), ("minorFont", minor)):
            for el in root.iter(f"{{{A}}}{tag}"):
                el.find(f"{{{A}}}ea").set("typeface", font)
                for f in el.findall(f"{{{A}}}font"):
                    if f.get("script") == "Hans":
                        f.set("typeface", font)
        parts[n] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    if "word/styles.xml" in parts:
        root = etree.fromstring(parts["word/styles.xml"])
        for s in root.iter(q("style")):
            name = s.find("w:name", NS)
            if name is not None and re.match(r"heading \d|封面标题", name.get(q("val"), "")):
                pr = s.find("w:rPr", NS)
                if pr is None:
                    continue
                old = pr.find("w:color", NS)
                if old is None and colour != "000000":
                    old = etree.Element(q("color"))
                    after = [x for x in pr if etree.QName(x).localname in ("rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow", "emboss", "imprint", "noProof",
                                                                              "snapToGrid", "vanish", "webHidden")]
                    pr.insert(len(after), old)
                if old is not None:
                    old.attrib.clear()
                    old.set(q("val"), colour)
        parts["word/styles.xml"] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in parts.items():
            z.writestr(n, b)
    return out.getvalue()


def example(t: Template) -> dict:
    return copy.deepcopy(json.loads(t.sample.read_text(encoding="utf-8"))) if t.sample else {}
