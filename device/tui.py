"""选择界面：有 zsh 和够新的 fzf 就用 tui.zsh（zsh-ui 外观），否则用编号菜单。动作都换成 device 的正式命令执行，
照样先预览再确认、记入历史，可以撤销。"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from . import DeviceError, index, ui

SCRIPT = Path(__file__).with_name('tui.zsh')
VIEWS = list(index.VIEWS)
# 对一台设备能做的事 → (说明, 要问的输入)
DEVICE_ACTS = {
    'show': ('查看详情、照片和履历', []), 'install': ('安装到位置或点位', ['安装位置']), 'move': ('移机到新位置', ['安装位置']),
    'remove': ('拆除', []), 'repair': ('报维修', ['说明']), 'restore': ('修好恢复在用', []), 'send': ('送修', ['说明']),
    'replace': ('更换成已登记的设备', ['新设备编号']), 'warranty': ('记一条质保', ['说明']), 'scrap': ('报废', ['说明']),
    'edit': ('修改字段', ['字段=值']), 'accept': ('登记验收日期（确已签收）', ['验收日期 YYYY-MM-DD']),
}
GLOBAL_ACTS = {'scan': ('识别照片目录', ['照片目录']), 'check': ('检查清单和冲突', []), 'adopt': ('看看哪些项目待接管', []),
               'history': ('操作历史', []), 'undo': ('撤销最近一次操作（先检查后续改动）', [])}


def fzf_ready() -> bool:
    if not shutil.which('zsh') or not shutil.which('fzf'):
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith('FZF_DEFAULT')}
    out = subprocess.run(['fzf', '--version'], capture_output=True, text=True, env=env, check=False).stdout
    m = re.match(r'(\d+)\.(\d+)', out)
    return bool(m) and (int(m[1]), int(m[2])) >= (0, 58)


def run(a) -> int:
    root = ui.root(a)
    if not fzf_ready():
        return menu(root)
    with tempfile.TemporaryDirectory(prefix='device-tui-') as state:
        env = os.environ | {'DEVICE_PYTHON': sys.executable, 'DEVICE_TUI_STATE': state, 'DEVICE_ROOT': str(root)}
        old = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            return subprocess.run(['zsh', '-f', str(SCRIPT)], env=env, check=False).returncode
        finally:
            signal.signal(signal.SIGINT, old)


def _state(name: str, default: str = '') -> str:
    try:
        return (Path(os.environ['DEVICE_TUI_STATE']) / name).read_text(encoding='utf-8').strip() or default
    except (KeyError, FileNotFoundError):
        return default


def _save(name: str, value: str) -> None:
    if 'DEVICE_TUI_STATE' in os.environ:
        (Path(os.environ['DEVICE_TUI_STATE']) / name).write_text(value, encoding='utf-8')


def entries(root: Path, view: str) -> list[index.Entry]:
    found, _, _ = index.refresh(root)
    return index.view(found, view)


def key(e: index.Entry) -> str:
    return f'{e.project}::{e.id}'


def line(e: index.Entry) -> str:
    v = e.values
    states = ' '.join(v.get(s) or '-' for s in ('运行状态', '安装状态', '平台状态', '验收状态'))
    ident = v.get('IMEI码') or v.get('设备序列号') or v.get('资产编号') or '-'
    return (f'{key(e)}\t{ui.pad(e.id, 10)} {ui.pad(v.get("设备类型") or "-", 14)} {ui.pad(ident, 17)} {ui.pad(v.get("安装位置") or "-", 20)}'
            f' \033[90m{states}  {e.project.name}\033[0m')


def _split(k: str) -> tuple[str, str]:
    project, _, ident = k.rpartition('::')
    return project, ident


def argv_for(act: str, k: str, answers: list[str]) -> list[str]:
    """动作 → device 正式命令的参数。"""
    project, ident = _split(k) if k else ('', '')
    first = answers[0] if answers else ''
    table = {
        'show': ['show', ident, '--project', project],
        'install': ['install', project, ident, '安装', '--location', first],
        'move': ['install', project, ident, '移机', '--location', first],
        'remove': ['install', project, ident, '拆除'],
        'repair': ['service', project, ident, '维修', '--note', first],
        'restore': ['service', project, ident, '恢复'],
        'send': ['service', project, ident, '送修', '--note', first],
        'replace': ['service', project, ident, '更换', '--replacement', first],
        'warranty': ['service', project, ident, '质保', '--note', first],
        'scrap': ['service', project, ident, '报废', '--note', first],
        'edit': ['edit', project, '--in', '清单', '--device', ident, '--set', first],
        'accept': ['accept', project, '--device', ident, '--confirm-date', first],
        'scan': ['scan', first],
        'check': ['check'], 'adopt': ['adopt'], 'history': ['history'], 'undo': ['undo'],
    }
    return [x for x in table[act] if x != ''] if act in ('repair', 'send', 'warranty', 'scrap') else table[act]


def act(name: str, k: str) -> int:
    from . import cli

    acts = {**DEVICE_ACTS, **GLOBAL_ACTS}
    if name not in acts:
        raise DeviceError(f'没有这个动作：{name}')
    answers = []
    for question in acts[name][1]:
        answer = input(f'{question}：').strip()
        if not answer and not question.startswith('说明'):
            print('没执行')
            return 0
        answers.append(answer)
    argv = argv_for(name, k, answers)
    print('$ device ' + ' '.join(ui.quote(x) if ' ' in x else x for x in argv))
    return cli.main(argv)


def helper(argv: list[str]) -> int:
    root = Path(os.environ.get('DEVICE_ROOT') or ui.root(type('A', (), {'root': None})()))
    what, *rest = argv or ['']
    if what == 'rows':
        found = entries(root, _state('view', '全部'))
        print('\n'.join(line(e) for e in found))
        if not found:
            print('\t（这个视图没有设备；^G 更多：识别照片、接管旧清单）')
    elif what == 'view':
        now = _state('view', '全部')
        step = int(rest[0]) if rest else 1
        _save('view', VIEWS[(VIEWS.index(now) + step) % len(VIEWS)] if now in VIEWS else VIEWS[0])
    elif what == 'label':
        print(_state('view', '全部'))
    elif what == 'preview':
        if rest and rest[0]:
            project, ident = _split(rest[0])
            from . import cli

            return cli.main(['show', ident, '--project', project])
    elif what == 'actions':
        table = DEVICE_ACTS if rest and rest[0] else GLOBAL_ACTS
        for k, (desc, _) in table.items():
            print(f'{k}\t{ui.pad(desc, 30)}')
    elif what == 'act':
        return act(rest[0], rest[1] if len(rest) > 1 else '')
    else:
        raise DeviceError('device _tui rows|view|label|preview|actions|act')
    return 0


def menu(root: Path) -> int:
    """没有 fzf 时的编号菜单：选视图 → 选设备 → 选动作。"""
    view = '全部'
    while True:
        found = entries(root, view)
        print(f'\n视图：{view}（{len(found)} 台）')
        for i, e in enumerate(found[:50], 1):
            print(f'  {i:>3}  {line(e).split(chr(9), 1)[1]}')
        if len(found) > 50:
            print(f'  ……共 {len(found)} 台，用 device list --query 筛选')
        print('  v 换视图   g 更多   q 退出')
        pick = input('选设备编号：').strip()
        if pick in ('q', ''):
            return 0
        if pick == 'v':
            view = ui.choose('视图', VIEWS) or view
            continue
        if pick == 'g':
            chosen = ui.choose('做什么', [f'{k}  {d}' for k, (d, _) in GLOBAL_ACTS.items()])
            if chosen:
                act(chosen.split()[0], '')
            continue
        if not pick.isdigit() or not 1 <= int(pick) <= min(len(found), 50):
            print('没有这个编号')
            continue
        e = found[int(pick) - 1]
        chosen = ui.choose(f'{e.id} 做什么', [f'{k}  {d}' for k, (d, _) in DEVICE_ACTS.items()])
        if chosen:
            act(chosen.split()[0], key(e))
