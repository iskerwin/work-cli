"""笔记和资料卡：都是带 YAML 头的 Markdown，能直接在 Obsidian 里改。

资料卡给不能写标签的原件（PDF、Excel 等）记标签、关联、级别和版本，用 原件 和 指纹 找到它。
标签、关联、级别、版本都以这里为准，索引只是它们的副本。"""
from __future__ import annotations

import io
import re
import secrets
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ruamel.yaml import YAML, YAMLError

from . import KbError

INBOX, CARDS, HIDDEN = "待整理", "资料卡", ".kb"
HEAD = re.compile(r"\A---[ \t]*\r?\n(.*?)(?:\r?\n)?---[ \t]*(?:\r?\n|\Z)", re.S)

TYPES = {"产品": "品牌型号、参数、配套和替代", "故障案例": "现象、原因和处理", "安装指南": "安装条件、步骤和检查", "调试指南": "参数、调试步骤和验证",
         "网络配置": "地址规划和设备配置", "施工经验": "做法、要点和教训", "常用操作": "日常操作步骤", "自由笔记": "不限格式"}
DOCS = {"合同": "合同和协议", "报价": "报价单和清单报价", "方案": "方案书和施工方案", "图纸": "CAD 图和拓扑图", "验收": "验收单和记录", "清单": "设备、材料和移交清单",
        "手册": "说明书、手册和规格书", "照片": "图片和扫描件", "视频": "视频和录音", "表格": "其他表格", "资料": "其他文件"}
KINDS = TYPES | DOCS
STATUS = {"待整理": "刚收录，还没分类", "在用": "内容有效", "停产": "产品已停产", "过期": "内容已过时，仅供参考"}
LEVEL = {"公开": "可以给外部看", "内部": "仅内部使用", "机密": "仅在指定 --level 机密 时显示"}
RELATION = {"配套": "一起使用的产品", "兼容": "可以互通的产品", "替代": "本条可以替代它", "停产替代": "本条停产后由它接替", "升级": "本条是它的升级型号",
            "案例": "相关的故障、安装案例", "附件": "照片、配置、视频等资料", "参考": "其他相关内容"}
MIRROR = {"配套": "配套", "兼容": "兼容", "替代": "可由它替代", "停产替代": "接替停产的", "升级": "升级型号", "案例": "案例来自", "附件": "附件属于", "参考": "被引用"}
FIELD = {"标题": "显示的名称", "类型": "内容类型", "级别": "能看到的范围", "标签": "多个用逗号分隔", "项目": "历史项目，多个用逗号分隔", "业务": "业务类别（如 智慧消防）",
         "品牌": "产品品牌", "型号": "产品型号", "日期": "内容日期（如 2026-12-01）", "状态": "整理或在用状态", "摘要": "一两句话说明", "设备": "设备编号，多个用逗号分隔",
         "凭据": "vault 里的位置（vault:位置/名称）"}
LISTS = ("标签", "项目", "设备")
VALUES = {"类型": KINDS, "级别": LEVEL, "状态": STATUS}
_KEY = {"标签": "tags"}  # Obsidian 认 tags

SECTIONS = {
    "产品": ["概述", "规格参数", "接线与安装", "配置要点", "常见问题"],
    "故障案例": ["现象", "原因", "处理", "验证", "预防"],
    "安装指南": ["适用范围", "准备", "步骤", "检查", "注意事项"],
    "调试指南": ["适用范围", "准备", "步骤", "参数", "验证", "常见问题"],
    "网络配置": ["拓扑", "地址规划", "设备配置", "验证", "备份位置"],
    "施工经验": ["场景", "做法", "要点", "教训"],
    "常用操作": ["用途", "步骤", "注意事项"],
    "自由笔记": [],
}


def yaml() -> YAML:
    y = YAML()
    y.allow_unicode, y.width = True, 4096
    y.preserve_quotes = True
    return y


def new_id() -> str:
    return f"kb-{secrets.token_hex(5)}"


def words(value) -> list[str]:
    """标签、项目这类多值字段：列表或用逗号分隔的文字。"""
    if value in (None, ""):
        return []
    found = value if isinstance(value, list) else re.split(r"[,，、]", str(value))
    return list(dict.fromkeys(str(x).strip().lstrip("#") for x in found if str(x or "").strip()))


