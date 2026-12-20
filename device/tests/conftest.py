"""每个测试都在临时目录里：设置、状态、根目录、输出和 HOME 都指过去，碰不到真实资料；读图只走模拟服务。"""
import pytest


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('DEVICE_CONFIG', str(tmp_path / 'config.json'))
    monkeypatch.setenv('DEVICE_STATE', str(tmp_path / 'state'))
    monkeypatch.setenv('DEVICE_OUTPUT', str(tmp_path / 'Outputs'))
    monkeypatch.delenv('DEVICE_ROOT', raising=False)
    monkeypatch.delenv('DEVICE_VISION_CMD', raising=False)
    monkeypatch.setenv('DEVICE_OCR_CACHE', str(tmp_path / 'ocr-cache'))
    monkeypatch.setenv('DEVICE_OCR_DISABLE_VISION', '1')  # 默认不编译 Vision；test_ocr 里单独打开
    return tmp_path


# ── 共享样例：公司、项目、台账、平台模板、照片、模拟读图服务 ──────────────
import json  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402
import sys  # noqa: E402
import textwrap  # noqa: E402
import warnings  # noqa: E402
from pathlib import Path  # noqa: E402

from openpyxl import Workbook, load_workbook  # noqa: E402
from openpyxl.workbook.defined_name import DefinedName  # noqa: E402
from openpyxl.worksheet.table import Table  # noqa: E402

from device import cli, xl  # noqa: E402

warnings.filterwarnings('ignore')

LEDGER_COLS = ['序号', '项目编号', '项目名称', *[l for _, l in xl.FIELDS], '安装位置', '安装日期', '状态', '备注']
DEVICES = [
    {'设备类型': '无线数智液位表', '品牌': '智控', '设备型号': 'ZK-109C-4GDY', 'IMEI码': '860000000000066',
     '设备模型（设备侧）': '智控液位ZK-109C-4GDY', '所属项目（设备侧）': '测试项目',
     '设备序列号': 'SNTEST00000000000002', 'ICCID': '89860000000000T00008', '网络类型': '4G', '安装位置': '主楼消防水池'},
    {'设备类型': '无线数智压力表', '品牌': '智控', '设备型号': 'ZK-109CY-4GDY', 'IMEI码': '860000000000041',
     '设备模型（设备侧）': '智控液压ZK-109CY-4GDY', '所属项目（设备侧）': '测试项目',
     '设备序列号': 'SNTEST00000000000003', 'ICCID': '89860000000000T00010', '网络类型': '4G', '安装位置': '主楼水泵房喷淋'},
]
NEW_IMEI = '490154203237518'
OPTIONS = {
    '品牌表': ['智控'], '设备型号表': ['ZK-109C-4GDY', 'ZK-109CY-4GDY'], '设备类型表': ['无线数智液位表', '无线数智压力表'],
    '设备模型表': ['智控液位ZK-109C-4GDY', '智控液压ZK-109CY-4GDY'], '所属项目表': ['测试项目'],
    '网络类型表': ['4G', 'NB-IOT'], '数据中台表': ['AEP'], '接入协议表': ['GB28181', 'ISUP5.0'],
}


def make_ledger(path, devices, title='测试'):
    wb = Workbook()
    ws = wb.active
    ws.title = '项目表'
    ws.append(['项目表'])
    ws.append(['序号', '项目编号', '项目名称', '项目文件夹'])
    ws.append([1, 'P1', '测试', '广州_测试'])
    ws.append([2, 'P2', '别的项目', '深圳_别的'])
    ws.add_table(Table(displayName='项目清单', ref='A2:D4'))
    ws = wb.create_sheet(xl.LEDGER_SHEET)
    ws.append(['智慧消防设备台账'])
    ws.append(LEDGER_COLS)
    for d in devices:
        ws.append([None, None, d.get('项目名称', title), *[d.get(c) for c in LEDGER_COLS[3:]]])
    ws['A3'] = '=ROW()-2' if devices else None
    ws.add_table(Table(displayName=xl.LEDGER_TABLE, ref=f'A2:{chr(64 + len(LEDGER_COLS))}{2 + max(len(devices), 1)}'))
    opts = wb.create_sheet('下拉选项')
    for i, (name, values) in enumerate(OPTIONS.items(), 1):
        col = chr(64 + i)
        opts[f'{col}1'] = name.removesuffix('表')
        for r, v in enumerate(values, 2):
            opts[f'{col}{r}'] = v
        opts.add_table(Table(displayName=name, ref=f'{col}1:{col}{len(values) + 1}'))
    wb.save(path)


