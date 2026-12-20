"""各命令的实现。会改文件的都先成为计划（预览），确认后执行并记入历史。"""
from __future__ import annotations

import hashlib
import os
import re
from collections import Counter
from datetime import date
from pathlib import Path

from openpyxl import Workbook

from . import (DeviceError, acceptance, batchflow, company as co, index, journal, ledger as lg, legacy,
               listbook as lb, paths, platform, records as rec, rules, ui, xl)
from .journal import Plan

LOCKED_STATES = {'平台状态': ('已入库', 'device platform import 按平台结果登记'), '验收状态': ('已验收', 'device accept --confirm-date 登记签收日期')}


def pairs(values, what='--set') -> dict[str, str]:
    out = {}
    for v in values or []:
        k, sep, x = v.partition('=')
        if not sep or not k.strip():
            raise DeviceError(f'{what} 写成 字段=值：{v}')
        out[k.strip()] = x.strip()
    return out


def project_book(a, text, create=True) -> lb.ListBook:
    project = ui.locate(a, str(text))
    path = lb.the_list(project, getattr(a, 'use', None))
    if path and path.is_file() and legacy.is_old_list(path):
        raise DeviceError(f'{path.name} 还是旧格式，先接管：device adopt {ui.quote(project)}')
    return lb.ListBook.open(project, path, create=create)


def ident_text(d: dict) -> str:
    return d.get('IMEI码') or (f'序列号 {d["设备序列号"]}' if d.get('设备序列号') else '') or (f'资产 {d["资产编号"]}' if d.get('资产编号') else '-')


STATE_COLS = ('运行状态', '安装状态', '平台状态', '验收状态')


# ── list / show ──────────────────────────────

def excel_files(folder: Path) -> list[Path]:
    return sorted(f for f in folder.glob('*.xls*') if f.is_file() and not f.name.startswith(('~$', '.')))


def cmd_list(a) -> int:
    if a.目录:
        folder = Path(a.目录).expanduser().resolve()
        if not folder.is_dir():
            raise DeviceError(f'找不到目录：{folder}')
        project = paths.project_of(folder) or folder
        found = [] if a.files else lb.where(project) if (folder == project or paths.project_of(folder) == project) else []
        if found and not legacy.is_old_list(found[0]) and not a.files:
            book = lb.ListBook.open(project, lb.the_list(project, getattr(a, 'use', None)), create=False)
            rows = index.view([index.Entry(project, book.path, book.full(d['设备编号'])) for d in book.devices()], a.view, a.query or '')
            return _print_entries(a, rows, project.name)
        print(folder)
        for f in excel_files(folder):
            print(f'  {f.name}')
        return 0
    entries, problems, _ = index.refresh(ui.root(a))
    rows = index.view(index.exact(entries, a.ident) if a.ident else entries, a.view, a.query or '')
    for p in problems:
        print(f'! {p}')
    return _print_entries(a, rows, '')


def _print_entries(a, rows, where) -> int:
    if a.json:
        ui.dump([{'项目': str(e.project), **e.values} for e in rows])
        return 0
    if not rows:
        print('没有符合条件的设备')
        return 0
    head = ['设备编号', *([] if where else ['项目']), '设备类型', '标识', '安装位置', *STATE_COLS]
    body = [[e.id, *([] if where else [e.project.name]), e.values.get('设备类型') or '-', ident_text(e.values),
             e.values.get('安装位置') or '-', *(e.values.get(s) or '-' for s in STATE_COLS)] for e in rows]
    print(ui.table([head, *body]))
    print(f'\n{len(rows)} 台' + (f'（{where}）' if where else ''))
    return 0


def find_device(a, text: str) -> tuple[lb.ListBook, str]:
    if a.project:
        book = project_book(a, a.project, create=False)
        return book, book.resolve(text)
    entries, _, _ = index.refresh(ui.root(a))
    hits = index.exact(entries, text)
    if not hits:
        raise DeviceError(f'找不到设备「{text}」；加 --project <项目> 或写设备编号')
    if len({(e.list_path, e.id) for e in hits}) > 1:
        raise DeviceError(f'「{text}」对应多台设备（同名不自动配对）：' + '、'.join(f'{e.company}/{e.project.name} {e.id}' for e in hits))
    book = lb.ListBook.open(hits[0].project, hits[0].list_path, create=False)
    return book, hits[0].id


def cmd_show(a) -> int:
    at = Path(a.目标).expanduser()
    if at.is_dir() and not a.project:
        return show_project(a, ui.locate(a, a.目标))
    book, ident = find_device(a, a.目标)
    d = book.full(ident)
    links = book.photo_links(ident)
    history = [e for e in book.rows(lb.LOG) if e.get('对象') == ident]
    point = next((p for p in book.rows(lb.POINT) if p.get('点位编号') == d.get('点位编号')), None)
    if a.json:
        ui.dump({'项目': str(book.project), '设备': d, '照片': links, '点位': point, '履历': history})
        return 0
    print(f'{ident}  {d.get("设备类型") or ""}  {book.project.name}')
    for k, v in d.items():
        if v and k != '设备编号':
            print(f'  {ui.pad(k, 18)}{v}')
    if point:
        print(f'\n点位  {point.get("点位编号")} {point.get("点位名称") or ""}  回路点位 {point.get("回路点位") or "-"}')
    if links:
        print('\n照片')
        for l in links:
            print(f'  {ui.pad(l.get("角色") or "", 6)}{ui.pad(l.get("确认") or "", 8)}{l.get("照片")}')
    if history:
        print('\n履历')
        for e in history:
            print(f'  {e.get("时间")}  {e.get("类别")} {e.get("事件")}' + (f'  {e["字段"]}：{e.get("原值") or "空"} → {e.get("新值") or "空"}' if e.get('字段') else '')
                  + (f'  {e["说明"]}' if e.get('说明') else ''))
    return 0


def show_project(a, project: Path) -> int:
    path = lb.the_list(project)
    if not path:
        print(f'{project.name}：还没有项目设备清单')
        for f in excel_files(project):
            print(f'  {f.name}')
        return 0
    if legacy.is_old_list(path):
        print(f'{project.name}：{path.name} 是旧格式，先 device adopt {ui.quote(project)}')
        return 0
    book = lb.ListBook.open(project, path, create=False)
    devices = book.devices()
    if a.json:
        ui.dump({'项目': str(project), '清单': str(path), '设备': devices, '批量': book.rows(lb.BULK), '材料': book.rows(lb.MATERIAL),
                 '点位': book.rows(lb.POINT), '批次': book.rows(lb.BATCH)})
        return 0
    print(f'{project.name}  {path}')
    print(f'  逐台 {len(devices)}，批量 {len(book.rows(lb.BULK))} 项，材料 {len(book.rows(lb.MATERIAL))} 条，点位 {len(book.rows(lb.POINT))} 个')
    for col in STATE_COLS:
        c = Counter(d.get(col) or '未填' for d in devices)
        print(f'  {ui.pad(col, 10)}' + '  '.join(f'{k} {v}' for k, v in c.items()))
    waiting = [l for l in book.rows(lb.PHOTO) if l.get('确认') in ('待确认', '待消歧')]
    if waiting:
        print(f'  待确认照片关联 {len(waiting)} 条')
    for b in book.rows(lb.BATCH):
        print(f'  批次 {b.get("批次")}：{b.get("设备数")} 台，{b.get("来源目录")}')
    return 0


# ── add / edit（正式清单） ──────────────────────────────

KINDS = {'设备': lb.DEVICE, '批量': lb.BULK, '材料': lb.MATERIAL, '点位': lb.POINT, '合同': lb.CONTRACT}


def cmd_add(a) -> int:
    book = project_book(a, a.项目)
    values = pairs(a.set)
    sheet = KINDS[a.kind]
    if a.kind == '设备':
        ident, why = book.match(values)
        if why:
            raise DeviceError('；'.join(why))
        if ident:
            raise DeviceError(f'清单里已有这台设备 {ident}（标识相同）；补录或修改用 device edit {ui.quote(book.project)} --device {ident} --set …')
        for k, (locked, how) in LOCKED_STATES.items():
            if values.get(k) == locked:
                raise DeviceError(f'{k}「{locked}」要用 {how}')
        values.setdefault('来源', '采购')
        book.add_device(values, '手工登记')
    else:
        if a.kind == '材料' and values.get('交接记录编号'):
            if any(m.get('交接记录编号') == values['交接记录编号'] for m in book.rows(lb.MATERIAL)):
                print(f'交接记录 {values["交接记录编号"]} 已登记过，不重复计数')
                return 0
        if a.kind == '材料':
            values.setdefault('状态', '已领用')
        if a.kind == '合同' and not values.get('序号'):
            values['序号'] = str(len(book.rows(lb.CONTRACT)) + 1)
        book.add_row(sheet, values, '手工登记')
    return ui.finish(a, ui.plan_for(book, f'登记{a.kind}到 {book.project.name}'))


