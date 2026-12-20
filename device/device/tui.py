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

from . import DeviceError, home, index, ui

SCRIPT = Path(__file__).with_name('tui.zsh')
VIEWS = list(index.VIEWS)


def _sets(*pairs):
    return [x for k, v in pairs if v for x in ('--set', f'{k}={v}')]


# 问题：(说明, 类型, 取值表)。类型 text 必填、opt 可空、project 选项目、pick 选固定词、sure 确认才继续
P = ('项目', 'project', None)
# 对一台设备能做的事 → (说明, 要问的, 生成 device 参数)；k 是项目目录，i 是设备编号
DEVICE_ACTS = {
    'show': ('查看详情、照片和履历', [], lambda x, k, i: ['show', i, '--project', k]),
    'install': ('安装到位置或点位', [('安装位置', 'opt', None), ('点位编号', 'opt', None)],
                lambda x, k, i: ['install', k, i, '安装', *(['--location', x['安装位置']] if x['安装位置'] else []),
                                 *(['--point', x['点位编号']] if x['点位编号'] else [])]),
    'move': ('移机到新位置或点位', [('安装位置', 'opt', None), ('点位编号', 'opt', None)],
             lambda x, k, i: ['install', k, i, '移机', *(['--location', x['安装位置']] if x['安装位置'] else []),
                              *(['--point', x['点位编号']] if x['点位编号'] else [])]),
    'remove': ('拆除', [('说明', 'opt', None)], lambda x, k, i: ['install', k, i, '拆除', *(['--note', x['说明']] if x['说明'] else [])]),
    'service': ('维修、恢复、送修、回收、质保、报废', [('动作', 'pick', None),
                                                   ('说明', 'opt', None)],
                lambda x, k, i: ['service', k, i, x['动作'], *(['--note', x['说明']] if x['说明'] else [])]),
    'replace': ('更换（新设备已登记写编号，未登记写 IMEI码=…）', [('新设备', 'text', None)],
                lambda x, k, i: ['service', k, i, '更换', *(['--set', x['新设备']] if '=' in x['新设备'] else ['--replacement', x['新设备']])]),
    'edit': ('修改字段', [('字段=值', 'text', None)], lambda x, k, i: ['edit', k, '--in', '清单', '--device', i, '--set', x['字段=值']]),
    'point': ('关联到点位', [('点位编号', 'text', None)], lambda x, k, i: ['point', k, 'link', x['点位编号'], '--device', i]),
    'photo': ('关联照片（人工确认）', [('照片（项目内相对路径）', 'text', None), ('角色', 'pick', None)],
              lambda x, k, i: ['edit', k, '--in', '清单', '--photo', x['照片（项目内相对路径）'], '--link', i, '--role', x['角色']]),
    'signed': ('登记验收日期（确已签收）', [('验收日期 YYYY-MM-DD', 'text', None)],
               lambda x, k, i: ['accept', k, '--device', i, '--confirm-date', x['验收日期 YYYY-MM-DD']]),
    'save-config': ('登记一版加密配置备份（只记引用）', [('文件引用（vault:名称 或加密文件路径）', 'text', None), ('加密方式', 'pick', None)],
               lambda x, k, i: ['backup', k, 'config', i, '--file', x['文件引用（vault:名称 或加密文件路径）'], '--encryption', x['加密方式']]),
    'access': ('登记管理协议、账号和凭据引用', [('管理协议', 'pick', None), ('管理账号', 'opt', None), ('凭据引用 vault:名称', 'opt', None)],
               lambda x, k, i: ['backup', k, 'access', i, '--protocol', x['管理协议'], *(['--account', x['管理账号']] if x['管理账号'] else []),
                                *(['--credential', x['凭据引用 vault:名称']] if x['凭据引用 vault:名称'] else [])]),
    'versions': ('查看配置备份和管理方式', [], lambda x, k, i: ['backup', k, 'versions', i]),
}
GLOBAL_ACTS = {
    'new-device': ('新建设备（逐台，生成永久编号）', [P, ('系统', 'pick', None), ('设备类型', 'text', None),
                                                  ('标识（如 IMEI码=… 或 设备序列号=…，可空）', 'opt', None), ('安装位置', 'opt', None)],
                   lambda x, k, i: ['add', x['项目'], *_sets(('系统', x['系统']), ('设备类型', x['设备类型']), ('安装位置', x['安装位置'])),
                                    *(['--set', x['标识（如 IMEI码=… 或 设备序列号=…，可空）']] if x['标识（如 IMEI码=… 或 设备序列号=…，可空）'] else [])]),
    'new-bulk': ('新建批量设备（按数量）', [P, ('设备类型', 'text', None), ('数量', 'text', None), ('安装位置', 'opt', None)],
                 lambda x, k, i: ['add', x['项目'], '--kind', '批量', *_sets(('设备类型', x['设备类型']), ('数量', x['数量']), ('安装位置', x['安装位置']))]),
    'new-material': ('登记材料', [P, ('名称', 'text', None), ('数量', 'text', None), ('交接记录编号', 'opt', None)],
                     lambda x, k, i: ['add', x['项目'], '--kind', '材料', *_sets(('名称', x['名称']), ('数量', x['数量']), ('交接记录编号', x['交接记录编号']))]),
    'new-point': ('新建点位', [P, ('点位编号（可空，自动生成）', 'opt', None), ('点位名称', 'text', None), ('安装位置', 'opt', None)],
                  lambda x, k, i: ['point', x['项目'], 'add', *([x['点位编号（可空，自动生成）']] if x['点位编号（可空，自动生成）'] else []),
                                   *_sets(('点位名称', x['点位名称']), ('安装位置', x['安装位置']))]),
    'new-contract': ('登记合同项', [P, ('产品名称', 'text', None), ('合同数量', 'text', None)],
                     lambda x, k, i: ['add', x['项目'], '--kind', '合同', *_sets(('产品名称', x['产品名称']), ('合同数量', x['合同数量']))]),
    'points': ('列出项目的点位', [P], lambda x, k, i: ['point', x['项目'], 'list']),
    'scan': ('识别照片目录（发送前确认张数）', [('照片目录', 'text', None)], lambda x, k, i: ['scan', x['照片目录']]),
    'export': ('生成平台入库表（照片目录或项目）', [('照片目录或项目', 'text', None)], lambda x, k, i: ['platform', 'export', x['照片目录或项目']]),
    'import': ('回填平台入库结果', [('照片目录或入库表', 'text', None), ('结果', 'pick', {
        'all': '这份表全部入库成功', 'success': '只写成功的 IMEI', 'failed': '只写失败的 IMEI', 'result': '平台结果表'}), ('IMEI 或结果表（全部成功时留空）', 'opt', None)],
        lambda x, k, i: ['platform', 'import', x['照片目录或入库表'],
                         *(['--all-success'] if x['结果'] == 'all' else [f'--{x["结果"]}', x['IMEI 或结果表（全部成功时留空）']])]),
    'convert': ('消防主机点位表转平台导入表', [('点位表', 'text', None), ('平台模版', 'text', None), ('主机规则', 'pick', None)],
                lambda x, k, i: ['platform', 'points', x['点位表'], x['平台模版'], '--host', x['主机规则']]),
    'accept': ('生成验收单', [P, ('验收类型', 'pick', None)], lambda x, k, i: ['accept', x['项目'], '--style', x['验收类型']]),
    'summary': ('导出设备汇总（不改台账）', [], lambda x, k, i: ['ledger', 'export']),
    'collect': ('汇总进公司台账下一版', [], lambda x, k, i: ['ledger', 'collect']),
    'backup': ('备份项目设备清单', [P], lambda x, k, i: ['backup', x['项目']]),
    'backups': ('查看配置备份引用和管理方式', [P], lambda x, k, i: ['backup', x['项目'], 'versions']),
    'config': ('查看规则', [('项目（可空为全局）', 'opt', None)], lambda x, k, i: ['config', *([x['项目（可空为全局）']] if x['项目（可空为全局）'] else [])]),
    'set-config': ('设置规则', [('项目（可空为全局）', 'opt', None), ('键=值', 'text', None)],
                   lambda x, k, i: ['config', *([x['项目（可空为全局）']] if x['项目（可空为全局）'] else []), '--set', x['键=值']]),
    'check': ('检查清单和冲突', [], lambda x, k, i: ['check']),
    'adopt': ('看看哪些项目待接管', [], lambda x, k, i: ['adopt']),
    'history': ('操作历史', [], lambda x, k, i: ['history']),
    'undo': ('撤销指定操作（先检查后续改动）', [('历史编号（可空为最近一次）', 'undo', None)],
             lambda x, k, i: ['undo', *([x['历史编号（可空为最近一次）']] if x['历史编号（可空为最近一次）'] else [])]),
}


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
    found, problems, _ = index.refresh(root)
    n = home.counts(found, problems)
    _save('now', f'{home.summary(n)}\n下一步  {home.following(n)[1]}')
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


