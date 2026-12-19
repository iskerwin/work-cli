"""谁引用了谁：Markdown、网页和 Office 文件里指向本机文件的链接。被引用的不改名、不移动，免得链接断掉。

自动生成的页面（写着「自动生成」的）会由生成它的工具重写，不算引用。读不了的文档记下来，告诉用户引用可能没找全。"""
from __future__ import annotations

import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from . import paths, protect
from .config import Scope, key

TEXT = frozenset({".md", ".markdown", ".html", ".htm"})
OFFICE = frozenset({".xlsx", ".xlsm", ".docx", ".docm", ".pptx", ".pptm"})
ASSET_DIRS = frozenset({"images", "image", "img", "imgs", "assets", "attachments", "media"})
LIMIT = 8 << 20
GENERATED = "自动生成"

_MD = re.compile(r"\]\(\s*((?:[^()\n]|\([^()\n]*\))+?)\s*\)")
_REF = re.compile(r"^\s*\[[^\]\n]+\]:\s*(\S.*)$", re.M)
_HTML = re.compile(r"""(?:src|href|data|poster)\s*=\s*(?:"([^"]+)"|'([^']+)')""", re.I)
_WIKI = re.compile(r"\[\[([^\]|#\n]+)")
_REL = re.compile(r"<Relationship\b[^>]*>")
_ATTR = re.compile(r"""(Target|TargetMode)\s*=\s*["']([^"']*)["']""")


@dataclass
class Refs:
    targets: dict[str, Path] = field(default_factory=dict)  # 被指到的路径（比较用的写法）→ 哪份文档指的
    names: dict[str, Path] = field(default_factory=dict)  # [[双链]] 只有名字
    sources: set[str] = field(default_factory=set)  # 用相对路径指着别处的文档：自己一移动链接就断
    unread: list[Path] = field(default_factory=list)

    def to(self, p: Path, is_dir: bool = False) -> Path | None:
        """指到 p（或目录 p 里面的东西）的文档；p 里面的文档互相引用不算。"""
        k = key(str(p))
        if not is_dir:
            return self.targets.get(k) or self.names.get(key(p.name)) or self.names.get(key(p.stem))
        return next((doc for t, doc in self.targets.items() if (t == k or t.startswith(k + "/")) and not doc.is_relative_to(p)), None)

    def moves_break(self, p: Path, is_dir: bool = False) -> bool:
        k = key(str(p))
        return k in self.sources or (is_dir and any(s.startswith(k + "/") for s in self.sources))


def links(doc: Path) -> tuple[list[str], list[str]] | None:
    """文档里的链接 → (路径, 双链名字)；读不了是 None。"""
    try:
        st = os.lstat(doc)
        if paths.dataless(st):
            return None
        if doc.suffix.lower() in OFFICE:
            return office_links(doc), []
        if st.st_size > LIMIT:
            return None
        text = doc.read_text(encoding="utf-8", errors="ignore")
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError, RuntimeError):
        return None
    if GENERATED in text[:2000]:
        return [], []
    found = [re.sub(r"""\s+(?:"[^"]*"|'[^']*')$""", "", x).strip("<>") for x in [*_MD.findall(text), *_REF.findall(text)]]
    return found + [a or b for a, b in _HTML.findall(text)], _WIKI.findall(text)


def office_links(doc: Path) -> list[str]:
    """Office 文件里指向外部文件的链接（超链接、引用的工作簿）。"""
    out = []
    with zipfile.ZipFile(doc) as z:
        for n in z.namelist():
            if n.endswith(".rels") and z.getinfo(n).file_size <= LIMIT:
                for tag in _REL.findall(z.read(n).decode("utf-8", "ignore")):
                    a = dict(_ATTR.findall(tag))
                    if a.get("TargetMode") == "External":
                        out.append(a.get("Target", "").replace("&amp;", "&"))
    return out


def _target(doc: Path, raw: str) -> tuple[str, bool] | None:
    """链接指到的路径，以及是不是相对写法；网址等是 None。"""
    text = unquote(raw).split("#")[0].replace("\\", "/").strip()
    if text.lower().startswith("file:"):
        text = re.sub(r"^file:/*(?=/)|^file:(?:///)?", "", text, flags=re.I) or ""
    if not text or re.match(r"[a-z][a-z0-9+.-]+:", text, re.I):
        return None
    absolute = text.startswith("/")
    return key(os.path.normpath(text if absolute else doc.parent / text)), not absolute


def build(scopes: list[Scope]) -> Refs:
    out = Refs()
    for s in scopes:
        if any(protect.secret(q.name) for q in protect.above(s.path)):
            continue
        for d, dirs, files in os.walk(s.path):
            dirs[:] = [x for x in dirs if not x.startswith(".") and not protect.is_package(Path(x)) and not protect.secret(x)]
            for n in files:
                doc = Path(d) / n
                if n.startswith((".", "~$")) or doc.suffix.lower() not in TEXT | OFFICE or doc.is_symlink() or protect.secret(n):
                    continue
                got = links(doc)
                if got is None:
                    out.unread.append(doc)
                    continue
                for raw in got[0]:
                    if t := _target(doc, raw):
                        out.targets.setdefault(t[0], doc)
                        if t[1]:
                            out.sources.add(key(str(doc)))
                for name in got[1]:
                    out.names.setdefault(key(name.strip().rsplit("/", 1)[-1]), doc)
    return out


def referenced_dirs(children: list[Path]) -> set[str]:
    """同级文档里提到「目录名/」的子目录，和 images 这类素材目录：名字都不改（沿用旧规则，比链接更宽）。"""
    dirs = {c.name for c in children if c.is_dir()}
    out = {d for d in dirs if key(d) in ASSET_DIRS}
    for doc in children:
        if doc.suffix.lower() not in TEXT or not doc.is_file():
            continue
        try:
            st = os.lstat(doc)
            if paths.dataless(st) or st.st_size > LIMIT:
                continue
            text = protect.nfc(doc.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
        out |= {d for d in dirs if f"{protect.nfc(d)}/" in text}
    return out