def edit_list(a, project: Path) -> int:
    book = project_book(a, project)
    values = pairs(a.set)
    if a.photo:
        if not (a.link or a.unlink):
            raise DeviceError('--photo 要配 --link <设备>（关联）或 --unlink <设备>（排除）')
        for t in a.link or a.unlink:
            book.link_photo(a.photo, book.resolve(t), a.role or '近景', '已确认' if a.link else '待确认', '人工')
            if a.unlink:
                for row in book.table(lb.PHOTO).rows:
                    if row.values.get('照片') == a.photo and row.values.get('设备编号') == book.resolve(t):
                        row.values['确认'], row.values['依据'] = '待确认', '人工排除'
                        row.values['设备编号'] = ''
                        row.dirty |= {'确认', '依据', '设备编号'}
    if values:
        for k, (locked, how) in LOCKED_STATES.items():
            if values.get(k) == locked:
                raise DeviceError(f'{k}「{locked}」要用 {how}')
        ids = [book.resolve(t) for t in a.device] if a.device else [d['设备编号'] for d in book.devices()]
        if not ids:
            raise DeviceError('清单里还没有设备')
        if len(ids) > 1 and any(k in lb.IDENT for k in values):
            raise DeviceError('不能给多台设备设置相同编号')
        print(f'影响 {len(ids)} 台：' + '、'.join(ids[:20]) + ('……' if len(ids) > 20 else ''))
        for ident in ids:
            for k in values:
                if k in lb.IDENT and values[k]:
                    clash = [d['设备编号'] for d in book.devices() if d['设备编号'] != ident and (d.get(k) or '').lower() == values[k].lower()]
                    if clash:
                        raise DeviceError(f'{k} {values[k]} 已属于 {clash[0]}，不合并')
            book.update(ident, values, '编辑', '修改', a.note or '')
    if not (values or a.photo):
        raise DeviceError('请指定 --set 字段=值，或 --photo 照片 --link 设备')
    return ui.finish(a, ui.plan_for(book, f'修改 {book.project.name} 的设备'))


def cmd_edit(a) -> int:
    """目录里有设备安装记录（或直接是照片目录）时改安装批次，否则改项目设备清单；--in 可强制指定。"""
    folder = Path(a.目录).expanduser().resolve()
    if a.target == '批次':
        return batchflow.records_flow(a)
    if a.target == '清单':
        return edit_list(a, folder)
    record = folder if folder.name == rec.NAME else folder / rec.NAME
    loose = folder.is_dir() and bool(rec.photos.photos(folder)) and not lb.where(folder)
    if record.is_file() or loose:
        return batchflow.records_flow(a)
    return edit_list(a, folder)


# ── install / service / point ──────────────────────────────

def _point_move(book, ident, old, new):
    if old and old != new and lb.POINT in book.tables and book.tables[lb.POINT].find('点位编号', old):
        if book.tables[lb.POINT].find('点位编号', old).values.get('当前设备') == ident:
            book.set(lb.POINT, old, '当前设备', '')
            book.set(lb.POINT, old, '状态', '空置')
    if new:
        t = book.table(lb.POINT)
        row = t.find('点位编号', new)
        if row is None:
            raise DeviceError(f'没有点位 {new}；先 device point {ui.quote(book.project)} add {new} --set 点位名称=…')
        holder = row.values.get('当前设备')
        if holder and holder != ident and book.device(holder).get('安装状态') == '已安装':
            raise DeviceError(f'点位 {new} 上已装有 {holder}；先拆除，或用 device service … 更换')
        book.set(lb.POINT, new, '当前设备', ident)
        book.set(lb.POINT, new, '状态', '在用')
        if not book.device(ident).get('安装位置') and row.values.get('安装位置'):
            book.update(ident, {'安装位置': row.values['安装位置']}, '安装', '按点位补位置')


def cmd_install(a) -> int:
    book = project_book(a, a.项目, create=False)
    ident = book.resolve(a.设备)
    d = book.device(ident)
    when = a.date or lb.today()
    values: dict = {}
    if a.动作 in ('安装', '移机'):
        if not (a.location or a.point):
            raise DeviceError(f'{a.动作}需要 --location 新位置 或 --point 点位编号')
        if a.动作 == '移机' and d.get('安装状态') != '已安装':
            raise DeviceError(f'{ident} 现在是「{d.get("安装状态") or "未填"}」，不是已安装，不能移机；先 install … 安装')
        if a.location:
            values['安装位置'] = a.location
        if a.point is not None:
            values['点位编号'] = a.point
        values['安装状态'] = '已安装'
        if a.动作 == '安装':
            values['安装日期'] = when
        if d.get('运行状态') in ('', '备用', '停用', '已回收'):
            values['运行状态'] = '在用'
        if d.get('运行状态') == '已报废':
            raise DeviceError(f'{ident} 已报废，不能再安装')
        _point_move(book, ident, d.get('点位编号'), a.point)
    else:  # 拆除
        if d.get('安装状态') == '已拆除':
            raise DeviceError(f'{ident} 已经是已拆除')
        values['安装状态'] = '已拆除'
        if d.get('运行状态') not in ('送修', '已报废', '已回收'):
            values['运行状态'] = '停用'
        values['点位编号'] = ''
        _point_move(book, ident, d.get('点位编号'), None)
    book.update(ident, values, '安装', a.动作, f'{when} {a.note or ""}'.strip())
    return ui.finish(a, ui.plan_for(book, f'{a.动作} {ident}（{book.project.name}）'))


SERVICE_RUN = {'维修': '维修中', '恢复': '在用', '送修': '送修', '回收': '已回收', '报废': '已报废'}


def cmd_service(a) -> int:
    book = project_book(a, a.项目, create=False)
    ident = book.resolve(a.设备)
    d = book.device(ident)
    when = a.date or lb.today()
    note = f'{when} {a.note or ""}'.strip()
    if d.get('运行状态') == '已报废' and a.动作 != '质保':
        raise DeviceError(f'{ident} 已报废，不能再{a.动作}')
    if a.动作 == '质保':
        book.log(ident, '维护', '质保', '', '', '', note or '质保')
        book.changes.append(f'  {ident} 履历：质保 {note}')
    elif a.动作 == '更换':
        if not (a.replacement or a.set):
            raise DeviceError(f'更换需要 --replacement <已登记的新设备>，或用 --set 写新设备的标识（如 --set IMEI码=…）。{xl.DEVICE_KEY_HELP}')
        if a.replacement:
            new = book.resolve(a.replacement)
            if new == ident:
                raise DeviceError('新设备不能是同一台')
        else:
            values = pairs(a.set)
            hit, why = book.match(values)
            if why:
                raise DeviceError('；'.join(why))
            if hit:
                raise DeviceError(f'这些标识已属于 {hit}；用 --replacement {hit}')
            inherit = {k: d[k] for k in ('系统', '设备类型', '品牌', '设备型号', '合同项', '安装批次') if d.get(k)}
            new = book.add_device({**inherit, **values, '来源': values.get('来源', '采购')}, f'更换 {ident} 的新设备')
        point, place = d.get('点位编号'), d.get('安装位置')
        old_state = a.old_state or '停用'
        book.update(ident, {'运行状态': old_state, '安装状态': '已拆除', '点位编号': ''}, '维护', '更换（换下）', f'换成 {new}；{note}')
        if point:
            _point_move(book, ident, point, None)
        book.update(new, {'安装位置': place, '点位编号': point, '安装状态': '已安装', '运行状态': '在用', '安装日期': when},
                    '维护', '更换（换上）', f'替换 {ident}；{note}')
        if point:
            _point_move(book, new, None, point)
    else:
        values = {'运行状态': SERVICE_RUN[a.动作]}
        if a.动作 in ('送修', '回收', '报废') and d.get('安装状态') == '已安装':
            values.update({'安装状态': '已拆除', '点位编号': ''})
            _point_move(book, ident, d.get('点位编号'), None)
        if a.动作 == '恢复' and d.get('运行状态') not in ('维修中', '送修', '停用', '备用', '已回收'):
            raise DeviceError(f'{ident} 现在是「{d.get("运行状态")}」，没有要恢复的')
        if not book.update(ident, values, '维护', a.动作, note):
            raise DeviceError(f'{ident} 已经是「{SERVICE_RUN[a.动作]}」')
    return ui.finish(a, ui.plan_for(book, f'{a.动作} {ident}（{book.project.name}）'))