def picks(label: str) -> dict[str, str]:
    from . import cli, listbook as lb

    return {'系统': lb.SYSTEMS, '角色': lb.ROLES, '加密方式': lb.ENCRYPTION, '管理协议': lb.PROTOCOLS,
            '验收类型': cli.ACCEPT_STYLE, '主机规则': cli.host_words(),
            '动作': {k: v for k, v in cli.SERVICE_ACTION.items() if k != '更换'}}[label]


def argv_for(name: str, k: str, answers: dict) -> list[str]:
    """动作 → device 正式命令的参数。"""
    project, ident = _split(k) if k else ('', '')
    return (DEVICE_ACTS if k else GLOBAL_ACTS)[name][2](answers, project, ident)


def _project(root: Path) -> str:
    from . import company as co

    found = co.all_projects(root)
    if found:
        print('\n'.join(f'  {n}) {p.parent.parent.name}/{p.name}' for n, p in enumerate(found, 1)))
    got = input('项目（编号、名称或路径）：').strip()
    if got.isdigit() and 1 <= int(got) <= len(found):
        return str(found[int(got) - 1])
    return got


def act(name: str, k: str, root: Path | None = None) -> int:
    from . import cli, journal

    acts = DEVICE_ACTS if k else GLOBAL_ACTS
    if name not in acts:
        raise DeviceError(f'没有这个动作：{name}')
    answers: dict[str, str] = {}
    for label, kind, table in acts[name][1]:
        if kind == 'project':
            answer = _project(root or Path(os.environ.get('DEVICE_ROOT', '.')))
        elif kind == 'pick':
            table = table or picks(label)
            answer = ui.choose(label, [f'{w}  {d}' for w, d in table.items()]).split('  ')[0]
        elif kind == 'undo':
            for op in journal.operations('')[:10]:
                print(f'  {op["id"]}  {op["status"]}  {op["title"]}')
            answer = input(f'{label}：').strip()
        else:
            answer = input(f'{label}：').strip()
        if not answer and kind in ('text', 'project', 'pick'):
            print('没执行')
            return 0
        answers[label] = answer
    argv = argv_for(name, k, answers)
    print('$ device ' + ' '.join(ui.quote(x) if (' ' in x or not x) else x for x in argv))
    return cli.main(argv)


