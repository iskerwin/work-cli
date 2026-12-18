"""device points: a 海湾 point table (.xls, as the host exports it) into the platform's 点位导入模版."""
import subprocess
import sys

import pytest
import xlwt
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.datavalidation import DataValidation

from device import points

BUS = [  # 控制器地址, 回路, 一次码, 分区, 设备编码, 设备类型, 设备特性, 设备注释, 是否注册
    ('1', '1', '1', '000-未定义分区', '031001', '03-点型感烟', '01-灵敏度', '三楼308', '否'),
    ('1', '1', '2', '000-未定义分区', '031002', '03-点型感烟', '01-灵敏度', '主楼三层310房感烟', '否'),
    ('1', '2', '45', '000-未定义分区', '017045', '27-卷帘门下', '01-电平输出', '附楼1层走廊', '否'),
    ('1', '3', '7', '000-未定义分区', '991007', '03-点型感烟', '01-灵敏度', '地下室泵房', '否'),
    ('1', '7', '164', '000-未定义分区', '017164', '2', '01-灵敏度', '附楼一层厨房感温', '否'),
    ('1', '4', '9', '000-未定义分区', '003009', '03-点型感烟', '00-未定义', '', '否'),
    ('1', '5', '23', '000-未定义分区', '006023', '00-未定义', '00-未定义', '', '否'),
    ('1', '8', '107', '000-未定义分区', '000000', '03-点型感烟', '00-未定义', '某处', '否'),
    ('1', '2', '14', '000-未定义分区', '101014', '04-报警接口', '00-未定义', '1003气火警', '否'),
]
PANEL = [  # 控制器地址, 盘号, 一次码, 分区, 设备编码, 设备类型, 设备特性, 功能开关, 设备注释
    ('1', '1', '001', '0-未定义分区', '001001', '16-消火栓泵', '01-电平', '01-检线开启', '水泵房'),
    ('1', '1', '003', '0-未定义分区', '001003', '00-未定义', '未定义', '00-检线关闭', ''),
]


def write_sheet(book, name, header, rows):
    sheet = book.add_sheet(name)
    sheet.write(0, 0, f'{name}共({len(rows)})条')
    for c, v in enumerate(header):
        sheet.write(1, c, v)
    for r, row in enumerate(rows, 2):
        for c, v in enumerate(row):
            sheet.write(r, c, v)


@pytest.fixture
def files(tmp_path):
    table = tmp_path / '点位表.xls'
    book = xlwt.Workbook()
    write_sheet(book, '设备定义', ['控制器地址', '回路', '一次码', '分区', '设备编码', '设备类型', '设备特性',
                                   '设备注释', '是否注册'], BUS)
    write_sheet(book, '直控盘定义', ['控制器地址', '盘号', '一次码', '分区', '设备编码', '设备类型', '设备特性',
                                     '功能开关', '设备注释'], PANEL)
    book.save(table)
    template = tmp_path / '模版.xlsx'
    wb = Workbook()
    ws = wb.active
    ws.title = '消防终端设备点位批量导入模版'
    ws.append(points.COLUMNS)
    ws.append(['消控室吹风机1', '一层', '风机', 2, '66-1', '1', '是', '166-2', '166-2', 1])
    dv = DataValidation(type='list', formula1='"是,否"')
    dv.add('G2:G1048576')
    ws.add_data_validation(dv)
    wb.save(template)
    return table, template, tmp_path / '导入表.xlsx'


def run(*args):
    return subprocess.run([sys.executable, '-m', 'device', 'points', *map(str, args)],
                          capture_output=True, text=True)


def rows(path):
    return list(load_workbook(path).active.iter_rows(min_row=2, values_only=True))


def test_gst5000h_writes_points_names_and_places(files):
    table, template, out = files
    done = run(table, template, '-o', out, '-y', '--host', '海湾-GST5000H')
    assert done.returncode == 0, done.stderr
    got = {r[4]: r for r in rows(out)}
    assert got['1-031001-001#003'][:7] == ('三楼308感烟', '三楼', '感烟', 1, '1-031001-001#003', '1', '否')
    assert got['1-031002-002#003'][0] == '主楼三层310房感烟'           # 注释里已有设备词，不重复补
    assert got['2-017045-045#027'][1:3] == ('附楼一层', '卷帘门下')      # 数字楼层写成中文
    assert got['2-017045-045#027'][6] == '是'
    assert got['3-991007-007#003'][0] == '地下室泵房感烟'                # 「泵房」不算设备词
    assert got['7-017164-164#002'][2] == '感温'                        # 只导出代码的类型
    assert got['81-001001-001#016'][:4] == ('水泵房消火栓泵', '水泵房', '消火栓泵', 2)
    assert got['2-101014-014#004'][1] == '1003气火警'                   # 认不出楼层，位置照抄注释
    assert len(got) == 7                                                # 未定义、000000、缺注释都不导入
    assert [r[9] for r in rows(out)] == list(range(1, 8))
    sheet = load_workbook(out).active
    assert any(dv.formula1 == '"是,否"' for dv in sheet.data_validations.dataValidation)
    missing = rows(out.with_name('导入表_缺注释.xlsx'))
    assert missing == [(4, 9, '003009', '感烟', '4-003009-009#003', None, None)]
    assert '待验证' in done.stdout and '1003气火警' in done.stdout