def cmd_point(a) -> int:
    book = project_book(a, a.项目, create=a.动作 in ('add', 'import'))
    values = pairs(a.set)
    if a.动作 == 'list':
        rows = book.rows(lb.POINT)
        if a.json:
            ui.dump(rows)
        elif not rows:
            print('还没有点位（点位可选；需要时 device point <项目> add <点位编号> --set 点位名称=…）')
        else:
            print(ui.table([['点位编号', '点位名称', '安装位置', '回路点位', '当前设备', '状态'],
                            *([r.get(k) or '-' for k in ('点位编号', '点位名称', '安装位置', '回路点位', '当前设备', '状态')] for r in rows)]))
        return 0
    if a.动作 == 'add':
        book.add_row(lb.POINT, {**({'点位编号': a.点位} if a.点位 else {}), '状态': '空置', **values}, '登记点位')
    elif a.动作 == 'edit':
        if not a.点位 or not values:
            raise DeviceError('写法：device point <项目> edit <点位编号> --set 字段=值')
        if book.table(lb.POINT).find('点位编号', a.点位) is None:
            raise DeviceError(f'没有点位 {a.点位}')
        for k, v in values.items():
            if k == '当前设备':
                raise DeviceError('点位上的设备用 link、unlink 或 device install 改')
            book.set(lb.POINT, a.点位, k, v)
            book.log(a.点位, '点位', '修改', k, '', v)
    elif a.动作 in ('link', 'unlink'):
        if not a.点位 or not a.device:
            raise DeviceError(f'写法：device point <项目> {a.动作} <点位编号> --device <设备>')
        ident = book.resolve(a.device[0])
        if a.动作 == 'link':
            _point_move(book, ident, book.device(ident).get('点位编号'), a.点位)
            book.update(ident, {'点位编号': a.点位}, '点位', '关联点位')
        else:
            _point_move(book, ident, a.点位, None)
            book.update(ident, {'点位编号': ''}, '点位', '解除点位')
    elif a.动作 == 'import':
        if not a.点位:
            raise DeviceError('写法：device point <项目> import <平台点位导入表.xlsx>')
        sheet = xl.read_book(Path(a.点位).expanduser()).active
        head = xl.headers(sheet, 1)
        if '回路点位' not in head or '设备名称' not in head:
            raise DeviceError('要用 device platform points 生成的点位导入表（有 设备名称、回路点位 列）')
        known = {r.get('回路点位') for r in book.rows(lb.POINT)}
        added = 0
        for r in range(2, sheet.max_row + 1):
            code = xl.text(sheet.cell(r, head['回路点位']).value)
            if not code or code in known:
                continue
            book.add_row(lb.POINT, {'点位名称': xl.text(sheet.cell(r, head['设备名称']).value), '系统': '智慧消防',
                                    '安装位置': xl.text(sheet.cell(r, head.get('设备安装位置', 0)).value) if head.get('设备安装位置') else '',
                                    '主机号': xl.text(sheet.cell(r, head['主机号']).value) if head.get('主机号') else '',
                                    '回路点位': code, '状态': '空置'}, '从平台点位表导入')
            known.add(code)
            added += 1
        print(f'新增 {added} 个点位（回路点位已有的不重复加）')
    return ui.finish(a, ui.plan_for(book, f'点位 {a.动作}（{book.project.name}）'))


# ── accept ──────────────────────────────

def _photos_for(book, ident) -> dict:
    out = {}
    for l in book.photo_links(ident):
        if l.get('确认') in ('已确认', '待确认') and l.get('照片'):
            out.setdefault({'铭牌': '铭牌', '近景': '现场', '全景': '现场'}.get(l.get('角色'), '现场'), []).append(l['照片'])
    return out


def custom_acceptance(template: Path, items: list[dict]):
    from copy import copy

    from openpyxl.formula.translate import Translator

    book = xl.read_book(template)
    ws = book.active
    for cells in ws.iter_rows(max_row=min(ws.max_row, 20)):
        if any(c.value in ('IMEI码', '设备序列号', '设备型号', '资产编号', '设备编号') for c in cells):
            break
    else:
        raise DeviceError('自定义模板前 20 行需有设备清单表头，例如 设备型号、IMEI码')
    first = cells[0].row + 1
    if any(c.value is not None for row in ws.iter_rows(min_row=first + 1) for c in row):
        raise DeviceError('模板的示例行后需留空，请移除历史数据或页脚')
    for i, item in enumerate(items, first):
        for header in cells:
            sample = ws.cell(first, header.column)
            cell = ws.cell(i, header.column)
            cell._style = copy(sample._style)
            if header.value == '序号':
                cell.value = i - first + 1
            elif header.value in item:
                xl.put(cell, item[header.value] or None, header.value)
                if isinstance(cell.value, str):
                    cell.data_type = 's'
            elif sample.data_type == 'f':
                cell.value = Translator(sample.value, origin=sample.coordinate).translate_formula(cell.coordinate)
    return book


def cmd_accept(a) -> int:
    book = project_book(a, a.项目, create=False)
    project = book.project
    wanted = {book.resolve(x) for x in a.device or []}
    chosen = [d for d in book.devices()
              if (not a.batch_name or d.get('安装批次') == a.batch_name)
              and (not a.pending or d.get('验收状态') != '已验收')
              and (not wanted or d['设备编号'] in wanted)
              and d.get('运行状态') not in ('已报废', '已回收')]
    if wanted - {d['设备编号'] for d in chosen}:
        raise DeviceError('部分指定设备不在验收范围（批次、待验收或已报废），请核对')
    bulk = [b for b in book.rows(lb.BULK) if (not a.batch_name or b.get('安装批次') == a.batch_name)
            and (not a.pending or b.get('验收状态') != '已验收') and not wanted]
    if not chosen and not bulk and a.style != '材料':
        raise DeviceError('没有符合验收范围的设备')
    if a.confirm_date:
        print(f'登记验收日期 {a.confirm_date}：{len(chosen)} 台' + (f'，批量 {len(bulk)} 项' if bulk else ''))
        for d in chosen:
            book.update(d['设备编号'], {'验收状态': '已验收', '验收日期': a.confirm_date}, '验收', '签收', a.note or '')
        for b in bulk:
            book.set(lb.BULK, b['批量编号'], '验收状态', '已验收')
            book.set(lb.BULK, b['批量编号'], '验收日期', a.confirm_date)
            book.log(b['批量编号'], '验收', '签收', '验收日期', '', a.confirm_date)
        return ui.finish(a, ui.plan_for(book, f'登记验收日期（{project.name}）'), '确认已验收')
    items = []
    for d in chosen:
        item = {**book.full(d['设备编号']), '照片': _photos_for(book, d['设备编号']) if a.style == '安装' else {}}
        item['设备序列号'] = d.get('设备序列号') or d.get('资产编号')
        item['合同项'] = d.get('合同项') or d.get('设备类型')
        items.append(item)
    for b in bulk:
        try:
            n = int(float(b.get('数量') or 0))
        except ValueError:
            n = 0
        items += [{'合同项': b.get('合同项') or b.get('设备类型'), '设备类型': b.get('设备类型'), '设备型号': b.get('设备型号'),
                   '安装位置': b.get('安装位置'), '安装批次': b.get('安装批次'), '照片': {}, '设备序列号': '批量'} for _ in range(n)]
    contract = None
    if a.contract:
        contract = acceptance.contract_items(a.contract.expanduser())
    elif book.rows(lb.CONTRACT) and not (a.batch_name or a.pending or a.device):
        contract = [{'序号': r.get('序号') or i, '产品名称': r['产品名称'], '单位': r.get('单位', ''),
                     '数量': int(float(r['合同数量'])) if re.fullmatch(r'\d+(\.0+)?', r.get('合同数量') or '') else r.get('合同数量') or None}
                    for i, r in enumerate(book.rows(lb.CONTRACT), 1) if r.get('产品名称')] or None
    title = co.title(project)
    result = Workbook()
    result.remove(result.active)
    names = {acceptance._key(c['产品名称']) for c in contract} if contract else set()
    if a.template:
        result = custom_acceptance(a.template.expanduser(), items)
    elif a.style == '安装':
        groups = acceptance.group(items, contract)
        missing = acceptance.add_sheet(result, groups, project, title, a.batch_name or (a.contract.name if a.contract else book.path.name))
        if missing:
            print(f'未找到 {len(missing)} 张照片，请核对照片关联')
    elif a.style == '核对':
        groups = acceptance.group([i for i in items if not contract or acceptance._key(i.get('合同项')) in names], contract)
        extra = [i for i in items if contract and acceptance._key(i.get('合同项')) not in names]
        rec._sheet(result, '合同核对', ('产品名称', '合同数量', '实装数量', '差异'), [
            {'产品名称': c['产品名称'], '合同数量': str(c['数量'] if c['数量'] is not None else ''), '实装数量': str(len(ds)),
             '差异': (f'{"+" if len(ds) > c["数量"] else ""}{len(ds) - c["数量"]}' if isinstance(c['数量'], int) else '')}
            for c, ds in groups] + [{'产品名称': f'{k}（合同外）', '合同数量': '', '实装数量': str(n), '差异': f'+{n}'}
                                     for k, n in Counter(i.get('合同项') for i in extra).items()])
    elif a.style == '增项':
        extra = [i for i in items if not contract or acceptance._key(i.get('合同项')) not in names]
        rec._sheet(result, '增项清单', ('合同项', '设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号', '安装位置', '安装日期', '备注'), extra)
    else:  # 材料
        rec._sheet(result, '材料清单', lb.COLUMNS[lb.MATERIAL], [m for m in book.rows(lb.MATERIAL)
                                                                 if not a.batch_name or m.get('安装批次') == a.batch_name])
        rec._sheet(result, '设备清单', ('合同项', '设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号', '安装位置', '安装日期', '安装批次', '备注'), items)
    suffix = (a.batch_name or '').replace('/', '_')
    name = '_'.join(filter(None, [title, '验收清单', a.style, suffix, date.today().strftime('%Y%m%d')])) + '.xlsx'
    target = a.output.expanduser().resolve() if a.output else project / name
    if target.exists() or target.suffix.lower() != '.xlsx':
        raise DeviceError(f'需要新的 .xlsx 路径，请用 -o 指定：{target}')
    print(f'{len(items)} 台 → {target}，生成文件不改变验收状态（签收后用 --confirm-date 登记）')
    plan = Plan('生成验收清单', project)
    plan.mkdir(target.parent)
    plan.write(target, xl.to_bytes(result), a.style, seen=None)
    return ui.finish(a, plan, '生成验收清单')


