"""主库：一个 SQLite 文件。每次写入是一张单据、一个事务；预览就是真做一遍再回滚，所以和执行的结果一致。"""
from __future__ import annotations

import fcntl
import getpass
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from .base import Conflict, Duplicate, StockError, day, now, today

APP_ID, SCHEMA_VERSION = 0x53544B31, 1
SCHEMA = Path(__file__).with_name("schema.sql")
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
PREFIX = {"采购": "CG", "入库": "RK", "直发": "ZF", "期初": "QC", "领用": "LY", "消耗": "XH", "退库": "TK", "借出": "JC", "归还": "GH", "调拨": "DB",
          "到货": "DH", "报废": "BF", "盘点": "PD", "调整": "TZ", "质检": "ZJ", "采购退货": "TH", "预留": "YL", "释放": "SF", "需求": "XQ", "付款": "FK",
          "退款": "SK", "核销": "HX", "报销": "BX", "发票": "FP", "报价": "BJ", "改价": "GJ", "冲销": "CX", "资料": "ZL", "扫描": "SM", "恢复": "HF"}
MASTER = {"company", "location", "project", "supplier", "item", "barcode", "pack", "po", "po_line", "batch", "pay", "scan", "serialno", "stock", "setting"}


def home() -> Path:
    return Path(os.environ.get("STOCK_HOME") or Path.home() / ".local/share/stock").expanduser()


def db_path() -> Path:
    return home() / "stock.db"


def state_dir() -> Path:
    return Path(os.environ.get("STOCK_STATE") or Path.home() / ".local/state/stock").expanduser()


def refuse_synced(path: Path) -> None:
    """主库不能放在会被同步盘改写的位置：同步会拆散数据库文件。"""
    full = path.expanduser().resolve()
    if any(part in ("Mobile Documents", "CloudStorage", "Dropbox", "OneDrive") for part in full.parts):
        raise StockError(f"主库不能放在 iCloud 或其他同步盘里：{full}；换成本机目录，再用 config backup 把备份放过去")


def device_id(create: bool) -> str:
    f = state_dir() / "device"
    if f.is_file() and re.fullmatch(f"[{ALPHABET}]{{4}}", got := f.read_text().strip()):
        return got
    if not create:
        return "0000"
    f.parent.mkdir(parents=True, exist_ok=True)
    got = "".join(secrets.choice(ALPHABET) for _ in range(4))
    f.write_text(got + "\n")
    return got


def _prepare(con: sqlite3.Connection) -> sqlite3.Connection:
    con.row_factory = sqlite3.Row
    con.isolation_level = None
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=10000")
    return con


def _create(con: sqlite3.Connection) -> None:
    con.executescript("BEGIN IMMEDIATE;" + SCHEMA.read_text(encoding="utf-8") + f"""
        INSERT INTO meta VALUES('rev','0'),('library','{uuid.uuid4()}'),('created','{now()}');
        PRAGMA application_id={APP_ID}; PRAGMA user_version={SCHEMA_VERSION}; COMMIT;""")


@contextmanager
def exclusive():
    """跨进程互斥：写入、预览和恢复都先拿这把锁，恢复换库时不会有别的写入夹在中间。进程退出时系统自动放开。"""
    wait = float(os.environ.get("STOCK_LOCK_WAIT") or 10)
    refuse_synced(db_path())
    home().mkdir(parents=True, exist_ok=True)
    with open(home() / ".lock", "a") as f:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Conflict("另一个 stock 正在写入或恢复，稍后再试；这次没有改动") from None
                time.sleep(0.05)
        yield


