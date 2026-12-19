"""SQLite 索引：只为跨项目列表、Tab 和冲突检查快一些，随时可以删掉重建；设备数据以各项目的项目设备清单为准。

每份清单记下哈希，变了才重读；索引坏了就删掉重建。"""
from __future__ import annotations

import re

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from . import DeviceError, company as co, journal, legacy, listbook as lb, paths

VERSION = 2


@dataclass
class Entry:
    project: Path
    list_path: Path
    values: dict

    @property
    def id(self) -> str:
        return self.values.get('设备编号', '')

    @property
    def company(self) -> str:
        return self.project.parent.parent.name


preview = False  # 仅预览（-n）时为真：索引只在内存里更新


def _schema(db: sqlite3.Connection) -> None:
    if db.execute('PRAGMA user_version').fetchone()[0] != VERSION:
        db.executescript(f'DROP TABLE IF EXISTS lists; DROP TABLE IF EXISTS devices;'
                         f'CREATE TABLE lists (path TEXT PRIMARY KEY, project TEXT, hash TEXT, problem TEXT);'
                         f'CREATE TABLE devices (id TEXT, path TEXT, project TEXT, data TEXT);'
                         f'PRAGMA user_version={VERSION};')


def _copy() -> sqlite3.Connection | None:
    """现有索引的内存副本，不碰磁盘上的；没有或读不出时为 None。"""
    path, db = paths.state_dir() / 'index.sqlite', sqlite3.connect(':memory:')
    try:
        with closing(sqlite3.connect(f'{path.absolute().as_uri()}?mode=ro', uri=True, timeout=10)) as disk:
            disk.backup(db)
        if db.execute('PRAGMA user_version').fetchone()[0] == VERSION:
            return db
    except sqlite3.Error:
        pass
    db.close()
    return None


def saved(root: Path) -> tuple[list[Entry], list[str]] | None:
    """上次检查的 (设备, 读不出的清单)，不重新扫描；这个根目录还没检查过时为 None。"""
    if (db := _copy()) is None:
        return None
    with closing(db):
        lists = [(p, problem) for p, problem in db.execute('SELECT path, problem FROM lists') if root in Path(p).parents]
        entries = [Entry(Path(project), Path(p), json.loads(data)) for p, project, data in db.execute('SELECT path, project, data FROM devices')
                   if root in Path(p).parents]
    return (entries, [problem for _, problem in lists if problem]) if lists else None


def _connect() -> sqlite3.Connection:
    if preview:
        db = _copy() or sqlite3.connect(':memory:')
        _schema(db)
        return db
    path = paths.state_dir() / 'index.sqlite'
    path.parent.mkdir(parents=True, exist_ok=True)
    for again in (False, True):
        db = sqlite3.connect(path, timeout=10)
        try:
            _schema(db)
            return db
        except sqlite3.DatabaseError:
            db.close()
            if again:
                raise
            path.unlink(missing_ok=True)
    raise AssertionError


def refresh(root: Path) -> tuple[list[Entry], list[str], int]:
    """(全部设备, 读不出的清单, 重新读的清单数)。"""
    entries, problems, fresh = [], [], 0
    with closing(_connect()) as db, db:
        old = {r[0]: r[1:] for r in db.execute('SELECT path, project, hash, problem FROM lists')}
        seen = set()
        for project in co.all_projects(root):
            try:
                found = lb.where(project)
            except OSError:
                continue
            if len(found) > 1:
                problems.append(f'{project.name}：有 {len(found)} 份有效清单，先确认用哪份')
            for path in found:
                key, digest = str(path), journal.file_hash(path)
                seen.add(key)
                hit = old.get(key)
                if not hit or hit[1] != digest:
                    fresh += 1
                    problem, devices = '', []
                    try:
                        if legacy.is_old_list(path):
                            problem = '旧格式，先 device adopt'
                        else:
                            book = lb.ListBook.open(project, path, create=False)
                            devices = [book.full(d['设备编号']) for d in book.devices()]
                    except (DeviceError, OSError, KeyError, ValueError) as e:
                        problem = str(e).splitlines()[0]
                    db.execute('DELETE FROM devices WHERE path=?', (key,))
                    db.executemany('INSERT INTO devices VALUES (?,?,?,?)',
                                   [(d['设备编号'], key, str(project), json.dumps(d, ensure_ascii=False)) for d in devices])
                    db.execute('INSERT OR REPLACE INTO lists VALUES (?,?,?,?)', (key, str(project), digest, problem))
                    hit = (str(project), digest, problem)
                if hit[2]:
                    problems.append(f'{project.name}：{hit[2]}')
        for gone in set(old) - seen:
            db.execute('DELETE FROM lists WHERE path=?', (gone,))
            db.execute('DELETE FROM devices WHERE path=?', (gone,))
        for path, project, data in db.execute('SELECT path, project, data FROM devices ORDER BY project, id'):
            entries.append(Entry(Path(project), Path(path), json.loads(data)))
    return entries, problems, fresh


