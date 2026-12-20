"""文件树：路径检查、复制、逐项比对、不覆盖地放到位。全程用目录描述符往下走，不跟随软链接。"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import re
import secrets
import shutil
import stat
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from . import VaultError, system

BLOCK = 1 << 20
STAGE = ".vault-tmp-"  # 没完成的内容只在这个名字下面，不会被当成成品
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_SYSTEM_LINKS = {"/var", "/tmp", "/etc"}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def shown(text: object) -> str:
    """显示用：文件名里的控制字符换掉，免得改动终端画面。"""
    return _CONTROL.sub("�", str(text).encode("utf-8", "replace").decode())


# ── 路径 ──────────────────────────────────────────

def strict(given: str | Path) -> Path:
    """绝对路径，逐级确认没有经过软链接（系统自带的 /var、/tmp、/etc 除外）。最后一级可以还不存在。"""
    now = Path("/")
    for part in Path(os.path.join(os.getcwd(), Path(given).expanduser())).parts[1:]:
        now = now.parent if part == ".." else now / part
        if now.is_symlink():
            if str(now) not in _SYSTEM_LINKS:
                raise VaultError(f"路径经过软链接，没有继续：{shown(now)}\n请改用它指向的真实位置")
            now = Path("/private") / now.name
    return now


def place(text: str) -> Path:
    """映像里的位置：相对路径，可以写成 vault:位置。"""
    text = text.removeprefix("vault:")
    parts = text.rstrip("/").split("/")
    if not text or any(p in ("", ".", "..") for p in parts) or _CONTROL.search(text):
        raise VaultError("映像里的位置要写相对路径，不能有 ..、空的一级或控制字符")
    if any(p.startswith(STAGE) for p in parts):
        raise VaultError(f"{STAGE} 开头的名字留给没完成的内容，请换一个")
    return Path(*parts)


def open_dir(root: int, parts: tuple[str, ...], create: bool = False) -> tuple[int, list[tuple[str, ...]]]:
    """从 root 逐级打开文件夹；返回描述符和新建的各级。"""
    fd, made = os.dup(root), []
    try:
        for n, p in enumerate(parts, 1):
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(p, 0o700, dir_fd=fd)
                    made.append(parts[:n])
            try:
                below = os.open(p, _DIR, dir_fd=fd)
            except FileNotFoundError:
                raise VaultError(f"没有这个位置：{shown('/'.join(parts[:n]))}") from None
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise VaultError(f"不是文件夹，或是软链接，没有继续：{shown('/'.join(parts[:n]))}") from None
                raise
            os.close(fd)
            fd = below
        return fd, made
    except BaseException:
        os.close(fd)
        drop_dirs(root, made)
        raise


def drop_dirs(root: int, made: list[tuple[str, ...]]) -> None:
    """收回自己新建的空文件夹；里面有东西的系统不会让删。"""
    for parts in reversed(made):
        with contextlib.suppress(OSError, VaultError):
            fd, _ = open_dir(root, parts[:-1])
            try:
                os.rmdir(parts[-1], dir_fd=fd)
            finally:
                os.close(fd)


def exists(fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


# ── 清单 ──────────────────────────────────────────

@dataclass(frozen=True)
class Item:
    folder: bool
    size: int
    digest: str
    attrs: tuple[tuple[bytes, bytes], ...]
    ident: tuple[int, ...]  # 设备、节点、权限、链接数、大小、修改和变更时间


Manifest = dict[str, Item]


def ident(st: os.stat_result) -> tuple[int, ...]:
    return st.st_dev, st.st_ino, st.st_mode, st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _kind(st: os.stat_result, dev: int, rel: str) -> bool:
    """True 是文件夹，False 是普通文件，其余停下。"""
    if st.st_dev != dev:
        raise VaultError(f"里面挂着另一个卷，没有继续：{shown(rel)}")
    if stat.S_ISLNK(st.st_mode):
        raise VaultError(f"里面有软链接，没有继续：{shown(rel)}\n软链接指向的内容不会被加密，请先换成真实文件")
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        raise VaultError(f"里面有管道、套接字或设备文件，没有继续：{shown(rel)}")
    return stat.S_ISDIR(st.st_mode)


def _join(rel: str, name: str) -> str:
    return f"{rel}/{name}" if rel else name


def _add(out: Manifest, rel: str, item: Item) -> None:
    if nfc(rel) in out:
        raise VaultError(f"有两个看起来相同的文件名，没有继续：{shown(rel)}")
    out[nfc(rel)] = item


@dataclass
class Survey:
    files: int = 0
    folders: int = 0
    size: int = 0
    waiting: int = 0  # 还在 iCloud 的
    linked: int = 0  # 另有硬链接的文件
    items: dict[str, tuple[bool, tuple[int, ...]]] = field(default_factory=dict)  # 每一项：是否在 iCloud、身份


def survey(path: Path, avoid: Path | None = None) -> Survey:
    """只看名字和属性，不打开文件，不触发 iCloud 下载。avoid 是映像本身，不能在里面。"""
    out, dev = Survey(), path.lstat().st_dev
    bad = avoid.stat() if avoid else None
    todo = [path]
    while todo:
        p = todo.pop()
        st = p.lstat()
        if bad and (st.st_dev, st.st_ino) == (bad.st_dev, bad.st_ino):
            raise VaultError(f"要加密的内容里包含映像自己，没有继续：{shown(p)}")
        cloud = bool(st.st_flags & system.DATALESS) or (p.name.startswith(".") and p.name.endswith(".icloud"))
        out.waiting += cloud
        out.items["" if p == path else nfc(str(p.relative_to(path)))] = cloud, ident(st)
        if _kind(st, dev, str(p)):
            out.folders += 1
            if not cloud:  # 列出还在 iCloud 的文件夹会触发下载
                todo += p.iterdir()
        else:
            out.files += 1
            out.size += st.st_size
            out.linked += st.st_nlink > 1
    return out


def unchanged(seen: Survey, now: dict[str, tuple[int, ...]]) -> bool:
    """现在的每一项还是预览时给用户看过的那些。刚从 iCloud 下载的只有变更时间可以不同。"""
    return seen.items.keys() == now.keys() and all(
        now[k][:-1] == was[:-1] if cloud else now[k] == was for k, (cloud, was) in seen.items.items())


def _entry(fd: int, folder: bool, digest: str = "") -> Item:
    st = os.fstat(fd)
    return Item(folder, 0 if folder else st.st_size, digest, tuple(sorted(system.xattrs(fd).items())), ident(st))


def _blocks(fd: int) -> Iterator[bytes]:
    while data := os.read(fd, BLOCK):
        yield data


def _open_same(parent: int, name: str, st: os.stat_result, folder: bool, rel: str) -> int:
    """打开刚才看过的那一个；中间被换掉的不认。"""
    fd = os.open(name, _DIR if folder else _FILE, dir_fd=parent)
    if (os.fstat(fd).st_dev, os.fstat(fd).st_ino) != (st.st_dev, st.st_ino):
        os.close(fd)
        raise VaultError(f"处理时内容被换掉了：{shown(rel)}")
    return fd


def read(parent: int, name: str) -> Manifest:
    """重新读一遍，列出每一项和内容摘要。"""
    out: Manifest = {}
    dev = os.stat(name, dir_fd=parent, follow_symlinks=False).st_dev

    def go(parent: int, name: str, rel: str) -> None:
        st = os.stat(name, dir_fd=parent, follow_symlinks=False)
        folder = _kind(st, dev, rel or name)
        fd = _open_same(parent, name, st, folder, rel)
        try:
            if folder:
                _add(out, rel, _entry(fd, True))
                for n in sorted(os.listdir(fd)):
                    go(fd, n, _join(rel, n))
                return
            with contextlib.suppress(OSError):
                fcntl.fcntl(fd, fcntl.F_NOCACHE, 1)
            h = hashlib.sha256()
            for data in _blocks(fd):
                h.update(data)
            _add(out, rel, _entry(fd, False, h.hexdigest()))
        finally:
            os.close(fd)

    go(parent, name, "")
    return out


def copy(parent: int, name: str, to: int, to_name: str, private: bool) -> Manifest:
    """复制一个文件或文件夹，返回读到的原件清单。private：取回的明文只有自己能读写。"""
    out: Manifest = {}
    dev = os.stat(name, dir_fd=parent, follow_symlinks=False).st_dev

    def finish(src: int, dst: int, st: os.stat_result, folder: bool) -> None:
        for k, v in system.xattrs(src).items():
            system.set_xattr(dst, k, v)
        mode = (0o700 if folder else 0o600 | st.st_mode & 0o100) if private else stat.S_IMODE(st.st_mode) & 0o777 | (0o700 if folder else 0o600)
        os.fchmod(dst, mode)
        os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
        system.sync(dst)

    def go(parent: int, name: str, to: int, to_name: str, rel: str) -> None:
        st = os.stat(name, dir_fd=parent, follow_symlinks=False)
        folder = _kind(st, dev, rel or name)
        src = _open_same(parent, name, st, folder, rel)
        try:
            if folder:
                _add(out, rel, _entry(src, True))
                os.mkdir(to_name, 0o700, dir_fd=to)
                dst = os.open(to_name, _DIR, dir_fd=to)
                try:
                    for n in sorted(os.listdir(src)):
                        go(src, n, dst, n, _join(rel, n))
                    finish(src, dst, st, True)
                finally:
                    os.close(dst)
                return
            dst = os.open(to_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=to)
            try:
                h = hashlib.sha256()
                for data in _blocks(src):
                    h.update(data)
                    write(dst, data)
                finish(src, dst, st, False)
            finally:
                os.close(dst)
            if ident(os.fstat(src)) != ident(st):
                raise VaultError(f"复制时原件正在改动：{shown(rel or name)}")
            _add(out, rel, _entry(src, False, h.hexdigest()))
        finally:
            os.close(src)

    go(parent, name, to, to_name, "")
    return out


def write(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def compare(a: Manifest, b: Manifest) -> int:
    """文件集合、类型、大小和内容都要一致；返回扩展属性不同的个数。"""
    if a.keys() != b.keys():
        raise VaultError(f"文件清单不一致（原件 {len(a)} 项，副本 {len(b)} 项）")
    for rel, x in a.items():
        y = b[rel]
        if (x.folder, x.size, x.digest) != (y.folder, y.size, y.digest):
            raise VaultError(f"内容不一致：{shown(rel) or '（这个文件）'}")
    return sum(x.attrs != b[rel].attrs for rel, x in a.items())


# ── 放到位 ────────────────────────────────────────

@contextlib.contextmanager
def stage(parent: int) -> Iterator[tuple[int, str]]:
    """同一个卷里的临时文件夹（只有自己能进），结束时总会删掉。"""
    name = STAGE + secrets.token_hex(6)
    fd = -1
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
        fd = os.open(name, _DIR, dir_fd=parent)
        yield fd, name
    finally:
        with system.shielded():
            if fd >= 0:
                os.close(fd)
            if exists(parent, name):
                try:
                    shutil.rmtree(name, dir_fd=parent)
                except OSError:
                    raise VaultError(f"没有完成的内容删不掉，请手动删除：{name}") from None


def publish(src: int, name: str, dst: int, final: str) -> None:
    try:
        system.rename_new(src, name, dst, final)
    except FileExistsError:
        raise VaultError(f"已经有同名的 {shown(final)}，没有覆盖") from None
    system.sync(dst)


def transfer(src: int, name: str, dst: int, final: str, private: bool, root: int | None = None,
             check: Callable[[Manifest], None] = lambda _: None) -> tuple[Manifest, int]:
    """复制到临时文件夹，重新读出来比对，一致才改成正式的名字。返回原件清单和扩展属性不同的个数。"""
    with stage(dst if root is None else root) as (box, _):
        before = copy(src, name, box, "x", private)
        check(before)
        odd = compare(before, read(box, "x"))
        publish(box, "x", dst, final)
    return before, odd


def count(m: Manifest) -> str:
    folders = sum(i.folder for i in m.values())
    return f"{len(m) - folders} 个文件" + (f"、{folders} 个文件夹" if folders else "")
