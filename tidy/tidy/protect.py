"""不碰哪些东西，只在这里判断。每条都给出原因，和该用的工具。

hard：谁来都不动（连指定了也不动）。soft：tidy 不主动建议，用户明确指定单个文件时可以。"""
from __future__ import annotations

import functools
import os
import re
import stat
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from . import TidyError, paths
from .config import OLD_VERSIONS, Config, Scope, key

# 整个搬，不改名
PROTECTED_EXT = frozenset({".lic", ".txt", ".text", ".sql", ".md", ".dwg", ".drawio", ".vsd", ".rar", ".ipzip"})
# 里面的名字都不改：配置、巡检、授权码、报销
PROTECTED_DIR_WORDS = ("配置", "巡检", "授权", "报销")
DEVICE_REPORT = re.compile(r"客户\(|_IP\(|巡检时间")
PACKAGE_EXT = frozenset({".epub", ".app", ".bundle", ".photoslibrary", ".numbers", ".pages", ".key", ".rtfd", ".lproj",
                         ".framework", ".plugin", ".xcodeproj", ".sparsebundle", ".logicx", ".fcpbundle", ".musiclibrary", ".tvlibrary"})
DOC_PACKAGE = frozenset({".numbers", ".pages", ".key", ".rtfd", ".epub"})  # 是一份文档，可以改名
ALWAYS_SKIP = frozenset({"agents.md", "claude.md", "icon\r", "项目概览.md"})
DEV_MARKS = frozenset({".git", ".hg", ".svn", "pyproject.toml", "package.json", "cargo.toml", "go.mod", "node_modules", ".venv", "pom.xml",
                       "build.gradle", "cmakelists.txt", "package.swift", "gemfile", "composer.json", "setup.py"})

SECRET = re.compile(
    r"密码|口令|私钥|密钥|助记词|恢复码|令牌|password|passwd|passphrase|private[-_ ]?key|mnemonic|seed[-_ ]?phrase|recovery[-_ ]?codes?|"
    r"credential|api[-_ ]?key|access[-_ ]?key|(?<![a-z])(?:secret|token)s?(?![a-z])|metamask|wallet|id_(?:rsa|ed25519|ecdsa)|"
    r"\.(?:pem|p12|pfx|ppk|kdbx|keystore|jks|asc|env|ovpn|mobileconfig)$", re.I)
NOT_SECRET = re.compile(r"密码(清除|恢复|重置|破解|学|策略|规范|管理)", re.I)  # 只是讲密码的教材、手册
REIMB = re.compile(r"发票|报销|行程单|(?<![a-z])invoice(?![a-z])", re.I)
PHOTOS = re.compile(r"设备安装照片|安装照片|设备照片")
KB = re.compile(r"^00_.*项目库$")
DEAL = re.compile(r"合同|协议|报价|底价|工程量清单|标书")
SIGNED = re.compile(r"已签|盖章|签订|签字")
PROJECTS = "01_"


@dataclass(frozen=True)
class Guard:
    why: str
    hard: bool
    tool: str = ""  # 该用什么

    def __str__(self) -> str:
        return self.why + (f"；{self.tool}" if self.tool else "")


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def secret(name: str) -> bool:
    name = nfc(name)
    return bool(SECRET.search(name) and not NOT_SECRET.search(name))


def is_package(p: Path) -> bool:
    return p.suffix.lower() in PACKAGE_EXT


def skip_entry(name: str) -> bool:
    return name.startswith(".") or key(name) in ALWAYS_SKIP or name.endswith(".icloud")


def protected_dir_name(name: str) -> bool:
    return any(w in nfc(name) for w in PROTECTED_DIR_WORDS)


def protected_file_name(name: str) -> bool:
    return Path(name).suffix.lower() in PROTECTED_EXT or bool(DEVICE_REPORT.search(nfc(name)))


def entries(d: Path) -> list[Path]:
    """目录里 tidy 会看的东西：不含隐藏的、iCloud 占位、软链接、AGENTS.md 和生成的项目概览。读不了的目录当空的。"""
    try:
        with os.scandir(d) as it:
            return sorted(d / e.name for e in it if not skip_entry(e.name) and not e.is_symlink())
    except OSError:
        return []


@functools.lru_cache(maxsize=4096)
def _dev(d: Path, _mtime: int) -> bool:
    try:
        return any(n.lower() in DEV_MARKS for n in os.listdir(d))
    except OSError:
        return False


def dev_folder(d: Path) -> bool:
    """代码仓库或开发项目。"""
    try:
        return _dev(d, os.stat(d).st_mtime_ns)
    except OSError:
        return False


def keynote(p: Path) -> bool:
    """.key 既是 Keynote 文稿（zip）也是私钥的扩展名，看开头两个字节。"""
    try:
        with p.open("rb") as f:
            return f.read(2) == b"PK"
    except OSError:
        return False


def incomplete(p: Path) -> bool:
    """自己或里面有还没从 iCloud 下载的内容。"""
    try:
        st = os.lstat(p)
        if not stat.S_ISDIR(st.st_mode):
            return paths.dataless(st)
        for d, dirs, files in os.walk(p):
            if any(n.endswith(".icloud") and n.startswith(".") for n in files) or any(paths.dataless(os.lstat(os.path.join(d, n))) for n in [*dirs, *files]):
                return True
        return paths.dataless(st)
    except OSError:
        return True


def holds(p: Path, what) -> Path | None:
    """目录里有没有符合 what 的东西（包不进去看）。"""
    for d, dirs, files in os.walk(p):
        for n in [*dirs, *files]:
            if what(Path(d) / n):
                return Path(d) / n
        dirs[:] = [x for x in dirs if not is_package(Path(x))]
    return None