# ── backup ──────────────────────────────

def cmd_backup(a) -> int:
    if a.动作 == '清单':
        return backup_list(a)
    book = project_book(a, a.项目, create=False)
    return {'config': backup_config, 'versions': backup_versions, 'access': backup_access}[a.动作](a, book)


def backup_list(a) -> int:
    """项目设备清单 Excel 的备份和恢复（备份放在 历史版本/，不算有效清单）。"""
    project = ui.locate(a, a.项目)
    path = lb.the_list(project, getattr(a, 'use', None))
    if not path:
        raise DeviceError(f'{project.name} 还没有项目设备清单')
    folder = path.parent / '历史版本'
    found = sorted(folder.glob(f'{path.stem}_*.xlsx'), reverse=True) if folder.is_dir() else []
    if a.list_backups:
        print('\n'.join(str(p) for p in found) or '还没有备份')
        return 0
    if a.restore:
        source = Path(a.restore).expanduser()
        source = source if source.is_file() else folder / a.restore
        if not source.is_file():
            raise DeviceError(f'没有备份 {a.restore}；device backup {ui.quote(project)} --list 查看')
        plan = Plan(f'从备份恢复 {path.name}', project)
        plan.write(path, source.read_bytes(), f'恢复自 {source.name}')
        return ui.finish(a, plan)
    target = folder / f'{path.stem}_{date.today():%Y%m%d}-{os.getpid() % 10000:04d}{path.suffix}'
    plan = Plan(f'备份 {path.name}', project)
    plan.mkdir(folder)
    plan.copy(path, target, '备份（历史版本/ 不算有效清单）')
    return ui.finish(a, plan)


VAULT_REF = re.compile(r'^vault:\S+')


def plaintext(data: bytes) -> bool:
    """像明文配置：能按 UTF-8 解开、没有空字节、几乎全是可打印字符。加密文件和压缩包不会这样。"""
    if not data or b'\0' in data:
        return False
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return False
    return sum(c.isprintable() or c in '\r\n\t' for c in text) / len(text) > 0.95


def backup_config(a, book) -> int:
    """登记网络设备的一版配置备份：只记加密文件的引用、哈希和大小，不读取、不复制、不移动原件，也不调用 vault。"""
    if not a.设备 or not a.file:
        raise DeviceError('写法：device backup <项目> config <设备> --file <vault:名称 或 加密文件路径> [--encryption 方式]')
    ident = book.resolve(a.设备)
    ref, digest, size = a.file, '', ''
    if VAULT_REF.match(ref):
        method = a.encryption or 'vault'
    else:
        path = Path(ref).expanduser().resolve()
        if not path.is_file():
            raise DeviceError(f'找不到文件 {ref}；已放进 vault 的写 vault:<名称>')
        data = path.read_bytes()
        if plaintext(data):
            raise DeviceError(f'{path.name} 看起来是明文配置，不登记（会把账号密码留在文件里）。'
                              f'先自己加密（如 vault add {ui.quote(path)}），再用 vault:<名称> 或加密后的文件登记')
        if not a.encryption:
            raise DeviceError(f'请用 --encryption 说明这份文件怎么加密的（可选：{"、".join(lb.ENCRYPTION)}）')
        method = a.encryption
        digest, size = hashlib.sha256(data).hexdigest()[:16], str(len(data))
        ref = os.path.relpath(path, book.project) if path.is_relative_to(book.project) else str(path)
    versions = [r for r in book.rows(lb.CONFIG) if r.get('设备编号') == ident]
    if digest and any(r.get('文件哈希') == digest for r in versions):
        print(f'{ident} 已登记过内容相同的配置备份，不重复登记')
        return 0
    if any(r.get('文件引用') == ref and not digest for r in versions):
        print(f'{ident} 已登记过 {ref}，不重复登记')
        return 0
    version = a.version or f'v{len(versions) + 1}'
    if any(r.get('版本') == version for r in versions):
        raise DeviceError(f'{ident} 已有版本 {version}；换个 --version')
    book.add_row(lb.CONFIG, {'设备编号': ident, '版本': version, '备份日期': a.date or lb.today(), '文件引用': ref,
                             '加密方式': method, '文件哈希': digest, '大小': size, '备注': a.note or ''}, '配置备份')
    print(f'{ident} 配置备份 {version}：{ref}（{method}；只记引用，原件不动）')
    return ui.finish(a, ui.plan_for(book, f'登记配置备份 {ident} {version}（{book.project.name}）'), '登记')


def backup_versions(a, book) -> int:
    """查看配置备份版本和管理方式；不读取配置正文，也不显示任何密码。"""
    ident = book.resolve(a.设备) if a.设备 else None
    configs = [r for r in book.rows(lb.CONFIG) if ident is None or r.get('设备编号') == ident]
    access = [r for r in book.rows(lb.NETWORK) if ident is None or r.get('设备编号') == ident]
    if a.json:
        ui.dump({'配置备份': configs, '管理方式': access})
        return 0
    for n in access:
        print(f'{n["设备编号"]}  {n.get("IP地址") or "-"}  {n.get("管理协议") or "-"}{":" + n["管理端口"] if n.get("管理端口") else ""}'
              f'  账号 {n.get("管理账号") or "-"}  凭据 {n.get("凭据引用") or "未登记"}')
    if configs:
        print(ui.table([['设备编号', '版本', '备份日期', '加密方式', '文件引用', '哈希'],
                        *([r.get(k) or '-' for k in ('设备编号', '版本', '备份日期', '加密方式', '文件引用', '文件哈希')] for r in configs)]))
        print('恢复配置：用 vault open 等方式自己取出文件，再在设备上手工导入；device 不自动恢复，也不移动原件')
    elif not access:
        print('还没有配置备份或管理方式（device backup <项目> config|access <设备> …）')
    return 0


def backup_access(a, book) -> int:
    """登记设备的管理协议、端口、账号和凭据引用；密码不进清单，只写 vault 里的名称。"""
    if not a.设备:
        raise DeviceError('写法：device backup <项目> access <设备> --protocol SSH --account admin --credential vault:<名称>')
    ident = book.resolve(a.设备)
    values = {k: v for k, v in (('管理协议', a.protocol), ('管理端口', a.port), ('管理账号', a.account), ('凭据引用', a.credential)) if v}
    if not values:
        raise DeviceError('至少指定 --protocol、--port、--account 或 --credential 之一')
    if a.credential and not VAULT_REF.match(a.credential):
        raise DeviceError('凭据引用写成 vault:<名称>（密码本身放 vault，不写进清单）')
    if a.port and not a.port.isdigit():
        raise DeviceError(f'管理端口应为数字：{a.port}')
    if a.protocol in ('HTTP', 'Telnet'):
        print(f'提醒：{a.protocol} 是明文协议，能换 HTTPS、SSH 时尽量换')
    book.update(ident, values, '网络', '管理方式', a.note or '')
    return ui.finish(a, ui.plan_for(book, f'登记管理方式 {ident}（{book.project.name}）'), '登记')


# ── check ──────────────────────────────

