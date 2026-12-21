"""What one file says: an invoice's number, amount, date, category, and whether it is made out to the company.

PDF, OFD and XML (数电票) are read from their content; an image by its QR code and macOS text recognition. Everything
works on bytes, so a file inside a ZIP is read the same way as one on disk."""

from __future__ import annotations

import io
import json
import logging
import re
import subprocess
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher

from .base import cents, yuan

VERSION = 4  # part of the cache key: raise it when reading changes
TEXTUAL = (".pdf", ".ofd", ".xml")
IMAGES = (".png", ".jpg", ".jpeg")
NAMED = re.compile(r"发票金额\s*([\d,]+(?:\.\d{1,2})?)\s*元")
NUMBER = re.compile(r"(?<!\d)\d{20}(?!\d)")

CATEGORIES = [
    (("保险", "意外-"), "保险"),  # before the trains and planes it is sold for
    (("车辆停放", "停车"), "停车费"), (("汽油", "柴油", "成品油"), "油费"), (("通行费",), "高速费"),
    (("铁路", "火车", "动车", "客票"), "高铁票"), (("客运", "出租", "网约车", "打车"), "打车"),
    (("公共交通", "公交", "地铁"), "公交地铁"), (("快递", "收派", "邮政"), "快递"), (("餐饮", "餐费"), "餐饮"), (("住宿",), "住宿"),
]


@dataclass
class Doc:
    number: str = ""
    code: str = ""
    amount: int | None = None
    day: str = ""
    category: str = ""
    seller: str = ""
    issues: list[str] = field(default_factory=list)  # any one keeps it from being collected without a person
    manual: bool = False  # nothing but a person's word for it (an unreadable file)
    wrong_buyer: bool = False  # never collected
    unseen: str = ""  # why an image was not looked at: says nothing about what is in it, so it is never remembered

    @property
    def id(self) -> str:
        """Empty when the file has no number to tell it by."""
        return f"{self.code}-{self.number}" if self.code else self.number

    def json(self) -> dict:
        return asdict(self)


def plain(s: str) -> str:
    """Text to compare names by: full and half width alike, no spaces."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def category(item: str, title: str = "") -> str:
    """From `*类别*名称`, or the invoice's title (a railway ticket has no item line)."""
    m = re.search(r"\*([^*\s|]+)\*\s*([^\s|]+)", item)
    line = (f"{m.group(1)} {m.group(2)} " if m else "") + title
    for keys, name in CATEGORIES:
        if any(k in line for k in keys):
            return name
    if m:
        return re.match(r"[一-鿿]*", m.group(2)).group(0) or m.group(1)
    return "其他"


_WORDS = re.compile(r"[零〇壹贰叁肆伍陆柒捌玖拾佰仟万亿]+[圆元](?:[零壹贰叁肆伍陆柒捌玖]角)?零?(?:[壹贰叁肆伍陆柒捌玖]分)?|[壹贰叁肆伍陆柒捌玖]角(?:[壹贰叁肆伍陆柒捌玖]分)?整?")


def in_words(text: str) -> int | None:
    """The total written in capital numerals (叁佰圆整), which no label or column order can confuse."""
    m = _WORDS.search(re.sub(r"\s+", "", text))
    if not m:
        return None
    digit = {c: i for i, c in enumerate("零壹贰叁肆伍陆柒捌玖")} | {"〇": 0}
    whole, _, rest = re.sub("元", "圆", m.group(0)).rpartition("圆")
    total = part = n = 0
    for c in whole:
        if c in digit:
            n = digit[c]
        elif c in "拾佰仟":
            part, n = part + (n or 1) * {"拾": 10, "佰": 100, "仟": 1000}[c], 0
        else:
            total, part, n = (total + part + n) * {"万": 10**4, "亿": 10**8}[c], 0, 0
    cash = (total + part + n) * 100
    for c, unit in re.findall(r"(.)([角分])", rest):
        cash += digit.get(c, 0) * (10 if unit == "角" else 1)
    return cash


def _check(d: Doc) -> Doc:
    if not d.number:
        d.issues.append("读不到发票号码")
    elif len(d.number) != 20 and not d.code:
        d.issues.append("旧版发票缺发票代码，不能可靠查重")
    if d.amount is None:
        d.issues.append("读不到金额")
    elif d.amount <= 0:
        d.issues.append("红字或负数发票")
    if not d.day:
        d.issues.append("读不到日期")
    if d.wrong_buyer:
        d.issues.append("抬头或税号不对")
    return d


