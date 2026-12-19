"""命令行规范：每个命令 -h 退出 0（project 用它探测）、固定取值在 -h 和 Tab 各带说明、-n/-y/-h 用语统一、帮助不以句号结尾；
旧命令和中文别名照常可用；--describe 给 can 读；completions/_device 与生成结果一致，并在真正的 zsh 里按 Tab 核对。"""
import argparse
import json
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from device import cli, describe, listbook as lb, rules
from conftest import run

FOLDER = Path(__file__).parents[1] / 'completions'
FIXED = {'-n': '仅预览改动，不执行', '-y': '跳过确认，直接执行', '-h': '显示用法'}


def subparsers():
    top = cli.parser()
    sub = next(x for x in top._actions if isinstance(x, argparse._SubParsersAction))
    return top, sub.choices


def test_every_command_and_legacy_alias_answers_help_with_exit_0():
    _, subs = subparsers()
    legacy = ['batch', 'import', 'collect', 'split', 'change', 'points', 'status', '入库表', '回填', '汇总', '拆分', '点位', '读照片', '补充', '验收', '规则', '变更']
    for name in [*subs, *legacy]:
        done = subprocess.run([sys.executable, '-m', 'device', name, '--help'], capture_output=True, text=True)
        assert done.returncode == 0 and '用法：' in done.stdout, (name, done.stderr)


def test_fixed_values_are_described_in_help_and_completion():
    top, subs = subparsers()
    completion = describe.completion(top)
    for name, p in subs.items():
        text = p.format_help()
        for x in p._actions:
            words = getattr(x, 'words', None)
            if x.choices and not isinstance(x, argparse._SubParsersAction):
                assert words and set(x.choices) <= set(words), (name, x.dest)
            for k, v in (words or {}).items():
                assert re.search(rf'^  {re.escape(k)}\s+{re.escape(v)}$', text, re.M), (name, k)
                quoted = v.replace("'", "'\\''")
                assert f"{k}\\:'\\''{quoted}'\\''" in completion or f"{k}:{v}" in completion, (name, k)
            for k, v in (getattr(x, 'fields', None) or {}).items():
                assert k in text and f'{k}:{v}' in completion
        for flag, wording in FIXED.items():
            action = next((x for x in p._actions if flag in x.option_strings), None)
            if action:
                assert action.help == wording, (name, flag)
    for k, v in cli.VALUES.items():
        if k in cli.FIELD:
            assert all(f'{w}:{d}' in completion for w, d in v.items())


def test_help_texts_follow_the_style():
    top, subs = subparsers()
    for p in [top, *subs.values()]:
        for x in p._actions:
            text = x.help or ''
            assert not text.endswith('。'), text
    for desc in cli.COMMANDS.values():
        assert not desc.endswith('。')


def test_errors_are_chinese_with_exit_2(capsys):
    code, out = run('list', '--view', '不存在', capsys=capsys)
    assert code == 2 and '没有「不存在」这一项' in out and '用法见' in out
    code, out = run('install', capsys=capsys)
    assert code == 2 and '还要输入' in out


def test_legacy_translation():
    assert cli.translate(['batch', '--from', 'photos', 'x']) == ['platform', 'export', '--from', 'photos', 'x']
    assert cli.translate(['change', 'p', 'd', '移机', '--location', 'a b'])[0] == 'install'
    assert cli.translate(['change', 'p', 'd', '维修', '--note', '移机'])[0] == 'service'
    assert cli.translate(['status', 'x']) == ['list', '--files', 'x']
    with pytest.raises(Exception, match='device edit'):
        cli.translate(['scan', 'x', '--device=1'])


def test_describe_lists_tasks_and_commands():
    assert '--describe ' in cli.parser().format_help().replace('、', ' ')
    done = subprocess.run([sys.executable, '-m', 'device', '--describe'], capture_output=True, text=True)
    tasks = [json.loads(l) for l in done.stdout.splitlines()]
    assert tasks and all(t['run'].startswith('device') and not t['task'].endswith('。') for t in tasks)
    tree = json.loads(subprocess.run([sys.executable, '-m', 'device', '--describe-commands'], capture_output=True, text=True).stdout)
    paths = {c['path'] for c in tree['commands']}
    assert {f'device {n}' for n in cli.COMMANDS} <= paths and tree['moved']['device batch'] == 'device platform export'
    help_of = {c['path']: c['help'] for c in tree['commands']}
    for name in ('platform export', 'platform import', 'platform points', 'ledger export', 'ledger collect', 'ledger split'):
        text = help_of[f'device {name}']
        assert text and '--dry-run' in text, name


def test_completion_file_is_up_to_date():
    text = (FOLDER / '_device').read_text()
    for more in ([], ['zsh']):
        assert subprocess.run([sys.executable, '-m', 'device', '--print-completion', *more], capture_output=True, text=True).stdout == text