def copy_db(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
    """整库复制，目标要么全换要么不变。对方一直占用时报错退出，不无限等。"""
    end = time.monotonic() + float(os.environ.get("STOCK_LOCK_WAIT") or 10)

    def step(status, remaining, total):
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() >= end:
            raise Conflict("数据库正被别的程序占用，没有完成，原来的库没有变")

    src.backup(dst, progress=step, sleep=0.05)


def check_file(con: sqlite3.Connection, name) -> None:
    try:
        app, ver = con.execute("PRAGMA application_id").fetchone()[0], con.execute("PRAGMA user_version").fetchone()[0]
        if app != APP_ID:
            raise StockError(f"{name} 不是 stock 的库")
        if ver != SCHEMA_VERSION:
            raise StockError(f"{name} 的版本是 {ver}，这个 stock 只认版本 {SCHEMA_VERSION}")
        if (bad := con.execute("PRAGMA integrity_check").fetchone()[0]) != "ok" or con.execute("PRAGMA foreign_key_check").fetchone():
            raise StockError(f"{name} 已损坏：{bad}")
    except sqlite3.DatabaseError as e:
        raise StockError(f"{name} 读不了：{e}") from None


def connect(write: bool = False) -> sqlite3.Connection:
    """打开主库。还没有库时，读和预览用内存里的空库，不留下文件；真正写入才创建。"""
    path = db_path()
    refuse_synced(path)
    if not path.is_file():
        if not write:
            con = _prepare(sqlite3.connect(":memory:"))
            _create(con)
            return con
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        tmp = path.with_name(f".new-{uuid.uuid4().hex}")
        with closing(_prepare(sqlite3.connect(tmp))) as con:
            _create(con)
        try:
            os.link(tmp, path)  # 两个进程同时新建时只有一个成功
        except FileExistsError:
            pass
        tmp.unlink()
        path.chmod(0o600)
    con = _prepare(sqlite3.connect(path))
    try:
        app, ver = con.execute("PRAGMA application_id").fetchone()[0], con.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.DatabaseError as e:
        con.close()
        raise StockError(f"{path} 读不了：{e}；用 stock config restore <备份> 恢复") from None
    if app != APP_ID or ver != SCHEMA_VERSION:
        con.close()
        raise StockError(f"{path} 不是这个版本的 stock 库")
    return con


class Db:
    """一次读或写。写入时 doc() 开单据，其余方法都记在这张单据名下。"""

    def __init__(self, con: sqlite3.Connection, real: bool = False):
        self.con, self.real = con, real
        self.device = device_id(real)
        self.docs: list[dict] = []
        self.lines: list[str] = []
        self.warnings: list[str] = []
        self.data: dict = {}
        self.touched: set[tuple[int, int]] = set()

    # ── 读 ──
    def all(self, sql: str, *args) -> list[sqlite3.Row]:
        return self.con.execute(sql, args).fetchall()

    def one(self, sql: str, *args) -> sqlite3.Row | None:
        return self.con.execute(sql, args).fetchone()

    def val(self, sql: str, *args):
        row = self.con.execute(sql, args).fetchone()
        return row[0] if row else None

    def get(self, table: str, pk: int) -> sqlite3.Row:
        return self.one(f"SELECT * FROM {table} WHERE id=?", pk)

    def setting(self, key: str, default: str = "") -> str:
        return self.val("SELECT value FROM setting WHERE key=?", key) or default

    @property
    def rev(self) -> int:
        return int(self.val("SELECT value FROM meta WHERE key='rev'"))

    # ── 写 ──
    def say(self, text: str) -> None:
        self.lines.append(text)

    def warn(self, text: str) -> None:
        self.warnings.append(text)

    def doc(self, kind: str, date: str | None = None, note: str = "", source: str | None = None, summary: str = "", reverses: int | None = None) -> int:
        if source and (old := self.one("SELECT no,date FROM doc WHERE source_key=? AND status='有效'", source)):
            raise Duplicate(f"已经登记过：{old['no']}（{old['date']}），没有重复入账；要重来先 stock undo {old['no']}")
        date = day(date) or today()
        no = self.number(PREFIX[kind] + "-" + date.replace("-", ""), "doc", "no")
        who = os.environ.get("STOCK_OPERATOR") or self.setting("操作人") or getpass.getuser()
        self.con.execute("INSERT INTO doc(no,uid,kind,date,created_at,operator,device,reverses,source_key,summary,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (no, str(uuid.uuid4()), kind, date, now(), who, self.device, reverses, source, summary, note or ""))
        pk = self.con.execute("SELECT last_insert_rowid()").fetchone()[0]
        self.docs.append({"单号": no, "类型": kind})
        return pk

    def number(self, prefix: str, table: str, column: str) -> str:
        """全局编号：前缀-本机设备号-流水；不同设备各编各的，不会撞号。"""
        head = f"{prefix}-{self.device}-"
        last = self.val(f"SELECT max(CAST(substr({column},?) AS INTEGER)) FROM {table} WHERE substr({column},1,?)=?", len(head) + 1, len(head), head)
        return f"{head}{(last or 0) + 1:04d}"

    def insert(self, table: str, doc: int | None = None, **values) -> int:
        """新增一行。资料类的表同时记下改动，供冲销时还原。"""
        names = ",".join(values)
        try:
            pk = self.con.execute(f"INSERT INTO {table}({names}) VALUES({','.join('?' * len(values))})", tuple(values.values())).lastrowid
        except sqlite3.IntegrityError as e:
            raise Conflict(f"{table} 有相同或不合规则的记录：{e}") from None
        if doc and table in MASTER:
            self.con.execute("INSERT INTO change(doc_id,tbl,pk,before,after) VALUES(?,?,?,NULL,?)", (doc, table, pk, json.dumps(values, ensure_ascii=False)))
        return pk

    def update(self, doc: int, table: str, pk: int, **values) -> bool:
        """修改一行并记下前后值；版本号加一。没有变化时返回 False。"""
        row = self.get(table, pk)
        new = {k: v for k, v in values.items() if row[k] != v}
        if not new:
            return False
        sets = ",".join(f"{k}=?" for k in new) + (",version=version+1" if "version" in row.keys() else "")
        try:
            self.con.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*new.values(), pk))
        except sqlite3.IntegrityError as e:
            raise Conflict(f"改不了：{e}") from None
        self.con.execute("INSERT INTO change(doc_id,tbl,pk,before,after) VALUES(?,?,?,?,?)",
                         (doc, table, pk, json.dumps({k: row[k] for k in new}, ensure_ascii=False), json.dumps(new, ensure_ascii=False)))
        return True

    def depend(self, doc: int, on: int | None) -> None:
        """记下 doc 以 on 为前提：on 要先等 doc 冲销才能冲销。"""
        if on and on != doc:
            self.con.execute("INSERT OR IGNORE INTO dep VALUES(?,?)", (doc, on))

    def summary(self, doc: int, text: str) -> None:
        self.con.execute("UPDATE doc SET summary=? WHERE id=?", (text, doc))

    def find_doc(self, no: str, kinds: tuple[str, ...] = (), alive: bool = True) -> sqlite3.Row:
        """按单号找单据；只写末尾几位时要唯一。"""
        no = (no or "").strip()
        if not no:
            raise StockError("要写单号；用 stock history 查")
        row = self.one("SELECT * FROM doc WHERE no=?", no.upper())
        if not row:
            got = self.all("SELECT * FROM doc WHERE no LIKE ? ESCAPE '\\'", "%" + re.sub(r"([%_\\])", r"\\\1", no.upper()))
            got = [x for x in got if not kinds or x["kind"] in kinds]
            if len(got) != 1:
                raise StockError(f"没有单据 {no}，用 stock history 查" if not got else f"{no} 对得上 {len(got)} 张单据，请写完整单号：" + "、".join(x["no"] for x in got[:5]))
            row = got[0]
        if kinds and row["kind"] not in kinds:
            raise StockError(f"{row['no']} 是{row['kind']}单，这里要 {'、'.join(kinds)} 单")
        if alive and row["status"] != "有效":
            raise StockError(f"{row['no']} 已冲销")
        return row


