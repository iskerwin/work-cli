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


def _lines(op: dict) -> list[str]:
    try:
        return (_root() / op["id"] / "steps.log").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def _save(op: dict) -> None:
    op["logged"] = len(_lines(op))  # 日志到这一行为止已经算进 op.json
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
        self.f = (_root() / op["id"] / "steps.log").open("a+b")
        if self.f.tell():  # 上次断电时最后一行可能没写完：另起一行，别把新的接在后面
            self.f.seek(-1, os.SEEK_END)
            if self.f.read(1) != b"\n":
                self.f.write(b"\n")

    def __call__(self, what: str, n: int, more: dict | None = None) -> None:
        self.f.write((json.dumps([what, n, more or {}], ensure_ascii=False) + "\n").encode("utf-8", "backslashreplace"))
        self.f.flush()
        os.fsync(self.f.fileno())


# 做过的目录移动都记着「里面该有什么」（inside）。同一次操作后来在里面做的改动跟着更新，
# 所以和现在对不上的，一定是这次操作以外的改动。

def _shift(op: dict, n: int, frm: str, to: str) -> None:
    """第 n 步把 frm 变到 to（新建目录时 frm 是空的，收回时 to 是空的）：更新其他目录的 inside。"""
    s = op["steps"][n]
    for m, other in enumerate(op["steps"]):
        if m == n or other["state"] != "完成" or "inside" not in other:
            continue
        at, inside = str(_now_at(other["path"], op["steps"][m + 1:])), other["inside"]

        def rel(p: str, at: str = at) -> str:
            return p[len(at) + 1:] if p.startswith(at + "/") else ""

        a, b = rel(frm), rel(to)
        got = {k[len(a):]: inside.pop(k) for k in list(inside) if k == a or k.startswith(a + "/")} if a else {}
        if b and not got:  # 从外面移进来的，或新建的
            was = s.get("after") or s.get("was") or {}
            got = {"": [s["made"], -1, 0] if s["kind"] == "mkdir" else [was["ino"], -1, 0] if "inside" in s else [was["ino"], was["size"], was["mtime"]]}
            got |= {"/" + k: v for k, v in s.get("inside", {}).items()}
        if b:
            inside |= {b + k: v for k, v in got.items()}


def _note(op: dict, what: str, n: int, more: dict) -> None:
    """一步有了结果：更新 op。执行时和从日志恢复时都走这里，两边不会算得不一样。"""
    s = op["steps"][n]
    if what == "完成":
        s |= more | {"state": "完成"}
        if s["kind"] == "move" or s.get("made"):
            _shift(op, n, s["source"], s["path"])
    elif what == "恢复好":
        s["state"] = "完成"
        _shift(op, n, more["to"], more["from"])
    elif what in ("退回", "已撤销"):
        _shift(op, n, more["from"], more["to"])
        s |= {"state": what, "back": [more["from"], more["to"]], "back_at": more["at"]}


def _do(s: dict, log: Callable[[dict], None]) -> dict:
    """做一步，返回做完的样子。log 在动手前把目录里现有的东西记进日志。"""
    path = Path(s["path"])
    if s["kind"] == "mkdir":
        log({})
        if path.is_dir() and not path.is_symlink():
            return {"made": 0}  # 同一次里别的项已经建了
        return {"made": paths.mkdir(path)}
    src = Path(s["source"])
    # 目录的内容在开工前已统一核对过（这之后里面的文件可能刚被同一次操作改了名），这里只认是不是同一个目录
    if why := paths.changed(src, {**s["was"], "tree": None} if "tree" in s["was"] else s["was"]):
        raise TidyError(f"预览之后{why}：{src}")
    inside = {"inside": paths.contents(src)} if "tree" in s["was"] else {}
    log(inside)
    paths.move(src, path, s["was"]["ino"])
    return inside | {"after": {**s["was"], "ctime": os.lstat(path).st_ctime_ns} if "ctime" in s["was"] else s["was"]}


