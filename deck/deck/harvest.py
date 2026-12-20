"""`deck harvest`: take what a finished ppt-master deck left in ~/Outputs into a company's folders in Work.

A task folder holds one or more ppt-master projects (one per edition of the deck). For the edition picked, the
newest export goes beside the company's other decks, the images its slides use and the prompts that made them go
into 素材, and the product sheets it was built from go into 设备彩页, named by model. Anything identical already in
the company is left out. Nothing is moved: the Outputs folder stays as it was, and the copies are logged as files a
tool wrote, so `deck undo` removes them while unchanged.

What the deck says (specs, functions, talking points) is drafted by a model as edits to the company's 项目库 pages,
each marked 已核实 or 待确认 with its source, and written to knowledge.md for review; no page is changed.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .common import created
from .core import ops
from .core.ops import Op
from . import names, planner

STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "deck/harvests.tsv"
SHEETS = Path("03_技术资料/设备彩页")
ASSETS = Path("05_宣传推广/素材")
PROMPTS = re.compile(r"提示词")
MODEL_NO = re.compile(r"[A-Z]{2,}[A-Z0-9]*(?:-[A-Z0-9]+)+")  # DH-IVSS508-V2, CTG-1021
LEADING_NO = re.compile(r"^\d+[_\-. ]+")  # the 0_, 12_ a brochure pack numbers its sheets with
TEXT_LIMIT = 15_000  # characters of one source shown to the model
TOTAL_LIMIT = 150_000


@dataclass(frozen=True)
class Edition:
    project: Path  # the ppt-master project folder
    title: str
    export: Path  # its newest .pptx
    pdf: Path | None


@dataclass(frozen=True)
class Item:
    kind: str  # copy (from Outputs) | move (a file already in Work, to 旧版本/)
    src: Path
    dst: Path
    reason: str


def _files(d: Path, pattern: str = "*") -> list[Path]:
    return sorted(p for p in d.glob(pattern) if p.is_file() and not p.name.startswith(".")) if d.is_dir() else []


def _newest(paths: list[Path]) -> Path | None:
    return max(paths, key=lambda p: p.stat().st_mtime, default=None)


def title_of(project: Path) -> str:
    """The deck's title from ppt-master's design_spec.md (`# <title> - Design Spec`), else the folder's name."""
    spec = project / "design_spec.md"
    if spec.is_file():
        for line in spec.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                return re.sub(r"\s*-\s*Design Spec\s*$", "", line[2:]).strip() or project.name
    return project.name


def editions(task: Path) -> list[Edition]:
    """The ppt-master projects under `task` that have an export, newest export first."""
    found = []
    for exports in task.rglob("exports"):
        project = exports.parent
        if not exports.is_dir() or not (project / "svg_output").is_dir():
            continue
        if export := _newest(_files(exports, "*.pptx")):
            found.append(Edition(project, title_of(project), export, _newest(_files(exports, "*.pdf"))))
    return sorted(found, key=lambda e: e.export.stat().st_mtime, reverse=True)


def used_images(project: Path) -> list[Path]:
    """The pictures in images/ that some slide refers to by name."""
    slides = " ".join(p.read_text(encoding="utf-8", errors="ignore") for p in _files(project / "svg_output", "*.svg"))
    return [p for p in _files(project / "images") if p.name in slides]


def sheet_name(name: str) -> str | None:
    """`3_8口PoE交换机DH-S4100-8GT2GT-110.pdf` → `DH-S4100-8GT2GT-110_8口PoE交换机_产品单页.pdf`; None without a
    model number in the name."""
    stem, ext = names.split_ext(name)
    m = MODEL_NO.search(stem)
    if not m:
        return None
    rest = LEADING_NO.sub("", (stem[: m.start()] + stem[m.end() :]).strip("_- "))
    rest = re.sub(r"产品单页|彩页", "", rest).strip("_- ")
    return names.file_name("_".join(filter(None, [m.group(), rest, "产品单页"])) + ext.lower())


def company_of(dest: Path) -> Path | None:
    """The company folder (`名称｜Code`) `dest` is in."""
    return next((p for p in [dest, *dest.parents] if "｜" in p.name), None)


@dataclass
class Harvest:
    items: list[Item]
    asks: list[tuple[Path, str]]  # what needs the user: files that are neither the deck nor its assets, clashes
    present: dict[Path, Path]  # what Work has already, byte for byte: source → the copy there


