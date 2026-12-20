"""消防主机点位表 → 数智消防平台「消防终端设备点位批量导入模版」，按 points.toml 的主机编码规则写「回路点位」。

points.toml 列出手册里有规则的主机和各自的验证状态；有 reader 的主机才能转换，其余只能查规则。
主机注释为空的点填不出设备名称和安装位置，另写一份缺注释清单交给现场补；默认不写进导入表，
--keep-missing 时用回路和一次码起名、位置写「待补注释」一起导入。
"""
from __future__ import annotations

import io
import re
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import Workbook, load_workbook

from . import DeviceError
from openpyxl.styles import Font

RULES = tomllib.loads(Path(__file__).with_name('points.toml').read_text(encoding='utf-8'))
HOSTS = {h['id']: h for h in RULES['host']}
CONVERTIBLE = [h for h in RULES['host'] if h.get('reader')]

# 平台模版的表头，顺序即 A:J 列。
COLUMNS = ('设备名称', '设备安装位置', '设备类型', '线盘类型', '回路点位', '主机号', '是否可控',
           '下发编码', '线盘号', '排序')
BUS, MULTI = 1, 2  # 线盘类型：1 总线，2 多线

# 注释里已有这些词就不再在名称后补设备类型。
DEVICE_WORDS = re.compile(r'感烟|感温|手报|消报|消钮|按钮|卷帘|阀|风机|排烟机|泵|电梯|广播|电话|火警|气体|显示|层显'  # 「泵房」先去掉再找
                          r'|讯响|声光|水流|压力|流量|消火栓')
FLOOR = re.compile(r'(主楼|附楼|附|人防|东|西)?(负?)([一二三四五六七八九十]+|\d+)(层|楼)')
PLACE = re.compile(r'(东|西|人防|附楼|主楼)?地下室?|(东|西)楼天面|(东|西)电梯机房|食堂|附楼|主楼')
DIGITS = '零一二三四五六七八九十'


@dataclass
class Point:
    """主机点位表里的一个点。"""
    host_no: str       # 控制器地址
    loop: int          # 总线回路；多线为 80+盘号
    addr: int          # 一次码
    code: str          # 用户编码
    type_code: str     # 设备类型代码，两位
    type_name: str     # 主机里的类型名（去掉代码）
    note: str          # 注释
    line: int = BUS


@dataclass
class Result:
    rows: list = field(default_factory=list)
    missing: list = field(default_factory=list)    # 注释为空的点
    unplaced: list = field(default_factory=list)   # 认不出楼层的注释
    skipped: int = 0


def chinese(n: int) -> str:
    if n <= 10:
        return DIGITS[n]
    tens, ones = divmod(n, 10)
    return ('' if tens == 1 else DIGITS[tens]) + '十' + (DIGITS[ones] if ones else '')


def location(note: str) -> str | None:
    """注释开头的楼栋和楼层，数字楼层写成中文（附楼1层 → 附楼一层）；认不出返回 None。"""
    if m := FLOOR.match(note):
        building = '附楼' if m[1] == '附' else (m[1] or '')
        floor = chinese(int(m[3])) if m[3].isdigit() else m[3]
        return building + m[2] + floor + m[4]
    if m := PLACE.match(note):
        return m[0]
    return None


def split_type(text: str) -> tuple[str, str]:
    """'03-点型感烟' → ('03', '点型感烟')；主机偶尔只导出代码（'2'）。"""
    m = re.fullmatch(r'(\d+)(?:-(.*))?', text.strip())
    if not m:
        raise DeviceError(f'认不出设备类型「{text}」')
    return m[1].zfill(2), (m[2] or '').strip()


# ── 读主机点位表 ────────────────────────────────────────────

def _old_excel(path: Path) -> bool:
    """A real .xls (BIFF); a .xlsx saved under the name .xls (三江 does) starts like a zip."""
    with path.open('rb') as f:
        return not f.read(2) == b'PK'


def _cell(v) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return '' if v is None else str(v).strip()


