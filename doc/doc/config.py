"""设置和路径。没写的用默认值；改设置走历史，可以撤销。"""
from __future__ import annotations

import os
import re
import tomllib
from datetime import date
from pathlib import Path

from . import DocError

# 键 → (默认值, 说明)；-h 和 Tab 都用它
KEYS = {
    "根目录": ("", "公司文件夹所在的目录（如 ~/Work）"),
    "客户项目目录": ("01_客户项目", "公司下存放项目的文件夹名"),
    "基础资料目录": ("00_基础资料", "根目录下共享资料的文件夹名"),
    "所属公司": ("", "默认使用的公司名"),
    "导出目录": ("", "不属于项目的文件放哪里（默认 ~/Outputs/doc）"),
    "报价系数": ("1.15", "报价 = 进价 × 系数"),
    "最低毛利率": ("10%", "低于它时提醒"),
    "取整": ("分", "单价是否取整：分 或 元"),
    "计税": ("含税", "报价单显示方式：含税、未税 或 并列"),
    "货物税率": ("13%", "设备、材料的默认税率"),
    "安装税率": ("9%", "安装、施工的默认税率"),
    "服务税率": ("6%", "软件、技术服务的默认税率"),
    "报价有效期": ("30 天", "报价单默认有效期"),
    "编号格式": ("{类型}-{年月}-{序号:3}", "自动编号的写法，可用 {公司}、{类型}、{年}、{年月}、{序号:3}"),
    "编号重置": ("年月", "序号何时从 1 开始：年月、年 或 连续"),
    "公司代号": ("", "编号里 {公司} 的写法"),
    "提醒天数": ("30", "到期前几天开始提醒"),
    "文档风格": ("商务简约", "默认风格：商务简约、正式规范 或 技术方案"),
    "AI": ("claude", "ask 和 new 默认打开哪个：claude 或 codex"),
}
# 可以按公司、项目分别设置
SCOPED = ("报价系数", "最低毛利率", "取整", "计税", "货物税率", "安装税率", "服务税率", "报价有效期", "编号格式", "编号重置", "公司代号", "文档风格")
FIXED = {"取整": ("分", "元"), "计税": ("含税", "未税", "并列"), "编号重置": ("年月", "年", "连续"),
         "文档风格": ("商务简约", "正式规范", "技术方案"), "AI": ("claude", "codex")}


def _dir(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default).expanduser()


def home() -> Path:
    """档案库、私有模板和备份。"""
    return _dir("DOC_HOME", ".local/share/doc")


def state_dir() -> Path:
    """操作历史。project 演练时用 XDG_STATE_HOME 把记录隔开。"""
    if got := os.environ.get("DOC_STATE"):
        return Path(got).expanduser()
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").expanduser() / "doc"


def path() -> Path:
    return _dir("DOC_CONFIG", ".config/doc/config.toml")


def today() -> date:
    return date.fromisoformat(os.environ["DOC_TODAY"]) if os.environ.get("DOC_TODAY") else date.today()


class Config:
    def __init__(self, data: dict):
        self.data = data

    def get(self, key: str, company: str = "", project: str = "") -> str:
        for kind, name in (("项目", project), ("公司", company)):
            if name and (v := self.data.get(kind, {}).get(name, {}).get(key)) not in (None, ""):
                return str(v)
        return str(self.data.get(key) or KEYS[key][0])

    @property
    def root(self) -> Path | None:
        """project 调用时用 TIDY_WORK 指定根目录。"""
        got = os.environ.get("DOC_WORK") or os.environ.get("TIDY_WORK") or os.environ.get("PROJECT_ROOT") or self.get("根目录")
        return Path(got).expanduser() if got else None

    def need_root(self) -> Path:
        if not self.root or not self.root.is_dir():
            raise DocError("还没有设置根目录（放各公司文件夹的目录）：doc config set 根目录=~/Work")
        return self.root

    @property
    def base(self) -> Path:
        return self.need_root() / self.get("基础资料目录")

    def outputs(self) -> Path:
        return Path(os.environ.get("TIDY_OUTPUT") or self.get("导出目录") or Path.home() / "Outputs/doc").expanduser()


def load() -> Config:
    f = path()
    if not f.is_file():
        return Config({})
    try:
        return Config(tomllib.loads(f.read_text(encoding="utf-8")))
    except tomllib.TOMLDecodeError as e:
        raise DocError(f"{f} 写错了：{e}") from None


def check(key: str, value: str) -> str:
    from . import money

    if key not in KEYS:
        raise DocError(f"没有设置「{key}」，有：{'、'.join(KEYS)}")
    if not value:
        return ""
    if key in FIXED and value not in FIXED[key]:
        raise DocError(f"{key} 可选：{'、'.join(FIXED[key])}")
    if key == "报价系数" and (money.num(value, key, 4) or 0) <= 0:
        raise DocError("报价系数要大于 0")
    if key.endswith("税率") or key == "最低毛利率":
        money.rate(value, key)
    if key == "提醒天数" and not value.isdigit():
        raise DocError("提醒天数写整数")
    if key == "编号格式" and (not re.search(r"\{序号(:\d)?\}", value) or (left := re.sub(r"\{(公司|类型|年|年月|序号(:\d)?)\}", "", value)) != left.translate(str.maketrans("", "", "{}"))):
        raise DocError("编号格式里要有 {序号} 或 {序号:3}，其他可用 {公司}、{类型}、{年}、{年月}")
    return value


def dumps(data: dict) -> str:
    """写回 TOML：顶层的键，再是 [公司."名"]、[项目."名"]。"""
    def q(v: object) -> str:
        return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'

    out = [f"{q(k)} = {q(v)}" for k, v in data.items() if not isinstance(v, dict)]
    for kind in ("公司", "项目"):
        for name, table in data.get(kind, {}).items():
            if table:
                out += ["", f"[{q(kind)}.{q(name)}]"] + [f"{q(k)} = {q(v)}" for k, v in table.items()]
    return "\n".join(out) + "\n"