def _back(op: dict, n: int, log: _Log, done: str) -> None:
    """退回第 n 步，按它现在的位置来：上级目录改过名、没有一起退回的，就在改名后的目录里退。"""
    s, later = op["steps"][n], op["steps"][n + 1:]
    at = str(_now_at(s["path"], later))
    more = {"from": at, "to": str(_now_at(s["source"], later)) if s["kind"] == "move" else "", "at": store.instant()}
    log("撤销", n, more)
    if s["kind"] == "move":
        paths.move(Path(at), Path(more["to"]), s["was"]["ino"])
    elif s.get("made") and not paths.rmdir(Path(at), s["made"]) and paths.lexists(Path(at)):
        return  # 里面还有东西：留着，下次撤销再收
    log(done, n, more)
    _note(op, done, n, more)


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
            mine = [n for n, s in enumerate(op["steps"]) if s["item"] == i]
            try:
                if i in stale:
                    raise TidyError(f"预览之后{stale[i]}：{it.src}")
                if why := check(it):
                    raise TidyError(why)
                for n in mine:
                    more = _do(op["steps"][n], lambda x, n=n: log("开始", n, x))
                    log("完成", n, {k: v for k, v in more.items() if k != "inside"})
                    _note(op, "完成", n, more)
                ok.append(it)
            except (TidyError, OSError) as e:
                stuck = []
                for n in reversed(mine):
                    if op["steps"][n]["state"] == "完成":
                        try:
                            _back(op, n, log, "退回")
                        except (TidyError, OSError) as x:
                            stuck.append(str(x))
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
    for line in _lines(op)[op.get("logged", 0):]:
        try:
            what, n, more = json.loads(line)
        except ValueError:
            continue  # 断电时没写完的最后一行
        if what in ("开始", "撤销", "恢复"):
            doing = (what, n, more)
            continue
        _note(op, what, n, (doing[2] if doing and doing[1] == n else {}) | more)
        doing = None
    if doing is None:
        return
    what, n, more = doing
    s = op["steps"][n]
    if s["kind"] == "mkdir":
        if what == "开始" and Path(s["path"]).is_dir():  # 说不准是不是自己建的：留着，撤销时不收
            _note(op, "完成", n, {"made": 0})
        return
    at = Path({"开始": s["path"], "撤销": more.get("to"), "恢复": more.get("from")}[what])  # 正在往哪里移
    if store.ident(at) == (s["was"]["dev"], s["was"]["ino"]) and key(at.name) in {key(x) for x in os.listdir(at.parent)}:
        _note(op, {"开始": "完成", "撤销": "已撤销", "恢复": "恢复好"}[what], n, more | ({"after": s["was"]} if what == "开始" else {}))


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


def _inside(s: dict, at: Path) -> str:
    """目录现在和做完时相比多了、少了、改了什么；没变是空的。"""
    if "inside" not in s:
        return "没有记下当时的内容，认不出后来的改动"
    try:
        now = paths.contents(at)
    except OSError:
        return "有内容读不了"
    was = s["inside"]
    for what, names in (("多了", now.keys() - was.keys()), ("少了", was.keys() - now.keys()), ("改过", {k for k in now.keys() & was.keys() if now[k] != was[k]})):
        if names:
            return f"里面{what} {min(names)}" + (f" 等 {len(names)} 项" if len(names) > 1 else "")
    return ""


def _blocked(op: dict, n: int, bad: dict[int, str]) -> str:
    """第 n 步现在为什么退不回去；能退是空的。bad 是已知退不了、会留在原处的步骤。"""
    s, later = op["steps"][n], op["steps"][n + 1:]
    at, home = _now_at(s["path"], later), _now_at(s["source"], later)
    was = s.get("after") or s["was"]
    if why := paths.changed(at, {**was, "tree": None} if "tree" in was else was) or (_inside(s, at) if "tree" in was else ""):
        other = next((o for o in operations() if o["time"] > op["time"] and any(
            x["kind"] == "move" and x["state"] == "完成" and any(Path(p).is_relative_to(at) for p in (x["source"], x["path"])) for x in o["steps"])), None)
        return f"{at} 之后{why}" + (f"（操作 {other['id']} 动过，先撤销它）" if other else "")
    if not home.parent.is_dir():
        return f"原来的目录不在了：{home.parent}"
    if paths.lexists(home) and store.ident(home) != store.ident(at):
        # 同一次里后一步放到这里的，会先退走（升版：旧的先移走，新的再放进来）
        leaves = any(x["kind"] == "move" and x["state"] == "完成" and m not in bad and _now_at(x["path"], op["steps"][m + 1:]) == home
                     for m, x in enumerate(op["steps"]) if m > n)
        return "" if leaves else f"原位置已有别的文件：{home}"
    return ""