def read() -> Db:
    db = Db(connect())
    db.con.execute("BEGIN")
    return db


def execute(work, real: bool, expect: int | None = None) -> Db:
    """做一次写入。real=False 时做完回滚，只拿结果；expect 是预览时的库版本，之后有人改过就停下。"""
    if not real and not db_path().is_file():
        return _execute(work, False, expect)  # 还没有库：在内存里预览，不留下文件
    with exclusive():
        return _execute(work, real, expect)


def _execute(work, real: bool, expect: int | None) -> Db:
    if real:
        daily_backup()
    con = connect(write=real)
    try:
        con.execute("BEGIN IMMEDIATE")
        db = Db(con, real)
        before = db.rev
        if expect is not None and expect != before:
            raise Conflict(f"预览之后库被改过（版本 {expect} → {before}），请重新预览")
        work(db)
        con.execute("UPDATE meta SET value=? WHERE key='rev'", (str(before + 1),))
        db.data["库版本"] = before
        con.execute("COMMIT" if real and db.docs else "ROLLBACK")
        return db
    except sqlite3.OperationalError as e:
        raise (Conflict("数据库正被别的程序占用，稍后再试") if "locked" in str(e) else StockError(f"数据库出错，没有写入：{e}")) from None
    except sqlite3.IntegrityError as e:
        raise StockError(f"数量或金额不合规则，没有写入：{e}") from None
    finally:
        if con.in_transaction:
            con.execute("ROLLBACK")
        con.close()


