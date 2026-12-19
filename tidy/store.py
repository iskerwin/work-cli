"""tidy 自己的记录（SQLite，在状态目录里）：方案、待定问题、固定和忽略、归位决定、确认过的规则、上次清点。

和 desk 的 state.db 是两份，互不读写；只有一处例外：只读 desk 的改名记录，免得把它改的名字当成你手动改的。"""
from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import TidyError, config

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS plan (n INTEGER PRIMARY KEY, kind TEXT NOT NULL, src TEXT NOT NULL, dst TEXT NOT NULL, reason TEXT NOT NULL,
  fp TEXT NOT NULL, status TEXT NOT NULL DEFAULT '待执行');
CREATE TABLE IF NOT EXISTS ask (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key TEXT NOT NULL UNIQUE, created TEXT NOT NULL,
  title TEXT NOT NULL, data TEXT NOT NULL, status TEXT NOT NULL DEFAULT '待定', answer TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS keep (dev INTEGER, ino INTEGER, path TEXT NOT NULL, mode TEXT NOT NULL, since TEXT NOT NULL, why TEXT NOT NULL,
  PRIMARY KEY (dev, ino, mode));
CREATE TABLE IF NOT EXISTS decision (id INTEGER PRIMARY KEY, at TEXT NOT NULL, name TEXT NOT NULL, dst TEXT NOT NULL, source TEXT NOT NULL,
  op TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS rule (id INTEGER PRIMARY KEY, word TEXT NOT NULL, folder TEXT NOT NULL, at TEXT NOT NULL, support INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS seen (path TEXT PRIMARY KEY, dev INTEGER, ino INTEGER, size INTEGER, is_dir INTEGER);
"""


def file() -> Path:
    return config.state_dir() / "tidy.db"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def instant() -> str:
    """精确到微秒的时刻：排先后用。"""
    return datetime.now().isoformat(timespec="microseconds")


def private_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


@contextmanager
def write() -> Iterator[sqlite3.Connection]:
    private_dir(config.state_dir())
    with closing(sqlite3.connect(file(), timeout=10)) as con:
        con.executescript(SCHEMA)
        os.chmod(file(), 0o600)
        with con:
            yield con


def rows(sql: str, *args) -> list[tuple]:
    """只读查询：没有记录文件就当空的，不会建出来。"""
    if not file().is_file():
        return []
    try:
        with closing(sqlite3.connect(file().as_uri() + "?mode=ro", uri=True, timeout=5)) as con:
            return con.execute(sql, args).fetchall()
    except sqlite3.Error as e:
        raise TidyError(f"记录读不出：{file()}（{e}）") from None


def get(name: str) -> str | None:
    got = rows("SELECT value FROM meta WHERE key = ?", name)
    return got[0][0] if got else None


def put(con: sqlite3.Connection, name: str, value: str) -> None:
    con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (name, value))


# ── 待定问题 ──────────────────────────────────────

@dataclass(frozen=True)
class Ask:
    id: int
    kind: str  # place 归位 | name 手动改的名字 | rule 学到的规则
    title: str
    data: dict
    status: str
    answer: str


def ask(con: sqlite3.Connection, kind: str, key: str, title: str, data: dict) -> bool:
    """问一次；同一个问题（文件没变）问过、答过都不再问。还没答的更新成最新的建议，编号不变。"""
    text = json.dumps(data, ensure_ascii=False)
    old = con.execute("SELECT id, status FROM ask WHERE key = ?", (key,)).fetchone()
    if old is None:
        con.execute("INSERT INTO ask (kind, key, created, title, data) VALUES (?, ?, ?, ?, ?)", (kind, key, now(), title, text))
    elif old[1] == "待定":
        con.execute("UPDATE ask SET title = ?, data = ? WHERE id = ?", (title, text, old[0]))
    elif old[1] == "过期":
        con.execute("UPDATE ask SET title = ?, data = ?, status = '待定', answer = '' WHERE id = ?", (title, text, old[0]))
        return True
    return old is None


def asks(only_open: bool = True) -> list[Ask]:
    where = " WHERE status = '待定'" if only_open else ""
    return [Ask(r[0], r[1], r[2], json.loads(r[3]), r[4], r[5]) for r in rows(f"SELECT id, kind, title, data, status, answer FROM ask{where} ORDER BY id")]


def close(id_: int, answer: str, status: str = "已答") -> None:
    with write() as con:
        con.execute("UPDATE ask SET status = ?, answer = ? WHERE id = ?", (status, answer, id_))


# ── 固定和忽略 ────────────────────────────────────

KEEP = {"name": "固定名字，改名时跳过", "place": "固定位置，不再建议归位", "all": "名字和位置都不动"}


def keep(con: sqlite3.Connection, p: Path, mode: str, why: str) -> None:
    st = os.lstat(p)
    for m in ("name", "place") if mode == "all" else (mode,):
        con.execute("INSERT OR REPLACE INTO keep VALUES (?, ?, ?, ?, ?, ?)", (st.st_dev, st.st_ino, str(p), m, now(), why))


def unkeep(con: sqlite3.Connection, p: Path) -> int:
    st = os.lstat(p)
    return con.execute("DELETE FROM keep WHERE dev = ? AND ino = ?", (st.st_dev, st.st_ino)).rowcount


def kept(mode: str) -> set[tuple[int, int]]:
    return {(r[0], r[1]) for r in rows("SELECT dev, ino FROM keep WHERE mode = ?", mode)}


def ident(p: Path) -> tuple[int, int]:
    try:
        st = os.lstat(p)
    except OSError:
        return (-1, -1)
    return st.st_dev, st.st_ino


# ── 归位决定和规则 ────────────────────────────────

def decide(con: sqlite3.Connection, name: str, dst: Path, source: str, op: str = "") -> None:
    """source：plan 采纳的建议 | ask 答的 | archive 指定归档 | manual 手动移动 | rule 规则做的（不再拿来学）"""
    con.execute("INSERT INTO decision (at, name, dst, source, op) VALUES (?, ?, ?, ?, ?)", (now(), name, str(dst), source, op))


def rules() -> list[tuple[int, str, Path, int]]:
    return [(r[0], r[1], Path(r[2]), r[3]) for r in rows("SELECT id, word, folder, support FROM rule ORDER BY id")]


# ── desk 的改名记录（只读） ───────────────────────

def desk_moves(since: int) -> tuple[list[tuple[Path, Path]], int]:
    """desk 的 tidy、project 在 since 之后改过的名字，和现在记到第几条。没有或格式变了就当不知道。"""
    db = Path(os.environ.get("XDG_STATE_HOME") or config.home() / ".local/state") / "tidy/state.db"
    if not db.is_file():
        return [], since
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as con:
            got = con.execute("SELECT id, src, dst FROM journal WHERE id > ? ORDER BY id", (since,)).fetchall()
    except sqlite3.Error:
        return [], since
    return [(Path(s), Path(d)) for _, s, d in got], max([since, *(i for i, _, _ in got)])
