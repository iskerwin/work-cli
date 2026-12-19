"""各工具共同的约定：不带参数的现状、示例能用、-n / -y / 退出码、确认和取消。"""
import argparse
import builtins
import json
import os
import re
import shlex
import subprocess
import sys

import pytest
from conftest import DEVICES, photo, run

from device import cli, describe, journal, listbook as lb, points, ui


def snapshot(folder):
    return {str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None for p in sorted(folder.rglob('*'))}


def bare(*args, **env):
    return subprocess.run([sys.executable, '-m', 'device', *map(str, args)], env=os.environ | env, stdin=subprocess.DEVNULL, capture_output=True, text=True)


def test_bare_unconfigured_says_how_to_start(tmp_path):
    before = snapshot(tmp_path)
    done = bare()
    assert done.returncode == 0 and '还没有设置根目录' in done.stdout and 'device config --set 根目录=' in done.stdout
    assert '用法：' not in done.stdout and snapshot(tmp_path) == before
    assert '根目录不存在' in bare(DEVICE_ROOT=str(tmp_path / '没有')).stdout


def test_bare_unconfigured_in_a_terminal_does_not_fail(monkeypatch, capsys):
    monkeypatch.setattr(ui, 'tty', lambda: True)
    code, out = run(capsys=capsys)
    assert code == 0 and '下一步  device config --set 根目录=' in out


def test_bare_reads_the_index_without_scanning(work, project, tmp_path):
    before = snapshot(tmp_path)
    out = bare().stdout
    assert '还没有检查过' in out and '下一步  device check' in out and snapshot(tmp_path) == before
    assert run('add', project, '--set', '设备类型=烟感', '--set', '设备序列号=QATEST01', '-y') == 0
    run('check')
    before = snapshot(tmp_path)
    out = bare().stdout
    assert '1 台设备，待入库 1' in out and '下一步  device list --view 待入库' in out
    assert 'QATEST01' not in out and snapshot(tmp_path) == before
    assert json.loads(bare('--json').stdout)['设备']['设备'] == 1


def test_examples_are_complete_commands():
    top = cli.parser()
    nodes = describe.commands(top)['commands']
    sub = next(x for x in top._actions if isinstance(x, argparse._SubParsersAction))
    assert sorted(cli.COMMANDS) == sorted(c for _, names in cli.GROUPS for c in names)
    assert {n['path'] for n in nodes} == {f'device {k}'.strip() for k in describe.ABOUT}
    for n in nodes:
        assert n['examples'] and not re.search(r'[<>…]', ' '.join(n['examples']))
        for x in n['examples']:
            assert x.startswith(n['path']) and (x in n['help'] or not n['help'])
            a = cli.parser().parse_args(shlex.split(x)[1:])
            assert getattr(a, 'host', None) is None or a.host in points.HOSTS
        command = n['path'].split()[1:2]
        writes = bool(command) and '-y' in {o for x in sub.choices[command[0]]._actions for o in x.option_strings}
        assert set(n['effect'].split(',')) <= {'read', 'new', 'move', 'rewrite'}
        assert (n['effect'] == 'read') != writes and not (n['undo'] and n['effect'] == 'read')


WRITES = [('add', 'P', '--set', '设备类型=摄像机'), ('edit', 'P', '--set', '备注=x'), ('install', 'P', 'D', '安装', '--location', '大厅'),
          ('service', 'P', 'D', '维修'), ('change', 'P', 'D', '维修'), ('point', 'P', 'add', 'P-9', '--set', '点位名称=x'), ('backup', 'P'),
          ('accept', 'P', '--style', '核对'), ('accept', 'P', '--confirm-date', '2026-12-20'), ('ledger', 'export'),
          ('config', '--set', '平台项目=测试'), ('undo',)]


@pytest.mark.parametrize('args', WRITES, ids=lambda a: '-'.join(a[:3:2]))
def test_write_commands_share_one_contract(args, work, project, tmp_path, capsys, monkeypatch):
    assert run('add', project, '--set', '设备类型=烟感', '--set', '设备序列号=QATEST01', '-y') == 0
    ident = lb.ListBook.open(project, create=False).devices()[0]['设备编号']
    args = [{'P': project, 'D': ident}.get(x, x) for x in args]
    capsys.readouterr()
    before = snapshot(tmp_path)
    for more in (['-n'], ['-n', '-y'], ['-n', '--json']):
        assert run(*args, *more) == 0 and snapshot(tmp_path) == before, more
    capsys.readouterr()
    code, out = run(*args, capsys=capsys)
    assert code == 3 and '加 -y' in out and snapshot(tmp_path) == before
    assert cli.main([*map(str, args), '--json']) == 3
    data = json.loads(capsys.readouterr().out)  # 标准输出只有 JSON
    assert not data.get('已执行') and not data.get('已撤销')
    monkeypatch.setattr(ui, 'tty', lambda: True)
    monkeypatch.setattr(builtins, 'input', lambda *_: 'n')
    code, out = run(*args, capsys=capsys)
    assert code == 3 and '已取消' in out

    def stop(error):
        def reply(*_):
            raise error
        return reply
    for error in (KeyboardInterrupt, EOFError):
        monkeypatch.setattr(builtins, 'input', stop(error))
        assert run(*args) == 130
    assert snapshot(tmp_path) == before
    monkeypatch.setattr(builtins, 'input', lambda *_: '是')
    assert run(*args) == 0 and snapshot(tmp_path) != before


def test_yes_still_checks(work, project):
    assert run('add', project, '--set', '设备类型=烟感', '--set', '平台状态=已入库', '-y') == 2
    assert not journal.operations()


def test_platform_round_trip_uses_the_same_codes(work, project, vision, capsys):
    folder = project / '安装照片' / '一'
    photo(folder, 'a.jpg')
    d = DEVICES[0]
    vision.set({'a': {'类型': '铭牌', 'devices': [{k: d[k] for k in ('设备类型', '品牌', '设备型号', 'IMEI码', '设备模型（设备侧）')} | {'安装位置': '水池'}]}})
    assert run('scan', folder) == 3 and vision.calls() == []
    assert run('scan', folder, '-y') == 0
    for args in (('platform', 'export', folder), ('batch', '--from', 'photos', folder)):
        assert run(*args) == 3 and run(*args, '-n') == 0
    assert run('platform', 'export', folder, '-y') == 0
    for name in (('platform', 'import'), ('import',)):  # 旧写法也是 3
        assert run(*name, folder, '--all-success') == 3 and run(*name, folder, '--all-success', '-n') == 0
    assert not (project / lb.NAME).exists()
    assert run('import', folder, '--all-success', '-y') == 0 and (project / lb.NAME).exists()
    capsys.readouterr()
    code, out = run('platform', 'import', capsys=capsys)
    assert code == 2 and '还要输入' in out