@dataclass
class Note:
    meta: dict
    body: str
    path: Path | None = None
    raw: str = ""
    bad: bool = False  # YAML 头读不出：正文照常，级别按机密

    @property
    def id(self) -> str:
        v = str(self.meta.get("标识") or "")
        return v if re.fullmatch(r"kb-[0-9a-f]{6,}", v) else ""

    def get(self, key: str) -> str:
        v = self.meta.get(_KEY.get(key, key))
        return "" if v is None or isinstance(v, (dict, list)) else str(v).strip()

    def many(self, key: str) -> list[str]:
        found = words(self.meta.get(_KEY.get(key, key)))
        return list(dict.fromkeys([*found, *words(self.meta.get("标签"))])) if key == "标签" else found

    @property
    def title(self) -> str:
        if t := self.get("标题"):
            return t
        m = re.search(r"^#\s+(.+?)\s*#*\s*$", self.body, re.M)
        return m[1] if m else self.path.stem if self.path else ""

    @property
    def relations(self) -> list[dict]:
        out = []
        for r in self.meta.get("关联") or [] if isinstance(self.meta.get("关联"), list) else []:
            if isinstance(r, dict) and r.get("目标"):
                out.append({"类型": str(r.get("类型") or "参考"), "目标": str(r["目标"]), "版本": r.get("版本")})
        return out

    @property
    def version(self) -> int:
        v = self.meta.get("版本")
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0

    def put(self, key: str, value) -> None:
        key = _KEY.get(key, key)
        if value in ("", None, []):
            self.meta.pop(key, None)
        else:
            self.meta[key] = value
        if key == "tags":
            self.meta.pop("标签", None)

    def text(self) -> str:
        if not self.meta:
            return self.body
        out = io.StringIO()
        yaml().dump(self.meta, out)
        return f"---\n{out.getvalue()}---\n{self.body}"


def parse(raw: str, path: Path | None = None) -> Note:
    m = HEAD.match(raw.removeprefix("\ufeff"))
    if not m:
        return Note({}, raw, path, raw)
    body = raw.removeprefix("\ufeff")[m.end():]
    try:
        meta = yaml().load(m[1])
    except YAMLError:
        return Note({}, body, path, raw, True)
    if meta is None:
        meta = {}
    return Note(meta, body, path, raw) if isinstance(meta, dict) else Note({}, body, path, raw, True)


def load(path: Path) -> Note:
    try:
        return parse(path.read_text(encoding="utf-8"), path)
    except UnicodeDecodeError:
        raise KbError(f"不是 UTF-8 文字，读不了：{path}") from None


def check_value(key: str, value: str) -> object:
    """字段的值写进 YAML 前先核对。"""
    if key not in FIELD:
        raise KbError(f"没有字段「{key}」；可选：{'、'.join(FIELD)}（规格参数写成 参数.名称=值）")
    if "\n" in value:
        raise KbError(f"{key} 只能写一行")
    if not value:
        return None
    if key in VALUES and value not in VALUES[key]:
        raise KbError(f"{key} 没有「{value}」；可选：{'、'.join(VALUES[key])}")
    if key == "日期":
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise KbError("日期要写成 2026-12-01") from None
    if key == "凭据":
        from . import guard

        return guard.vault_ref(value)
    return words(value) if key in LISTS else value


def change(note: Note, pairs: list[tuple[str, str]]) -> None:
    for key, value in pairs:
        if key.startswith("参数."):
            table = note.meta.get("参数") if isinstance(note.meta.get("参数"), dict) else {}
            if value:
                table[key[3:]] = value
            else:
                table.pop(key[3:], None)
            note.put("参数", table or None)
        else:
            note.put(key, check_value(key, value))


def file_name(title: str) -> str:
    """标题 → 文件名：去掉系统和 Obsidian 链接不认的字符。"""
    out = re.sub(r"[\\/:*?\"<>|#^\[\]\x00-\x1f]+", " ", title)
    out = re.sub(r"\s+", " ", out).strip(" .")
    while len(out.encode()) > 180:
        out = out[:-1]
    if not out:
        raise KbError("标题里没有能做文件名的字")
    return out


def template(kind: str, title: str) -> str:
    parts = [f"# {title}", ""]
    for s in SECTIONS.get(kind, []):
        parts += [f"## {s}", "", ""]
    return "\n".join(parts).rstrip() + "\n"