def from_text(text: str, company: str, tax_id: str) -> Doc:
    """The text of a PDF or OFD: labels and values come in any order."""
    flat = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text))
    d = Doc()
    if twenty := NUMBER.findall(flat):
        labelled = re.search(r"发票号码[: ]*(\d{20})(?!\d)", flat)
        d.number = labelled.group(1) if labelled else twenty[0]
    else:
        n = re.search(r"发票号码[: ]*(\d{8})(?!\d)", flat)
        c = re.search(r"发票代码[: ]*(\d{10,12})(?!\d)", flat)
        d.number, d.code = n.group(1) if n else "", c.group(1) if c else ""
    amounts = [cents(a) for a in re.findall(r"[¥￥]\s*(-?[\d,]+\.\d{2})(?!\d)", flat)]
    if "红字" in flat or amounts and -min(amounts) > max(amounts):  # a discount line alone is also negative, but smaller
        d.amount = min([a for a in amounts if a < 0], default=None)
        if d.amount is None:
            d.issues.append("红字或负数发票")
    elif (words := in_words(flat)) and yuan(words) in flat.replace(",", ""):
        d.amount = words
    elif amounts:
        d.amount = max(amounts)
        rest = [a for a in amounts if a != d.amount]
        if len(rest) >= 2 and not any(a + b == d.amount for i, a in enumerate(rest) for b in rest[i + 1:]):
            d.issues.append(f"价税合计 {yuan(d.amount)} 不等于金额加税额")
    service = (re.search(r"(?:租赁期起止|交易时间)[: ]*(\d{4})-(\d{2})-(\d{2})", flat)
               or re.search(r"(\d{4})年(\d{2})月(\d{2})日\s*\d{2}:\d{2}开", flat))  # train departure
    if m := service or re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", flat):
        d.day = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    d.category = category(flat, flat[:150])
    if seller := re.search(r"(?:销售方名称|销方名称|销售方[: ]+名称)[: ]+([^ :]{2,40})", flat):
        d.seller = seller.group(1)
    tight = plain(flat)
    d.wrong_buyer = plain(company) not in tight or plain(tax_id) not in tight
    return _check(d)


def from_xml(data: bytes, company: str, tax_id: str) -> Doc | None:
    """A 数电票's XML original; None when the file is some other XML."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        return None
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    values: dict[str, str] = {}
    for e in root.iter():
        values.setdefault(e.tag.rsplit("}", 1)[-1].lower(), (e.text or "").strip())
    get = lambda *names: next((values[n] for n in names if values.get(n)), "")
    number = get("invoicenumber", "eiid", "fphm")
    if not re.fullmatch(r"\d{8}|\d{20}", number) or not (get("buyername", "gmfmc") or get("totaltax-includedamount", "jshj")):
        return None
    d = Doc(number=number, code=get("invoicecode", "fpdm"))
    try:
        d.amount = cents(get("totaltax-includedamount", "jshj"))
    except ValueError:
        pass
    if m := re.match(r"(\d{4})\D?(\d{2})\D?(\d{2})", get("issuetime", "requesttime", "kprq")):
        d.day = "-".join(m.groups())
    d.category = category(get("itemname", "xmmc"))
    d.seller = get("sellername", "xsfmc")
    d.wrong_buyer = plain(get("buyername", "gmfmc")) != plain(company) or plain(get("buyeridnum", "gmfnsrsbh")).upper() != plain(tax_id)
    return _check(d)


_PDFKIT = """ObjC.import("PDFKit");
function run(a) { var d = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(a[0])); return d.isNil() ? "" : d.string.js; }"""


def pdf_text(data: bytes) -> str:
    """pypdf; macOS PDFKit for PDFs whose fonts pypdf rejects (railway e-tickets)."""
    from pypdf import PdfReader

    logging.getLogger("pypdf").setLevel(logging.CRITICAL)  # its remarks on sloppy PDFs are not for the user
    try:
        return "".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages[:5])
    except Exception:
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(data)
            f.flush()
            res = subprocess.run(["osascript", "-l", "JavaScript", "-e", _PDFKIT, f.name], capture_output=True, text=True, timeout=60)
        return res.stdout if not res.returncode else ""


def texts(page: bytes) -> list[str]:
    """What an OFD page writes, plain or as CDATA."""
    if b"<!DOCTYPE" in page or b"<!ENTITY" in page:
        return []
    return ["".join(e.itertext()) for e in ET.fromstring(page).iter() if e.tag.rsplit("}", 1)[-1] == "TextCode"]


def ofd_text(data: bytes) -> str:
    """The template's labels, then each page's values, in drawing order."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        parts = sorted((n for n in z.namelist() if re.search(r"(?:^|/)(?:Tpls/Tpl_|Pages/Page_)\d+/Content\.xml$", n)),
                       key=lambda n: ("Pages/" in n, n))
        if sum(z.getinfo(n).file_size for n in parts) > 50_000_000:
            raise ValueError("OFD 过大")
        return " ".join(t for n in parts for t in
                        texts(z.read(n)))


_VISION = """ObjC.import("Vision"); ObjC.import("AppKit");
function run(a) {
  var data = $.NSData.dataWithContentsOfFile(a[0]);
  if (data.isNil()) throw new Error("临时文件读不了");
  if ($.NSImage.alloc.initWithData(data).isNil()) return JSON.stringify({broken: true, text: [], codes: []});
  var h = $.VNImageRequestHandler.alloc.initWithURLOptions($.NSURL.fileURLWithPath(a[0]), $());
  var t = $.VNRecognizeTextRequest.alloc.init, q = $.VNDetectBarcodesRequest.alloc.init, out = {text: [], codes: []};
  t.recognitionLanguages = $(["zh-Hans", "en-US"]);
  t.usesLanguageCorrection = false;
  var err = $();
  if (!h.performRequestsError($([t, q]), err)) throw new Error(err.isNil() ? "识别请求失败" : err.localizedDescription.js);
  if (t.results.isNil() || q.results.isNil()) throw new Error("识别没有返回结果");
  for (var i = 0; i < t.results.count; i++) out.text.push(t.results.objectAtIndex(i).topCandidates(1).objectAtIndex(0).string.js);
  for (var i = 0; i < q.results.count; i++) out.codes.push(ObjC.unwrap(q.results.objectAtIndex(i).payloadStringValue) || "");
  return JSON.stringify(out);
}"""