def drop() -> bool:
    path = paths.state_dir() / 'index.sqlite'
    existed = path.exists()
    path.unlink(missing_ok=True)
    return existed


def conflicts(entries: list[Entry]) -> list[str]:
    """跨项目同一标识（同名不自动配对，只报告）；设备编号重复。"""
    out, seen = [], {}
    for e in entries:
        for f in ('设备编号', *lb.IDENT):
            v = e.values.get(f)
            if not v:
                continue
            key = (f, v.lower())
            if key in seen and seen[key].list_path != e.list_path:
                other = seen[key]
                out.append(f'{f} {v} 同时在 {other.company}/{other.project.name} 和 {e.company}/{e.project.name}')
            seen.setdefault(key, e)
    return out


VIEWS = {'全部': '全部设备', '待入库': '平台状态待入库或入库失败', '待验收': '已安装还没验收', '维修中': '维修中或送修',
         '待安装': '登记了还没装', '已拆除': '拆除、回收或报废的'}


def view(entries: list[Entry], name: str = '全部', query: str = '') -> list[Entry]:
    pick = {
        '全部': lambda v: True,
        '待入库': lambda v: v.get('平台状态') in ('待入库', '入库失败'),
        '待验收': lambda v: v.get('安装状态') == '已安装' and v.get('验收状态') != '已验收',
        '维修中': lambda v: v.get('运行状态') in ('维修中', '送修'),
        '待安装': lambda v: v.get('安装状态') == '待安装',
        '已拆除': lambda v: v.get('安装状态') == '已拆除' or v.get('运行状态') in ('已回收', '已报废'),
    }
    if name not in pick:
        raise DeviceError(f'没有视图「{name}」；可选：{"、".join(VIEWS)}')
    out = [e for e in entries if pick[name](e.values)]
    for word in query.lower().split():
        out = [e for e in out if word in f'{e.company} {e.project.name} {" ".join(e.values.values())}'.lower()]
    return out


WORDS = {'imei': 'IMEI码', 'sn': '设备序列号', '序列号': '设备序列号', 'mac': 'MAC地址', '资产': '资产编号', '条码': '条码编号'}


def _norm(field: str, value: str) -> str:
    value = (value or '').strip().lower()
    return re.sub(r'[-:.\s]', '', value) if field == 'MAC地址' else value


def exact(entries: list[Entry], text: str) -> list[Entry]:
    """按标识精确查找（跨项目，不做模糊匹配）：设备编号、IMEI、SN、MAC（忽略大小写和分隔符）、资产编号、条码、旧识别键。
    可写「SN xxx」「MAC xxx」等只在那一种标识里找。"""
    from . import listbook as lb

    head, _, rest = text.strip().partition(' ')
    fields = [WORDS[head.lower()]] if rest and head.lower() in WORDS else ['设备编号', *lb.IDENT]
    value = rest.strip() if rest and head.lower() in WORDS else text.strip()
    out = []
    for e in entries:
        if any(_norm(f, e.id if f == '设备编号' else e.values.get(f, '')) == _norm(f, value) and value for f in fields) \
                or (len(fields) > 1 and value in (e.values.get('旧识别键') or '').split('；')):
            out.append(e)
    return out
