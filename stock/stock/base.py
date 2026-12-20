"""数字、日期、文字的共用规则。数量存千分之一基本单位，金额存分，单价存万分之一元，全部是整数，不用浮点。"""
from __future__ import annotations

import os
import re
import unicodedata
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

QTY, MONEY, PRICE = 1000, 100, 10000


class StockError(Exception):
    """要告诉用户的错误：写明原因和下一步。"""
    code = 2


class Conflict(StockError):
    """别的操作先改过，或重复登记。"""
    code = 1


class Duplicate(Conflict):
    pass


def today() -> str:
    return os.environ.get("STOCK_TODAY") or date.today().isoformat()


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def day(text, what: str = "日期") -> str | None:
    """日期统一成 YYYY-MM-DD；空的返回 None。"""
    if text is None or str(text).strip() == "":
        return None
    if isinstance(text, (date, datetime)):
        return text.strftime("%Y-%m-%d")
    m = re.fullmatch(r"(\d{4})\D?(\d{1,2})\D?(\d{1,2})\D?(?:\s.*)?", str(text).strip())
    try:
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except (TypeError, ValueError):
        raise StockError(f"{what}「{text}」看不懂，写成 2026-12-18") from None


def _fixed(text, scale: int, what: str, exact: bool = True) -> int:
    try:
        raw = Decimal(str(text).replace(",", "").replace("，", "").replace("¥", "").replace("￥", "").strip())
        if not raw.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        raise StockError(f"{what}「{text}」不是数字") from None
    if abs(raw) >= 10 ** 11:
        raise StockError(f"{what}「{text}」太大")
    got = raw * scale
    whole = got.quantize(Decimal(1), ROUND_HALF_UP)
    if exact and whole != got:
        raise StockError(f"{what}「{text}」小数位太多，最多 {len(str(scale)) - 1} 位")
    return int(whole)


def blank(v) -> bool:
    return v is None or str(v).strip() == ""


def money(text, what: str = "金额") -> int | None:
    return None if blank(text) else _fixed(re.sub(r"元$", "", str(text).strip()), MONEY, what)


def price(text, what: str = "单价") -> int | None:
    """单价；空、未知 是 None，0 就是 0。"""
    return None if blank(text) or str(text).strip() in ("未知", "?", "？") else _fixed(re.sub(r"元$", "", str(text).strip()), PRICE, what)


def number(text, what: str = "数量") -> int:
    return _fixed(text, QTY, what)


def rate(text, what: str = "税率") -> int | None:
    """税率存万分之一：13、13%、0.13 都是 1300；空的是未知。"""
    if blank(text):
        return None
    t = str(text).strip()
    try:
        v = Decimal(t.rstrip("%"))
    except InvalidOperation:
        raise StockError(f"{what}「{text}」不是数字") from None
    v = v / 100 if t.endswith("%") or v >= 1 else v
    if not v.is_finite() or not 0 <= v < 1:
        raise StockError(f"{what}「{text}」要在 0 到 100% 之间")
    return int(v * 10000)


def div(a: int, b: int) -> int:
    """a / b 四舍五入成整数。"""
    if b < 0:
        a, b = -a, -b
    return (2 * a + b) // (2 * b) if a >= 0 else -((-2 * a + b) // (2 * b))


def amount(qty: int, unit_price: int | None) -> int | None:
    """数量 × 单价 → 分。"""
    return None if unit_price is None else div(qty * unit_price * MONEY, QTY * PRICE)


def unit_price(value: int | None, qty: int) -> int | None:
    return None if value is None or not qty else div(value * QTY * PRICE, qty * MONEY)


def split(total: int, weights: list[int]) -> list[int]:
    """按比例分摊，尾差给小数部分最大的几份，合计一分不差。"""
    whole = sum(weights)
    if not weights or whole <= 0 or min(weights) < 0:
        raise StockError("没有可以分摊的依据（数量或金额合计为 0）")
    sign, total = (-1 if total < 0 else 1), abs(total)
    out = [total * w // whole for w in weights]
    order = sorted(range(len(weights)), key=lambda i: (-(total * weights[i] % whole), i))
    for i in order[:total - sum(out)]:
        out[i] += 1
    return [sign * x for x in out]


def _show(v: int, scale: int, least: int) -> str:
    sign, v = ("-" if v < 0 else ""), abs(v)
    frac = str(v % scale).zfill(len(str(scale)) - 1).rstrip("0").ljust(least, "0")
    return f"{sign}{v // scale}{'.' + frac if frac else ''}"


def q(v: int | None) -> str:
    return "" if v is None else _show(v, QTY, 0)


def m(v: int | None) -> str:
    """金额；未知和 0 分开显示。"""
    return "未知" if v is None else _show(v, MONEY, 2)


def partial(v: int, unknown) -> str:
    """合计：里面有未知的就不是完整合计，写明只是已知部分。"""
    return f"未知（已知部分 {m(v)}）" if unknown else m(v)


def p(v: int | None) -> str:
    return "未知" if v is None else _show(v, PRICE, 2)


def r(v: int | None) -> str:
    return "未知" if v is None else _show(v, 100, 0) + "%"


def width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def pad(text, n: int) -> str:
    text = str(text)
    return text + " " * max(0, n - width(text))


def table(rows: list[dict], columns: list[str] | None = None) -> str:
    if not rows:
        return "（没有记录）"
    columns = columns or list(rows[0])
    cells = [[str("" if r.get(c) is None else r.get(c)) for c in columns] for r in rows]
    size = [max(width(c), *(width(x[i]) for x in cells)) for i, c in enumerate(columns)]
    return "\n".join("  ".join(pad(x, size[i]) for i, x in enumerate(line)).rstrip() for line in [columns, *cells])


def pairs(text: str, known: dict[str, str], what: str) -> dict[str, str]:
    """「字段=值,字段=值」→ 字典；值里要写逗号时用 \\,。不认识的字段报错。"""
    out: dict[str, str] = {}
    for part in re.split(r"(?<!\\)[,，]", text):
        if not part.strip():
            continue
        k, eq, v = part.replace("\\,", ",").replace("\\，", "，").partition("=")
        k = k.strip()
        if not eq:
            raise StockError(f"{what}「{part.strip()}」要写成 字段=值")
        if k not in known:
            raise StockError(f"{what}没有字段「{k}」，可用：{'、'.join(known)}")
        if k in out:
            raise StockError(f"{what}的「{k}」写了两次")
        out[k] = v.strip()
    return out
