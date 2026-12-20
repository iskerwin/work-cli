"""范围、位置和设置。路径每次现取，不在导入时定死，测试和演练才能整个换到别处。

设置在 ~/.config/tidy-cli/config.toml，记录在 ~/.local/state/tidy-cli：都和 desk 的 ~/.local/state/tidy 分开。"""
from __future__ import annotations

import functools
import os
import tomllib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from . import TidyError, paths

KINDS = {"work": "工作资料", "documents": "个人资料", "inbox": "收件箱", "custom": "自定义"}
SCOPE_KEYS = {"title", "path", "kind", "skip", "shelves", "tag_top"}
TOP_KEYS = {"scope", "places", "naming", "suggest", "jobs", "ollama"}
OLD_VERSIONS = "旧版本"


def key(text: str) -> str:
    """按 APFS 的规则比较名字：不分大小写，不分 Unicode 写法。"""
    return unicodedata.normalize("NFC", text).casefold()


@dataclass(frozen=True)
class Scope:
    name: str
    title: str
    path: Path
    kind: str
    skip: tuple[str, ...] = ()
    shelves: tuple[str, ...] = ()
    tag_top: tuple[str, ...] = ()

    def rel(self, p: Path) -> str:
        return p.relative_to(self.path).as_posix()

    def has(self, p: Path) -> bool:
        return p == self.path or p.is_relative_to(self.path)

    def skips(self, p: Path) -> bool:
        """在不碰的地方里面（含它自己）。"""
        if not self.has(p):
            return False
        rel = key(self.rel(p))
        return any(rel == key(s) or rel.startswith(key(s) + "/") for s in self.skip)

    def shelf(self, d: Path) -> bool:
        return self.has(d) and key(self.rel(d)) in {key(s) for s in self.shelves}


@dataclass(frozen=True)
class Suggest:
    scope: str
    to: str
    words: tuple[str, ...] = ()
    ext: tuple[str, ...] = ()

    def matches(self, name: str) -> bool:
        return any(key(w) in key(name) for w in self.words) or Path(name).suffix.lower() in self.ext


@dataclass(frozen=True)
class Config:
    scopes: dict[str, Scope]
    places: dict[str, Path]
    status: tuple[str, ...]
    suggest: tuple[Suggest, ...]
    owner: str = "desk"  # 定时任务由谁做：desk（默认）| tidy
    ollama: str = ""
    missing: dict[str, Path] = field(default_factory=dict)  # 写了但现在不在的范围

    def of(self, p: Path) -> Scope | None:
        """p 在哪个范围里；套着的取最里面的。"""
        return max((s for s in self.scopes.values() if s.has(p)), key=lambda s: len(s.path.parts), default=None)

    def skipped(self, p: Path) -> bool:
        """在某个范围写明不碰的地方。"""
        return any(s.skips(p) for s in self.scopes.values())

    def inboxes(self) -> list[Scope]:
        return [s for s in self.scopes.values() if s.kind == "inbox"]

    def filed(self) -> list[Scope]:
        return [s for s in self.scopes.values() if s.kind != "inbox"]


def home() -> Path:
    return Path.home()


def config_file() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config")
    return Path(os.environ.get("TIDY_CONFIG") or base / "tidy-cli/config.toml").expanduser()


def state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or home() / ".local/state")
    return Path(os.environ.get("TIDY_STATE") or base / "tidy-cli").expanduser()


def icloud() -> Path:
    return home() / "Library/Mobile Documents/com~apple~CloudDocs"


def resolve(text: str) -> Path:
    if text.startswith("icloud:"):
        return icloud() / text.removeprefix("icloud:")
    if text.startswith("home:"):
        return home() / text.removeprefix("home:")
    p = Path(text).expanduser()
    if not p.is_absolute():
        raise TidyError(f"位置要写完整路径，或以 icloud:、home: 开头：{text}")
    return p


@functools.cache
def _default() -> dict:
    return tomllib.loads(Path(__file__).with_name("default.toml").read_text(encoding="utf-8"))


def _user() -> dict:
    f = config_file()
    try:
        data = tomllib.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise TidyError(f"配置读不出：{f}（{e}）") from None
    if bad := set(data) - TOP_KEYS:
        raise TidyError(f"配置 {f} 里有不认识的设置：{'、'.join(sorted(bad))}；可以写 {'、'.join(sorted(TOP_KEYS))}")
    return data