def check_book(book: lb.ListBook) -> list[str]:
    out = []
    devices = book.devices()
    ids = Counter(d.get('设备编号') for d in devices)
    out += [f'设备编号 {k} 重复 {n} 次' for k, n in ids.items() if k and n > 1]
    out += [f'第 {i} 台没有设备编号（在 Excel 里新加的行请留给 device add 生成）' for i, d in enumerate(devices, 1) if not d.get('设备编号')]
    for f in lb.IDENT:
        c = Counter(d[f].lower() for d in devices if d.get(f))
        out += [f'{f} {k} 出现在 {n} 台设备上' for k, n in c.items() if n > 1]
    for d in devices:
        i = d.get('设备编号') or '?'
        if d.get('IMEI码') and not xl.imei_ok(d['IMEI码']):
            out.append(f'{i}：IMEI {d["IMEI码"]} 位数或校验位不对')
        if d.get('ICCID') and not xl.ICCID.fullmatch(d['ICCID']):
            out.append(f'{i}：ICCID {d["ICCID"]} 格式不对（换卡后请更新）')
        for f in (*lb.IDENT, 'ICCID'):
            if '?' in (d.get(f) or ''):
                out.append(f'{i}：{f} 还有看不清的字符')
        for col, allowed in lb.STATES.items():
            if d.get(col) and d[col] not in allowed:
                out.append(f'{i}：{col}「{d[col]}」不是可选值（{"、".join(allowed)}）')
        if d.get('平台状态') == '已入库' and not d.get('IMEI码'):
            out.append(f'{i}：已入库但没有 IMEI')
        if d.get('验收状态') == '已验收' and not d.get('验收日期'):
            out.append(f'{i}：已验收但没有验收日期')
        if d.get('安装状态') == '已安装' and not (d.get('安装位置') or d.get('点位编号')):
            out.append(f'{i}：已安装但没有安装位置或点位')
        if d.get('运行状态') == '已报废' and d.get('安装状态') == '已安装':
            out.append(f'{i}：已报废却仍是已安装')
    points = {p.get('点位编号'): p for p in book.rows(lb.POINT)}
    for d in devices:
        if d.get('点位编号') and d['点位编号'] not in points:
            out.append(f'{d["设备编号"]}：点位 {d["点位编号"]} 不在点位表里')
    for p in points.values():
        if p.get('当前设备') and p['当前设备'] not in ids:
            out.append(f'点位 {p.get("点位编号")}：当前设备 {p["当前设备"]} 不在清单里')
    on_point = Counter(d.get('点位编号') for d in devices if d.get('点位编号') and d.get('安装状态') == '已安装')
    out += [f'点位 {k} 上同时装着 {n} 台设备' for k, n in on_point.items() if n > 1]
    for l in book.rows(lb.PHOTO):
        if l.get('设备编号') and l['设备编号'] not in ids:
            out.append(f'照片 {l.get("照片")} 关联的设备 {l["设备编号"]} 不在清单里')
        if l.get('照片') and not (book.project / l['照片']).exists():
            out.append(f'照片 {l["照片"]} 不在了')
    waiting = sum(1 for l in book.rows(lb.PHOTO) if l.get('确认') == '待消歧')
    if waiting:
        out.append(f'{waiting} 条照片关联待消歧，要人工指定设备')
    for n in book.rows(lb.NETWORK):
        if any(lb.SECRET_VALUE.search(v or '') for v in n.values()):
            out.append(f'网络信息 {n.get("设备编号")}：疑似写了密码，原件放 vault，这里只留凭据引用')
    hand = Counter(m.get('交接记录编号') for m in book.rows(lb.MATERIAL) if m.get('交接记录编号'))
    out += [f'交接记录 {k} 登记了 {n} 次（重复领用或退回）' for k, n in hand.items() if n > 1]
    return out


def cmd_check(a) -> int:
    root = ui.root(a)
    if a.rebuild:
        print('索引已删除，重建中' if index.drop() else '还没有索引，新建中')
    entries, problems, fresh = index.refresh(root)
    chosen = [ui.locate(a, p) for p in a.projects] if a.projects else co.all_projects(root)
    report: dict[str, list[str]] = {}
    for project in chosen:
        issues = []
        try:
            path = lb.the_list(project)
            if path and legacy.is_old_list(path):
                issues.append(f'{path.name} 是旧格式，先 device adopt')
            elif path:
                issues += check_book(lb.ListBook.open(project, path, create=False))
        except DeviceError as e:
            issues.append(str(e).splitlines()[0])
        if issues:
            report[f'{project.parent.parent.name}/{project.name}'] = issues
    cross = index.conflicts(entries) if not a.projects else [c for c in index.conflicts(entries) if any(p.name in c for p in chosen)]
    if a.json:
        ui.dump({'项目': report, '跨项目': cross, '索引重读': fresh})
    else:
        for name, issues in report.items():
            print(name)
            for i in issues:
                print(f'  {i}')
        for c in cross:
            print(f'跨项目：{c}（同名不自动配对，人工核对）')
        print(f'检查了 {len(chosen)} 个项目（索引重读 {fresh} 份清单），{len(report)} 个有待处理事项' + (f'，跨项目冲突 {len(cross)} 条' if cross else ''))
    return 1 if report or cross else 0


# ── ledger ──────────────────────────────

def _companies(a) -> list[Path]:
    found = co.companies(ui.root(a))
    if a.company:
        found = [c for c in found if a.company in (c.name, str(c))]
        if not found:
            raise DeviceError(f'没有公司「{a.company}」')
    return found


def collect_companies(a, companies: list[Path]) -> int:
    plans = [lg.plan_collect(c) for c in companies if co.ledger_of(c)]
    if not plans:
        print('没有带公司台账的公司')
        return 0
    blocked = False
    for c in plans:
        print(f'{c.company.name}：{c.ledger.name}')
        if not c.projects and not c.problems:
            print('  还没有项目设备清单里有设备的项目')
        for p in c.projects:
            print(f'  {p.folder.name}「{p.title}」：清单 {len(p.devices)} 台，新增 {p.new}，更新 {len({x.split(" ", 1)[0] for x in p.changed})}')
            for line in p.changed[:8]:
                print(f'    · {line}')
            if len(p.changed) > 8:
                print(f'    · ……共 {len(p.changed)} 处')
            if p.absent:
                print(f'    ! 台账里有、清单里没有 {len(p.absent)} 台（不删，你来定）：{"、".join(p.absent[:5])}' + ('……' if len(p.absent) > 5 else ''))
        for problem in c.problems:
            print(f'  ✗ {problem}')
        blocked = blocked or bool(c.problems)
    if blocked:
        print('有冲突，先在项目清单或台账里改好再汇总；什么都没写')
        return 1
    todo = [c for c in plans if c.changes]
    if not todo:
        print('台账和各项目清单一致，没有要写的')
        return 0
    out = []
    for c in todo:
        target = co.next_version(c.ledger)
        if target.exists():
            raise DeviceError(f'已经有 {target.name}，先核对是谁写的（project 也会写台账）')
        plan = Plan(f'汇总到台账 {target.name}', c.company)
        plan.write(target, lg.write_collect(c), f'台账下一版，基准 {c.ledger.name}，原版不动', seen=None)
        plan.guards.append(lg.guard(c))
        out.append(plan)
    return ui.finish(a, out, '写台账下一版')


def cmd_ledger(a) -> int:
    if a.动作 == 'collect':
        return collect_companies(a, _companies(a))
    if a.动作 == 'split':
        plans = [lg.plan_split(c) for c in _companies(a) if co.ledger_of(c)]
        out = []
        for s in plans:
            if not (s.lists or s.kept or s.orphans):
                continue
            print(f'{s.ledger.parent.parent.name}：{s.ledger.name}')
            for name in s.kept:
                print(f'  · {name} 已有填过的清单，不动')
            for title, n in s.orphans.items():
                print(f'  ! 台账里「{title}」{n} 台找不到项目文件夹（项目表没登记或项目文件夹列空着），留在台账')
            for folder, devices in s.lists:
                existing = lb.the_list(folder)
                if existing and legacy.is_old_list(existing):
                    print(f'  ! {folder.name} 有空的旧格式清单，先 device adopt')
                    continue
                book = lb.ListBook.open(folder, existing)
                for d in devices:
                    values, _ = legacy.to_new(d, '公司台账')
                    if book.match(values)[0] is None:
                        book.add_device(values, f'从台账 {s.ledger.name} 拆分')
                out.append(ui.plan_for(book, f'拆分台账到 {folder.name}（{len(devices)} 台）'))
        if not out:
            print('没有要拆的')
            return 0
        print('公司台账不动；以后改设备在项目清单里改，再 device ledger collect')
        return ui.finish(a, out, '写')
    # export：独立汇总
    projects = [p for c in _companies(a) for p in co.projects(c)]
    data, count, skipped = lg.summary(projects)
    for s in skipped:
        print(f'  · 跳过 {s}')
    if a.output:
        target = a.output.expanduser().resolve()
    else:
        target = paths.output_dir('device-汇总') / f'设备汇总_{a.company or "全部"}_{date.today():%Y%m%d}.xlsx'
        n = 2
        while target.exists():
            target = target.with_name(f'{target.stem.split("_v")[0]}_v{n}.xlsx')
            n += 1
    if target.exists() or target.suffix.lower() != '.xlsx':
        raise DeviceError(f'请指定一个尚不存在的 .xlsx 输出文件：{target}')
    print(f'{count} 台设备 → {target}（独立汇总，不改公司台账）')
    plan = Plan('导出设备汇总', target.parent)
    plan.mkdir(target.parent)
    plan.write(target, data, '独立汇总', seen=None)
    return ui.finish(a, plan, '生成')


# ── adopt ──────────────────────────────

