"""选择界面：空库也能新建设备、批量、材料、点位；每个入口都换成能解析的正式命令；动作照样预览、确认、可撤销。"""
import builtins

import pytest

from device import cli, listbook as lb, tui, ui
from conftest import DEVICES, photo, run


@pytest.fixture
def answers(monkeypatch):
    queue = []
    monkeypatch.setattr(builtins, 'input', lambda prompt='': queue.pop(0))
    monkeypatch.setattr(ui, 'tty', lambda: True)
    return queue


def sample(label, kind, table):
    if kind == 'project':
        return '/p'
    if kind == 'pick':
        return next(iter(table or tui.picks(label)))
    return {'字段=值': '备注=x', '标识（如 IMEI码=… 或 设备序列号=…，可空）': 'IMEI码=860000000000066',
            '新设备': 'IMEI码=490154203237518', '键=值': '平台项目=测试', '验收日期 YYYY-MM-DD': '2026-12-20'}.get(label, '1')


@pytest.mark.parametrize('name', [*tui.DEVICE_ACTS, *tui.GLOBAL_ACTS])

def test_every_entry_builds_a_command_the_cli_accepts(name):
    acts = tui.DEVICE_ACTS if name in tui.DEVICE_ACTS else tui.GLOBAL_ACTS
    x = {label: sample(label, kind, table) for label, kind, table in acts[name][1]}
    argv = tui.argv_for(name, '/p::SB-AAAA0000' if name in tui.DEVICE_ACTS else '', x)
    a = cli.parser().parse_args(cli.translate(argv))
    assert a.command and callable(a.run)


def test_empty_root_shows_a_hint_and_the_create_entries(work, capsys, monkeypatch):
    monkeypatch.setenv('DEVICE_TUI_STATE', str(work))
    assert tui.helper(['rows']) == 0
    assert '新建设备' in capsys.readouterr().out
    assert tui.helper(['actions', '']) == 0
    out = capsys.readouterr().out
    for word in ('new-device', 'new-bulk', 'new-material', 'new-point', 'export', 'import', 'convert', 'accept', 'collect',
                 'summary', 'backups', 'set-config', 'undo'):
        assert word in out


def test_create_from_an_empty_root_then_act_on_the_device(work, project, answers, capsys):
    answers += ['2', '2', '摄像机', '设备序列号=QATEST01', '大门', 'y']  # 项目 1、系统 2（弱电）、类型…、确认
    assert tui.act('new-device', '', work) == 0
    b = lb.ListBook.open(project, project / lb.NAME, create=False)
    d = b.devices()[0]
    assert d['设备序列号'] == 'QATEST01' and d['系统'] == '弱电智能化' and d['平台状态'] == '无需入库'
    answers += ['2', 'RVV2*1.0', '100', 'JJ-01', 'y']
    assert tui.act('new-material', '', work) == 0
    answers += ['2', '烟感', '30', '二层', 'y']
    assert tui.act('new-bulk', '', work) == 0
    answers += ['2', 'P-01', '大门点位', '', 'y']
    assert tui.act('new-point', '', work) == 0
    k = f'{project}::{d["设备编号"]}'
    answers += ['', 'P-01', 'y']
    assert tui.act('install', k, work) == 0
    answers += ['vault:网络/大门摄像机', '1', 'y']
    assert tui.act('save-config', k, work) == 0
    b = lb.ListBook.open(project, project / lb.NAME, create=False)
    assert b.device(d['设备编号'])['点位编号'] == 'P-01'
    assert len(b.rows(lb.MATERIAL)) == 1 and len(b.rows(lb.BULK)) == 1 and len(b.rows(lb.CONFIG)) == 1
    # 指定撤销：撤销最近一次（配置备份登记）
    capsys.readouterr()
    code, out = run('history', '--limit', '1', capsys=capsys)
    op = out.split()[0]
    answers += [op, 'y']
    assert tui.act('undo', '', work) == 0
    assert not lb.ListBook.open(project, project / lb.NAME, create=False).rows(lb.CONFIG)


