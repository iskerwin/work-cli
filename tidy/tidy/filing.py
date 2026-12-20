"""归位：收件箱（下载、桌面）和根目录散落的文件该放哪里。只用本地规则；拿不准、跨公司、像是放错的一律提问，不替用户选。

方案存在 tidy 自己的记录里，编号固定：执行了一部分，剩下的编号不变。"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import TidyError, config, dupes, journal, junk, learn, names, paths, protect, store
from .config import OLD_VERSIONS, Config, Scope, key

MAC_INSTALLER = frozenset({".dmg", ".pkg", ".xip"})
WIN_INSTALLER = frozenset({".exe", ".msi"})
ARCHIVE = frozenset({".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"})
INSTALLER_ZIP = re.compile(r"(portable|setup|installer)(?![a-z])", re.I)
SCREENSHOT = re.compile(r"^(截屏|屏幕快照|Screenshot|Screen Shot|CleanShot)")
_SHOT_MONTH = re.compile(r"((?:19|20)\d{2})-?(0[1-9]|1[0-2])-?(?:0[1-9]|[12]\d|3[01])(?!\d)")
MOVE, CLEAN = "归位", "清理"


@dataclass
class Found:
    moves: list[journal.Item] = field(default_factory=list)
    clean: list[journal.Item] = field(default_factory=list)
    asks: list[tuple[Path, str, Path | None]] = field(default_factory=list)
    notes: list[tuple[Path, str]] = field(default_factory=list)
    looked: int = 0


def quarantine(p: Path) -> Path:
    """隔离区里的位置：在 tidy 的状态目录里，同一卷，不是废纸篓。"""
    base = store.private_dir(config.state_dir() / "quarantine")
    return (paths.real_dir(base) or base) / date.today().isoformat() / f"{time.time_ns():x}" / p.name


def month(p: Path) -> str:
    """截图的月份：名字里的日期，没有就看修改时间。"""
    m = _SHOT_MONTH.search(p.name)
    return f"{m[1]}-{m[2]}" if m else time.strftime("%Y-%m", time.localtime(os.lstat(p).st_mtime))


def analyze(cfg: Config, scopes: list[Scope], since: float | None) -> Found:
    protect.allow_scopes(cfg, scopes)
    out = Found()
    quiet = store.kept("place")
    boxes = [s for s in scopes if s.kind == "inbox"]
    fresh: list[Path] = []
    for s in boxes:
        for p in protect.entries(s.path):
            if cfg.of(p) != s and cfg.of(p) is not None and p == cfg.of(p).path:
                continue  # 里面套着另一个范围
            out.looked += 1
            if store.ident(p) not in quiet:
                fresh.append(p)
    twins = _twins(cfg, [p for p in fresh if p.is_file()])
    now = time.time()
    for p in fresh:
        try:
            _inbox(cfg, p, now, twins, out)
        except (OSError, TidyError) as e:
            out.notes.append((p, f"读不了：{getattr(e, 'strerror', None) or e}"))
    for s in scopes:
        if s.kind != "inbox":
            _filed(cfg, s, since, now, quiet, out)
    return out


def _twins(cfg: Config, box: list[Path]) -> dict[Path, Path]:
    """收件箱里内容和别处相同的：多出来的那份 → 留下的那份。归档过的优先留，其次名字最干净的。"""
    box = [p for p in box if not protect.guard(cfg, p) and not protect.business(cfg, p)]
    sizes = {os.lstat(p).st_size for p in box}
    filed = [p for p in dupes.files(cfg.filed(), cfg)[0] if os.lstat(p).st_size in sizes] if box else []
    inbox = set(box)
    out = {}
    for g in dupes.identical([*box, *filed])[0]:
        rank = sorted(g, key=lambda p: (p in inbox, names.plain_stem(p.stem) != p.stem, len(p.name), p.name))
        out |= {p: rank[0] for p in rank[1:] if p in inbox}
    return out


def _inbox(cfg: Config, p: Path, now: float, twins: dict[Path, Path], out: Found) -> None:
    partial = p.suffix.lower() in junk.PARTIAL
    # 空文件夹和没下载完的先看，它们过不了「下载完整」这类检查
    if got := protect.guard(cfg, p):
        out.notes.append((p, str(got)))
        return
    if partial and not junk.stale(p, now):
        out.notes.append((p, "还在下载或刚停下，先不管"))
        return
    if p.name.startswith(junk.LOCK) and not junk.stale(p, now):
        return
    if why := junk.leftover(p, True, now):
        _clean(p, why, out, {"leftover": why, "inbox": True})
        return
    if p.is_file() and p.suffix.lower() in MAC_INSTALLER:
        _clean(p, "Mac 安装包，装好就不用留", out, {"installer": True})
        return
    if p in twins:
        _clean(p, f"和 {short(cfg, twins[p])} 内容完全相同", out, {"twin": str(twins[p])})
        return
    ext, shots = p.suffix.lower(), cfg.places["screenshots"]
    installers = cfg.places["installers"]
    if p.is_file() and (ext in WIN_INSTALLER or (ext in ARCHIVE and INSTALLER_ZIP.search(p.stem))):
        out.asks.append((p, "Windows 或便携版安装包，要长期留吗？", installers / p.name if installers.is_dir() else None))
    elif p.is_file() and SCREENSHOT.match(protect.nfc(p.name)) and shots.is_dir():
        _place(cfg, p, shots / month(p) / p.name, "截图按月归档", out)
    elif isinstance(hit := learn.match(cfg, p.name), tuple):
        _place(cfg, p, hit[1] / p.name, f"规则「{hit[0]}」", out)
    elif hit:
        out.asks.append((p, f"几条规则说法不一（{'、'.join(f.name for f in hit)}），放哪里？", None))
    else:
        out.asks.append((p, *classify(cfg, p)))


def _clean(p: Path, why: str, out: Found, basis: dict) -> None:
    it = journal.moving(p, Path("隔离区") / p.name, note=why)
    it.basis = basis
    out.clean.append(it)


def unfounded(p: Path, basis: dict, leaving: list[Path]) -> str:
    """清理 p 的依据现在为什么站不住；还成立是空的。leaving 是这一次要移到隔离区的全部文件。"""
    if "twin" in basis:
        keep = Path(basis["twin"])
        if any(keep == x or keep.is_relative_to(x) for x in leaving):
            return f"要留下的那份也在这次移走的里面：{keep}"
        return f"要留下的那份{why}：{keep}" if (why := paths.not_twin(p, keep)) else ""
    if "leftover" in basis:
        return "" if junk.leftover(p, basis["inbox"], time.time()) == basis["leftover"] else f"清理的依据不再成立（{basis['leftover']}）"
    if basis.get("installer"):
        return ""
    return "方案里没有记下清理的依据，用 --new 重新分析"


def _place(cfg: Config, p: Path, dst: Path, why: str, out: Found) -> None:
    if bad := target(cfg, p, dst):
        out.asks.append((p, f"{why}，但{bad}", None))
    elif any(key(str(i.dst)) == key(str(dst)) for i in out.moves):
        out.asks.append((p, f"{why}，但这次还有另一个文件也要放到这个名字", None))
    else:
        out.moves.append(journal.moving(p, dst, note=why))


def target(cfg: Config, src: Path, dst: Path) -> str:
    """dst 为什么不行；可以是空的。目标要在归档范围或截图、安装包目录里，不经过软链接，不是别的工具管的地方。"""
    if ".." in dst.parts or not dst.is_absolute():
        return "目标路径不对"
    places = [p for p in cfg.places.values() if dst.is_relative_to(p)]
    s = cfg.of(dst)
    if not places and (s is None or s.kind == "inbox"):
        return "目标不在归档范围里"
    base = places[0] if places else s.path
    d = dst.parent
    while not paths.lexists(d):
        d = d.parent
    if not (d == base or d.is_relative_to(base)) and paths.lexists(base):
        return "目标不在归档范围里"
    if d.is_dir() and paths.real_dir(d) != d:
        return "目标路径经过了软链接"
    if not d.is_dir():
        return f"{d.name} 不是目录"
    if got := protect.zone(cfg, d):
        return f"目标不能放：{got}"
    if not places:
        if cfg.skipped(dst):
            return "目标是设置里写明不碰的地方"
        if any(protect.secret(n) or n.startswith(".") or "报销" in protect.nfc(n) or protect.KB.match(protect.nfc(n)) for n in dst.relative_to(d).parts):
            return "目标是别的工具管的地方"
    if src.is_dir() and dst.is_relative_to(src):
        return "不能移到自己里面"
    if paths.lexists(dst) and store.ident(dst) != store.ident(src):
        return f"{dst.parent.name}/ 里已有同名文件"
    if not paths.same_volume(src, dst):
        return "目标在另一个卷上（跨卷不移动）"
    return ""


def companies(cfg: Config) -> dict[str, tuple[Path, list[str]]]:
    """工作范围里的公司：目录名 → (目录, 称呼)。归档不算公司。"""
    return {top.name: (top, protect.aliases(top.name)) for s in cfg.filed() if s.kind == "work" for top in protect.entries(s.path)
            if top.is_dir() and not protect.nfc(top.name).startswith("归档")}


def named(cfg: Config, name: str) -> list[str]:
    """名字里提到哪几家公司。"""
    name = key(name)
    hit = lambda a: re.search(rf"(?<![a-z]){re.escape(key(a))}(?![a-z])", name) if a.isascii() else key(a) in name  # noqa: E731
    return [top for top, (_, al) in companies(cfg).items() if any(hit(a) for a in al)]


def projects(cfg: Config, name: str) -> list[Path]:
    """名字里提到的客户项目：目录名（城市_项目）去掉城市后的部分，三个字以上。"""
    out, name = [], key(name)
    for top, _ in companies(cfg).values():
        for group in protect.entries(top):
            if group.is_dir() and group.name.startswith(protect.PROJECTS):
                for p in protect.entries(group):
                    words = [w for w in protect.nfc(p.name).split("_") if len(w) >= 3 and not w.isdigit()]
                    if p.is_dir() and any(key(w) in name for w in words):
                        out.append(p)
    return out


def classify(cfg: Config, p: Path) -> tuple[str, Path | None]:
    """没有明确规则的：能看出大概就给个建议位置，但一律是提问。"""
    tops, found = named(cfg, p.name), projects(cfg, p.name)
    owners = {protect.company(cfg, x) for x in found} | set(tops)
    if len(owners) > 1:
        return f"牵涉几家公司（{'、'.join(sorted(owners))}），归哪边？", None
    if len(found) > 1:
        return f"像几个项目的资料（{'、'.join(x.name for x in found)}），归哪个？", None
    if found:
        return f"像项目「{found[0].name}」的资料，放进去吗？（要登记资料、管版本的用 project add）", found[0] / p.name
    for rule in cfg.suggest:
        if rule.matches(protect.nfc(p.name)) and (s := cfg.scopes.get(rule.scope)) and (s.path / rule.to).is_dir():
            return f"像是放在 {rule.to} 的，对吗？", s.path / rule.to / p.name
    if tops:
        return f"提到了{protect.aliases(tops[0])[0]}，看不出放在哪个目录", None
    if p.is_dir():
        return "整个文件夹要放哪里？", None
    if p.suffix.lower() in ARCHIVE:
        return "压缩包，还没有解压；要留的话放哪里？", None
    return "看不出归属，放哪里？", None


def _filed(cfg: Config, s: Scope, since: float | None, now: float, quiet: set, out: Found) -> None:
    """归档范围：根目录散落的、放错公司的、锁文件。"""
    tops = companies(cfg) if s.kind == "work" else {}
    for d, dirs, files in os.walk(s.path):
        here = Path(d)
        dirs[:] = sorted(x for x in dirs if not protect.skip_entry(x) and not protect.is_package(Path(x)) and not (here / x).is_symlink() and not cfg.skipped(here / x)
                         and not protect.secret(x) and "报销" not in protect.nfc(x) and not protect.KB.match(protect.nfc(x)) and not protect.dev_folder(here / x))
        for n in sorted(files):
            p = here / n
            if protect.skip_entry(n) or p.is_symlink() or cfg.skipped(p) or store.ident(p) in quiet:
                continue
            loose = here == s.path and s.kind != "custom"
            if not loose and since is not None and os.lstat(p).st_ctime <= since:
                continue
            out.looked += 1
            if n.startswith(junk.LOCK):
                if (why := junk.leftover(p, False, now)) and not protect.guard(cfg, p):
                    _clean(p, why, out, {"leftover": why, "inbox": False})
                continue
            got = protect.guard(cfg, p)
            if got and (got.hard or loose):
                if loose:
                    out.notes.append((p, str(got)))
                continue
            if loose:
                out.asks.append((p, "散落在根目录：" + (c := classify(cfg, p))[0], c[1]))
                continue
            mine = protect.company(cfg, p)
            if mine not in tops or OLD_VERSIONS in p.parts:
                continue
            others = named(cfg, n)
            if others and mine not in others:
                out.asks.append((p, f"在「{mine}」里，名字却写着「{'、'.join(others)}」，是不是放错了公司？", None))


def short(cfg: Config, p: Path) -> str:
    s = cfg.of(p)
    return f"{s.title}/{s.rel(p)}" if s else str(p)



# ── 方案 ──────────────────────────────────────────

@dataclass(frozen=True)
class Row:
    n: int
    kind: str
    src: Path
    dst: Path
    reason: str
    was: dict  # 预览时的样子；清理的还有依据（basis）
    status: str


def save(cfg: Config, scopes: list[Scope], found: Found) -> None:
    """存成当前方案：归位在前、清理在后，从 1 编号。旧方案没执行的由新的代替。"""
    names_ = json.dumps(sorted(str(s.path) for s in scopes), ensure_ascii=False)
    with store.write() as con:
        con.execute("DELETE FROM plan")
        for n, (kind, it) in enumerate([*((MOVE, i) for i in found.moves), *((CLEAN, i) for i in found.clean)], 1):
            con.execute("INSERT INTO plan (n, kind, src, dst, reason, fp) VALUES (?, ?, ?, ?, ?, ?)",
                        (n, kind, str(it.src), "" if kind == CLEAN else str(it.dst), it.note,
                         json.dumps(it.moves[0].was | ({"basis": it.basis} if kind == CLEAN else {}), ensure_ascii=False)))
        store.put(con, "plan_at", store.now())
        store.put(con, "plan_scopes", names_)
        for p, why, dst in found.asks:
            queue(con, p, why, dst)
        learn.suggest(cfg, con)


def queue(con: sqlite3.Connection, p: Path, why: str, dst: Path | None) -> None:
    st = os.lstat(p)
    store.ask(con, "place", f"place:{st.st_dev}:{st.st_ino}:{p}:{st.st_size}:{st.st_mtime_ns}", f"{p.name}：{why}",
              {"src": str(p), "dst": str(dst or ""), "why": why, "was": paths.fingerprint(p)})


def current(scopes: list[Scope] | None = None) -> list[Row]:
    """当前方案里还没执行的；范围和上次不同就当没有。"""
    if scopes is not None and store.get("plan_scopes") != json.dumps(sorted(str(s.path) for s in scopes), ensure_ascii=False):
        return []
    return [Row(r[0], r[1], Path(r[2]), Path(r[3]), r[4], json.loads(r[5]), r[6])
            for r in store.rows("SELECT n, kind, src, dst, reason, fp, status FROM plan WHERE status = '待执行' ORDER BY n")]


def state(row: Row, leaving: list[Path]) -> str:
    """方案里这一项现在还作不作数：空的是可以执行，否则是原因。执行时在锁里还会再核实一遍。"""
    if why := paths.changed(row.src, row.was):
        return f"方案生成后{why}"
    return unfounded(row.src, row.was.get("basis") or {}, leaving) if row.kind == CLEAN else ""


def item(row: Row) -> journal.Item:
    was = {k: v for k, v in row.was.items() if k != "basis"}
    if row.kind == CLEAN:
        return journal.Item([journal.Step("move", str(quarantine(row.src)), str(row.src), was)], row.n, row.reason, row.was.get("basis") or {})
    return journal.Item([journal.Step("move", str(row.dst), str(row.src), was)], row.n, row.reason)


def recheck(cfg: Config, it: journal.Item, *, explicit: bool = False, leaving: list[Path] = ()) -> str:
    """动手前再看一遍：来源还能不能动，目标还行不行，清理的依据还在不在。explicit 是用户指名要动的，只挡 hard。"""
    store_dir = paths.real_dir(config.state_dir())
    for s in it.moves:
        src, dst = Path(s.source), Path(s.path)
        if (got := protect.guard(cfg, src)) and (got.hard or not explicit):
            return str(got)
        if store_dir and dst.is_relative_to(store_dir):
            if not paths.same_volume(src, store_dir):
                return "隔离区在另一个卷上，不移动"
        elif why := target(cfg, src, dst):
            return why
    return unfounded(it.src, it.basis, leaving) if it.basis is not None else ""


def crosses(cfg: Config, src: Path, dst: Path) -> str:
    """换公司、换项目、在工作和个人资料之间搬，要用户明确点头；没有这回事是空的。"""
    a, b = cfg.of(src), cfg.of(dst)
    if not a or not b or a.kind == "inbox":
        return ""
    x, y = protect.company(cfg, src), protect.company(cfg, dst)
    if x != y and x and y:
        return f"从「{x}」到「{y}」，换了公司"
    if a.path != b.path:
        return f"从 {a.title} 到 {b.title}，换了范围"
    x, y = protect.project(cfg, src), protect.project(cfg, dst)
    return f"从项目「{x.name}」到「{y.name}」，换了项目" if x and y and x != y else ""


def finish(numbers: list[int]) -> None:
    with store.write() as con:
        con.executemany("UPDATE plan SET status = '已执行' WHERE n = ?", [(n,) for n in numbers])


# ── 升版：新来的这份成为下一版，已有的收进 旧版本/ ────

def next_version(src: Path, existing: Path) -> list[tuple[Path, Path]] | None:
    """x.docx → 旧版本/x_v1.0.docx，新的叫 x_v2.0.docx；x_v1.5 → 旧版本/x_v1.5，新的叫 x_v1.6。名字被占就是 None。"""
    if k := names.version_key(existing.name):
        base, v = k
        base = names.split_ext(existing.name)[0].rsplit("_v", 1)[0] + names.split_ext(base)[1]
        old, new_v = existing.name, (*v[:-1], v[-1] + 1)
    else:
        stem, ext = names.split_ext(existing.name)
        base, old, new_v = existing.name, f"{stem}_v1.0{ext}", (2, 0)
    stem, ext = names.split_ext(base)
    shelf, new = existing.parent / OLD_VERSIONS / old, existing.parent / f"{stem}_v{'.'.join(map(str, new_v))}{ext}"
    if paths.lexists(shelf) or paths.lexists(new):
        return None
    return [(existing, shelf), (src, new)]
