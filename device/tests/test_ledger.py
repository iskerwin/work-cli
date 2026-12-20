"""公司台账：台账生成入库表、回填下一版、拆分进项目清单、从清单汇总进下一版（先报冲突、提交前核对基准）、独立汇总。"""
from openpyxl import load_workbook

from device import company as co, listbook as lb, ui, xl
from conftest import DEVICES, LEDGER_COLS, make_ledger, make_template, run

ONE, TWO = DEVICES


def ledger_rows(path):
    ws = load_workbook(path)[xl.LEDGER_SHEET]
    head = [c.value for c in ws[2]]
    return {r[head.index('IMEI码')]: dict(zip(head, r)) for r in ws.iter_rows(min_row=3, values_only=True) if r[head.index('IMEI码')]}


def group(work):
    return work / '甲｜A' / '01_客户项目'


def test_ledger_to_platform_sheet_and_back(work, ledger, tmp_path, capsys):
    template = tmp_path / '模板.xlsx'
    make_template(template)
    out = tmp_path / '入库表.xlsx'
    code, text = run('batch', '--from', 'ledger', ledger, template, '-o', out, '-y', capsys=capsys)  # 旧写法
    assert code == 0, text
    ws = load_workbook(out).worksheets[0]
    assert [c.value for c in ws[1]][:4] == list(xl.PLATFORM)[:4]
    imeis = {ws.cell(r, 4).value for r in range(2, 4)}
    assert imeis == {ONE['IMEI码'], TWO['IMEI码']}
    code, text = run('platform', 'export', '--from', 'ledger', ledger, template, '-o', out, '-y', capsys=capsys)
    assert code == 2 and '还没有的' in text  # 不覆盖已有文件
    # 改一处后回填：项目还没有清单，写台账下一版，原版不动
    wb = load_workbook(out)
    wb.worksheets[0].cell(2, 2, '智控（改）')
    wb.save(out)
    code, text = run('import', out, '-y', capsys=capsys)
    assert code == 0, text
    nxt = group(work) / '智慧消防设备台账_v1.1.xlsx'
    assert nxt.exists() and ledger_rows(ledger)[ONE['IMEI码']]['品牌'] == '智控'
    assert '智控（改）' in {r['品牌'] for r in ledger_rows(nxt).values()}


def test_split_then_collect_round_trip(work, ledger, capsys):
    target = group(work) / '广州_测试' / lb.NAME
    code, text = run('ledger', 'split', '-n', capsys=capsys)
    assert code == 0 and not target.exists(), text
    assert run('ledger', 'split', '-y') == 0
    b = lb.ListBook.open(target.parent, target, create=False)
    assert [d['IMEI码'] for d in b.devices()] == [ONE['IMEI码'], TWO['IMEI码']]
    assert not (group(work) / '智慧消防设备台账_v1.1.xlsx').exists()
    code, text = run('ledger', 'split', '-n', capsys=capsys)
    assert '已有填过的清单，不动' in text
    # 在清单里改位置、加一台，汇总进台账下一版
    one = b.resolve(ONE['IMEI码'])
    assert run('edit', target.parent, '--device', one, '--set', '安装位置=主楼消防水池（改）', '-y') == 0
    assert run('add', target.parent, '--set', '设备类型=无线数智液位表', '--set', 'IMEI码=866161084929895', '--set', '安装位置=副楼', '-y') == 0
    code, text = run('ledger', 'collect', '-n', capsys=capsys)
    assert code == 0 and '新增 1' in text and '主楼消防水池 → 主楼消防水池（改）' in text, text
    code, text = run('collect', '-y', capsys=capsys)  # 旧写法
    assert code == 0, text
    nxt = group(work) / '智慧消防设备台账_v1.1.xlsx'
    rows = ledger_rows(nxt)
    assert rows['866161084929895']['项目名称'] == '测试' and rows['866161084929895']['安装位置'] == '副楼'
    assert rows[ONE['IMEI码']]['安装位置'] == '主楼消防水池（改）'
    assert ledger_rows(ledger)[ONE['IMEI码']]['安装位置'] == '主楼消防水池'
    assert run('undo', '-y') == 0
    assert not nxt.exists()


def lists_with(work, folder, devices):
    project = group(work) / folder
    for d in devices:
        args = ['add', project, '-y'] + [x for k, v in d.items() if k in lb.COLUMNS[lb.DEVICE] and v for x in ('--set', f'{k}={v}')]
        assert run(*args) == 0
    return project


def test_collect_reports_conflicts_and_writes_nothing(work, ledger, capsys):
    lists_with(work, '广州_测试', [ONE])
    lists_with(work, '深圳_别的', [ONE])
    code, text = run('ledger', 'collect', '-y', capsys=capsys)
    assert code == 1 and '什么都没写' in text, text
    assert not (group(work) / '智慧消防设备台账_v1.1.xlsx').exists()


def test_collect_keeps_what_only_the_ledger_has(work, ledger, capsys):
    lists_with(work, '广州_测试', [ONE])
    code, text = run('ledger', 'collect', '-n', capsys=capsys)
    assert f'台账里有、清单里没有 1 台（不删，你来定）：{TWO["IMEI码"]}' in text