def _book(path: Path):
    """openpyxl goes by the extension; read the bytes, so a .xlsx named .xls opens too."""
    return load_workbook(io.BytesIO(path.read_bytes()), read_only=True, data_only=True)


def sheet_names(path: Path) -> list[str]:
    if _old_excel(path):
        import xlrd

        return xlrd.open_workbook(path).sheet_names()
    return _book(path).sheetnames


def sheet_rows(path: Path, name: str) -> list[list[str]]:
    """一张表的全部行，单元格都转成去空格的文本；老 .xls 用 xlrd，其余用 openpyxl。"""
    if _old_excel(path):
        import xlrd

        book = xlrd.open_workbook(path)
        if name not in book.sheet_names():
            return []
        sheet = book.sheet_by_name(name)
        return [[_cell(v) for v in sheet.row_values(i)] for i in range(sheet.nrows)]  # 1.0 → '1' as in .xlsx
    book = _book(path)
    if name not in book.sheetnames:
        return []
    return [[_cell(v) for v in row] for row in book[name].iter_rows(values_only=True)]


def records(rows: list[list[str]], need: tuple[str, ...], sheet: str) -> list[dict]:
    """把首行之后的表头行找出来（海湾第一行是「设备定义共(N)条」），按表头名取列。"""
    for i, row in enumerate(rows[:5]):
        if all(n in row for n in need):
            return [dict(zip(row, r)) for r in rows[i + 1:] if any(r)]
    raise DeviceError(f'「{sheet}」表缺少列：{"、".join(need)}')


def read_gst(path: Path) -> list[Point]:
    """海湾点位表：「设备定义」是总线点，「直控盘定义」是多线点（回路 80+盘号）。"""
    rows = sheet_rows(path, '设备定义')
    if not rows:
        raise DeviceError(f'{path.name} 里没有「设备定义」表，不像海湾主机导出的点位表')
    points = []
    for r in records(rows, ('控制器地址', '回路', '一次码', '设备编码', '设备类型', '设备注释'), '设备定义'):
        code, name = split_type(r['设备类型'])
        points.append(Point(r['控制器地址'], int(r['回路']), int(r['一次码']), r['设备编码'], code, name,
                            r['设备注释']))
    rows = sheet_rows(path, '直控盘定义')
    if rows:
        for r in records(rows, ('控制器地址', '盘号', '一次码', '设备编码', '设备类型', '设备注释'), '直控盘定义'):
            code, name = split_type(r['设备类型'])
            points.append(Point(r['控制器地址'], 80 + int(r['盘号']), int(r['一次码']), r['设备编码'], code, name,
                                r['设备注释'], MULTI))
    return points


def read_sanjiang(path: Path) -> list[Point]:
    """三江点位表（A8020 等）：一个回路一张表，表名是回路号，只取「登记」为是的点；主机号在文件名里（1号主机）。
    表名 80 起的是多线盘，它的编码手册没写明，不导入。"""
    m = re.search(r'(\d+)号主机', path.stem)
    if not m:
        raise DeviceError(f'{path.name} 的文件名里看不出主机号（应像「…_1号主机终端信息」）')
    loops = [s for s in sheet_names(path) if s.isdigit() and int(s) < 80]
    if not loops:
        raise DeviceError(f'{path.name} 里没有按回路号命名的表，不像三江主机导出的点位表')
    points = []
    for s in loops:
        for r in records(sheet_rows(path, s), ('地址', '登记', '设备类型', '位置描述'), s):
            if r['登记'] == '是':
                points.append(Point(m[1], int(s), int(r['地址']), r['地址'], r['设备类型'], r['设备类型'],
                                    r['位置描述']))
    return points


READERS = {'gst': read_gst, 'sanjiang': read_sanjiang}
FORMATS = {
    'sanjiang': lambda p: f'{p.loop}-{p.addr}',
    'gst5000h': lambda p: f'{p.loop}-{p.code}-{p.addr:03d}#{int(p.type_code):03d}',
    'gst-newgb': lambda p: f'{p.code}{p.addr:03d}-{int(p.type_code)}',  # 类型码不补 0
}


