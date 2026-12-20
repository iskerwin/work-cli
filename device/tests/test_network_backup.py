"""弱电设备默认无需入库；跨项目按 SN、MAC、IMEI 精确查询；网络设备配置备份只记加密文件引用，管理方式不写密码。"""
import os

from openpyxl import load_workbook

from device import journal, listbook as lb
from conftest import DEVICES, run


def book(project):
    return lb.ListBook.open(project, project / lb.NAME, create=False)


def camera(project, sn='QATEST01', mac=None, capsys=None):
    args = ['add', project, '--set', '系统=弱电智能化', '--set', '设备类型=摄像机', '--set', f'设备序列号={sn}', '-y']
    if mac:
        args[-1:-1] = ['--set', f'MAC地址={mac}']
    return run(*args, capsys=capsys)


def test_weak_current_device_defaults_to_no_platform(project, capsys):
    code, out = camera(project, capsys=capsys)
    assert code == 0 and '消防平台' not in out, out
    d = book(project).devices()[0]
    assert d['平台状态'] == '无需入库'
    assert lb.PLATFORM not in load_workbook(project / lb.NAME).sheetnames
    # 明确写了平台状态时照写；消防设备仍默认待入库
    assert run('add', project, '--set', '系统=弱电智能化', '--set', '设备序列号=QATEST02', '--set', '平台状态=待入库', '-y') == 0
    assert run('add', project, '--set', '系统=智慧消防', '--set', f'IMEI码={DEVICES[0]["IMEI码"]}', '-y') == 0
    states = {d.get('设备序列号') or d['IMEI码']: d['平台状态'] for d in book(project).devices()}
    assert states == {'QATEST01': '无需入库', 'QATEST02': '待入库', DEVICES[0]['IMEI码']: '待入库'}
    code, out = run('list', '--view', '待入库', capsys=capsys)
    assert 'QATEST01' not in out


def test_exact_lookup_across_projects(work, project, capsys):
    other = work / '甲｜A' / '01_客户项目' / '深圳_别的'
    assert camera(project, 'QATEST01', 'AA:BB:CC:00:11:22') == 0
    assert camera(other, 'QATEST011') == 0  # 只是前缀相同，不算
    assert run('add', other, '--set', f'IMEI码={DEVICES[1]["IMEI码"]}', '-y') == 0
    code, out = run('list', '--ident', 'QATEST01', '--json', capsys=capsys)
    assert code == 0 and out.count('"设备编号"') == 1 and 'QATEST011' not in out
    code, out = run('list', '--ident', 'mac aabb.cc00.1122', '--json', capsys=capsys)  # MAC 忽略大小写和分隔符
    assert out.count('"设备编号"') == 1 and 'QATEST01' in out
    code, out = run('list', '--ident', DEVICES[1]['IMEI码'], capsys=capsys)
    assert '深圳_别的' in out and '1 台' in out
    code, out = run('list', '--ident', 'SN QATEST0', capsys=capsys)
    assert '没有符合条件的设备' in out
    code, out = run('show', 'SN QATEST011', capsys=capsys)
    assert code == 0 and '深圳_别的' in out


def test_config_backup_records_only_encrypted_references(project, tmp_path, capsys):
    assert camera(project) == 0
    ident = book(project).devices()[0]['设备编号']
    plain = tmp_path / 'running-config.txt'
    plain.write_text('hostname cam\nusername admin password 123456\n')
    code, out = run('backup', project, 'config', ident, '--file', plain, '--encryption', 'gpg', '-y', capsys=capsys)
    assert code == 2 and '明文' in out
    secret = tmp_path / 'cam.cfg.gpg'
    secret.write_bytes(os.urandom(512))
    before = secret.read_bytes()
    code, out = run('backup', project, 'config', ident, '--file', secret, '-y', capsys=capsys)
    assert code == 2 and '--encryption' in out
    assert run('backup', project, 'config', ident, '--file', secret, '--encryption', 'gpg', '-y') == 0
    assert run('backup', project, 'config', ident, '--file', 'vault:网络/摄像机-2026-12', '-y') == 0
    code, out = run('backup', project, 'config', ident, '--file', secret, '--encryption', 'gpg', '-y', capsys=capsys)
    assert code == 0 and '不重复登记' in out
    assert secret.read_bytes() == before and secret.exists()  # 原件不动
    rows = book(project).rows(lb.CONFIG)
    assert [r['版本'] for r in rows] == ['v1', 'v2'] and rows[1]['加密方式'] == 'vault'
    assert rows[0]['文件哈希'] and rows[0]['设备编号'] == ident
    code, out = run('backup', project, 'versions', ident, capsys=capsys)
    assert code == 0 and 'v2' in out and '不自动恢复' in out
    # 清单、日志、历史里都没有配置正文
    data = (project / lb.NAME).read_bytes()
    assert b'123456' not in data
    assert all('123456' not in p.read_text() for p in journal._root().rglob('*.json'))


def test_access_records_protocol_account_and_vault_reference_only(project, capsys):
    assert camera(project) == 0
    ident = book(project).devices()[0]['设备编号']
    code, out = run('backup', project, 'access', ident, '--credential', 'admin/123456', '-y', capsys=capsys)
    assert code == 2 and 'vault:' in out
    code, out = run('backup', project, 'access', ident, '--account', 'password=123456', '-y', capsys=capsys)
    assert code == 2
    code, out = run('backup', project, 'access', ident, '--protocol', 'HTTPS', '--port', '443', '--account', 'admin',
                    '--credential', 'vault:网络/摄像机', '-y', capsys=capsys)
    assert code == 0, out
    n = book(project).rows(lb.NETWORK)[0]
    assert (n['管理协议'], n['管理端口'], n['管理账号'], n['凭据引用']) == ('HTTPS', '443', 'admin', 'vault:网络/摄像机')
    code, out = run('backup', project, 'access', ident, '--protocol', 'Telnet', '-y', capsys=capsys)
    assert code == 0 and '明文协议' in out
    assert b'123456' not in (project / lb.NAME).read_bytes()


def test_list_backup_still_works(project):
    assert camera(project) == 0
    assert run('backup', project, '-y') == 0
    assert list((project / '历史版本').glob('项目设备清单_*.xlsx'))
