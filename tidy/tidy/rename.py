"""按命名规则改名，把旧版本收进 旧版本/。规则和顺序沿用 desk 的 tidy；另外不碰被引用的文件、签过的合同和手动定的名字。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import journal, names, paths, protect, refs, store
from .config import OLD_VERSIONS, Config, Scope, key
from .protect import entries


@dataclass
class Plan:
    items: list[journal.Item] = field(default_factory=list)
    notes: list[tuple[Path, str]] = field(default_factory=list)  # 要人看的，不会动
    unread: int = 0  # 没读到链接的文档
    _moves: list[tuple[str, Path, Path]] = field(default_factory=list)

    def note(self, p: Path, why: str) -> None:
        self.notes.append((p, why))


def build(cfg: Config, scopes: list[Scope], pins: set[tuple[int, int]]) -> Plan:
    plan = Plan()
    if not scopes:
        return plan
    protect.allow_scopes(cfg, scopes)
    linked = refs.build([*{s.path: s for s in [*cfg.filed(), *scopes]}.values()])
    plan.unread = len(linked.unread)
    for s in scopes:
        walk = _Walk(cfg, plan, s, pins, linked)
        if s.kind == "custom":
            walk.folder(s.path, book=False, tags=False)
            continue
        for top in entries(s.path):
            if s.skips(top):
                continue
            if not top.is_dir() or protect.is_package(top):
                plan.note(top, "根目录散落文件")
            elif "｜" not in protect.nfc(top.name):
                plan.note(top, "顶层目录不是「中文｜English」")
            elif why := protect.guard(cfg, top) if protect.dev_folder(top) else None:
                plan.note(top, str(why))
            else:
                walk.folder(top, book=s.shelf(top), tags=key(top.name) in {key(t) for t in s.tag_top})
    number(plan)
    return plan


def number(plan: Plan) -> None:
    for kind, src, dst in plan._moves:
        try:
            plan.items.append(journal.moving(src, dst, len(plan.items) + 1, kind))
        except OSError as e:
            plan.note(src, f"读不了：{e.strerror}")
    journal.with_folders(plan.items)


@dataclass
class _Walk:
    cfg: Config
    plan: Plan
    scope: Scope
    pins: set[tuple[int, int]]
    linked: refs.Refs

    def held(self, p: Path, is_dir: bool) -> str:
        """这个名字不能改的原因；可以改是空的。"""
        if store.ident(p) in self.pins:
            return "你固定的名字"
        if doc := self.linked.to(p, is_dir):
            return f"被 {doc.name} 引用，改名会断链接"
        if got := protect.guard(self.cfg, p) or (None if is_dir else protect.business(self.cfg, p)):
            return str(got)
        return ""

    def folder(self, d: Path, *, book: bool, tags: bool) -> None:
        kids = [c for c in entries(d) if not self.scope.skips(c)]
        files = [c for c in kids if not c.is_dir() or protect.is_package(c)]
        subs = [c for c in kids if c not in set(files)]
        taken = {key(c.name) for c in kids} | {key(OLD_VERSIONS)} if not book else {key(c.name) for c in kids}
        final = self.names(files, book, tags)
        moved = set() if book or d.name == OLD_VERSIONS else self.old_versions(d, final)
        for f, new in final.items():
            if f in moved or protect.nfc(new) == protect.nfc(f.name):
                continue
            if key(new) in taken and key(new) != key(f.name):
                self.plan.note(f, f"改名后与已有文件重名：{new}")
                continue
            if why := self.held(f, f.is_dir()):
                self.plan.note(f, f"没有改成「{new}」：{why}")
                continue
            taken.add(key(new))
            self.plan._moves.append(("改名", f, d / new))
        plain = refs.referenced_dirs(kids)
        for sub in subs:
            if protect.protected_dir_name(sub.name) or sub.name in plain or protect.dev_folder(sub) or protect.secret(sub.name) or protect.KB.match(protect.nfc(sub.name)):
                continue
            self.folder(sub, book=book or self.scope.shelf(sub), tags=tags)
            new = names.dir_name(sub.name)
            if self.scope.kind == "documents" and not book and not re.search(r"[㐀-鿿]", new):
                self.plan.note(sub, "文件夹名不是中文")
            if protect.nfc(new) == protect.nfc(sub.name):
                continue
            if key(new) in taken and key(new) != key(sub.name):
                self.plan.note(sub, f"改名后与已有文件夹重名：{new}")
            elif why := self.held(sub, True):
                self.plan.note(sub, f"没有改成「{new}」：{why}")
            else:
                taken.add(key(new))
                self.plan._moves.append(("改名", sub, d / new))

    def names(self, files: list[Path], book: bool, tags: bool) -> dict[Path, str]:
        """每个文件该叫什么。同名不同格式的（x.pdf、x.pptx）一起改，有一个不能改就都不改。"""
        groups: dict[str, list[Path]] = {}
        for f in files:
            groups.setdefault(names.split_ext(f.name)[0], []).append(f)
        final: dict[Path, str] = {}
        for members in groups.values():
            if any(protect.protected_file_name(m.name) or m.name.startswith("~$") or store.ident(m) in self.pins
                   or (protect.is_package(m) and m.suffix.lower() not in protect.DOC_PACKAGE) for m in members):
                continue
            got = {}
            for f in members:
                name = protect.nfc(f.name)
                got[f] = names.book_name(name) if book else names.file_name(name, category_tags=tags, status=() if self.scope.kind == "documents" else self.cfg.status)
                if not book:
                    for w in names.warnings(got[f]):
                        self.plan.note(f, w)
            if len(members) > 1 and any(protect.nfc(n) != protect.nfc(f.name) for f, n in got.items()):
                if blocked := next(((f, why) for f in members if (why := self.held(f, f.is_dir()))), None):
                    self.plan.note(blocked[0], f"同名的几个格式都没有改名：{blocked[1]}")
                    continue
            final |= got
        return final

    def old_versions(self, d: Path, final: dict[Path, str]) -> set[Path]:
        """同一个名字只留最新的 _vX.Y，其余移到 旧版本/；返回移走的。"""
        groups: dict[str, list[tuple[tuple[int, ...], Path]]] = {}
        for f, new in final.items():
            if k := names.version_key(new):
                groups.setdefault(key(k[0]), []).append((k[1], f))
        finals = {key(n) for n in final.values()}
        old = d / OLD_VERSIONS
        existing = {key(c.name) for c in (old.iterdir() if old.is_dir() and not old.is_symlink() else [])}
        moved: set[Path] = set()
        for base, items in groups.items():
            if base in finals:
                self.plan.note(next(f for f, n in final.items() if key(n) == base), "有版本号和无版本号的同名文件并存")
                continue
            if len(items) < 2:
                continue
            items.sort()
            if items[-1][0] == items[-2][0]:
                self.plan.note(items[-1][1], "最新版本号重复")
                continue
            for _, f in items[:-1]:
                new = final[f]
                why = self.held(f, f.is_dir()) or ("里面有指向别处的相对链接" if self.linked.moves_break(f, f.is_dir()) else "")
                if why:
                    self.plan.note(f, f"旧版没有移到 旧版本/：{why}")
                elif key(new) in existing:
                    self.plan.note(f, f"旧版本/ 里已有同名文件：{new}")
                elif paths.lexists(old) and (old.is_symlink() or not old.is_dir()):
                    self.plan.note(f, "旧版本 不是普通目录")
                else:
                    existing.add(key(new))
                    self.plan._moves.append(("移到旧版本", f, old / new))
                    moved.add(f)
        return moved