def adopt_project(a, project: Path, register: co.Register, ledger_rows: list[dict]) -> tuple[Plan | None, list[str]]:
    """一个项目的接管计划和报告。重复运行不会多出设备、照片关联。"""
    report = []
    found = lb.where(project)
    given = getattr(a, 'use', None)
    if len(found) > 1 and not given:
        raise DeviceError(f'{project.name} 有 {len(found)} 份有效清单，先确认用哪份（--use <路径>）：' + '、'.join(str(p) for p in found))
    path = given.expanduser().resolve() if given else (found[0] if found else None)
    old = None
    plan_moves = []
    if path and legacy.is_old_list(path):
        old = legacy.read_old_list(path)
        book = lb.ListBook(project / lb.NAME if path.parent == project else path, project, lb.template(), None, True)
        book.path = path
        report.append(f'旧格式清单 {path.relative_to(project)}：{len(old["devices"])} 台，合同 {len(old["contract"])} 项（原文件移到 历史版本/）')
        stamp = date.today().strftime('%Y%m%d')
        plan_moves.append((path, path.parent / '历史版本' / f'{path.stem}_旧格式_{stamp}{path.suffix}'))
    else:
        book = lb.ListBook.open(project, path)
        if path:
            report.append(f'新格式清单 {path.relative_to(project)}：{len(book.devices())} 台')
    added = matched = 0
    unmatched, clashes = [], []

    def take(values, photos_by_role, why, base):
        nonlocal added, matched
        ident, problem = book.match(values)
        if problem:
            clashes.append(f'{xl.device_key(values) or values.get("设备类型")}：{"；".join(problem)}')
            return None
        if ident is None:
            if not any(values.get(f) for f in lb.IDENT) and not values.get('旧识别键'):
                unmatched.append(f'{values.get("设备类型") or values.get("合同项") or "无名设备"}（没有任何标识，没登记，请人工补）')
                return None
            ident = book.add_device(values, why)
            added += 1
        else:
            matched += 1
            fill = {k: v for k, v in values.items() if v and not book.full(ident).get(k) and k not in lb.STATES}
            if fill:
                book.update(ident, fill, '接管', '补字段', why)
        for role, value in photos_by_role.items():
            for photo in str(value).split('、'):
                if photo:
                    rel = photo if not os.path.isabs(photo) else os.path.relpath(photo, project)
                    book.link_photo(rel, ident, role, '已确认', base)
        return ident

    if old:
        for d in old['devices']:
            values, photos_by_role = legacy.to_new(d)
            take(values, photos_by_role, '接管旧清单', '旧清单')
        for r in old['contract']:
            if r.get('产品名称') and not any(c.get('产品名称') == r['产品名称'] for c in book.rows(lb.CONTRACT)):
                book.add_row(lb.CONTRACT, {k: v for k, v in r.items() if k in lb.COLUMNS[lb.CONTRACT]}, '接管旧清单')
        for r in old['batches']:
            if r.get('批次') and not book.table(lb.BATCH).find('批次', r['批次']):
                book.add_row(lb.BATCH, {k: v for k, v in r.items() if k in lb.COLUMNS[lb.BATCH]}, '接管旧清单')
        for r in old['changes']:
            book.log(r.get('设备', ''), '迁移', '旧变更记录', r.get('字段', ''), r.get('原值', ''), r.get('新值', ''),
                     f'{r.get("日期", "")} {r.get("批次", "")}'.strip())
    for rpath in sorted(project.rglob(rec.NAME)):
        if paths.skipped(rpath.relative_to(project)):
            continue
        rows, state, info = rec.load(rpath.parent)
        label = info.get('批次') or rpath.parent.name
        source_dir = os.path.relpath(rpath.parent, project)
        taken = 0
        for r in rows:
            if r.get(rec.STATUS) not in (rec.OK, rec.SKIP) or rec.blocked(r):
                if r.get(rec.STATUS) not in (rec.OK, rec.SKIP):
                    continue
                unmatched.append(f'{rec.device_label(r)}（{label}）：标识冲突未核实，没登记')
                continue
            values = {k: v for k, v in r.items() if v and (k in lb.COLUMNS[lb.DEVICE] or k in lb.COLUMNS[lb.PLATFORM])
                      and k not in lb.STATES and k != '设备编号'}
            values.update({'安装批次': label, '来源目录': source_dir, '平台状态': '已入库' if r[rec.STATUS] == rec.OK else '无需入库',
                           '安装状态': '已安装' if r.get('安装位置') else '待安装', '运行状态': '在用' if r.get('安装位置') else '备用'})
            if not any(values.get(f) for f in lb.IDENT):
                values['旧识别键'] = f'记录 {r["记录号"]}@{source_dir}'
            ident = take(values, {}, f'接管安装批次 {label}', '安装记录')
            if ident:
                taken += 1
                for l in state['links']:
                    if l['记录号'] == r['记录号'] and l['确认'] != '已排除':
                        book.link_photo(os.path.relpath(rpath.parent / l['照片'], project), ident, l['角色'],
                                        '已确认' if l['确认'] in ('已确认', '已识别') else l['确认'], l['依据'], 安装批次=label)
        waiting = [r for r in rows if r.get(rec.STATUS) in (rec.WAIT, rec.FAILED)]
        report.append(f'安装记录 {source_dir}：登记 {taken} 台，未确认入库 {len(waiting)} 台（留在安装记录）')
        if taken and not book.table(lb.BATCH).find('批次', label):
            book.add_row(lb.BATCH, {'批次': label, '来源目录': source_dir, '登记日期': lb.today(), '设备数': str(taken)}, '接管')
    if getattr(a, 'pending', None):
        source, updates, skipped, _ = legacy.incoming(a.pending.expanduser())
        for _, values in updates:
            v = {k: xl.text(x) for k, x in values.items() if x and k in (*lb.COLUMNS[lb.DEVICE], *lb.COLUMNS[lb.PLATFORM])}
            take({**v, '平台状态': '已入库' if v.get('IMEI码') else '无需入库', '安装状态': '已安装' if v.get('安装位置') else '待安装'},
                 {}, f'接管{source}', source)
        report.append(f'{source} {a.pending.name}：{len(updates)} 行已确认，{skipped} 行未确认不回填')
    for d in ledger_rows:
        values, _ = legacy.to_new(d, '公司台账')
        values.pop('平台状态', None)
        take(values, {}, '从公司台账拆分', '台账')
    if ledger_rows:
        report.append(f'公司台账：本项目 {len(ledger_rows)} 台')
    overview = co.overview_devices(project)
    if overview:
        names = {(d.get('设备序列号') or ''): d for d in book.devices() if d.get('设备序列号')}
        only = [o for o in overview if o.get('序列号') and o['序列号'] not in names]
        report.append(f'项目概览.md 登记 {len(overview)} 项（只读对比，不改概览）'
                      + (f'；清单里没有的序列号：{"、".join(o["序列号"] for o in only[:5])}' if only else ''))
    report.append(f'新增 {added} 台，已有 {matched} 台')
    report += [f'冲突（没合并）：{c}' for c in clashes]
    report += [f'未登记：{u}' for u in unmatched]
    if not book.changes and not plan_moves:
        return None, report
    plan = Plan(f'接管 {project.name}', project)
    plan.ref = journal.new_id()
    data = book.save(plan.ref)
    plan.details += book.changes[:50] + (['……'] if len(book.changes) > 50 else [])
    for src, dst in plan_moves:
        plan.mkdir(dst.parent)
        plan.move(src, dst, '旧格式清单留底')
        plan.write(src, data, '新格式清单', seen=None)
    if not plan_moves:
        if book.fresh:
            plan.write(book.path, data, '新建项目设备清单', seen=None)
        else:
            plan.write(book.path, data, '', seen=book.seen)
    return plan, report


def cmd_adopt(a) -> int:
    if not a.projects and not a.all:
        rows = []
        for project in co.all_projects(ui.root(a)):
            found = lb.where(project)
            batches = [p for p in project.rglob(rec.NAME) if not paths.skipped(p.relative_to(project))]
            state = '多份清单' if len(found) > 1 else '旧格式' if found and legacy.is_old_list(found[0]) else '已接管' if found else '无清单'
            if state != '已接管' or batches:
                rows.append([project.parent.parent.name, project.name, state, str(len(batches))])
        if not rows:
            print('没有要接管的项目')
            return 0
        print(ui.table([['公司', '项目', '清单', '安装记录'], *rows]))
        print('\n接管：device adopt <项目…>（先预览）；全部加 --all')
        return 0
    projects = co.all_projects(ui.root(a)) if a.all else [ui.locate(a, p) for p in a.projects]
    plans, conflicts = [], False
    for project in projects:
        ledger_rows = []
        if a.from_ledger and (owner := paths.company_of(project)) and (ledger := co.ledger_of(owner)):
            reg = co.register(ledger)
            title = (reg.row(project) or {}).get('项目名称')
            if title:
                split = lg.plan_split(owner)
                ledger_rows = next((ds for f, ds in split.lists if f == project), [])
        try:
            plan, report = adopt_project(a, project, None, ledger_rows)
        except DeviceError as e:
            print(f'{project.name}\n  ✗ {e}')
            conflicts = True
            continue
        print(project.name)
        for line in report:
            print(f'  {line}')
        conflicts = conflicts or any(line.startswith('冲突') for line in report)
        if plan:
            plans.append(plan)
    if not plans:
        print('没有要写的（重复运行不会多出设备）')
        return 1 if conflicts else 0
    code = ui.finish(a, plans, '接管')
    return 1 if conflicts and code == 0 else code


# ── config / history / undo ──────────────────────────────

