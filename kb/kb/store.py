"""索引：每个库一个 SQLite 文件，随时可以删掉重建。范围外的库连文件都不打开。

不用 WAL，删除时覆写（secure_delete），文件只有本人能读。疑似凭据的文件只收录文件名，正文不进索引。"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import KbError, config, extract, guard, notes, ocr
from .config import Library, Scope, Source, stricter

VERSION = "1"  # 读取方式或判断规则变了就加一，旧索引自动重做
OLD = ("旧版本", "历史版本")
PACKAGES = (".app", ".bundle", ".photoslibrary", ".numbers", ".pages", ".key", ".rtfd", ".lproj", ".git", ".epub")
DATALESS = 0x40000000  # iCloud 上还没下载的文件

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (n INTEGER PRIMARY KEY, id TEXT NOT NULL, path TEXT NOT NULL UNIQUE, root TEXT NOT NULL, kind TEXT NOT NULL,
  title TEXT NOT NULL, type TEXT NOT NULL, level TEXT NOT NULL, date TEXT NOT NULL, note TEXT NOT NULL, sha TEXT NOT NULL, sig TEXT NOT NULL,
  card TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS items_id ON items(id);
CREATE INDEX IF NOT EXISTS items_sha ON items(sha);
CREATE TABLE IF NOT EXISTS chunks (n INTEGER PRIMARY KEY, item INTEGER NOT NULL, loc TEXT NOT NULL, text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS chunks_item ON chunks(item);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(body, tokenize = "unicode61 remove_diacritics 0");
CREATE TABLE IF NOT EXISTS problems (path TEXT PRIMARY KEY, level TEXT NOT NULL, text TEXT NOT NULL);
"""

_RUN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]+|[a-z0-9]+")
_JOINED = re.compile(r"[a-z0-9]+(?:[-_./][a-z0-9]+)+")


def norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def tokens(text: str) -> str:
    """中文切成两字一组（两字的词也能搜到），字母数字整段；带横线的型号另存一份连写的。"""
    text, out = norm(text), []
    for m in _RUN.finditer(text):
        w = m[0]
        out += [w] if w[0].isascii() else [w[i:i + 2] for i in range(len(w) - 1)] + [w[-1]]
    return " ".join([*out, *(re.sub(r"[-_./]", "", m[0]) for m in _JOINED.finditer(text))])


def phrase(term: str) -> str:
    """一个词 → FTS5 查询；没有能搜的字时为空。"""
    parts = []
    runs = [m[0] for m in _RUN.finditer(norm(term))]
    for i, w in enumerate(runs):
        last = i == len(runs) - 1
        if w[0].isascii():
            parts.append([w, last])
        elif len(w) == 1:
            parts.append([w, True])
        else:
            # 后面还有字母数字时，中文段末尾的单字也在索引里，要连上才是相邻的
            parts.append([" ".join([*(w[k:k + 2] for k in range(len(w) - 1)), *([] if last else [w[-1]])]), False])
    if not parts:
        return ""
    return '"' + " ".join(p for p, _ in parts) + '"' + ("*" if parts[-1][1] else "")


# ── 打开和加锁 ──────────────────────────────────────

def file_of(lib: Library) -> Path:
    at = config.state_dir() / "index"
    at.mkdir(exist_ok=True, mode=0o700)
    return at / f"{lib.key}.db"


