"""查重：按内容核实，不凭名字和大小下结论。只看不动；要收走哪一份由用户指明。"""
from __future__ import annotations

import os
import stat
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import names, paths, protect
from .config import OLD_VERSIONS, Config, Scope, key


@dataclass
class Result:
    same: list[dict] = field(default_factory=list)  # 内容相同：{文件, 说明, 大小}
    links: list[list[Path]] = field(default_factory=list)  # 同一个文件的几个硬链接
    namesakes: list[list[Path]] = field(default_factory=list)  # 同名，内容不同
    versions: list[list[Path]] = field(default_factory=list)  # 同一份文件的不同版本
    unchecked: int = 0  # 还在 iCloud 或读不了，没核实
    looked: int = 0


def files(scopes: list[Scope], cfg: Config) -> tuple[list[Path], int]:
    """范围里的普通文件 → (文件, 没下载的个数)。软件包、隐藏的、代码目录、不碰的地方和像密钥的都不看。"""
    out, cloud, seen = [], 0, set()
    for s in scopes:
        if protect.zone(cfg, s.path):
            continue
        for d, dirs, fs in os.walk(s.path):
            here = Path(d)
            dirs[:] = sorted(x for x in dirs if not protect.skip_entry(x) and not protect.is_package(Path(x)) and not protect.secret(x) and "报销" not in protect.nfc(x)
                             and not protect.KB.match(protect.nfc(x)) and not cfg.skipped(here / x) and not (here / x).is_symlink()
                             and not protect.dev_folder(here / x))
            for n in sorted(fs):
                p = here / n
                if protect.skip_entry(n) or n.startswith("~$") or protect.secret(n) or p in seen or cfg.skipped(p):
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                seen.add(p)
                if paths.dataless(st):
                    cloud += 1
                else:
                    out.append(p)
    return out, cloud


def identical(found: list[Path]) -> tuple[list[list[Path]], list[list[Path]], int]:
    """→ (内容相同的各组, 硬链接的各组, 读不了的个数)。空文件不算；同一个文件的几个硬链接只取一个代表去比内容。"""
    by_ino: dict[tuple[int, int], list[Path]] = defaultdict(list)
    by_size: dict[int, list[Path]] = defaultdict(list)
    for p in found:
        try:
            st = os.lstat(p)
        except OSError:
            continue
        by_ino[st.st_dev, st.st_ino].append(p)
        if st.st_size and len(by_ino[st.st_dev, st.st_ino]) == 1:
            by_size[st.st_size].append(p)
    same, failed = [], 0
    for group in by_size.values():
        if len(group) < 2:
            continue
        by_sha: dict[str, list[Path]] = defaultdict(list)
        for p in group:
            try:
                by_sha[paths.digest(p)].append(p)
            except Exception:  # noqa: BLE001 -- 读不了就是没核实，不猜
                failed += 1
        same += [g for g in by_sha.values() if len(g) > 1]
    return same, [g for g in by_ino.values() if len(g) > 1], failed


def look(cfg: Config, scopes: list[Scope], similar: bool = True) -> Result:
    found, cloud = files(scopes, cfg)
    same, links, failed = identical(found)
    out = Result(links=links, unchecked=cloud + failed, looked=len(found))
    for g in sorted(same, key=lambda g: -os.lstat(g[0]).st_size):
        out.same.append({"files": g, "note": relation(cfg, g), "size": os.lstat(g[0]).st_size})
    if similar:
        group = {p: n for n, g in enumerate(same) for p in g} | {p: -n - 1 for n, g in enumerate(links) for p in g}
        kind = lambda p: group.get(p, p)  # noqa: E731
        by_name: dict[str, list[Path]] = defaultdict(list)
        by_family: dict[tuple[Path, str], list[Path]] = defaultdict(list)
        for p in found:
            by_name[key(p.name)].append(p)
            home = p.parent.parent if p.parent.name == OLD_VERSIONS else p.parent
            by_family[home, names.family(p.name)].append(p)
        out.namesakes = [g for g in by_name.values() if len({str(kind(p)) for p in g}) > 1]
        out.versions = [g for g in by_family.values() if len({str(kind(p)) for p in g}) > 1]
    return out


def relation(cfg: Config, g: list[Path]) -> str:
    """相同的几份各在哪里：不同公司、不同项目的可能都要留。"""
    if len({protect.company(cfg, p) for p in g} - {""}) > 1:
        return "在不同公司，可能都要留"
    if len({protect.project(cfg, p) for p in g}) > 1 and any(protect.project(cfg, p) for p in g):
        return "在不同项目，可能都要留"
    if any(OLD_VERSIONS in p.parts for p in g):
        return "有一份在旧版本里"
    return ""
