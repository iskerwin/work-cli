"""desk tests/devices/test_devices.py 台账、入库表、待确认清单部分逐条移植：旧写法（batch、import、回填）在独立进程里跑。
每个测试名后注明对应的旧测试；改了的地方写明原因。"""
import os
import subprocess
import sys
from datetime import date, datetime

import pytest
from openpyxl import Workbook, load_workbook

from device import xl
from conftest import DEVICES, LEDGER_COLS, NEW_IMEI, OPTIONS, make_ledger, make_template, run as inproc

PENDING_FIELDS = ('安装位置', '设备类型', '品牌', '设备型号', '设备模型（设备侧）', 'IMEI码', '设备序列号', 'ICCID', '安装日期')
RECOGNIZED = [
    {'安装位置': '主楼消防水池', '设备类型': '无线数智液位表', '品牌': '智控', '设备型号': 'ZK-109C-4GDY',
     '设备模型（设备侧）': '智控液位ZK-109C-4GDY', 'IMEI码': DEVICES[0]['IMEI码'], '设备序列号': DEVICES[0]['设备序列号'],
     'ICCID': DEVICES[0]['ICCID'], '安装日期': '2026-12-02'},
    {'安装位置': '主楼消防水泵房喷淋', '设备类型': '无线数智压力表', '品牌': '智控', '设备型号': 'ZK-109CY-4GDY',
     '设备模型（设备侧）': '智控液压ZK-109CY-4GDY', 'IMEI码': DEVICES[1]['IMEI码'], '设备序列号': DEVICES[1]['设备序列号'],
     'ICCID': '89860000000000H99999??', '安装日期': '2026-12-03'},
    {'安装位置': '附楼屋顶末端试水装置', '设备类型': '无线数智压力表', '品牌': '某品牌', '设备型号': 'ZK-109CY-4GDY',
     '设备模型（设备侧）': '智控液压ZK-109CY-4GDY', 'IMEI码': NEW_IMEI, '设备序列号': 'SN-NEW', 'ICCID': '89860000000000T00009',
     '安装日期': '2026-12-05'},
]


def run(*args):
    """独立进程里跑，和旧测试一样看退出码、stdout、stderr。环境变量已由 conftest 指到临时目录。"""
    return subprocess.run([sys.executable, '-m', 'device', *map(str, args)], capture_output=True, text=True, env=os.environ.copy())


def ledger_values(path):
    ws = load_workbook(path)[xl.LEDGER_SHEET]
    cols = xl.headers(ws, xl.HEADER_ROW)
    return {ws.cell(r, cols['IMEI码']).value: {c: ws.cell(r, cols[c]).value for c in LEDGER_COLS[2:]}
            for r in xl.table_rows(ws, xl.LEDGER_TABLE)}, ws.tables[xl.LEDGER_TABLE].ref


@pytest.fixture
def files(tmp_path):
    tmp = tmp_path / '广州_测试'
    tmp.mkdir()
    ledger, template = tmp / '台账.xlsx', tmp / '模板.xls'
    make_ledger(ledger, DEVICES)
    make_template(template)
    return tmp, ledger, template


@pytest.fixture
def exported(files):
    tmp, ledger, template = files
    r = run('batch', '--from', 'ledger', ledger, template, '-o', tmp / '入库表.xlsx', '-y')
    assert r.returncode == 0, r.stderr
    return tmp, ledger, template, tmp / '入库表.xlsx'


def test_export_writes_rows_and_dropdowns(exported):  # 旧：同名
    *_, out = exported
    book = load_workbook(out)
    ws = book.worksheets[0]
    rows = [[c.value for c in row] for row in ws.iter_rows(min_row=2, max_col=len(xl.PLATFORM))]
    rows = [row for row in rows if any(v is not None for v in row)]
    assert len(rows) == 2
    assert rows[0][xl.PLATFORM.index('SIM卡号')] == DEVICES[0]['ICCID']
    assert rows[0][xl.PLATFORM.index('SN码')] == DEVICES[0]['设备序列号']
    assert ws['D2'].data_type == 's' and ws['D2'].number_format == '@'
    assert [c.value for c in book['Sheet1']['A'][1:] if c.value] == OPTIONS['设备型号表']
    dv = {str(d.sqref): d.formula1 for d in ws.data_validations.dataValidation}
    assert dv.get('A2:A2001', '').startswith('Sheet1!$B$2')
    assert dv.get('I2:I2001', '').startswith('sheet6!')


def test_exported_table_works_as_next_template(exported):  # 旧：同名
    tmp, ledger, _, out = exported
    r = run('batch', '--from', 'ledger', ledger, out, '-o', tmp / '入库表2.xlsx', '-y')
    assert r.returncode == 0, r.stderr


def test_round_trip_is_lossless(exported):  # 旧：同名
    tmp, ledger, _, out = exported
    r = run('import', out, ledger, '-o', tmp / '回填.xlsx', '-y')
    assert r.returncode == 0, r.stderr
    assert ledger_values(ledger)[0] == ledger_values(tmp / '回填.xlsx')[0]


