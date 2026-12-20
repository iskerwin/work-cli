"""数字：全部用 Decimal，四舍五入到分；进价最多 4 位小数，单价不取整（要整元时另外指定）。"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from . import DocError

CENT, FINE, YUAN = Decimal("0.01"), Decimal("0.0001"), Decimal(1)


UNKNOWN = ("", "未知", "?", "？", "-", "—", "/", "／")  # 这些写法都是「不知道」，和 0 不同


def blank(v) -> bool:
    return v is None or str(v).strip() == ""


def unknown(v) -> bool:
    return v is None or str(v).strip() in UNKNOWN


def num(v, what: str = "数字", places: int | None = None) -> Decimal | None:
    """文字、整数、浮点 → Decimal；空和未知是 None。places：最多几位小数。"""
    if unknown(v):
        return None
    text = re.sub(r"[,，\s¥￥]|元$", "", str(v).strip())
    try:
        got = Decimal(text)
        if not got.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        raise DocError(f"{what}「{v}」不是数字") from None
    if abs(got) >= 10 ** 12:
        raise DocError(f"{what}「{v}」太大")
    if places is not None and got != got.quantize(Decimal(1).scaleb(-places)):
        if isinstance(v, float):  # 表格里算出来的浮点尾数
            return got.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
        raise DocError(f"{what}「{v}」小数位太多，最多 {places} 位")
    return got


def rate(v, what: str = "税率") -> Decimal | None:
    """13、13%、0.13 都是 0.13；空和未知是 None。"""
    t = "" if v is None else str(v).strip()
    got = num(t.rstrip("%％"), what)
    if got is None:
        return None
    if t[-1] in "%％" or got >= 1:
        got /= 100
    if not 0 <= got < 1:
        raise DocError(f"{what}「{v}」要在 0 到 100% 之间")
    return got


def cents(v: Decimal) -> Decimal:
    return v.quantize(CENT, ROUND_HALF_UP)


def fine(v: Decimal) -> Decimal:
    return v.quantize(FINE, ROUND_HALF_UP)


def yuan(v: Decimal) -> Decimal:
    return v.quantize(YUAN, ROUND_HALF_UP)


def plain(v: Decimal | None, least: int = 0) -> str:
    """不带科学计数法、去掉多余的 0，至少 least 位小数。"""
    if v is None:
        return "未知"
    whole, _, rest = f"{v:f}".partition(".")
    rest = rest.rstrip("0").ljust(least, "0")
    return whole + ("." + rest if rest else "")


def show(v: Decimal | None) -> str:
    """金额：千分位、两位小数；未知和 0 分开。"""
    return "未知" if v is None else f"{cents(v):,.2f}"


def show_unit(v: Decimal | None) -> str:
    """单价：千分位，至少两位小数，有几位显示几位。"""
    whole, _, rest = plain(v, 2).partition(".")
    return "未知" if v is None else f"{int(whole):,}.{rest}" if not whole.startswith("-") else f"-{-int(whole):,}.{rest}"


def percent(v: Decimal | None) -> str:
    return "未知" if v is None else plain(v * 100) + "%"


def split(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """金额按比例分摊到分，尾差给小数部分最大的几份，合计一分不差。"""
    whole = sum(weights, Decimal(0))
    if not weights or whole <= 0 or min(weights) < 0:
        raise DocError("没有可以分摊的依据（数量或金额合计为 0）")
    sign, n = (-1 if total < 0 else 1), int(abs(cents(total)) * 100)
    exact = [n * w / whole for w in weights]
    out = [int(x) for x in exact]
    for i in sorted(range(len(out)), key=lambda i: (out[i] - exact[i], i))[:n - sum(out)]:
        out[i] += 1
    return [sign * Decimal(x) / 100 for x in out]


DIGITS = "零壹贰叁肆伍陆柒捌玖"


def words(v: Decimal) -> str:
    """人民币大写。"""
    n = int(abs(cents(v)) * 100)
    if n == 0:
        return "零元整"
    whole, jiao, fen = n // 100, n // 10 % 10, n % 10
    out = "负" if v < 0 else ""
    if whole:
        groups, text = [], ""
        while whole:
            groups.append(whole % 10000)
            whole //= 10000
        for i in range(len(groups) - 1, -1, -1):
            g, part = groups[i], ""
            if not g:
                if text and not text.endswith("零") and any(groups[:i]):
                    text += "零"
                continue
            for place, unit in ((1000, "仟"), (100, "佰"), (10, "拾"), (1, "")):
                d = g // place % 10
                if d:
                    part += DIGITS[d] + unit
                elif part and not part.endswith("零") and g % place:
                    part += "零"
            if text and g < 1000 and not text.endswith("零"):
                text += "零"
            text += part + ("", "万", "亿", "万亿")[i]
        out += text + "元"
    if not jiao and not fen:
        return out + "整"
    if jiao:
        out += DIGITS[jiao] + "角"
    elif n >= 100:
        out += "零"
    return out + (DIGITS[fen] + "分" if fen else "整")