# ── 备份和恢复 ──

def sha256(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def backup(target: Path) -> Path:
    """整库一致备份；先写临时文件、核对完整，再改名，不覆盖已有文件。"""
    if not db_path().is_file():
        raise StockError("还没有库，没有可备份的内容")
    target = target.expanduser()
    if target.exists():
        raise StockError(f"{target} 已存在，不覆盖")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.part")
    try:
        with closing(sqlite3.connect(f"{db_path().resolve().as_uri()}?mode=ro", uri=True)) as src, closing(sqlite3.connect(tmp)) as dst:
            copy_db(src, dst)
            check_file(dst, target.name)
        tmp.chmod(0o600)
        os.link(tmp, target)
    except FileExistsError:
        raise StockError(f"{target} 已存在，不覆盖") from None
    finally:
        tmp.unlink(missing_ok=True)
    return target


def daily_backup(keep: int = 30) -> None:
    """每天第一次写入前自动备份一份改动前的库。"""
    folder = home() / "backup"
    target = folder / f"auto-{today()}.db"
    if target.exists() or not db_path().is_file():
        return
    try:
        backup(target)
    except StockError:
        if not target.exists():  # 另一个进程刚备好同一天的，不算错
            raise
    for old in sorted(folder.glob("auto-*.db"))[:-keep]:
        old.unlink()


def _corrupt(e: sqlite3.Error) -> bool:
    """只有 SQLite 明确说文件坏了才算坏；占用、没权限、磁盘满都不算。"""
    code = getattr(e, "sqlite_errorcode", None)
    return code is not None and code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def live_state() -> tuple[str, int, bool]:
    """现在的库：（状态标记，版本，是否确实损坏）。认不出是什么问题时报错，不当成损坏。"""
    path = db_path()
    if not path.exists():
        return "没有库", 0, False
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=5)) as con:
            app, ver = con.execute("PRAGMA application_id").fetchone()[0], con.execute("PRAGMA user_version").fetchone()[0]
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                return f"损坏:{sha256(path)}", 0, True
            if app != APP_ID or ver != SCHEMA_VERSION:
                raise StockError(f"{path} 没有损坏，但不是这个版本的 stock 库；没有恢复，请先确认它是什么")
            meta = dict(con.execute("SELECT key,value FROM meta").fetchall())
            return f"{meta['library']}:{meta['rev']}", int(meta["rev"]), False
    except sqlite3.Error as e:
        if _corrupt(e):
            return f"损坏:{sha256(path)}", 0, True
        raise Conflict(f"现在的库暂时读不了（{e}），没有恢复，原库没有变") from None


