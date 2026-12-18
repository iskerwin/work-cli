"""desk tests/devices/test_devices.py 照片与安装部分的高风险用例，按旧写法逐条移植（读图用模拟服务，不联网）。
每个测试后注明对应的旧测试。"""
import json
import os

import pytest
from openpyxl import Workbook, load_workbook

from device import listbook as lb, photos, records as rec, xl
from conftest import DEVICES, make_ledger, make_template, photo, run

IMEI0 = DEVICES[0]['IMEI码']


@pytest.fixture
def installation(work, vision, capsys):
    """旧 installation：展厅/第一批两张铭牌，规则里有模板、平台项目、位置改写和型号补品牌。"""
    group = work / '甲｜A' / '01_客户项目'
    project = group / '广州_测试'
    make_ledger(group / '智慧消防设备台账_v1.0.xlsx', DEVICES)
    folder = project / '展厅' / '第一批'
    template = project / '展厅' / '平台模板.xlsx'
    folder.mkdir(parents=True)
    make_template(template)
    book = load_workbook(template)
    book['Sheet1'].append(['旧型号', None, None, None])  # 旧测试的模板选项里有「旧型号」
    book.save(template)
    assert run('config', folder, '--set', f'模板={template}', '--set', '平台项目=测试项目', '--set', '位置.天面=屋顶',
               '--set', '型号.旧型号.品牌=智控', '-y') == 0
    for n in range(2):
        photo(folder, f'{n}.jpg', color=('blue', 'green')[n])
    vision.set({str(n): {'类型': '铭牌', '水印原文': '天面', '拍摄时间': '2026-12-15 09:00',
                         'devices': [{'IMEI码': DEVICES[n]['IMEI码'], '设备型号': '旧型号', '安装位置': '天面', '设备类型': '无线数智液位表',
                                      '设备模型（设备侧）': '智控液位ZK-109C-4GDY', '设备序列号': f'0001{n}'}]} for n in range(2)})
    capsys.readouterr()
    return project, folder


def test_platform_manual_changes_survive_and_conflicts_stop(installation, vision, capsys):  # 旧：同名
    project, folder = installation
    args = ['platform', 'export', folder, '-y', '--overwrite']
    assert run(*args) == 0
    target = folder / '设备批量入库表.xlsx'
    book = xl.read_book(target)
    book.worksheets[0]['B2'] = '人工修正'
    book.save(target)
    code, out = run(*args, capsys=capsys)
    assert code == 0 and '保留入库表手填值' in out, out
    assert len(vision.calls()) == 1 and rec.load(folder)[0][0]['品牌'] == '人工修正'
    assert run('edit', folder, '--set', '品牌=新品牌', '-y') == 0
    book.worksheets[0]['B2'] = '不同修改'
    book.save(target)
    before = target.read_bytes()
    code, out = run(*args, capsys=capsys)
    assert code == 2 and '两份表都有修改' in out
    assert target.read_bytes() == before


def test_existing_platform_sheet_needs_overwrite_or_new_version(installation, capsys):  # 旧：test_installation_to_acceptance 的覆盖、另存部分
    project, folder = installation
    assert run('platform', 'export', folder, '-y') == 0
    target = folder / '设备批量入库表.xlsx'
    before = target.read_bytes()
    code, out = run('platform', 'export', folder, '-y', capsys=capsys)
    assert code == 2 and '--overwrite' in out and target.read_bytes() == before
    code, out = run('platform', 'export', folder, '--new-version', '-y', capsys=capsys)
    assert code == 0, out
    copies = list(folder.glob('设备批量入库表_*.xlsx'))
    assert len(copies) == 1 and target.read_bytes() == before
    assert run('platform', 'import', folder, '--success', IMEI0, '--failed', DEVICES[1]['IMEI码'], '-y') == 0
    assert run('batch', folder, '--pending', '--overwrite', '-y') == 0  # 旧写法：只导出还没入库的
    sheet = load_workbook(target).worksheets[0]
    assert [sheet.cell(r, 4).value for r in range(2, sheet.max_row + 1) if sheet.cell(r, 4).value] == [DEVICES[1]['IMEI码']]


