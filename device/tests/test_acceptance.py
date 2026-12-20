"""验收：按合同逐台附照片的 A4 验收单（旧测试移植）、按批次或待验收的范围、材料、增项、核对，以及签收日期才改验收状态。"""
import zipfile
from datetime import date

import pytest
from openpyxl import Workbook, load_workbook
from PIL import Image

from device import DeviceError, acceptance, listbook as lb
from conftest import DEVICES, NEW_IMEI, run

ValueError = DeviceError  # 旧测试里的 ValueError 现在是 DeviceError
RECOGNIZED = [
    {'安装位置': '主楼消防水池', '设备类型': '无线数智液位表', '品牌': '智控', '设备型号': 'ZK-109C-4GDY',
     'IMEI码': DEVICES[0]['IMEI码'], '设备序列号': DEVICES[0]['设备序列号'], '安装日期': '2026-12-02', '照片': {'铭牌': ['a.jpg']}},
    {'安装位置': '主楼消防水泵房喷淋', '设备类型': '无线数智压力表', '品牌': '智控', '设备型号': 'ZK-109CY-4GDY',
     'IMEI码': DEVICES[1]['IMEI码'], '设备序列号': DEVICES[1]['设备序列号'], '安装日期': '2026-12-03',
     '照片': {'铭牌': ['b1.jpg', 'b2.jpg'], '现场': ['b3.jpg']}},
    {'安装位置': '附楼屋顶末端试水装置', '设备类型': '无线数智压力表', '品牌': '某品牌', '设备型号': 'ZK-109CY-4GDY',
     'IMEI码': NEW_IMEI, '设备序列号': 'SN-NEW', '安装日期': '2026-12-05'},
]
CONTRACT = [['序号', '产品系列', '产品名称', '单位', '数量', '单价'],
            ['消防主机远程控制功能设备安装费用'],
            ['1', '值班机器人', '消防控制室值班机器人（协议式）', '台', '1', '8,800.00'],
            ['2', '数据采集设备', '无线水压采集终端', '个', '1', '478'],
            ['3', '数据采集设备', '无线液位采集终端', '个', '4', '655'],
            ['4', '配置系统', None, '项', '1', '1,000.00'],
            ['总计', None, None, None, None, '28672']]


def with_contract(items):
    return [{**item, '合同项': name} for item, name in
            zip(items, ('无线液位采集终端', '无线水压采集终端', '无线水压采集终端'))]


def docx_contract(path, rows):
    """A .docx whose one table holds `rows`; a None cell widens the cell before it (gridSpan)."""
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    def tr(row):
        cells, i = [], 0
        while i < len(row):
            span = 1
            while i + span < len(row) and row[i + span] is None:
                span += 1
            pr = f'<w:tcPr><w:gridSpan w:val="{span}"/></w:tcPr>' if span > 1 else ''
            cells.append(f'<w:tc>{pr}<w:p><w:r><w:t>{row[i] or ""}</w:t></w:r></w:p></w:tc>')
            i += span
        return f'<w:tr>{"".join(cells)}</w:tr>'
    body = f'<w:document {w}><w:body><w:tbl>{"".join(tr(r) for r in rows)}</w:tbl></w:body></w:document>'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('word/document.xml', body)


@pytest.fixture
def accepted(tmp_path):
    tmp = tmp_path
    contract = tmp / '采购清单.xlsx'
    wb = Workbook()
    for row in CONTRACT:
        wb.active.append(row)
    wb.save(contract)
    Image.new('RGB', (300, 400), 'red').save(tmp / 'a.jpg')
    robot = {'合同项': '消防控制室值班机器人（协议式）', '安装位置': '消防控制室', '安装日期': '2026-12-07',
             '照片': {'现场': ['a.jpg']}, '验收备注': '照片无铭牌'}
    book = Workbook()
    groups = acceptance.group([*with_contract(RECOGNIZED), robot], acceptance.contract_items(contract))
    missing = acceptance.add_sheet(book, groups, tmp, '测试', contract.stem)
    book.save(tmp / '测试_验收单_设备安装.xlsx')
    return tmp / '测试_验收单_设备安装.xlsx', missing


def form_rows(path):
    ws = load_workbook(path)[acceptance.SHEET]
    return ws, [[ws.cell(r, c).value for c in range(1, len(acceptance.COLUMNS) + 1)] for r in range(5, ws.max_row + 1)]


def test_acceptance_sheet_follows_the_contract(accepted):
    out, missing = accepted
    assert load_workbook(out).sheetnames[0] == acceptance.SHEET
    ws, rows = form_rows(out)
    head = [c for c, _ in acceptance.COLUMNS]
    col = head.index
    items = [(r[col('产品名称')], r[col('合同数量')], r[col('实装数量')]) for r in rows if r[col('产品名称')]]
    assert items[:4] == [('消防控制室值班机器人（协议式）', 1, 1), ('无线水压采集终端', 1, 2),
                         ('无线液位采集终端', 4, 1), ('配置系统', 1, None)]
    assert not any(r[0] == '总计' for r in rows)
    pressure = next(i for i, r in enumerate(rows) if r[col('产品名称')] == '无线水压采集终端')
    assert rows[pressure][col('备注')] == '比合同多 1个'
    assert {rows[pressure][col('IMEI / 序列号')], rows[pressure + 1][col('IMEI / 序列号')]} == \
        {DEVICES[1]['IMEI码'], NEW_IMEI}
    assert rows[0][col('IMEI / 序列号')] == '照片无铭牌' and rows[0][col('备注')] == '照片无铭牌'
    assert len(ws._images) == 2, 'the robot photo and the first nameplate are embedded'
    assert len(missing) == 2 and rows[pressure][col('铭牌照片')] == '找不到 b1.jpg'
    assert ws.cell(5 + pressure, col('符合') + 1).value == '☐'


