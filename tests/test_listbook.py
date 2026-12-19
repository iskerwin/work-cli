"""项目设备清单（权威 Excel）：永久编号、多标识、点位可选、独立状态与操作联动、偶发维护；手改不丢、索引可删可重建。"""
import pytest
from openpyxl import load_workbook
from openpyxl.worksheet.datavalidation import DataValidation

from device import index, listbook as lb
from conftest import DEVICES, NEW_IMEI, run

ONE = DEVICES[0]


def add(project, capsys=None, **values):
    args = ['add', project, '-y'] + [x for k, v in values.items() for x in ('--set', f'{k}={v}')]
    return run(*args, capsys=capsys)


def book(project):
    return lb.ListBook.open(project, project / lb.NAME, create=False)


@pytest.fixture
def listed(project):
    assert add(project, 设备类型='液位表', IMEI码=ONE['IMEI码'], 设备序列号=ONE['设备序列号'], ICCID=ONE['ICCID']) == 0
    assert add(project, 设备类型='服务器', 设备序列号='SN-SERVER') == 0  # 没有 IMEI 的资产也能登记
    return project


def ident(project, text):
    return book(project).resolve(text)


def test_add_gives_permanent_ids_and_default_states(listed):
    b = book(listed)
    devices = b.devices()
    assert len(devices) == 2 and all(d['设备编号'].startswith('SB-') for d in devices)
    assert devices[0]['运行状态'] == '备用' and devices[0]['安装状态'] == '待安装'
    assert devices[0]['平台状态'] == '待入库' and devices[0]['验收状态'] == '待验收'
    assert b.resolve('序列号 SN-SERVER') == devices[1]['设备编号']
    sheets = load_workbook(listed / lb.NAME).sheetnames
    for name in (lb.SUMMARY, lb.DEVICE, lb.BULK, lb.MATERIAL, lb.LOG, lb.OPTIONS):
        assert name in sheets
    assert lb.PLATFORM not in sheets and lb.NETWORK not in sheets  # 消防平台、网络信息按需才出现


def test_same_identifier_is_not_added_twice_and_conflicts_are_not_merged(listed, capsys):
    code, out = add(listed, capsys=capsys, IMEI码=ONE['IMEI码'])
    assert code == 2 and '已有这台设备' in out
    code, out = add(listed, capsys=capsys, IMEI码=ONE['IMEI码'], 设备序列号='SN-SERVER')
    assert code == 2 and '没有合并' in out
    assert len(book(listed).devices()) == 2


def test_imei_backfill_and_sim_swap_keep_the_same_device(listed, capsys):
    server = ident(listed, '序列号 SN-SERVER')
    code, out = run('edit', listed, '--device', server, '--set', f'IMEI码={NEW_IMEI}', '-y', capsys=capsys)
    assert code == 0, out
    one = ident(listed, ONE['IMEI码'])
    assert run('edit', listed, '--device', one, '--set', 'ICCID=89860000000000T00099', '-y') == 0
    b = book(listed)
    assert len(b.devices()) == 2
    assert b.device(server)['IMEI码'] == NEW_IMEI and b.device(one)['ICCID'] == '89860000000000T00099'
    # 履历里留着原值
    log = [e for e in b.rows(lb.LOG) if e['对象'] == one and e['字段'] == 'ICCID']
    assert log and log[-1]['原值'] == ONE['ICCID']


def test_bad_imei_and_locked_states_are_refused(listed, capsys):
    one = ident(listed, ONE['IMEI码'])
    code, out = run('edit', listed, '--device', one, '--set', 'IMEI码=860000000000067', '-y', capsys=capsys)
    assert code == 2 and 'IMEI' in out
    code, out = run('edit', listed, '--device', one, '--set', '平台状态=已入库', '-y', capsys=capsys)
    assert code == 2 and 'platform import' in out
    code, out = run('edit', listed, '--device', one, '--set', '验收状态=已验收', '-y', capsys=capsys)
    assert code == 2 and '--confirm-date' in out
    code, out = run('edit', listed, '--device', one, '--set', '运行状态=坏了', '-y', capsys=capsys)
    assert code == 2