def test_installation_rules_and_manual_edits(installation, vision):  # 旧：test_installation_to_acceptance 的识别部分
    project, folder = installation
    assert run('scan', folder, '--model', 'codex', '-y') == 0
    rows, _, info = rec.load(folder)
    assert rows[0]['安装位置'] == '屋顶' and info['批次'] == '展厅/第一批'
    assert vision.calls()[0]['channel'] == 'codex'
    assert not lb.where(project)
    assert run('edit', folder, '--set', '安装位置=人工', '--device', IMEI0, '-y') == 0
    photo(folder, '0.jpg', color='red')
    assert run('batch', folder, '-y', '--ready') == 0
    assert [c['images'] for c in vision.calls()] == [['0.jpg', '1.jpg'], ['0.jpg']]
    assert rec.load(folder)[0][0]['安装位置'] == '人工'
    assert load_workbook(folder / '设备批量入库表.xlsx').worksheets[0]['B2'].value == '智控'
    assert run('import', folder, '-y') == 2 and not lb.where(project)  # 没给结果不登记


def test_result_file_and_custom_acceptance(installation, vision):  # 旧：同名
    project, folder = installation
    assert run('batch', folder, '-y') == 0
    result = folder / '结果.xlsx'
    book = Workbook()
    book.active.append(['IMEI码', '结果'])
    book.active.append([IMEI0, '成功'])
    book.active.append([DEVICES[1]['IMEI码'], '失败'])
    book.save(result)
    assert run('import', folder, '--result', result, '-y') == 0
    devices = lb.ListBook.open(project, create=False).devices()
    assert [d['IMEI码'] for d in devices] == [IMEI0]
    assert rec.load(folder)[0][1][rec.STATUS] == rec.FAILED
    tpl = folder / '验收模板.xlsx'
    book = Workbook()
    book.active.append(['示例'])
    book.active.append(['序号', '设备型号', 'IMEI码', '安装位置'])
    book.save(tpl)
    output = folder / '验收.xlsx'
    assert run('accept', project, '--template', tpl, '-o', output, '-y') == 0
    assert list(load_workbook(output).active.values)[2] == (1, '旧型号', IMEI0, '屋顶')
    assert len(vision.calls()) == 1


def test_external_photos_take_their_project_from_the_option(installation, tmp_path):  # 旧：同名
    project, folder = installation
    outside = folder.rename(tmp_path / '来自现场')
    assert rec.context(outside) == (outside, outside)
    assert rec.context(outside, project) == (project, outside)


def test_scan_refuses_a_conflicting_project_before_requesting_photos(installation, vision, capsys):  # 旧：同名
    project, folder = installation
    other = project.parent / '深圳_别的'
    code, out = run('scan', folder, '--project', other, '-y', capsys=capsys)
    assert code == 2 and '不同' in out and vision.calls() == []


def test_photo_model_is_the_set_one_unless_named(installation, vision, capsys):  # 旧：同名（预览不发图，看宣布的渠道）
    project, folder = installation
    for name in ('codex', 'claude'):
        assert run('config', '--set', f'读图渠道={name}', '-y') == 0
        code, out = run('scan', folder, '-n', capsys=capsys)
        assert code == 0 and f'发送给 {name} 识别' in out
    code, out = run('scan', folder, '--model', 'codex', '-n', capsys=capsys)
    assert f'发送给 codex 识别' in out and vision.calls() == []


GROUPED = {'devices': [dict(imei=IMEI0, type='无线数智液位表', location='主楼消防水池', date='2026-12-02', nameplate=0, install=1)], 'trash': []}


def test_batch_reuses_raw_reading_without_upload(installation, vision, tmp_path):  # 旧：同名
    project, folder = installation
    names = [p.name for p in photos.photos(folder)]
    out = tmp_path / '旧读数'
    out.mkdir()
    facts = [{'index': 0, 'kind': 'nameplate', 'imei': IMEI0, 'sn': '', 'iccid': '', 'watermark': '主楼消防水池', 'taken': '2026-12-02 17:48', 'file': names[0]},
             {'index': 1, 'kind': 'install', 'imei': '', 'sn': '', 'iccid': '', 'watermark': '主楼消防水池', 'taken': '2026-12-02 17:47', 'file': names[1]}]
    for name, data in ((photos.SAVED, {'照片目录': str(folder), '模型': 'codex', '照片': names}), ('照片读数.json', facts), ('归组.json', GROUPED)):
        (out / name).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    got = photos.saved_facts(out, folder)
    assert [f['devices'][0].get('安装位置') if f['devices'] else None for f in got] == ['主楼消防水池', '主楼消防水池']
    assert run('batch', folder, '--from-read', out, '-y') == 0 and vision.calls() == []
    assert load_workbook(folder / '设备批量入库表.xlsx').worksheets[0]['D2'].value == IMEI0
    first = photos.photos(folder)[0]
    os.utime(first, (out.stat().st_mtime + 10,) * 2)
    with pytest.raises(Exception, match='修改'):
        photos.saved_facts(out, folder)