def test_import_updates_by_imei_and_appends(exported):  # 旧：同名
    tmp, ledger, _, out = exported
    wb = load_workbook(out)
    ws = wb.worksheets[0]
    ws['H2'] = 'SN-NEW'
    for col, v in enumerate(['无线数智压力表', '智控', 'ZK-109CY-4GDY', NEW_IMEI, '智控液压ZK-109CY-4GDY', '测试项目'], 1):
        ws.cell(4, col, v)
    wb.save(tmp / '改过.xlsx')
    r = run('回填', tmp / '改过.xlsx', ledger, '-o', tmp / '回填2.xlsx', '-y')
    assert r.returncode == 0, r.stderr
    after, ref = ledger_values(tmp / '回填2.xlsx')
    assert after['860000000000066']['设备序列号'] == 'SN-NEW'
    assert after[NEW_IMEI]['设备型号'] == 'ZK-109CY-4GDY'
    assert after['860000000000066']['安装位置'] == '主楼消防水池'
    assert ref.endswith('5')
    assert load_workbook(tmp / '回填2.xlsx')[xl.LEDGER_SHEET]['A5'].value == '=ROW()-2'


def test_bad_imei_check_digit_is_refused(files):  # 旧：同名
    tmp, _, template = files
    make_ledger(tmp / '坏.xlsx', [DEVICES[0], {**DEVICES[1], 'IMEI码': '865900087610578'}])
    r = run('batch', '--from', 'ledger', tmp / '坏.xlsx', template, '-o', tmp / 'x.xlsx', '-y')
    assert r.returncode == 2 and '校验位' in r.stderr, r.stderr


def test_missing_required_field_is_refused_unless_draft(files):  # 旧：同名
    tmp, _, template = files
    make_ledger(tmp / '缺.xlsx', [{**DEVICES[0], '品牌': None}])
    r = run('batch', '--from', 'ledger', tmp / '缺.xlsx', template, '-o', tmp / 'y.xlsx', '-y')
    assert r.returncode == 2 and '缺少品牌' in r.stderr, r.stderr
    r = run('batch', '--from', 'ledger', tmp / '缺.xlsx', template, '-o', tmp / 'y.xlsx', '--draft', '-y')
    assert r.returncode == 0, r.stderr


def test_existing_output_is_never_replaced(exported):  # 旧：同名，及 test_export_refuses_to_replace_existing_file
    _, ledger, template, out = exported
    before = out.read_bytes()
    r = run('batch', '--from', 'ledger', ledger, template, '-o', out, '-y')
    assert r.returncode == 2 and out.read_bytes() == before


def test_export_writes_nothing_without_confirm(files):  # 旧：同名（不在终端、没有 -y）
    tmp, ledger, template = files
    r = run('batch', '--from', 'ledger', ledger, template, '-o', tmp / 'n.xlsx')
    assert r.returncode == 3 and not (tmp / 'n.xlsx').exists() and '没执行' in r.stdout  # 旧版退出 0，现在和其他工具统一成 3


def test_names_follow_the_company_ledger_and_the_project_folder(work):  # 旧：同名（guide 的命名函数在 company、ledger 里）
    from device import company as co

    project = work / '甲｜A' / '01_客户项目' / '广州_测试'
    make_ledger(project.parent / '智慧消防设备台账_v1.9.xlsx', DEVICES)
    assert co.title(project) == '测试'
    assert co.next_version(project.parent / '智慧消防设备台账_v1.9.xlsx').name == '智慧消防设备台账_v1.10.xlsx'


def test_import_into_the_next_ledger_version(work):  # 旧：同名；不写 -o 时写台账下一版，原版不动
    group = work / '甲｜A' / '01_客户项目'
    ledger = group / '智慧消防设备台账_v1.0.xlsx'
    make_ledger(ledger, DEVICES)
    make_template(group / '设备批量入库表_20261201.xlsx')
    sheet = group / '设备批量入库表_20261207.xlsx'
    assert run('batch', '--from', 'ledger', ledger, group / '设备批量入库表_20261201.xlsx', '-o', sheet, '-y').returncode == 0
    wb = load_workbook(sheet)
    wb.worksheets[0].append(['无线数智压力表', '智控', 'ZK-109CY-4GDY', '861234567890127', '智控液压ZK-109CY-4GDY', '测试项目'])
    wb.save(sheet)
    r = run('import', sheet, ledger, '-y')
    assert r.returncode == 0, r.stderr
    new = group / '智慧消防设备台账_v1.1.xlsx'
    assert new.exists() and ledger.exists() and len(ledger_values(new)[0]) == 3


def checklist(path, devices=RECOGNIZED, project='测试'):
    wb = Workbook()
    wb.active.title = '待确认清单'
    wb.active.append(['确认', '项目名称', *PENDING_FIELDS])
    for d in devices:
        wb.active.append([None, project, *(d.get(f) for f in PENDING_FIELDS[:-1]), date.fromisoformat(d['安装日期'])])
    wb.save(path)


