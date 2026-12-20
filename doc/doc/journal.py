"""改动都经过这里：先成为一串步骤（预览），再执行并记入历史；撤销前先核对每一步之后有没有人改过。

历史在 <状态目录>/history/<编号>/：op.json 和被覆盖文件的原文。程序从不直接删除文件，撤销「新建」时文件移进该目录。
档案库的改动是 kind=row 的步骤，记下整行的前后内容：和文件一起做、一起退，后来又改过的行不撤销。"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from . import DocError, config, db


def file_hash(path: Path) -> str | None:
    if not path.is_file():
        return None
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


@dataclass
class Step:
    kind: str  # write | copy | move | mkdir | row
    path: str  # 写入、新建的目标；move 的新位置；row 是 表/编号
    source: str = ""  # copy 的来源；move 的原位置
    note: str = ""
    before: str | None = None  # 执行前目标（move 时是来源）的哈希
    after: str | None = None
    blob: str = ""  # 原文在历史目录里的文件名
    folder: bool = False
    old: dict | None = None  # row：整行的前后内容
    new: dict | None = None
    data: bytes = field(default=b"", repr=False)

    def line(self) -> str:
        what = {"mkdir": "新建目录", "copy": "复制到", "row": "登记",
                "write": "新建" if self.before is None else "更新"}.get(self.kind)
        if self.kind == "row":
            return f"档案库 {self.note}"
        text = f"移动 {self.source} → {self.path}" if self.kind == "move" else f"{what} {self.path}"
        return text + (f"（{self.note}）" if self.note else "")


class Plan:
    """一次操作要做的步骤。加步骤时记下文件当时的哈希，执行时对不上就停。"""

    def __init__(self, title: str, project: Path | str = ""):
        self.title, self.project, self.steps, self.notes = title, str(project), [], []
        self.shared = False  # 不属于某个根目录的操作（改配置）

    def write(self, path: Path, data: str | bytes, note: str = "", seen: str | None | bool = False) -> None:
        """seen：读取内容时文件的哈希（没给就现在取）。"""
        raw = data.encode() if isinstance(data, str) else data
        before = file_hash(path) if seen is False else seen
        if before is not None and hashlib.sha256(raw).hexdigest() == before:
            return
        self.steps.append(Step("write", str(path), note=note, before=before, data=raw))

    def copy(self, source: Path, path: Path, note: str = "") -> None:
        self.steps.append(Step("copy", str(path), str(source), note, before=file_hash(source)))

    def move(self, source: Path, path: Path, note: str = "") -> None:
        self.steps.append(Step("move", str(path), str(source), note, before=file_hash(source), folder=source.is_dir()))

    def mkdir(self, path: Path) -> None:
        if not path.is_dir() and not any(s.kind == "mkdir" and s.path == str(path) for s in self.steps):
            self.steps.append(Step("mkdir", str(path)))

    def folder(self, path: Path) -> None:
        """目录连同缺的上级一起建。"""
        for d in reversed([path, *path.parents]):
            self.mkdir(d)

    def row(self, table: str, key: str, values: dict, note: str = "") -> dict:
        """新增或更新一行；同一次操作里先前写过的接着改。返回写入后的整行。"""
        at = f"{table}/{key}"
        mine = next((s for s in self.steps if s.kind == "row" and s.path == at), None)
        old = mine.new if mine else db.get(table, key)
        new = {**(old or {"id": key}), **values}
        if mine:
            mine.new = new
            mine.note = mine.note or note
        elif new != old:
            self.steps.append(Step("row", at, note=note, old=old, new=new))
        return new

    def lines(self) -> list[str]:
        return [s.line() for s in self.steps if s.kind != "row" or s.note] + [f"提示：{n}" for n in self.notes]


_scope = ""  # 这次运行的根目录：记进每个操作，历史和撤销只看同一根目录的


def scope(root: Path | None) -> None:
    global _scope
    _scope = str(root or "")


def _root() -> Path:
    return config.state_dir() / "history"


@contextmanager
def lock() -> Iterator[None]:
    config.state_dir().mkdir(parents=True, exist_ok=True)
    config.state_dir().chmod(0o700)  # 历史里有内部成本
    with (config.state_dir() / "lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise DocError("另一个 doc 正在写入，等它结束再试") from None
        yield


def atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".doc-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _save(op: dict) -> None:
    folder = _root() / op["id"]
    atomic(folder / "op.json", json.dumps(op, ensure_ascii=False, indent=1).encode())


def _open(title: str, project: str, shared: bool = False) -> dict:
    base = datetime.now().strftime("%Y%m%d-%H%M%S")
    for n in range(1, 1000):
        name = base if n == 1 else f"{base}-{n}"
        try:
            (_root() / name).mkdir(parents=True)
        except FileExistsError:
            continue
        op = {"id": name, "time": datetime.now().isoformat(timespec="microseconds"), "title": title,
              "project": project, "root": "" if shared else _scope, "status": "执行中", "steps": []}
        _save(op)
        return op
    raise DocError("历史编号用尽，稍后再试")


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _same(a: Path, b: Path) -> bool:
    """只改大小写或写法时，文件系统认为新旧是同一个。"""
    return a.exists() and b.exists() and a.samefile(b)


def _get(con: sqlite3.Connection, at: str) -> dict | None:
    table, _, key = at.partition("/")
    if table not in db.TABLES:
        raise DocError(f"档案库没有 {table}")
    got = con.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
    return dict(got) if got else None


def _put(con: sqlite3.Connection, at: str, row: dict | None) -> None:
    table, _, key = at.partition("/")
    if row is None:
        con.execute(f"DELETE FROM {table} WHERE id=?", (key,))
    elif _get(con, at) is None:
        con.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
    else:
        con.execute(f"UPDATE {table} SET {','.join(f'{k}=?' for k in row)} WHERE id=?", (*row.values(), key))


def _rows_in(steps: list[Step]) -> None:
    """档案库的改动在一个事务里做：有一行在预览后变过就整笔不写。"""
    if not steps:
        return
    with closing(db.connect(write=True)) as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            for s in steps:
                now = _get(con, s.path)
                if now != s.old if s.old else now is not None:
                    raise DocError("档案在预览之后被改过，没有写入；重新运行一次")
                _put(con, s.path, s.new)
            con.execute("COMMIT")
        except sqlite3.IntegrityError as e:
            con.execute("ROLLBACK")
            raise DocError("这个编号已经有档案用了，换一个，或重新运行一次" if "archive.no" in str(e) else f"档案库不接受：{e}") from None
        except sqlite3.Error as e:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise DocError(f"档案库写不了：{e}") from None
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise


def _row_conflicts(con: sqlite3.Connection, steps: list[dict]) -> list[str]:
    """撤销前：行还是当时写的样子，也没有别的档案指着它。计数器只会往前走，不算冲突。"""
    out = []
    for s in steps:
        if s["path"].startswith("counter/"):
            continue
        if _get(con, s["path"]) != s["new"]:
            out.append(f"{s['note'] or s['path']}：之后又改过")
    return out


def _rows_out(steps: list[dict]) -> None:
    if not steps:
        return
    with closing(db.connect(write=True)) as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            if why := _row_conflicts(con, steps):
                raise DocError("不能撤销：\n  " + "\n  ".join(why))
            for s in reversed(steps):
                if s["path"].startswith("counter/") and _get(con, s["path"]) != s["new"]:
                    continue  # 后面又发过号，这个号就空着
                _put(con, s["path"], s["old"])
            con.execute("COMMIT")
        except sqlite3.IntegrityError:
            con.execute("ROLLBACK")
            raise DocError("不能撤销：后来的档案、版本或关联还用着它，先撤销那些") from None
        except BaseException:
            con.execute("ROLLBACK")
            raise


def _guard(steps: list[Step]) -> None:
    """接管的原件和人工确认的签署件只登记，不改写、不移走；不管哪个命令来写都挡在这里。"""
    with closing(db.connect()) as con:
        for s in steps:
            for at in {s.path, s.source} if s.kind == "move" else {s.path} if s.kind == "write" and s.before is not None else ():
                if got := con.execute("SELECT role FROM file WHERE path=? AND role IN ('原件','签署件')", (at,)).fetchone():
                    raise DocError(f"{at} 是登记的{got[0]}，不能改写；换一个文件名")


def _do(step: Step, folder: Path, n: int) -> None:
    path = Path(step.path)
    if step.kind == "mkdir":
        path.mkdir()
    elif step.kind == "write":
        if file_hash(path) != step.before or (step.before is None and _exists(path)):
            raise DocError(f"{path} 在预览之后被改过，没有覆盖；重新运行一次")
        if step.before is not None:
            step.blob = f"{n}.before"
            shutil.copy2(path, folder / step.blob)
        atomic(path, step.data)
        step.after = file_hash(path)
    elif step.kind == "copy":
        if _exists(path):
            raise DocError(f"已经有 {path}，没有覆盖")
        if file_hash(Path(step.source)) != step.before:
            raise DocError(f"{step.source} 在预览之后被改过；重新运行一次")
        tmp = path.with_name(f".doc-{n}-{os.getpid()}")
        try:
            shutil.copy2(step.source, tmp)
            os.rename(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        step.after = file_hash(path)
    elif step.kind == "move":
        source = Path(step.source)
        if not _exists(source):
            raise DocError(f"{source} 不在了；重新运行一次")
        if not step.folder and file_hash(source) != step.before:
            raise DocError(f"{source} 在预览之后被改过；重新运行一次")
        if _exists(path) and not _same(source, path):
            raise DocError(f"已经有 {path}，没有覆盖")
        shutil.move(source, path)
        step.after = step.before


def _undo(step: dict, folder: Path, n: int) -> None:
    path = Path(step["path"])
    if step["kind"] == "mkdir":
        if path.is_dir() and not [p for p in path.iterdir() if p.name != ".DS_Store"]:
            (path / ".DS_Store").unlink(missing_ok=True)
            path.rmdir()
    elif step["kind"] == "write" and step["blob"]:
        atomic(path, (folder / step["blob"]).read_bytes())
    elif step["kind"] in ("write", "copy"):
        shutil.move(path, folder / f"{n}.undone")
    elif step["kind"] == "move":
        shutil.move(path, step["source"])


def apply(plan: Plan) -> str:
    """执行并记入历史，返回操作编号。中途出错时把做完的步骤退回去。"""
    with lock():
        _guard(plan.steps)
        op = _open(plan.title, plan.project, plan.shared)
        folder = _root() / op["id"]
        try:
            files, rows = [s for s in plan.steps if s.kind != "row"], [s for s in plan.steps if s.kind == "row"]
            for n, step in enumerate(files):
                _do(step, folder, n)
                op["steps"].append({k: v for k, v in asdict(step).items() if k != "data"})
                _save(op)
            _rows_in(rows)
            op["steps"] += [{k: v for k, v in asdict(s).items() if k != "data"} for s in rows]
        except (OSError, DocError) as e:
            stuck = []
            for n in range(len(op["steps"]) - 1, -1, -1):
                try:
                    _undo(op["steps"][n], folder, n)
                except OSError as err:
                    stuck.append(f"{op['steps'][n]['path']}：{err}")
            op["status"] = "失败，未能全部退回" if stuck else "失败，已退回"
            _save(op)
            tail = "\n没能退回：" + "；".join(stuck) if stuck else "\n已经退回，没有留下改动"
            raise DocError(f"{e}{tail}") from e
        op["status"] = "完成"
        _save(op)
        return op["id"]


def here(op: dict) -> bool:
    return not _scope or op.get("root", "") in ("", _scope)


def operations(project: str = "") -> list[dict]:
    """所有根目录的操作，从新到旧。"""
    out = []
    for f in _root().glob("*/op.json") if _root().is_dir() else ():
        try:
            op = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not project or project in op["title"] or project in op["project"] or any(project in s["path"] for s in op["steps"]):
            out.append(op)
    return sorted(out, key=lambda o: o["time"], reverse=True)


def undoable(op: dict) -> bool:
    return op["status"] in ("完成", "执行中") and bool(op["steps"])


def _paths(op: dict) -> set[Path]:
    """动过内容的位置；新建目录不算，撤销时只收空目录。"""
    return {Path(p) for s in op["steps"] if s["kind"] in ("write", "copy", "move")
            for p in ((s["path"], s["source"]) if s["kind"] == "move" else (s["path"],))}


def conflicts(op: dict) -> list[str]:
    """为什么现在不能撤销；空列表表示可以。"""
    if not undoable(op):
        return [f"操作 {op['id']} 的状态是「{op['status']}」，不能撤销"]
    mine = _paths(op)
    out = [f"之后的操作 {o['id']}（{o['title']}）也动过这些文件，先撤销它" for o in operations()
           if o["time"] > op["time"] and undoable(o)
           and any(a == b or a in b.parents or b in a.parents for a in mine for b in _paths(o))]
    if out:
        return out
    steps = [s for s in op["steps"] if s["kind"] in ("write", "copy", "move")]
    for i, s in enumerate(steps):
        at = Path(s["path"])
        for later in steps[i + 1:]:  # 同一次操作里后来又移走的，到新位置去看
            src = Path(later["source"]) if later["kind"] == "move" else None
            if src and (at == src or src in at.parents):
                at = Path(later["path"]) / at.relative_to(src)
        if not _exists(at):
            out.append(f"{at} 不在了")
        elif not s["folder"] and file_hash(at) != s["after"]:
            out.append(f"{at} 之后被改过")
        if s["kind"] == "move":
            source = Path(s["source"])
            refilled = any(source == Path(x["path"]) for x in steps[i + 1:])
            if not refilled and _exists(source) and not _same(source, at):
                out.append(f"原位置 {source} 已经有别的文件")
    if rows := [s for s in op["steps"] if s["kind"] == "row"]:
        with closing(db.connect()) as con:
            out += _row_conflicts(con, rows)
    return out


def find(op_id: str = "") -> dict:
    ops = operations()
    op = next((o for o in ops if (o["id"] == op_id if op_id else undoable(o) and here(o))), None)
    if op is None:
        raise DocError(f"没有操作 {op_id}" if op_id else "没有可以撤销的操作")
    if not here(op):
        raise DocError(f"操作 {op_id} 属于另一个根目录 {op['root']}；确实要撤销就加 --root {op['root']}")
    return op


def undo(op: dict) -> None:
    with lock():
        if why := conflicts(op):
            raise DocError("不能撤销：\n  " + "\n  ".join(why))
        folder = _root() / op["id"]
        op["status"] = "撤销中"
        _save(op)
        try:
            _rows_out([s for s in op["steps"] if s["kind"] == "row"])
        except DocError:
            op["status"] = "完成"
            _save(op)
            raise
        for n in range(len(op["steps"]) - 1, -1, -1):
            _undo(op["steps"][n], folder, n)
        op["status"] = "已撤销"
        op["undone"] = datetime.now().isoformat(timespec="seconds")
        _save(op)
