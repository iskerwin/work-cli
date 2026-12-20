"""只读核对目录约定和 AGENTS.md 的生成表格。"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .protect import PROTECTED_EXT, skip_entry
from .config import icloud

ICLOUD = icloud()
SPEC = Path(__file__).with_name("tidy.toml")
ANCHORS = {"icloud": ICLOUD, "docs": Path.home() / "Documents", "home": Path.home()}
MODES = ("managed", "check-only", "other-owner", "inbox")
KEYS = frozenset({"path", "mode", "children", "apps", "absent", "kind", "tag_top", "shelves", "agents", "owner", "part", "note"})
NAMING_KEYS = frozenset({"agents", "status", "type"})
TYPE_KEYS = frozenset({"word", "kind", "also", "ext"})
KINDS = frozenset({"work", "documents"})


class LayoutError(ValueError):
    pass


@dataclass(frozen=True)
class Scope:
    spec: str
    path: Path
    mode: str
    children: dict[str, str] = field(default_factory=dict)  # name as shown in AGENTS.md → what goes there
    apps: tuple[str, ...] = ()
    absent: tuple[str, ...] = ()
    kind: str = ""
    tag_top: tuple[str, ...] = ()
    shelves: tuple[str, ...] = ()
    agents: bool = False
    part: str = ""  # the region manager of this scope, a [[part]] name

    @property
    def names(self) -> list[str]:
        return [k.rstrip("/") for k in self.children]


@dataclass(frozen=True)
class TypeWord:
    """One word of the type vocabulary: the second slot of a Work file name (主体_类型_…)."""

    word: str
    kind: str  # the project file kind (项目概览.md lists the newest of each)
    also: tuple[str, ...] = ()  # words that mark a name not in slot form as this type
    ext: tuple[str, ...] = ()

    def marks(self, name: str) -> bool:
        """A name not in slot form is of this type: it has the word or one of `also`, or the extension."""
        return any(w in name for w in (self.word, *self.also)) or Path(name).suffix.lower() in self.ext


@dataclass(frozen=True)
class Naming:
    """The slot naming of Work files: the type vocabulary (in match order) and the status words."""

    types: tuple[TypeWord, ...] = ()
    status: tuple[str, ...] = ()
    agents: Path | None = None

    @property
    def words(self) -> dict[str, TypeWord]:
        return {t.word: t for t in self.types}

    @property
    def kinds(self) -> list[str]:
        """The kinds in vocabulary order, each once."""
        return list(dict.fromkeys(t.kind for t in self.types))


@dataclass(frozen=True)
class Layout:
    scopes: list[Scope]
    numbering: dict[str, str]
    numbering_agents: Path | None
    naming: Naming = field(default_factory=Naming)

    def scope(self, path: Path) -> Scope | None:
        return next((s for s in self.scopes if s.path == path), None)


def resolve(spec: str, anchors: dict[str, Path]) -> Path:
    """`icloud:Work/…` and the like; with TIDY_WORK set, `icloud:Work` is that folder instead (a sample Work to try
    every region on without touching the real one)."""
    anchor, sep, rel = spec.partition(":")
    if not sep or anchor not in anchors:
        raise LayoutError(f"{spec}：路径要以 {'、'.join(a + ':' for a in anchors)} 开头")
    work = os.environ.get("TIDY_WORK")
    if work and anchor == "icloud" and (rel == "Work" or rel.startswith("Work/")):
        return Path(work) / rel.removeprefix("Work").lstrip("/")
    return anchors[anchor] / rel if rel else anchors[anchor]


def load(text: str | None = None, anchors: dict[str, Path] | None = None) -> Layout:
    anchors = ANCHORS if anchors is None else anchors
    data = tomllib.loads(SPEC.read_text(encoding="utf-8") if text is None else text)
    scopes, seen = [], set()
    for raw in data.get("scope", []):
        spec = raw.get("path", "")
        if unknown := set(raw) - KEYS:
            raise LayoutError(f"{spec}：不认识的字段 {'、'.join(sorted(unknown))}")
        if raw.get("mode") not in MODES:
            raise LayoutError(f"{spec}：mode 要是 {'、'.join(MODES)} 之一")
        if raw.get("kind", "") and raw["kind"] not in KINDS:
            raise LayoutError(f"{spec}：kind 要是 {'、'.join(sorted(KINDS))} 之一")
        path = resolve(spec, anchors)
        if path in seen:
            raise LayoutError(f"{spec}：登记了两次")
        seen.add(path)
        children = raw.get("children", {})
        if isinstance(children, list):
            children = dict.fromkeys(children, "")
        scopes.append(Scope(
            spec, path, raw["mode"], children,
            tuple(raw.get("apps", ())), tuple(raw.get("absent", ())), raw.get("kind", ""),
            tuple(raw.get("tag_top", ())), tuple(raw.get("shelves", ())), bool(raw.get("agents", False)),
        ))
    numbering = dict(data.get("numbering", {}))
    target = numbering.pop("agents", None)
    if bad := [k for k in numbering if not re.fullmatch(r"\d\d", k)]:
        raise LayoutError(f"numbering：编号要是两位数字，不是 {'、'.join(bad)}")
    return Layout(scopes, numbering, resolve(target, anchors) if target else None,
                  _naming(data.get("naming", {}), anchors))


def _naming(raw: dict, anchors: dict[str, Path]) -> Naming:
    if unknown := set(raw) - NAMING_KEYS:
        raise LayoutError(f"naming：不认识的字段 {'、'.join(sorted(unknown))}")
    types, seen = [], set()
    for t in raw.get("type", []):
        word = t.get("word", "")
        if unknown := set(t) - TYPE_KEYS:
            raise LayoutError(f"naming.type {word or '?'}：不认识的字段 {'、'.join(sorted(unknown))}")
        if not (word and t.get("kind")):
            raise LayoutError(f"naming.type：要有 word 和 kind（{t}）")
        if "_" in word or word in seen:
            raise LayoutError(f"naming.type {word}：类型词不能有 _，也不能登记两次")
        seen.add(word)
        types.append(TypeWord(word, t["kind"], tuple(t.get("also", ())),
                              tuple(e.lower() for e in t.get("ext", ()))))
    status = tuple(raw.get("status", ()))
    if clash := seen & set(status):
        raise LayoutError(f"naming：{'、'.join(clash)} 既是类型又是状态")
    return Naming(tuple(types), status, resolve(raw["agents"], anchors) if raw.get("agents") else None)


@dataclass(frozen=True)
class Finding:
    level: str  # "error" fails `tidy check`; "warn" and "info" only report
    where: str
    text: str


def _listing(d: Path) -> list[str]:
    try:
        return sorted(n for n in os.listdir(d) if not skip_entry(n))
    except OSError:
        return []


def check_tree(layout: Layout) -> list[Finding]:
    out: list[Finding] = []
    for s in layout.scopes:
        if not os.path.lexists(s.path):  # lexists: a Finder alias or link counts as there
            out.append(Finding("error", s.spec, "不存在"))
            continue
        if s.mode == "other-owner" or not s.path.is_dir():
            continue
        have = _listing(s.path)
        if s.mode == "inbox":
            if have:
                out.append(Finding("info", s.spec, f"收件箱里有 {len(have)} 项"))
            continue
        out += [Finding("error", s.spec, f"缺少约定的 {n}") for n in s.names if not os.path.lexists(s.path / n)]
        out += [Finding("error", s.spec, f"{n} 应该已经移走") for n in s.absent if os.path.lexists(s.path / n)]
        if s.children:
            known = set(s.names) | set(s.apps) | set(s.absent)
            level = "error" if s.mode == "managed" else "warn"
            out += [Finding(level, s.spec, f"没有登记：{n}") for n in have if n not in known]
    return out


# ── generated blocks in AGENTS.md ───────────────────────

BEGIN = "<!-- tidy:begin {key} 由 tidy.toml 生成，改那里 -->"
END = "<!-- tidy:end -->"
_BLOCK = re.compile(r"(<!-- tidy:begin (\S+)[^>]*-->\n)(.*?)(<!-- tidy:end -->)", re.DOTALL)


def _table(s: Scope) -> str:
    rows = [f"| `{name}` | {about} |" for name, about in s.children.items()]
    return "\n".join(["| 目录 | 放什么 |", "|---|---|", *rows]) + "\n"


def _numbering(numbering: dict[str, str]) -> str:
    # 项目库（生成物，由工具管）: the folder's real name varies, so only the number is code
    def one(nn: str, v: str) -> str:
        return f"`{nn}_` {v}" if "（" in v else f"`{nn}_{v}`"
    return " · ".join(one(nn, v) for nn, v in sorted(numbering.items())) + "\n"


def _types(naming: Naming) -> str:
    rows = []
    for kind in naming.kinds:
        words = [t for t in naming.types if t.kind == kind]
        cell = "、".join(f"`{t.word}`" for t in words)
        rows.append(f"| {kind} | {cell} |")
    status = "、".join(f"`{s}`" for s in naming.status)
    return "\n".join(["| 分类 | 类型词 |", "|---|---|", *rows, "", f"状态只能是 {status}。",
                      "客户项目里，项目类型资料清单的词也算类型词（勘察记录 的「勘察」）：project standard <类型> 列出。"]) + "\n"


def blocks(layout: Layout) -> dict[Path, dict[str, str]]:
    """AGENTS.md path → {block key → generated text}."""
    out: dict[Path, dict[str, str]] = {}
    for s in layout.scopes:
        if s.agents:
            out.setdefault(s.path / "AGENTS.md", {})["目录"] = _table(s)
    if layout.numbering_agents:
        out.setdefault(layout.numbering_agents / "AGENTS.md", {})["编号"] = _numbering(layout.numbering)
    if layout.naming.agents:
        out.setdefault(layout.naming.agents / "AGENTS.md", {})["类型"] = _types(layout.naming)
    return out


def render(text: str, wanted: dict[str, str]) -> tuple[str, list[str]]:
    """Replace each block's body; return the new text and the keys with no markers in `text`."""
    found: set[str] = set()

    def sub(m: re.Match) -> str:
        key = m.group(2)
        if key not in wanted:
            return m.group(0)
        found.add(key)
        return m.group(1) + wanted[key] + m.group(4)

    new = _BLOCK.sub(sub, text)
    return new, [k for k in wanted if k not in found]


