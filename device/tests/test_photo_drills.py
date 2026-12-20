"""照片演练：同一位置两台、同水印多图多设备需人工消歧、多张全景、一张铭牌多台、照片被替换或移除、人工确认后重读不覆盖。"""
from device import records as rec
from conftest import DEVICES, NEW_IMEI, photo, run

KEEP = ('设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号', '设备模型（设备侧）')


def plate(d, place='泵房', taken='2026-12-02 10:00', mark='泵房'):
    return {'类型': '铭牌', '拍摄时间': taken, '水印原文': mark, 'devices': [{**{k: d[k] for k in KEEP if k in d}, '安装位置': place}]}


def near(place='泵房', taken='2026-12-02 10:05', kind='近景'):
    return {'类型': kind, '拍摄时间': taken, '水印原文': place, 'devices': [{'安装位置': place}]}


def setup(project, vision, facts):
    folder = project / '安装照片' / '演练'
    for name in facts:
        photo(folder, f'{name}.jpg')
    vision.set(facts)
    assert run('scan', folder, '-y') == 0
    return folder


def links(folder):
    rows, state, _ = rec.load(folder)
    by_id = {r['记录号']: r.get('IMEI码') for r in rows}
    return [(l['照片'], by_id.get(l['记录号'], ''), l['确认']) for l in state['links']], rows


def test_two_devices_same_place_and_watermark_need_a_person(project, vision, capsys):
    third = {**DEVICES[1], 'IMEI码': NEW_IMEI, '设备序列号': 'SN-NEW'}
    folder = setup(project, vision, {'a': plate(DEVICES[0]), 'b': plate(third), 'c': near(), 'p1': near(kind='全景'), 'p2': near(kind='全景')})
    got, rows = links(folder)
    assert len(rows) == 2  # 同一水印不等于同一台
    assert ('c.jpg', '', '待消歧') in got
    # 全景照片关联到这个位置的每一台，待人工确认
    assert {(p, i) for p, i, s in got if p.startswith('p') and s == '待确认'} == {(p, d) for p in ('p1.jpg', 'p2.jpg') for d in (DEVICES[0]['IMEI码'], NEW_IMEI)}
    code, out = run('scan', folder, '-n', capsys=capsys)
    code, out = run('edit', folder, '--photo', 'c.jpg', '--link', DEVICES[0]['IMEI码'], '-y', capsys=capsys)
    assert code == 0, out
    # 人工确认后，重新识别全部照片也不改
    assert run('scan', folder, '--refresh', '-y') == 0
    got, _ = links(folder)
    assert ('c.jpg', DEVICES[0]['IMEI码'], '已确认') in got and ('c.jpg', '', '待消歧') not in got


def test_one_nameplate_photo_with_two_devices(project, vision):
    two = {'类型': '铭牌', '拍摄时间': '2026-12-02 10:00', 'devices': [
        {**{k: DEVICES[0][k] for k in KEEP}, '安装位置': '机柜'}, {**{k: DEVICES[1][k] for k in KEEP}, '安装位置': '机柜'}]}
    folder = setup(project, vision, {'m': two})
    got, rows = links(folder)
    assert len(rows) == 2 and {i for p, i, s in got if p == 'm.jpg'} == {d['IMEI码'] for d in DEVICES}


def test_replaced_photo_is_read_again_and_removed_photo_blocks_export(project, vision, capsys):
    folder = setup(project, vision, {'a': plate(DEVICES[0]), 'b': plate(DEVICES[1], '水池', mark='水池')})
    photo(folder, 'b.jpg', color='black')  # 换了一张
    code, out = run('scan', folder, '-y', capsys=capsys)
    assert code == 0 and vision.calls()[-1]['images'] == ['b.jpg']
    (folder / 'b.jpg').unlink()
    assert run('scan', folder, '-y') == 0
    rows, _, _ = rec.load(folder)
    gone = next(r for r in rows if r['IMEI码'] == DEVICES[1]['IMEI码'])
    assert gone['待核对'].startswith('原照片已移除')
    code, out = run('platform', 'export', folder, '--project-name', '测试项目', '-y', capsys=capsys)
    assert code == 0, out
    from openpyxl import load_workbook
    sheet = load_workbook(folder / '设备批量入库表.xlsx').worksheets[0]
    assert DEVICES[1]['IMEI码'] not in {sheet.cell(r, 4).value for r in range(2, sheet.max_row + 1)}


def test_conflicting_nameplates_are_not_exported_until_checked(project, vision, capsys):
    folder = setup(project, vision, {'a': plate(DEVICES[0]), 'b': plate({**DEVICES[0], '设备序列号': 'SN-OTHER'})})
    rows, _, _ = rec.load(folder)
    assert len(rows) == 2 and all(rec.blocked(r) for r in rows)
    code, out = run('platform', 'export', folder, '--project-name', '测试项目', '-y', capsys=capsys)
    assert code == 2 and '标识冲突未核实' in out  # 没有可导出的设备
    code, out = run('platform', 'import', folder, '--all-success', '-y', capsys=capsys)
    assert code == 2


def test_missing_reading_stops_without_writing(project, vision, capsys):
    folder = project / '安装照片' / '漏读'
    photo(folder, 'a.jpg')
    photo(folder, 'b.jpg')
    vision.set({'a': plate(DEVICES[0]), '_skip': ['b']})
    code, out = run('scan', folder, '-y', capsys=capsys)
    assert code == 2 and '漏读' in out and not (folder / rec.NAME).exists()
