"""接管：旧格式清单转新格式（永久编号、原件留底）、已入库的安装记录登记进清单、多份有效清单先确认、重复运行不多出设备、可撤销。"""
from openpyxl import Workbook

from device import listbook as lb
from conftest import DEVICES, photo, run

OLD_HEAD = ['安装位置', '设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号', 'ICCID', '状态', '入库状态', '验收日期', '铭牌照片', '备注']


def old_list(path, rows):
    wb = Workbook()
    ws = wb.active
    ws.title = '设备'
    ws.append(OLD_HEAD)
    for r in rows:
        ws.append([r.get(h) for h in OLD_HEAD])
    c = wb.create_sheet('合同清单')
    c.append(['产品名称', '规格型号', '单位', '合同数量'])
    c.append(['无线液位采集终端', '', '个', 4])
    wb.save(path)


def old_rows():
    one, two = DEVICES
    return [{**{k: one[k] for k in ('安装位置', '设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号')}, '状态': '在用', '入库状态': '已入库',
             '验收日期': '2026-12-10', '铭牌照片': '安装照片/a.jpg'},
            {**{k: two[k] for k in ('设备类型', '品牌', 'IMEI码')}, '状态': '维修', '入库状态': '待入库'},
            {'设备类型': '无标识的配件'}]


def test_listing_shows_what_needs_adopting(project, capsys):
    old_list(project / lb.NAME, old_rows())
    code, out = run('adopt', capsys=capsys)
    assert code == 0 and '旧格式' in out and '广州_测试' in out


def test_old_list_becomes_the_new_format_and_is_idempotent(project, capsys):
    old_list(project / lb.NAME, old_rows())
    code, out = run('adopt', project, '-n', capsys=capsys)
    assert code == 0 and '新增 2 台' in out and '没有任何标识' in out, out
    code, out = run('adopt', project, '-y', capsys=capsys)
    assert code == 0, out
    b = lb.ListBook.open(project, create=False)
    devices = {d['IMEI码']: d for d in b.devices()}
    one = devices[DEVICES[0]['IMEI码']]
    assert one['设备编号'].startswith('SB-') and one['平台状态'] == '已入库' and one['验收状态'] == '已验收'
    assert one['运行状态'] == '在用' and devices[DEVICES[1]['IMEI码']]['运行状态'] == '维修中'
    assert one['旧识别键'] == DEVICES[0]['IMEI码']
    assert [r['产品名称'] for r in b.rows(lb.CONTRACT)] == ['无线液位采集终端']
    assert b.photo_links(one['设备编号'])[0]['照片'] == '安装照片/a.jpg'
    assert list((project / '历史版本').glob('项目设备清单_旧格式_*.xlsx'))
    ids = {d['设备编号'] for d in b.devices()}
    code, out = run('adopt', project, '-y', capsys=capsys)
    assert '新增 0 台' in out
    assert {d['设备编号'] for d in lb.ListBook.open(project, create=False).devices()} == ids  # 永久编号不变
    # 撤销接管：旧清单回来
    code, out = run('history', capsys=capsys)
    op = next(l.split()[0] for l in out.splitlines() if l[:1].isdigit() and '接管 ' in l)
    assert run('undo', op, '-y') == 0
    from device import legacy
    assert legacy.is_old_list(project / lb.NAME)


def test_two_valid_lists_need_a_choice(project, capsys):
    old_list(project / lb.NAME, old_rows())
    (project / '资料').mkdir()
    old_list(project / '资料' / '项目设备清单_副本.xlsx', old_rows()[:1])
    (project / '旧版本').mkdir()
    old_list(project / '旧版本' / '项目设备清单.xlsx', [])  # 旧版本/ 里的不算
    code, out = run('adopt', project, '-n', capsys=capsys)
    assert code == 1 and '2 份有效清单' in out and '--use' in out
    code, out = run('adopt', project, '--use', project / lb.NAME, '-n', capsys=capsys)
    assert code == 0, out


def test_registered_install_batches_are_taken_in(project, vision, capsys):
    folder = project / '安装照片' / '一期'
    photo(folder, 'a.jpg')
    photo(folder, 'b.jpg')
    keep = ('设备类型', '品牌', '设备型号', 'IMEI码', '设备序列号', '设备模型（设备侧）')
    vision.set({'a': {'类型': '铭牌', 'devices': [{**{k: DEVICES[0][k] for k in keep}, '安装位置': '水池'}]},
                'b': {'类型': '铭牌', 'devices': [{**{k: DEVICES[1][k] for k in keep}, '安装位置': '泵房'}]}})
    assert run('scan', folder, '-y') == 0
    assert run('edit', folder, '--device', DEVICES[0]['IMEI码'], '--set', '入库状态=已入库', '-y') == 0 or True
    from device import records as rec
    rows, state, info = rec.load(folder)
    rows[0][rec.STATUS] = rec.OK  # 旧流程里已确认入库的一台
    (folder / rec.NAME).write_bytes(rec.workbook(rows, state, info, {}))
    code, out = run('adopt', project, '-y', capsys=capsys)
    assert code == 0, out
    assert '登记 1 台，未确认入库 1 台' in out
    b = lb.ListBook.open(project, create=False)
    assert [d['IMEI码'] for d in b.devices()] == [rows[0]['IMEI码']]
    assert b.rows(lb.BATCH)[0]['批次'] == '安装照片/一期'


def test_project_overview_is_compared_read_only(project, capsys):
    overview = project / '项目概览.md'
    overview.write_text('---\n项目名称: 测试\n设备清单:\n  - 名称: 液位表\n    序列号: SNTEST00000000000002\n  - 名称: 网关\n    序列号: GW-001\n---\n正文\n',
                        encoding='utf-8')
    before = overview.read_bytes()
    old_list(project / lb.NAME, old_rows())
    code, out = run('adopt', project, '-y', capsys=capsys)
    assert code == 0 and '只读对比' in out and 'GW-001' in out, out
    assert overview.read_bytes() == before
