"""命令行的共用部分：预览 → 确认 → 执行，找项目，表格输出。

退出码和 desk 时期一致：0 完成、只看（-n）或没有确认；1 有冲突或待处理事项；2 出错；130 取消。"""
from __future__ import annotations

import json
import shlex
import sys
import unicodedata
from pathlib import Path

from . import DeviceError, company as co, journal, listbook as lb, paths, rules
from .journal import Plan


def width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in text)


def pad(text: str, n: int) -> str:
    return text + ' ' * max(0, n - width(text))


def table(rows: list[list[str]]) -> str:
    size = [max(width(r[c]) for r in rows) for c in range(len(rows[0]))]
    return '\n'.join('  '.join(pad(v, n) for v, n in zip(r, size)).rstrip() for r in rows)


def dump(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask(question: str, default: str = '') -> str:
    return input(f'{question}{f"（{default}）" if default else ""}：').strip() or default


def choose(question: str, options: list[str]) -> str:
    while True:
        print(f'{question}：' + '  '.join(f'{n}) {o}' for n, o in enumerate(options, 1)))
        got = ask('选编号，回车跳过')
        if not got or got in options:
            return got
        if got.isdigit() and 1 <= int(got) <= len(options):
            return options[int(got) - 1]


def go(a, what: str = '执行') -> bool:
    """预览已打印之后，是否执行：-n 只看；-y 直接执行；终端里问一句；不在终端又没有 -y 时不执行。"""
    if getattr(a, 'dry_run', False):
        print('（只看，没执行）')
        return False
    if getattr(a, 'yes', False):
        return True
    if not tty():
        print('没执行：不在终端里，要执行加 -y')
        return False
    try:
        answer = input(f'{what}？[y/N] ').strip().lower()
    except EOFError:
        answer = ''
    if answer in ('y', 'yes', '是'):
        return True
    print('没执行')
    return False


def finish(a, plans: Plan | list[Plan], what: str = '执行以上改动') -> int:
    """预览 → 确认 → 执行。返回 0；执行过的操作编号放在 a.done。"""
    plans = plans if isinstance(plans, list) else [plans]
    work = [p for p in plans if p.steps]
    a.done = []
    if not getattr(a, 'json', False):
        for p in plans:
            print(p.title)
            for line in p.lines() or ['没有需要改动的内容']:
                print(f'  {line}')
    if not work:
        if getattr(a, 'json', False):
            dump({'预览': [{'操作': p.title, '步骤': p.lines()} for p in plans], '已执行': False})
        return 0
    if not go(a, what):
        if getattr(a, 'json', False):
            dump({'预览': [{'操作': p.title, '步骤': p.lines()} for p in plans], '已执行': False})
        return 0
    for p in work:
        try:
            a.done.append(journal.apply(p, p.ref))
        except DeviceError as e:
            done = '、'.join(a.done)
            raise DeviceError(f'{p.title}：{e}' + (f'\n前面 {len(a.done)} 个已完成，历史编号：{done}' if done else '')) from e
    if getattr(a, 'json', False):
        dump({'已执行': True, '历史': a.done})
    else:
        print(f'✓ 完成；撤销：device undo {a.done[-1]}' + (f'（本次共 {len(a.done)} 个操作：{"、".join(a.done)}）' if len(a.done) > 1 else ''))
    return 0


def root(a) -> Path:
    where = rules.root(getattr(a, 'root', None))
    if where is None:
        raise DeviceError('还没有设置根目录（放各公司文件夹的地方）：device config --set 根目录=<路径>，或加 --root <路径>')
    if not where.is_dir():
        raise DeviceError(f'根目录不存在：{where}')
    return where


def locate(a, text: str) -> Path:
    """项目：路径（项目里任一位置），或根目录下文件夹全名、公司/文件夹、只对应一个项目的关键词。"""
    at = Path(text).expanduser()
    if at.exists():
        at = at.resolve()
        if project := paths.project_of(at):
            return project
        if at.is_dir():
            return at  # 不在 01_客户项目 下的文件夹（演练、外部）按项目处理
        raise DeviceError(f'{at} 不是项目目录')
    every = co.all_projects(root(a))
    names = [p for p in every if text in (p.name, f'{p.parent.parent.name}/{p.name}')]
    names = names or [p for p in every if text.lower() in p.name.lower()]
    if len(names) == 1:
        return names[0]
    if not names:
        raise DeviceError(f'没有项目「{text}」（写项目文件夹路径，或根目录下的文件夹名）')
    raise DeviceError(f'「{text}」对应多个项目：' + '、'.join(f'{p.parent.parent.name}/{p.name}' for p in names[:10]))


def plan_for(book: lb.ListBook, title: str) -> Plan:
    """清单改动的计划：新建清单时补建目录；变更记录写上这次的操作编号。"""
    plan = Plan(title, book.project)
    plan.ref = journal.new_id()
    data = book.save(plan.ref)
    plan.details += book.changes
    if book.fresh:
        plan.mkdir(book.path.parent)
        plan.write(book.path, data, '新建项目设备清单', seen=None)
    else:
        plan.write(book.path, data, '', seen=book.seen)
    return plan


def quote(path: Path | str) -> str:
    return shlex.quote(str(path))
