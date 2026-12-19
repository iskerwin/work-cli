"""执行和撤销。改动先成为方案（预览），执行时逐项核对、逐步记录，撤销前先看有没有人动过。

一项（Item）里的几步要么都做，要么退回；各项互不影响，一项做不了不挡别的。
记录在 <状态目录>/history/<编号>/：op.json 是整个方案，steps.log 每步开始和完成各一行，中断后靠它认出做到哪里。"""
from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from . import TidyError, config, paths, store
from .config import key


@dataclass
class Step:
    kind: str  # mkdir | move
    path: str  # 新目录，或移动后的位置
    source: str = ""
    was: dict = field(default_factory=dict)  # 预览时 source 的样子


@dataclass
class Item:
    steps: list[Step]
    n: int = 0  # 方案里的编号
    note: str = ""
    basis: dict | None = None  # 清理的依据，动手前重新核实；None 是用户直接指定的，不需要依据

    @property
    def src(self) -> Path:
        """要动的那个文件（升版时是新来的那份，在最后一步）。"""
        return Path(self.moves[-1].source)

    @property
    def dst(self) -> Path:
        return Path(self.moves[-1].path)

    @property
    def moves(self) -> list[Step]:
        return [s for s in self.steps if s.kind == "move"]


def moving(src: Path, dst: Path, n: int = 0, note: str = "", was: dict | None = None) -> Item:
    return Item([Step("move", str(dst), str(src), was if was is not None else paths.fingerprint(src))], n, note)


def with_folders(items: list[Item]) -> list[Item]:
    """给每项补上要先建的目录（同一个目录只由第一个用到它的建）。"""
    for it in items:
        steps: list[Step] = []
        for s in it.steps:
            d, missing = Path(s.path).parent, []
            while not paths.lexists(d):
                missing.append(d)
                d = d.parent
            steps += [Step("mkdir", str(m)) for m in reversed(missing) if not any(x.kind == "mkdir" and x.path == str(m) for x in steps)]
            steps.append(s)
        it.steps = steps
    return items


def _root() -> Path:
    return config.state_dir() / "history"


@contextmanager
def lock() -> Iterator[None]:
    """同一时间只有一个 tidy 在写。"""
    store.private_dir(config.state_dir())
    with (config.state_dir() / "lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise TidyError("另一个 tidy 正在执行，等它结束再试") from None
        yield


def _save(op: dict) -> None:
    f = _root() / op["id"] / "op.json"
    tmp = f.with_name("op.json.new")
    with tmp.open("w", encoding="utf-8") as out:
        json.dump(op, out, ensure_ascii=False, indent=1)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, f)  # 只换自己的记录


def _open(title: str, scopes: list[str], items: list[Item]) -> dict:
    base = datetime.now().strftime("%Y%m%d-%H%M%S")
    store.private_dir(_root())
    for n in range(1, 1000):
        name = base if n == 1 else f"{base}-{n}"
        try:
            (_root() / name).mkdir(mode=0o700)
        except FileExistsError:
            continue
        op = {"id": name, "time": store.instant(), "title": title, "scopes": scopes, "status": "执行中",
              "steps": [asdict(s) | {"item": i, "n": it.n, "state": "没做"} for i, it in enumerate(items) for s in it.steps]}
        _save(op)
        return op
    raise TidyError("历史编号用尽，稍后再试")


class _Log:
    def __init__(self, op: dict):
        self.f = (_root() / op["id"] / "steps.log").open("a", encoding="utf-8")

    def __call__(self, what: str, n: int, more: dict | None = None) -> None:
        self.f.write(json.dumps([what, n, more or {}], ensure_ascii=False) + "\n")
        self.f.flush()
        os.fsync(self.f.fileno())


def _do(s: dict) -> dict:
    """做一步，返回做完的样子。"""
    path = Path(s["path"])
    if s["kind"] == "mkdir":
        if path.is_dir() and not path.is_symlink():
            return {"made": 0}  # 同一次里别的项已经建了
        return {"made": paths.mkdir(path)}
    src = Path(s["source"])
    # 目录的内容在开工前已统一核对过（这之后里面的文件可能刚被同一次操作改了名），这里只认是不是同一个目录
    if why := paths.changed(src, {**s["was"], "tree": None} if "tree" in s["was"] else s["was"]):
        raise TidyError(f"预览之后{why}：{src}")
    paths.move(src, path, s["was"]["ino"])
    return {"after": {**s["was"], "ctime": os.lstat(path).st_ctime_ns} if "ctime" in s["was"] else s["was"]}


