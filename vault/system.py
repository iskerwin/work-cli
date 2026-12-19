"""和 macOS 打交道的地方：运行命令、终端输入口令、中断、不覆盖的改名、扩展属性、互斥锁。"""
from __future__ import annotations

import contextlib
import ctypes
import fcntl
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

from . import VaultError, config

HDIUTIL = "/usr/bin/hdiutil"
TRASH = ["/usr/bin/trash"]
OPEN = ["/usr/bin/open"]
BRCTL = ["/usr/bin/brctl", "download"]
DATALESS = 0x40000000  # SF_DATALESS：内容还在 iCloud
_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


# ── 命令 ──────────────────────────────────────────

def run(args: list[str], stdin=subprocess.DEVNULL, own_group: bool = False) -> subprocess.CompletedProcess[bytes]:
    """输出只留在内存里。被中断时先等子进程停下再往外抛，免得它在清理之后才挂上。"""
    with subprocess.Popen(args, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, process_group=0 if own_group else None) as p:
        try:
            out, err = p.communicate()
        except BaseException:
            with shielded():
                p.terminate()
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()
            raise
    return subprocess.CompletedProcess(args, p.returncode, out, err)


def need_terminal() -> None:
    if not sys.stdin.isatty():
        raise VaultError("需要在终端里输入口令；vault 不接受参数、环境变量或管道传来的口令")


@contextlib.contextmanager
def passphrase() -> Iterator[object]:
    """hdiutil 的标准输入：就是终端本身，由 hdiutil 提示并读取（不回显），本程序不经手。"""
    need_terminal()
    yield sys.stdin


# ── 中断 ──────────────────────────────────────────

def _interrupt(*_) -> None:
    raise KeyboardInterrupt


@contextlib.contextmanager
def interruptible() -> Iterator[None]:
    """关掉终端、kill 和 ^C 一样走正常的清理。"""
    old = {s: signal.signal(s, _interrupt) for s in _SIGNALS}
    try:
        yield
    finally:
        for s, h in old.items():
            signal.signal(s, h)


@contextlib.contextmanager
def shielded() -> Iterator[None]:
    """清理时不再被打断。"""
    old = {s: signal.signal(s, lambda *_: None) for s in _SIGNALS}
    try:
        yield
    finally:
        for s, h in old.items():
            signal.signal(s, h)


# ── 文件系统 ──────────────────────────────────────

_libc = ctypes.CDLL(None, use_errno=True)
for _name in ("flistxattr", "fgetxattr"):
    getattr(_libc, _name).restype = ctypes.c_ssize_t
_libc.flistxattr.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
_libc.fgetxattr.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
_libc.fsetxattr.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]


def rename_new(src_fd: int, src: str, dst_fd: int, dst: str) -> None:
    """原子改名；目标已存在时报 FileExistsError，绝不覆盖。"""
    if _libc.renameatx_np(src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), 4):  # RENAME_EXCL
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), dst)


def _sized(call) -> bytes:
    while True:
        size = call(None, 0)
        if size <= 0:
            if size < 0:
                raise OSError(ctypes.get_errno(), "读不出扩展属性")
            return b""
        buf = ctypes.create_string_buffer(size)
        if (got := call(buf, size)) >= 0:
            return buf.raw[:got]
        if ctypes.get_errno() != 34:  # ERANGE：刚好变大了，重来
            raise OSError(ctypes.get_errno(), "读不出扩展属性")


def xattrs(fd: int) -> dict[bytes, bytes]:
    """有意义的扩展属性：标签、资源分支、第三方写的。系统自己维护的（隔离标记、iCloud 状态等）不算。"""
    names = _sized(lambda b, n: _libc.flistxattr(fd, b, n, 0)).split(b"\0")
    keep = [n for n in names if n and (not n.startswith(b"com.apple.") or n in (b"com.apple.ResourceFork", b"com.apple.FinderInfo") or n.startswith(b"com.apple.metadata:"))]
    return {n: _sized(lambda b, size, n=n: _libc.fgetxattr(fd, n, b, size, 0, 0)) for n in keep}


def set_xattr(fd: int, name: bytes, value: bytes) -> None:
    """设不上也不报错：随后的比对会发现。"""
    _libc.fsetxattr(fd, name, value, len(value), 0, 0)


def sync(fd: int) -> None:
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    except OSError:
        os.fsync(fd)


@contextlib.contextmanager
def lock(image: Path) -> Iterator[None]:
    """同一个映像同时只让一个 vault 操作。锁文件名是设备号和节点号，不含路径。"""
    st = image.stat()
    folder = config.state() / "locks"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(folder / f"{st.st_dev}-{st.st_ino}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise VaultError("另一个 vault 正在使用这个映像，等它结束后再试") from None
        yield
    finally:
        os.close(fd)