def restore(source: Path, real: bool, live: str | None = None, digest: str | None = None) -> dict:
    """从备份恢复。live、digest 是预览时现在的库和备份文件的标记，执行时在锁内重新核对，变了就停。

    换库是最后一步：之前任何失败（备份不了、占用、磁盘满）都不碰主库；只有主库确实损坏时才整个替换，坏的原样另存。"""
    source = source.expanduser()
    refuse_synced(db_path())
    if not source.is_file():
        raise StockError(f"没有这个备份：{source}")
    if source.resolve() == db_path().resolve():
        raise StockError("这就是正在用的库")
    if any(Path(f"{source}{x}").exists() for x in ("-journal", "-wal")):
        raise StockError(f"{source.name} 还有没写完的日志文件，不是完整的备份")
    with exclusive():
        tmp = db_path().with_name(f".restore-{uuid.uuid4().hex}")
        try:
            shutil.copyfile(source, tmp)  # 核对的和换进去的是同一份内容
            tmp.chmod(0o600)
            got = sha256(tmp)
            if digest is not None and digest != got:
                raise Conflict("预览之后备份文件变过，没有恢复，请重新预览")
            mark, rev, broken = live_state()
            if live is not None and live != mark:
                raise Conflict("预览之后库里有新的改动，没有恢复，请重新预览")
            with closing(_prepare(sqlite3.connect(tmp))) as ready:
                check_file(ready, source.name)
                out = {"备份单据数": ready.execute("SELECT count(*) FROM doc").fetchone()[0], "备份最后单据": ready.execute("SELECT max(created_at) FROM doc").fetchone()[0] or "",
                       "现在的库": mark, "备份指纹": got, "主库损坏": broken}
                if not real:
                    return out
                stamp = re.sub(r"\D", "", now())[:14] + "-" + secrets.token_hex(2)
                if not broken and mark != "没有库":  # 备份不了就停，不往下走
                    out["恢复前备份"] = str(backup(home() / "backup" / f"before-restore-{stamp}.db"))
                ready.execute("BEGIN IMMEDIATE")
                db = Db(ready, True)
                db.doc("恢复", note=f"从 {source.name} 恢复", summary=f"从备份恢复（{out['备份单据数']} 张单据）")
                # 版本只增不减，恢复前的预览都会失效；主库损坏时不知道它到了几，跳过一大段
                ready.execute("UPDATE meta SET value=? WHERE key='rev'", (str(max(rev, db.rev) + (1_000_000 if broken else 1)),))
                ready.execute("COMMIT")
                check_file(ready, source.name)
                if not broken and mark != "没有库":
                    with closing(sqlite3.connect(db_path(), timeout=1)) as now_db:
                        copy_db(ready, now_db)
                    return out
            if broken:
                out["损坏的库"] = str(_replace_broken(tmp, stamp))
            else:
                os.link(tmp, db_path())
            return out
        except (sqlite3.Error, OSError) as e:
            raise StockError(f"恢复没有完成，原来的库没有变：{e}") from None
        finally:
            tmp.unlink(missing_ok=True)


def _replace_broken(ready: Path, stamp: str) -> Path:
    """主库确实损坏：先复制一份留存，再原子替换。旧日志要跟着移开，否则会被套到新库上；替换不成就放回去。"""
    path = db_path()
    kept = home() / "backup" / f"broken-{stamp}.db"
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, kept)
    moved = []
    try:
        for x in ("-journal", "-wal", "-shm"):
            if (old := Path(f"{path}{x}")).exists():
                old.rename(f"{kept}{x}")
                moved.append((Path(f"{kept}{x}"), old))
        os.replace(ready, path)
    except OSError:
        for a, b in moved:
            a.rename(b)
        raise
    return kept