def make_template(path):
    wb = Workbook()
    ws = wb.active
    ws.title = '出入库管理批量新增模版.xlsx'
    ws.append(list(xl.PLATFORM))
    ws['D12'] = ' '
    s1 = wb.create_sheet('Sheet1')
    s1.append(['设备型号下拉选项', '设备类型下拉选项', '设备模型下拉选项（设备侧）', '所属项目下拉选项（设备侧）'])
    s1.append(['ZK-109C-4GDY', '无线数智液位表', '智控液位ZK-109C-4GDY', '测试项目'])
    s1.append(['ZK-109CY-4GDY', '无线数智压力表', '智控液压ZK-109CY-4GDY', None])
    for name, values in (('sheet6', ['4G', 'NB-IOT']), ('sheet7', ['AEP'])):
        s = wb.create_sheet(name)
        for v in values:
            s.append([v])
        s.sheet_state = 'hidden'
        wb.defined_names.add(DefinedName(name, attr_text=f'{name}!$A$1:$A${len(values)}'))
    wb.save(path)


def run(*args, capsys=None):
    """在本进程里跑 device，返回 (退出码, 输出)。"""
    code = cli.main([str(a) for a in args])
    if capsys is None:
        return code
    out = capsys.readouterr()
    return code, out.out + out.err


@pytest.fixture
def work(tmp_path, monkeypatch):
    """根目录：两家公司，甲有台账和两个项目、乙有同名项目；根目录写进环境变量。"""
    root = tmp_path / 'Work'
    group = root / '甲｜A' / '01_客户项目'
    for name in ('广州_测试', '深圳_别的'):
        (group / name).mkdir(parents=True)
    (root / '乙｜B' / '01_客户项目' / '广州_测试').mkdir(parents=True)
    make_template(group / '设备批量入库模板.xlsx')
    monkeypatch.setenv('DEVICE_ROOT', str(root))
    return root


@pytest.fixture
def project(work):
    return work / '甲｜A' / '01_客户项目' / '广州_测试'


@pytest.fixture
def ledger(work):
    path = work / '甲｜A' / '01_客户项目' / '智慧消防设备台账_v1.0.xlsx'
    make_ledger(path, DEVICES)
    return path


FAKE_VISION = '''
import json, sys
req = json.load(sys.stdin)
facts = json.loads(open(sys.argv[1], encoding='utf-8').read())
log = sys.argv[2]
with open(log, 'a', encoding='utf-8') as f:
    f.write(json.dumps({'channel': req['channel'], 'images': req['names']}, ensure_ascii=False) + '\\n')
out = []
for i, original in enumerate(req['names']):
    name = original.rsplit('.', 1)[0]
    if name in facts.get('_skip', []):
        continue
    fact = facts.get(name, {'类型': '其他', 'devices': []})
    out.append({'index': i, '类型': fact.get('类型', '铭牌'), '水印原文': fact.get('水印原文', ''), '拍摄时间': fact.get('拍摄时间', ''),
                '项目名称': fact.get('项目名称', ''), '备注': fact.get('备注', ''), 'devices': fact.get('devices', [])})
print(json.dumps({'photos': out}, ensure_ascii=False))
'''


@pytest.fixture
def vision(tmp_path, monkeypatch):
    """模拟读图服务：按照片文件名（去扩展名）返回事先写好的读数，并记下每次收到哪些照片。不联网。"""
    script = tmp_path / 'fake_vision.py'
    script.write_text(FAKE_VISION, encoding='utf-8')
    facts_file, log = tmp_path / 'facts.json', tmp_path / 'vision.log'

    class Vision:
        def __init__(self):
            self.facts = {}

        def set(self, facts):
            self.facts = facts
            facts_file.write_text(json.dumps(facts, ensure_ascii=False), encoding='utf-8')

        def calls(self):
            return [json.loads(l) for l in log.read_text(encoding='utf-8').splitlines()] if log.exists() else []

    v = Vision()
    v.set({})
    monkeypatch.setenv('DEVICE_VISION_CMD', f'{sys.executable} {script} {facts_file} {log}')
    return v


def photo(folder: Path, name: str, color='white', size=(1600, 1200)):
    from PIL import Image

    folder.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', size, color).save(folder / name)
    return folder / name
