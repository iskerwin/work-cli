"""加密映像：确认它真的是加密的、挂载点真的属于它，挂载和推出。"""
from __future__ import annotations

import contextlib
import fcntl
import os
import plistlib
import re
import secrets
import stat
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from . import VaultError, system

EJECT_TRIES = 5


@dataclass(frozen=True)
class Attached:
    """系统里已连接的映像。mount 是它唯一的挂载点，没有或不止一个时为 None。"""
    disk: str
    device: str
    mount: Path | None
    encrypted: bool
    process: int  # 负责这次挂载的系统进程；设备号会重复使用，加上它才认得出是不是同一次


def locate(path: Path) -> Path:
    """映像的真实位置；不是普通文件、是软链接、还在 iCloud 的都停下。"""
    path = Path(os.path.abspath(path))
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise VaultError(f"没有映像：{path}\n新建用 vault create，别处的映像用 --image 指定") from None
    if not stat.S_ISREG(st.st_mode):
        raise VaultError(f"映像必须是普通文件，不能是软链接或文件夹：{path}")
    if st.st_flags & system.DATALESS:
        raise VaultError(f"映像还在 iCloud，没有下载到本机：{path}\n先在访达里下载")
    return path.parent.resolve() / path.name


def is_encrypted(path: Path) -> bool:
    r = system.run([system.HDIUTIL, "isencrypted", "-plist", str(path)])
    try:
        return r.returncode == 0 and plistlib.loads(r.stdout).get("encrypted") is True
    except plistlib.InvalidFileException:
        return False


def need_encrypted(path: Path) -> None:
    """已打开的映像被系统锁着，isencrypted 读不了，以系统清单里的标记为准。"""
    a = attached(path)
    if a.encrypted if a else is_encrypted(path):
        return
    if not a and in_use(path):
        raise VaultError("映像正被别的程序使用，没有继续")
    raise VaultError(f"这不是加密映像，没有继续：{path}")


def file_id(path: Path) -> tuple[int, int]:
    """映像文件本身的身份；路径后来指向别的文件、或者没有了，都会不同。"""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return 0, 0
    return st.st_dev, st.st_ino


def need_same(path: Path, expect: tuple[int, int]) -> None:
    if file_id(path) != expect:
        raise VaultError(f"映像文件被换掉或移走了，没有继续：{path}")


def _info() -> list[dict]:
    r = system.run([system.HDIUTIL, "info", "-plist"])
    if r.returncode:
        raise VaultError("读不出系统里已挂载的映像，没有继续")
    return plistlib.loads(r.stdout).get("images", [])


def _same(given: str, image: Path) -> bool:
    if os.path.realpath(given) == str(image):
        return True
    try:
        return os.path.samefile(given, image)
    except OSError:
        return False


def attached(image: Path, held: bool = False) -> Attached | None:
    """hdiutil info 偶尔会漏报正挂着的映像（实测约千分之一），所以没找到时至少再看一遍；映像文件还锁着就多等一会。
    held：锁是自己加的，不说明有人在用。"""
    for n in range(6):
        if n:
            time.sleep(0.1 if n == 1 else 0.3)
        if a := _find(image):
            return a
        if n and (held or not in_use(image)):
            return None
    return None


def _find(image: Path) -> Attached | None:
    for i in _info():
        if _same(i.get("image-path", ""), image):
            entities = i.get("system-entities", [])
            disks = sorted((e["dev-entry"] for e in entities if "dev-entry" in e), key=lambda d: (len(d), d))
            mounts = [e for e in entities if e.get("mount-point")]
            one = mounts[0] if len(mounts) == 1 else None
            return Attached(disks[0] if disks else "", one["dev-entry"] if one else "", Path(one["mount-point"]) if one else None,
                            i.get("image-encrypted") is True, i.get("hdid-pid", 0))
    return None