def test_device_without_imei_is_known_by_serial(work, ledger, capsys):
    lists_with(work, '广州_测试', [ONE, {'设备类型': '微型服务器', '设备序列号': 'SNTEST0000011'}])
    code, text = run('ledger', 'collect', '-y', capsys=capsys)
    assert code == 0, text
    nxt = group(work) / '智慧消防设备台账_v1.1.xlsx'
    ws = load_workbook(nxt)[xl.LEDGER_SHEET]
    head = [c.value for c in ws[2]]
    assert sum(1 for r in ws.iter_rows(min_row=3, values_only=True) if r[head.index('设备序列号')] == 'SNTEST0000011') == 1


def test_collect_stops_on_a_device_the_ledger_has_twice(work, ledger, capsys):
    wb = load_workbook(ledger)
    ws = wb[xl.LEDGER_SHEET]
    ws.cell(4, LEDGER_COLS.index('IMEI码') + 1, ONE['IMEI码'])
    wb.save(ledger)
    lists_with(work, '广州_测试', [ONE])
    code, text = run('ledger', 'collect', '-y', capsys=capsys)
    assert code == 1 and '2 行' in text and '什么都没写' in text, text


def test_collect_stops_when_the_ledger_changes_after_preview(work, ledger, monkeypatch, capsys):
    """另一个写台账的程序（如 project）在预览之后改了台账：提交时重新核对基准，停下，不写。"""
    lists_with(work, '广州_测试', [{**ONE, '安装位置': '新位置'}])
    real = ui.go

    def meanwhile(a, what='执行'):
        wb = load_workbook(ledger)
        wb[xl.LEDGER_SHEET]['A1'] = '别人刚改过'
        wb.save(ledger)
        return True

    monkeypatch.setattr(ui, 'go', meanwhile)
    code, text = run('ledger', 'collect', capsys=capsys)
    monkeypatch.setattr(ui, 'go', real)
    assert code == 2 and '台账在预览之后变了' in text, text
    assert not (group(work) / '智慧消防设备台账_v1.1.xlsx').exists()
    # 另一个程序已经写出了下一版：不抢同一个版本号
    lists_with(work, '深圳_别的', [])
    (group(work) / '智慧消防设备台账_v1.1.xlsx').write_bytes(ledger.read_bytes())
    code, text = run('ledger', 'collect', '-y', capsys=capsys)
    assert code in (0, 2)
    assert co.ledger_of(group(work).parent).name in ('智慧消防设备台账_v1.1.xlsx', '智慧消防设备台账_v1.2.xlsx')


def test_independent_summary_never_touches_the_ledger(work, ledger, capsys):
    before = ledger.read_bytes()
    lists_with(work, '广州_测试', [ONE])
    code, text = run('ledger', '-y', capsys=capsys)
    assert code == 0 and '独立汇总' in text, text
    out = next((work.parent / 'Outputs').rglob('设备汇总_*.xlsx'))
    ws = load_workbook(out).active
    assert ws.max_row >= 2 and ledger.read_bytes() == before


def test_import_never_guesses_between_companies_with_the_same_project_name(work, tmp_path, capsys):
    other = work / '乙｜B' / '01_客户项目'
    make_ledger(group(work) / '智慧消防设备台账_v1.0.xlsx', DEVICES)
    make_ledger(other / '智慧消防设备台账_v1.0.xlsx', [])
    lists_with(work, '广州_测试', [])
    b = other / '广州_测试'
    assert run('add', b, '--set', f'IMEI码={ONE["IMEI码"]}', '--set', '设备类型=液位表', '-y') == 0
    template = tmp_path / '模板.xlsx'
    make_template(template)
    sheet = tmp_path / '入库表.xlsx'
    assert run('platform', 'export', '--from', 'ledger', group(work) / '智慧消防设备台账_v1.0.xlsx', template, '-o', sheet, '-y') == 0
    code, text = run('platform', 'import', sheet, '-n', capsys=capsys)
    # ONE 回到乙的清单（按标识），TWO 的项目「测试」有同名项目，不猜
    assert code == 2 and '先给所有项目建清单' in text, text


def test_collect_fills_a_project_name_the_ledger_left_empty(work, ledger, capsys):  # 旧 test_lists：同名
    wb = load_workbook(ledger)
    wb[xl.LEDGER_SHEET].cell(3, LEDGER_COLS.index('项目名称') + 1).value = None
    wb.save(ledger)
    lists_with(work, '广州_测试', DEVICES)
    code, text = run('ledger', 'collect', '-n', capsys=capsys)
    assert code == 0 and '项目名称：空 → 测试' in text, text
    assert run('ledger', 'collect', '-y') == 0
    assert ledger_rows(group(work) / '智慧消防设备台账_v1.1.xlsx')[ONE['IMEI码']]['项目名称'] == '测试'


def test_split_keeps_what_else_an_empty_list_holds_and_never_replaces_a_backup(work, ledger):  # 旧 test_lists：同名
    project = group(work) / '广州_测试'
    assert run('add', project, '--kind', '合同', '--set', '产品名称=液位表', '--set', '合同数量=2', '-y') == 0
    old = project / '旧版本'
    old.mkdir()
    (old / '项目设备清单_空模板.xlsx').write_text('an earlier backup')
    assert run('ledger', 'split', '-y') == 0
    b = lb.ListBook.open(project, create=False)
    assert [r['产品名称'] for r in b.rows(lb.CONTRACT)] == ['液位表'] and len(b.devices()) == 2
    assert (old / '项目设备清单_空模板.xlsx').read_text() == 'an earlier backup' and len(list(old.iterdir())) == 1
