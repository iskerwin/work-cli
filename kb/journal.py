"""改动都经过这里：先成为一串步骤（预览），再执行并记入历史；撤销前先核对之后有没有人改过。

历史按库分开放在 <状态目录>/history/<库>/<编号>/：op.json 和被覆盖文件的原文。新旧内容疑似含凭据时拒绝，不留副本。"""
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

from . import KbError, config, guard
from .config import Library, Scope

CONFIG = "config"  # 配置的改动不属于哪个库


def file_hash(path: Path) -> str | None:
    if not path.is_file():
        return None
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def atomic(path: Path, data: bytes, mode: int | None = None) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".kb-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode or (path.stat().st_mode & 0o777 if path.exists() else 0o600))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@dataclass
class Step:
    kind: str  # write | copy | mkdir
    path: str
    source: str = ""
    note: str = ""
    before: str | None = None
    after: str | None = None
    blob: str = ""
    data: bytes = field(default=b"", repr=False)

    def line(self) -> str:
        what = {"mkdir": "新建目录", "copy": "复制到", "write": "新建" if self.before is None else "更新"}[self.kind]
        return f"{what} {self.path}" + (f"（{self.note}）" if self.note else "")


def _clean(path: Path) -> None:
    """路径会写进历史：含凭据的不写，报错里也不带出来。"""
    if guard.path_secret(path):
        raise KbError("文件名或上级目录疑似含凭据，没有保存；先改名")


class Plan:
    """一次操作要做的步骤。加步骤时记下文件当时的指纹，执行时对不上就停。"""

    def __init__(self, title: str, library: Library | None, level: str = "内部"):
        guard.refuse_secret(title, "标题")
        self.title, self.library, self.level = title, library, level
        self.root = library.path if library else None  # 只能写进这个目录；配置不限
        self.steps: list[Step] = []
        self.notes: list[str] = []

    def mkdir(self, path: Path) -> None:
        _clean(path)
        for d in [*reversed([p for p in path.parents if not p.exists()]), path]:
            if not d.exists() and not any(s.kind == "mkdir" and s.path == str(d) for s in self.steps):
                self.steps.append(Step("mkdir", str(d)))

    def write(self, path: Path, text: str, note: str = "", seen: str | None | bool = False) -> None:
        """seen：读取内容时文件的指纹（没给就现在取）。"""
        _clean(path)
        guard.refuse_secret(text, "要保存的内容")
        before = file_hash(path) if seen is False else seen
        raw = text.encode()
        if before is not None and hashlib.sha256(raw).hexdigest() == before:
            return
        if before is not None:
            guard.refuse_secret(path.read_text(encoding="utf-8", errors="replace"), path.name)
        self.mkdir(path.parent)
        self.steps.append(Step("write", str(path), note=note, before=before, data=raw))

    def copy(self, source: Path, path: Path, note: str = "") -> None:
        _clean(source)
        _clean(path)
        self.mkdir(path.parent)
        self.steps.append(Step("copy", str(path), str(source), note, before=file_hash(source)))

    def lines(self) -> list[str]:
        return [s.line() for s in self.steps] + [f"提示：{n}" for n in self.notes]

    @property
    def code(self) -> str:
        """预览码：动到的文件当时的样子。--expect 用它保证执行的就是预览过的。"""
        seen = [(s.kind, s.source or (s.path if s.before else ""), s.before) for s in self.steps]
        return hashlib.sha256(json.dumps([self.title, seen], ensure_ascii=False).encode()).hexdigest()[:12]


def _root(library: Library | None) -> Path:
    return config.state_dir() / "history" / (library.key if library else CONFIG)