def conflicts(op: dict) -> dict[int, str]:
    """哪几步现在退不回去，为什么。步骤序号 → 原因。一项里有一步退不了，整项都不退。"""
    moves = [n for n, s in enumerate(op["steps"]) if s["kind"] == "move" and s["state"] == "完成"]
    own: dict[int, str] = {}
    while True:
        items = {op["steps"][n]["item"] for n in own}
        bad = own | {n: f"同一项里的另一步退不回去：{op['steps'][n]['path']}" for n in moves if n not in own and op["steps"][n]["item"] in items}
        new = {n: why for n in moves if n not in bad and (why := _blocked(op, n, bad))}
        if not new:
            return bad
        own |= new


def returns(op: dict, bad: dict[int, str]) -> list[tuple[str, str]]:
    """撤销会退回哪些：(现在的位置, 退回到哪里)。"""
    steps = op["steps"]
    stay = [s | {"state": "完成" if m in bad else ""} for m, s in enumerate(steps)]
    return [(str(_now_at(s["path"], steps[n + 1:])), str(_now_at(s["source"], stay[n + 1:])))
            for n, s in enumerate(steps) if s["kind"] == "move" and s["state"] == "完成" and n not in bad]


def _in_place(op: dict) -> int:
    return sum(s["kind"] == "move" and s["state"] == "完成" for s in op["steps"])


def _again(op: dict, gone: list[int], log: _Log) -> list[str]:
    """一项退到一半退不下去：把已经退的几步重新做好，不留半截。返回做不回去的原因。"""
    for n in reversed(gone):
        s = op["steps"][n]
        more = {"from": s["back"][0], "to": s["back"][1]}
        log("恢复", n, more)
        try:
            paths.move(Path(more["to"]), Path(more["from"]), s["was"]["ino"])
        except (TidyError, OSError) as e:
            return [f"只退了一半：{e}"]
        log("恢复好", n)
        _note(op, "恢复好", n, more)
    return []


def undo(op_id: str) -> tuple[int, list[str]]:
    """从后往前一项一项退回 → (退回几个, [没能退回的原因])。后来改过的、位置被占的留着不动，其余照退；处理好原因可以再撤销一次。"""
    with lock():
        recover()
        op = find(op_id)
        if not undoable(op):
            raise TidyError(f"操作 {op_id} 没有可以撤销的改动（{op['status']}）")
        bad = conflicts(op)
        why = list(bad.values())
        op["status"] = "撤销中"
        _save(op)
        log, steps = _Log(op), op["steps"]
        stay, before = {steps[n]["item"] for n in bad}, _in_place(op)
        for i in sorted({s["item"] for s in steps} - stay, reverse=True):
            gone: list[int] = []
            try:
                for n in [n for n, s in enumerate(steps) if s["item"] == i and s["state"] == "完成"][::-1]:
                    if steps[n]["kind"] == "move" and (now := _blocked(op, n, {})):  # 动手前再看一眼
                        raise TidyError(now)
                    _back(op, n, log, "已撤销")
                    if steps[n]["state"] == "已撤销" and steps[n]["kind"] == "move":
                        gone.append(n)
            except (TidyError, OSError) as e:
                why += [str(e), *_again(op, gone, log)]
        left = undoable(op)
        op["status"] = "部分撤销" if left else "已撤销"
        op["undone"] = store.instant()
        _save(op)
        if not left:
            with store.write() as con:
                con.execute("DELETE FROM decision WHERE op = ?", (op_id,))
        return before - _in_place(op), why


def moved_since(when: str) -> list[tuple[Path, Path]]:
    """tidy 自己在 when 之后移动过的（含撤销），按先后。用来认出哪些改动是手动的。"""
    out: list[tuple[str, Path, Path]] = []
    for op in operations():
        for s in op["steps"]:
            if s["kind"] == "move" and s["state"] in ("完成", "已撤销") and op["time"] > when:
                out.append((op["time"], Path(s["source"]), Path(s["path"])))
        for s in reversed(op["steps"]):
            if s["kind"] == "move" and s["state"] == "已撤销" and s["back_at"] > when:
                out.append((s["back_at"], Path(s["back"][0]), Path(s["back"][1])))
    return [(a, b) for _, a, b in sorted(out, key=lambda x: x[0])]
