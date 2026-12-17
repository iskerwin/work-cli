"""Money in cents, months as YYYYMM, and where the tool keeps its own files."""

from __future__ import annotations

import hashlib
import os
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

QUOTA, CLAIM = "定额报销", "费用报销"
KINDS = (QUOTA, CLAIM)


class Stop(Exception):
    """Something the user has to settle first; nothing was changed."""


def cents(value) -> int:
    """`value` (text or number) in cents; ValueError when it is not money with at most two decimals."""
    try:
        d = Decimal(str(value).replace(",", "").replace("，", "").strip().lstrip("¥￥"))
    except InvalidOperation:
        raise ValueError(f"不是金额：{value}") from None
    if not d.is_finite():
        raise ValueError(f"不是金额：{value}")
    c = (d * 100).quantize(Decimal(1))
    if abs(d * 100 - c) > Decimal("0.0001"):  # a float sum like 9.590000001 is fine, 9.595 is not
        raise ValueError(f"金额超过两位小数：{value}")
    return int(c)


def yuan(c: int) -> str:
    return f"{'-' if c < 0 else ''}{abs(c) // 100}.{abs(c) % 100:02d}"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today() -> date:
    """Today; REIMB_TODAY (YYYY-MM-DD) stands in for it in tests."""
    given = os.environ.get("REIMB_TODAY")
    return date.fromisoformat(given) if given else date.today()


def month_of(d: date) -> str:
    return f"{d:%Y%m}"


def shift(month: str, by: int) -> str:
    n = int(month[:4]) * 12 + int(month[4:]) - 1 + by
    return f"{n // 12}{n % 12 + 1:02d}"


def months(first: str, last: str) -> list[str]:
    out = []
    while first <= last:
        out.append(first)
        first = shift(first, 1)
    return out


def last_month() -> str:
    return shift(month_of(today()), -1)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "reimb"


def tilde(p: Path | str) -> str:
    s, h = str(p), str(Path.home())
    return "~" + s[len(h):] if s == h or s.startswith(h + "/") else s
