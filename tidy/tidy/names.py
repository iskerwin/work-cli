"""命名规则：只算名字，不碰文件。沿用 desk 的 tidy，同样的输入给同样的结果。"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import date

_CJK = re.compile(r"[㐀-鿿]")
_EXT = re.compile(r"^(.+)(\.[A-Za-z0-9]*[A-Za-z][A-Za-z0-9]*)$")
_SPACE = re.compile(r"[\s　]+")
_UNDERSCORES = re.compile(r"_+")

# 访达加的「 2」（只认一位数，Windows 10 不受影响）和「副本」这类词
_COPY = re.compile(r"(?:\s+[2-9]|[\s_\-]*(?:的副本|副本|最终版|copy)(?:\s*[2-9])?)$", re.I)

_CATEGORY_TAG = re.compile(r"【(?:合同|模板|底价|报价)】")
_DIR_BRACKET = re.compile(r"【([^】]+)】")

_FULL_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[.\-/年](\d{1,2})[.\-/月](\d{1,2})日?(?!\d)(?![.\-:]\d)"
)
_YEAR_MONTH = re.compile(r"(?<!\d)((?:19|20)\d{2})年(\d{1,2})月(?![\d日])")
_DIR_LEADING_DATE = re.compile(r"^((?:19|20)\d{2})[.\-]?(\d{2})[.\-]?(\d{2})[_\s\-]+(?=\S)")

_VERSION = re.compile(r"(?:^|[_\s\-])(?:[vV]|版本)(\d+(?:\.\d+)*)(?=$|[_\s\-])")
_VERSION_TOKEN = re.compile(r"^v\d+(?:\.\d+)+$")

_AMBIGUOUS_DATE = re.compile(r"(?<![\d年.])\d{1,2}月\d{1,2}日")
# 单独的 ZJZK 是公司名的另一种写法；在产品编号或域名里是对的
_COMPANY_VARIANT = re.compile(r"中健中科侨森|中建中科|(?<![A-Za-z])ZJZK(?![A-Za-z-])", re.I)


def split_ext(name: str) -> tuple[str, str]:
    if name.startswith("."):
        return name, ""
    m = _EXT.match(name)
    return (m.group(1), m.group(2)) if m else (name, "")


def _valid(y: str, m: str, d: str | None = None) -> bool:
    try:
        date(int(y), int(m), int(d or 1))
    except ValueError:
        return False
    return True


def _full_date(m: re.Match) -> str:
    y, mo, d = m.groups()
    return f"{y}{int(mo):02d}{int(d):02d}" if _valid(y, mo, d) else m.group(0)


def _year_month(m: re.Match) -> str:
    y, mo = m.groups()
    return f"{y}{int(mo):02d}" if _valid(y, mo) else m.group(0)


def _version(m: re.Match) -> str:
    parts = [str(int(p)) for p in m.group(1).split(".")]
    return "_v" + ".".join(parts if len(parts) > 1 else parts + ["0"])


def is_date_token(tok: str) -> bool:
    if re.fullmatch(r"\d{8}", tok):
        return _valid(tok[:4], tok[4:6], tok[6:])
    if re.fullmatch(r"\d{6}", tok):
        return _valid(tok[:4], tok[4:6])
    return False


def _date_before_version(stem: str) -> str:
    toks = stem.split("_")
    idx = [i for i, t in enumerate(toks) if _VERSION_TOKEN.match(t)]
    if len(idx) != 1:
        return stem
    i = idx[0]
    rest = toks[i + 1 :]
    if rest and all(is_date_token(t) for t in rest):
        toks = toks[:i] + rest + [toks[i]]
    return "_".join(toks)


def _strip_copy(s: str) -> str:
    while True:
        new = _COPY.sub("", s)
        if new == s or not new.strip(" _-"):
            return s
        s = new


def _brackets(s: str) -> str:
    return s.replace("(", "（").replace(")", "）") if _CJK.search(s) else s


def _tidy_underscores(s: str) -> str:
    return _UNDERSCORES.sub("_", s).strip("_")


def _ext(ext: str) -> str:
    ext = ext.lower()
    return ".jpg" if ext == ".jpeg" else ext


def _status_last(s: str, status: Collection[str]) -> str:
    """括号里的状态单独成段，放在最后：承诺书（盖章）_v1.0 → 承诺书_v1.0_盖章。"""
    if not status:
        return s
    words = "|".join(map(re.escape, status))
    s = re.sub(rf"（({words})）", r"_\1", s)
    toks = s.split("_")
    found = [t for t in toks if t in status]
    if len(found) != 1:
        return s
    return "_".join([t for t in toks if t not in status] + found)


def file_name(name: str, *, category_tags: bool = False, status: Collection[str] = ()) -> str:
    """书架以外的文件名。status：状态词，单独放最后一段。"""
    stem, ext = split_ext(name)
    s = _strip_copy(stem)
    if category_tags:
        s = _CATEGORY_TAG.sub("", s)
    s = _brackets(s)
    s = _status_last(s, status)
    s = _SPACE.sub("_", s)
    s = _FULL_DATE.sub(_full_date, s)
    s = _YEAR_MONTH.sub(_year_month, s)
    s = _VERSION.sub(_version, s)
    s = _tidy_underscores(s)
    s = _date_before_version(s)
    return (s or stem) + _ext(ext)


def book_name(name: str) -> str:
    """书保留原名，只把空格换成下划线。"""
    stem, ext = split_ext(name)
    s = _tidy_underscores(_SPACE.sub("_", stem))
    return (s or stem) + _ext(ext)


def dir_name(name: str) -> str:
    """顶层以下的目录名。"""
    s = _strip_copy(name)
    s = _DIR_BRACKET.sub(r"\1_", s)
    s = s.replace("｜", "_")
    s = _brackets(s)
    s = _SPACE.sub("_", s)
    m = _DIR_LEADING_DATE.match(s)
    if m and _valid(*m.groups()):
        y, mo, d = m.groups()
        s = f"{y}-{mo}-{d}_" + s[m.end() :]
    return _tidy_underscores(s) or name


def version_key(name: str) -> tuple[str, tuple[int, ...]] | None:
    """x_v1.2.ext → (去掉版本的名字, 版本)；没有版本是 None。"""
    stem, ext = split_ext(name)
    m = re.match(r"^(.*)_v(\d+(?:\.\d+)+)$", stem)
    if not m:
        return None
    return m.group(1) + ext.lower(), tuple(int(p) for p in m.group(2).split("."))


def warnings(name: str) -> list[str]:
    out = []
    if _AMBIGUOUS_DATE.search(name):
        out.append("日期缺年份")
    if _COMPANY_VARIANT.search(name):
        out.append("公司名写法")
    return out


_REPEAT = re.compile(r"(?:\s*[(（]\d+[)）])+$")  # 浏览器重复下载加的 (3)、(5)(1)
_TAIL = re.compile(r"(?:_v\d+(?:\.\d+)+|_(?:19|20)\d{6}|_(?:19|20)\d{4})$")


def plain_stem(stem: str) -> str:
    """去掉副本、重复下载的后缀。"""
    return _strip_copy(_REPEAT.sub("", stem))


def family(name: str) -> str:
    """同一份文件的不同版本共有的部分：去掉副本后缀、版本和日期。"""
    stem, ext = split_ext(file_name(_REPEAT.sub("", split_ext(name)[0]) + split_ext(name)[1]))
    while (new := _TAIL.sub("", stem)) != stem:
        stem = new
    return (stem + ext).casefold()
