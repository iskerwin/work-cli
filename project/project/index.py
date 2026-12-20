"""SQLite 索引：只为列表和待处理数快一些，随时可以删掉重建；项目数据以 项目概览.md 为准。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import ProjectError, config, model, overview
from .config import Config

VERSION = 3
KEEP = ("项目名称", "城市", "所属公司", "项目类别", "状态", "管理模式", "客户", "联系人", "项目经理", "项目编号", "合同金额", "计划结束")


@dataclass
class Row:
    folder: Path
    company: str
    managed: bool
    fields: dict
    issues: list[dict]  # {"kind", "text"}
    used: str = ""

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def business(self) -> str:
        """概览里的业务状态；没接管或没写时为空。"""
        return str(self.fields.get("状态") or "")

    @property
    def status(self) -> str:
        """列表里显示和筛选用的状态：简单项目不看业务状态。"""
        return "未接管" if not self.managed else "简单" if self.fields.get("管理模式") == "简单" else self.business or "跟进中"

    def json(self) -> dict:
        return {"文件夹": str(self.folder), "名称": self.name, "公司": self.company, "已接管": self.managed, **self.fields,
                "状态": self.status, "业务状态": self.business,
                "待处理": [f"{i['kind']}：{i['text']}" for i in self.issues]}


preview = False  # 仅预览（-n）时为真：索引只在内存里更新，也不记「最近使用」


def _schema(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
        db.executescript(f"DROP TABLE IF EXISTS projects; DROP TABLE IF EXISTS recent;"
                         f"CREATE TABLE projects (folder TEXT PRIMARY KEY, mark TEXT, managed INTEGER, fields TEXT, issues TEXT);"
                         f"CREATE TABLE recent (folder TEXT PRIMARY KEY, used TEXT); PRAGMA user_version={VERSION};")


def _copy() -> sqlite3.Connection | None:
    """现有索引的内存副本，不碰磁盘上的；没有或读不出时为 None。"""
    path, db = config.state_dir() / "index.sqlite", sqlite3.connect(":memory:")
    try:
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=10)) as disk:
            disk.backup(db)
        if db.execute("PRAGMA user_version").fetchone()[0] == VERSION:
            return db
    except sqlite3.Error:
        pass
    db.close()
    return None


def _connect() -> sqlite3.Connection:
    if preview:
        db = _copy() or sqlite3.connect(":memory:")
        _schema(db)
        return db
    path = config.state_dir() / "index.sqlite"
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
            path.unlink(missing_ok=True)  # 索引坏了就重建
    raise AssertionError


def saved(cfg: Config) -> list[Row] | None:
    """上次检查的结果，不重新扫描；这个根目录还没检查过时为 None。"""
    if (db := _copy()) is None:
        return None
    with closing(db):
        rows = [Row(p, p.parent.parent.name, bool(managed), json.loads(fields), json.loads(issues))
                for f, managed, fields, issues in db.execute("SELECT folder, managed, fields, issues FROM projects ORDER BY folder")
                if cfg.root in (p := Path(f)).parents]
    return rows or None


def scan(cfg: Config, today: date | None = None) -> tuple[list[Row], int]:
    """增量检查：目录指纹、日期或配置变了的项目才重新读。返回 (全部, 重新读的个数)。"""
    today = today or date.today()
    with closing(_connect()) as db, db:
        old = {r[0]: r[1:] for r in db.execute("SELECT folder, mark, managed, fields, issues FROM projects")}
        used = dict(db.execute("SELECT folder, used FROM recent"))
        rows, fresh, root = [], 0, cfg.need_root()
        for folder in model.folders(cfg):
            files, mark = model.files_in(folder, cfg)
            mark = f"{mark} {today} {cfg.digest}"
            key, hit = str(folder), old.pop(str(folder), None)
            if hit and hit[0] == mark:
                managed, fields, issues = bool(hit[1]), json.loads(hit[2]), json.loads(hit[3])
                if any(i["kind"] == "失效链接" for i in issues):
                    hit = None  # 链接可能指向项目外，修好了指纹不变
            if not hit or hit[0] != mark:
                fresh += 1
                managed, fields, issues = _read(folder, cfg, files, today)
                db.execute("INSERT OR REPLACE INTO projects VALUES (?,?,?,?,?)",
                           (key, mark, managed, json.dumps(fields, ensure_ascii=False), json.dumps(issues, ensure_ascii=False)))
            rows.append(Row(folder, folder.parent.parent.name, managed, fields, issues, used.get(key, "")))
        for gone in old:
            if root in Path(gone).parents:
                db.execute("DELETE FROM projects WHERE folder=?", (gone,))
    return rows, fresh


def _read(folder: Path, cfg: Config, files: list[str], today: date) -> tuple[bool, dict, list[dict]]:
    if not (folder / overview.NAME).is_file():
        return False, {}, []
    try:
        ov, seen = overview.load(folder)
        if not ov.managed:
            return False, {}, []
        p = model.Project(folder, folder.parent.parent.name, ov, cfg, files, seen)
        fields = {k: v if isinstance(v, (int, float)) else str(v) for k in KEEP if (v := p.get(k)) is not None}
        return True, fields, [{"kind": i.kind, "text": i.text} for i in p.issues(today)]
    except (ProjectError, OSError, TypeError, KeyError, AttributeError, ValueError) as e:
        return True, {}, [{"kind": "读取错误", "text": str(e)}]


def used(folder: Path) -> None:
    if preview:
        return
    with closing(_connect()) as db, db:
        db.execute("INSERT OR REPLACE INTO recent VALUES (?,?)", (str(folder), datetime.now().isoformat(timespec="microseconds")))


VIEWS = ("全部", "最近使用", "待处理", "进行中", "已归档")


def view(rows: list[Row], name: str = "全部", query: str = "", **want: str) -> list[Row]:
    """want：company city status category。"""
    if name == "最近使用":
        rows = sorted((r for r in rows if r.used), key=lambda r: r.used, reverse=True)
    elif name == "待处理":
        rows = [r for r in rows if r.issues]
    elif name == "进行中":
        rows = [r for r in rows if r.managed and r.status in model.ACTIVE]
    elif name == "已归档":
        rows = [r for r in rows if r.managed and r.status in model.ARCHIVED]
    elif name != "全部":
        raise ProjectError(f"没有视图「{name}」；可选：{'、'.join(VIEWS)}")
    if name != "全部" and want.get("status") != "已暂停":  # 暂停的只在「全部」里，或按状态筛选
        rows = [r for r in rows if r.status != "已暂停"]
    for key, field in (("company", None), ("city", "城市"), ("status", "状态"), ("category", "项目类别")):
        if v := want.get(key):
            rows = [r for r in rows if (r.company if field is None else r.status if key == "status" else r.fields.get(field)) == v]
    for word in query.lower().split():
        rows = [r for r in rows if word in f"{r.name} {r.company} {' '.join(map(str, r.fields.values()))}".lower()]
    return rows