class Unseen(Exception):
    """Text recognition itself failed, so nothing is known about the image."""


SEE_SECONDS = 120  # the first call after a start loads the models: half a minute
_failures: list[str] = []  # in a row; after two, the rest of this run is not tried


def see(data: bytes, ext: str) -> tuple[list[str], list[str]]:
    """The lines of text and the QR codes in an image, by macOS Vision on this Mac. Both empty when it was looked at and
    has none (or is no picture at all); Unseen when the looking failed."""
    if len(_failures) >= 2:
        raise Unseen(_failures[-1])
    try:
        with tempfile.NamedTemporaryFile(suffix=ext) as f:
            f.write(data)
            f.flush()
            res = subprocess.run(["osascript", "-l", "JavaScript", "-e", _VISION, f.name], capture_output=True, text=True, timeout=SEE_SECONDS)
        if res.returncode:
            said = res.stderr.strip().splitlines()
            raise Unseen(re.sub(r"^.*?Error: (?:Error: )?|\s*\(-?\d+\)$", "", said[-1])[:80] if said else f"osascript 退出码 {res.returncode}")
        out = json.loads(res.stdout)
        seen = list(map(str, out["text"])), list(map(str, out["codes"]))
    except subprocess.TimeoutExpired:
        why = f"超过 {SEE_SECONDS} 秒没有结果"
    except (ValueError, KeyError, TypeError):
        why = "返回的内容读不懂"
    except OSError as e:
        why = e.strerror or str(e)
    except Unseen as e:
        why = str(e)
    else:
        _failures.clear()
        return seen
    _failures.append(why)
    raise Unseen(why)


def from_image(name: str, data: bytes, company: str, tax_id: str) -> Doc | None:
    """Number, total and date from the 数电票's QR code; the text recognised around it has to agree.

    Recognition gets a character wrong now and then, so a name only has to be close, while the tax ID has to be exact;
    one that can't be found is a question for a person, not a wrong buyer."""
    try:
        lines, codes = see(data, "." + name.rsplit(".", 1)[-1].lower())
    except Unseen as e:
        return Doc(amount=amount_in_name(name), category="图片", manual=True, issues=["图片没有识别成功"], unseen=str(e))
    hit = next((m for c in codes if (m := re.match(r"01,\d+,\s*,(\d{20}),(-?\d+(?:\.\d{1,2})?),(\d{4})(\d{2})(\d{2}),", c.strip()))), None)
    if not hit:
        named = amount_in_name(name)
        return Doc(amount=named, category="图片", manual=True, issues=["图片上读不到发票二维码"]) if named is not None or looks_named(name) else None
    flat = " ".join(unicodedata.normalize("NFKC", t) for t in lines)
    d = Doc(number=hit.group(1), amount=cents(hit.group(2)), day="-".join(hit.groups()[2:]), category=category(flat, flat[:150]))
    if d.number not in flat or yuan(d.amount) not in flat.replace(",", ""):
        d.issues.append("二维码和图上的票号或金额对不上")
    if plain(tax_id).upper() not in plain(flat).upper():
        d.issues.append("图片上读不到公司税号")
    names = [plain(t).rpartition(":")[2] for t in lines]
    if max((SequenceMatcher(None, plain(company), n).ratio() for n in names), default=0) < 0.8:
        d.issues.append("图片上读不到公司抬头")
    return _check(d)


def amount_in_name(name: str) -> int | None:
    m = NAMED.search(name)
    try:
        return cents(m.group(1)) if m else None
    except ValueError:
        return None


def looks_named(name: str) -> bool:
    return bool(re.search(r"发票|fapiao|dzfp|invoice", name, re.I))


def read(name: str, data: bytes, company: str, tax_id: str) -> Doc | None:
    """The invoice in a file called `name`; None when it is not one."""
    ext = "." + name.rsplit(".", 1)[-1].lower()
    if ext == ".xml":
        return from_xml(data, company, tax_id)
    if ext in IMAGES:
        return from_image(name, data, company, tax_id)
    named = amount_in_name(name)
    try:
        text = pdf_text(data) if ext == ".pdf" else ofd_text(data)
    except Exception:  # whatever a broken file makes the readers raise, it is reported, not fatal
        text = ""
    if len(plain(text)) < 20:
        return Doc(amount=named, manual=True, issues=["读不出文字"]) if looks_named(name) or ext == ".ofd" else None
    if not re.search(r"发票号码|电子发票|发票代码", plain(text)):
        return None
    return from_text(text, company, tax_id)
