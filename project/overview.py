"""项目概览.md：YAML 是权威数据，正文里标记之间的小节由程序写，其余文字一律原样保留。"""
from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.comments import CommentedMap

from . import ProjectError

NAME = "项目概览.md"
KIND = "project"  # front matter 的 类型，表示这份概览由本工具管理
LEGACY_MARK = "> 自动生成，不要手改"  # desk 的 kb refresh 每天重写带这句话的概览
SECTIONS = ("资料清单", "设备", "进度")
BLOCK = re.compile(r"<!-- project:(\S+) ([0-9a-f]{12}) -->\n(.*?)<!-- /project:\1 -->\n?", re.S)
FRONT = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", re.S | re.M)


def _yaml() -> YAML:
    y = YAML()
    y.allow_unicode = True
    y.width = 4096
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


@dataclass
class Overview:
    meta: CommentedMap
    body: str

    @property
    def managed(self) -> bool:
        return self.meta.get("类型") == KIND

    def render(self, sections: dict[str, str] | None = None) -> str:
        """整份文件的文字；sections 是要更新的程序小节。"""
        body = self.body
        for name, text in (sections or {}).items():
            body = _put(body, name, text.rstrip("\n") + "\n")
        out = io.StringIO()
        _yaml().dump(self.meta, out)
        return f"---\n{out.getvalue()}---\n{body}"


def _put(body: str, name: str, text: str) -> str:
    block = f"<!-- project:{name} {_digest(text)} -->\n{text}<!-- /project:{name} -->\n"
    found = next((m for m in BLOCK.finditer(body) if m.group(1) == name), None)
    if not found:
        heading = re.search(rf"^## {re.escape(name)}[ \t]*\n+", body, re.M)
        if heading:
            return f"{body[:heading.end()]}{block}\n{body[heading.end():]}"
        return f"{body.rstrip()}\n\n## {name}\n\n{block}".lstrip("\n") if body.strip() else f"\n## {name}\n\n{block}"
    kept = ""
    if _digest(found.group(3)) != found.group(2):  # 有人改过程序写的小节：改过的内容留在小节后面，不丢
        kept = f"\n> [!note] 手工修改保留（{name}）\n" + "".join(f"> {line}\n" for line in found.group(3).splitlines())
    return body[:found.start()] + block + kept + body[found.end():]


def parse(text: str, where: object = NAME) -> Overview:
    text = text.removeprefix("﻿").replace("\r\n", "\n")
    m = FRONT.match(text)
    if not m:
        return Overview(CommentedMap(), text)
    try:
        meta = _yaml().load(m.group(1))
    except YAMLError as e:
        raise ProjectError(f"{where} 的 YAML 有错，先改好再操作：\n{e}") from e
    if meta is None:
        meta = CommentedMap()
    if not isinstance(meta, CommentedMap):
        raise ProjectError(f"{where} 的 YAML 最外层要是「键: 值」")
    return Overview(meta, text[m.end():])


def load(project: Path) -> tuple[Overview, str]:
    """概览和读取时文件的哈希。"""
    path = project / NAME
    raw = path.read_bytes()
    try:
        return parse(raw.decode("utf-8"), path), hashlib.sha256(raw).hexdigest()
    except UnicodeDecodeError as e:
        raise ProjectError(f"{path} 不是 UTF-8 文字") from e


def day(value: object, what: str = "日期") -> date | None:
    """YAML 日期、Excel 日期或 2026-11-06 / 2026/11/6 / 20261106 → date；空值 → None。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    m = re.fullmatch(r"(\d{4})[-/.年]?(\d{1,2})[-/.月]?(\d{1,2})日?", str(value).strip())
    if m:
        try:
            return date(*map(int, m.groups()))
        except ValueError:
            pass
    raise ProjectError(f"{what}「{value}」不是日期，写成 2026-01-31")