def helper(argv: list[str]) -> int:
    root = Path(os.environ.get('DEVICE_ROOT') or ui.root(type('A', (), {'root': None})()))
    what, *rest = argv or ['']
    if what == 'rows':
        found = entries(root, _state('view', '全部'))
        print('\n'.join(line(e) for e in found))
        if not found:
            print('\t（这个视图没有设备；^G 更多：新建设备、材料、批量、点位，识别照片，入库，验收，汇总，撤销）')
    elif what == 'view':
        now = _state('view', '全部')
        step = int(rest[0]) if rest else 1
        _save('view', VIEWS[(VIEWS.index(now) + step) % len(VIEWS)] if now in VIEWS else VIEWS[0])
    elif what == 'label':
        print(_state('view', '全部'))
    elif what == 'now':
        print(_state('now'))
    elif what == 'preview':
        if rest and rest[0]:
            project, ident = _split(rest[0])
            from . import cli

            return cli.main(['show', ident, '--project', project])
    elif what == 'actions':
        table = DEVICE_ACTS if rest and rest[0] else GLOBAL_ACTS
        for k, (desc, *_) in table.items():
            print(f'{k}\t{ui.pad(desc, 30)}')
    elif what == 'act':
        return act(rest[0], rest[1] if len(rest) > 1 else '', root)
    else:
        raise DeviceError('device _tui rows|view|label|now|preview|actions|act')
    return 0


def _try(name: str, k: str, root: Path) -> None:
    """编号菜单里的一个动作：^C 或出错只结束这个动作。"""
    try:
        act(name, k, root)
    except (KeyboardInterrupt, EOFError):
        print('\n已取消')
    except DeviceError as e:
        print(f'✗ {e}', file=sys.stderr)


def menu(root: Path) -> int:
    """没有 fzf 时的编号菜单：选视图 → 选设备 → 选动作。"""
    view = '全部'
    while True:
        every, problems, _ = index.refresh(root)
        found, n = index.view(every, view), home.counts(every, problems)
        print(f'\n{home.summary(n)}\n下一步  {home.following(n)[0]}')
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
            chosen = ui.choose('做什么', [f'{k}  {d}' for k, (d, *_) in GLOBAL_ACTS.items()])
            if chosen:
                _try(chosen.split()[0], '', root)
            continue
        if not pick.isdigit() or not 1 <= int(pick) <= min(len(found), 50):
            print('没有这个编号')
            continue
        e = found[int(pick) - 1]
        chosen = ui.choose(f'{e.id} 做什么', [f'{k}  {d}' for k, (d, *_) in DEVICE_ACTS.items()])
        if chosen:
            _try(chosen.split()[0], key(e), root)
