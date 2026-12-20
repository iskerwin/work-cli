"""公司台账（智慧消防设备台账_vX.Y.xlsx）：只写成下一版，原版不动。

  export   台账 → 平台入库表
  restore  入库表或待确认清单 → 台账下一版（只用于还没有项目设备清单的项目）
  collect  各项目设备清单 → 台账下一版：先报跨项目冲突和只有台账有的设备；以预览时的台账版本为基准，提交前再核对
  split    台账 → 各项目的新清单（迁移一次；已有设备的清单不动）
  summary  各项目清单 → 独立汇总表（不碰台账）

台账也是 project 工具写的；两边都支持基准核对之前，建议用 summary 出独立汇总，不要两边同时写台账。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.worksheet.table import TableColumn

from . import DeviceError, company as co, journal, legacy, listbook as lb, xl


def ledger_formulas(sheet, row, cols):
    if '序号' in cols:
        sheet.cell(row, cols['序号']).value = '=ROW()-2'
    if '项目编号' in cols:
        sheet.cell(row, cols['项目编号']).value = (
            f'=IF({xl.LEDGER_TABLE}[[#This Row],[项目名称]]="","",'
            f'IFERROR(INDEX(项目清单[项目编号],MATCH({xl.LEDGER_TABLE}[[#This Row],[项目名称]],'
            f'项目清单[项目名称],0))&"","项目表无此项目"))')


def ledger_index(sheet, cols):
    """台账已有设备 → 行号（按旧识别键）。一台设备有几行时报错并列出，不替人挑。"""
    rows = {}
    for r in xl.table_rows(sheet, xl.LEDGER_TABLE):
        key = xl.device_key({c: xl.clean(sheet.cell(r, cols[c]).value) for c in ('IMEI码', '设备序列号', '资产编号') if c in cols})
        if key is not None:
            rows.setdefault(key, []).append(r)
    twice = [f'{k} 在台账里有 {len(rs)} 行（第 {"、".join(map(str, rs))} 行）' for k, rs in rows.items() if len(rs) > 1]
    if twice:
        raise DeviceError('\n'.join(twice) + '\n先在台账里删掉重复的行')
    return {k: rs[0] for k, rs in rows.items()}


def ledger_records(book, require_all):
    sheet = book[xl.LEDGER_SHEET]
    cols = xl.headers(sheet, xl.HEADER_ROW)
    missing = [f for _, f in xl.FIELDS if f not in cols]
    if missing:
        raise DeviceError(f'台账缺少字段：{"、".join(missing)}')
    rows = [(r, {f: xl.clean(sheet.cell(r, cols[f]).value) for f in [*(f for _, f in xl.FIELDS), '资产编号'] if f in cols})
            for r in xl.table_rows(sheet, xl.LEDGER_TABLE)]
    return xl.collect(rows, lambda f: f, require_all, need_imei=False)


def export(ledger_path: Path, template_path: Path, draft: bool):
    """台账 → 入库表：(工作簿, 台数, 跳过的没有 IMEI 的设备)。"""
    ledger, book = xl.read_book(ledger_path), xl.read_book(template_path)
    sheet = xl.check_platform_header(book)
    records = ledger_records(ledger, not draft)
    no_imei = [xl.device_key(v) for _, v in records if not v['IMEI码']]
    records = [(r, v) for r, v in records if v['IMEI码']]
    if not records:
        raise DeviceError('台账没有可导出的设备')
    if len(records) > xl.LAST_ROW - 1:
        raise DeviceError(f'平台模板一次最多 {xl.LAST_ROW - 1} 台，请分批导出')
    cols = {p: get_column_letter(i) for i, p in enumerate(xl.PLATFORM, 1)}
    sheet.data_validations.dataValidation.clear()
    for table, target, col, title, platform in xl.OPTION_LISTS:
        ref = xl.write_list(book, target, col, title, xl.option_values(ledger, table))
        if target != 'Sheet1':
            book.defined_names[target].attr_text = ref
        xl.list_rule(sheet, cols[platform], ref)
    protocols = ','.join(xl.option_values(ledger, xl.PROTOCOL_TABLE))
    xl.list_rule(sheet, cols['摄像头接入协议'], f'"{protocols}"')
    for row in sheet.iter_rows(min_row=2, max_row=max(sheet.max_row, 2)):
        for cell in row:
            cell.value = None
    for index, (_, values) in enumerate(records, 2):
        for col, (_, field_) in enumerate(xl.FIELDS, 1):
            xl.put(sheet.cell(index, col), values[field_], field_)
    sheet.auto_filter.ref = f'A1:{get_column_letter(len(xl.PLATFORM))}{len(records) + 1}'
    sheet.freeze_panes = 'A2'
    return book, len(records), no_imei


def only_value(sheet, cols, fld, project=None):
    values = {v for r in xl.table_rows(sheet, xl.LEDGER_TABLE)
              if (v := xl.clean(sheet.cell(r, cols[fld]).value)) is not None
              and (project is None or xl.clean(sheet.cell(r, cols['项目名称']).value) == project)}
    return values.pop() if len(values) == 1 else None


def _fix_print_area(book, sheet):
    last = range_boundaries(sheet.tables[xl.LEDGER_TABLE].ref)[3]
    for target, extra in ((sheet, 0), (book['设备查询'] if '设备查询' in book else None, 6)):
        if target is not None and target.print_area:
            area = target.print_area[0] if isinstance(target.print_area, list) else target.print_area
            end_col = re.search(r'\$?([A-Z]+)\$?\d+$', area.split('!')[-1]).group(1)
            target.print_area = f'A1:{end_col}{last + extra}'


def restore(ledger_path: Path, incoming_path: Path):
    """按旧识别键回填台账：(工作簿, {来源, 设备, 新增, 未确认})。"""
    book = xl.read_book(ledger_path)
    sheet = book[xl.LEDGER_SHEET]
    cols = xl.headers(sheet, xl.HEADER_ROW)
    current = ledger_index(sheet, cols)
    source, updates, skipped, default_fields = legacy.incoming(incoming_path)
    if not updates:
        raise DeviceError(f'{source}没有可回填的设备' + (f'（{skipped} 行还没标「确认」）' if skipped else ''))
    absent = sorted({f for _, values in updates for f in values} - cols.keys())
    if absent:
        raise DeviceError(f'台账缺少字段：{"、".join(absent)}')

    def defaults_for(values):
        found = {f: only_value(sheet, cols, f, values.get('项目名称')) for f in default_fields if f in cols}
        if '状态' in found:
            found['状态'] = '在用'
        return found

    unknown: dict[str, list] = {}
    for _, values in updates:
        if values['IMEI码'] not in current:
            for f, v in defaults_for(values).items():
                if v is None and not values.get(f):
                    unknown.setdefault(f, []).append(values['IMEI码'])
    if unknown:
        raise DeviceError('；'.join(f'台账里同一项目的{f}不止一个取值或还没有，没法给新增设备填：{"、".join(map(str, imeis))}'
                                  for f, imeis in unknown.items()) + '。请先在台账里手工补上')
    new = [values for _, values in updates if values['IMEI码'] not in current]
    free = xl.take_rows(sheet, xl.LEDGER_TABLE, len(new), (cols.get('序号', 0), cols.get('项目编号', 0)), xl.LAST_ROW)
    new_rows = dict(zip((v['IMEI码'] for v in new), free))
    for _, values in updates:
        row = current.get(values['IMEI码'])
        if row is None:
            row = new_rows[values['IMEI码']]
            ledger_formulas(sheet, row, cols)
            values = {**defaults_for(values), **{f: v for f, v in values.items() if v is not None}}
        for fld, value in values.items():
            if value is not None:
                xl.put(sheet.cell(row, cols[fld]), value, fld)
    _fix_print_area(book, sheet)
    return book, {'来源': source, '设备': len(updates), '新增': len(new), '未确认': skipped}


# ── collect：各项目新清单 → 台账下一版 ─────────────

@dataclass
class ProjectPart:
    folder: Path
    title: str
    path: Path
    devices: list[dict]
    new: int = 0
    changed: list[str] = field(default_factory=list)
    absent: list[str] = field(default_factory=list)


@dataclass
class Collect:
    company: Path
    ledger: Path
    base: str | None  # 预览时台账的哈希
    projects: list[ProjectPart]
    problems: list[str]

    @property
    def changes(self) -> int:
        return sum(p.new + len({c.split(' ', 1)[0] for c in p.changed}) for p in self.projects)


def _project_devices(path: Path) -> list[dict]:
    """清单里的设备，换成台账的列。旧格式清单也能读。"""
    if legacy.is_old_list(path):
        return [d for d in legacy.read_old_list(path)['devices']]
    book = lb.ListBook.open(path.parent, path, create=False)
    return [legacy.to_ledger(book.full(d['设备编号'])) for d in book.devices()]


def plan_collect(company: Path) -> Collect:
    ledger = co.ledger_of(company)
    if ledger is None:
        raise DeviceError(f'{company.name} 的 01_客户项目 里没有公司台账')
    reg = co.register(ledger)
    book = xl.read_book(ledger)
    sheet = book[xl.LEDGER_SHEET]
    cols = xl.headers(sheet, xl.HEADER_ROW)
    base = journal.file_hash(ledger)
    try:
        index = ledger_index(sheet, cols)
    except DeviceError as e:
        return Collect(company, ledger, base, [], str(e).splitlines())
    current = {key: {c: xl.text(sheet.cell(r, i).value) for c, i in cols.items()} for key, r in index.items()}
    parts, problems, owner = [], [], {}
    for folder in co.projects(company):
        try:
            path = lb.the_list(folder)
        except DeviceError as e:
            problems.append(str(e).splitlines()[0])
            continue
        if path is None:
            continue
        try:
            devices = _project_devices(path)
        except DeviceError as e:
            problems.append(f'{folder.name}：{e}')
            continue
        if not devices:
            continue
        row = reg.row(folder)
        if row is None or not row.get('项目名称'):
            problems.append(f'{folder.name}：台账项目表里没有它的项目名称，设备没法对应（在项目表登记 项目文件夹）')
            continue
        p = ProjectPart(folder, row['项目名称'], path, devices)
        for d in devices:
            key = xl.device_key(d)
            if not key:
                problems.append(f'{folder.name}：有设备没有 IMEI、序列号或资产编号，台账认不出（{d.get("设备编号") or d.get("设备类型")}）')
                continue
            if key in owner:
                problems.append(f'{key} 同时在 {owner[key]} 和 {folder.name} 的清单里')
                continue
            owner[key] = folder.name
            had = current.get(key)
            if had is None:
                p.new += 1
            elif had.get('项目名称') not in ('', p.title):
                problems.append(f'{key}：{folder.name} 的清单里有，台账里记在「{had.get("项目名称")}」名下')
            else:
                if not had.get('项目名称'):
                    p.changed.append(f'{key} 项目名称：空 → {p.title}')
                p.changed += [f'{key} {c}：{had.get(c) or "空"} → {v}' for c, v in d.items()
                              if c in cols and v and xl.text(v) != had.get(c)]
        p.absent = sorted(k for k, had in current.items() if had.get('项目名称') == p.title and k not in owner)
        missing = sorted({c for d in devices for c, v in d.items() if v and c in (*(f for _, f in xl.FIELDS), '安装位置', '安装日期', '状态')} - cols.keys())
        if missing:
            problems.append(f'{folder.name}：台账没有这些列，清单里的值写不进去：{"、".join(missing)}')
        parts.append(p)
    return Collect(company, ledger, base, parts, problems)


def guard(c: Collect):
    """提交前再核对：台账还是预览时那一版、内容没变，也没有人另存了更新的版本。"""
    def check():
        latest = co.ledger_of(c.company)
        if latest != c.ledger or journal.file_hash(c.ledger) != c.base:
            raise DeviceError(f'台账在预览之后变了（现在最新的是 {latest.name if latest else "无"}），已停止，什么都没写；重新运行预览')
    return check


def write_collect(c: Collect) -> bytes:
    book = xl.read_book(c.ledger)
    sheet = book[xl.LEDGER_SHEET]
    cols = xl.headers(sheet, xl.HEADER_ROW)
    if '资产编号' not in cols and any(d.get('资产编号') for p in c.projects for d in p.devices):
        table = sheet.tables[xl.LEDGER_TABLE]
        left, top, right, bottom = range_boundaries(table.ref)
        if any(sheet.cell(r, right + 1).value is not None for r in range(top, bottom + 1)):
            raise DeviceError('设备清单右边已有内容，无法新增资产编号列')
        sheet.cell(top, right + 1, '资产编号')
        cols['资产编号'] = right + 1
        table.tableColumns.append(TableColumn(id=max(col.id for col in table.tableColumns) + 1, name='资产编号'))
        table.ref = f'{get_column_letter(left)}{top}:{get_column_letter(right + 1)}{bottom}'
        if table.autoFilter:
            table.autoFilter.ref = table.ref
    index = ledger_index(sheet, cols)
    new = [(p, d) for p in c.projects for d in p.devices if xl.device_key(d) and xl.device_key(d) not in index]
    free = xl.take_rows(sheet, xl.LEDGER_TABLE, len(new), (cols.get('序号', 0), cols.get('项目编号', 0)), xl.LAST_ROW)
    for (p, d), row in zip(new, free):
        ledger_formulas(sheet, row, cols)
        xl.put(sheet.cell(row, cols['项目名称']), p.title, '项目名称')
        index[xl.device_key(d)] = row
    for p in c.projects:
        for d in p.devices:
            if not xl.device_key(d):
                continue
            row = index[xl.device_key(d)]
            if xl.clean(sheet.cell(row, cols['项目名称']).value) is None:
                xl.put(sheet.cell(row, cols['项目名称']), p.title, '项目名称')
            for col, value in d.items():
                if value and col in cols and col not in ('序号', '项目编号', '项目名称'):
                    xl.put(sheet.cell(row, cols[col]), value, col)
    _fix_print_area(book, sheet)
    return xl.save_book(book, metadata_source=c.ledger)


# ── split：台账 → 各项目新清单（迁移一次） ─────────────

@dataclass
class Split:
    ledger: Path
    lists: list[tuple[Path, list[dict]]]  # (项目文件夹, 设备)
    kept: list[str]
    orphans: dict[str, int]


def plan_split(company: Path) -> Split:
    ledger = co.ledger_of(company)
    if ledger is None:
        raise DeviceError(f'{company.name} 的 01_客户项目 里没有公司台账')
    reg = co.register(ledger)
    book = xl.read_book(ledger)
    sheet = book[xl.LEDGER_SHEET]
    cols = xl.headers(sheet, xl.HEADER_ROW)
    by_title: dict[str, list[dict]] = {}
    for r in xl.table_rows(sheet, xl.LEDGER_TABLE):
        d = {c: xl.text(sheet.cell(r, i).value) for c, i in cols.items() if c not in ('序号', '项目编号')}
        title = d.get('项目名称')
        if title and any(v for k, v in d.items() if k != '项目名称'):
            by_title.setdefault(title, []).append(d)
    folders = {row['项目名称']: f for f in co.projects(company) if (row := reg.row(f)) and row.get('项目名称')}
    lists, kept = [], []
    for title, devices in by_title.items():
        folder = folders.get(title)
        if folder is None:
            continue
        existing = lb.where(folder)
        if existing and any(_project_devices(p) for p in existing):
            kept.append(folder.name)
            continue
        lists.append((folder, devices))
    return Split(ledger, lists, kept, {t: len(d) for t, d in by_title.items() if t not in folders})


# ── summary：独立汇总（不碰台账） ─────────────

SUMMARY_COLUMNS = ('公司', '项目', '设备编号', '系统', '设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号', '资产编号',
                   '安装位置', '点位编号', '运行状态', '安装状态', '平台状态', '验收状态', '验收日期')


def summary(projects: list[Path]) -> tuple[bytes, int, list[str]]:
    wb = Workbook()
    ws = wb.active
    ws.title = '逐台设备'
    ws.append(list(SUMMARY_COLUMNS))
    bulk = wb.create_sheet('批量设备')
    bulk.append(['公司', '项目', *lb.COLUMNS[lb.BULK]])
    mats = wb.create_sheet('材料清单')
    mats.append(['公司', '项目', *lb.COLUMNS[lb.MATERIAL]])
    count, skipped = 0, []
    for project in projects:
        try:
            path = lb.the_list(project)
            if path is None:
                continue
            if legacy.is_old_list(path):
                skipped.append(f'{project.name}：旧格式清单，先 device adopt')
                continue
            book = lb.ListBook.open(project, path, create=False)
        except DeviceError as e:
            skipped.append(f'{project.name}：{str(e).splitlines()[0]}')
            continue
        owner = project.parent.parent.name
        for d in book.devices():
            ws.append([owner, project.name, *(d.get(c) or None for c in SUMMARY_COLUMNS[2:])])
            count += 1
        for b in book.rows(lb.BULK):
            bulk.append([owner, project.name, *(b.get(c) or None for c in lb.COLUMNS[lb.BULK])])
        for m in book.rows(lb.MATERIAL):
            mats.append([owner, project.name, *(m.get(c) or None for c in lb.COLUMNS[lb.MATERIAL])])
    for sheet in wb.worksheets:
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = 'A2'
    return xl.to_bytes(wb), count, skipped
