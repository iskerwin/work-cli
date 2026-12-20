"""每个动作分两步：先 plan（只看，不挂载、不下载、不写），确认后再执行。"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import re
import stat
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import VaultError, config, image as images, system, tree
from .tree import shown

FETCH_WAIT = 300
CLOUD = Path("Library/Mobile Documents/com~apple~CloudDocs")
_HIDDEN = {".fseventsd", ".Spotlight-V100", ".Trashes", ".TemporaryItems", ".DocumentRevisions-V100"}
Say = Callable[[str], None]


def size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def _parent(path: Path) -> int:
    """打开目标所在的文件夹。"""
    if not path.parent.is_dir():
        raise VaultError(f"没有这个文件夹：{shown(path.parent)}")
    return os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)


# ── 放进映像 ──────────────────────────────────────

@dataclass
class Add:
    image: Path
    src: Path
    place: Path
    trash: bool
    seen: tree.Survey
    image_id: tuple[int, int]  # 预览时的映像文件

    def lines(self) -> list[str]:
        s = self.seen
        out = [f"原件  {shown(self.src)}（{s.files} 个文件，{size(s.size)}）", f"放入  vault:{shown(self.place)}", f"映像  {shown(self.image)}"]
        if s.waiting:
            out.append(f"先从 iCloud 下载 {s.waiting} 项")
        if self.trash:
            out += ["核对一致并推出映像后，原件移到系统废纸篓", "废纸篓、iCloud「最近删除」和 Time Machine 里仍可能有明文，要自己清理"]
        else:
            out.append("原件保留在原处，库外仍有明文")
        return out


def default_place(src: Path) -> Path:
    """照搬原件相对 Work、Documents 或主目录的位置。"""
    home = Path.home()
    for base in (home / CLOUD / "Work", home / "Documents", home / CLOUD, home):
        if src.is_relative_to(base) and src != base:
            return src.relative_to(base)
    return Path(src.name)


def plan_add(image: Path, given: str, place: str | None, trash: bool) -> Add:
    image = images.locate(image)
    src = tree.strict(given)
    if not src.exists():
        raise VaultError(f"原件不在：{shown(src)}")
    where = tree.place(place) if place is not None else tree.place(str(default_place(src)))
    if image.is_relative_to(src):
        raise VaultError("要加密的内容里包含映像自己，没有继续")
    images.need_encrypted(image)
    now = images.attached(image)
    if now:
        _, fd = images.enter(image)  # 先确认挂载点真的属于它，再拿来比较
        try:
            if src.lstat().st_dev == os.fstat(fd).st_dev:
                raise VaultError("原件已经在加密映像里")
        finally:
            os.close(fd)
    if now and trash:
        raise VaultError("映像已经打开，不能同时移走原件：先运行 vault close，再加 --trash 重试；或去掉 --trash，只复制")
    seen = tree.survey(src, image)
    if trash and seen.linked:
        raise VaultError(f"有 {seen.linked} 个文件另有硬链接，移走原件后别处仍是明文；去掉 --trash 只复制，或先处理硬链接")
    return Add(image, src, where, trash, seen, images.file_id(image))


CHANGED = "原件和预览时不一样了（被换掉、有增减，或多了硬链接），没有继续；请重新运行，看过预览再确认"


def _idents(p: Add) -> dict[str, tuple[int, ...]]:
    return {k: v for k, (_, v) in tree.survey(p.src, p.image).items.items()}


def fetch(src: Path, image: Path, say: Say) -> None:
    """让 iCloud 下载，等到每个文件都在本机。"""
    deadline, asked = time.monotonic() + FETCH_WAIT, False
    while (left := tree.survey(src, image).waiting):
        if not asked:
            say(f"正在从 iCloud 下载 {left} 项……")
        asked = True
        system.run([*system.BRCTL, str(src)])
        if time.monotonic() > deadline:
            raise VaultError(f"等了 {FETCH_WAIT // 60} 分钟，还有 {left} 项没有下载到本机，没有继续；在访达里选「立即下载」后再试")
        time.sleep(2)


def add(p: Add, say: Say) -> dict:
    with system.lock(p.image):
        fetch(p.src, p.image, say)
        up = _parent(p.src)
        try:
            if p.trash and not tree.unchanged(p.seen, _idents(p)):
                raise VaultError(CHANGED)
            with images.session(p.image, readonly=False, expect=p.image_id) as s:
                if p.trash and s.kept:
                    raise VaultError("映像刚被打开，没有继续；运行 vault close 后重试")
                before, odd = _put(p, up, s.fd)
            say(f"✓ 已放入 vault:{shown(p.place)}：{tree.count(before)}，逐项核对一致")
            done = {"引用": f"vault:{p.place}", "项数": len(before), "映像仍打开": s.kept, "原件": "保留"}
            if odd:
                say(f"! 有 {odd} 项的标签等附加信息没能完整保留，文件内容一致")
            if s.kept:
                say("映像原来就打开着，没有推出；用完运行 vault close")
            if not p.trash:
                say(f"! 原件还在原处，仍是明文：{shown(p.src)}")
                return done
            _discard(p, up, before, odd)
            say(f"原件已移到废纸篓：{shown(p.src)}")
            say("确认映像里能打开之后，再清空废纸篓；iCloud「最近删除」和 Time Machine 也可能有明文")
            return done | {"原件": "已移到废纸篓"}
        finally:
            os.close(up)


def _put(p: Add, up: int, root: int) -> tuple[tree.Manifest, int]:
    into, made = tree.open_dir(root, p.place.parts[:-1], create=True)
    try:
        if tree.exists(into, p.place.name):
            raise VaultError(f"映像里已经有 {shown(p.place)}，没有覆盖")
        done = tree.transfer(up, p.src.name, into, p.place.name, private=False, root=root, check=lambda m: _confirmed(p, m))
        made = []
        return done
    except OSError as e:
        if e.errno == 28:  # ENOSPC
            raise VaultError("映像空间不够，没有放入") from None
        raise
    finally:
        os.close(into)
        tree.drop_dirs(root, made)


def _confirmed(p: Add, copied: tree.Manifest) -> None:
    """要移走的，必须正是预览里确认过的。"""
    if p.trash and not tree.unchanged(p.seen, {k: i.ident for k, i in copied.items()}):
        raise VaultError(CHANGED)


def _discard(p: Add, up: int, before: tree.Manifest, odd: int) -> None:
    """只有原件和核对时完全一样，才请系统移到废纸篓。"""
    keep = "，原件没有移走"
    if odd:
        raise VaultError(f"已放入映像，但附加信息有差别{keep}：{shown(p.src)}")
    with _sealed(p, keep) as sealed:
        try:
            same = tree.read(up, p.src.name) == before and tree.strict(p.src) == p.src and \
                os.path.samestat(os.fstat(up), p.src.parent.stat())
            sealed()
            # 读一遍可能很久，最后再看一眼每一项的身份
            same = same and _idents(p) == {k: i.ident for k, i in before.items()}
        except OSError:
            same = False
        if not same:
            raise VaultError(f"已放入映像，但核对之后原件又有改动{keep}：{shown(p.src)}\n映像里是改动前的内容")
        r = system.run([*system.TRASH, str(p.src)])
    if r.returncode or os.path.lexists(p.src):
        raise VaultError(f"已放入映像，但系统没能把原件移到废纸篓，请自己检查：{shown(p.src)}")


@contextlib.contextmanager
def _sealed(p: Add, keep: str) -> Iterator[Callable[[], None]]:
    """映像还是预览时那个文件、确实已经推出；期间锁住它，别的程序打不开。给出的函数可以随时再核对一次。"""
    def check(held: bool = True) -> None:
        if images.file_id(p.image) != p.image_id:
            raise VaultError(f"映像文件被换掉或移走了{keep}：{shown(p.src)}\n请先找到放入内容的那个映像：{shown(p.image)}")
        if images.attached(p.image, held):
            raise VaultError(f"映像推出后又被打开了{keep}：{shown(p.src)}")

    check(held=False)
    try:
        with images.exclusive(p.image):
            check()
            yield check
    except VaultError as e:
        raise VaultError(str(e) if keep[1:] in str(e) else f"{e}{keep}") from None


# ── 列出、取回 ────────────────────────────────────

def names(root: int, start: Path | None) -> tuple[list[dict], int]:
    """文件和空文件夹的相对位置；第二个值是没完成的残留个数。不打开任何文件。"""
    rows, left = [], 0

    def go(fd: int, rel: str) -> None:
        nonlocal left
        found = 0
        for n in sorted(os.listdir(fd)):
            if n.startswith(tree.STAGE):
                left += 1
                continue
            if n == ".DS_Store" or (not rel and n in _HIDDEN):
                continue
            found += 1
            row(fd, n, f"{rel}/{n}" if rel else n)
        if rel and not found:
            rows.append({"位置": rel, "类型": "文件夹", "大小": 0})

    def row(fd: int, n: str, at: str) -> None:
        st = os.stat(n, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            below = os.open(n, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                go(below, at)
            finally:
                os.close(below)
        else:
            rows.append({"位置": at, "类型": "文件" if stat.S_ISREG(st.st_mode) else "其他", "大小": st.st_size})

    if start is None:
        go(root, "")
    else:
        fd, _ = tree.open_dir(root, start.parts[:-1])
        try:
            if not tree.exists(fd, start.name):
                raise VaultError(f"映像里没有 {shown(start)}")
            row(fd, start.name, str(start))
        finally:
            os.close(fd)
    return rows, left


def listing(image: Path, start: str | None, word: str | None) -> tuple[list[dict], int]:
    image, at = images.locate(image), tree.place(start) if start is not None else None
    with system.lock(image), images.session(image, readonly=True) as s:
        rows, left = names(s.fd, at)
    if word:
        rows = [r for r in rows if tree.nfc(word).casefold() in tree.nfc(r["位置"]).casefold()]
    return [r | {"引用": f"vault:{r['位置']}"} for r in rows], left


@dataclass
class Get:
    image: Path
    place: Path | None  # None：解锁后再选
    given: Path
    into: bool  # given 是已有的文件夹，放到它里面

    @property
    def dest(self) -> Path:
        return self.given / self.place.name if self.into and self.place else self.given

    def lines(self) -> list[str]:
        out = [f"取出  {f'vault:{shown(self.place)}' if self.place else '解锁后选择'}", f"写到  {shown(self.dest)}", f"映像  {shown(self.image)}",
               "取回的是明文，只有当前用户能读写；用完要自己删除"]
        home = Path.home()
        if any(self.dest.is_relative_to(home / d) for d in ("Library/Mobile Documents", "Library/CloudStorage", "Documents", "Desktop")):
            out.append("! 目标位置可能会同步到云端")
        return out


def plan_get(image: Path, place: str | None, to: str) -> Get:
    image, given = images.locate(image), tree.strict(to)
    images.need_encrypted(image)
    p = Get(image, tree.place(place) if place is not None else None, given, given.is_dir())
    if not p.into and os.path.lexists(given):
        raise VaultError(f"已经有 {shown(given)}，没有覆盖")
    if p.place and os.path.lexists(p.dest):
        raise VaultError(f"已经有 {shown(p.dest)}，没有覆盖")
    if not p.dest.parent.is_dir():
        raise VaultError(f"没有这个文件夹：{shown(p.dest.parent)}")
    return p


def get(p: Get, say: Say, pick: Callable[[list[str]], str] | None = None) -> dict:
    with system.lock(p.image):
        with images.session(p.image, readonly=True) as s:
            if p.place is None:
                rows, _ = names(s.fd, None)
                p.place = tree.place(pick([r["位置"] for r in rows]))
            up = _parent(p.dest)
            try:
                if os.fstat(up).st_dev == os.fstat(s.fd).st_dev:
                    raise VaultError("目标就在加密映像里，没有继续")
                src, _ = tree.open_dir(s.fd, p.place.parts[:-1])
                try:
                    if not tree.exists(src, p.place.name):
                        raise VaultError(f"映像里没有 {shown(p.place)}")
                    got, odd = tree.transfer(src, p.place.name, up, p.dest.name, private=True)
                finally:
                    os.close(src)
            finally:
                os.close(up)
            say(f"✓ 已取回：{shown(p.dest)}（{tree.count(got)}，核对一致）")
            say("! 这是明文，只有当前用户能读写；用完请删除")
            if odd:
                say(f"! 有 {odd} 项的标签等附加信息没能完整保留，文件内容一致")
    if s.kept:
        say("映像原来就打开着，没有推出；用完运行 vault close")
    return {"写到": str(p.dest), "项数": len(got), "映像仍打开": s.kept}


# ── 打开、推出、状态 ──────────────────────────────

def plan_open(image: Path) -> tuple[Path, Path, bool]:
    """映像、挂载点、是不是已经打开。"""
    image = images.locate(image)
    images.need_encrypted(image)
    if images.attached(image):
        a, fd = images.enter(image)
        os.close(fd)
        return image, a.mount, True
    at = config.mount()
    if os.path.lexists(at) and (at.is_symlink() or not at.is_dir() or os.path.ismount(at) or any(at.iterdir())):
        raise VaultError(f"挂载点已被占用，而且不是这个映像，没有继续：{at}")
    return image, at, False


def open_(image: Path, say: Say) -> dict:
    with system.lock(images.locate(image)):
        image, at, already = plan_open(image)
        if not already:
            try:
                images.attach(image, at, readonly=False)
                _, fd = images.enter(image, at)
                os.close(fd)
            except BaseException:
                with system.shielded():
                    images.leave(image, at, None)
                raise
    say(f"{'映像原来就打开着' if already else '✓ 已打开'}：{at}")
    if system.run([*system.OPEN, str(at)]).returncode:
        say("! 访达没有打开这个文件夹，请自己打开")
    say("内容现在是解锁状态，用完运行 vault close")
    return {"挂载点": str(at), "原来就打开": already}


def close(image: Path, say: Say) -> dict:
    image = images.locate(image)
    with system.lock(image):
        a = images.attached(image)
        if a:
            if not images.in_use(image):
                raise VaultError(f"映像文件被换掉了，打开着的不是现在这个，没有推出；请在访达里推出：{a.mount or a.disk}")
            images.eject(image, a)
    say("✓ 已推出" if a else "映像没有打开")
    return {"推出": a is not None}


def status(image: Path) -> dict:
    """不解锁、不挂载。"""
    try:
        at = images.locate(image)
    except VaultError as e:
        return {"映像": str(image), "可用": False, "说明": str(e)}
    st, a = at.stat(), images.attached(at)
    safe, busy = a.encrypted if a else images.is_encrypted(at), not a and images.in_use(at)
    out = {"映像": str(at), "可用": safe, "加密": safe, "大小": st.st_size, "修改时间": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
           "打开": a is not None, "挂载点": str(a.mount) if a and a.mount else None, "说明": "正被别的程序使用" if busy else "" if safe else "这不是加密映像，不要往里放东西"}
    if a and safe:
        try:
            os.close(images.enter(at)[1])
        except (VaultError, OSError) as e:
            out |= {"可用": False, "说明": str(e)}
    return out


# ── 建库、备份、恢复 ──────────────────────────────

def _new_image(dest: Path) -> Path:
    if dest.suffix.lower() != ".dmg":
        raise VaultError("映像的文件名要以 .dmg 结尾")
    if os.path.lexists(dest):
        raise VaultError(f"已经有 {shown(dest)}，没有覆盖")
    if not dest.parent.is_dir():
        raise VaultError(f"没有这个文件夹：{shown(dest.parent)}")
    return dest


def plan_create(image: Path, capacity: str) -> Path:
    if not re.fullmatch(r"[1-9]\d{0,5}[mg]", capacity) or (capacity.endswith("m") and int(capacity[:-1]) < 10):
        raise VaultError("容量写成 200m 或 2g 这样，最小 10m")
    return _new_image(tree.strict(image))


@dataclass
class Copy:
    src: Path
    dest: Path
    digest: str | None  # 恢复时要对上的校验值；备份时为 None

    @property
    def sums(self) -> Path:
        return self.dest.with_name(self.dest.name + ".sha256")

    def lines(self) -> list[str]:
        restore = self.digest is not None
        out = [f"{'备份' if restore else '映像'}  {shown(self.src)}（{size(self.src.stat().st_size)}）", f"写到  {shown(self.dest)}"]
        if not restore:
            out.append(f"校验  {shown(self.sums)}")
            if self.dest.parent.stat().st_dev == self.src.stat().st_dev:
                out.append("! 备份和原映像在同一个磁盘卷上，磁盘坏了会一起丢")
        return [*out, "只复制加密的映像，不解锁；校验一致不代表口令还记得、能解锁"]


def _closed(image: Path) -> None:
    images.need_encrypted(image)
    if images.attached(image) or images.in_use(image):
        raise VaultError(f"映像正在使用，先运行 vault close：{shown(image)}")


def plan_backup(image: Path, to: str) -> Copy:
    image, dest = images.locate(image), tree.strict(to)
    if dest.is_dir():
        dest /= f"{image.stem}-{date.today():%Y-%m-%d}.dmg"
    p = Copy(image, _new_image(dest), None)
    if os.path.lexists(p.sums):
        raise VaultError(f"已经有 {shown(p.sums)}，没有覆盖")
    _closed(image)
    return p


def plan_restore(backup: str, to: str) -> Copy:
    src, dest = images.locate(tree.strict(backup)), _new_image(tree.strict(to))
    sums = src.with_name(src.name + ".sha256")
    try:
        found = re.match(r"([0-9a-f]{64})\b", sums.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        found = None
    if not found:
        raise VaultError(f"没有校验文件，不能确认备份完好：{shown(sums)}\n只有映像文件时，可以在访达里复制一份，再用 vault --image <副本> list 试着解锁")
    _closed(src)
    return Copy(src, dest, found[1])


def _digest(fd: int) -> str:
    h = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while data := os.read(fd, tree.BLOCK):
        h.update(data)
    return h.hexdigest()


def copy_image(p: Copy, say: Say) -> dict:
    """全程锁住原映像，别的程序打不开它；副本重新读一遍核对后才放到位。"""
    up = _parent(p.dest)
    try:
        with system.lock(p.src), images.exclusive(p.src) as src, tree.stage(up) as (box, box_name):
            if images.attached(p.src, held=True):
                raise VaultError("映像刚被打开，没有继续")
            before, h = os.fstat(src), hashlib.sha256()
            fd = os.open("x.dmg", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=box)
            try:
                while data := os.read(src, tree.BLOCK):
                    h.update(data)
                    tree.write(fd, data)
                system.sync(fd)
                with contextlib.suppress(OSError):
                    fcntl.fcntl(fd, fcntl.F_NOCACHE, 1)
                again = _digest(fd)
            finally:
                os.close(fd)
            if tree.ident(os.fstat(src)) != tree.ident(before) or not os.path.samestat(before, p.src.stat()):
                raise VaultError("复制时映像有改动，没有留下副本；请重试")
            if h.hexdigest() != again:
                raise VaultError("副本和原件不一致，没有留下副本")
            if p.digest is not None and p.digest != again:
                raise VaultError("备份和校验文件对不上，可能已损坏，没有恢复")
            images.need_encrypted(p.dest.parent / box_name / "x.dmg")
            _release(p, box, up, again)
    finally:
        os.close(up)
    say(f"✓ {'已恢复到' if p.digest else '已备份到'} {shown(p.dest)}，副本核对一致")
    say(f"! 这不代表能解锁；用 vault --image {shown(p.dest)} list 试一次口令" + ("；原来的映像没有动" if p.digest else "。口令要另外保管，丢了谁也打不开"))
    return {"写到": str(p.dest), "校验值": again}


def _release(p: Copy, box: int, up: int, digest: str) -> None:
    """先放校验文件再放映像：中途断电只会多一个校验文件，不会有看似完整的备份。"""
    if p.digest is not None:
        return tree.publish(box, "x.dmg", up, p.dest.name)
    fd = os.open("sum", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=box)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"{digest}  {p.dest.name}\n")
    tree.publish(box, "sum", up, p.sums.name)
    try:
        tree.publish(box, "x.dmg", up, p.dest.name)
    except BaseException:
        os.unlink(p.sums.name, dir_fd=up)
        raise
