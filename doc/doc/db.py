"""档案库：一个 SQLite 文件。写入都由 journal 一起提交，这里只管打开、查询、备份和恢复。"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

from . import DocError, config

APP_ID, SCHEMA_VERSION = 0x444F4331, 1
SCHEMA = Path(__file__).with_name("schema.sql")
TABLES = ("archive", "version", "file", "link", "counter", "price", "bundle")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex


def path() -> Path:
    return config.home() / "doc.db"


def _prepare(con: sqlite3.Connection) -> sqlite3.Connection:
    con.row_factory = sqlite3.Row
    con.isolation_level = None
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=5000")
    return con


def _create(con: sqlite3.Connection) -> None:
    con.executescript(f"BEGIN; {SCHEMA.read_text(encoding='utf-8')} PRAGMA application_id={APP_ID}; PRAGMA user_version={SCHEMA_VERSION}; COMMIT;")


def check(con: sqlite3.Connection, name) -> None:
    try:
        app, ver = (con.execute(f"PRAGMA {x}").fetchone()[0] for x in ("application_id", "user_version"))
        if app != APP_ID:
            raise DocError(f"{name} 不是 doc 的档案库")
        if ver != SCHEMA_VERSION:
            raise DocError(f"{name} 的版本是 {ver}，这个 doc 只认版本 {SCHEMA_VERSION}")
        if (bad := con.execute("PRAGMA integrity_check").fetchone()[0]) != "ok" or con.execute("PRAGMA foreign_key_check").fetchone():
            raise DocError(f"{name} 已损坏：{bad}；用 doc config restore 恢复备份")
    except sqlite3.DatabaseError as e:
        raise DocError(f"{name} 读不了：{e}；用 doc config restore 恢复备份") from None


def connect(write: bool = False) -> sqlite3.Connection:
    """还没有库时，只读和预览用内存里的空库，不留下文件。"""
    f = path()
    if any(p in ("Mobile Documents", "CloudStorage", "Dropbox", "OneDrive") for p in f.expanduser().resolve().parts):
        raise DocError(f"档案库不能放在同步盘里：{f}；把备份放过去就行（doc config backup <文件>）")
    if not f.is_file():
        if not write:
            con = _prepare(sqlite3.connect(":memory:"))
            _create(con)
            return con
        f.parent.mkdir(parents=True, exist_ok=True)
        f.parent.chmod(0o700)
        tmp = f.with_name(f".new-{uuid.uuid4().hex}")
        with closing(_prepare(sqlite3.connect(tmp))) as con:
            _create(con)
        tmp.chmod(0o600)
        try:
            os.link(tmp, f)
        except FileExistsError:
            pass
        tmp.unlink()
    con = _prepare(sqlite3.connect(f))
    try:
        app, ver = (con.execute(f"PRAGMA {x}").fetchone()[0] for x in ("application_id", "user_version"))
    except sqlite3.DatabaseError as e:
        con.close()
        raise DocError(f"档案库读不了：{e}；用 doc config restore 恢复备份") from None
    if (app, ver) != (APP_ID, SCHEMA_VERSION):
        con.close()
        raise DocError(f"{f} 不是这个版本的 doc 档案库")
    return con


def rows(sql: str, *args) -> list[dict]:
    with closing(connect()) as con:
        return [dict(r) for r in con.execute(sql, args)]


def one(sql: str, *args) -> dict | None:
    got = rows(sql, *args)
    return got[0] if got else None


def get(table: str, key: str) -> dict | None:
    if table not in TABLES:
        raise ValueError(table)
    return one(f"SELECT * FROM {table} WHERE id=?", key)


def load(text: str) -> dict:
    return json.loads(text or "{}")


def dump(data) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


def backup(out: Path) -> None:
    """整库复制到新文件，复制后核对。"""
    if not path().is_file():
        raise DocError("还没有档案库，没有可以备份的")
    if out.exists():
        raise DocError(f"已经有 {out}，没有覆盖")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}-{uuid.uuid4().hex}")
    try:
        with closing(sqlite3.connect(path())) as src, closing(sqlite3.connect(tmp)) as dst:
            src.backup(dst)
            check(dst, out.name)
        tmp.chmod(0o600)
        os.link(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


def verify(source: Path) -> dict[str, int]:
    """恢复前核对备份，返回各表条数。"""
    if not source.is_file():
        raise DocError(f"没有 {source}")
    with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as con:
        check(con, source.name)
        return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES}


def restore(source: Path) -> Path | None:
    """先备份现在的库（读不了就原样留一份），再整库换入。"""
    verify(source)
    kept = None
    if path().is_file():
        kept = config.home() / "backup" / f"恢复前-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
        try:
            backup(kept)
        except DocError:
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept = kept.with_name("损坏-" + kept.name)
            kept.write_bytes(path().read_bytes())
    path().parent.mkdir(parents=True, exist_ok=True)
    tmp = path().with_name(f".restore-{uuid.uuid4().hex}")
    try:
        with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as src, closing(sqlite3.connect(tmp)) as dst:
            src.backup(dst)
        tmp.chmod(0o600)
        os.replace(tmp, path())
    finally:
        tmp.unlink(missing_ok=True)
    return kept