def test_install_move_remove_link_points_and_states(listed, capsys):
    one = ident(listed, ONE['IMEI码'])
    assert run('point', listed, 'add', 'P-01', '--set', '点位名称=一层水池', '--set', '安装位置=一层水池间', '-y') == 0
    assert run('point', listed, 'add', 'P-02', '--set', '点位名称=二层', '-y') == 0
    assert run('install', listed, one, '安装', '--point', 'P-01', '-y') == 0
    d = book(listed).device(one)
    assert d['安装状态'] == '已安装' and d['运行状态'] == '在用' and d['点位编号'] == 'P-01' and d['安装位置'] == '一层水池间'
    assert book(listed).table(lb.POINT).find('点位编号', 'P-01').values['当前设备'] == one
    # 点位上已有设备时另一台不能装上去
    server = ident(listed, '序列号 SN-SERVER')
    code, out = run('install', listed, server, '安装', '--point', 'P-01', '-y', capsys=capsys)
    assert code == 2 and '已装有' in out
    assert run('install', listed, one, '移机', '--point', 'P-02', '--location', '二层', '-y') == 0
    points = {p['点位编号']: p for p in book(listed).rows(lb.POINT)}
    assert points['P-01']['当前设备'] == '' and points['P-02']['当前设备'] == one
    assert run('install', listed, one, '拆除', '-y') == 0
    d = book(listed).device(one)
    assert d['安装状态'] == '已拆除' and d['运行状态'] == '停用' and d['点位编号'] == ''
    # 平台、验收状态独立，不随安装变化
    assert d['平台状态'] == '待入库' and d['验收状态'] == '待验收'


def test_points_are_optional(listed):
    server = ident(listed, '序列号 SN-SERVER')
    assert run('install', listed, server, '安装', '--location', '机房', '-y') == 0
    assert book(listed).device(server)['安装状态'] == '已安装'
    assert lb.POINT not in load_workbook(listed / lb.NAME).sheetnames


def test_service_states_and_replacement_on_the_same_point(listed, capsys):
    one = ident(listed, ONE['IMEI码'])
    assert run('point', listed, 'add', 'P-01', '-y') == 0
    assert run('install', listed, one, '安装', '--point', 'P-01', '--location', '水池', '-y') == 0
    assert run('service', listed, one, '维修', '--note', '电池', '-y') == 0
    assert book(listed).device(one)['运行状态'] == '维修中'
    assert run('service', listed, one, '恢复', '-y') == 0
    assert run('service', listed, one, '质保', '--note', '到期 2027-12-01', '-y') == 0
    # 更换：新设备未登记时用 --set 写标识，继承类型，装到原点位；旧设备拆下
    code, out = run('service', listed, one, '更换', '--set', f'IMEI码={NEW_IMEI}', '-y', capsys=capsys)
    assert code == 0, out
    b = book(listed)
    new = b.resolve(NEW_IMEI)
    assert b.device(new)['点位编号'] == 'P-01' and b.device(new)['安装位置'] == '水池' and b.device(new)['设备类型'] == '液位表'
    assert b.device(one)['安装状态'] == '已拆除' and b.device(one)['运行状态'] == '停用'
    assert b.table(lb.POINT).find('点位编号', 'P-01').values['当前设备'] == new
    events = [e['事件'] for e in b.rows(lb.LOG) if e['对象'] == one]
    assert '维修' in events and '恢复' in events and '质保' in events and '更换（换下）' in events
    assert run('service', listed, one, '报废', '-y') == 0
    code, out = run('install', listed, one, '安装', '--location', 'x', '-y', capsys=capsys)
    assert code == 2 and '报废' in out


def test_material_handover_is_not_counted_twice(listed, capsys):
    assert run('add', listed, '--kind', '材料', '--set', '名称=RVV2*1.0', '--set', '数量=100', '--set', '交接记录编号=JJ-001', '-y') == 0
    code, out = run('add', listed, '--kind', '材料', '--set', '名称=RVV2*1.0', '--set', '数量=100', '--set', '交接记录编号=JJ-001', '-y', capsys=capsys)
    assert code == 0 and '不重复计数' in out
    assert len(book(listed).rows(lb.MATERIAL)) == 1


def test_network_info_refuses_passwords(listed, capsys):
    one = ident(listed, ONE['IMEI码'])
    code, out = run('edit', listed, '--device', one, '--set', '凭据引用=密码=123456', '-y', capsys=capsys)
    assert code == 2 and 'vault' in out
    assert run('edit', listed, '--device', one, '--set', 'IP地址=10.0.0.8', '--set', '凭据引用=vault:设备/液位表', '-y') == 0
    assert lb.NETWORK in load_workbook(listed / lb.NAME).sheetnames