def enter(image: Path, at: Path | None = None) -> tuple[Attached, int]:
    """确认挂载点属于这个加密映像，返回它根目录的描述符。之后都从描述符往下走，挂载点被换掉也不会写错地方。"""
    a = attached(image)
    if a is None or a.mount is None:
        raise VaultError("映像没有正常挂载（要正好有一个卷）")
    if not a.encrypted:
        raise VaultError("系统报告挂载的不是加密映像，没有继续")
    if at is not None and os.path.realpath(a.mount) != os.path.realpath(at):
        raise VaultError(f"映像挂载到了别处，没有继续：{a.mount}")
    if not in_use(image):  # 打开着的映像一定锁着；没锁说明这个路径上已经是另一个文件
        raise VaultError(f"映像文件被换掉了，打开着的不是现在这个，没有继续：{image}")
    fd = os.open(a.mount, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.path.ismount(a.mount) or not _on_device(a) or os.fstat(fd).st_dev != os.stat(a.device).st_rdev:
            raise VaultError(f"{a.mount} 不属于这个加密映像，没有继续")
    except BaseException:
        os.close(fd)
        raise
    return a, fd


def attach(image: Path, at: Path, readonly: bool) -> None:
    with system.passphrase() as stdin:
        _tell("输入映像口令（由系统读取，不显示）")
        r = system.run([system.HDIUTIL, "attach", str(image), "-nobrowse", "-noautoopen", "-mountpoint", str(at), "-stdinpass", "-plist",
                        *(["-readonly"] if readonly else [])], stdin=stdin)
    if r.returncode:
        if b"uthentication" in r.stderr:
            raise VaultError("口令不对，没有打开")
        if re.search(rb"busy|temporarily unavailable", r.stderr):
            raise VaultError("映像正被别的程序使用，没有打开")
        raise VaultError("映像打不开（可能已损坏，或挂载点不可用）")


def _tell(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def eject(image: Path, mine: Attached) -> None:
    """正常推出 mine 这一次挂载，绝不强制，也绝不碰别的。每次动手前都重新核对，有一点不同就停下。
    以系统的映像列表为准：detach 报错但已经推出的也算成功。"""
    for n in range(EJECT_TRIES + 1):
        now = attached(image)
        if n and now is not None and n < EJECT_TRIES:
            # 等待期间设备号可能给了别的卷，不能拿等待前的清单去推出。
            time.sleep(1)
            now = attached(image)
        if now is None and mine.mount and _on_device(mine):
            raise VaultError(f"系统清单里没有这个映像，但它的卷还挂着，没有再推出：{mine.mount}")
        if now is None:
            if n == 0:
                raise VaultError("映像中途被别的程序推出了；请用 vault list 确认内容")
            return
        # 自己推出之后，系统会有一瞬间还列着同一次挂载、但卷已经没了
        leaving = n > 0 and now.mount is None and now.process == mine.process != 0
        if not leaving and (now != mine or not _on_device(mine)):
            raise VaultError(f"映像的挂载和刚才不一样了（被移动过，或推出后又被打开），没有推出：{now.mount or now.disk}\n内容可能仍处于解锁状态，请自己检查")
        if n == EJECT_TRIES:
            raise VaultError(f"推不出映像，内容仍处于解锁状态：{now.mount or now.disk}\n关掉正在用它的程序，再运行 vault close（没有强制推出）")
        if target := now.disk if leaving else mine.device or mine.disk:
            system.run([system.HDIUTIL, "detach", target], own_group=True)


def _on_device(a: Attached) -> bool:
    """挂载点上现在确实是这个设备，没有被别的卷盖住。"""
    if a.mount is None:
        return True
    try:
        return os.stat(a.mount).st_dev == os.stat(a.device).st_rdev
    except OSError:
        return False


@dataclass(frozen=True)
class Session:
    fd: int
    mount: Path
    kept: bool  # 用户已经打开的，用完不推出


@contextlib.contextmanager
def session(image: Path, readonly: bool, expect: tuple[int, int] | None = None) -> Iterator[Session]:
    """expect 是预览时的映像文件。已打开的就用它并保留；没打开的挂到一个只有自己能进的临时目录，成功、失败、中断都会推出。"""
    expect = expect or file_id(image)
    need_same(image, expect)
    need_encrypted(image)
    if attached(image):
        a, fd = enter(image)
        try:
            yield Session(fd, a.mount, True)
        finally:
            os.close(fd)
        return
    if in_use(image):
        raise VaultError("映像正被别的程序使用，没有打开")
    with system.passphrase():  # 没有终端就不必建临时目录了
        pass
    folder = Path(tempfile.mkdtemp(prefix="vault-")).resolve()
    at, fd, mine = folder / "vol", -1, None
    try:
        attach(image, at, readonly)
        mine, fd = enter(image, at)
        need_same(image, expect)
        yield Session(fd, mine.mount, False)
    finally:
        with system.shielded():
            if fd >= 0:
                os.close(fd)
            leave(image, at, mine)
            for d in (at, folder):
                with contextlib.suppress(OSError):
                    d.rmdir()


def leave(image: Path, at: Path, mine: Attached | None) -> None:
    """推出自己挂载的。mine 还没确认时（中途失败、中断）只认挂在 at 的；中断时 hdiutil 可能刚好还在挂载，多看几次。"""
    if mine:
        return eject(image, mine)
    tries = 5 if isinstance(sys.exception(), KeyboardInterrupt) else 1
    for n in range(tries):
        a = attached(image)
        if a and a.mount and os.path.realpath(a.mount) == os.path.realpath(at):
            return eject(image, a)
        if n < tries - 1:
            time.sleep(0.4)
    if a and a.mount is None:
        raise VaultError(f"系统里连着这个映像，但没有挂载，分不清是谁打开的，没有推出：{a.disk}")


def in_use(image: Path) -> bool:
    """hdiutil 打开映像时会加锁，只读打开也一样。"""
    try:
        with exclusive(image):
            return False
    except FileNotFoundError:
        return False
    except VaultError:
        return True


@contextlib.contextmanager
def exclusive(image: Path) -> Iterator[int]:
    """锁住映像文件：已打开的锁不住，锁住期间别的程序也打不开它。"""
    fd = os.open(image, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise VaultError("映像正在使用，先运行 vault close 或关掉正在用它的程序") from None
        yield fd
    finally:
        os.close(fd)


def create(dest: Path, size: str) -> None:
    """系统设口令建库，再解锁一次确认口令没输错，最后才放到 dest。"""
    part = dest.parent / f".vault-new-{secrets.token_hex(6)}.dmg"
    try:
        with system.passphrase() as stdin:
            _tell("设置新映像的口令（由系统读取，不显示）；建好后再输入一次核对")
            r = system.run([system.HDIUTIL, "create", "-size", size, "-fs", "APFS", "-volname", "Vault", "-type", "UDIF",
                            "-encryption", "AES-256", "-stdinpass", "-plist", str(part)], stdin=stdin)
        if r.returncode or not part.is_file():
            raise VaultError("没有建成映像（空间不够，或取消了口令）")
        part.chmod(0o600)
        with session(part, readonly=True):
            pass
        fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            system.rename_new(fd, part.name, fd, dest.name)
        except FileExistsError:
            raise VaultError(f"已经有 {dest}，没有覆盖") from None
        finally:
            os.close(fd)
    finally:
        with system.shielded():
            if part.exists() and not attached(part):
                part.unlink()