def _back(s: dict) -> str:
    """退回一步；退不了时说明原因。"""
    if s["kind"] == "mkdir":
        if s.get("made"):
            paths.rmdir(Path(s["path"]), s["made"])
        return ""
    try:
        paths.move(Path(s["path"]), Path(s["source"]), s["was"]["ino"])
    except (TidyError, OSError) as e:
        return str(e)
    return ""


def apply(title: str, items: list[Item], scopes: list[str], check: Callable[[Item], str] = lambda _: "",
          done: Callable[[str, list[Item]], None] = lambda *_: None) -> tuple[str, list[Item], list[tuple[Item, str]]]:
    """执行各项 → (操作编号, 做完的, [(没做的, 原因)])。check 在每项动手前再核对一次能不能动。"""
    with lock():
        recover()
        op = _open(title, scopes, items)
        log = _Log(op)
        ok: list[Item] = []
        bad: list[tuple[Item, str]] = []
        stale = {i: why for i, it in enumerate(items) for s in it.moves if "tree" in s.was and (why := paths.changed(Path(s.source), s.was))}
        for i, it in enumerate(items):
            mine = [(n, s) for n, s in enumerate(op["steps"]) if s["item"] == i]
            finished: list[tuple[int, dict]] = []
            try:
                if i in stale:
                    raise TidyError(f"预览之后{stale[i]}：{it.src}")
                if why := check(it):
                    raise TidyError(why)
                for n, s in mine:
                    log("开始", n)
                    s |= _do(s) | {"state": "完成"}
                    log("完成", n, {k: s[k] for k in ("made", "after") if k in s})
                    finished.append((n, s))
                ok.append(it)
            except (TidyError, OSError) as e:
                stuck = []
                for n, s in reversed(finished):
                    if why := _back(s):
                        stuck.append(why)
                    else:
                        s["state"] = "退回"
                        log("退回", n)
                bad.append((it, str(e) + (f"（没能退回：{'；'.join(stuck)}）" if stuck else "")))
        op["status"] = "完成" if not bad else "部分完成" if any(s["state"] == "完成" for s in op["steps"]) else "没有执行"
        _save(op)
        if ok:
            done(op["id"], ok)
        return op["id"], ok, bad


def recover() -> list[str]:
    """上次中断（断电、被杀）留下的「执行中」：照 steps.log 补全状态。拿着锁才能调用。"""
    out = []
    for op in operations():
        if op["status"] not in ("执行中", "撤销中"):
            continue
        _replay(op)
        op["status"] = "中断"
        _save(op)
        out.append(op["id"])
    return out


def _replay(op: dict) -> None:
    doing = None
    try:
        lines = (_root() / op["id"] / "steps.log").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            what, n, more = json.loads(line)
        except ValueError:
            continue  # 断电时没写完的最后一行
        doing = (what, n) if what in ("开始", "撤销") else None
        if what in ("完成", "退回", "已撤销"):
            op["steps"][n] |= more | {"state": what}
    if doing is None:
        return
    what, s = doing[0], op["steps"][doing[1]]
    if s["kind"] == "mkdir":
        if what == "开始" and Path(s["path"]).is_dir():  # 说不准是不是自己建的：留着，撤销时不收
            s |= {"made": 0, "state": "完成"}
        return
    at = Path(s["path"] if what == "开始" else s["source"])  # 正在往哪里移
    if store.ident(at) == (s["was"]["dev"], s["was"]["ino"]) and key(at.name) in {key(n) for n in os.listdir(at.parent)}:
        s |= {"after": s["was"], "state": "完成" if what == "开始" else "已撤销"}


def operations() -> list[dict]:
    """全部操作，从新到旧。"""
    out = []
    for f in _root().glob("*/op.json") if _root().is_dir() else ():
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda o: o["time"], reverse=True)


