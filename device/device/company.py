"""公司和项目的位置：<根目录>/<公司>/01_客户项目/<项目>/，公司台账在 01_客户项目/ 下（文件名带「台账」，取最新版本）。

只按目录约定和台账的项目表认项目，不依赖 project 工具；项目概览.md 只读，用于接管时对比。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import DeviceError, paths, xl

VERSION = re.compile(r'_v(\d+)\.(\d+)$')


def companies(root: Path) -> list[Path]:
    if not root or not root.is_dir():
        raise DeviceError('还没有设置根目录（放各公司文件夹的地方）：device config --set 根目录=<路径>，或加 --root <路径>')
    return sorted(p for p in root.iterdir() if (p / paths.CLIENTS).is_dir())


def projects(company: Path) -> list[Path]:
    base = company / paths.CLIENTS
    return sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(('.', '_')) and not paths.skipped(Path(p.name)))


def all_projects(root: Path) -> list[Path]:
    return [p for c in companies(root) for p in projects(c)]


def _version(path: Path) -> tuple[int, int]:
    m = VERSION.search(path.stem)
    return (int(m[1]), int(m[2])) if m else (1, 0)


def ledgers(company: Path) -> list[Path]:
    base = company / paths.CLIENTS
    return sorted((p for p in base.glob('*台账*.xlsx') if not paths.skipped(Path(p.name))), key=_version, reverse=True)


def ledger_of(company: Path) -> Path | None:
    """公司正在用的台账：版本号最大的那份。"""
    found = ledgers(company)
    return found[0] if found else None


def next_version(ledger: Path) -> Path:
    m = VERSION.search(ledger.stem)
    stem = VERSION.sub(f'_v{m.group(1)}.{int(m.group(2)) + 1}', ledger.stem) if m else ledger.stem + '_v1.1'
    return ledger.with_name(stem + '.xlsx')


@dataclass
class Register:
    """台账的项目表：项目文件夹 → 一行（项目名称、项目编号……）。"""
    rows: dict = field(default_factory=dict)

    def row(self, folder: Path) -> dict | None:
        return self.rows.get(folder.name)


def register(ledger: Path | None) -> Register:
    if ledger is None:
        return Register()
    book = xl.read_book(ledger, data_only=True)
    if xl.PROJECT_SHEET not in book.sheetnames or xl.PROJECT_TABLE not in book[xl.PROJECT_SHEET].tables:
        return Register()
    sheet = book[xl.PROJECT_SHEET]
    table = sheet.tables[xl.PROJECT_TABLE]
    from openpyxl.utils import range_boundaries

    left, top, right, bottom = range_boundaries(table.ref)
    head = {sheet.cell(top, c).value: c for c in range(left, right + 1)}
    out = {}
    for r in range(top + 1, bottom + 1):
        values = {k: xl.clean(sheet.cell(r, c).value) for k, c in head.items() if k}
        if folder := values.get(xl.PROJECT_FOLDER):
            out[str(folder)] = values
    return Register(out)


def title(project: Path) -> str:
    """项目自己的名字：去掉文件夹名里的城市（城市_项目名），或一度写的年份和客户简称。"""
    name = project.name
    parts = name.split('_')
    if len(parts) >= 3 and parts[0].isdigit():
        return '_'.join(parts[2:])
    return parts[-1] if len(parts) >= 2 else name


def overview_devices(project: Path) -> list[dict] | None:
    """项目概览.md 前言里的「设备清单」（project 工具登记的），只读；没有概览时返回 None。
    只解析简单的 YAML 列表（- 名称: …），读不懂的行跳过。"""
    path = project / '项目概览.md'
    if not path.is_file():
        return None
    text = path.read_text(encoding='utf-8', errors='replace')
    m = re.match(r'\A---[ \t]*\n(.*?)^---[ \t]*$', text, re.S | re.M)
    if not m:
        return []
    items, current, inside = [], None, False
    for line in m.group(1).splitlines():
        if re.match(r'^设备清单:\s*(\[\])?\s*$', line):
            inside = True
            continue
        if inside and re.match(r'^\S', line):
            break
        if not inside:
            continue
        if mm := re.match(r'^\s*-\s+([^:]+):\s*(.*)$', line):
            current = {mm[1].strip(): mm[2].strip().strip('"\'')}
            items.append(current)
        elif (mm := re.match(r'^\s+([^:-][^:]*):\s*(.*)$', line)) and current is not None:
            current[mm[1].strip()] = mm[2].strip().strip('"\'')
    return items
