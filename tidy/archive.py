"""归档一个指明的文件：从哪里、放到哪个已有目录，都由调用者写清楚。给用户和 kb 这类工具用。

和整理的分别：这里不分析、不建议、不学着选目录，只做这一次移动。原件会离开原处（不是复制）；不登记业务数据。"""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from . import TidyError, filing, journal, names, paths, protect
from .config import OLD_VERSIONS, Config


@dataclass
class Plan:
    item: journal.Item
    notes: list[str] = field(default_factory=list)
    kind: str = "移动"


def folder(cfg: Config, to: str) -> Path:
    """--to 写的目录：要已经在，途中没有软链接。"""
    p = Path(to).expanduser().absolute()
    if ".." in Path(to).parts:
        raise TidyError(f"目标里不能有 ..：{to}")
    real = paths.real_dir(p)
    if real is None:
        raise TidyError(f"目标目录不在：{to}（先建好再归档）")
    if any(real == s.path for s in cfg.scopes.values()):
        return real
    if paths.entry(p) != real:
        raise TidyError(f"目标路径经过了软链接：{to}")
    return real


def source(cfg: Config, text: str, *, only_file: bool = True) -> Path:
    p = paths.entry(Path(text))
    st = os.lstat(p)
    if stat.S_ISLNK(st.st_mode):
        raise TidyError(f"软链接不处理：{p}")
    if only_file and not stat.S_ISREG(st.st_mode):
        raise TidyError(f"只归档单个文件，这是目录或软件包：{p}")
    if (got := protect.guard(cfg, p)) and got.hard:
        raise TidyError(f"不能动 {p.name}：{got}")
    return p


def plan(cfg: Config, text: str, to: str, *, name: str = "", rule: bool = False, version: bool = False, cross: bool = False) -> Plan:
    src, at = source(cfg, text), folder(cfg, to)
    new = name or protect.nfc(src.name) if (name or rule) else src.name
    if rule:
        s = cfg.of(at)
        new = names.file_name(new, category_tags=False, status=cfg.status if s and s.kind == "work" else ()) if not protect.protected_file_name(new) else new
    if not new or "/" in new or "\0" in new or new.startswith(".") or len(os.fsencode(new)) > 255:
        raise TidyError(f"文件名不能用：{new or '（空）'}")
    if names.split_ext(new)[1].lower() != names.split_ext(src.name)[1].lower() and not (rule and not name):
        raise TidyError(f"改名不能换扩展名：{src.name} → {new}")
    return build(cfg, src, at / new, version=version, cross=cross)


def build(cfg: Config, src: Path, dst: Path, *, version: bool = False, cross: bool = False) -> Plan:
    """src 放到 dst；已有同名文件时，version 让它成为下一版，否则停下。"""
    if dst == src:
        raise TidyError(f"已经在那里了：{dst}")
    if (far := filing.crosses(cfg, src, dst)) and not cross:
        raise TidyError(f"{far}：确认没错就加 --cross")
    pairs, kind = [(src, dst)], "移动"
    if paths.lexists(dst) and not (os.path.samefile(src, dst) and src.parent == dst.parent):
        dst = dst.parent / paths.entry(dst).name  # 磁盘上的写法（大小写、Unicode 可能不同）
        if not stat.S_ISREG(os.lstat(dst).st_mode):
            raise TidyError(f"已有同名目录或链接：{dst}")
        if os.path.samefile(src, dst):
            raise TidyError(f"那里已有同一个文件的硬链接：{dst}")
        if (got := protect.guard(cfg, dst)) and got.hard:
            raise TidyError(f"已有同名文件不能动：{got}")
        if os.lstat(dst).st_size == os.lstat(src).st_size and paths.digest(src) == paths.digest(dst):
            raise TidyError(f"那里已有内容相同的文件，没有移动：{dst}")
        if not version:
            raise TidyError(f"已有同名文件，内容不同，不覆盖：{dst}\n要让这份成为新版本，加 --new-version（已有的收进 {OLD_VERSIONS}/）")
        if got := protect.business(cfg, dst):
            raise TidyError(f"不替换 {dst.name}：{got}")
        if not (found := filing.next_version(src, dst)):
            raise TidyError("新旧版本要用的名字已经被占，先处理它们")
        pairs, kind = found, "升版"
    item = journal.Item([journal.Step("move", str(b), str(a), paths.fingerprint(a)) for a, b in pairs], 1, kind)
    for a, b in pairs:
        if why := filing.target(cfg, a, b):
            raise TidyError(why)
    notes = [far] if far else []
    if protect.project(cfg, pairs[-1][1]):
        notes.append("这是客户项目：tidy 只移动文件，登记资料和版本用 project add")
    if got := protect.guard(cfg, src) or protect.business(cfg, src):
        notes.append(str(got))
    journal.with_folders([item])
    return Plan(item, notes, kind)
