"""设备安装记录.xlsx：一个照片目录一份，是安装批次的工作底稿（正式设备在项目设备清单里）。

  设备记录   一行一台：识别出的字段，人工可在 Excel 里改；隐藏的记录号把行和照片读数连起来
  照片关联   一张照片一个角色一台设备一行；确认列改成「已确认」后重读不覆盖，「待消歧」要人工填记录号
  本批信息   项目、批次、平台项目
  _记录      隐藏：每张照片的哈希和读数缓存、上次读出的值（三方合并用）、上次导出

重读时只读新增或改过的照片；人工改过的字段、确认过的照片关联保留。原照片不动。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import DeviceError, paths, photos, xl

NAME = '设备安装记录.xlsx'
STATUS = '入库状态'
OK, SKIP, FAILED, WAIT = '已入库', '无需入库', '入库失败', '待入库'
PROJECT = '所属项目（设备侧）'
PHOTO_FIELDS = ('铭牌照片', '近景照片', '全景照片')
LEGACY_PHOTO = '现场照片'  # 旧安装记录的近景列
FIELDS = ('安装位置', '安装日期', '设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号', 'ICCID', 'MAC地址',
          '设备模型（设备侧）', PROJECT, '合同项', '资产编号', STATUS, *PHOTO_FIELDS, '待核对',
          *(f for _, f in xl.FIELDS[6:] if f not in ('设备序列号', 'ICCID')), '备注', '记录号')
OLD_REQUIRED = set(FIELDS) - {'MAC地址', '近景照片', '全景照片'} | {LEGACY_PHOTO}
REQUIRED = [f for _, f in xl.REQUIRED]
IDENT = ('IMEI码', '设备序列号', '资产编号', 'MAC地址', '条码编号')
LINK_HEAD = ('照片', '角色', '记录号', '确认', '依据', '水印原文', '拍摄时间', 'GPS（参考）', '项目名称', '识别备注', '读图渠道')
NEAR_MINUTES = 120  # 近景和铭牌的拍摄时间相差多少分钟内才推测是同一台
CLASH = '标识冲突'  # 待核对里有这几个字的行，核实（删掉这条说明）前不导出、不登记
SUSPECT = '待人工确认'  # 本地识别出的疑似编号、或与本地识别不一致的读数，同样核实后才导出


def empty_state() -> dict:
    return {'photos': {}, 'base': {}, 'export': {}, 'links': []}


def context(path: Path, explicit: Path | None = None) -> tuple[Path, Path]:
    """(项目, 照片目录)。外部目录用 --project 指定项目；照片属于别的项目时拒绝。"""
    folder = path.expanduser().resolve()
    if folder.is_file() and folder.name == NAME:
        folder = folder.parent
    if not folder.is_dir():
        raise DeviceError(f'找不到目录：{folder}')
    project = paths.project_of(folder)
    if explicit:
        explicit = explicit.expanduser().resolve()
        if not explicit.is_dir():
            raise DeviceError(f'找不到项目：{explicit}')
        if project and project != explicit:
            raise DeviceError(f'照片属于 {project}，与 --project 指定的 {explicit} 不同')
        project = explicit
    elif project is None:
        project = folder.parent if folder.name == photos.PHOTO_DIR else folder
    if folder == project and not (folder / NAME).exists() and (folder / photos.PHOTO_DIR).is_dir():
        folder /= photos.PHOTO_DIR
    return project, folder


def table(sheet):
    keys = [c.value for c in sheet[1]]
    for row in sheet.iter_rows(min_row=2, values_only=True):
        if any(v is not None for v in row):
            yield {k: xl.text(v) for k, v in zip(keys, row) if k}


def load(folder: Path) -> tuple[list[dict], dict, dict]:
    """(设备行, 隐藏状态, 本批信息)。旧版安装记录（现场照片列、无照片角色）也能读。"""
    path = folder / NAME
    if not path.exists():
        return [], empty_state(), {}
    book = xl.read_book(path)
    sheet = book['设备记录']
    head = set(xl.headers(sheet, 1))
    if not (set(FIELDS) <= head or OLD_REQUIRED <= head):
        raise DeviceError('安装记录缺列，请恢复原表头')
    rows = list(table(sheet))
    info = {r['项目']: r['值'] for r in table(book['本批信息'])}
    state = {**empty_state(), **json.loads(''.join(r[0] for r in book['_记录'].values))}
    ids = [r['记录号'] for r in rows if r.get('记录号')]
    if len(ids) != len(set(ids)):
        raise DeviceError('记录号重复，新增行请留空记录号')
    for i, row in enumerate(rows):
        if LEGACY_PHOTO in row:
            near = row.pop(LEGACY_PHOTO)
            row['近景照片'] = '、'.join(filter(None, [row.get('近景照片'), near]))
        row.setdefault('MAC地址', '')
        row.setdefault('全景照片', '')
        if not row.get('记录号'):
            row['记录号'] = f'manual-{i}-{len(ids)}'
        if not row.get(STATUS):
            row[STATUS] = WAIT
    if '照片关联' in book.sheetnames and '角色' in xl.headers(book['照片关联'], 1):
        manual = [r for r in table(book['照片关联']) if r.get('确认') == '已确认' or (r.get('确认') == '待消歧' and r.get('记录号'))]
        known = {(l['照片'], l['记录号'], l['角色']) for l in state['links']}
        for r in manual:
            if (r['照片'], r['记录号'], r['角色']) not in known or r.get('确认') == '已确认':
                state['links'] = [l for l in state['links'] if not (l['照片'] == r['照片'] and l['角色'] == r['角色']
                                                                    and l['记录号'] in ('', r['记录号']))]
                state['links'].append({'照片': r['照片'], '记录号': r['记录号'], '角色': r['角色'] or '近景',
                                       '确认': '已确认', '依据': r.get('依据') or '人工'})
    return rows, state, info


def _sheet(book, name, fields, rows):
    ws = book.create_sheet(name)
    ws.append(list(fields))
    ws.freeze_panes = 'B2'
    for cell in ws[1]:
        cell.fill = PatternFill('solid', fgColor='234766')
        cell.font = Font(bold=True, color='FFFFFF')
        ws.column_dimensions[cell.column_letter].width = max(14, len(cell.value) * 2 + 6)
    for row in rows:
        ws.append([row.get(k) or None for k in fields])
        for cell in ws[ws.max_row]:
            if cell.value is not None:
                cell.data_type = 's'
                cell.number_format = '@'
    ws.auto_filter.ref = ws.dimensions
    return ws


def photo_fields(rows: list[dict], links: list[dict]) -> None:
    """设备行的三列照片按关联填（多张用顿号隔开）。"""
    by = {}
    for l in links:
        if l['记录号'] and l['确认'] != '已排除':
            by.setdefault((l['记录号'], l['角色']), []).append(l['照片'])
    for r in rows:
        for field, role in zip(PHOTO_FIELDS, ('铭牌', '近景', '全景')):
            r[field] = '、'.join(sorted(set(by.get((r['记录号'], role), []))))


def workbook(rows: list[dict], state: dict, info: dict, options: dict) -> bytes:
    photo_fields(rows, state['links'])
    wb = Workbook()
    wb.remove(wb.active)
    ws = _sheet(wb, '设备记录', FIELDS, rows)
    ws.column_dimensions[get_column_letter(len(FIELDS))].hidden = True
    for n, row in enumerate(rows, 2):
        for j, field in enumerate(FIELDS, 1):
            value = row.get(field, '')
            cell = ws.cell(n, j)
            if (field in REQUIRED and not value and row.get(STATUS) != SKIP) or (field == '待核对' and value):
                cell.fill = PatternFill('solid', fgColor='FFF2CC')
            if value and ('?' in value or (field == 'IMEI码' and not xl.imei_ok(value))):
                cell.fill = PatternFill('solid', fgColor='FFBDBD')
    links = []
    for l in state['links']:
        fact = state['photos'].get(l['照片'], {})
        links.append({**l, '水印原文': fact.get('水印原文'), '拍摄时间': fact.get('拍摄时间'), 'GPS（参考）': fact.get('gps'),
                      '项目名称': fact.get('项目名称'), '识别备注': fact.get('备注'), '读图渠道': fact.get('model')})
    linked = {l['照片'] for l in state['links']}
    for name, fact in state['photos'].items():
        if name not in linked:
            links.append({'照片': name, '角色': fact.get('类型') or '其他', '记录号': '', '确认': '待确认', '依据': '未关联',
                          '水印原文': fact.get('水印原文'), '拍摄时间': fact.get('拍摄时间'), '读图渠道': fact.get('model')})
    photo_sheet = _sheet(wb, '照片关联', LINK_HEAD, links)
    for cell in photo_sheet['A'][1:]:
        cell.hyperlink = cell.value
        cell.style = 'Hyperlink'
    _sheet(wb, '本批信息', ('项目', '值'), [{'项目': k, '值': v} for k, v in info.items()])
    opts = wb.create_sheet('下拉选项')
    opts.sheet_state = 'hidden'
    for i, (key, values) in enumerate({**options, STATUS: [WAIT, OK, FAILED, SKIP]}.items(), 1):
        if not values or key not in FIELDS:
            continue
        for n, value in enumerate(values, 1):
            opts.cell(n, i, value)
        letter = get_column_letter(i)
        rule = DataValidation(type='list', formula1=f"'下拉选项'!${letter}$1:${letter}${len(values)}", allow_blank=True)
        col = get_column_letter(FIELDS.index(key) + 1)
        rule.add(f'{col}2:{col}2001')
        ws.add_data_validation(rule)
    for name, values in (('角色', ['铭牌', '近景', '全景', '其他']), ('确认', ['待确认', '已确认', '待消歧', '已排除'])):
        col = get_column_letter(LINK_HEAD.index(name) + 1)
        rule = DataValidation(type='list', formula1='"' + ','.join(values) + '"', allow_blank=True)
        rule.add(f'{col}2:{col}5001')
        photo_sheet.add_data_validation(rule)
    hidden = wb.create_sheet('_记录')
    hidden.sheet_state = 'veryHidden'
    encoded = json.dumps(state, ensure_ascii=True)
    for i in range(0, len(encoded), 16000):
        cell = hidden.cell(i // 16000 + 1, 1, encoded[i:i + 16000])
        cell.data_type = 's'
    return xl.to_bytes(wb)


def changes(folder: Path, state: dict) -> tuple[dict, list[str], set[str]]:
    current = {p.name: photos.digest(p) for p in photos.photos(folder)}
    old = state['photos']
    return current, [n for n, h in current.items() if old.get(n, {}).get('sha') != h], set(old) - current.keys()


def _ident(values: dict) -> dict:
    return {f: values[f] for f in IDENT if values.get(f) and '?' not in values[f]}


def _minutes(a: str, b: str) -> float | None:
    try:
        return abs((datetime.fromisoformat(a[:16]) - datetime.fromisoformat(b[:16])).total_seconds()) / 60
    except (ValueError, TypeError):
        return None


def _kind(fact: dict) -> str:
    kind = fact.get('类型') or '铭牌'
    return {'现场': '近景'}.get(kind, kind)


def group(facts: dict, cfg: dict) -> tuple[list[dict], list[dict]]:
    """照片读数 → (设备行, 照片关联)。按全部标识合并；标识互相矛盾的不合并。没有标识的近景、全景按位置推测，
    同一位置有多台时标「待消歧」交人工；没有位置时不关联。"""
    grouped: list[dict] = []
    links: list[dict] = []
    scenes = []

    def find(ids: dict) -> list[dict]:
        return [r for r in grouped if any(r.get(f) and r[f].lower() == v.lower() for f, v in ids.items())]

    for name, fact in sorted(facts.items()):
        kind = _kind(fact)
        for index, item in enumerate(fact.get('devices') or []):
            values = {k: str(v).strip() for k, v in item.items() if v and k in FIELDS}
            location = values.get('安装位置', '')
            values['安装位置'] = cfg.get('位置.' + location, location)
            values.setdefault('安装日期', (fact.get('拍摄时间') or '')[:10])
            ids = _ident(values)
            if not ids and kind != '铭牌':
                scenes.append((name, kind, values, fact))
                continue
            hits = find(ids) if ids else []
            clashes = [(h, f) for h in hits for f, v in ids.items() if h.get(f) and h[f].lower() != v.lower()]
            if len(hits) > 1 or clashes:
                # 标识互相矛盾：不合并，各自保留证据，双方都标待核对，核实前不导出、不登记
                others = hits if len(hits) > 1 else [h for h, _ in clashes]
                detail = '；'.join(f'记录 {h["记录号"]} 的{f}是 {h[f]}，本张是 {ids[f]}' for h, f in clashes) or \
                    f'标识分别指向记录 {"、".join(h["记录号"] for h in hits)}'
                note = f'{CLASH}：{detail}，没有合并，请核对 {name}'
                for h in others:
                    h['待核对'] = '；'.join(filter(None, [h.get('待核对'), f'{CLASH}：与 {name} 的读数矛盾，没有合并']))
                seed = json.dumps({**ids, '_照片': name, '_序号': index}, sort_keys=True, ensure_ascii=False)
                row = {'记录号': hashlib.sha256(seed.encode()).hexdigest()[:16], STATUS: WAIT,
                       '_拍摄时间': fact.get('拍摄时间') or '', '待核对': note}
                grouped.append(row)
            elif hits:
                row = hits[0]
            else:
                seed = json.dumps(ids, sort_keys=True, ensure_ascii=False) if ids else f'{name}/{index}'
                row = {'记录号': hashlib.sha256(seed.encode()).hexdigest()[:16], STATUS: WAIT,
                       '_拍摄时间': fact.get('拍摄时间') or ''}
                grouped.append(row)
            for k, v in values.items():
                if v and row.get(k) and row[k] != v and k not in ('安装日期',) and k not in IDENT:
                    row['待核对'] = '；'.join(filter(None, [row.get('待核对'), f'{k}不一致（{row[k]} / {v}），请核对 {name}']))
                elif v and not row.get(k):
                    row[k] = v
            if fact.get('备注'):
                row['待核对'] = '；'.join(filter(None, [row.get('待核对'), fact['备注']]))
            for k in ('品牌', '设备类型', '设备模型（设备侧）', '网络类型'):
                if v := cfg.get(f'型号.{row.get("设备型号", "")}.{k}'):
                    row.setdefault(k, v)
            if cfg.get('默认品牌'):
                row.setdefault('品牌', cfg['默认品牌'])
            links.append({'照片': name, '记录号': row['记录号'], '角色': kind if kind in ('铭牌', '近景', '全景') else '铭牌',
                          '确认': '待确认' if kind != '铭牌' else '已识别', '依据': '标识'})
    for name, kind, values, fact in scenes:
        location = values.get('安装位置')
        if not location:
            links.append({'照片': name, '记录号': '', '角色': kind, '确认': '待消歧', '依据': '缺少位置，请指定设备'})
            continue
        here = [r for r in grouped if r.get('安装位置') == location]
        if kind == '全景' and here:
            for r in here:  # 全景照可以同时是几台设备的
                links.append({'照片': name, '记录号': r['记录号'], '角色': '全景', '确认': '待确认', '依据': '同一位置'})
            continue
        gap = _minutes(here[0].get('_拍摄时间') or '', fact.get('拍摄时间') or '') if len(here) == 1 else None
        if len(here) == 1 and (gap is None or gap <= NEAR_MINUTES):
            basis = f'同一位置，拍摄时间相差 {gap:.0f} 分钟' if gap is not None else '同一位置（缺少拍摄时间，未核对时间）'
            links.append({'照片': name, '记录号': here[0]['记录号'], '角色': kind, '确认': '待确认', '依据': basis})
        elif len(here) > 1:
            links.append({'照片': name, '记录号': '', '角色': kind, '确认': '待消歧',
                          '依据': f'{location} 有 {len(here)} 台：{"、".join(r["记录号"] for r in here)}'})
        elif values.get('设备类型') or values.get('合同项'):
            rid = hashlib.sha256(name.encode()).hexdigest()[:16]
            grouped.append({'记录号': rid, STATUS: WAIT, **values, '待核对': '照片没有铭牌，请确认设备'})
            links.append({'照片': name, '记录号': rid, '角色': kind, '确认': '待确认', '依据': '无铭牌设备'})
        else:
            links.append({'照片': name, '记录号': '', '角色': kind, '确认': '待消歧', '依据': '这个位置没有识别出设备'})
    for r in grouped:
        r.pop('_拍摄时间', None)
    return grouped, links


def merge(rows: list[dict], state: dict, incoming: list[dict]) -> list[dict]:
    """三方合并：人工改过的字段保留；改过标识的行仍和原照片连着；原照片移除的行留待核对。"""
    old = {r['记录号']: r for r in rows}
    base = state['base']
    result, new_base = [], {}
    for raw in incoming:
        key = raw['记录号']
        before = base.get(key, {})
        row = old.pop(key, None)
        if not row:
            ids = _ident(raw)
            matches = [k for k, r in old.items() if ids and any(r.get(f) == v for f, v in ids.items())]
            if len(matches) == 1:
                key = matches[0]
                row = old.pop(key)
                before = base.get(key, {})
                for l in state['links']:
                    if l['记录号'] == raw['记录号']:
                        l['记录号'] = key
                raw['记录号'] = key
        new_base[key] = raw.copy()
        if row:
            for field in FIELDS:
                if field in PHOTO_FIELDS:
                    continue
                if row.get(field, '') != before.get(field, ''):
                    raw[field] = row.get(field, '')
            if row.get(STATUS) in (OK, SKIP, FAILED):
                raw[STATUS] = row[STATUS]
        result.append(raw)
    for key, row in old.items():
        if key in base:
            row['待核对'] = '原照片已移除或编号改变，请核对后删除或保留此行'
            new_base[key] = base[key]
        result.append(row)
    state['base'] = new_base
    return result


def merge_links(state: dict, auto: list[dict]) -> None:
    """人工确认、排除的关联保留；其余按这次推测重算。同一照片已人工指定的，不再自动关联。"""
    manual = [l for l in state['links'] if l['确认'] in ('已确认', '已排除')]
    decided = {(l['照片'], l['角色']) for l in manual if l['确认'] == '已确认' and l['角色'] != '全景'}
    excluded = {(l['照片'], l['记录号']) for l in manual if l['确认'] == '已排除'}
    kept = [l for l in auto if (l['照片'], l['角色']) not in decided and (l['照片'], l['记录号']) not in excluded
            and not any(m['照片'] == l['照片'] and m['记录号'] == l['记录号'] and m['角色'] == l['角色'] for m in manual)]
    state['links'] = manual + kept


def blocked(row: dict) -> bool:
    """标识冲突或疑似编号还没核实：不进入库表，不登记进项目清单。核实后用 edit --set 待核对= 清掉说明。"""
    note = row.get('待核对') or ''
    return CLASH in note or SUSPECT in note


def device_label(row: dict) -> str:
    return xl.device_key(row) or row['记录号']


def choices(folder: Path) -> list[str]:
    """Tab 用：只读这批安装记录，不读照片。每行「值\\t说明」。"""
    rows, _, _ = load(folder)
    counts: dict[str, int] = {}
    for row in rows:
        counts[device_label(row)] = counts.get(device_label(row), 0) + 1
    out = []
    for row in rows:
        key = device_label(row)
        if counts[key] > 1 or not key.isprintable():
            key = row['记录号']
        if not key.isprintable():
            continue
        kind = row.get('设备类型') or row.get('设备型号') or '待补类型'
        place = row.get('安装位置') or '待补位置'
        out.append(f'{key}\t{" ".join(kind.split())}  {" ".join(place.split())}')
    return out


def edit(rows: list[dict], assignments: list[str], selected: list[str] | None) -> list[dict]:
    """改选中的行（不选为整批）；返回改了的行。"""
    chosen = [r for r in rows if not selected or device_label(r) in selected or r.get('记录号') in selected
              or any(r.get(f) and r[f] in selected for f in IDENT)]
    if not chosen:
        raise DeviceError('没有匹配的设备')
    if selected and len({id(r) for r in chosen}) < len(set(selected)):
        found = {device_label(r) for r in chosen} | {r['记录号'] for r in chosen}
        lost = [s for s in selected if s not in found and not any(s in (r.get(f) for f in IDENT) for r in chosen)]
        if lost:
            raise DeviceError(f'安装记录里没有：{"、".join(lost)}')
    for assignment in assignments:
        key, eq, value = assignment.partition('=')
        key = {LEGACY_PHOTO: '近景照片'}.get(key, key)
        if not eq or key not in FIELDS or key == '记录号' or key in PHOTO_FIELDS:
            raise DeviceError('请用 字段=值，字段见设备记录表（照片关联用 --photo 和 --link）')
        if key in IDENT and value and len(chosen) > 1:
            raise DeviceError('不能给多台设备设置相同编号')
        if key == STATUS and value not in (WAIT, SKIP, FAILED):
            raise DeviceError('成功入库请用 platform import 确认')
        for row in chosen:
            row[key] = value
    return chosen


def link(state: dict, rows: list[dict], photo: str, targets: list[str], role: str, remove: bool = False) -> list[str]:
    """人工关联照片和设备（已确认），或排除一条关联。"""
    if photo not in state['photos']:
        raise DeviceError(f'这批照片里没有 {photo}（先 scan）')
    ids = []
    for t in targets:
        hit = [r['记录号'] for r in rows if t in (device_label(r), r['记录号'], *(r.get(f) for f in IDENT))]
        if len(hit) != 1:
            raise DeviceError(f'「{t}」在安装记录里{"有多台" if hit else "找不到"}，用记录号指定')
        ids.append(hit[0])
    for rid in ids:
        state['links'] = [l for l in state['links'] if not (l['照片'] == photo and l['记录号'] in (rid, '') and l['角色'] == role)]
        state['links'].append({'照片': photo, '记录号': rid, '角色': role, '确认': '已排除' if remove else '已确认', '依据': '人工'})
    return ids
