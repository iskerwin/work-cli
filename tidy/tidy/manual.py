"""你手动改的名字和位置：和上次清点的结果比，路径变了而 tidy（和 desk）没有记录的，就是手动改的。

手动改的名字先固定，再问要不要按规则改；手动归位的记成一次决定，供学习规则。第一次运行只清点。"""
from __future__ import annotations

import os
from pathlib import Path

from . import journal, protect, rename, store
from .config import OLD_VERSIONS, Config, Scope
from .protect import entries

Seen = dict[str, tuple[int, int, int, bool]]  # 路径 → (dev, inode, 大小, 是不是目录)


def scan(scopes: list[Scope]) -> Seen:
    out: Seen = {}

    def walk(d: Path, s: Scope) -> None:
        for c in entries(d):
            if s.skips(c):
                continue
            try:
                st = os.lstat(c)
            except OSError:
                continue
            is_dir = c.is_dir() and not protect.is_package(c)
            out[str(c)] = (st.st_dev, st.st_ino, 0 if is_dir else st.st_size, is_dir)
            if is_dir and s.kind != "inbox" and not protect.dev_folder(c):
                walk(c, s)

    for s in scopes:
        walk(s.path, s)
    return out


def _follow(p: Path, moves: list[tuple[Path, Path]]) -> Path:
    for src, dst in moves:
        if p == src or p.is_relative_to(src):
            p = dst / p.relative_to(src)
    return p


def changes(old: Seen, new: Seen, known: list[tuple[Path, Path]]) -> list[tuple[Path, Path, bool]]:
    """没有记录能解释的路径变化，只留最外层：(原来, 现在, 是不是目录)。"""
    was = {v[:2]: (Path(k), v) for k, v in old.items()}
    now = {v[:2]: (Path(k), v) for k, v in new.items()}
    found = [(p, now[i][0], v[3]) for i, (p, v) in was.items() if i in now and now[i][0] != p]
    # 从别的电脑同步回来的文件 inode 会变：名字和大小都一样、这里没了那里有了的，算同一个；对不上唯一一个就不算
    gone: dict[tuple[str, int], list[Path]] = {}
    for i, (p, v) in was.items():
        if i not in now and not v[3] and v[2]:
            gone.setdefault((p.name, v[2]), []).append(p)
    for i, (p, v) in now.items():
        if i not in was and not v[3] and str(p) not in old and len(gone.get((p.name, v[2]), [])) == 1:
            found.append((gone.pop((p.name, v[2]))[0], p, False))
    found = [c for c in found if _follow(c[0], known) != c[1]]
    dirs = [c for c in found if c[2]]
    return sorted(c for c in found if not any(c is not d and c[0].is_relative_to(d[0]) and c[1] == d[1] / c[0].relative_to(d[0]) for d in dirs))


def sync(cfg: Config) -> int:
    """清点一遍，处理手动改动，返回发现几处。只写 tidy 自己的记录。"""
    scopes = list(cfg.scopes.values())
    when, now = store.get("seen_at"), store.instant()
    new = scan(scopes)
    mark = int(store.get("desk_mark") or 0)
    desk, mark_now = store.desk_moves(mark)
    found = []
    if when:
        old = {r[0]: (r[1], r[2], r[3], bool(r[4])) for r in store.rows("SELECT path, dev, ino, size, is_dir FROM seen")}
        found = changes(old, new, [*desk, *journal.moved_since(when)])
    renamed = [c for c in found if c[0].parent == c[1].parent and (s := cfg.of(c[1])) and s.kind != "inbox"]
    ruled = {}
    if renamed:
        ruled = {i.src: i.dst for i in rename.build(cfg, cfg.filed(), set()).items}
    with store.write() as con:
        for was, at, is_dir in renamed:
            if rule := ruled.get(at):
                store.keep(con, at, "name", "你手动改的名字")
                store.ask(con, "name", f"name:{store.ident(at)}:{at.name}",
                          f"你把{'目录' if is_dir else '文件'}「{was.name}」改成了「{at.name}」，命名规则会改成「{rule.name}」",
                          {"src": str(at), "dst": str(rule), "was": str(was)})
        for was, at, is_dir in found:
            s = cfg.of(at)
            if was.parent != at.parent and not is_dir and s and s.kind != "inbox" and OLD_VERSIONS not in (*was.parts, *at.parts):
                store.decide(con, at.name, at.parent, "manual")
        con.execute("DELETE FROM seen")
        con.executemany("INSERT INTO seen VALUES (?, ?, ?, ?, ?)", [(k, *v[:3], int(v[3])) for k, v in new.items()])
        store.put(con, "seen_at", now)
        store.put(con, "desk_mark", str(mark_now))
    return len(found)