def mark(path, decisions):
    wb = load_workbook(path)
    ws = wb['待确认清单']
    head = [c.value for c in ws[1]]
    for r in range(2, ws.max_row + 1):
        ws.cell(r, 1).value = decisions.get(ws.cell(r, head.index('IMEI码') + 1).value)
    wb.save(path)


@pytest.fixture
def listed(files):
    tmp, ledger, _ = files
    checklist(tmp / '清单.xlsx')
    return tmp, ledger, tmp / '清单.xlsx'


def test_import_from_list_writes_only_confirmed_rows(listed):  # 旧：同名
    tmp, ledger, out = listed
    mark(out, {DEVICES[0]['IMEI码']: '确认', NEW_IMEI: '确认', DEVICES[1]['IMEI码']: '驳回'})
    r = run('import', out, ledger, '-o', tmp / '回填.xlsx', '-y')
    assert r.returncode == 0, r.stderr
    assert '新增 1 台' in r.stdout and '1 行没标「确认」' in r.stdout, r.stdout
    after, ref = ledger_values(tmp / '回填.xlsx')
    assert after[DEVICES[0]['IMEI码']]['安装日期'] == datetime(2026, 12, 2)
    assert after[DEVICES[1]['IMEI码']]['安装位置'] == '主楼水泵房喷淋'
    new = after[NEW_IMEI]
    assert (new['安装位置'], new['项目名称'], new['所属项目（设备侧）'], new['状态']) == ('附楼屋顶末端试水装置', '测试', '测试项目', '在用')
    assert ref.endswith('5')


def test_import_refuses_a_confirmed_row_with_unclear_characters(listed):  # 旧：同名
    tmp, ledger, out = listed
    mark(out, {DEVICES[1]['IMEI码']: '确认'})
    r = run('import', out, ledger, '-o', tmp / '回填.xlsx', '-y')
    assert r.returncode == 2 and 'ICCID还有看不清的字符' in r.stderr, r.stderr
    assert not (tmp / '回填.xlsx').exists()


def test_a_new_device_takes_its_projects_values_in_a_ledger_of_many_projects(files):  # 旧：同名
    tmp, ledger, _ = files
    other = tmp.with_name('深圳_别的')
    other.mkdir()
    make_ledger(ledger, [*DEVICES, {**DEVICES[0], 'IMEI码': '860000000000058', '所属项目（设备侧）': '别的平台项目'}])
    book = load_workbook(ledger)
    book[xl.LEDGER_SHEET].cell(5, 3).value = '别的项目'
    book.save(ledger)
    checklist(other / '清单.xlsx', project='别的项目')
    mark(other / '清单.xlsx', {NEW_IMEI: '确认'})
    r = run('import', other / '清单.xlsx', ledger, '-o', tmp / '回填.xlsx', '-y')
    assert r.returncode == 0, r.stderr
    new = ledger_values(tmp / '回填.xlsx')[0][NEW_IMEI]
    assert (new['项目名称'], new['所属项目（设备侧）']) == ('别的项目', '别的平台项目')


def test_import_tolerates_ledger_devices_without_imei(exported):  # 旧：同名
    tmp, _, _, out = exported
    make_ledger(tmp / '含服务器.xlsx', [*DEVICES, {'设备类型': '慧芯智算微型服务器', '设备序列号': 'SNTEST0000011'}])
    r = run('import', out, tmp / '含服务器.xlsx', '-o', tmp / '回填.xlsx', '-y')
    assert r.returncode == 0, r.stderr
    r = run('batch', '--from', 'ledger', tmp / '含服务器.xlsx', out, '-o', tmp / '导出.xlsx', '-y')
    assert r.returncode == 0, r.stderr
    assert '跳过 1 台没有 IMEI 的设备' in r.stdout and '序列号 SNTEST0000011' in r.stdout
    assert load_workbook(tmp / '导出.xlsx').worksheets[0].max_row == len(DEVICES) + 1


def test_cli_offers_the_confirmed_list(work):  # 旧：同名；guide 的文件挑选改成 import 时自动找唯一台账
    group = work / '甲｜A' / '01_客户项目'
    ledger = group / '智慧消防设备台账_v1.0.xlsx'
    make_ledger(ledger, DEVICES)
    out = group / '广州_测试' / '测试设备待确认清单_20261206.xlsx'
    checklist(out, RECOGNIZED[:1])
    mark(out, {DEVICES[0]['IMEI码']: '确认'})
    r = run('import', out, '-y')
    assert r.returncode == 0, r.stderr
    assert (group / '智慧消防设备台账_v1.1.xlsx').exists()


def test_a_generated_file_is_undoable(files):  # 旧：test_a_generated_file_is_remembered_for_the_shared_undo（共享撤销改成 device 自己的历史）
    tmp, ledger, template = files
    out = tmp / '设备批量入库表_20261207.xlsx'
    assert run('batch', '--from', 'ledger', ledger, template, '-o', out, '-y').returncode == 0
    assert run('undo', '-y').returncode == 0 and not out.exists()