# ── 转换 ────────────────────────────────────────────────────

PENDING_PLACE = '待补注释'  # 缺注释的点一起导入时的安装位置，现场补齐后在平台上改


def convert(path: Path, host_id: str, keep_missing: bool = False) -> Result:
    """keep_missing：缺注释的点也导入，名称写成「4回路009号感烟」，安装位置写「待补注释」。"""
    host = HOSTS.get(host_id)
    if host is None:
        raise DeviceError(f'没有「{host_id}」的规则，可选：{"、".join(h["id"] for h in CONVERTIBLE)}')
    if not host.get('reader'):
        raise DeviceError(f'{host_id} 只有规则（{host["rule"]}），还没见过它的导出表；先拿到一份点位表样本再加读表')
    conf = RULES[host['reader']]
    point_of = FORMATS[host['format']]
    result = Result()
    for p in READERS[host['reader']](path):
        if p.type_code in conf['skip_types'] or p.code in conf['skip_codes']:
            result.skipped += 1
            continue
        kind = conf['types'].get(p.type_code) or p.type_name or f'类型{p.type_code}'
        controllable = '是' if p.type_code in conf['controllable'] else '否'
        if not p.note:
            result.missing.append((p, point_of(p), kind))
            if keep_missing:
                result.rows.append([f'{p.loop}回路{p.addr:03d}号{kind}', PENDING_PLACE, kind, p.line, point_of(p),
                                    p.host_no, controllable])
            continue
        place = location(p.note)
        if p.line == MULTI:  # 多线盘注释多是机房名（水泵房），名称总要带上设备
            name = p.note if kind in p.note else p.note + kind
        else:
            name = p.note if DEVICE_WORDS.search(p.note.replace('泵房', '')) else p.note + kind
            if place is None:
                result.unplaced.append(p.note)
        result.rows.append([name, place or p.note, kind, p.line, point_of(p), p.host_no, controllable])
    repeated = [k for k, n in Counter(r[4] for r in result.rows).items() if n > 1]
    if repeated:
        raise DeviceError(f'回路点位重复：{"、".join(repeated[:5])}')
    return result


def fill(template: Path, rows: list) -> Workbook:
    """把行写进平台下载的模版：保留表头和「是否可控」下拉，删掉示例行。"""
    book = load_workbook(template)
    sheet = book.active
    head = tuple(c.value for c in sheet[1][:len(COLUMNS)])
    if head != COLUMNS:
        raise DeviceError(f'{template.name} 不是点位批量导入模版：表头应为 {"、".join(COLUMNS)}')
    if sheet.max_row > 1:
        sheet.delete_rows(2, sheet.max_row)
    for n, row in enumerate(rows, 1):
        sheet.append([*row, None, None, n])
    return book


def missing_book(result: Result) -> Workbook:
    book = Workbook()
    sheet = book.active
    sheet.title = '缺注释点位'
    sheet.append(['回路', '一次码', '用户编码', '设备类型', '回路点位', '补设备名称', '补安装位置'])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for p, point, kind in result.missing:
        sheet.append([p.loop, p.addr, p.code, kind, point, None, None])
    for col, width in zip('ABCDEFG', (6, 8, 10, 10, 22, 24, 16)):
        sheet.column_dimensions[col].width = width
    return book


def rules_table() -> str:
    lines = []
    for status in ('已验证', '待验证', '仅有规则'):
        hosts = [h for h in RULES['host'] if h['status'] == status]
        if not hosts:
            continue
        lines.append(f'【{status}】')
        for h in hosts:
            lines.append(f'  {h["id"]}（{h["models"]}）')
            lines.append(f'    规则：{h["rule"]}')
            lines.append(f'    示例：{h["example"]}' + (f'\n    说明：{h["note"]}' if h.get('note') else ''))
    return '\n'.join(lines)