def build(edition: Edition, task: Path, dest: Path, topic: str) -> Harvest:
    """What to copy where."""
    company = company_of(dest)
    if company is None:
        raise ValueError(f"{dest} 不在某家公司（名称｜Code）的文件夹里")
    items: list[Item] = []
    asks: list[tuple[Path, str]] = []

    decks = [p for p in (edition.export, edition.pdf) if p]
    present = planner.duplicates(decks, [company])
    for src in [p for p in decks if p not in present]:
        target = dest / names.file_name(edition.title + src.suffix.lower(), category_tags=company.name == "中健中科｜ZJZK")
        if not target.exists():
            items.append(Item("copy", src, target, "成品"))
        elif planner.same_bytes(src, target):
            continue
        elif moves := planner.as_new_version(src, target):
            old, new = moves
            items += [Item("move", old.src, old.dst, "旧版本"), Item("copy", src, new.dst, "成品新版本")]
        else:
            asks.append((src, f"{target.name} 已存在，新旧版本的名字也都被占了"))

    wanted: list[tuple[Path, Path, str]] = []
    for src in _files(edition.project / "sources", "*.pdf"):
        name = sheet_name(src.name)
        if name is None:
            asks.append((src, "资料里的 PDF 名字没有型号，放哪里、叫什么？"))
        else:
            wanted.append((src, company / SHEETS / topic / name, "产品单页"))
    wanted += [(src, company / ASSETS / topic / names.file_name(src.name), "素材") for src in used_images(edition.project)]
    wanted += [(src, company / ASSETS / topic / src.name, "生图提示词") for src in _files(task, "*.md") if PROMPTS.search(src.name)]

    twins = planner.duplicates([s for s, _, _ in wanted], [company])
    present.update({s: t for s, t in twins.items() if company in t.parents})
    taken: dict[Path, Path] = {}
    for src, target, reason in wanted:
        if src in twins:
            continue  # the same bytes are in the company already (or another source here is kept instead)
        if target.exists() or target in taken:
            other = taken.get(target, target)
            asks.append((src, f"和 {other.name} 同名但内容不同，要换个名字区分"))
            continue
        taken[target] = src
        items.append(Item("copy", src, target, reason))

    drafts = [p for p in _files(task) if not PROMPTS.search(p.name)]
    in_work = {s: t for s, t in planner.duplicates(drafts, [company]).items() if company in t.parents}
    present.update(in_work)
    asks += [(src, "工作底稿：要不要放进 03_技术资料/？") for src in drafts if src not in in_work]
    return Harvest(items, asks, present)


def write(out: Path, h: Harvest) -> Path:
    plan = out / "harvest.tsv"
    with plan.open("w", encoding="utf-8") as f:
        f.write("# 删掉不想要的行，或直接改 dst 列，然后运行：deck harvest <本文件>\n")
        f.writelines(f"{i.kind}\t{i.src}\t{i.dst}\t{i.reason}\n" for i in h.items)
        f.writelines(f"# 已在 Work：{src.name} = {twin}\n" for src, twin in h.present.items())
    with (out / "ask.tsv").open("w", encoding="utf-8") as f:
        f.write("# 要你决定：src、问题\n")
        f.writelines(f"{src}\t{q}\n" for src, q in h.asks)
    return plan


def read(plan: Path) -> list[Item]:
    items = []
    for line in plan.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            kind, src, dst, *reason = line.split("\t")
            items.append(Item(kind, Path(src), Path(dst), reason[0] if reason else ""))
    return items


def apply(items: list[Item], log: Path) -> list[tuple[Path, str]]:
    """Make the folders, move old versions aside, then copy; nothing is overwritten. Return what was skipped."""
    made: set[Path] = set()
    first: list[Op] = []
    for i in items:
        missing = [p for p in [i.dst.parent, *i.dst.parent.parents] if not p.exists() and p not in made]
        for p in reversed(missing):
            first.append(Op("mkdir", p, p))
            made.add(p)
    first += [Op("move", i.src, i.dst) for i in items if i.kind == "move"]
    skipped = ops.apply(first, log)
    for i in items:
        if i.kind != "copy":
            continue
        if not i.src.is_file():
            skipped.append((i.src, "源文件已不在"))
        elif i.dst.exists():
            skipped.append((i.src, f"目标已存在：{i.dst}"))
        elif not i.dst.parent.is_dir():
            skipped.append((i.src, f"目标文件夹不在：{i.dst.parent}"))
        else:
            try:
                with i.src.open("rb") as source, i.dst.open("xb") as dest:
                    shutil.copyfileobj(source, dest)
            except FileExistsError:
                skipped.append((i.src, f"目标已存在：{i.dst}"))
                continue
            shutil.copystat(i.src, i.dst)
            created(i.dst, log)
    return skipped


