"""名称和路径边界：项目文件夹叫 城市_项目名；凡是由输入拼出来的路径都在这里检查。"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from . import ProjectError

BAD = re.compile(r'[/\\:\x00-\x1f*?"<>|]')
DATED = re.compile(r"^(20\d\d)_([^_]+)_(.+)$")  # 旧写法 年份_客户简称_项目名


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def part(value: object, what: str) -> str:
    """可以当一层文件名用的文字。"""
    text = nfc(str(value if value is not None else "").strip())
    if not text:
        raise ProjectError(f"{what}不能为空")
    if BAD.search(text) or text.startswith(".") or text.endswith(".") or len(text.encode()) > 180:
        raise ProjectError(f"{what}「{text}」不能当文件名：不带 / \\ : * ? \" < > |，不以点开头或结尾，也不能太长")
    return text


def folder(city: object, name: object) -> str:
    city, name = part(city, "城市"), part(name, "项目名称")
    if "_" in city:
        raise ProjectError(f"城市「{city}」不能带下划线")
    return part(f"{city}_{name}", "文件夹名")


def split(folder_name: str) -> tuple[str, str]:
    """文件夹名 → (城市, 项目名称)；认不出城市时城市为空。"""
    folder_name = nfc(folder_name)
    if m := DATED.match(folder_name):
        return "", m.group(3)
    city, sep, name = folder_name.partition("_")
    if sep and city and name and not city[0].isdigit():
        return city, name
    return "", folder_name


def inside(path: Path, base: Path) -> Path:
    """path 解析符号链接后必须在 base 里面。"""
    real, top = path.resolve(), base.resolve()
    if real != top and top not in real.parents:
        raise ProjectError(f"路径超出范围：{path} 不在 {base} 里")
    return path
