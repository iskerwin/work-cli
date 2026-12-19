"""收件箱里能认定的残留：没下载完的、空的、已经解压过的压缩包、Office 锁文件。都放了一天以上才算，只提建议。"""
from __future__ import annotations

import os
import stat
import zipfile
import zlib
from pathlib import Path, PurePosixPath

from . import paths, protect

STALE = 24 * 3600
PARTIAL = frozenset({".crdownload", ".download", ".part", ".partial"})
LOCK = "~$"
NOISE = frozenset({".DS_Store", "Icon\r"})
_UTF8 = 0x800


def stale(p: Path, now: float) -> bool:
    try:
        return now - os.lstat(p).st_mtime > STALE
    except OSError:
        return False


def empty_folder(d: Path) -> bool:
    """除了访达留下的和空目录什么都没有。iCloud 占位文件（.x.pdf.icloud）不算空。"""
    try:
        for n in os.listdir(d):
            c = d / n
            if n not in NOISE and (c.is_symlink() or not c.is_dir() or not empty_folder(c)):
                return False
    except OSError:
        return False
    return True


def _members(z: zipfile.ZipFile) -> list[tuple[str, zipfile.ZipInfo]]:
    """压缩包里的文件 → (真实路径, 条目)。Windows 压缩的中文名是 GBK，zipfile 会按 cp437 读错。"""
    out = []
    for i in z.infolist():
        if i.is_dir():
            continue
        name = i.filename
        if not i.flag_bits & _UTF8:
            try:
                name = name.encode("cp437").decode("gbk")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
        parts = PurePosixPath(name).parts
        if parts and parts[0] != "__MACOSX" and parts[-1] not in NOISE:
            out.append((name, i))
    return out


def _same(p: Path, i: zipfile.ZipInfo) -> bool:
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode) or st.st_size != i.file_size or paths.dataless(st):
            return False
        crc = 0
        with p.open("rb") as f:
            while block := f.read(1 << 20):
                crc = zlib.crc32(block, crc)
        return crc == i.CRC
    except OSError:
        return False


def unpacked(zp: Path) -> Path | None:
    """压缩包已经解到哪里：每个文件都在、大小和校验值（CRC）都一致才算。"""
    try:
        if paths.dataless(os.lstat(zp)):
            return None
        with zipfile.ZipFile(zp) as z:
            members = _members(z)
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError):
        return None
    if not members or any(".." in PurePosixPath(n).parts or n.startswith("/") for n, _ in members):
        return None
    tops = {PurePosixPath(n).parts[0] for n, _ in members}
    bases = [(b, b) for b in (zp.parent / zp.stem, zp.parent / f"{zp.stem} 2")]
    if len(tops) == 1 and all(len(PurePosixPath(n).parts) > 1 for n, _ in members):
        bases.append((zp.parent, zp.parent / tops.pop()))
    return next((shown for base, shown in bases if shown.is_dir() and not shown.is_symlink() and all(_same(base / n, i) for n, i in members)), None)


def leftover(p: Path, inbox: bool, now: float) -> str:
    """p 可以清理的原因；不能就是空的。"""
    if p.is_symlink() or not stale(p, now):
        return ""
    if p.name.startswith(LOCK) and p.is_file():
        return "Office 打开文档时留下的锁文件"
    if not inbox:
        return ""
    if p.suffix.lower() in PARTIAL:
        return "没下载完的残留"
    if p.is_dir():
        return "空文件夹" if not protect.is_package(p) and empty_folder(p) else ""
    if not p.is_file() or paths.dataless(os.lstat(p)):
        return ""
    if p.stat().st_size == 0:
        return "空文件"
    if p.suffix.lower() == ".zip" and (to := unpacked(p)):
        return f"已解压到 {to.name}/，内容逐个核对一致"
    return ""