def find(op_id: str) -> dict:
    for op in operations():
        if op["id"] == op_id:
            if op["status"] in ("执行中", "撤销中"):
                _replay(op)
            return op
    raise TidyError(f"没有操作 {op_id}；tidy history 列出最近的")


def undoable(op: dict) -> bool:
    return any(s["state"] == "完成" and s["kind"] == "move" for s in op["steps"])


def _now_at(path: str, later: list[dict]) -> Path:
    """同一次操作里后来又改了上级目录的名字：path 现在在哪里。"""
    p = Path(path)
    for s in later:
        src = Path(s["source"]) if s["kind"] == "move" and s["state"] == "完成" else None
        if src and (p == src or p.is_relative_to(src)):
            p = Path(s["path"]) / p.relative_to(src)
    return p


def conflicts(op: dict) -> dict[int, str]:
    """哪几步现在退不回去，为什么。步骤序号 → 原因。"""
    out: dict[int, str] = {}
    newer = [o for o in operations() if o["time"] > op["time"]]
    for n, s in enumerate(op["steps"]):
        if s["state"] != "完成" or s["kind"] != "move":
            continue
        later = op["steps"][n + 1:]
        at, home = _now_at(s["path"], later), _now_at(s["source"], later)
        # 同一项里后一步会先腾出位置（升版：旧的先移走，新的再放进来）
        filled = any(x["kind"] == "move" and x["state"] == "完成" and x["path"] == s["source"] for x in later)
        was = s.get("after") or s["was"]
        if "tree" in was:
            why = "" if store.ident(at) == (was["dev"], was["ino"]) else "已不在或换过"
        else:
            why = paths.changed(at, was)
        if why:
            other = next((o for o in newer if any(x["kind"] == "move" and x["state"] == "完成" and Path(x["source"]) == at for x in o["steps"])), None)
            out[n] = f"{at} 之后{why}" + (f"（操作 {other['id']} 动过，先撤销它）" if other else "")
        elif not home.parent.is_dir():
            out[n] = f"原来的目录不在了：{home.parent}"
        elif not filled and paths.lexists(home) and store.ident(home) != store.ident(at):
            out[n] = f"原位置已有别的文件：{home}"
    return out


def undo(op_id: str) -> tuple[int, list[str]]:
    """从后往前退回 → (退回几个, [没能退回的原因])。后来改过的、位置被占的留着不动，其余照退。"""
    with lock():
        recover()
        op = find(op_id)
        if not undoable(op):
            raise TidyError(f"操作 {op_id} 没有可以撤销的改动（{op['status']}）")
        bad = conflicts(op)
        why = list(bad.values())
        op["status"] = "撤销中"
        _save(op)
        log, count = _Log(op), 0
        for n in range(len(op["steps"]) - 1, -1, -1):
            s = op["steps"][n]
            if s["state"] != "完成" or n in bad:
                continue
            log("撤销", n)
            if got := _back(s):
                why.append(got)
                continue
            s["state"] = "已撤销"
            log("已撤销", n)
            count += s["kind"] == "move"
        op["status"] = "部分撤销" if why else "已撤销"
        op["undone"] = store.instant()
        _save(op)
        if not why:
            with store.write() as con:
                con.execute("DELETE FROM decision WHERE op = ?", (op_id,))
        return count, why


def moved_since(when: str) -> list[tuple[Path, Path]]:
    """tidy 自己在 when 之后移动过的（含撤销），按先后。用来认出哪些改动是手动的。"""
    out: list[tuple[str, Path, Path]] = []
    for op in operations():
        for s in op["steps"]:
            if s["kind"] == "move" and s["state"] in ("完成", "已撤销") and op["time"] > when:
                out.append((op["time"], Path(s["source"]), Path(s["path"])))
        for s in reversed(op["steps"]):
            if s["kind"] == "move" and s["state"] == "已撤销" and op.get("undone", "") > when:
                out.append((op["undone"], Path(s["path"]), Path(s["source"])))
    return [(a, b) for _, a, b in sorted(out, key=lambda x: x[0])]
