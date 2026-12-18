"""旧数据：desk 时期的项目设备清单（「设备」表）、待确认清单、旧识别键，换成新清单的字段。只读，不改原文件。"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from . import DeviceError, listbook as lb, xl

OLD_DEVICE_SHEET = '设备'
OLD_CONTRACT = '合同清单'
PENDING_SHEET, CONFIRM = '待确认清单', '确认'
PENDING_FIELDS = ('安装位置', '设备类型', '品牌', '设备型号', '设备模型（设备侧）', 'IMEI码', '设备序列号', 'ICCID', '安装日期')
OLD_RUN_TO_LEDGER = {'在用': '在用', '备用': '停用', '停用': '停用', '维修中': '维修', '送修': '维修', '已回收': '停用', '已报废': '报废'}


def is_old_list(path: Path) -> bool:
    book = xl.read_book(path, read_only=True)
    return OLD_DEVICE_SHEET in book.sheetnames and lb.DEVICE not in book.sheetnames


def read_old_list(path: Path) -> dict:
    """旧清单 → {'devices': [...], 'contract': [...], 'batches': [...], 'changes': [...]}（值都是文字）。"""
    book = xl.read_book(path)
    if OLD_DEVICE_SHEET not in book.sheetnames:
        raise DeviceError(f'{path.name} 没有「{OLD_DEVICE_SHEET}」表，不是旧版项目设备清单')

    def rows(name):
        if name not in book.sheetnames:
            return []
        sheet = book[name]
        head = xl.headers(sheet, 1)
        out = []
        for r in range(2, sheet.max_row + 1):
            values = {k: xl.text(sheet.cell(r, c).value) for k, c in head.items()}
            if any(values.values()):
                out.append(values)
        return out

    return {'devices': rows(OLD_DEVICE_SHEET), 'contract': rows(OLD_CONTRACT), 'batches': rows('安装批次'),
            'changes': rows('变更记录')}


def to_new(d: dict, source: str = '') -> tuple[dict, dict]:
    """旧设备行 → (新设备字段, 旧照片 {角色: 路径})。状态按含义换算；不知道的状态留空待核对。"""
    values = {k: v for k, v in d.items() if v and (k in lb.COLUMNS[lb.DEVICE] or k in lb.COLUMNS[lb.PLATFORM]) and k != '设备编号'}
    values['运行状态'] = lb.OLD_RUN.get(d.get('状态', ''), '在用' if d.get('安装位置') else '备用')
    if d.get('入库状态'):
        values['平台状态'] = lb.OLD_PLATFORM.get(d['入库状态'], '')
    values['安装状态'] = '已安装' if d.get('安装位置') and d.get('状态') not in ('停用', '报废') else '已拆除' if d.get('状态') in ('停用', '报废') else '待安装'
    values['验收状态'] = '已验收' if d.get('验收日期') else '待验收'
    if key := xl.device_key(d):
        values['旧识别键'] = key
    if source:
        values.setdefault('来源目录', source)
    if d.get('备注'):
        values['备注'] = d['备注']
    photos = {role: d[field] for field, role in (('铭牌照片', '铭牌'), ('现场照片', '近景')) if d.get(field)}
    return values, photos


def to_ledger(d: dict) -> dict:
    """新清单的一台设备 → 公司台账的列（状态换回台账的四种）。"""
    out = {k: v for k, v in d.items() if v}
    if d.get('运行状态'):
        out['状态'] = OLD_RUN_TO_LEDGER.get(d['运行状态'], '在用')
    return out


def _date(value) -> str:
    if isinstance(value, datetime):
        value = value.date()
    return value.isoformat() if isinstance(value, date) else str(value or '')


def pending(book) -> tuple[list[tuple[int, dict]], int]:
    """待确认清单里标了「确认」的行 → ([(行号, {字段: 值})], 没确认的行数)。确认行里还有 ? 时整体拒绝。"""
    sheet = book[PENDING_SHEET]
    cols = xl.headers(sheet, 1)
    missing = [c for c in (CONFIRM, *PENDING_FIELDS) if c not in cols]
    if missing:
        raise DeviceError(f'待确认清单缺少列：{"、".join(missing)}')
    rows, errors, skipped = [], [], 0
    for r in range(2, sheet.max_row + 1):
        values = {f: xl.clean(sheet.cell(r, cols[f]).value) for f in PENDING_FIELDS}
        if not any(v is not None for v in values.values()):
            continue
        if '项目名称' in cols:
            values['项目名称'] = xl.clean(sheet.cell(r, cols['项目名称']).value)
        if xl.clean(sheet.cell(r, cols[CONFIRM]).value) != CONFIRM:
            skipped += 1
            continue
        if isinstance(values['安装日期'], datetime):
            values['安装日期'] = values['安装日期'].date()
        unclear = [f for f in PENDING_FIELDS if '?' in _date(values[f])]
        if unclear:
            errors.append(f'第{r}行 {values["IMEI码"]}：{"、".join(unclear)}还有看不清的字符（?），核对后再确认')
        rows.append((r, values))
    if errors:
        raise DeviceError('\n'.join(errors))
    return xl.collect(rows, lambda f: f, False), skipped


def incoming(path: Path):
    """回填来源 → (来源名, [(行号, {台账字段: 值})], 未确认行数, 新增设备沿用的字段)。"""
    from . import platform

    book = xl.read_book(path)
    if PENDING_SHEET in book.sheetnames:
        updates, skipped = pending(book)
        return '待确认清单', updates, skipped, ('所属项目（设备侧）', '状态')
    return '入库表', platform.platform_records(book), 0, ('项目名称',)
