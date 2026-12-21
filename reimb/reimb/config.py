"""Settings in ~/.config/reimb/config.toml. Until it exists, the values of the earlier tool's reimb.toml are used
(read, never written), so nothing has to be typed again and nothing personal is in the code."""

from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from .base import Stop, cents, config_dir, yuan

# Compatibility for installations that still explicitly use automatic invoice routing.
LEGACY = os.getenv("REIMB_LEGACY") == "1"
READY, OPEN = "可分配", "待提交"
MODES = ("remind", "auto", "manual")
TEMPLATE = "报销模板.xlsx"
KEYS = {"person": "报销人", "company": "公司全称", "tax-id": "税号", "amount": "每月定额", "reminder": "每天检查时间", "mode": "方式"}


@dataclass(frozen=True)
class Config:
    person: str = ""
    company: str = ""
    tax_id: str = ""
    amount: int = 120000  # cents
    reminder: str = "10:00"  # or off
    mode: str = "remind"
    home: Path | None = None
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    origin: str = field(default="", compare=False)  # where the values came from, for `reimb config`

    @property
    def missing(self) -> list[str]:
        return [k for k in ("person", "company", "tax-id") if not getattr(self, k.replace("-", "_"))]

    def need(self) -> Path:
        """The home folder, once everything a write needs is set."""
        if self.missing:
            raise Stop("还缺设置：" + "；".join(f"reimb config set {k} <{KEYS[k]}>" for k in self.missing))
        if not self.home:
            raise Stop("还没有主目录：reimb folder set <目录>")
        if not self.home.is_dir():
            raise Stop(f"主目录不存在：{self.home}")
        return self.home.resolve()


def path() -> Path:
    return config_dir() / "reimb/config.toml"


def cloud() -> Path:
    return Path.home() / "Library/Mobile Documents/com~apple~CloudDocs"


def find_home() -> Path | None:
    """The one company folder under Work with a 报销模板.xlsx in a 报销 folder; None when there is none or several."""
    found = sorted({p.parent for p in (cloud() / "Work").glob(f"*/*报销*/{TEMPLATE}")})
    found = sorted(set(found) | {p.parent.parent for p in (cloud() / "Work").glob(f"*/*报销*/模板/{TEMPLATE}")})
    return found[0] if len(found) == 1 else None


def template_path(home: Path) -> Path:
    target = home / "模板" / TEMPLATE
    return target if target.is_file() or not (home / TEMPLATE).is_file() else home / TEMPLATE


def load() -> Config:
    if path().exists():
        d = tomllib.loads(path().read_text(encoding="utf-8"))
        c = Config(**{k: str(d[k]) for k in ("person", "company", "tax_id", "reminder", "mode") if k in d},
                   amount=cents(d.get("amount", "1200")), home=Path(d["home"]).expanduser() if d.get("home") else find_home(),
                   added=tuple(d.get("sources", ())), removed=tuple(d.get("skip", ())), origin=str(path()))
        if c.mode not in MODES:
            raise Stop(f"{path()}：mode 只能是 {'、'.join(MODES)}")
        return c
    old = config_dir() / "tidy/reimb.toml"
    if old.exists():
        d = tomllib.loads(old.read_text(encoding="utf-8"))
        return Config(person=str(d.get("person", "")), company=str(d.get("buyer_name", "")), tax_id=str(d.get("buyer_id", "")),
                      amount=cents(d.get("subsidy", "1200")), home=find_home(), origin=f"{old}（沿用旧设置）")
    return Config(home=find_home())


def text(c: Config) -> str:
    q = lambda s: json.dumps(str(s), ensure_ascii=False)  # JSON's string escapes are TOML's
    rows = [f"person = {q(c.person)}", f"company = {q(c.company)}", f"tax_id = {q(c.tax_id)}", f"amount = {q(yuan(c.amount))}",
            f"reminder = {q(c.reminder)}", f"mode = {q(c.mode)}"]
    if c.home:
        rows.append(f"home = {q(c.home)}")
    for key, values in (("sources", c.added), ("skip", c.removed)):
        if values:
            rows.append(f"{key} = [{', '.join(map(q, values))}]")
    return "\n".join(rows) + "\n"


def change(c: Config, key: str, value: str) -> Config:
    value = value.strip()
    if key not in KEYS:
        raise Stop(f"没有这项设置：{key}（可设 {'、'.join(KEYS)}）")
    if not value:
        raise Stop(f"{KEYS[key]}不能为空")
    if key == "amount":
        try:
            n = cents(value)
        except ValueError as e:
            raise Stop(str(e)) from None
        if n < 0:
            raise Stop("每月定额不能是负数")
        return replace(c, amount=n)
    if key == "mode" and value not in MODES:
        raise Stop("mode：remind（有新票时提醒）、auto（自动收下合格的票）、manual（不检查）")
    if key == "reminder" and value != "off" and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise Stop("reminder 写成 10:00 这样的时间，或 off")
    if key == "tax-id":
        value = value.upper()
        if not re.fullmatch(r"[0-9A-Z]{15,20}", value):
            raise Stop("税号应为 15 到 20 位数字和大写字母")
    if key == "person" and re.search(r"[/\\:_\x00-\x1f]", value):
        raise Stop("报销人会写进文件名，不能有 / \\ : _")
    return replace(c, **{key.replace("-", "_"): value})


def save(c: Config) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(text(c), encoding="utf-8")
    tomllib.loads(tmp.read_text(encoding="utf-8"))
    tmp.replace(p)


def sources(c: Config) -> list[tuple[Path, bool]]:
    """(folder, whether its subfolders count). The default ones less those removed, plus those added."""
    out = [(Path.home() / "Downloads", True)]
    out = [(p, deep) for p, deep in out if str(p) not in c.removed]
    out += [(Path(a), True) for a in c.added if Path(a) not in [p for p, _ in out]]
    return out