def test_hand_edits_formulas_validations_and_extra_sheets_survive(listed):
    path = listed / lb.NAME
    wb = load_workbook(path)
    ws = wb[lb.DEVICE]
    ws.column_dimensions['M'].width = 33
    ws['AZ1'] = '自己加的列'
    ws['AZ2'] = '=LEN(F2)'
    dv = DataValidation(type='list', formula1='"甲,乙"')
    dv.add('AZ3:AZ10')
    ws.add_data_validation(dv)
    wb.create_sheet('我的备注')['A1'] = '别动我'
    wb.save(path)
    one = ident(listed, ONE['IMEI码'])
    assert run('edit', listed, '--device', one, '--set', '备注=复核', '-y') == 0
    wb = load_workbook(path)
    ws = wb[lb.DEVICE]
    assert ws['AZ2'].value == '=LEN(F2)' and ws.column_dimensions['M'].width == 33
    assert any('AZ3' in str(d.sqref) for d in ws.data_validations.dataValidation)
    assert wb['我的备注']['A1'].value == '别动我'
    assert book(listed).device(one)['备注'] == '复核'


def test_open_in_excel_lock_file_stops_writes(listed, capsys):
    one = ident(listed, ONE['IMEI码'])
    (listed / f'~${lb.NAME}').write_text('lock')
    code, out = run('edit', listed, '--device', one, '--set', '备注=x', '-y', capsys=capsys)
    assert code == 2 and 'Excel' in out


def test_index_is_disposable_and_follows_hand_edits(listed, capsys):
    code, out = run('list', '--json', capsys=capsys)
    assert code == 0 and out.count('"设备编号"') == 2
    # 在 Excel 里手改位置
    path = listed / lb.NAME
    wb = load_workbook(path)
    ws = wb[lb.DEVICE]
    head = [c.value for c in ws[1]]
    ws.cell(2, head.index('安装位置') + 1, '手改的位置')
    wb.save(path)
    code, out = run('list', '--query', '手改的位置', capsys=capsys)
    assert code == 0 and '1 台' in out
    before = run('list', '--json', capsys=capsys)[1]
    assert index.drop()
    code, out = run('check', '--rebuild', capsys=capsys)
    assert '索引已删除' not in out or code in (0, 1)
    assert run('list', '--json', capsys=capsys)[1] == before


def test_cross_project_same_identifier_is_reported_not_paired(work, listed, capsys):
    other = work / '乙｜B' / '01_客户项目' / '广州_测试'
    assert add(other, 设备类型='液位表', IMEI码=ONE['IMEI码']) == 0
    code, out = run('check', capsys=capsys)
    assert code == 1 and '跨项目' in out
    code, out = run('show', ONE['IMEI码'], capsys=capsys)
    assert code == 2 and '不自动配对' in out


def test_check_reports_problems_and_exit_code(listed, capsys):
    code, out = run('check', listed, capsys=capsys)
    assert code == 0, out
    path = listed / lb.NAME
    wb = load_workbook(path)
    ws = wb[lb.DEVICE]
    head = [c.value for c in ws[1]]
    ws.cell(3, head.index('IMEI码') + 1, ONE['IMEI码'])  # 手改出重复 IMEI
    wb.save(path)
    code, out = run('check', listed, capsys=capsys)
    assert code == 1 and '出现在 2 台设备上' in out


def test_backup_and_restore_are_undoable(listed, capsys):
    code, out = run('backup', listed, '-y', capsys=capsys)
    assert code == 0, out
    copies = list((listed / '历史版本').glob('项目设备清单_*.xlsx'))
    assert len(copies) == 1
    assert lb.where(listed) == [listed / lb.NAME]  # 历史版本/ 不算有效清单
    one = ident(listed, ONE['IMEI码'])
    assert run('edit', listed, '--device', one, '--set', '备注=改了', '-y') == 0
    assert run('backup', listed, '--restore', copies[0].name, '-y') == 0
    assert book(listed).device(one)['备注'] == ''


def test_dry_run_writes_nothing(listed, capsys):
    path = listed / lb.NAME
    before = path.read_bytes()
    one = ident(listed, ONE['IMEI码'])
    code, out = run('edit', listed, '--device', one, '--set', '备注=x', '-n', capsys=capsys)
    assert code == 0 and '仅预览' in out and path.read_bytes() == before


def test_material_return_is_its_own_handover_record(listed):
    assert run('add', listed, '--kind', '材料', '--set', '名称=RVV2*1.0', '--set', '数量=100', '--set', '交接记录编号=JJ-001', '-y') == 0
    assert run('add', listed, '--kind', '材料', '--set', '名称=RVV2*1.0', '--set', '数量=20', '--set', '状态=已退回',
               '--set', '交接记录编号=JJ-002', '-y') == 0
    rows = book(listed).rows(lb.MATERIAL)
    assert [(r['状态'], r['数量']) for r in rows] == [('已领用', '100'), ('已退回', '20')]
