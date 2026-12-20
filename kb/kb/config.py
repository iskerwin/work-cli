"""配置和范围：每个库是一个目录，属于一家公司或者共享；来源是只读扫描的目录。一个目录只能属于一个库。

所有读取都从 Scope 取库：范围外的库不打开，所以搜索、浏览、关联、历史和导出都看不到它们。"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ruamel.yaml import YAML, YAMLError

from . import KbError

LEVELS = ("公开", "内部", "机密")
TOOLS = ("stock", "device", "project", "doc")
DEFAULT = {"库": {}, "默认公司": [], "编辑器": "", "导出目录": "", "脱敏词": [], "外部命令": {t: t for t in TOOLS}, "项目库": {}}


def user_file() -> Path:
    return Path(os.environ.get("KB_CONFIG") or Path.home() / ".config/kb/config.yaml").expanduser()


def state_path() -> Path:
    """状态目录在哪，不建出来。"""
    return Path(os.environ.get("KB_STATE") or Path.home() / ".local/state/kb").expanduser()


def state_dir() -> Path:
    """索引和操作历史。只有本人能读。"""
    at = state_path()
    at.mkdir(parents=True, exist_ok=True, mode=0o700)
    if at.stat().st_mode & 0o077:
        at.chmod(0o700)
    return at


def stricter(*levels: str | None) -> str:
    """几个级别里最严的；不认识的写法按机密算。"""
    return max((x if x in LEVELS else "机密" for x in levels if x), key=LEVELS.index, default="机密")


@dataclass(frozen=True)
class Source:
    path: Path
    level: str = "内部"
    skip: tuple[str, ...] = ()


@dataclass(frozen=True)
class Library:
    name: str
    path: Path
    company: str = ""  # 空 = 共享
    level: str = "内部"
    sources: tuple[Source, ...] = ()
    folder: Path | None = None  # 公司资料所在的文件夹，核对外部工具返回的项目用

    @property
    def key(self) -> str:
        return hashlib.sha256(self.name.encode()).hexdigest()[:12]

    @property
    def roots(self) -> tuple[Source, ...]:
        return (Source(self.path, self.level), *self.sources)

    def owns(self, path: Path) -> Source | None:
        return next((s for s in self.roots if s.path == path or s.path in path.parents), None)


@dataclass(frozen=True)
class Scope:
    """这次能看到什么：哪些库，最高到什么级别。"""

    libraries: tuple[Library, ...]
    companies: tuple[str, ...] = ()
    level: str = "内部"

    def sees(self, level: str) -> bool:
        return LEVELS.index(stricter(level)) <= LEVELS.index(self.level)

    def library(self, name: str) -> Library:
        found = next((x for x in self.libraries if x.name == name), None)
        if found is None:
            raise KbError(f"当前范围里没有库「{name}」；可用：{'、'.join(x.name for x in self.libraries) or '无'}。公司的库要加 --company <公司>")
        return found

    def target(self, name: str = "") -> Library:
        """写到哪个库：指定的；没指定时是当前公司的，只有共享库时是共享库。"""
        if name:
            return self.library(name)
        mine = [x for x in self.libraries if x.company] or list(self.libraries)
        if len(mine) == 1:
            return mine[0]
        if not mine:
            raise KbError("还没有库：kb config library <名称> --dir <目录> [--owner <公司>]")
        raise KbError(f"有多个库可写，用 --library 指定：{'、'.join(x.name for x in mine)}")


@dataclass
class Config:
    data: dict
    libraries: list[Library] = field(default_factory=list)

    def __getitem__(self, key: str):
        return self.data[key]

    @property
    def companies(self) -> list[str]:
        return list(dict.fromkeys(x.company for x in self.libraries if x.company))

    def scope(self, companies: list[str] | None = None, level: str = "内部") -> Scope:
        want = list(companies) if companies else list(self["默认公司"])
        if unknown := [c for c in want if c not in self.companies]:
            raise KbError(f"没有登记公司「{'、'.join(unknown)}」；先建库：kb config library <名称> --dir <目录> --owner <公司>")
        return Scope(tuple(x for x in self.libraries if not x.company or x.company in want), tuple(dict.fromkeys(want)), level)

    def shared(self) -> Scope:
        return Scope(tuple(x for x in self.libraries if not x.company), (), "公开")


def folder(text: str, what: str, create: bool = False) -> Path:
    """用户给的目录：写完整路径，存在（create 时可以还没有），不能太大或是系统目录。"""
    path = Path(text).expanduser()
    _no_secret(path, what)
    if not path.is_absolute():
        raise KbError(f"{what} 要写完整路径：{text}")
    if not path.is_dir() and not create:
        raise KbError(f"{what} 不存在：{path}")
    if path.exists() and not path.is_dir():
        raise KbError(f"{what} 不是目录：{path}")
    real = path.resolve()
    _no_secret(real, what)
    allowed(real, what)
    return real


def allowed(real: Path, what: str) -> None:
    """不能是主目录、系统目录或它们的上级，避免误扫。"""
    home = Path.home().resolve()
    if real == home or real in home.parents or len(real.parts) < 3:
        raise KbError(f"{what} 太大，会扫到无关文件：{real}；请指定具体的资料目录")
    deny = [*(home / x for x in ("Library", ".ssh", ".gnupg", ".config", ".local", ".aws")), *map(Path, ("/System", "/Library", "/etc", "/private/etc", "/usr", "/bin", "/sbin"))]
    cloud = home / "Library/Mobile Documents"
    if any(real == d or d in real.parents for d in deny) and cloud not in real.parents:
        raise KbError(f"{what} 在系统或程序目录里，不能用：{real}")


def _no_secret(path: Path, what: str) -> None:
    from . import guard

    if guard.path_secret(path):
        raise KbError(f"{what} 的路径疑似含凭据，不能用；先给文件夹改名")


def _words(value, what: str) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        return [x for x in re.split(r"[,，、\s]+", value) if x]
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return list(value)
    raise KbError(f"配置有误：{what} 要是文字列表")


def build(raw: dict) -> Config:
    """校验配置。目录互相包含且属于不同的库时拒绝：否则公司资料会从另一个库漏出去。"""
    if unknown := [k for k in raw if k not in DEFAULT]:
        raise KbError(f"配置有误：不认识 {'、'.join(map(str, unknown))}")
    data = DEFAULT | {k: v for k, v in raw.items() if v is not None}
    data["外部命令"] = DEFAULT["外部命令"] | dict(data["外部命令"])
    if bad := [t for t in data["外部命令"] if t not in TOOLS]:
        raise KbError(f"配置有误：外部命令只能是 {'、'.join(TOOLS)}，不认识 {'、'.join(bad)}")
    data["默认公司"], data["脱敏词"] = _words(data["默认公司"], "默认公司"), _words(data["脱敏词"], "脱敏词")
    libraries = []
    for name, v in data["库"].items():
        if not isinstance(v, dict) or not v.get("目录"):
            raise KbError(f"配置有误：库「{name}」没有写 目录")
        if not re.fullmatch(r"[^/\\\x00-\x1f.][^/\\\x00-\x1f]*", str(name)):
            raise KbError("配置有误：库名不能带斜杠，也不能以点开头")
        sources = []
        for s in v.get("来源") or []:
            if not isinstance(s, dict) or not s.get("目录"):
                raise KbError(f"配置有误：库「{name}」有一个来源没有写 目录")
            sources.append(Source(Path(s["目录"]).expanduser().resolve(), _level(s.get("级别"), f"库「{name}」的来源"), tuple(_words(s.get("排除"), "排除"))))
        libraries.append(Library(str(name), Path(v["目录"]).expanduser().resolve(), str(v.get("公司") or ""), _level(v.get("级别"), f"库「{name}」"),
                                 tuple(sources), Path(v["公司目录"]).expanduser().resolve() if v.get("公司目录") else None))
    if len({x.name.casefold() for x in libraries}) != len(libraries):
        raise KbError("配置有误：库名只差大小写")
    for x in libraries:
        for at in (*(s.path for s in x.roots), *([x.folder] if x.folder else [])):
            _no_secret(at, f"库「{x.name}」的目录")
            allowed(at, f"库「{x.name}」的目录")
    places = [(s.path, x) for x in libraries for s in x.roots]
    for i, (a, x) in enumerate(places):
        for b, y in places[i + 1:]:
            if x is not y and (a == b or a in b.parents or b in a.parents):
                raise KbError(f"库「{x.name}」和「{y.name}」的目录互相包含，范围会混在一起：{a}、{b}")
            if x is y and (a == b or a in b.parents or b in a.parents):
                raise KbError(f"库「{x.name}」里有目录互相包含，会重复收录：{a}、{b}")
    cfg = Config(data, libraries)
    if unknown := [c for c in data["默认公司"] if c not in cfg.companies]:
        raise KbError(f"配置有误：默认公司「{'、'.join(unknown)}」没有对应的库")
    return cfg


def _level(value, what: str) -> str:
    if value in (None, ""):
        return "内部"
    if value not in LEVELS:
        raise KbError(f"配置有误：{what}的 级别 只能是 {'、'.join(LEVELS)}")
    return value


def parse(text: str) -> dict:
    try:
        data = YAML(typ="safe").load(text)
    except YAMLError:
        raise KbError(f"配置读不出，YAML 格式不对：{user_file()}") from None
    if data is not None and not isinstance(data, dict):
        raise KbError(f"配置最外层要是「键: 值」：{user_file()}")
    return data or {}


def load() -> Config:
    path = user_file()
    return build(parse(path.read_text(encoding="utf-8")) if path.is_file() else {})