def cmd_config(a) -> int:
    project = ui.locate(a, a.目录) if a.目录 else None
    scope = rules.scope_key(project, a.company)
    if not a.set:
        raw = rules.load_raw()
        print(f'设置文件  {journal.paths.config_file()}{"" if journal.paths.config_file().is_file() else "（还没有）"}')
        print(f'规则范围  {scope}')
        for k, v in raw.get(scope, {}).items():
            print(f'  {k} = {v}')
        if project:
            print('合并后（项目 > 公司 > 全局）：')
            for k, v in rules.settings(project).items():
                print(f'  {k} = {v}')
        print('用 --set 键=值 设置，值留空为移除，例如 --set 平台项目=测试 或 --set 位置.天面=屋顶')
        return 0
    pairs_ = [(k, v) for k, v in pairs(a.set).items()]
    if any(k == '模板' and v for k, v in pairs_):
        platform.template_info(Path(dict(pairs_)['模板']).expanduser().resolve())
    raw, layer = rules.updated(scope, pairs_)
    import json

    path = journal.paths.config_file()
    plan = Plan('修改设备规则', path.parent)
    plan.mkdir(path.parent)
    plan.details.append(f'{scope}：' + '，'.join(f'{k}={v}' for k, v in layer.items()))
    plan.write(path, json.dumps(raw, ensure_ascii=False, indent=2).encode())
    return ui.finish(a, plan, '保存规则')


def cmd_history(a) -> int:
    ops = journal.operations(a.项目 or '')[: a.limit]
    if a.json:
        ui.dump(ops)
        return 0
    for o in ops:
        print(f'{o["id"]}  {ui.pad(o["status"], 8)}{o["title"]}')
        if a.项目 or a.steps:
            for line in o.get('details', [])[:30]:
                print(f'    {line}')
            for s in o['steps']:
                print(f'    {journal.Step(**{k: s[k] for k in ("kind", "path", "source", "note", "before")}).line()}' if s['kind'] != 'external'
                      else f'    外部命令 {s["path"]}（{s["note"]}，由它自己撤销）')
    if not ops:
        print('还没有操作记录')
    return 0


def cmd_undo(a) -> int:
    op = journal.find(a.编号 or '')
    why = journal.conflicts(op)
    if a.json:
        done = a.yes and not a.dry_run and not why
        if done:
            journal.undo(op)
        ui.dump({'编号': op['id'], '操作': op['title'], '冲突': why, '已撤销': done})
        return 2 if why else 0 if done else ui.stopped(a)
    print(f'撤销 {op["id"]}  {op["title"]}')
    for s in reversed(op['steps']):
        if s['kind'] != 'external':
            print(f'  退回 {journal.Step(**{k: s[k] for k in ("kind", "path", "source", "note", "before")}).line()}')
    if why:
        raise DeviceError('不能撤销：\n  ' + '\n  '.join(why))
    if not ui.go(a, '撤销'):
        return ui.stopped(a)
    journal.undo(op)
    print('✓ 已撤销')
    return 0


# ── platform ──────────────────────────────

ORIGINS = {'photos': (('output', '-o'), ('draft', '--draft'), ('模板', '第二个位置参数')),
           'ledger': (('project', '--project'), ('template', '--template'), ('project_name', '--project-name'), ('batch_name', '--batch-name'),
                      ('set', '--set'), ('device', '--device'), ('model', '--model'), ('from_read', '--from-read'), ('refresh', '--refresh'),
                      ('overwrite', '--overwrite'), ('new_version', '--new-version'), ('ready', '--ready'), ('pending', '--pending')),
           'list': (('model', '--model'), ('from_read', '--from-read'), ('refresh', '--refresh'), ('overwrite', '--overwrite'),
                    ('new_version', '--new-version'), ('set', '--set'), ('batch_name', '--batch-name'))}


def cmd_platform(a) -> int:
    return {'export': platform_export, 'import': platform_import, 'points': platform_points}[a.动作](a)


def platform_export(a) -> int:
    source = a.来源
    at = Path(source).expanduser().resolve() if source else None
    origin = a.origin or (('list' if lb.where(at) and not (at / rec.NAME).is_file() else 'photos') if at and at.is_dir()
                          else 'ledger' if source else '')
    if not origin:
        raise DeviceError('还要说明根据什么生成：--from photos <照片目录>、--from list <项目> 或 --from ledger')
    if wrong := [flag for dest, flag in ORIGINS[origin] if getattr(a, dest, None)]:
        raise DeviceError(f'--from {origin} 用不上 {"、".join(wrong)}')
    if origin == 'photos':
        if not source:
            raise DeviceError('还要输入 <照片目录>')
        a.目录 = Path(source)
        return batchflow.records_flow(a, export=True)
    if origin == 'list':
        return export_list(a)
    ledgers = [l for c in co.companies(ui.root(a)) if (l := co.ledger_of(c))] if not source else []
    ledger = Path(source).expanduser().resolve() if source else _one('台账', ledgers)
    template = a.模板.expanduser().resolve() if a.模板 else _one('入库模板（平台原模板或以前导出的入库表）',
                                                                [p for p in ledger.parent.glob('*入库*.xls*') if not paths.skipped(Path(p.name))])
    target = (a.output.expanduser().resolve() if a.output else ledger.with_name(f'设备批量入库表_{date.today():%Y%m%d}.xlsx'))
    if target.suffix.lower() != '.xlsx' or target.exists():
        raise DeviceError(f'输出要是还没有的 .xlsx 文件：{target.name}')
    book, count, no_imei = lg.export(ledger, template, a.draft)
    print(f'{count} 台设备 → {target.parent.name}/{target.name}')
    if no_imei:
        print(f'  · 跳过 {len(no_imei)} 台没有 IMEI 的设备（平台按 IMEI 入库）：{"、".join(no_imei)}')
    plan = Plan('台账生成入库表', ledger.parent)
    plan.write(target, xl.save_book(book), '入库表', seen=None)
    return ui.finish(a, plan, '生成')


def _one(what, found):
    if len(found) == 1:
        print(f'{what}：{found[0].parent.parent.name}/{found[0].name}（自动找到）')
        return found[0]
    if not found:
        raise DeviceError(f'没找到{what}，在命令后面写上它的路径')
    raise DeviceError(f'找到 {len(found)} 份{what}，在命令后面写上用哪份：\n' + '\n'.join(f'  {p}' for p in found[:5]))


def export_list(a) -> int:
    """项目清单 → 入库表：默认只取待入库和入库失败的；生成不改变平台状态。"""
    book = project_book(a, a.来源, create=False)
    template = platform.find_template(book.project, a.template or a.模板)
    options = platform.template_info(template)
    names = options.get(platform.PROJECT, [])
    platform_name = a.project_name or rules.settings(book.project).get('平台项目', '')
    rows, skipped = [], []
    wanted = {book.resolve(x) for x in a.device or []}
    for d in book.devices():
        full = book.full(d['设备编号'])
        if wanted and d['设备编号'] not in wanted:
            continue
        if d.get('平台状态') in ('已入库', '无需入库') and not wanted:
            continue
        if not xl.imei_ok(full.get('IMEI码')):
            skipped.append(f'{d["设备编号"]}（没有有效 IMEI）')
            continue
        item = {**{f: full.get(f, '') for _, f in xl.FIELDS}, platform.PROJECT: full.get(platform.PROJECT) or platform_name}
        if names and item[platform.PROJECT] not in names:
            item[platform.PROJECT] = ''
        blanks = [f for _, f in xl.REQUIRED if not item.get(f)]
        if blanks:
            print(f'  {d["设备编号"]} 待补：{"、".join(blanks)}')
            if a.ready or not a.draft:
                skipped.append(f'{d["设备编号"]}（缺 {"、".join(blanks)}）')
                continue
        rows.append(item)
    for s in skipped:
        print(f'  · 跳过 {s}')
    if not rows or len(rows) >= xl.LAST_ROW:
        raise DeviceError('导出数量应为 1 至 2000 台（缺必填项的默认不导出，要草稿加 --draft）')
    target = a.output.expanduser().resolve() if a.output else book.project / f'设备批量入库表_{date.today():%Y%m%d}.xlsx'
    if target.exists() or target.suffix.lower() != '.xlsx':
        raise DeviceError(f'需要新的 .xlsx 路径，请用 -o 指定：{target}')
    print(f'{len(rows)} 台 → {target}；生成文件不改变平台状态，上传后用 device platform import {ui.quote(target)} --success/--failed/--result 登记')
    plan = Plan('清单生成入库表', book.project)
    plan.mkdir(target.parent)
    plan.write(target, platform.payload(template, rows), '入库表', seen=None)
    return ui.finish(a, plan, '生成')


def platform_import(a) -> int:
    if not a.来源:
        raise DeviceError('还要输入 <来源>：照片目录、入库表或待确认清单')
    source = a.来源.expanduser().resolve()
    if source.name == platform.NAME and (source.parent / rec.NAME).is_file():
        source = source.parent
    if source.is_dir() or source.name == rec.NAME:
        a.来源 = source
        return batchflow.register(a)
    flags = a.all_success or a.success or a.failed or a.result
    if flags:
        return results_into_list(a, source)
    return data_import(a, source)