@contextmanager
def lock(lib: Library, wait: bool = True) -> Iterator[bool]:
    """wait 为假时拿不到就返回 False。"""
    with file_of(lib).with_suffix(".lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if wait:
                raise KbError(f"另一个 kb 正在更新「{lib.name}」，等它结束再试") from None
            yield False
            return
        yield True


def connect(lib: Library) -> sqlite3.Connection:
    path = file_of(lib)
    for again in (False, True):
        if not path.exists():
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        db = sqlite3.connect(path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode = DELETE")
            db.execute("PRAGMA secure_delete = ON")
            db.execute("PRAGMA temp_store = MEMORY")
            db.executescript(SCHEMA)
            db.execute("INSERT INTO words(words, rank) VALUES ('secure-delete', 1)")
            if (db.execute("SELECT value FROM meta WHERE key = 'version'").fetchone() or [VERSION])[0] != VERSION:
                raise sqlite3.DatabaseError("旧版索引")
            db.execute("INSERT OR IGNORE INTO meta VALUES ('version', ?)", (VERSION,))
            db.commit()
            return db
        except sqlite3.OperationalError as e:
            db.close()
            raise KbError(f"索引打不开（{type(e).__name__}）：{path}") from None
        except sqlite3.DatabaseError:  # 坏了或版本旧：重来，内容都能从文件重建
            db.close()
            if again:
                raise KbError(f"索引建不了：{path}") from None
            path.unlink()
    raise AssertionError


def cached_titles(scope: Scope):
    for lib in scope.libraries:
        path = config.state_path() / "index" / f"{lib.key}.db"
        if not path.is_file():
            continue
        roots = {str(s.path): s.level for s in lib.roots}
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.row_factory = sqlite3.Row
            for row in db.execute("SELECT id,title,root,level,path,sig,card FROM items WHERE kind <> 'skip' ORDER BY n DESC LIMIT 500"):
                floor = roots.get(row["root"])
                if floor is not None and scope.sees(stricter(row["level"], floor)) and _fresh(row):
                    yield row["id"], row["title"]


def summary(lib: Library, scope: Scope) -> dict:
    """上次索引里的个数和时间。只读已有的索引：不建、不更新，也不看资料目录。"""
    out = {"库": lib.name, "条目": 0, "待整理": 0, "要看": 0, "上次扫描": "", "目录在": lib.path.is_dir()}
    path = config.state_path() / "index" / f"{lib.key}.db"
    if not path.is_file():
        return out
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            for level, data in db.execute("SELECT level, data FROM items WHERE kind <> 'skip'"):
                if scope.sees(level):
                    out["条目"] += 1
                    out["待整理"] += json.loads(data).get("状态") == "待整理"
            out["要看"] = sum(scope.sees(level) for level, in db.execute("SELECT level FROM problems"))
            out["上次扫描"] = (db.execute("SELECT value FROM meta WHERE key = 'scanned'").fetchone() or [""])[0]
    except (sqlite3.Error, ValueError):
        pass  # 索引坏了或正在重建：kb refresh 会处理
    return out


def drop(lib: Library) -> None:
    for suffix in (".db", ".db-journal", ".db-wal", ".db-shm"):
        file_of(lib).with_suffix(suffix).unlink(missing_ok=True)


def forget_unknown(libraries: list[Library]) -> None:
    """配置里已经移除的库，索引一起删掉。"""
    keep = {x.key for x in libraries}
    for f in (config.state_dir() / "index").glob("*.db*"):
        if f.name.partition(".")[0] not in keep:
            f.unlink(missing_ok=True)


# ── 找文件 ──────────────────────────────────────────

def walk(root: Path, skip: tuple[str, ...] = ()) -> Iterator[Path]:
    """root 里的文件。不跟随软链接，不进隐藏目录和应用包。"""
    for here, dirs, files in os.walk(root, followlinks=False):
        at = Path(here)
        rel = at.relative_to(root).as_posix()

        def out(name: str) -> bool:
            where = name if rel == "." else f"{rel}/{name}"
            return name.startswith((".", "~$")) or name.endswith(".icloud") or any(name == s or where == s.strip("/") or Path(where).match(s) for s in skip)

        dirs[:] = sorted(d for d in dirs if not out(d) and not d.lower().endswith(PACKAGES) and not (at / d).is_symlink())
        for f in sorted(files):
            if not out(f) and f not in ("Icon\r", "AGENTS.md", "CLAUDE.md") and not (at / f).is_symlink():
                yield at / f


def _split(files: Iterator[Path]) -> tuple[list[Path], int]:
    """→ (能收录的, 路径含凭据的个数)。后一种从这里起就不再往下传。"""
    good, hidden = [], 0
    for f in files:
        if guard.path_secret(f):
            hidden += 1
        else:
            good.append(f)
    return good, hidden


def inside(path: Path, root: Path) -> bool:
    """真实位置仍在 root 里，中间没有软链接带出去。"""
    try:
        return path.resolve(strict=True).is_relative_to(root.resolve()) and stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def digest(path: Path) -> str:
    """内容指纹；太大的文件只取头尾和大小。"""
    size = path.stat().st_size
    with path.open("rb") as f:
        if size <= extract.MAX_BYTES:
            return hashlib.file_digest(f, "sha256").hexdigest()
        h = hashlib.sha256(f.read(1 << 20))
        f.seek(-(1 << 20), os.SEEK_END)
        h.update(f.read())
    return f"q{size}-{h.hexdigest()[:40]}"


def _stat(path: Path) -> str:
    s = path.stat()
    return f"{s.st_size}:{s.st_mtime_ns}:{s.st_ino}"


TYPE_WORDS = [("合同", r"合同|协议"), ("报价", r"报价|底价|价格表|工程量清单|询价"), ("验收", r"验收|签收|竣工"), ("图纸", r"图纸|拓扑|平面图|系统图|接线图"),
              ("故障案例", r"故障|排障|维修记录"), ("安装指南", r"安装(?:指南|手册|说明)"), ("调试指南", r"调试"), ("方案", r"方案"),
              ("清单", r"清单|台账|入库表"), ("手册", r"手册|说明书|规格书|指南|彩页|datasheet|manual")]
BUSINESS = [("智慧消防", r"消防|烟感|温感|喷淋|消火栓|消控"), ("视频监控", r"监控|摄像|录像|NVR|IPC"), ("网络工程", r"交换机|路由|防火墙|网络|VLAN|无线AP"),
            ("门禁管理", r"门禁|闸机|道闸"), ("公共广播", r"广播"), ("综合布线", r"布线|光纤|配线"), ("机房建设", r"机房|UPS|机柜")]


def guess_type(path: Path) -> str:
    for name, rx in TYPE_WORDS:
        if re.search(rx, path.stem, re.I):
            return name
    kind = path.suffix.lower()
    if kind in ocr.IMAGES:
        return "照片"
    if kind in extract.MEDIA:
        return "视频"
    if kind in (".dwg", ".dxf", ".vsd", ".vsdx", ".drawio"):
        return "图纸"
    return "表格" if kind in (".xlsx", ".xlsm", ".xls", ".csv") else "资料"


def guess_business(text: str) -> str:
    return next((name for name, rx in BUSINESS if re.search(rx, text, re.I)), "")


def project_of(path: Path) -> str:
    """公司文件夹的约定：01_客户项目/<城市_项目名>/。"""
    parts = path.parts
    at = parts.index("01_客户项目") if "01_客户项目" in parts else -1
    return parts[at + 1] if 0 <= at < len(parts) - 2 and parts[at + 1] not in OLD else ""


# ── 更新 ──────────────────────────────────────────

@dataclass
class Report:
    library: str
    added: int = 0
    changed: int = 0
    moved: int = 0
    removed: int = 0
    total: int = 0
    problems: list[tuple[str, str]] = field(default_factory=list)  # (级别, 说明)

    def json(self, scope: Scope) -> dict:
        return {"库": self.library, "新增": self.added, "更新": self.changed, "移动": self.moved, "移除": self.removed, "共": self.total,
                "问题": [t for lv, t in self.problems if scope.sees(lv)]}


@dataclass
class _Cards:
    by_path: dict[str, notes.Note] = field(default_factory=dict)
    by_sha: dict[str, notes.Note] = field(default_factory=dict)
    by_name: dict[str, notes.Note] = field(default_factory=dict)  # 原件已经不在原处的

    def of(self, path: Path, sha: str) -> tuple[notes.Note | None, str]:
        if c := self.by_path.get(str(path)):
            return c, ""
        if c := self.by_sha.get(sha):
            return c, "" if Path(c.get("原件")).exists() else "原件移动过，kb check --fix 更新资料卡"
        if c := self.by_name.get(path.name):
            return c, "原件移动后又改过，按同名的资料卡处理，请核对"
        return None, ""


def restricted_file(lib: Library) -> Path:
    return lib.path / notes.HIDDEN / "受限指纹.txt"


def restricted(lib: Library) -> set[str]:
    """这个库里机密内容的指纹。放在库里而不是索引里：重建索引、移动文件后仍然认得。"""
    try:
        return {x for x in restricted_file(lib).read_text(encoding="utf-8").split() if len(x) > 20}
    except OSError:
        return set()


def refresh(lib: Library, others: list[Library] = (), *, quick: bool = False, rebuild: bool = False, use_ocr: bool = True,
            say: Callable[[str], None] = lambda _: None, wait: bool = True) -> Report:
    """增量更新一个库。quick：只看库目录里的笔记和资料卡（搜索前自动做），不扫描来源。"""
    with lock(lib, wait) as got:
        if not got:
            return Report(lib.name)
        if rebuild:
            drop(lib)
        db = connect(lib)
        try:
            return _refresh(db, lib, [x for x in others if x.key != lib.key and x.company != lib.company], quick, use_ocr, say)
        finally:
            db.close()


def _notes_sig(files: list[Path]) -> str:
    return hashlib.sha256("\n".join(f"{f}:{_stat(f)}" for f in files).encode()).hexdigest()


def _refresh(db, lib: Library, others: list[Library], quick: bool, use_ocr: bool, say) -> Report:
    out = Report(lib.name)
    if not lib.path.is_dir():
        out.problems.append(("公开", f"库「{lib.name}」的目录不在，保留原有索引"))
        return out
    mine, hidden = _split(walk(lib.path))
    sig = _notes_sig(mine)
    if quick and (db.execute("SELECT value FROM meta WHERE key = 'notes'").fetchone() or [""])[0] == sig:
        return out
    use_ocr = use_ocr and not quick and ocr.available()
    loaded, cards, same_id = {}, _Cards(), {}
    for f in mine:
        if f.suffix.lower() != ".md" or not inside(f, lib.path):
            continue
        try:
            loaded[f] = n = notes.load(f)
        except (KbError, OSError):
            continue
        if n.get("原件"):
            cards.by_path[n.get("原件")] = n
            cards.by_sha.setdefault(n.get("指纹"), n)
            if not Path(n.get("原件")).exists():
                cards.by_name[Path(n.get("原件")).name] = n
        if n.id:
            same_id.setdefault(n.id, []).append(f)
    cards.by_sha.pop("", None)
    blocked = set().union(*(restricted(x) for x in others)) if others else set()

    old = {r["path"]: r for r in db.execute("SELECT n, path, root, sig, sha, card FROM items")}
    # 同一个标识出现两次（在 Obsidian 里复制了笔记）：原来就有的那篇留着，其次是先建的
    had = {r["path"]: r["id"] for r in db.execute("SELECT path, id FROM items")}
    seen_ids = {k: min(fs, key=lambda f: (had.get(str(f)) != k, getattr(f.stat(), "st_birthtime", 0), str(f))) for k, fs in same_id.items()}
    problems = {r["path"]: (r["level"], r["text"]) for r in db.execute("SELECT * FROM problems")}
    found: dict[str, Source] = {}
    missing_roots = []
    for source in lib.roots:
        if not source.path.is_dir():
            missing_roots.append(str(source.path))
            out.problems.append(("内部", f"来源不在，保留原有索引：{source.path}"))
        elif source.path == lib.path:
            found |= {str(f): source for f in mine}
        elif quick:  # 只重看资料卡变过的原件
            found |= {p: source for p in {*cards.by_path, *(r["path"] for r in old.values() if r["card"] or r["sha"] in cards.by_sha)} if source.path in Path(p).parents and not guard.path_secret(p) and Path(p).exists()}
        else:
            good, n = _split(walk(source.path, source.skip))
            hidden += n
            found |= {str(f): source for f in good}
    roots = {str(s.path) for s in lib.roots}
    gone = {p: r for p, r in old.items() if p not in found and not (r["root"] in missing_roots or (quick and r["root"] in roots and r["root"] != str(lib.path)))}
    gone_sha = {r["sha"] for r in gone.values() if r["sha"]}

    placed: dict[str, str] = {}  # 资料卡 → 用它的原件；同样内容的其他副本只沿用级别
    with extract.Reader() as reader:
        for done, (p, source) in enumerate(found.items(), 1):
            path = Path(p)
            if path in loaded and loaded[path].get("原件"):
                continue
            is_note = path.suffix.lower() == ".md"
            before = old.get(p)
            if quick and source.path == lib.path and not is_note and not before:
                continue  # 新放进来的原件留给 kb refresh
            try:
                state = _stat(path)
                same = bool(before) and before["sig"].startswith(state + "|") and before["sig"].endswith("|" + VERSION)
                sha = before["sha"] if same else "" if _dataless(path) else digest(path)
            except OSError:
                problems[p] = ("内部", f"读不了：{path}")
                continue
            card, why = cards.of(path, sha)
            main = not card and path in loaded and seen_ids.get(loaded[path].id) == path
            if card:
                at = str(card.path)
                main = card.get("原件") == p or (at not in placed and not Path(card.get("原件")).exists())
                if main:
                    placed[at] = p
            read_before = same and before["sig"].split("|")[2] or ""
            with_ocr = "-" if is_note else read_before if quick and same else str(use_ocr)
            mark = "|".join([state, _stat(card.path) if card else "", with_ocr, source.level, lib.company, str(main), str(sha in blocked and not _allowed(lib, card)), VERSION])
            if before and before["sig"] == mark:
                continue
            say(f"{lib.name}  {done}/{len(found)}")
            content = _kept(db, before) if same and with_ocr == read_before else None
            row, chunks, problem, content = _item(reader, lib, source, path, sha, card, main, why, None if card else loaded.get(path), seen_ids, blocked, use_ocr, content)
            try:
                if _stat(path) != state:
                    continue  # 读的时候文件变了，下次再收
            except OSError:
                continue
            problems.pop(p, None)
            if problem:
                problems[p] = problem
            with db:
                if before:
                    _remove(db, before["n"])
                if row:
                    row["data"]["原文"] = content.keep() if content else {}
                    _insert(db, row | {"path": p, "root": str(source.path), "sha": sha, "sig": mark, "card": str(card.path) if card and main else ""}, chunks)
                    if before:
                        out.changed += 1
                    elif sha and sha in gone_sha:
                        out.moved += 1
                    else:
                        out.added += 1
    lost = {}
    for f, n in loaded.items():
        if n.get("原件") and str(f) not in placed and (n.get("公司") or lib.company) == lib.company:
            row, chunks, problem = _orphan(lib, n)
            lost[str(f)] = (row, chunks, problem)
    with db:
        for p, r in gone.items():
            out.removed += p not in lost
            _remove(db, r["n"])
            problems.pop(p, None)
        for p, (row, chunks, problem) in lost.items():
            if p in old and p not in gone:
                _remove(db, old[p]["n"])
            _insert(db, row | {"path": p, "root": str(lib.path), "sha": "", "sig": "", "card": p}, chunks)
            problems[p] = problem
        out.removed = max(0, out.removed - out.moved)
        problems = {p: v for p, v in problems.items() if p in found or p in lost or p in old and p not in gone}
        db.execute("DELETE FROM problems")
        db.executemany("INSERT INTO problems VALUES (?, ?, ?)", [(p, lv, t) for p, (lv, t) in problems.items()])
        if hidden:  # 只记个数：路径本身就是要保护的内容
            db.execute("INSERT INTO problems VALUES ('*', '内部', ?)", (f"{hidden} 个文件的文件名或上级目录疑似含凭据，没有收录；请改名，凭据用 vault 存放",))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('notes', ?)", (sig,))
        if not quick:
            db.execute("INSERT OR REPLACE INTO meta VALUES ('scanned', ?)", (datetime.now().isoformat(timespec="seconds"),))
    if lib.company:
        rows = db.execute("SELECT sha, level FROM items WHERE kind <> 'skip' AND sha NOT IN ('', ?)", (hashlib.sha256().hexdigest(),)).fetchall()
        secret = {r["sha"] for r in rows if r["level"] == "机密"}
        known = restricted(lib)
        now = known - {r["sha"] for r in rows} | secret
        if now != known:
            restricted_file(lib).parent.mkdir(exist_ok=True)
            _write(restricted_file(lib), "\n".join(sorted(now)) + "\n")
    out.total = db.execute("SELECT count(*) FROM items WHERE kind <> 'skip'").fetchone()[0]
    out.problems += [(r["level"], r["text"]) for r in db.execute("SELECT level, text FROM problems")]
    return out


def _write(path: Path, text: str) -> None:
    from .journal import atomic

    atomic(path, text.encode())


def _dataless(path: Path) -> bool:
    return bool(getattr(path.lstat(), "st_flags", 0) & DATALESS)


def _allowed(lib: Library, card: notes.Note | None) -> bool:
    """别的公司的受限内容也在这里：只有这家公司自己建过资料卡才收录；共享库一律不收。"""
    return bool(lib.company and card and card.get("级别"))


@dataclass
class Content:
    """原件里读到的：改资料卡时不用重读原件。"""

    chunks: list[extract.Chunk]
    remarks: list[str]
    secret: bool = False
    level: str = "公开"
    limited: str = ""

    def keep(self) -> dict:
        return {"说明": self.remarks, "凭据": self.secret, "级别": self.level, "限公司": self.limited}


def _kept(db, before) -> Content | None:
    rec = json.loads(db.execute("SELECT data FROM items WHERE n = ?", (before["n"],)).fetchone()[0]).get("原文")
    if not rec:
        return None
    rows = db.execute("SELECT loc, text FROM chunks WHERE item = ? ORDER BY n", (before["n"],)).fetchall()
    return Content([(r["loc"], r["text"]) for r in rows if r["loc"] != "标题" and not r["loc"].startswith("资料卡 ")], rec["说明"], rec["凭据"], rec["级别"], rec["限公司"])


def _content(reader, path: Path, is_note: bool, use_ocr: bool) -> Content:
    kind, text, remarks = path.suffix.lower(), extract.Text(), []
    if _dataless(path):
        remarks.append("在 iCloud 上，还没下载")
    elif kind not in extract.READABLE:
        remarks.append("只收录文件信息")
    elif path.stat().st_size > extract.MAX_BYTES:
        remarks.append("文件太大，只收录文件信息")
    elif not is_note and guard.NAMES.search(path.name):
        remarks.append("文件名像存放凭据的，没有读正文")
    elif kind in ocr.IMAGES and not use_ocr:
        remarks.append("没有识别文字")
    else:
        try:
            text = reader.read(path, use_ocr)
        except KbError as e:
            remarks.append(str(e))
        remarks += text.partial
    if guard.has_secret(text.everything):
        return Content([], ["疑似含凭据，正文没有收录；请用 vault 加密存放"], True)
    whole = f"{path.name}\n{text.everything}"
    return Content(text.chunks, remarks, False, guard.floor(whole)[0], guard.company_only(whole))


def _item(reader, lib: Library, source: Source, path: Path, sha: str, card, main: bool, why: str, note, ids: dict, blocked: set, use_ocr: bool, content: Content | None):
    """→ (条目, 分段, 问题, 原文)；条目为 None 时不留记录，kind 为 skip 时只记下已经看过、不给任何人看。"""
    skip = {"id": "", "kind": "skip", "title": "", "type": "", "level": "机密", "date": "", "note": "", "data": {}}
    if not inside(path, source.path):
        return None, [], ("内部", f"不在来源目录里，没有收录：{path}"), None
    if sha in blocked and not _allowed(lib, card):
        return skip, [], ("机密", f"内容受限，没有收录：{path}"), None
    head = note or card
    if head and head.get("公司") and head.get("公司") != lib.company:
        return skip, [], ("机密", f"笔记的公司和所在的库不一致，没有收录：{path}"), None
    content = content or _content(reader, path, bool(note), use_ocr)
    if not lib.company and (content.limited or (card and guard.company_only(card.raw))):
        return skip, [], ("机密", f"{content.limited or '资料卡含公司资料'}，共享库没有收录：{path}"), content
    own = None
    if not note and path.suffix.lower() == ".md" and not content.secret:  # 只读来源里的 Markdown：头里写的级别和标签也算数
        try:
            own = notes.load(path)
        except (KbError, OSError):
            own = notes.Note({}, "", path, "", True)
        if own.get("公司") and own.get("公司") != lib.company:
            return skip, [], ("机密", f"笔记的公司和所在的库不一致，没有收录：{path}"), None
    explicit = stricter("机密" if head.bad else None, head.get("级别") or source.level) if head else source.level
    remarks = ([why] if why else []) + content.remarks
    row = {"kind": "note" if note else "file", "title": path.stem, "type": guess_type(path), "note": "", "date": date.fromtimestamp(path.stat().st_mtime).isoformat(),
           "id": _derived(lib, path), "data": {}}
    if card and not main:  # 同样内容的另一份：级别跟着走，名称和关联不重复
        card = head = None
    if head and head.id and (card or ids.get(head.id) == head.path):
        row["id"] = head.id
    elif head and head.id:
        remarks.append("标识和另一篇重复，kb check --fix 换新标识")
    if content.secret or (card and guard.has_secret(card.raw)):
        if not content.secret:
            remarks.append("资料卡疑似含凭据，没有收录")
        row |= {"level": explicit, "note": "；".join(dict.fromkeys(remarks))}
        return row, [], (explicit, f"{path.name}：{row['note']}"), content
    row["level"] = stricter(explicit, content.level, guard.floor(card.raw)[0] if card else None, own and own.get("级别"), "机密" if own and own.bad else None)
    data = {"标签": [], "项目": [], "旧版": any(x in path.parts for x in OLD)}
    if head:
        if head.bad:
            remarks.append("YAML 头读不出，按机密处理")
        data |= describe(head)
        row["title"], row["type"] = head.title or path.stem, head.get("类型") or ("自由笔记" if note else row["type"])
        if re.fullmatch(r"\d{4}-\d\d-\d\d", head.get("日期")):
            row["date"] = head.get("日期")
    elif own:
        data |= {k: v for k, v in describe(own).items() if k in ("标签", "项目", "品牌", "型号", "业务", "摘要")}
        row["title"] = own.title or path.stem
    if lib.path / notes.INBOX in path.parents and not data.get("状态"):
        data["状态"] = "待整理"
    if not data["项目"] and (p := project_of(path)):
        data["项目"] = [p]
    data["业务"] = data.get("业务") or guess_business("\n".join([path.relative_to(source.path).as_posix(), *(t for _, t in content.chunks[:40])]))
    row |= {"note": "；".join(dict.fromkeys(remarks)), "data": data}
    chunks = content.chunks + ([(f"资料卡 {loc}", t) for loc, t in extract.markdown(card.body, 1)] if card else [])
    loud = [r for r in dict.fromkeys(remarks) if r not in ("只收录文件信息", "没有识别文字")]
    return row, chunks, (row["level"], f"{path.name}：{'；'.join(loud)}") if loud else None, content


def _orphan(lib: Library, n: notes.Note):
    row = {"kind": "file", "title": n.title, "type": n.get("类型") or "资料", "level": stricter("机密" if n.bad else None, n.get("级别") or lib.level), "id": n.id or _derived(lib, n.path),
           "date": n.get("日期") or date.today().isoformat(), "note": "原件不在", "data": describe(n)}
    chunks = [(f"资料卡 {loc}", t) for loc, t in extract.markdown(n.body, 1)]
    if guard.has_secret(n.raw):
        row |= {"title": n.path.stem, "data": {}, "note": "原件不在；资料卡疑似含凭据，没有收录"}
        chunks = []
    else:
        row["level"] = stricter(row["level"], guard.floor(n.raw)[0])
    return row, chunks, (row["level"], f"{row['title']}：原件不在，移动过的话先 kb refresh，删掉了就移除资料卡")


def describe(n: notes.Note) -> dict:
    """头里要放进索引的内容。"""
    out = {k: n.get(k) for k in ("业务", "品牌", "型号", "状态", "摘要", "凭据", "原件") if n.get(k)}
    if not str(out.get("凭据", "vault:x")).startswith("vault:"):
        out.pop("凭据")
    if isinstance(n.meta.get("参数"), dict):
        out["参数"] = {str(k): str(v) for k, v in n.meta["参数"].items()}
    return out | {"标签": n.many("标签"), "项目": n.many("项目"), "设备": n.many("设备"), "关联": n.relations, "版本": n.version}


def _derived(lib: Library, path: Path) -> str:
    return "f-" + hashlib.sha256(f"{lib.key}:{unicodedata.normalize('NFC', str(path))}".encode()).hexdigest()[:10]


def _remove(db, n: int) -> None:
    db.execute("DELETE FROM words WHERE rowid IN (SELECT n FROM chunks WHERE item = ?)", (n,))
    db.execute("DELETE FROM chunks WHERE item = ?", (n,))
    db.execute("DELETE FROM items WHERE n = ?", (n,))


def _insert(db, row: dict, chunks: list[extract.Chunk]) -> None:
    d = row["data"]
    n = db.execute("INSERT INTO items (id, path, root, kind, title, type, level, date, note, sha, sig, card, data) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   [*(row[k] for k in ("id", "path", "root", "kind", "title", "type", "level", "date", "note", "sha", "sig", "card")), json.dumps(d, ensure_ascii=False)]).lastrowid
    head = " \n ".join([row["title"], Path(row["path"]).stem, row["type"], *(str(d.get(k, "")) for k in ("品牌", "型号", "业务", "摘要")), *d.get("标签", []), *d.get("项目", []),
                        *d.get("设备", []), *(f"{k} {v}" for k, v in d.get("参数", {}).items())])
    for loc, text in [("标题", head), *chunks]:
        at = db.execute("INSERT INTO chunks (item, loc, text) VALUES (?, ?, ?)", (n, loc, text)).lastrowid
        db.execute("INSERT INTO words (rowid, body) VALUES (?, ?)", (at, tokens(text)))


def refresh_all(libraries: list[Library], only: list[Library] | None = None, **kw) -> list[Report]:
    """先公司后共享：公司的受限内容先登记，共享库才挡得住同样的文件。"""
    forget_unknown(libraries)
    order = sorted(only or libraries, key=lambda x: not x.company)
    return [refresh(x, libraries, **kw) for x in order]


# ── 读取：都从 Scope 进来 ──────────────────────────────

@dataclass
class Item:
    library: Library
    n: int
    id: str
    path: Path
    kind: str
    title: str
    type: str
    level: str
    date: str
    note: str
    sha: str
    sig: str
    card: str
    data: dict

    def get(self, key: str):
        return self.data.get(key, "")

    @property
    def status(self) -> str:
        return self.data.get("状态") or ""

    @property
    def original(self) -> Path:
        """原件的位置；笔记就是它自己。"""
        return self.path

    @property
    def file(self) -> Path | None:
        """能写的 Markdown：笔记或资料卡。"""
        return self.path if self.kind == "note" else Path(self.card) if self.card else None

    def json(self) -> dict:
        keep = {k: self.data[k] for k in ("业务", "品牌", "型号", "状态", "摘要", "标签", "项目", "设备", "参数", "凭据") if self.data.get(k)}
        return {"标识": self.id, "标题": self.title, "类型": self.type, "级别": self.level, "库": self.library.name, "公司": self.library.company, "日期": self.date, **keep,
                "版本": self.data.get("版本") or None, "位置": str(self.path), "说明": self.note}


def _fresh(r: sqlite3.Row) -> bool:
    """文件和资料卡还是收录时的样子。变过的先不显示：它的级别可能已经提高。"""
    if not r["sig"]:
        return True
    state, card, *_ = r["sig"].split("|")
    try:
        return _stat(Path(r["path"])) == state and (not r["card"] or _stat(Path(r["card"])) == card)
    except OSError:
        return False


class View:
    """一个范围内的只读视图。搜索、浏览、关联、导出都用它，库和级别只在这里核对。"""

    def __init__(self, scope: Scope, others: list[Library] = ()):
        self.scope, self.dbs, self.stale = scope, {}, 0
        for lib in scope.libraries:
            if lib.path.is_dir():
                refresh(lib, others, quick=True, wait=False)
            self.dbs[lib.key] = (lib, connect(lib))

    def close(self) -> None:
        for _, db in self.dbs.values():
            db.close()

    def __enter__(self) -> View:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def unscanned(self) -> list[str]:
        return [lib.name for lib, db in self.dbs.values() if lib.sources and not db.execute("SELECT 1 FROM meta WHERE key = 'scanned'").fetchone()]

    def _item(self, lib: Library, r: sqlite3.Row) -> Item | None:
        floor = next((s.level for s in lib.roots if str(s.path) == r["root"]), None)
        if floor is None or r["kind"] == "skip" or not self.scope.sees(r["level"]):
            return None
        if not _fresh(r):
            self.stale += 1
            return None
        data = json.loads(r["data"])
        data.pop("原文", None)
        return Item(lib, r["n"], r["id"], Path(r["path"]), r["kind"], r["title"], r["type"], r["level"], r["date"], r["note"], r["sha"], r["sig"], r["card"], data)

    def items(self, where: str = "1", args: tuple = ()) -> list[Item]:
        out = []
        for lib, db in self.dbs.values():
            out += [i for r in db.execute(f"SELECT * FROM items WHERE {where}", args) if (i := self._item(lib, r))]
        return out

    def by_id(self, id_: str) -> Item | None:
        return next(iter(self.items("id = ?", (id_,))), None)

    def match(self, query: str) -> Iterator[tuple[Library, int, int, float, str]]:
        """→ (库, 条目, 分段, bm25, 位置)；调用者再用 items 取条目，级别在那里核对。"""
        for lib, db in self.dbs.values():
            for r in db.execute("SELECT c.item, c.n, c.loc, bm25(words) AS score FROM words JOIN chunks c ON c.n = words.rowid WHERE words MATCH ? ORDER BY score LIMIT 5000", (query,)):
                yield lib, r["item"], r["n"], r["score"], r["loc"]

    def chunks(self, item: Item, only: list[int] | None = None) -> list[tuple[int, str, str]]:
        _, db = self.dbs[item.library.key]
        rows = db.execute("SELECT n, loc, text FROM chunks WHERE item = ? ORDER BY n", (item.n,)).fetchall()
        return [(r["n"], r["loc"], r["text"]) for r in rows if only is None or r["n"] in only]

    def problems(self) -> list[tuple[Library, str]]:
        return [(lib, r["text"]) for lib, db in self.dbs.values() for r in db.execute("SELECT level, text FROM problems ORDER BY path") if self.scope.sees(r["level"])]

    def locate(self, text: str) -> Item:
        """标识、路径、标题或型号的全称，或只对应一条的关键词。"""
        every = self.items()
        word = norm(text.strip())
        at = str(Path(text).expanduser().absolute()) if "/" in text or Path(text).exists() else ""
        for test in (lambda i: i.id == text.strip() or (at and at in (str(i.path), i.card)),
                     lambda i: word in (norm(i.title), norm(i.path.name), norm(str(i.get("型号")))),
                     lambda i: word and word in norm(f"{i.title} {i.path.name} {i.get('型号')}")):
            got = [i for i in every if test(i)]
            if len(got) == 1:
                return got[0]
            if got:
                raise KbError(f"「{text}」对应多条，用标识指定：" + "、".join(f"{i.title}（{i.id}）" for i in got[:8]))
        raise KbError(f"当前范围里没有「{text}」（只找了{'、'.join(x.name for x in self.scope.libraries) or '空范围'}，最高{self.scope.level}）")
