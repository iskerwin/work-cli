"""只读旧记录。导入不会替用户回答问题，也不会改动资料。"""
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from . import TidyError, config, filing, journal, paths, store


def root():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "tidy"


def lines(file):
    if file.is_file():
        for line in file.read_text(encoding="utf-8").splitlines():
            if line:
                yield line.split("\t")


def migrate(apply=False):
    old = root()
    db = old / "state.db"
    if store.get("legacy-import"):
        return {"已导入": True}
    pending = []
    if db.is_file():
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            pending = con.execute("SELECT kind,title,data FROM queue WHERE status='open' ORDER BY id").fetchall()
    decisions = []
    for day, src, dst, *rest in lines(old / "decisions.tsv"):
        if Path(dst).is_absolute() and ".Trash" not in Path(dst).parts:
            decisions.append((day, Path(src).name, str(Path(dst).parent), rest[0] if rest else "plan"))
    counts = {"旧待办": len(pending), "归位决定": len(decisions), "失效": 0}
    if not apply or not (pending or decisions):
        return counts
    with journal.lock(), store.write() as con:
        if store.get("legacy-import"):
            return {"已导入": True}
        for kind, title, raw in pending:
            d = json.loads(raw)
            if kind == "place":
                p = Path(d["src"])
                if not p.is_absolute() or not p.exists() or p.is_symlink():
                    counts["失效"] += 1
                    continue
                dst = Path(d["dst"]) if d.get("dst") else None
                filing.queue(con, p, d.get("question") or title, dst / p.name if dst and dst.is_dir() else dst)
            elif kind in ("rule", "rule-split"):
                word, folder = d["contains"], d["folder"]
                store.ask(con, "rule", f"rule:{word}:{folder}", title, d | {"word": word, "dst": folder})
            else:
                raise TidyError(f"不能导入旧问题 {kind}，未保存本次导入")
        con.executemany("INSERT INTO decision(at,name,dst,source) VALUES(?,?,?,?)", decisions)
        store.put(con, "legacy-import", store.now())
    return counts


def history(key=None):
    result = []
    for when, region, name in lines(root() / "runs.tsv"):
        code = hashlib.sha1(name.encode()).hexdigest()[:6]
        if key and key != code:
            continue
        log = Path(name)
        status = "可预览"
        if store.get("legacy-undo:" + code) or log.with_suffix(".undone").exists():
            status = "已撤销"
        elif not log.is_file() or not log.stat().st_size:
            status = "缺少日志"
        elif log.with_suffix(".doing").exists():
            status = "操作中断，需手动核实"
        result.append({"编号": code, "时间": when, "类别": region, "状态": status, "日志": name})
    if key and len(result) != 1:
        raise TidyError("旧操作编号不存在或不唯一，运行 tidy history --legacy 查看")
    return result[::-1]


def plan(key):
    record = history(key)[0]
    if record["状态"] != "可预览":
        raise TidyError(record["状态"] + "，无法撤销")
    items = []
    for kind, src, dst in reversed(list(lines(Path(record["日志"])))):
        p = Path(dst)
        if not p.is_absolute() or not p.exists() or p.is_symlink():
            raise TidyError("旧文件已不在或路径不安全，未执行")
        if kind in ("move", "rename"):
            target = Path(src)
        elif kind == "create":
            st = p.stat()
            if not p.is_file() or src != f"{st.st_size}:{st.st_mtime_ns}":
                raise TidyError("生成后改过，保留原件")
            target = config.state_dir() / "legacy-undo" / key / str(len(items)) / p.name
        elif kind == "mkdir":
            continue  # 不删除旧目录
        else:
            raise TidyError(f"旧记录含无法安全退回的步骤 {kind}，请手动核实")
        if not target.is_absolute() or paths.lexists(target):
            raise TidyError("原位置被占用或路径无效，未执行")
        items.append(journal.moving(p, target))
    if not items:
        raise TidyError("没有可安全退回的文件")
    return items


def undo(key, items):
    op, ok, bad = journal.apply("退回旧操作 " + key, journal.with_folders(items), [])
    if not bad:
        with store.write() as con:
            store.put(con, "legacy-undo:" + key, op)
    return {"新编号": op, "已退回": len(ok), "失败": [why for _, why in bad]}
