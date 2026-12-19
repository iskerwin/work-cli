"""照片 → 设备安装记录 → 入库表 → 平台结果 → 项目设备清单：增量识别、发送前确认、生成不改状态、结果才改状态、可撤销。"""
from openpyxl import load_workbook

from device import listbook as lb, records as rec
from conftest import DEVICES, NEW_IMEI, photo, run


def nameplate(d, place, taken='2026-12-02 10:00', mark=''):
    keep = ('设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号', 'ICCID', '设备模型（设备侧）', '网络类型')
    return {'类型': '铭牌', '拍摄时间': taken, '水印原文': mark or place,
            'devices': [{**{k: d[k] for k in keep if k in d}, '安装位置': place}]}


def batch(project, vision, names=('a', 'b')):
    folder = project / '安装照片' / '批次1'
    for n in names:
        photo(folder, f'{n}.jpg')
    vision.set({'a': nameplate(DEVICES[0], '主楼消防水池'), 'b': nameplate(DEVICES[1], '主楼水泵房喷淋'),
                'c': {'类型': '近景', '拍摄时间': '2026-12-02 10:03', 'devices': [{'安装位置': '主楼消防水池'}]},
                'n': nameplate({**DEVICES[0], 'IMEI码': NEW_IMEI, '设备序列号': 'SN-NEW', 'ICCID': ''}, '附楼屋顶')})
    return folder


def record_rows(folder):
    rows, state, _ = rec.load(folder)
    return rows, state


def test_scan_preview_sends_nothing_and_writes_nothing(project, vision, capsys):
    folder = batch(project, vision)
    code, out = run('scan', folder, '-n', capsys=capsys)
    assert code == 0 and '将把 2 张照片' in out and '没发送照片' in out
    assert vision.calls() == [] and not (folder / rec.NAME).exists()


def test_scan_without_tty_or_yes_does_not_send(project, vision, capsys):
    folder = batch(project, vision)
    code, out = run('scan', folder, capsys=capsys)
    assert code == 3 and '没执行' in out and vision.calls() == []


def test_scan_is_incremental_and_keeps_manual_edits(project, vision, capsys):
    folder = batch(project, vision)
    code, out = run('scan', folder, '-y', capsys=capsys)
    assert code == 0, out
    assert vision.calls() == [{'channel': 'claude', 'images': ['a.jpg', 'b.jpg']}]
    rows, _ = record_rows(folder)
    assert {r['IMEI码'] for r in rows} == {d['IMEI码'] for d in DEVICES}
    assert all(r[rec.STATUS] == rec.WAIT for r in rows)
    # 人工改位置后重读：不发送未变的照片，人工值保留
    code, out = run('edit', folder, '--device', DEVICES[0]['IMEI码'], '--set', '安装位置=水池（人工）', '-y', capsys=capsys)
    assert code == 0, out
    photo(folder, 'c.jpg')
    code, out = run('scan', folder, '-y', capsys=capsys)
    assert code == 0, out
    assert vision.calls()[-1]['images'] == ['c.jpg']
    rows, state = record_rows(folder)
    assert next(r for r in rows if r['IMEI码'] == DEVICES[0]['IMEI码'])['安装位置'] == '水池（人工）'
    code, out = run('scan', folder, '-y', capsys=capsys)
    assert len(vision.calls()) == 2 and '需识别 0 张' in out


def test_original_photos_are_never_changed(project, vision):
    folder = batch(project, vision)
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert run('scan', folder, '-y') == 0
    assert all((folder / n).read_bytes() == b for n, b in before.items())


