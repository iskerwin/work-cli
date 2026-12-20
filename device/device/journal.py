"""改动都经过这里：先成为一串步骤（预览），确认后执行并记入历史；撤销前先核对每一步之后有没有人改过。

历史在 <状态目录>/history/<编号>/：op.json 和被覆盖文件的原文。程序从不直接删除文件，撤销「新建」时文件移进该目录。
外部命令（平台上传、doc、vault 等）只记结果，不由 device 代撤销。"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from . import DeviceError, paths


def file_hash(path: Path) -> str | None:
    path = Path(path)
    if not path.is_file():
        return None
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


@dataclass
class Step:
    kind: str  # write | copy | move | mkdir
    path: str  # 写入、新建的目标；move 的新位置
    source: str = ""  # copy 的来源；move 的原位置
    note: str = ""
    before: str | None = None  # 执行前目标（move、copy 时是来源）的哈希
    after: str | None = None
    blob: str = ""  # 原文在历史目录里的文件名
    data: bytes = field(default=b"", repr=False)

    def line(self) -> str:
        what = {"mkdir": "新建目录", "copy": "复制到", "write": "新建" if self.before is None else "更新"}.get(self.kind)
        text = f"移动 {self.source} → {self.path}" if self.kind == "move" else f"{what} {self.path}"
        return text + (f"（{self.note}）" if self.note else "")


class Plan:
    """一次操作要做的步骤。加步骤时记下文件当时的哈希，执行时对不上就停。"""

    def __init__(self, title: str, project: Path | str = ""):
        self.title, self.project, self.steps, self.notes = title, str(project), [], []
        self.details: list[str] = []  # 预览里逐条列出的改动（字段、设备）
        self.events: list[dict] = []  # 写进变更记录的事件（执行时补上操作编号）
        self.ref = ""  # 预先定下的操作编号（写进清单的变更记录时用）
        self.guards: list = []  # 执行前（已加锁）再核对一次的条件，不满足时抛错，什么都不写

    def write(self, path: Path, data: str | bytes, note: str = "", seen: str | None | bool = False) -> None:
        """seen：读取内容时文件的哈希（没给就现在取）。内容不变时不加步骤。"""
        raw = data.encode() if isinstance(data, str) else data
        before = file_hash(path) if seen is False else seen
        if before is not None and hashlib.sha256(raw).hexdigest() == before:
            return
        self.steps.append(Step("write", str(path), note=note, before=before, data=raw))

    def copy(self, source: Path, path: Path, note: str = "") -> None:
        self.steps.append(Step("copy", str(path), str(source), note, before=file_hash(source)))

    def move(self, source: Path, path: Path, note: str = "") -> None:
        self.steps.append(Step("move", str(path), str(source), note, before=file_hash(source)))

    def mkdir(self, path: Path) -> None:
        if not path.is_dir() and not any(s.kind == "mkdir" and s.path == str(path) for s in self.steps):
            for parent in reversed([p for p in path.parents if not p.exists()]):
                self.mkdir(parent)
            self.steps.append(Step("mkdir", str(path)))

    def lines(self) -> list[str]:
        return [*self.details, *(s.line() for s in self.steps), *(f"提示：{n}" for n in self.notes)]


def _root() -> Path:
    return paths.state_dir() / "history"


@contextmanager
def lock() -> Iterator[None]:
    paths.state_dir().mkdir(parents=True, exist_ok=True)
    with (paths.state_dir() / "lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise DeviceError("另一个 device 正在写入，等它结束再试") from None
        yield


def atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".device-")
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
    atomic(_root() / op["id"] / "op.json", json.dumps(op, ensure_ascii=False, indent=1).encode())


_issued: set[str] = set()


def new_id() -> str:
    base = datetime.now().strftime("%Y%m%d-%H%M%S")
    for n in range(1, 1000):
        name = base if n == 1 else f"{base}-{n}"
        if not (_root() / name).exists() and name not in _issued:
            _issued.add(name)
            return name
    raise DeviceError("历史编号用尽，稍后再试")


def _open(title: str, project: str, op_id: str = "") -> dict:
    name = op_id if op_id and not (_root() / op_id).exists() else new_id()
    (_root() / name).mkdir(parents=True)
    op = {"id": name, "time": datetime.now().isoformat(timespec="microseconds"), "title": title,
          "project": project, "status": "执行中", "steps": []}
    _save(op)
    return op


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _do(step: Step, folder: Path, n: int) -> None:
    path = Path(step.path)
    if step.kind == "mkdir":
        path.mkdir()
    elif step.kind == "write":
        if file_hash(path) != step.before or (step.before is None and _exists(path)):
            raise DeviceError(f"{path} 在预览之后被改过，没有覆盖；重新运行一次")
        if step.before is not None:
            step.blob = f"{n}.before"
            shutil.copy2(path, folder / step.blob)
        atomic(path, step.data)
        step.after = file_hash(path)
    elif step.kind == "copy":
        if _exists(path):
            raise DeviceError(f"已经有 {path}，没有覆盖")
        if file_hash(Path(step.source)) != step.before:
            raise DeviceError(f"{step.source} 在预览之后被改过；重新运行一次")
        tmp = path.with_name(f".device-{n}-{os.getpid()}")
        try:
            shutil.copy2(step.source, tmp)
            os.rename(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        step.after = file_hash(path)
    elif step.kind == "move":
        source = Path(step.source)
        if not _exists(source) or file_hash(source) != step.before:
            raise DeviceError(f"{source} 在预览之后不在了或被改过；重新运行一次")
        if _exists(path):
            raise DeviceError(f"已经有 {path}，没有覆盖")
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
        if _exists(path):
            shutil.move(path, folder / f"{n}.undone")
    elif step["kind"] == "move":
        shutil.move(path, step["source"])


def apply(plan: Plan, op_id: str = "") -> str:
    """执行并记入历史，返回操作编号。中途出错时把做完的步骤退回去。"""
    with lock():
        for guard in plan.guards:
            guard()
        op = _open(plan.title, plan.project, op_id)
        folder = _root() / op["id"]
        try:
            for n, step in enumerate(plan.steps):
                _do(step, folder, n)
                op["steps"].append({k: v for k, v in asdict(step).items() if k != "data"})
                _save(op)
        except (OSError, DeviceError) as e:
            stuck = []
            for n in range(len(op["steps"]) - 1, -1, -1):
                try:
                    _undo(op["steps"][n], folder, n)
                except OSError as err:
                    stuck.append(f"{op['steps'][n]['path']}：{err}")
            op["status"] = "失败，未能全部退回" if stuck else "失败，已退回"
            _save(op)
            tail = "\n没能退回：" + "；".join(stuck) if stuck else "\n已经退回，没有留下改动"
            raise DeviceError(f"{e}{tail}") from e
        op["status"] = "完成"
        op["details"] = plan.details[:200]
        _save(op)
        return op["id"]


def external(title: str, project: Path | str, command: list[str], code: int, output: str) -> str:
    """外部命令只记录结果；它改的东西由它自己撤销。"""
    with lock():
        op = _open(title, str(project))
        op["steps"] = [{"kind": "external", "path": " ".join(command), "source": "", "note": f"退出码 {code}",
                        "before": None, "after": None, "blob": "", "output": output[-4000:]}]
        op["status"] = "完成" if code == 0 else "失败"
        _save(op)
        return op["id"]


def operations(word: str = "") -> list[dict]:
    """所有操作，从新到旧；word 筛选标题、项目或路径。"""
    out = []
    for f in _root().glob("*/op.json") if _root().is_dir() else ():
        try:
            op = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not word or word in op["title"] or word in op["project"] or any(word in s["path"] for s in op["steps"]):
            out.append(op)
    return sorted(out, key=lambda o: o["time"], reverse=True)


def undoable(op: dict) -> bool:
    return op["status"] == "完成" and any(s["kind"] != "external" for s in op["steps"])


def _paths(op: dict) -> set[Path]:
    """动过内容的位置；新建目录不算，撤销时只收空目录。"""
    return {Path(p) for s in op["steps"] if s["kind"] in ("write", "copy", "move")
            for p in ((s["path"], s["source"]) if s["kind"] == "move" else (s["path"],))}


def conflicts(op: dict) -> list[str]:
    """为什么现在不能撤销；空列表表示可以。"""
    if not undoable(op):
        return [f"操作 {op['id']} 的状态是「{op['status']}」，或者是外部命令，不能在这里撤销"]
    mine = _paths(op)
    out = [f"之后的操作 {o['id']}（{o['title']}）也动过这些文件，先撤销它" for o in operations()
           if o["time"] > op["time"] and undoable(o) and any(a == b for a in mine for b in _paths(o))]
    if out:
        return out
    # 倒着推演撤销：同一次操作里后面的步骤先退回，所以按退回到那一步时的样子核对（如先把新文件退掉，原位置才空出来）
    state: dict[str, str | None] = {}

    def now(p: str) -> str | None:
        return state[p] if p in state else (file_hash(Path(p)) if _exists(Path(p)) else None)

    for s in reversed(op["steps"]):
        if s["kind"] not in ("write", "copy", "move"):
            continue
        at = s["path"]
        if now(at) is None:
            out.append(f"{at} 不在了")
        elif now(at) != s["after"]:
            out.append(f"{at} 之后被改过（可能在 Excel 里手改了），先核对再处理")
        if s["kind"] == "move":
            if now(s["source"]) is not None:
                out.append(f"原位置 {s['source']} 已经有别的文件")
            state[s["source"]], state[at] = s["after"], None
        else:
            state[at] = s["before"] if s["kind"] == "write" else None
    return out


def find(op_id: str = "") -> dict:
    ops = operations()
    op = next((o for o in ops if (o["id"] == op_id if op_id else undoable(o))), None)
    if op is None:
        raise DeviceError(f"没有操作 {op_id}" if op_id else "没有可以撤销的操作")
    return op


def undo(op: dict) -> None:
    with lock():
        if why := conflicts(op):
            raise DeviceError("不能撤销：\n  " + "\n  ".join(why))
        folder = _root() / op["id"]
        op["status"] = "撤销中"
        _save(op)
        for n in range(len(op["steps"]) - 1, -1, -1):
            _undo(op["steps"][n], folder, n)
        op["status"] = "已撤销"
        op["undone"] = datetime.now().isoformat(timespec="seconds")
        _save(op)
