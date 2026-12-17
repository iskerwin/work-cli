"""配置：包内 default.yaml，加上用户配置（同名键覆盖，映射逐层合并，列表整体替换）。"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from ruamel.yaml import YAML, YAMLError

from . import ProjectError

PHASES = ("前期", "实施准备", "实施", "验收", "竣工")
NEEDS = ("必备", "按需", "可选")
DEFAULT = Path(__file__).with_name("default.yaml")


def user_file() -> Path:
    return Path(os.environ.get("PROJECT_CONFIG") or Path.home() / ".config/project/config.yaml").expanduser()


def state_dir() -> Path:
    return Path(os.environ.get("PROJECT_STATE") or Path.home() / ".local/state/project").expanduser()


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _read(path: Path) -> dict:
    try:
        data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    except (YAMLError, UnicodeDecodeError) as e:
        raise ProjectError(f"配置读不出：{path}\n{e}") from e
    if data is not None and not isinstance(data, dict):
        raise ProjectError(f"配置最外层要是「键: 值」：{path}")
    return data or {}


@dataclass(frozen=True)
class Config:
    data: dict
    root: Path | None
    main: bool = True  # root 就是配置里写的根目录；用 --root 或环境变量换到别处时为假

    def __getitem__(self, key: str):
        return self.data[key]

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.data, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]

    def need_root(self) -> Path:
        if self.root is None:
            raise ProjectError("还没有设置根目录（放各公司文件夹的地方）：project config --set 根目录=<路径>，或加 --root <路径>")
        if not self.root.is_dir():
            raise ProjectError(f"根目录不存在：{self.root}")
        return self.root

    def linked(self) -> list[Path]:
        """改名时一起更新链接的目录。换了根目录（演练）时只认根目录里面的，碰不到真实的 Obsidian 库。"""
        dirs = [Path(d).expanduser().resolve() for d in self["关联目录"]]
        return [d for d in dirs if d.is_dir() and (self.main or self.root in (d, *d.parents))]

    @property
    def categories(self) -> list[str]:
        return list(self["模板"])

    def systems(self, category: str) -> list[str]:
        return list((self["模板"].get(category) or {}).get("子系统") or {})

    def version(self, category: str) -> int:
        return (self["模板"].get(category) or {}).get("版本", 0)

    def template(self, category: str, systems: list[str] = ()) -> list[dict]:
        """某类项目的资料要求：通用项加所选子系统的项，同名只留一份。"""
        t = self["模板"].get(category)
        if t is None:
            raise ProjectError(f"没有「{category}」模板；可选：{'、'.join(self.categories)}")
        subs = t.get("子系统") or {}
        if unknown := [s for s in systems if s not in subs]:
            raise ProjectError(f"「{category}」没有这些子系统：{'、'.join(unknown)}；可选：{'、'.join(subs) or '无'}")
        items = list(t.get("通用") or [])
        for s in systems:
            items += [{**i, "子系统": s} for i in subs[s] or []]
        seen, out = set(), []
        for i in items:
            if i["名称"] not in seen:
                seen.add(i["名称"])
                out.append(dict(i))
        return out


def _validate(data: dict) -> None:
    def bad(msg: str):
        raise ProjectError(f"配置有误：{msg}")

    for key in ("临近天数", "偏差天数", "未跟进天数"):
        if not isinstance(data.get(key), int) or isinstance(data[key], bool) or data[key] < 0:
            bad(f"{key} 要是非负整数")
    for key in ("客户项目目录", "历史目录", *(f"分类目录.{k}" for k in data["分类目录"])):
        value = data["分类目录"][key[5:]] if key.startswith("分类目录.") else data[key]
        if not isinstance(value, str) or not value or value.startswith(".") or "/" in value or "\\" in value:
            bad(f"{key} 要是一层文件夹名，不能带路径")
    for name, t in data["模板"].items():
        if not isinstance(t, dict) or not isinstance(t.get("版本"), int):
            bad(f"模板「{name}」要有整数 版本")
        groups = {"通用": t.get("通用") or [], **(t.get("子系统") or {})}
        for group, items in groups.items():
            for i in items or []:
                if not isinstance(i, dict) or not i.get("名称"):
                    bad(f"模板「{name}」{group} 有一项没有 名称")
                if i.get("阶段") not in PHASES:
                    bad(f"模板「{name}」{i['名称']} 的 阶段 只能是 {'、'.join(PHASES)}")
                if i.get("要求") not in NEEDS:
                    bad(f"模板「{name}」{i['名称']} 的 要求 只能是 {'、'.join(NEEDS)}")
                if i.get("分类") and i["分类"] not in data["分类目录"]:
                    bad(f"模板「{name}」{i['名称']} 的 分类 不在 分类目录 里")


def parse(text: str) -> dict:
    """用户配置的文字 → 合并、校验后的配置（写入前先过一遍）。"""
    data = YAML(typ="safe").load(text) or {}
    merged = _merge(_read(DEFAULT), data)
    _validate(merged)
    return merged


def load(root: str | Path | None = None) -> Config:
    path = user_file()
    data = _merge(_read(DEFAULT), _read(path) if path.is_file() else {})
    _validate(data)
    where = root or os.environ.get("PROJECT_ROOT") or data["根目录"]
    home = Path(data["根目录"]).expanduser().resolve() if data["根目录"] else None
    here = Path(where).expanduser().resolve() if where else None
    return Config(data, here, here == home)
