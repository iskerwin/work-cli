"""数智消防项目库的页面：资料索引、报价速览和链接。规则和 desk 的旧 kb 一致，区别是：

- 项目概览.md 归 project，这里不生成也不改。
- 链接只看公司文件夹里的；指向客户项目、历史报价和合同的断了只报告，不改。
- 没有生成标记的同名页、生成后手改过的页都不覆盖。
- 改动记入历史，可以撤销。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import KbError, guard, journal
from .config import Config, Library

MARK = "> 自动生成，不要手改"
GENERATED = MARK + "：由 `kb refresh` 每天重新生成。{what}"
CHECK = re.compile(r"\n<!-- kb:校验 ([0-9a-f]{16}) -->\n\Z")
OLD_VERSIONS, OVERVIEW = "旧版本", "项目概览.md"
ASSET_DIRS = frozenset({"images", "image", "img", "imgs", "assets", "attachments", "media"})
SKIP_DIRS = ("05_宣传推广/机器人", "05_宣传推广/智慧校园")
SKIP_EXT = frozenset({".exe", ".dmg", ".pkg", ".lic", ".msi"})
COLLAPSE = ("设备安装照片",)
SECRET = re.compile(r"密码|账号|授权码|口令")
FIRE = re.compile(r"消防|消火栓|喷淋|烟感|温感|消控|值守|履职")
PLAN = re.compile(r"方案")
CATEGORIES = [
    ("推广宣传", lambda r: r.startswith("05_宣传推广/") and not r.startswith("05_宣传推广/素材/")),
    ("素材", lambda r: r.startswith("05_宣传推广/素材/")),
    ("合同报价", lambda r: r.startswith("02_")),
    ("技术资料", lambda r: r.startswith(("03_", "04_"))),
    ("培训", lambda r: r.startswith("06_")),
    ("客户项目", lambda r: r.startswith("01_")),
    ("公司资质", lambda r: r.startswith("07_")),
]


@dataclass(frozen=True)
class Place:
    company: Path
    pages: Path
    library: Library | None  # 页面所在的库：历史和级别跟它走

    def holds(self, path: Path) -> bool:
        """跟完软链接还在公司文件夹（或页面目录）里。"""
        real = path.resolve()
        return real.is_relative_to(self.company) or real.is_relative_to(self.pages)


def place(cfg: Config, company: Path | None = None, pages: Path | None = None) -> Place | None:
    """配置里的 项目库；没有配置时为 None。"""
    v = cfg["项目库"]
    if not (company and pages):
        if not v:
            return None
        if not (v.get("公司目录") and v.get("目录")):
            raise KbError("配置有误：项目库 要有 公司目录 和 目录")
        company, pages = Path(v["公司目录"]).expanduser(), Path(v["目录"]).expanduser()
    company, pages = company.resolve(), pages.resolve()
    if guard.path_secret(company) or guard.path_secret(pages):
        raise KbError("项目库的路径疑似含凭据，不能用；先给文件夹改名")
    if not pages.is_dir() or not company.is_dir():
        raise KbError(f"找不到 {pages if company.is_dir() else company}")
    return Place(company, pages, next((x for x in cfg.libraries if x.owns(pages)), None))


# ── 资料索引 ──────────────────────────────────────────

@dataclass(frozen=True)
class Entry:
    path: Path
    rel: str
    count: int = 0


def not_material(name: str) -> bool:
    return name.startswith((".", "~$")) or name.lower() in ("agents.md", "claude.md", "icon\r", OVERVIEW) or name.endswith(".icloud")


def split_ext(name: str) -> tuple[str, str]:
    m = None if name.startswith(".") else re.match(r"(.+?)(\.[A-Za-z0-9]{1,8})$", name)
    return (m[1], m[2]) if m else (name, "")


def collect(company: Path, pages: Path) -> list[Entry]:
    out: list[Entry] = []
    for dirpath, dirs, files in os.walk(company):
        here = Path(dirpath)
        rel_dir = here.relative_to(company).as_posix()
        if here == company:
            dirs[:] = [d for d in dirs if re.match(r"\d\d_", d)]
        keep = []
        for d in sorted(dirs):
            rel = d if rel_dir == "." else f"{rel_dir}/{d}"
            if here / d == pages or not_material(d) or d == OLD_VERSIONS or d.lower() in ASSET_DIRS or rel in SKIP_DIRS or SECRET.search(d) or guard.path_secret(here / d) or (here / d).is_symlink():
                continue
            if d in COLLAPSE:
                out.append(Entry(here / d, rel, sum(len([f for f in fs if not not_material(f)]) for _, _, fs in os.walk(here / d))))
                continue
            keep.append(d)
        dirs[:] = keep
        if here == company:
            continue
        for f in sorted(files):
            if not (not_material(f) or SECRET.search(f) or split_ext(f)[1].lower() in SKIP_EXT or (here / f).is_symlink() or guard.path_secret(here / f)):
                out.append(Entry(here / f, f"{rel_dir}/{f}"))
    fire = {e.rel.split("/")[1] for e in out if e.rel.startswith("01_") and FIRE.search(e.rel)}
    return [e for e in out if not e.rel.startswith("01_") or e.rel.split("/")[1] in fire]


def _row(e: Entry, pages: Path) -> str:
    label = e.path.name + (f"/（{e.count} 个文件）" if e.count else "")
    day = date.fromtimestamp(e.path.stat().st_mtime).isoformat()
    return f"| [{label}](<{os.path.relpath(e.path, pages)}>) | {e.rel.rsplit('/', 1)[0]} | {day} |"


def index(company: Path, pages: Path) -> str:
    entries = collect(company, pages)
    lines = ["# 资料索引", "", GENERATED.format(what=f"新放进 `{company.name}/` 编号目录的资料第二天出现在这里。"), "", "| 类别 | 文件数 |", "|---|---|"]
    groups = {"方案": [e for e in entries if PLAN.search(e.path.name)]} | {name: [e for e in entries if rule(e.rel)] for name, rule in CATEGORIES}
    lines += [f"| [{k}](<#{k}>) | {len(v)} |" for k, v in groups.items()]
    head = ["| 文件 | 位置 | 修改日期 |", "|---|---|---|"]
    for name, group in groups.items():
        lines += ["", f"## {name}", ""]
        if name != "客户项目":
            lines += [*head, *(_row(e, pages) for e in group)]
            continue
        for project in sorted({e.rel.split("/")[1] for e in group}):
            lines += [f"### {project}", "", *head, *(_row(e, pages) for e in group if e.rel.split("/")[1] == project), ""]
    return "\n".join(lines).rstrip() + "\n"


# ── 报价速览 ──────────────────────────────────────────

PRICE_LISTS = [
    ("工程量底价清单", "02_合同模板与框架协议/报价", re.compile(r"工程量底价清单(_v[\d.]+)?$")),
    ("招商加盟费用清单", "02_合同模板与框架协议/报价", re.compile(r"招商加盟费用清单(_v[\d.]+)?$")),
]
COLUMNS = [("名称", ("产品名称", "设备名称", "名称")), ("型号", ("产品型号", "规格型号", "型号")), ("单位", ("单位",)), ("数量", ("数量",)), ("单价", ("单价（元）", "单价")),
           ("合价", ("合价（元）", "合价", "合计")), ("备注", ("备注说明", "备注"))]


def newest(folder: Path, pattern: re.Pattern) -> Path | None:
    found = [p for p in folder.glob("*.xlsx") if not p.is_symlink() and pattern.search(split_ext(p.name)[0]) and not p.name.startswith("~$")]
    return max(found, key=lambda p: _rank(split_ext(p.name)[0]), default=None)


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).replace("\n", " ").replace("|", "／").strip()


def sheet_table(ws) -> list[str]:
    rows = list(ws.iter_rows(values_only=True))
    at = next((i for i, r in enumerate(rows) if "序号" in map(_cell, r) and any("单价" in _cell(c) for c in r)), None)
    if at is None:
        return []
    head = [_cell(c) for c in rows[at]]
    cols = [(name, i) for name, keys in COLUMNS if (i := next((head.index(k) for k in keys if k in head), None)) is not None]
    out = ["| " + " | ".join(n for n, _ in cols) + " |", "|" + "---|" * len(cols)]
    for r in rows[at + 1:]:
        cells = [_cell(c) for c in r]
        if not any(cells):
            continue
        if cells[0].startswith(("甲", "乙")) or "授权代表" in cells[0]:
            break  # 签字栏
        values = [cells[i] if i < len(cells) else "" for _, i in cols]
        if cols and cols[0][0] == "名称" and not values[0]:  # 分节、小计和合计：名称写在别的列
            label = next((c for c in cells if c and c not in values), "")
            values[0] = f"**{label}**" if label else ""
        out.append("| " + " | ".join(values) + " |")
    return out


def prices(company: Path, pages: Path) -> str:
    from openpyxl import load_workbook

    lines = ["# 报价速览（内部）", "", GENERATED.format(what="数字以 Excel 为准，要改价格就改 Excel。"), "> 内部资料，含底价，不对外发送。", ""]
    for title, folder, pattern in PRICE_LISTS:
        src = newest(company / folder, pattern) if (company / folder).resolve().is_relative_to(company.resolve()) else None
        lines += [f"## {title}", ""]
        if src is None:
            lines += [f"在 `{folder}/` 里没找到。", ""]
            continue
        lines += [f"来源：[{src.name}](<{os.path.relpath(src, pages)}>)", ""]
        wb = load_workbook(src, data_only=True, read_only=True)
        for ws in wb.worksheets:
            if table := sheet_table(ws):
                lines += [f"### {ws.title}", "", *table, ""]
        wb.close()
    return "\n".join(lines).rstrip() + "\n"


PAGES = {"资料索引.md": index, "报价速览.md": prices}

# ── 链接 ──────────────────────────────────────────

LINK = re.compile(r"(?<!!)\[([^\]]*)\]\((<[^>]+>|[^)\s]+)\)")
_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
_FENCE = re.compile(r"\s*(?:>\s*)*(`{3,}|~{3,})")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.M)
_TAIL = re.compile(r"(?:_v\d+(?:\.\d+)*|_(?:19|20)\d{4}(?:\d{2})?)+$")
_VERSION = re.compile(r"_v(\d+(?:\.\d+)*)")
_DATE = re.compile(r"_((?:19|20)\d{4}(?:\d{2})?)(?=_|$)")


@dataclass(frozen=True)
class Link:
    page: Path
    line: int
    raw: str
    target: str
    anchor: str
    start: int  # raw 在页面文字里的位置
    end: int

    def resolve(self) -> Path:
        return (self.page.parent / self.target).resolve() if self.target else self.page


def slug(heading: str) -> str:
    """GitHub 的锚点写法：小写、去标点、空格变横线，中文保留。"""
    return re.sub(r"\s", "-", re.sub(r"[^\w\s\-]", "", heading.strip().lower()))


def read(page: Path) -> str:
    """原样读出：不转换换行，改一个链接不能动到别的字节。"""
    return page.read_bytes().decode("utf-8")


def links(page: Path, text: str | None = None) -> list[Link]:
    """页面里的本地链接，代码块和反引号里的示例不算。"""
    out, fence, at = [], "", 0
    for n, line in enumerate((read(page) if text is None else text).split("\n"), 1):
        start, at = at, at + len(line) + 1
        if m := _FENCE.match(line):
            if not fence:
                fence = m[1]
                continue
            if m[1].startswith(fence) and not line[m.end():].strip():
                fence = ""
                continue
        if fence:
            continue
        for m in LINK.finditer(_CODE.sub(lambda c: " " * len(c[0]), line)):  # 等长遮住，位置不变
            raw = m[2]
            inner = raw[1:-1] if raw.startswith("<") else raw
            if not re.match(r"^[a-z][a-z0-9+.\-]*:", inner, re.I):
                target, _, anchor = inner.partition("#")
                out.append(Link(page, n, raw, target, anchor, start + m.start(2), start + m.end(2)))
    return out


def problem(link: Link, made: dict[Path, str] | None = None) -> str | None:
    """断了的原因。made：这次会生成的页面内容，还没写到磁盘。"""
    p = link.resolve()
    text = (made or {}).get(p)
    if text is None and not p.exists():
        return "找不到文件"
    if link.anchor and p.suffix.lower() == ".md" and not has_heading(p, link.anchor, text):
        return f"找不到标题 #{link.anchor}"
    return None


def has_heading(page: Path, anchor: str, text: str | None = None) -> bool:
    try:
        return anchor in {slug(h) for h in _HEADING.findall((read(page) if text is None else text).replace("\r", ""))}
    except (OSError, UnicodeDecodeError):
        return False


_PAST = re.compile(r"旧版本|历史|归档|存档|往年")
_SIGNED = re.compile(r"已签|签署|签订|签字|盖章|双签|扫描")
_CONTRACT = re.compile(r"合同|协议")


def settled(path: Path, company: Path) -> bool:
    """客户项目、历史报价、合同和已签文件：当时引用的就是那一版，断了只报告。公司在用的底价清单（PRICE_LISTS）照常换新版。"""
    rel = Path(os.path.normpath(path))
    rel = rel.relative_to(company) if rel.is_relative_to(company) else rel
    if rel.parts[:1] and rel.parts[0].startswith("01_") or _PAST.search(str(rel)) or _SIGNED.search(str(rel)) or _CONTRACT.search(rel.name):
        return True
    stem = split_ext(rel.name)[0]
    return "报价" in str(rel) and not any(rel.parent == Path(folder) and pattern.search(stem) for _, folder, pattern in PRICE_LISTS)


def _rank(stem: str) -> tuple:
    v, d = _VERSION.search(stem), _DATE.findall(stem)
    return (tuple(int(x) for x in v[1].split(".")) if v else (), d[-1] if d else "")


def moves():
    """按时间合并旧数据库、tidy 和 project 独立记录，只取实际执行的移动。"""
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    db = base / "tidy/state.db"
    if db.is_file():
        try:
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as con:
                yield from con.execute("SELECT src, dst FROM journal ORDER BY id").fetchall()
        except sqlite3.Error:
            pass
    events = []
    roots = [Path(os.environ.get("TIDY_STATE") or base / "tidy-cli"),
             Path(os.environ.get("PROJECT_STATE") or Path.home() / ".local/state/project")]
    for root in roots:
        for file in (root / "history").glob("*/op.json"):
            try:
                op = json.loads(file.read_text(encoding="utf-8"))
                if op["status"] not in ("完成", "部分完成", "已撤销", "中断", "部分撤销"):
                    continue
                steps = [s for s in op["steps"] if s["kind"] == "move"]
                if root == roots[1] and op["status"] != "完成":
                    continue
                for step in steps:
                    if root == roots[1] or step.get("state") in ("完成", "已撤销"):
                        events.append((op["time"], step["source"], step["path"]))
                for step in reversed(steps):
                    if step.get("state") == "已撤销":
                        src, dst = step["back"]
                        events.append((step["back_at"], src, dst))
            except (ValueError, OSError, TypeError, AttributeError, KeyError):
                continue
    for _, src, dst in sorted((e for e in events if all(isinstance(v, str) and v for v in e)), key=lambda e: e[0]):
        if Path(src).is_absolute() and Path(dst).is_absolute():
            yield src, dst


def followed(path: Path) -> Path | None:
    """只读历史，缺少工具或记录时仍可按文件名找接替版本。"""
    start = p = str(path.resolve())
    for src, dst in moves():
        s = str(Path(src).resolve())
        if p == s or p.startswith(s + "/"):
            p = str(Path(dst).resolve()) + p[len(s):]
    return Path(p) if p != start else None


def successor(missing: Path, inside=lambda _: True) -> Path | None:
    """接替它的文件：工具移到的新位置，或同目录里同名的更新版本。inside 不认的位置连在不在都不看。"""
    moved = followed(missing)
    if not inside(moved or missing):
        return None
    if moved is not None and moved.exists():
        return moved
    missing = moved or missing
    if not missing.parent.is_dir():
        return None
    stem, ext = split_ext(missing.name)
    base = _TAIL.sub("", stem)
    found = [p for p in missing.parent.iterdir() if p.is_file() and p.name != missing.name and split_ext(p.name)[1].lower() == ext.lower() and _TAIL.sub("", split_ext(p.name)[0]) == base]
    if not found:
        return None
    best = max(found, key=lambda p: _rank(split_ext(p.name)[0]))
    retired = (missing.parent / OLD_VERSIONS / missing.name).exists()
    return best if retired or _rank(split_ext(best.name)[0]) > _rank(stem) else None


# ── 检查和刷新 ──────────────────────────────────────

def seal(text: str) -> str:
    """生成的页面末尾带校验：对不上说明有人手改过。"""
    return text + f"\n<!-- kb:校验 {hashlib.sha256(text.encode()).hexdigest()[:16]} -->\n"


def _edited(text: str) -> str:
    """为什么不能覆盖；可以时为空。旧 kb 生成的页没有校验，认标记。"""
    if MARK not in text:
        return "不是生成的，没有覆盖"
    m = CHECK.search(text)
    if m and hashlib.sha256(text[:m.start()].encode()).hexdigest()[:16] != m[1]:
        return "生成后手改过，没有覆盖；改动移到别的页面后删掉它再运行"
    return ""


def _relink(at: Place, link: Link, made: dict[Path, str]) -> tuple[Path | None, str]:
    """→ (能安全改到的文件, 问题)。没有问题时都为空。"""
    name = guard.shown(link.target) + (f"#{link.anchor}" if link.anchor and not guard.path_secret(link.anchor) else "")
    if not at.holds(link.resolve()):
        return None, f"指向公司文件夹外，没有检查：{name}"
    if (why := problem(link, made)) is None:
        return None, ""
    new = successor(link.resolve(), at.holds) if why == "找不到文件" else None
    if new is None or not at.holds(new) or guard.path_secret(new):
        return None, f"{why}：{name}"
    if any(settled(p, at.company) for p in (link.page.parent / link.target, link.resolve(), new, new.resolve())):
        return None, f"{why}：{name}；属于客户项目、历史报价或合同，没有改，可能是 {new.name}"
    if link.anchor and not (new.suffix.lower() == ".md" and has_heading(new, link.anchor)):
        return None, f"{why}：{name}；{new.name} 里没有这个标题，没有改"
    return new, ""


def plan(at: Place) -> tuple[journal.Plan, list[str], list[str]]:
    """→ (要写的, 改动说明, 问题)。只看不写。"""
    job = journal.Plan("刷新项目库页面", at.library or Library("项目库", at.pages), "机密")
    job.root = at.pages
    changes, problems, made = [], [], {}
    for name, build in PAGES.items():
        page = at.pages / name
        try:
            text = seal(build(at.company, at.pages))
            seen = journal.file_hash(page)
            now = page.read_text(encoding="utf-8") if page.is_file() else None
            if now is not None and (why := _edited(now)):
                problems.append(f"{name} {why}")
                continue
            made[page] = text
            if now != text:
                job.write(page, text, seen=seen)
                changes.append(f"重新生成 {name}")
        except Exception as e:  # noqa: BLE001 -- 一份清单打不开不能挡住链接检查
            problems.append(f"{name} 生成失败：{e if isinstance(e, KbError) else type(e).__name__}")
    for page in sorted(at.pages.glob("*.md")):
        if page.name in (OVERVIEW, *PAGES) or page.is_symlink() or guard.path_secret(page):
            continue
        try:
            seen, text = journal.file_hash(page), read(page)
        except (OSError, UnicodeDecodeError):
            problems.append(f"{page.name} 读不了")
            continue
        fixed, parts, end = [], [], 0
        for link in links(page, text):
            new, why = _relink(at, link, made)
            if why:
                problems.append(f"{page.name}:{link.line} {why}")
            if new is None:
                continue
            target = os.path.relpath(new, page.parent.resolve()) + (f"#{link.anchor}" if link.anchor else "")
            parts += [text[end:link.start], f"<{target}>"]
            end = link.end
            fixed.append(f"{page.name}:{link.line} 链接改到 {new.name}")
        text = "".join([*parts, text[end:]])
        if fixed:
            try:
                job.write(page, text, seen=seen)
                changes += fixed
            except KbError:
                problems.append(f"{page.name} 疑似含凭据，没有改它的链接")
    return job, changes, problems


def refresh(at: Place, write: bool) -> tuple[list[str], list[str], str]:
    """→ (改动, 问题, 历史编号)。write 为假时只报告；为真时直接写，只有每日任务这样用。"""
    job, changes, problems = plan(at)
    done = journal.apply(job) if write and job.steps else ""
    return changes if write else [f"待更新：{c}" for c in changes], problems, done


def notify(title: str, message: str) -> None:
    if os.environ.get("KB_NOTIFY_OFF"):
        return
    script = ["on run argv", "display notification (item 1 of argv) with title (item 2 of argv)", "end run"]
    subprocess.run(["osascript", *(a for line in script for a in ("-e", line)), message, title], check=False, capture_output=True)