def results_into_list(a, sheet_path: Path) -> int:
    """入库表上传后，按成功、失败清单或结果表改项目清单的平台状态；--all-success 只认这份入库表里的设备。"""
    project = ui.locate(a, str(a.project)) if a.project else paths.project_of(sheet_path)
    if project is None:
        raise DeviceError('认不出这份入库表是哪个项目的，加 --project <项目>')
    book = project_book(a, project, create=False)
    in_sheet = {v['IMEI码'] for _, v in platform.platform_records(xl.read_book(sheet_path)) if v.get('IMEI码')}
    success, failed = set(a.success or []), set(a.failed or [])
    if a.result:
        ok, bad = platform.result_table(a.result.expanduser())
        success |= ok
        failed |= bad
    if a.all_success:
        success |= in_sheet
    if success & failed:
        raise DeviceError('同一编号同时标了成功和失败：' + '、'.join(sorted(success & failed)))
    if other := (success | failed) - in_sheet:
        raise DeviceError('这些编号不在这份入库表里（跨批次的结果不收）：' + '、'.join(sorted(other)))
    for imei in sorted(success | failed):
        ident = book.resolve(imei)
        state = '已入库' if imei in success else '入库失败'
        changed = book.update(ident, {'平台状态': state, **({'入库日期': lb.today()} if state == '已入库' else {})}, '平台', '入库结果', sheet_path.name)
        if not changed:
            print(f'  {ident} 已经是{state}')
    print(f'成功 {len(success)} 台，失败 {len(failed)} 台，这份表里其余 {len(in_sheet - success - failed)} 台不变')
    code = ui.finish(a, ui.plan_for(book, f'登记入库结果（{book.project.name}）'), '登记')
    if code == 0 and a.done and getattr(a, 'sync', False) and paths.company_of(book.project):
        return collect_companies(a, [paths.company_of(book.project)])
    return code


def data_import(a, source: Path) -> int:
    """旧用法：入库表或待确认清单按标识写进各项目清单；这批设备的项目都没有清单时写台账下一版。"""
    name, updates, skipped, _ = legacy.incoming(source)
    if not updates:
        raise DeviceError(f'{name}没有可回填的设备' + (f'（{skipped} 行还没标「确认」）' if skipped else ''))
    if a.模板:  # 指定了台账：只在它所属公司里找项目清单；台账不在 <公司>/01_客户项目/ 下时直接回填台账
        given = Path(a.模板).expanduser().resolve()
        companies = [given.parent.parent] if given.parent.name == paths.CLIENTS else []
    else:
        companies = co.companies(ui.root(a))
    owners, by_title = {}, {}
    for c in companies:
        reg = co.register(co.ledger_of(c))
        for folder in co.projects(c):
            path = lb.the_list(folder)
            row = reg.row(folder)
            if path and row and row.get('项目名称'):
                by_title.setdefault(row['项目名称'], []).append(folder)
            if path and not legacy.is_old_list(path):
                for d in lb.ListBook.open(folder, path, create=False).devices():
                    for f in lb.IDENT:
                        if d.get(f):
                            owners[d[f].lower()] = folder
    plans: dict[Path, lb.ListBook] = {}
    homeless = []
    for _, values in updates:
        key = xl.device_key(values)
        folder = next((owners[str(values[f]).lower()] for f in lb.IDENT if values.get(f) and str(values[f]).lower() in owners), None)
        if folder is None:
            cands = by_title.get(values.get('项目名称') or '', [])
            if len(cands) == 1:
                folder = cands[0]
            else:
                homeless.append(f'{key}（{"项目名称对应多家公司" if cands else values.get("项目名称") or "不知道是哪个项目的"}）')
                continue
        path = lb.the_list(folder)
        if path and legacy.is_old_list(path):
            raise DeviceError(f'{folder.name} 的清单还是旧格式，先 device adopt')
        book = plans.setdefault(folder, lb.ListBook.open(folder, path))
        v = {k: xl.text(x) for k, x in values.items() if x and (k in lb.COLUMNS[lb.DEVICE] or k in lb.COLUMNS[lb.PLATFORM])}
        ident, why = book.match(v)
        if why:
            raise DeviceError(f'{key}：{"；".join(why)}')
        if ident is None:
            book.add_device({**v, '安装状态': '已安装' if v.get('安装位置') else '待安装'}, f'从{name}回填')
        else:
            book.update(ident, v, '平台', f'从{name}回填', source.name)
    if plans and homeless:
        for h in homeless:
            print(f'  ✗ {h}：项目还没有项目设备清单')
        raise DeviceError('这批设备有的项目有设备清单、有的没有：先给所有项目建清单（device adopt 或 device ledger split），再回填')
    if skipped:
        print(f'  · {skipped} 行没标「确认」，不回填')
    if plans:
        return ui.finish(a, [ui.plan_for(b, f'回填{name}到 {f.name}') for f, b in plans.items()], '写')
    ledgers = [l for c in companies if (l := co.ledger_of(c))]
    ledger = Path(a.模板).expanduser().resolve() if a.模板 else _one('台账', ledgers)
    book, result = lg.restore(ledger, source)
    target = a.output.expanduser().resolve() if a.output else co.next_version(ledger)
    if target.exists() or target.suffix.lower() != '.xlsx':
        raise DeviceError(f'输出要是还没有的 .xlsx 文件：{target.name}')
    print(f'从{result["来源"]}回填 {result["设备"]} 台设备（新增 {result["新增"]} 台）→ {target.name}'
          + (f'；{result["未确认"]} 行没标「确认」，不回填' if result['未确认'] else ''))
    plan = Plan(f'回填台账 {target.name}', ledger.parent)
    plan.write(target, xl.save_book(book, metadata_source=ledger), '台账下一版，原台账不动', seen=None)
    base = journal.file_hash(ledger)

    def still():
        if journal.file_hash(ledger) != base:
            raise DeviceError('台账在预览之后被改过，已停止；重新运行')
    plan.guards.append(still)
    return ui.finish(a, plan, '写台账下一版')


def platform_points(a) -> int:
    from . import points

    if a.list_hosts:
        print(points.rules_table())
        return 0
    if not (a.来源 and a.模板 and a.host):
        raise DeviceError('需要 点位表、模版 和 --host；--list 看可选的主机规则')
    source = a.来源.expanduser().resolve()
    result = points.convert(source, a.host, a.keep_missing)
    if a.host_no:
        other = sorted({r[5] for r in result.rows if r[5] != a.host_no})
        if other:
            raise DeviceError(f'点位表的控制器地址是 {"、".join(other)}，与 --host-no {a.host_no}（平台消控室向导第 3 步填的主机号）不一致；先核对')
    book = points.fill(a.模板.expanduser().resolve(), result.rows)
    print(f'{len(result.rows)} 点可导入，缺注释 {len(result.missing)} 点，跳过未定义 {result.skipped} 点')
    name = f'{source.stem}_点位导入.xlsx'
    target = a.output.expanduser().resolve() if a.output else paths.output_dir('device-points') / name
    if target.suffix.lower() != '.xlsx' or target.exists():
        raise DeviceError(f'请指定一个尚不存在的 .xlsx 输出文件：{target.name}')
    missing = target.with_name(f'{target.stem}_缺注释.xlsx') if result.missing else None
    if missing and missing.exists():
        raise DeviceError(f'请指定一个尚不存在的 .xlsx 输出文件：{missing.name}')
    print(f'→ {target}' + (f'，缺注释的 → {missing.name}' if missing else ''))
    host = points.HOSTS[a.host]
    lines = Counter((r[3], r[6]) for r in result.rows)
    print(f'导入 {len(result.rows)} 点（总线 {sum(n for (l, _), n in lines.items() if l == points.BUS)}，'
          f'多线 {sum(n for (l, _), n in lines.items() if l == points.MULTI)}，可控 {sum(n for (_, c), n in lines.items() if c == "是")}）')
    print(f'跳过未定义 {result.skipped} 点')
    if result.missing:
        done = f'已导入，安装位置写「{points.PENDING_PLACE}」' if a.keep_missing else '没导入（要导入加 --keep-missing）'
        print(f'缺注释 {len(result.missing)} 点，{done}；清单 → {missing}')
    if result.unplaced:
        print(f'认不出楼层、位置照抄注释 {len(result.unplaced)} 条：{"、".join(sorted(set(result.unplaced)))}')
    print(f'编码：{host["id"]}，{host["rule"]}，例 {result.rows[0][4] if result.rows else host["example"]}')
    print('是否可控按设备类型填写，请对照现场授权核对')
    if host['status'] != '已验证':
        print(f'这条规则{host["status"]}：先挑几行试导，平台核对无误再全量导入，并把 points.toml 里的 status 改成「已验证」')
    plan = Plan('转换消防主机点位表', target.parent)
    plan.mkdir(target.parent)
    plan.write(target, xl.to_bytes(book), '点位导入表', seen=None)
    if missing:
        plan.write(missing, xl.to_bytes(points.missing_book(result)), '缺注释清单', seen=None)
    return ui.finish(a, plan, '生成')