def test_export_does_not_change_states_and_results_register_into_the_list(project, vision, capsys):
    folder = batch(project, vision)
    assert run('scan', folder, '-y') == 0
    code, out = run('platform', 'export', folder, '--project-name', '测试项目', '-y', capsys=capsys)
    assert code == 0, out
    assert (folder / '设备批量入库表.xlsx').exists() and '生成文件不改变入库状态' in out
    rows, _ = record_rows(folder)
    assert all(r[rec.STATUS] == rec.WAIT for r in rows)
    assert not (project / lb.NAME).exists()
    # 同一编号同时成功和失败、或别的批次的编号：拒绝
    code, out = run('platform', 'import', folder, '--success', DEVICES[0]['IMEI码'], '--failed', DEVICES[0]['IMEI码'], '-y', capsys=capsys)
    assert code == 2 and '冲突' in out
    code, out = run('platform', 'import', folder, '--success', NEW_IMEI, '-y', capsys=capsys)
    assert code == 2 and '其他批次' in out
    # 部分成功：成功的登记进项目清单，失败的留待重试
    code, out = run('platform', 'import', folder, '--success', DEVICES[0]['IMEI码'], '--failed', DEVICES[1]['IMEI码'], '-y', capsys=capsys)
    assert code == 0, out
    assert '待重试' in out
    book = lb.ListBook.open(project, project / lb.NAME, create=False)
    devices = book.devices()
    assert [d['IMEI码'] for d in devices] == [DEVICES[0]['IMEI码']]
    d = devices[0]
    assert d['平台状态'] == '已入库' and d['安装状态'] == '已安装' and d['验收状态'] == '待验收' and d['设备编号'].startswith('SB-')
    assert any(l['照片'].endswith('a.jpg') for l in book.photo_links(d['设备编号']))
    # 重试成功：同一台不会多一行，永久编号不变
    code, out = run('platform', 'import', folder, '--success', DEVICES[1]['IMEI码'], '-y', capsys=capsys)
    assert code == 0, out
    book = lb.ListBook.open(project, project / lb.NAME, create=False)
    assert len(book.devices()) == 2 and book.device(d['设备编号'])['IMEI码'] == DEVICES[0]['IMEI码']


def test_undo_restores_and_later_change_blocks_it(project, vision, capsys):
    folder = batch(project, vision)
    assert run('scan', folder, '-y') == 0
    assert run('platform', 'import', folder, '--all-success', '-y') == 2  # 还没生成入库表：--all-success 无从核对
    assert run('platform', 'export', folder, '--project-name', '测试项目', '-y') == 0
    assert run('platform', 'import', folder, '--all-success', '-y') == 0
    target = project / lb.NAME
    assert target.exists()
    # 之后又改了清单：撤销入库那次会被挡住
    ident = lb.ListBook.open(project, target, create=False).devices()[0]['设备编号']
    assert run('install', project, ident, '移机', '--location', '二层', '-y') == 0
    code, out = run('history', capsys=capsys)
    ids = [line.split()[0] for line in out.splitlines() if line[:1].isdigit()]
    register_op = next(i for i, line in zip(ids, [l for l in out.splitlines() if l[:1].isdigit()]) if '登记入库结果' in line)
    code, out = run('undo', register_op, '-y', capsys=capsys)
    assert code == 2 and '不能撤销' in out
    # 先撤销后来的，再撤销入库：清单不在了
    assert run('undo', '-y') == 0
    assert run('undo', register_op, '-y') == 0
    assert not target.exists()


def test_legacy_batch_and_change_commands_still_work(project, vision, capsys):
    folder = batch(project, vision)
    code, out = run('batch', '--from', 'photos', folder, '--project-name', '测试项目', '-y', capsys=capsys)
    assert code == 0, out
    assert (folder / '设备批量入库表.xlsx').exists()
    assert run('import', folder, '--all-success', '-y') == 0
    code, out = run('change', project, DEVICES[0]['IMEI码'], '维修', '--note', '电池', '-y', capsys=capsys)
    assert code == 0, out
    book = lb.ListBook.open(project, project / lb.NAME, create=False)
    assert book.device(book.resolve(DEVICES[0]['IMEI码']))['运行状态'] == '维修中'
    code, out = run('change', project, DEVICES[0]['IMEI码'], '移机', '--location', '三层', '-y', capsys=capsys)
    assert code == 0, out
    assert book.__class__.open(project, project / lb.NAME, create=False).full(book.resolve(DEVICES[0]['IMEI码']))['安装位置'] == '三层'


def test_scan_device_flag_points_to_edit(project, vision, capsys):
    folder = batch(project, vision)
    code, out = run('scan', folder, '--device', 'x', capsys=capsys)
    assert code == 2 and 'device edit' in out
