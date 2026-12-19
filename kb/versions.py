"""版本：每次升版把当时的 Markdown 全文存到库里的 .kb/版本/<标识>/，跟着库走，不依赖索引。

笔记存正文；资料卡存原件的位置和指纹。指定当前或回退只换正文、参数和原件，标签、关联用现在的，级别取更严的。"""
from __future__ import annotations

import difflib
import io
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import KbError, notes
from .config import Library, stricter
from .journal import Plan, file_hash
from .store import Item, View

CONTENT = ("原件", "指纹", "参数", "型号")  # 随版本走的字段


@dataclass
class Version:
    number: int
    time: str
    note: str
    level: str
    file: Path
    sha: str

    def json(self) -> dict:
        return {"版本": self.number, "时间": self.time, "说明": self.note, "级别": self.level}


def folder(library: Library, id_: str) -> Path:
    if not id_.startswith("kb-") or "/" in id_:
        raise KbError("还没有版本")
    return library.path / notes.HIDDEN / "版本" / id_


def record(library: Library, id_: str) -> Path:
    return folder(library, id_) / "记录.yaml"


def read(library: Library, id_: str) -> list[Version]:
    if not id_.startswith("kb-") or not (at := record(library, id_)).is_file():
        return []
    try:
        rows = notes.yaml().load(at.read_text(encoding="utf-8")) or []
        return [Version(int(r["版本"]), str(r["时间"]), str(r.get("说明") or ""), str(r.get("级别") or "机密"), at.parent / f"{int(r['版本']):04d}.md", str(r["指纹"])) for r in rows]
    except (KeyError, TypeError, ValueError):
        raise KbError(f"版本记录读不出：{at}") from None


def _body_of(n: notes.Note) -> str:
    """一个版本里真正的内容：用来判断和上次存的是否一样。"""
    return json.dumps([n.body.strip(), {k: n.meta.get(k) for k in CONTENT}], ensure_ascii=False, default=str, sort_keys=True)


def unsaved(library: Library, n: notes.Note) -> bool:
    """现在的内容没有存成版本。"""
    old = next((v for v in read(library, n.id) if v.number == n.version), None)
    return old is None or not old.file.is_file() or _body_of(notes.load(old.file)) != _body_of(n)


def save(plan: Plan, library: Library, n: notes.Note, why: str, level: str) -> int:
    """把 n 现在的内容存成新版本（写进 plan），并把 n 的 版本 指到它。n 本身由调用者写回。"""
    old = read(library, n.id)
    pending = getattr(plan, "versions", None) or [v.json() | {"指纹": v.sha} for v in old]
    number = max([*(v["版本"] for v in pending), n.version]) + 1
    n.put("版本", number)
    text = n.text()
    at = folder(library, n.id) / f"{number:04d}.md"
    plan.write(at, text, f"存为版本 {number}")
    import hashlib

    pending.append({"版本": number, "时间": datetime.now().isoformat(timespec="seconds"), "说明": why, "级别": level, "指纹": hashlib.sha256(text.encode()).hexdigest()})
    plan.versions = pending
    out = io.StringIO()
    notes.yaml().dump(pending, out)
    here = record(library, n.id)
    plan.steps = [s for s in plan.steps if s.path != str(here)]
    plan.write(here, out.getvalue(), "版本记录")
    return number


def get(library: Library, id_: str, number: int) -> Version:
    v = next((v for v in read(library, id_) if v.number == number), None)
    if v is None:
        raise KbError(f"没有版本 {number}")
    if not v.file.is_file() or file_hash(v.file) != v.sha:
        raise KbError(f"版本 {number} 的存档不在或被改过，不能用：{v.file}")
    return v


def restore(now: notes.Note, old: Version) -> None:
    """把 now 的内容换成 old 的。"""
    then = notes.load(old.file)
    now.body = then.body
    for k in CONTENT:
        now.put(k, then.meta.get(k))
    now.put("版本", old.number)
    level = stricter(now.get("级别") or None, old.level) if now.get("级别") else old.level
    now.put("级别", level)


def diff(a: notes.Note, b: notes.Note, one: str, two: str) -> list[str]:
    def lines(n: notes.Note) -> list[str]:
        head = [f"{k}: {v}" for k in CONTENT if k != "参数" and (v := n.get(k))] + [f"参数 {k}: {v}" for k, v in (n.meta.get("参数") or {}).items()]
        return [*head, *n.body.strip().splitlines()]

    return list(difflib.unified_diff(lines(a), lines(b), one, two, lineterm="", n=2))


def impact(view: View, item: Item) -> list[dict]:
    """范围内引用它的条目；记着它们当时引用的是哪个版本。"""
    out = []
    for i in view.items():
        for r in i.get("关联") or []:
            if r["目标"] == item.id and i.id != item.id:
                out.append({"标识": i.id, "标题": i.title, "类型": i.type, "关系": r["类型"], "引用版本": r.get("版本") or None, "项目": i.get("项目")})
    return out