def test_keep_missing_imports_points_without_a_note(files):
    table, template, out = files
    done = run(table, template, '-o', out, '-y', '--host', '海湾-GST5000H', '--keep-missing')
    assert done.returncode == 0, done.stderr
    got = {r[4]: r for r in rows(out)}
    assert got['4-003009-009#003'][:3] == ('4回路009号感烟', '待补注释', '感烟')
    assert len(got) == 8
    assert out.with_name('导入表_缺注释.xlsx').exists() and '已导入' in done.stdout


def test_new_gb_format(files):
    table, template, out = files
    assert run(table, template, '-o', out, '-y', '--host', '海湾-GST5000H-新国标').returncode == 0
    assert {r[4] for r in rows(out)} >= {'031001001-3', '001001001-16'}


def test_host_with_rule_only_is_refused(files):
    table, template, out = files
    done = run(table, template, '-o', out, '-y', '--host', '青鸟')
    assert done.returncode == 2 and '只有规则' in done.stderr and not out.exists()


def test_wrong_template_and_existing_output_are_refused(files, tmp_path):
    table, template, out = files
    other = tmp_path / '别的表.xlsx'
    Workbook().save(other)
    assert '不是点位批量导入模版' in run(table, other, '-o', out, '-y', '--host', '海湾-GST5000H').stderr
    out.write_bytes(b'')
    assert '尚不存在' in run(table, template, '-o', out, '-y', '--host', '海湾-GST5000H').stderr


def test_list_shows_every_host_by_status():
    done = run('--list')
    assert done.returncode == 0
    assert all(h['id'] in done.stdout for h in points.RULES['host'])
    assert done.stdout.index('【待验证】') < done.stdout.index('【仅有规则】')


def test_every_convertible_host_has_reader_and_format():
    statuses = {'已验证', '待验证', '仅有规则'}
    for h in points.RULES['host']:
        assert h['status'] in statuses and h['rule'] and h['example']
        if h.get('reader'):
            assert h['reader'] in points.READERS and h['format'] in points.FORMATS
        else:
            assert h['status'] == '仅有规则'


def test_sanjiang_reads_registered_points_by_loop_and_leaves_the_panel_out(tmp_path, files):
    _, template, out = files
    table = tmp_path / 'A8020(C8020)_1号主机终端信息.xls'  # an .xlsx under the name .xls, as 三江 exports it
    wb = Workbook()
    head = ['地址', '登记', '设备类型', '生产类型', '屏蔽', '区号', '栋号', '层号', '房号', '输出模式', '工作模式',
            '阈值(级)', '联动模式', '位置描述']
    loop1 = wb.active
    loop1.title = '1'
    loop1.append(head)
    loop1.append([1, '是', '光电探测器', '光电探测器', '是', 1, 1, 1, 1, '恒输出', '模式2', 8, '默认', '展厅'])
    loop1.append([6, '是', '正压风机', '输入输出模块', '是', 1, 1, 1, 1, '恒输出', '模式2', 8, '默认', '展厅'])
    loop1.append([9, '否', '光电探测器', '光电探测器', '是', 1, 1, 1, 1, '恒输出', '模式2', 8, '默认', None])
    loop2 = wb.create_sheet('2')
    loop2.append(head)
    loop2.append([3, '是', '手动按钮', '手动报警按钮', '是', 1, 1, 1, 1, '恒输出', '模式2', 8, '默认', '二层走廊'])
    panel = wb.create_sheet('80')
    panel.append(['地址', '登记', '设备类型', '屏蔽', '区号', '栋号', '层号', '房号', '联动模式', '位置描述'])
    panel.append([17, '是', '正压风机', '否', 1, 1, 1, 1, '默认', '展厅'])
    wb.save(table)
    out = out.parent / '新文件夹' / out.name  # --output may name a folder not made yet
    r = run(table, template, '--host', '三江-A8020', '--output', out, '--yes')
    assert r.returncode == 0, r.stderr
    assert rows(out) == [
        ('展厅感烟', '展厅', '感烟', 1, '1-1', '1', '否', None, None, 1),
        ('展厅正压风机', '展厅', '正压风机', 1, '1-6', '1', '是', None, None, 2),
        ('二层走廊手报', '二层', '手报', 1, '2-3', '1', '否', None, None, 3),
    ]


def test_sanjiang_reads_a_real_old_xls_with_numeric_addresses(tmp_path, files):
    """Review 14: xlrd gives 1.0 for a numeric cell; it is the address 1, as in .xlsx."""
    _, template, out = files
    table = tmp_path / 'A8020_1号主机终端信息.xls'
    book = xlwt.Workbook()
    sheet = book.add_sheet('1')
    for c, v in enumerate(['地址', '登记', '设备类型', '位置描述']):
        sheet.write(0, c, v)
    for c, v in enumerate([1, '是', '光电探测器', '展厅']):
        sheet.write(1, c, v)
    book.save(table)
    r = run(table, template, '--host', '三江-A8020', '--output', out, '--yes')
    assert r.returncode == 0, r.stderr
    assert rows(out)[0][4] == '1-1'


def test_points_says_a_taken_output_before_asking(files):
    """Review 14 (second): an output that exists is refused in the preview, nothing asked."""
    table, template, out = files
    out.write_bytes(b'taken')
    r = run(table, template, '--host', '海湾-GST5000H', '--output', out, '--dry-run')
    assert r.returncode == 2 and '尚不存在' in r.stderr
