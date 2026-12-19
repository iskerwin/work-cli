"""照片目录的三件事：scan（识别，写设备安装记录）、从照片生成入库表、人工上传后按结果登记进项目设备清单。

发送照片之前先列出张数和渠道并确认（-n 只做本地预检，不发送）。生成入库表不改变入库状态；只有明确的成功、失败
清单或结果表才改。"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from . import DeviceError, journal, listbook as lb, ocr, photos, platform, records as rec, rules, ui, vision, xl
from .journal import Plan


def channel_of(a, project: Path) -> str:
    return getattr(a, 'model', None) or rules.settings(project).get('读图渠道') or 'claude'


def _local_facts(folder: Path, names: list[str], local: dict[str, ocr.Reading]) -> list[dict]:
    """不发送照片：本地识别出的疑似编号（待人工确认）、EXIF 时间、GPS（参考）。一张照片里有多个疑似 IMEI 时不猜，留给人。"""
    out = []
    for name in names:
        item = photos.local(folder / name)
        r = local.get(name)
        found = r.candidates() if r else {}
        devices, note = [], ''
        if r is None or r.error:
            note = f'本地识别失败：{r.error}' if r else '本机没有本地识别，未读编号'
        elif len(found.get('IMEI码', [])) > 1 or len(found.get('设备序列号', [])) > 1:
            note = f'{rec.SUSPECT}：一张照片里有多个疑似编号（{"、".join(v for vs in found.values() for v in vs)}），请人工指定'
        elif found:
            devices = [{k: vs[0] for k, vs in found.items()}]
            note = f'{rec.SUSPECT}：本地识别的疑似编号（{r.engine}），核对铭牌后用 edit --set 待核对= 清掉这条'
        out.append({'file': name, '类型': '铭牌' if devices else '其他', '拍摄时间': item.taken, 'gps': item.gps,
                    '水印原文': '', '项目名称': '', '备注': note, 'devices': devices})
    return out


def _cross_check(readings: list[dict], local: dict[str, ocr.Reading]) -> None:
    """模型读数与本地识别对照：本地在同一张照片里读到校验位正确、但模型没给的 IMEI，标待人工确认，不自动改。"""
    for fact in readings:
        r = local.get(fact['file'])
        if not r or r.error:
            continue
        seen = {d.get('IMEI码') for d in fact.get('devices', []) if d.get('IMEI码')}
        extra = [x for x in r.candidates().get('IMEI码', []) if x not in seen]
        if extra and fact.get('devices'):
            fact['备注'] = '；'.join(filter(None, [fact.get('备注'), f'{rec.SUSPECT}：本地识别还读到 IMEI {"、".join(extra)}，与模型读数不一致']))


def scan(a, folder: Path, project: Path, rows, state, cfg, options) -> list[dict] | None:
    """识别新增或改过的照片，返回合并后的设备行；没有确认发送时返回 None。"""
    hashes, changed, removed = rec.changes(folder, state)
    if not hashes and not rows:
        raise DeviceError(f'{folder} 里没有照片')
    cached = state['photos']
    channel = channel_of(a, project)
    if getattr(a, 'refresh', False) or getattr(a, 'from_read', None):
        changed = list(hashes)
    elif getattr(a, 'model', None):
        changed = [n for n in hashes if n in changed or cached.get(n, {}).get('model') != a.model]
    items, same = photos.precheck(folder)
    print(f'照片 {len(hashes)} 张，需识别 {len(changed)} 张，移除 {len(removed)} 张')
    for group in same:
        print(f'  内容相同：{"、".join(group)}')
    for item in items:
        for issue in item.issues:
            print(f'  {item.name}：{issue}')
    if not changed and not removed:
        return rows
    print(f'  {ocr.describe()}')
    local = {r.file: r for r in ocr.read([folder / n for n in changed], hashes)} if changed and ocr.engines() else {}
    for name in changed:
        if r := local.get(name):
            found = r.candidates()
            print(f'  {name}：' + (f'本地识别失败（{r.error}）' if r.error else
                                   '疑似 ' + '，'.join(f'{k} {"、".join(v)}' for k, v in found.items()) + '（待人工确认）' if found else '本地没读到编号'))
    if getattr(a, 'from_read', None):
        facts = {f['file']: f for f in photos.saved_facts(a.from_read.expanduser().resolve(), folder)}
        readings = [facts.get(n, {'file': n, 'devices': []}) for n in changed]
        channel = '已有读数'
    elif changed and channel == 'local':
        readings = _local_facts(folder, changed, local)
    elif changed:
        print(f'将把 {len(changed)} 张照片（缩到 {photos.SIDE} 像素）发送给 {channel} 识别：{"、".join(changed[:6])}'
              + ('……' if len(changed) > 6 else ''))
        if getattr(a, 'dry_run', False):
            print('（仅预览，没发送照片；预览只做本地预检）')
            return None
        if not ui.go(a, f'发送 {len(changed)} 张照片给 {channel}'):
            return None
        readings = vision.read([folder / n for n in changed], channel, options)
        _cross_check(readings, local)
    else:
        readings = []
    if {p.name: photos.digest(p) for p in photos.photos(folder)} != hashes:
        raise DeviceError('识别期间照片发生变化，请重新运行')
    for name in removed:
        del cached[name]
    local = {i.name: i for i in items}
    for fact in readings:
        name = fact['file']
        info = local.get(name)
        if info and not fact.get('拍摄时间'):
            fact['拍摄时间'] = info.taken
        cached[name] = {**fact, 'sha': hashes[name], 'model': channel, 'gps': info.gps if info else ''}
    grouped, links = rec.group(cached, cfg)
    rows = rec.merge(rows, state, grouped)
    rec.merge_links(state, links)
    return rows


def records_flow(a, export: bool = False) -> int:
    """scan、edit（安装批次）和从照片生成入库表。"""
    editing = a.command == 'edit'
    if getattr(a, 'device', None) and not a.set and not getattr(a, 'photo', None):
        raise DeviceError('--device 需要搭配 --set 字段=值，例如 --set 安装位置=展厅')
    if editing and not (a.set or a.project_name or a.batch_name or getattr(a, 'photo', None)):
        raise DeviceError('请指定 --set 字段=值、--project-name 平台项目、--batch-name 批次名称，或 --photo 照片 --link 设备')
    project, folder = rec.context(a.目录, getattr(a, 'project', None))
    source, target = folder / rec.NAME, folder / platform.NAME
    previous, original = journal.file_hash(source), journal.file_hash(target)
    rows, state, info = rec.load(folder)
    if not getattr(a, 'project', None) and info.get('项目目录') and Path(info['项目目录']).is_dir() and rec.paths.company_of(project) is None:
        project = Path(info['项目目录'])
    cfg = rules.settings(project)
    template = platform.find_template(project, getattr(a, 'template', None))
    if export and getattr(a, 'new_version', False):
        target = folder / f'设备批量入库表_{datetime.now():%Y%m%d_%H%M%S}.xlsx'
        if target.exists():
            raise DeviceError(f'请稍后再试，文件已存在：{target}')
        original = None
    if export and original and a.yes and not a.overwrite and not a.dry_run:
        raise DeviceError(f'{target} 已存在，确认替换请加 --overwrite')
    if export and target.resolve() == template.resolve():
        raise DeviceError('不能覆盖原模板')
    options = platform.template_info(template) if export or getattr(a, 'template', None) or template.is_file() else {}
    names = options.get(platform.PROJECT, [])
    platform_name = a.project_name or info.get('平台项目') or cfg.get('平台项目', '')
    if platform_name and names and platform_name not in names:
        raise DeviceError(f'所属项目不在模板中，可选：{"、".join(names)}')
    if not editing:
        rows = scan(a, folder, project, rows, state, cfg, {k: v for k, v in options.items() if k != platform.PROJECT})
        if rows is None:
            if a.json:
                ui.dump({'已执行': False})
            return ui.stopped(a)
    elif not previous:
        raise DeviceError('请先执行 device scan')
    if not rows:
        raise DeviceError('没有读到设备，请检查铭牌照片（或在 Excel 里手工加行）')
    prior = folder / state.get('export_file', platform.NAME)
    if prior.parent != folder or prior.suffix != '.xlsx':
        raise DeviceError('导出记录路径不正确')
    if export and original and not state['export']:
        print('已有平台表没有对应的导出记录，无法自动合并手填值。原表可通过撤销恢复。')
    if export and prior.exists():
        platform_edits(prior, rows, state)
    for row in rows:
        if a.project_name or not row.get(platform.PROJECT):
            row[platform.PROJECT] = platform_name
    titles = {f['项目名称'] for f in state['photos'].values() if f.get('项目名称')}
    if len(titles) > 1:
        print('水印包含不同项目，请确认本批归属：' + '、'.join(sorted(titles)))
    title = next(iter(titles)) if len(titles) == 1 else project.name
    rel = folder.relative_to(project) if folder.is_relative_to(project) and folder != project else Path(folder.name)
    info.update({'项目目录': str(project), '项目名称': info.get('项目名称') or title,
                 '批次': a.batch_name or info.get('批次') or str(rel), '平台项目': platform_name})
    for r in rows:
        if r[rec.STATUS] not in (rec.OK, rec.WAIT, rec.SKIP, rec.FAILED):
            raise DeviceError(f'入库状态不正确：{r[rec.STATUS]}')
        for fld in ('品牌', '设备类型', '设备模型（设备侧）', '网络类型'):
            if not r.get(fld) and r.get('设备型号'):
                r[fld] = cfg.get(f'型号.{r["设备型号"]}.{fld}', '')
    if a.set:
        changed = rec.edit(rows, a.set, a.device)
        print(f'修改 {len(changed)} 台设备：' + '、'.join(rec.device_label(r) for r in changed[:20]) + ('……' if len(changed) > 20 else ''))
    if getattr(a, 'photo', None):
        if not (a.link or a.unlink):
            raise DeviceError('--photo 要配 --link <设备>（关联）或 --unlink <设备>（排除）')
        ids = rec.link(state, rows, a.photo, a.link or a.unlink, a.role or '近景', remove=bool(a.unlink))
        print(f'照片 {a.photo} {"排除" if a.unlink else "关联"} {"、".join(ids)}（{a.role or "近景"}，已确认）')
    for i, r in enumerate(rows, 2):
        print(f"  {i}  {rec.device_label(r)}  {r.get('安装位置') or '待补位置'}  {r[rec.STATUS]}  {r.get('待核对', '')}")
    waiting = [l for l in state['links'] if l['确认'] == '待消歧']
    if waiting:
        print(f'  待消歧照片 {len(waiting)} 张（在照片关联表填记录号并把确认改成已确认，或 device edit --photo … --link …）：'
              + '、'.join(l['照片'] for l in waiting[:8]))
    plan = Plan('从照片生成入库表' if export else ('修改安装记录' if editing else '识别安装照片'), project)
    if export:
        selected = [r for r in rows if r[rec.STATUS] != rec.SKIP and not (a.pending and r[rec.STATUS] == rec.OK)
                    and not r.get('待核对', '').startswith('原照片已移除')]
        exported, ids = [], set()
        for row in selected:
            imei = row.get('IMEI码', '')
            if rec.blocked(row):
                print(f"  不导出 {row['记录号']}（{imei or '无 IMEI'}）：标识冲突未核实，核对后删掉待核对里的「{rec.CLASH}」说明")
                continue
            if not xl.imei_ok(imei):
                print(f"  跳过 {row['记录号']}：请核对 IMEI 或标记无需入库")
                continue
            if imei in ids:
                raise DeviceError(f'安装记录 IMEI 重复：{imei}')
            ids.add(imei)
            item, = platform.rows_of([row], options, row.get(platform.PROJECT))
            if names and item[platform.PROJECT] not in names:
                item[platform.PROJECT] = ''
            blanks = [f for f in rec.REQUIRED if not item.get(f)]
            if blanks:
                print(f'  {imei} 待补：{"、".join(blanks)}')
                if a.ready:
                    continue
            exported.append(item)
        if not exported or len(exported) >= xl.LAST_ROW:
            raise DeviceError('导出数量应为 1 至 2000 台，请核对安装记录或筛选条件')
        state['export_file'] = target.name
        state['export'] = {r['IMEI码']: r for r in exported}
        state['at_export'] = {r.get('IMEI码'): r.copy() for r in selected if r.get('IMEI码') in state['export']}
        drafts = sum(1 for r in exported if any(not r.get(f) for f in rec.REQUIRED))
        print(f'平台表 {len(exported)} 台（草稿 {drafts} 台，可提交 {len(exported) - drafts} 台），{"覆盖原表" if original else "新建"}，'
              '生成文件不改变入库状态；上传后用 device platform import 登记结果')
        plan.write(target, platform.payload(template, exported), '入库表', seen=original)
    plan.write(source, rec.workbook(rows, state, info, options), '安装记录', seen=previous)
    return ui.finish(a, plan, '保存安装记录' + ('并生成平台表' if export else ''))


def platform_edits(target: Path, rows: list[dict], state: dict) -> None:
    """上次生成的入库表里人工改过的值并回安装记录；两边都改过同一格时停下。"""
    if not target.exists() or not state['export']:
        return
    sheet = xl.check_platform_header(xl.read_book(target))
    by_id = {r['IMEI码']: r for r in rows if r.get('IMEI码')}
    for record in rec.table(sheet):
        key = record['*IMEI码']
        if not any(record.values()):
            continue
        if key not in state['export'] or key not in by_id:
            raise DeviceError(f'原入库表有未匹配编号 {key}，请核对或另存旧表（--new-version）')
        row = by_id[key]
        for label, fld in xl.FIELDS:
            previous = state['export'][key].get(fld) or ''
            current = row.get(fld, '')
            if record[label] != previous and record[label] != current:
                if current != previous and current != state.get('at_export', {}).get(key, {}).get(fld, ''):
                    raise DeviceError(f'{key} 的 {fld} 两份表都有修改，请先统一')
                print(f'保留入库表手填值：{key} {fld}')
                row[fld] = record[label]


def result_sets(a, rows, state) -> tuple[set, set]:
    success, failed = set(a.success or []), set(a.failed or [])
    if a.result:
        ok, bad = platform.result_table(a.result.expanduser())
        success |= ok
        failed |= bad
    if a.all_success and not state['export']:
        raise DeviceError('尚未生成平台入库表')
    if a.all_success:
        success.update(state['export'])
    both = success & failed
    other = (success | failed) - {r.get('IMEI码') for r in rows}
    if both or other:
        raise DeviceError('入库结果冲突或包含其他批次的设备：' + '、'.join(sorted(both | other)))
    return success, failed


def register(a) -> int:
    """按平台结果更新安装记录，把成功入库和无需入库的设备登记进项目设备清单（一台一行，永久编号）。"""
    project, folder = rec.context(a.来源, a.project)
    record = folder / rec.NAME
    expected = journal.file_hash(record)
    rows, state, info = rec.load(folder)
    if not rows:
        raise DeviceError('缺少设备安装记录，请先 device scan')
    if not a.project and info.get('项目目录') and rec.paths.company_of(project) is None and Path(info['项目目录']).is_dir():
        project = Path(info['项目目录'])
    if a.project and info.get('项目目录') and Path(info['项目目录']).resolve() != project:
        raise DeviceError('项目与安装记录不一致，请先核对所属项目')
    if any(rec.changes(folder, state)[1:]):
        raise DeviceError('照片有变动，请先 device scan 更新安装记录')
    exported = folder / state.get('export_file', platform.NAME)
    if exported.parent != folder:
        raise DeviceError('平台表路径不正确')
    platform_edits(exported, rows, state)
    success, failed = result_sets(a, rows, state)
    if not success and not failed and not any(r[rec.STATUS] in (rec.OK, rec.SKIP) for r in rows):
        raise DeviceError('请确认平台结果：--all-success、--success IMEI、--failed IMEI 或 --result 结果.xlsx')
    label = info.get('批次') or folder.name
    book = lb.ListBook.open(project)
    source_dir = os.path.relpath(folder, project)
    seen, retry = set(), []
    for r in rows:
        imei = r.get('IMEI码')
        if imei in success and r[rec.STATUS] == rec.SKIP:
            raise DeviceError(f'{imei} 标为无需入库，请先核对')
        if imei in success:
            r[rec.STATUS] = rec.OK
        elif imei in failed:
            r[rec.STATUS] = rec.FAILED
        if r[rec.STATUS] == rec.FAILED:
            retry.append(imei)
            ident, _ = book.match({f: r.get(f, '') for f in lb.IDENT})
            if ident:
                book.update(ident, {'平台状态': '入库失败'}, '平台', '入库失败', label)
            continue
        if r[rec.STATUS] not in (rec.OK, rec.SKIP):
            continue
        if rec.blocked(r):
            raise DeviceError(f'{rec.device_label(r)} 标识冲突未核实，不能登记；核对后删掉待核对里的「{rec.CLASH}」说明')
        if r[rec.STATUS] == rec.OK and not xl.imei_ok(imei or ''):
            raise DeviceError('成功入库的设备需要有效 IMEI')
        if r.get('待核对', '').startswith('原照片已移除'):
            raise DeviceError('照片已移除，请先核对并清除对应行的待核对说明')
        key = rec.device_label(r)
        if key in seen:
            raise DeviceError(f'本批设备标识重复：{key}')
        seen.add(key)
        values = {k: v for k, v in r.items() if v and k in (*lb.COLUMNS[lb.DEVICE], *lb.COLUMNS[lb.PLATFORM])
                  and k not in ('设备编号', '运行状态', '安装状态', '平台状态', '验收状态')}
        if '?' in values.get('ICCID', ''):
            print(f'{key} ICCID 不完整，保留在安装记录，项目清单暂不填')
            values.pop('ICCID')
        values.update({'安装批次': label, '来源目录': source_dir, '平台状态': '已入库' if r[rec.STATUS] == rec.OK else '无需入库'})
        if not any(values.get(f) for f in lb.IDENT):
            values['旧识别键'] = f'记录 {r["记录号"]}@{source_dir}'
        ident, why = book.match(values)
        if why:
            raise DeviceError(f'{key}：{"；".join(why)}')
        if ident is None:
            ident = book.add_device({**values, '安装状态': '已安装' if values.get('安装位置') else '待安装',
                                     '运行状态': '在用' if values.get('安装位置') else '备用', '来源': '采购'}, f'安装批次 {label}')
        else:
            had = book.full(ident)
            clash = [f for f, v in values.items() if had.get(f) and xl.text(v) != had[f] and f not in ('平台状态', '安装批次', '来源目录')]
            if clash and not a.update:
                raise DeviceError(f'{ident} 的 {"、".join(f"{f} 已有「{had[f]}」，本次「{values[f]}」" for f in clash)}。核实后用 --update 更新')
            book.update(ident, {k: v for k, v in values.items() if a.update or not had.get(k) or k == '平台状态'}, '平台',
                        '入库结果', label)
        for l in state['links']:
            if l['记录号'] == r['记录号'] and l['确认'] != '已排除':
                fact = state['photos'].get(l['照片'], {})
                book.link_photo(os.path.relpath(folder / l['照片'], project), ident, l['角色'],
                                '已确认' if l['确认'] in ('已确认', '已识别') else l['确认'], l['依据'],
                                哈希=fact.get('sha', '')[:16], 拍摄时间=fact.get('拍摄时间', ''), 水印原文=fact.get('水印原文', ''),
                                安装批次=label)
    print(f'{project.name} · {label}：登记 {len(seen)} 台，本次失败 {len(failed)} 台' + (f'（待重试：{"、".join(retry)}）' if retry else ''))
    if seen:
        batches = book.table(lb.BATCH)
        if not batches.find('批次', label):
            book.add_row(lb.BATCH, {'批次': label, '来源目录': source_dir, '登记日期': lb.today(), '设备数': str(len(seen))}, '安装批次')
        else:
            book.set(lb.BATCH, label, '设备数', str(len(seen)))
    plans = [ui.plan_for(book, f'登记入库结果到 {project.name}')]
    tpl = platform.find_template(project)
    options = platform.template_info(tpl) if tpl.exists() else {}
    plans[0].write(record, rec.workbook(rows, state, info, options), '安装记录的入库状态', seen=expected)
    code = ui.finish(a, plans, '保存入库状态并更新项目清单')
    if code == 0 and a.done and getattr(a, 'sync', False) and seen:
        from . import commands

        print('同步公司台账（另一次操作，单独撤销）：')
        return commands.collect_companies(a, [project.parent.parent] if rec.paths.company_of(project) else [])
    return code