def _named(name: str) -> Guard | None:
    """只看一级名字：文件、目录、上层目录都用这一套。"""
    if name.startswith(".") or name.endswith(".icloud"):
        return Guard("隐藏文件或 iCloud 占位", True)
    if secret(name):
        return Guard("名字像密码或密钥", True, "用 vault add 放进加密映像")
    if KB.match(nfc(name)):
        return Guard("项目库由 kb 管", True, "用 kb")
    if "报销" in nfc(name):
        return Guard("报销资料由 reimb 管", True, "用 reimb")
    return None


def above(d: Path) -> list[Path]:
    """d 和它的各级上层，从外到里。在主目录里的从主目录下面算起，不在的从根目录下面算起；不管 d 在不在整理范围里。"""
    home = paths.real_dir(Path.home()) or Path.home()
    chain = [d, *d.parents]
    stop = home if d.is_relative_to(home) else Path(d.anchor)
    return [q for q in reversed(chain) if q != stop and q.is_relative_to(stop)]


def _shared(cfg: Config) -> set[Path]:
    """什么都往里放的地方：恰好有一个 package.json 不能说明它是代码目录。自定义的范围不算，它可能就是个仓库。"""
    temp = (Path("/tmp"), Path(tempfile.gettempdir()))
    home = paths.real_dir(Path.home()) or Path.home()
    return {*home.parents, home / "Library/Mobile Documents/com~apple~CloudDocs", *(r for t in temp if (r := paths.real_dir(t))),
            *(s.path for s in cfg.scopes.values() if s.kind != "custom")}


def zone(cfg: Config, d: Path) -> Guard | None:
    """目录 d 或它的任何一级上层是不是受保护的地方。范围根以上也看：自定义的根可能就建在报销、密钥或软件包里面。"""
    shared = _shared(cfg)
    for q in above(d):
        if got := _named(q.name):
            return Guard(f"在「{q.name}」里，{got.why}", got.hard, got.tool)
        if is_package(q):
            return Guard(f"在软件包「{q.name}」里面", True)
        if q not in shared and dev_folder(q):
            return Guard(f"在代码目录「{q.name}」里", True)
    return None


def allow_scopes(cfg: Config, scopes: list[Scope]) -> None:
    """要整理的范围本身不能在受保护的地方。"""
    for s in scopes:
        if got := zone(cfg, s.path):
            raise TidyError(f"不能整理 {s.path}：{got}")


def guard(cfg: Config, p: Path) -> Guard | None:
    """为什么不该动 p；可以动就是 None。p 是真实路径。从严到宽，先碰上哪条说哪条。"""
    try:
        st = os.lstat(p)
    except OSError:
        return Guard("文件不在", True)
    if any(p == s.path for s in cfg.scopes.values()):
        return Guard("这是范围本身", True)
    if stat.S_ISLNK(st.st_mode):
        return Guard("软链接", True)
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
        return Guard("不是普通文件", True)
    if why := paths.too_wide(p, Path.home()):
        return Guard(why, True)
    if got := zone(cfg, p.parent) or _named(p.name):
        return got
    if key(p.name) in ALWAYS_SKIP:
        return Guard("约定或生成的页面", True, "项目概览由 project 管" if "项目概览" in nfc(p.name) else "")
    if p.suffix.lower() == ".key" and stat.S_ISREG(st.st_mode) and not paths.dataless(st) and not keynote(p):
        return Guard("像私钥文件", True, "用 vault add 放进加密映像")
    if cfg.skipped(p):
        return Guard("设置里写明不碰的地方", True)
    if stat.S_ISDIR(st.st_mode) and dev_folder(p):
        return Guard("代码目录", True)
    if st.st_flags & (stat.UF_IMMUTABLE | stat.SF_IMMUTABLE | stat.UF_APPEND | stat.SF_APPEND):
        return Guard("文件已锁定", True)
    if incomplete(p):
        return Guard("还没有从 iCloud 下载完", True)
    if stat.S_ISDIR(st.st_mode) and (got := holds(p, lambda q: secret(q.name))):
        return Guard(f"里面有像密码或密钥的文件（{got.name}）", True, "用 vault add 放进加密映像")
    if REIMB.search(nfc(p.name)):
        return Guard("像发票或报销单据", False, "用 reimb collect")
    if any(PHOTOS.search(nfc(q.name)) for q in above(p)):
        return Guard("设备安装照片", False, "用 device scan")
    return None


def company(cfg: Config, p: Path) -> str:
    """p 属于哪家公司：工作范围里的顶层目录名；别处是空的。"""
    s = cfg.of(p)
    return s.rel(p).split("/")[0] if s and s.kind == "work" and p != s.path else ""


def aliases(top: str) -> list[str]:
    """「甲公司｜Jia」→ 甲公司、Jia。"""
    return [x for x in re.split(r"[｜|]", nfc(top)) if len(x) >= 2]


def project(cfg: Config, p: Path) -> Path | None:
    """p 所在的客户项目目录。"""
    s = cfg.of(p)
    parts = s.rel(p).split("/") if s and s.kind == "work" else []
    return s.path / Path(*parts[:3]) if len(parts) > 3 and parts[1].startswith(PROJECTS) else None


def business(cfg: Config, p: Path) -> Guard | None:
    """已签的合同、客户项目里的合同和报价、归档的合同：历史记录，tidy 不主动改名、不移动、不隔离。"""
    name = nfc(p.name)
    if not DEAL.search(name):
        return None
    if SIGNED.search(name):
        return Guard("已签或盖章的合同、报价", False, "要动它先想清楚引用")
    if project(cfg, p):
        return Guard("客户项目里的合同、报价", False, "用 project add 或 project edit")
    if OLD_VERSIONS in p.parts:
        return Guard("历史版本的合同、报价", False)
    return None