def test_acceptance_sheet_prints_on_a4_width_at_full_size(accepted):
    ws, _ = form_rows(accepted[0])
    px = sum(int(w * 7 + 5) for _, w in acceptance.COLUMNS)
    usable = (297 / 25.4 - ws.page_margins.left - ws.page_margins.right) * 96
    assert px <= usable
    assert (str(ws.page_setup.paperSize), ws.page_setup.orientation) == (ws.PAPERSIZE_A4, 'landscape')
    assert ws.print_title_rows in ('$3:$4', '3:4')


def test_unknown_contract_item_is_refused(tmp_path):
    contract = tmp_path / '合同.docx'
    docx_contract(contract, CONTRACT)
    items = acceptance.contract_items(contract)
    assert items[-1]['产品名称'] == '配置系统'
    with pytest.raises(ValueError, match='「合同项」不在合同清单里'):
        acceptance.group([{**RECOGNIZED[0], '合同项': '水压表'}], items)


def test_without_a_contract_devices_group_by_type():
    groups = acceptance.group(RECOGNIZED, None)
    assert [(c['产品名称'], c['数量'], len(devices)) for c, devices in groups] == \
        [('无线数智液位表', None, 1), ('无线数智压力表', None, 2)]




@pytest.fixture
def listed(project):
    for d, place, contract in ((DEVICES[0], '主楼消防水池', '无线液位采集终端'), (DEVICES[1], '水泵房', '无线水压采集终端')):
        assert run('add', project, '--set', f'IMEI码={d["IMEI码"]}', '--set', f'设备类型={d["设备类型"]}', '--set', f'合同项={contract}',
                   '--set', f'安装位置={place}', '--set', '安装批次=一期', '--set', '安装状态=已安装', '-y') == 0
    assert run('add', project, '--set', f'IMEI码={NEW_IMEI}', '--set', '设备类型=无线数智压力表', '--set', '合同项=声光报警器',
               '--set', '安装批次=二期', '-y') == 0
    for name, n in (('无线液位采集终端', 4), ('无线水压采集终端', 1)):
        assert run('add', project, '--kind', '合同', '--set', f'产品名称={name}', '--set', f'合同数量={n}', '-y') == 0
    return project


def test_generating_a_form_does_not_change_states_and_scope_follows_batch(listed, capsys):
    code, out = run('accept', listed, '--batch-name', '一期', '-y', capsys=capsys)
    assert code == 0, out
    form = next(listed.glob('*验收清单_安装_一期_*.xlsx'))
    assert '2 台' in out and '不改变验收状态' in out
    assert all(d['验收状态'] == '待验收' for d in lb.ListBook.open(listed, create=False).devices())
    code, out = run('accept', listed, '--batch-name', '一期', '-y', capsys=capsys)
    assert code == 2 and '-o' in out  # 不覆盖已有验收单
    assert form.exists()


def test_confirm_date_marks_only_the_chosen_devices(listed, capsys):
    code, out = run('accept', listed, '--confirm-date', '2026-12-17', '--device', DEVICES[0]['IMEI码'], '-y', capsys=capsys)
    assert code == 0, out
    states = {d['IMEI码']: (d['验收状态'], d['验收日期']) for d in lb.ListBook.open(listed, create=False).devices()}
    assert states[DEVICES[0]['IMEI码']] == ('已验收', '2026-12-17') and states[DEVICES[1]['IMEI码']] == ('待验收', '')
    code, out = run('accept', listed, '--confirm-date', '17/12/2026', '-y', capsys=capsys)
    assert code == 2 and 'YYYY-MM-DD' in out
    code, out = run('accept', listed, '--pending', '--batch-name', '一期', '-o', listed / 'p.xlsx', '-y', capsys=capsys)
    assert code == 0 and '1 台' in out  # 部分验收后，只剩没验收的


def test_check_extra_and_material_styles(listed, capsys):
    assert run('add', listed, '--kind', '材料', '--set', '名称=RVV2*1.0', '--set', '数量=100', '-y') == 0
    assert run('accept', listed, '--style', '核对', '-o', listed / 'c.xlsx', '-y') == 0
    rows = list(load_workbook(listed / 'c.xlsx').active.iter_rows(min_row=2, values_only=True))
    diff = {r[0]: r[3] for r in rows}
    assert diff['无线液位采集终端'] == '-3' and diff['无线水压采集终端'] == '0' and diff['声光报警器（合同外）'] == '+1'
    assert run('accept', listed, '--style', '增项', '-o', listed / 'e.xlsx', '-y') == 0
    rows = list(load_workbook(listed / 'e.xlsx').active.iter_rows(min_row=2, values_only=True))
    assert [r[4] for r in rows] == [NEW_IMEI]
    assert run('accept', listed, '--style', '材料', '-o', listed / 'm.xlsx', '-y') == 0
    assert load_workbook(listed / 'm.xlsx').sheetnames == ['材料清单', '设备清单']


def test_contract_file_mismatch_is_refused(listed, tmp_path, capsys):
    contract = tmp_path / '合同.docx'
    docx_contract(contract, CONTRACT)
    code, out = run('accept', listed, '--contract', contract, '-o', tmp_path / 'x.xlsx', '-y', capsys=capsys)
    assert code == 2 and '不在合同清单里' in out
