"""不带参数时的现状和下一步。只读上次检查留下的索引，不扫描项目文件夹，也不建任何文件；只给个数，不列设备和标识。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import index, paths, rules

SETUP = 'device config --set 根目录=<放各公司文件夹的目录>'
SCAN = 'device scan <照片目录>'


def counts(entries: list[index.Entry], problems: list[str]) -> dict[str, int]:
    return {'设备': len(entries), **{v: len(index.view(entries, v)) for v in ('待入库', '待验收', '维修中')}, '清单问题': len(problems)}


def following(n: dict[str, int]) -> tuple[str, str]:
    """下一步 → (命令, 选择界面里的按键)。"""
    if n['清单问题']:
        return 'device check', '^G 更多 → 检查清单和冲突'
    if not n['设备']:
        return SCAN, '^G 更多 → 识别照片目录，或新建设备'
    for view in ('待入库', '待验收', '维修中'):
        if n[view]:
            return f'device list --view {view}', f'⇥ 切到「{view}」，↵ 选设备操作'
    return 'device list', '↵ 选设备操作'


def summary(n: dict[str, int]) -> str:
    return (f'{n["设备"]} 台设备，待入库 {n["待入库"]}，待验收 {n["待验收"]}，维修中 {n["维修中"]}'
            + (f'，{n["清单问题"]} 份清单有问题' if n['清单问题'] else ''))


def status(given: str | None) -> dict:
    root = rules.root(given)
    out: dict = {'根目录': str(root or ''), '已配置': bool(root and root.is_dir()), '设备': None, '上次检查': '', '下一步': SETUP}
    if not out['已配置']:
        return out
    found = index.saved(Path(out['根目录']))
    if found is None:
        return out | {'下一步': 'device check'}
    n = counts(*found)
    at = datetime.fromtimestamp((paths.state_dir() / 'index.sqlite').stat().st_mtime)
    return out | {'设备': n, '上次检查': f'{at:%Y-%m-%d %H:%M}', '下一步': following(n)[0]}


def text(s: dict) -> str:
    if not s['已配置']:
        why = f'根目录不存在：{s["根目录"]}' if s['根目录'] else '还没有设置根目录（放各公司文件夹的目录）'
        return f'现状    {why}\n下一步  {s["下一步"]}\n        设好后运行 device check，再运行 device 进入选择界面'
    now = f'{summary(s["设备"])}（{s["上次检查"]} 检查）' if s['设备'] else '还没有检查过，或还没有项目设备清单'
    more = '' if s['设备'] else f'\n        从安装照片开始：{SCAN}'
    return f'现状    {now}\n根目录  {s["根目录"]}\n下一步  {s["下一步"]}{more}'
