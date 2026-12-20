"""导出：只导出脱敏后的 Markdown 文字，不导出原件和图片（里面的内容没法保证隐去）。"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from . import KbError, guard, notes
from .store import Item, View


def text_of(view: View, item: Item) -> str:
    """一条的全部文字。标识、位置、关联和凭据引用不导出。"""
    rows = [(loc, t) for _, loc, t in view.chunks(item) if loc != "标题"]
    out = [f"# {item.title}", "", f"类型：{item.type}"]
    out += [f"{k}：{item.get(k)}" for k in ("品牌", "型号", "摘要") if item.get(k)]
    out += [f"{k}：{v}" for k, v in (item.get("参数") or {}).items()]
    out.append("")
    if item.kind == "note":
        note = notes.load(item.path)
        out.append(note.body.strip().removeprefix(f"# {item.title}").strip())
    else:
        for loc, t in rows:
            out += [f"## {loc}", "", t, ""]
    return "\n".join(out).rstrip() + "\n"


def build(view: View, items: list[Item], names: dict[str, str]) -> tuple[list[tuple[str, guard.Redacted]], list[str]]:
    """→ ([(文件名, 内容)], 跳过的说明)。"""
    out, skipped, used = [], [], set()
    for i in items:
        if not [1 for _, loc, _ in view.chunks(i) if loc != "标题"]:
            skipped.append(f"{i.title}：没有文字可以导出")
            continue
        try:
            safe = guard.redact(text_of(view, i), names)
        except KbError:
            skipped.append(f"{i.title}：疑似含凭据，没有导出")
            continue
        title = guard.redact(i.title, names).text
        name = stem = notes.file_name(title)
        n = 2
        while name.casefold() in used:
            name, n = f"{stem}_{n}", n + 1
        used.add(name.casefold())
        out.append((f"{name}.md", safe))
    return out, skipped


def folder(base: str) -> Path:
    import os

    root = Path(base).expanduser() if base else Path(os.environ.get("CLAUDE_OUTPUT_DIR") or Path.home() / "Outputs/kb")
    at, n = root / f"{date.today()}-脱敏导出", 2
    while at.exists():
        at, n = root / f"{date.today()}-脱敏导出-{n}", n + 1
    return at
