"""文件位置。都能用环境变量改到别处（测试、演练），不会碰到真实资料。

DEVICE_CONFIG  规则和设置（默认 ~/.config/device/config.json）
DEVICE_STATE   操作历史、索引和锁（默认 ~/.local/state/device）
DEVICE_ROOT    放各公司文件夹的根目录（默认取设置里的 根目录）
DEVICE_OUTPUT  生成的汇总、点位表等（默认 ~/Outputs/device）
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

CLIENTS = "01_客户项目"
SKIP_PARTS = ("旧版本", "历史版本", "备份", "演练", ".Trash")  # 不当作有效文件的位置


def config_file() -> Path:
    return Path(os.environ.get("DEVICE_CONFIG") or Path.home() / ".config/device/config.json").expanduser()


def state_dir() -> Path:
    return Path(os.environ.get("DEVICE_STATE") or Path.home() / ".local/state/device").expanduser()


def output_base() -> Path:
    return Path(os.environ.get("DEVICE_OUTPUT") or Path.home() / "Outputs/device").expanduser()


def output_dir(task: str) -> Path:
    """<输出目录>/<YYYY-MM-DD-任务>/（不存在时由调用方在计划里新建）。"""
    return output_base() / f"{date.today():%Y-%m-%d}-{task}"


def skipped(path: Path) -> bool:
    """旧版本、历史版本、备份、演练副本，以及 Excel 的临时文件和隐藏文件。"""
    return any(any(word in part for word in SKIP_PARTS) for part in path.parts) or path.name.startswith(("~$", "."))


def project_of(path: Path) -> Path | None:
    """路径所在的客户项目文件夹（<公司>/01_客户项目/<项目>）。"""
    path = path.expanduser().resolve()
    return next((p for p in (path, *path.parents) if p.parent.name == CLIENTS), None)


def company_of(project: Path) -> Path | None:
    return project.parent.parent if project.parent.name == CLIENTS else None