def protected_differs(text: str) -> str | None:
    """Work/AGENTS.md's 「不改名的文件」 lists, by hand, the extensions `tidy rename` never renames (rules.PROTECTED_EXT)."""
    if "## 不改名的文件" not in text:
        return None
    section = text.split("## 不改名的文件", 1)[1].split("\n- ", 2)[1]
    listed = set(re.findall(r"`(\.[a-z]+)`", section))
    if listed == set(PROTECTED_EXT):
        return None
    return f"「不改名的文件」写的扩展名和 tidy 不同：多 {sorted(listed - PROTECTED_EXT)}，少 {sorted(PROTECTED_EXT - listed)}"


def check_agents(layout: Layout) -> tuple[list[Finding], dict[Path, str]]:
    """Findings for blocks that are missing or stale, and the new text of each stale file."""
    out, stale = [], {}
    for path, wanted in blocks(layout).items():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            out.append(Finding("error", str(path), "读不到"))
            continue
        new, missing = render(text, wanted)
        out += [Finding("error", str(path), f"没有 {BEGIN.format(key=k)} … {END} 标记") for k in missing]
        if differs := protected_differs(text):
            out.append(Finding("error", str(path), differs))
        if new != text:
            out.append(Finding("error", str(path), "生成的表格和 tidy.toml 不一致"))
            stale[path] = new
    return out, stale