def record(task: Path, project: Path, log: Path, state: Path | None = None) -> None:
    state = state or STATE
    state.parent.mkdir(parents=True, exist_ok=True)
    with state.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M}\t{task}\t{project}\t{log}\n")


# ── the 项目库 draft ─────────────────────────────────────────────

KNOWLEDGE_SCHEMA = {  # strict structured output, like plan.ANSWER_SCHEMA
    "type": "object",
    "properties": {"edits": {"type": "array", "items": {
        "type": "object",
        "properties": {k: {"type": "string"} for k in ("page", "section", "text", "source", "status")},
        "required": ["page", "section", "text", "source", "status"],
        "additionalProperties": False,
    }}},
    "required": ["edits"],
    "additionalProperties": False,
}


def _excerpt(p: Path) -> str:
    text = p.read_text(encoding="utf-8", errors="ignore")
    return text if len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT] + "\n…（以下略）"


def sources(edition: Edition, task: Path) -> list[Path]:
    """What the deck says and was built from: its speaker notes, the sources ppt-master read (as markdown) and the
    task's own notes."""
    notes = edition.project / "notes"
    said = [notes / "total.md"] if (notes / "total.md").is_file() else _files(notes, "*.md")
    read_in = _files(edition.project / "sources", "*.md")
    own = [p for p in _files(task, "*.md") if not PROMPTS.search(p.name)]
    return said + read_in + own


def kb_pages(company: Path) -> list[Path]:
    """The hand-written pages of the company's 项目库 (`00_…`), with its AGENTS.md first."""
    MARK = "> 自动生成，不要手改"

    kb = next((d for d in sorted(company.glob("00_*")) if d.is_dir()), None)
    if kb is None:
        return []
    pages = [p for p in _files(kb, "*.md") if MARK not in p.read_text(encoding="utf-8")]
    return sorted(pages, key=lambda p: p.name != "AGENTS.md")


def prompt(edition: Edition, task: Path, company: Path) -> str:
    parts = [
        f"下面是一份刚做完的 PPT《{edition.title}》的讲稿和它依据的资料，以及公司项目库现在的页面。",
        "请找出资料里值得进项目库、而项目库还没有的内容：设备型号和参数、功能、指标和数据、方案做法、讲解口径和常见问答。",
        "规则：",
        "- 只写资料里明确写着的事实，不推断、不补数字；价格不写。",
        "- 每条改动写明放进哪一页（page，用页面文件名）、哪一节（section，已有标题或新标题）、要加的 Markdown 文字（text）、出自哪份资料（source，文件名）。",
        "- status 只填「已核实」或「待确认」：来自厂家彩页、已审核资料的是已核实；来自工作底稿、讲稿推测、表里统一按假设填写的，是待确认。",
        "- 和项目库现有说法矛盾的，不改原文，page 写 待确认.md，text 写清两处各怎么说。",
        "- 遵守项目库 AGENTS.md 的单一来源规则：型号和版本只写进产品体系，其他页链接过去。",
        "",
    ]
    budget = TOTAL_LIMIT
    for label, paths in (("项目库页面", kb_pages(company)), ("PPT 资料", sources(edition, task))):
        for p in paths:
            text = _excerpt(p)
            if len(text) > budget:
                parts.append(f"（{label}：{p.name} 等因篇幅略去）")
                break
            budget -= len(text)
            parts += [f"===== {label}：{p.name} =====", text, ""]
    return "\n".join(parts)


def draft(edition: Edition, task: Path, company: Path, model: str) -> list[dict]:
    answer = planner.structured(prompt(edition, task, company), KNOWLEDGE_SCHEMA, model)
    edits = answer.get("edits")
    return [e for e in edits if isinstance(e, dict)] if isinstance(edits, list) else []


def write_draft(out: Path, edition: Edition, edits: list[dict]) -> Path:
    lines = [f"# 项目库改动草稿：{edition.title}", "",
             "> 只是草稿，没有改任何页面。逐条看过、改对了，再写进项目库；「待确认」的先进 待确认.md。", ""]
    by_page: dict[str, list[dict]] = {}
    for e in edits:
        by_page.setdefault(str(e.get("page", "")) or "（未指明页面）", []).append(e)
    for page, rows in by_page.items():
        lines += [f"## {page}", ""]
        for e in rows:
            lines += [f"### {e.get('section', '')}（{e.get('status', '')}，出自 {e.get('source', '')}）", "",
                      str(e.get("text", "")).strip(), ""]
    if not edits:
        lines.append("（模型没有找到要补的内容）")
    path = out / "knowledge.md"
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path
