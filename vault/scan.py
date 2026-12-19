"""在指定的目录里按名称找疑似散落的密钥文件。只看名字：不打开文件，不进 iCloud 占位文件夹，不写任何清单。"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import VaultError, system

# 和 desk 体检用的规则一致
SECRET = re.compile(
    r"密码|口令|私钥|助记词|恢复码|password|passwd|private[-_ ]?key|mnemonic|seed[-_ ]?phrase|recovery[-_ ]?codes?|"
    r"metamask|wallet|id_rsa|id_ed25519|\.(pem|p12|pfx|kdbx)$|\.asc$", re.I)
NOT_SECRET = re.compile(r"密码(清除|恢复|重置|破解|学|策略|规范|管理)", re.I)
PACKAGE = re.compile(r"\.(app|epub|bundle|framework|photoslibrary|sparsebundle|pages|numbers|key|rtfd|xcodeproj)$", re.I)


@dataclass
class Found:
    paths: list[Path] = field(default_factory=list)
    skipped: int = 0  # 没看的文件夹：隐藏的、包、还在 iCloud、别的卷、读不了


def look(roots: list[Path], image: Path) -> Found:
    out, seen = Found(), set()
    todo = []
    for r in roots:
        if not r.is_dir():
            raise VaultError(f"要检查的不是文件夹：{r}")
        todo.append((r, r.stat().st_dev))
    while todo:
        folder, dev = todo.pop()
        try:
            st = folder.lstat()
            if (st.st_dev, st.st_ino) in seen:
                continue
            seen.add((st.st_dev, st.st_ino))
            if st.st_dev != dev or st.st_flags & system.DATALESS:
                out.skipped += 1
                continue
            with os.scandir(folder) as entries:
                for e in entries:
                    if e.is_dir(follow_symlinks=False):
                        if e.name.startswith(".") or PACKAGE.search(e.name):
                            out.skipped += 1
                        else:
                            todo.append((Path(e.path), dev))
                    elif SECRET.search(e.name) and not NOT_SECRET.search(e.name) and not e.name.startswith("._") and Path(e.path) != image:
                        out.paths.append(Path(e.path))
        except OSError:
            out.skipped += 1
    out.paths.sort()
    return out