@contextmanager
def lock() -> Iterator[None]:
    with (config.state_dir() / "lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise KbError("另一个 kb 正在写入，等它结束再试") from None
        yield


def _save(folder: Path, op: dict) -> None:
    atomic(folder / "op.json", json.dumps(op, ensure_ascii=False, indent=1).encode())


def _guard_root(plan: Plan, path: Path) -> None:
    """写入的位置必须真的在这个库的目录里，软链接带出去的不写。"""
    if plan.root is None:
        return
    at = path if path.exists() else path.parent
    if path.is_symlink() or not at.resolve().is_relative_to(plan.root.resolve()):
        raise KbError(f"{path} 不在库「{plan.library.name}」里，没有写入")


def _do(step: Step, folder: Path, n: int) -> None:
    path = Path(step.path)
    if step.kind == "mkdir":
        path.mkdir(exist_ok=True)
    elif step.kind == "write":
        if file_hash(path) != step.before or (step.before is None and os.path.lexists(path)):
            raise KbError(f"{path} 在预览之后被改过，没有覆盖；重新运行一次")
        if step.before is not None:
            step.blob = f"{n}.before"
            atomic(folder / step.blob, path.read_bytes())
        atomic(path, step.data)
        step.after = file_hash(path)
    elif step.kind == "copy":
        if os.path.lexists(path):
            raise KbError(f"已经有 {path}，没有覆盖")
        if file_hash(Path(step.source)) != step.before:
            raise KbError(f"{step.source} 在预览之后被改过；重新运行一次")
        tmp = path.with_name(f".kb-{n}-{os.getpid()}")
        try:
            shutil.copy2(step.source, tmp)
            os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        step.after = file_hash(path)


def _back(step: dict, folder: Path, n: int) -> None:
    path = Path(step["path"])
    if step["kind"] == "mkdir":
        if path.is_dir() and not [p for p in path.iterdir() if p.name != ".DS_Store"]:
            (path / ".DS_Store").unlink(missing_ok=True)
            path.rmdir()
    elif step["blob"]:
        atomic(path, (folder / step["blob"]).read_bytes())
    else:
        shutil.move(path, folder / f"{n}.undone")


def apply(plan: Plan) -> str:
    """执行并记入历史，返回编号。中途出错时把做完的步骤退回去。"""
    with lock():
        base = datetime.now().strftime("%Y%m%d-%H%M%S")
        for n in range(1, 1000):
            op_id = base if n == 1 else f"{base}-{n}"
            if not list((config.state_dir() / "history").glob(f"*/{op_id}")):
                break
        folder = _root(plan.library) / op_id
        folder.mkdir(parents=True, mode=0o700)
        op = {"id": op_id, "time": datetime.now().isoformat(timespec="microseconds"), "title": plan.title, "level": plan.level, "status": "执行中", "steps": []}
        _save(folder, op)
        try:
            for n, step in enumerate(plan.steps):
                _guard_root(plan, Path(step.path))
                _do(step, folder, n)
                op["steps"].append({k: v for k, v in asdict(step).items() if k != "data"})
                _save(folder, op)
        except (OSError, KbError) as e:
            stuck = []
            for n in range(len(op["steps"]) - 1, -1, -1):
                try:
                    _back(op["steps"][n], folder, n)
                except OSError:
                    stuck.append(op["steps"][n]["path"])
            op["status"] = "失败，未能全部退回" if stuck else "失败，已退回"
            _save(folder, op)
            raise KbError(f"{e}\n" + (f"没能退回：{'、'.join(stuck)}" if stuck else "已经退回，没有留下改动")) from e
        op["status"] = "完成"
        _save(folder, op)
        return op_id


def operations(scope: Scope, every_level: bool = False) -> list[dict]:
    """范围内各库和配置的操作，从新到旧。every_level 只用来核对冲突，不显示。"""
    out = []
    for library in [None, *scope.libraries]:
        for f in _root(library).glob("*/op.json"):
            try:
                op = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if every_level or scope.sees(op.get("level", "机密")):
                out.append(op | {"folder": f.parent, "library": library})
    return sorted(out, key=lambda o: o["time"], reverse=True)


def undoable(op: dict) -> bool:
    return op["status"] in ("完成", "执行中") and any(s["kind"] != "mkdir" for s in op["steps"])


def find(scope: Scope, op_id: str = "") -> dict:
    op = next((o for o in operations(scope) if (o["id"] == op_id if op_id else undoable(o))), None)
    if op is None:
        raise KbError(f"当前范围里没有操作 {op_id}" if op_id else "没有可以撤销的操作")
    return op


def conflicts(scope: Scope, op: dict) -> list[str]:
    if not undoable(op):
        return [f"操作 {op['id']} 的状态是「{op['status']}」，不能撤销"]
    mine = {s["path"] for s in op["steps"] if s["kind"] != "mkdir"}
    later = [o for o in operations(scope, True) if o["time"] > op["time"] and undoable(o) and mine & {s["path"] for s in o["steps"] if s["kind"] != "mkdir"}]
    if later:
        return [f"之后的操作 {o['id']} 也动过这些文件，先撤销它" for o in later]
    out = []
    for path, after in {s["path"]: s["after"] for s in op["steps"] if s["kind"] != "mkdir"}.items():
        now = file_hash(Path(path))
        if now is None:
            out.append(f"{path} 不在了")
        elif now != after:
            out.append(f"{path} 之后被改过")
    return out


def undo(scope: Scope, op: dict) -> None:
    with lock():
        if why := conflicts(scope, op):
            raise KbError("不能撤销：\n  " + "\n  ".join(why))
        folder = op["folder"]
        record = {k: v for k, v in op.items() if k not in ("folder", "library")}
        for n in range(len(op["steps"]) - 1, -1, -1):
            _back(op["steps"][n], folder, n)
        _save(folder, record | {"status": "已撤销", "undone": datetime.now().isoformat(timespec="seconds")})