def _scope(name: str, raw: dict) -> Scope:
    if bad := set(raw) - SCOPE_KEYS:
        raise TidyError(f"范围 {name}：不认识的设置 {'、'.join(sorted(bad))}")
    if raw.get("kind") not in KINDS or not raw.get("path"):
        raise TidyError(f"范围 {name}：要写 path，kind 要是 {'、'.join(KINDS)} 之一")
    p = resolve(raw["path"])
    lists = {}
    for k in ("skip", "shelves", "tag_top"):
        v = raw.get(k, [])
        if not isinstance(v, list) or any(not isinstance(x, str) or x.startswith("/") or ".." in Path(x).parts for x in v):
            raise TidyError(f"范围 {name}：{k} 要是相对路径的列表")
        lists[k] = tuple(x.strip("/") for x in v)
    return Scope(name, raw.get("title") or name, p, raw["kind"], **lists)


def load() -> Config:
    base, mine = _default(), _user()
    raw = {n: dict(s) for n, s in base["scope"].items()}
    for n, s in mine.get("scope", {}).items():
        raw[n] = raw.get(n, {"kind": "custom"}) | s
    if work := os.environ.get("TIDY_WORK"):  # project 用它指定 Work 在哪
        raw["work"]["path"] = str(Path(work).expanduser().absolute())
    scopes, missing = {}, {}
    for n, s in raw.items():
        got = _scope(n, s)
        real = paths.real_dir(got.path)
        if real is None:
            missing[n] = got.path
            continue
        if why := paths.too_wide(real, home()):
            raise TidyError(f"范围 {n} 不能是 {got.path}：{why}")
        scopes[n] = Scope(**{**got.__dict__, "path": real})
    places = {k: resolve(v) for k, v in (base["places"] | mine.get("places", {})).items()}
    suggest = tuple(Suggest(s["scope"], s["to"], tuple(s.get("words", ())), tuple(e.lower() for e in s.get("ext", ())))
                    for s in [*mine.get("suggest", []), *base["suggest"]])
    owner = mine.get("jobs", {}).get("owner", "desk")
    if owner not in ("desk", "tidy"):
        raise TidyError("配置 jobs.owner 要是 desk 或 tidy")
    return Config(scopes, {k: paths.real_dir(p) or p for k, p in places.items()},
                  tuple((base["naming"] | mine.get("naming", {}))["status"]), suggest, owner,
                  str(mine.get("ollama", {}).get("model", "")), missing)


def load_scope(name: str) -> Scope | None:
    """范围的约定，不管它现在在不在。"""
    raw = _default()["scope"].get(name)
    return _scope(name, raw | _user().get("scope", {}).get(name, {})) if raw else None


def load_title(name: str) -> str:
    return (_default()["scope"].get(name, {}) | _user().get("scope", {}).get(name, {})).get("title", name)


def pick(cfg: Config, wanted: list[str] | None, default: tuple[str, ...]) -> list[Scope]:
    """--scope 给的范围：名字、all，或一个完整路径；不给就用默认的。同一个位置只算一次。"""
    out: list[Scope] = []
    for w in wanted or default:
        if w == "all":
            out += cfg.scopes.values()
        elif w in cfg.scopes:
            out.append(cfg.scopes[w])
        elif w in cfg.missing:
            if wanted:
                raise TidyError(f"范围 {w} 不在：{cfg.missing[w]}")
        elif "/" in w:
            out.append(adhoc(cfg, Path(w).expanduser()))
        else:
            raise TidyError(f"没有范围「{w}」；可以写 {'、'.join([*cfg.scopes, *cfg.missing])}、all，或完整路径")
    return list({s.path: s for s in out}.values())


def adhoc(cfg: Config, p: Path, kind: str = "custom") -> Scope:
    """临时指定的目录；落在已有范围里时沿用那个范围的规矩。"""
    real = paths.real_dir(p.absolute())
    if real is None:
        raise TidyError(f"没有这个目录：{p}")
    if why := paths.too_wide(real, home()):
        raise TidyError(f"范围不能是 {p}：{why}")
    if inside := cfg.of(real):
        if inside.path == real:
            return inside
        below = lambda rels: tuple(r[len(inside.rel(real)) + 1:] for r in rels if key(r).startswith(key(inside.rel(real)) + "/"))  # noqa: E731
        return Scope(real.name, real.name, real, inside.kind if inside.kind == "inbox" else "custom",
                     below(inside.skip), below(inside.shelves), ())
    return Scope(real.name, real.name, real, kind)


def allow(cfg: Config, scopes: list[Scope]) -> Config:
    """把临时指定的目录也算进允许的范围（归位的目标必须在范围里）。"""
    more = {str(s.path): s for s in scopes if s.path not in {x.path for x in cfg.scopes.values()} and cfg.of(s.path) is None}
    return Config(**{**cfg.__dict__, "scopes": cfg.scopes | more})