def test_daily_platform_round_trip_from_the_menu(work, project, answers, vision):
    folder = project / '安装照片' / '一'
    photo(folder, 'a.jpg')
    d = DEVICES[0]
    vision.set({'a': {'类型': '铭牌', 'devices': [{k: d[k] for k in ('设备类型', '品牌', '设备型号', 'IMEI码', '设备模型（设备侧）')} | {'安装位置': '水池'}]}})
    answers += [str(folder), 'y', 'y']  # 先确认发送照片，再确认保存安装记录
    assert tui.act('scan', '', work) == 0
    answers += [str(folder), 'y']
    assert tui.act('export', '', work) == 0
    answers += [str(folder), '1', '', 'y']
    assert tui.act('import', '', work) == 0
    b = lb.ListBook.open(project, project / lb.NAME, create=False)
    assert b.devices()[0]['平台状态'] == '已入库'


def test_declining_does_nothing(work, project, answers):
    answers += ['2', '1', '烟感', '', '', 'n']
    assert tui.act('new-device', '', work) == ui.NOT_RUN
    assert not (project / lb.NAME).exists()


def test_numbered_menu_without_fzf(work, project, answers, monkeypatch, capsys):
    assert run('add', project, '--set', '设备类型=烟感', '-y') == 0
    answers += ['1', '1', 'q']  # 选第 1 台，动作 1（查看），退出
    assert tui.menu(work) == 0
    out = capsys.readouterr().out
    assert '烟感' in out and '1 台设备，待入库 1' in out and '下一步  device list --view 待入库' in out


def test_interrupting_one_action_returns_to_the_menu(work, project, monkeypatch, capsys):
    steps = iter(['g', 'scan  x', KeyboardInterrupt, 'q'])

    def reply(*_):
        x = next(steps)
        if x is KeyboardInterrupt:
            raise x
        return x
    monkeypatch.setattr(builtins, 'input', reply)
    monkeypatch.setattr(ui, 'choose', lambda *_: next(steps))
    assert tui.menu(work) == 0 and '已取消' in capsys.readouterr().out


def test_real_fzf_screen_opens_lists_devices_and_quits(work, project):
    """在伪终端里真的打开 fzf 界面：看到设备，^G 列出全部新建和日常入口，两次 Esc 退出（退出码 0）。"""
    import fcntl
    import os
    import pty
    import re
    import select
    import struct
    import sys
    import termios
    import time

    if not tui.fzf_ready():
        pytest.skip('没有 zsh 或 fzf 0.58+')
    assert run('add', project, '--set', '设备类型=摄像机', '--set', '设备序列号=QATEST01', '-y') == 0
    env = {k: v for k, v in os.environ.items() if not k.startswith('FZF_')} | {'TERM': 'xterm-256color'}
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe(sys.executable, [sys.executable, "-c", "from device import tui; from argparse import Namespace; raise SystemExit(tui.run(Namespace(root=None)))"], env)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 160, 0, 0))

    def read(seconds):
        out, end = b'', time.time() + seconds
        while time.time() < end:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    out += os.read(fd, 65536)
                except OSError:
                    break
        return re.sub(r'\x1b\[[0-9;?<>=]*[a-zA-Z]', '', out.decode(errors='replace'))

    try:
        screen = read(6)
        assert 'QATEST01' in screen and '待入库' in screen and '1 台设备' in screen and '下一步' in screen
        os.write(fd, b'\x07')
        n = len(tui.GLOBAL_ACTS)
        assert f'{n}/{n}' in read(4)
        os.write(fd, b'\x1b')
        time.sleep(1)
        os.write(fd, b'\x1b')
        read(3)
        done, status = os.waitpid(pid, os.WNOHANG)
        assert done == pid and os.WEXITSTATUS(status) == 0
        pid = 0
    finally:
        if pid:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        os.close(fd)