def tab(line: str, home: Path, extra_path: str) -> str:
    """全新的 zsh 里输入 line 再按一次 Tab，返回屏幕上的文字。"""
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(home)
        os.execvpe('zsh', ['zsh', '-f'], {'PATH': f'{extra_path}:{os.environ["PATH"]}', 'HOME': str(home), 'TERM': 'xterm',
                                          'LANG': 'en_US.UTF-8', 'COLUMNS': '200', **{k: v for k, v in os.environ.items() if k.startswith('DEVICE_')}})

    def read(until: str, limit: float) -> str:
        out, end, quiet = b'', time.time() + limit, 0.0
        while time.time() < end:
            if select.select([fd], [], [], 0.1)[0]:
                out, quiet = out + os.read(fd, 65536), 0.0
            else:
                quiet += 0.1
                if quiet > 0.8 and until.encode() in out:
                    break
        return re.sub(r'\x1b\[[0-9;?]*[a-zA-Z]', '', out.decode(errors='replace'))

    try:
        os.write(fd, f"stty cols 200 rows 60; fpath=({FOLDER} $fpath); autoload -Uz compinit; compinit -u -d {home}/dump; "
                     "setopt no_list_beep auto_list no_list_ambiguous; LISTMAX=999; PS1='%% '; "
                     # 和日常的 shell 一样有几轮匹配规则：有候选却返回失败时，zsh 会逐轮重跑并打乱顺序
                     "zstyle ':completion:*' matcher-list '' 'm:{a-zA-Z}={A-Za-z}' 'r:|=*' 'l:|=* r:|=*'; print RE''ADY\n".encode())
        assert 'READY' in read('READY', 15)
        os.write(fd, line.encode() + b'\t')
        return read('', 8)
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        os.close(fd)


@pytest.fixture
def shim(tmp_path):
    """PATH 上的 device：指向本仓库，给动态补全（device _complete）用。"""
    folder = tmp_path / 'bin'
    folder.mkdir()
    (folder / 'device').write_text(f'#!/bin/sh\nexec {sys.executable} -m device "$@"\n')
    (folder / 'device').chmod(0o755)
    return str(folder)


@pytest.mark.skipif(not shutil.which('zsh'), reason='没有 zsh')
@pytest.mark.parametrize('line, words', [
    ('device ', cli.COMMANDS),
    ('device list --view ', cli.VIEW),
    ('device add x --kind ', cli.KIND),
    ('device add x --set ', {k: v for k, v in cli.FIELD.items() if k in ('系统', '运行状态', 'IMEI码')}),
    ('device add x --set 运行状态=', lb.RUN),
    ('device add x --set 系统=', lb.SYSTEMS),
    ('device add x --kind 材料 --set 状态=', cli.VALUES['状态']),
    ('device add x --kind 材料 --set 数', {'数量': cli.FIELD['数量'], '数据中台': cli.FIELD['数据中台']}),
    ('device add x --kind 合同 --set 合同', {'合同数量': cli.FIELD['合同数量'], '合同项': cli.FIELD['合同项']}),
    ('device point x add P1 --set 点位', {'点位名称': cli.FIELD['点位名称'], '点位编号': cli.FIELD['点位编号']}),
    ('device edit x --set 管理协议=', lb.PROTOCOLS),
    ('device scan x --set 入库状态=', cli.VALUES['入库状态']),
    ('device edit x --set 平台状态=', lb.PLATFORM_STATE),
    ('device edit x --role ', cli.ROLE),
    ('device install x d ', cli.INSTALL_ACTION),
    ('device service x d ', cli.SERVICE_ACTION),
    ('device service x d 更换 --old-state ', cli.OLD_STATE),
    ('device platform ', cli.PLATFORM_ACTION),
    ('device platform export --from ', cli.ORIGIN),
    ('device scan x --model ', cli.CHANNEL),
    ('device accept x --style ', cli.ACCEPT_STYLE),
    ('device ledger ', cli.LEDGER_ACTION),
    ('device backup x ', cli.BACKUP_ACTION),
    ('device backup x access d --protocol ', lb.PROTOCOLS),
    ('device point x ', cli.POINT_ACTION),
    ('device config --set ', {k: v for k, v in rules.SETTINGS.items()}),
    ('device edit x -', FIXED),
])
def test_one_tab_lists_every_word_with_its_description(line, words, tmp_path, shim):
    seen = tab(line, tmp_path, shim)
    for k, v in words.items():
        assert re.search(rf'{re.escape(k)}.* -- {re.escape(v)}', seen), f'{k}：{v}\n{seen}'


@pytest.mark.skipif(not shutil.which('zsh'), reason='没有 zsh')
def test_tab_offers_devices_of_the_project(project, tmp_path, shim):
    assert run('add', project, '--set', '设备类型=摄像机', '--set', '设备序列号=QATEST01', '-y') == 0
    assert run('add', project, '--set', '设备类型=交换机', '--set', '设备序列号=QATEST02', '-y') == 0
    ident = lb.ListBook.open(project, create=False).devices()[0]['设备编号']
    seen = tab(f'device install {project} ', tmp_path, shim)
    assert ident in seen and '摄像机' in seen, seen


@pytest.mark.skipif(not shutil.which('zsh'), reason='没有 zsh')
def test_tab_lists_commands_under_their_group(tmp_path, shim):
    """组名和顺序同 -h，各组的说明对齐在同一列。"""
    seen = tab("device ", tmp_path, shim)
    lines = [x.rstrip() for x in seen.splitlines()]
    rows = [m.group(1) for x in lines if (m := re.match(r"([a-z]+) +-- ", x)) or (m := re.fullmatch(f"({'|'.join(t for t, _ in cli.GROUPS)})", x))]
    assert rows == [x for title, names in cli.GROUPS for x in (title, *names)], seen
    assert len({x.index(" -- ") for x in lines if re.match(r"[a-z]+ +-- ", x)}) == 1, seen
