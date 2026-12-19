"""路径和文件系统的底层操作。真正改文件的只有 move、mkdir、rmdir 三个函数：从不覆盖，从不跟着软链接走，从不删除文件。"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import hashlib
import json
import os
import stat
from pathlib import Path

from . import TidyError

RENAME_EXCL = 0x4  # 目标已经在就失败；只改大小写或 Unicode 写法时 APFS 认得是同一个文件，照样成功
F_GETPATH = 50
SF_DATALESS = 0x40000000  # 只有名字、内容还在 iCloud 的文件
HASH_LIMIT = 1 << 30  # 比这大的不算内容指纹，只比 inode、大小和时间

_libc = ctypes.CDLL(None, use_errno=True)


def lexists(p: Path) -> bool:
    return os.path.lexists(p)


def dataless(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_flags", 0) & SF_DATALESS)


def real_dir(p: Path) -> Path | None:
    """目录的真实写法：软链接已解开，大小写和 Unicode 与磁盘上一致；不在就是 None。"""
    try:
        fd = os.open(p, os.O_EVTONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        return Path(os.fsdecode(fcntl.fcntl(fd, F_GETPATH, b"\0" * 1024).rstrip(b"\0")))
    finally:
        os.close(fd)


def too_wide(p: Path, home: Path) -> str:
    """大到不该当成整理范围的目录。"""
    home = real_dir(home) or home
    if p == home or p in home.parents or p in (Path("/private"), Path("/private/var"), Path("/Volumes"), Path("/opt")):
        return "范围太大，请指定里面的具体目录"
    if p.parts[:2] in {("/", x) for x in ("System", "Library", "bin", "sbin", "usr", "etc", "dev", "cores", "Applications")}:
        return "这是系统目录"
    cloud = home / "Library/Mobile Documents/com~apple~CloudDocs"
    if p.is_relative_to(home / "Library") and (p == cloud or not p.is_relative_to(cloud)):
        return "这是系统或应用的数据目录" if p != cloud else "范围太大，请指定里面的具体目录"
    for d in ("Developer", "Backups", ".Trash"):
        if p.is_relative_to(home / d):
            return f"~/{d} 不归 tidy 管"
    if p.is_relative_to(home) and any(x.startswith(".") for x in p.relative_to(home).parts):
        return "隐藏目录不归 tidy 管"
    return ""


def entry(p: Path) -> Path:
    """一个文件或目录的真实写法：父目录解成真实路径（途中有软链接就拒绝），名字取磁盘上的写法。"""
    p = Path(os.path.expanduser(p))
    if ".." in p.parts:
        raise TidyError(f"路径里不能有 ..：{p}")
    p = p.absolute()
    parent = real_dir(p.parent)
    if parent is None or not lexists(p):
        raise TidyError(f"文件不在：{p}")
    if _unlinked(p.parent) != _unlinked(parent):
        raise TidyError(f"路径经过了软链接，不处理：{p}")
    from .config import key

    st = os.lstat(p)
    for e in os.scandir(parent):
        if key(e.name) == key(p.name) and e.inode() == st.st_ino:
            return parent / e.name
    raise TidyError(f"文件不在：{p}")


def _unlinked(p: Path) -> str:
    """比较用：/tmp、/var、/etc 是系统自己的软链接，不算。"""
    from .config import key

    text = str(p)
    return key("/private" + text if text.split("/")[1:2] and text.split("/")[1] in ("tmp", "var", "etc") else text)


# ── 指纹 ──────────────────────────────────────────

def digest(p: Path) -> str:
    """内容的 SHA-256。先看清楚是不是本机有的普通文件：读 iCloud 占位会触发下载。"""
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or dataless(st):
            raise TidyError(f"内容还在 iCloud 或不是普通文件：{p}")
        return hashlib.file_digest(f, "sha256").hexdigest()


def contents(p: Path) -> dict[str, list[int]]:
    """目录里的每一项：相对路径 → [inode, 大小, 修改时间]；子目录只记 inode。不含访达打开过就会改的 .DS_Store。"""
    out = {}
    for d, dirs, files in os.walk(p, onerror=_raise):
        for n in {*dirs, *files} - {".DS_Store"}:
            st = os.lstat(os.path.join(d, n))
            rel = os.path.relpath(os.path.join(d, n), p)
            out[rel] = [st.st_ino, -1, 0] if stat.S_ISDIR(st.st_mode) else [st.st_ino, st.st_size, st.st_mtime_ns]
    return out


def fingerprint(p: Path) -> dict:
    """一项现在的样子。文件含内容指纹；目录是里面所有东西的清单（名字、inode、大小、时间）。"""
    st = os.lstat(p)
    out = {"dev": st.st_dev, "ino": st.st_ino, "mode": stat.S_IFMT(st.st_mode)}
    if stat.S_ISDIR(st.st_mode):
        return out | {"tree": hashlib.sha256(json.dumps(sorted(contents(p).items())).encode()).hexdigest()}
    out |= {"size": st.st_size, "mtime": st.st_mtime_ns, "ctime": st.st_ctime_ns}
    if stat.S_ISREG(st.st_mode) and not dataless(st) and st.st_size <= HASH_LIMIT:
        out["sha"] = digest(p)
    return out


def _raise(e: OSError) -> None:
    raise e


def changed(p: Path, was: dict) -> str:
    """和当时相比变了什么；没变是空的。"""
    try:
        st = os.lstat(p)
    except OSError:
        return "已不在"
    if (st.st_dev, st.st_ino, stat.S_IFMT(st.st_mode)) != (was["dev"], was["ino"], was["mode"]):
        return "已换成另一个文件"
    if "tree" in was:
        if was["tree"] is None:  # 只认是不是同一个目录
            return ""
        return "" if fingerprint(p)["tree"] == was["tree"] else "里面的内容变了"
    if (st.st_size, st.st_mtime_ns) != (was["size"], was["mtime"]):
        return "内容改过"
    # 打开文件、加标签也会改 ctime：只有它变了时再核对内容
    if st.st_ctime_ns != was["ctime"] and "sha" in was and digest(p) != was["sha"]:
        return "内容改过"
    return ""


def not_twin(p: Path, keep: Path) -> str:
    """现在就读两份内容比一遍：keep 为什么不能算 p 的另一份；能算是空的。不用指纹：大文件的指纹里没有内容。"""
    try:
        a, b = os.lstat(p), os.lstat(keep)
        if not stat.S_ISREG(b.st_mode) or real_dir(keep.parent) != keep.parent:
            return "不再是普通文件"
        if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino):
            return "和它是同一个文件"
        if a.st_size != b.st_size or digest(p) != digest(keep):
            return "内容不再相同"
        now = os.lstat(keep)
        return "" if (now.st_ino, now.st_size, now.st_mtime_ns) == (b.st_ino, b.st_size, b.st_mtime_ns) else "正在改动"
    except (OSError, TidyError):
        return "已不在或读不了"


# ── 改文件 ────────────────────────────────────────

def _folder(p: Path) -> int:
    """打开目录；路径上任何一级是软链接都失败。"""
    try:
        return os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW_ANY)
    except OSError as e:
        why = "路径经过了软链接" if e.errno == errno.ELOOP else "目录不在" if e.errno == errno.ENOENT else e.strerror
        raise TidyError(f"{why}：{p}") from None


def move(src: Path, dst: Path, ino: int) -> None:
    """把 src（inode 要对得上）移到 dst。同一卷内一步完成，目标已有东西就失败。"""
    a = _folder(src.parent)
    try:
        b = _folder(dst.parent)
        try:
            try:
                st = os.stat(src.name, dir_fd=a, follow_symlinks=False)
            except FileNotFoundError:
                raise TidyError(f"已不在：{src}") from None
            if st.st_ino != ino or stat.S_ISLNK(st.st_mode):
                raise TidyError(f"已换成另一个文件：{src}")
            if st.st_dev != os.fstat(b).st_dev:
                raise TidyError(f"在不同的卷上，不移动（跨卷只能复制再删除）：{dst}")
            if _libc.renameatx_np(a, os.fsencode(src.name), b, os.fsencode(dst.name), ctypes.c_uint(RENAME_EXCL)):
                code = ctypes.get_errno()
                raise TidyError(f"已有同名文件，不覆盖：{dst}" if code == errno.EEXIST else f"移动失败（{os.strerror(code)}）：{src}")
        finally:
            os.close(b)
    finally:
        os.close(a)


def mkdir(p: Path) -> int:
    """新建一层目录，返回它的 inode。"""
    fd = _folder(p.parent)
    try:
        os.mkdir(p.name, dir_fd=fd)
        return os.stat(p.name, dir_fd=fd, follow_symlinks=False).st_ino
    except OSError as e:
        raise TidyError(f"建不了目录（{e.strerror}）：{p}") from None
    finally:
        os.close(fd)


def rmdir(p: Path, ino: int) -> bool:
    """收回自己建的空目录；里面有东西，或已经不是那个目录，就留着。"""
    try:
        fd = _folder(p.parent)
    except TidyError:
        return False
    try:
        if os.stat(p.name, dir_fd=fd, follow_symlinks=False).st_ino != ino:
            return False
        os.rmdir(p.name, dir_fd=fd)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def same_volume(src: Path, dst: Path) -> bool:
    """dst 最近的已有上级目录和 src 在同一卷上。"""
    d = dst
    while not d.exists() and d != d.parent:
        d = d.parent
    return os.lstat(src).st_dev == os.stat(d).st_dev
