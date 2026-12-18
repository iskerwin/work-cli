"""备份恢复：只有主库确实损坏才整个替换；备份失败、占用、预览后有新流水时，主库一个字节都不动。"""
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from stock import db as D
from stock import master
from stock.base import Conflict, StockError


@pytest.fixture
def lib(go, home, tmp_path):
    """有一张单据的备份，之后主库又多一张。"""
    go(master.add, "company", {"名称": "甲"})
    copy = D.backup(tmp_path / "b.db")
    go(master.add, "company", {"名称": "乙"})
    return copy


def names():
    db = D.read()
    try:
        return [x["name"] for x in db.all("SELECT name FROM company ORDER BY id")]
    finally:
        db.con.close()


def unchanged(home, before):
    assert D.db_path().read_bytes() == before
    assert not list(home.glob(".restore-*")) and not list(home.rglob("broken-*"))
    assert names() == ["甲", "乙"]


def test_round_trip_keeps_previous_library(lib, home):
    seen = D.restore(lib, False)
    out = D.restore(lib, True, seen["现在的库"], seen["备份指纹"])
    assert names() == ["甲"]
    with sqlite3.connect(out["恢复前备份"]) as con:
        assert con.execute("SELECT count(*) FROM company").fetchone()[0] == 2
    assert D.live_state()[1] > int(seen["现在的库"].split(":")[1])


def test_failed_safety_backup_leaves_library_alone(lib, home, monkeypatch):
    before = D.db_path().read_bytes()
    for error in (StockError("磁盘满"), Conflict("占用"), sqlite3.OperationalError("disk I/O error"), OSError("没有权限")):
        def fail(*_, error=error):
            raise error
        monkeypatch.setattr(D, "backup", fail)
        with pytest.raises(StockError):
            D.restore(lib, True)
        unchanged(home, before)


def test_failed_swap_leaves_library_alone(lib, home, monkeypatch):
    before, real, calls = D.db_path().read_bytes(), D.copy_db, []

    def second_fails(src, dst):
        calls.append(1)
        if len(calls) == 2:
            raise sqlite3.OperationalError("disk I/O error")
        real(src, dst)
    monkeypatch.setattr(D, "copy_db", second_fails)
    with pytest.raises(StockError, match="没有变"):
        D.restore(lib, True)
    assert len(calls) == 2
    unchanged(home, before)


def test_busy_library_is_not_treated_as_broken(lib, home, monkeypatch):
    monkeypatch.setenv("STOCK_LOCK_WAIT", "0.5")
    before = D.db_path().read_bytes()
    other = sqlite3.connect(D.db_path(), isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(Conflict):
            D.restore(lib, True)
    finally:
        other.execute("ROLLBACK")
        other.close()
    unchanged(home, before)


def test_reader_during_swap_times_out_without_change(lib, home, monkeypatch):
    """读的一方占着共享锁：能备份，但换不进去；到时间要退出，不能一直等。"""
    monkeypatch.setenv("STOCK_LOCK_WAIT", "0.5")
    before = D.db_path().read_bytes()
    reader = sqlite3.connect(D.db_path(), isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM doc").fetchone()
    try:
        with pytest.raises(Conflict):
            D.restore(lib, True)
    finally:
        reader.close()
    unchanged(home, before)


def test_new_entry_after_preview_stops_restore(lib, home, go):
    seen = D.restore(lib, False)
    go(master.add, "company", {"名称": "丙"})
    with pytest.raises(Conflict, match="新的改动"):
        D.restore(lib, True, seen["现在的库"], seen["备份指纹"])
    assert names() == ["甲", "乙", "丙"]


def test_changed_backup_after_preview_stops_restore(lib, home, tmp_path):
    seen, before = D.restore(lib, False), D.db_path().read_bytes()
    lib.unlink()
    D.backup(lib)
    with pytest.raises(Conflict, match="备份文件变过"):
        D.restore(lib, True, seen["现在的库"], seen["备份指纹"])
    unchanged(home, before)


def test_stale_write_preview_conflicts_after_restore(lib, go):
    rev = D.execute(lambda db: master.add(db, "company", {"名称": "丁"}), False).data["库版本"]
    D.restore(lib, True)
    with pytest.raises(Conflict, match="预览之后"):
        D.execute(lambda db: master.add(db, "company", {"名称": "丁"}), True, rev)


HOLD = "import sys,time\nfrom stock import db\nwith db.exclusive():\n print('held',flush=True)\n sys.stdin.readline()\n"


def test_lock_is_shared_across_processes(lib, home, monkeypatch):
    monkeypatch.setenv("STOCK_LOCK_WAIT", "0.3")
    before = D.db_path().read_bytes()
    p = subprocess.Popen([sys.executable, "-c", HOLD], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=os.environ.copy())
    try:
        assert p.stdout.readline().strip() == "held"
        with pytest.raises(Conflict, match="写入或恢复"):
            D.restore(lib, True)
        with pytest.raises(Conflict, match="写入或恢复"):
            D.execute(lambda db: master.add(db, "company", {"名称": "丙"}), True)
    finally:
        p.communicate("\n")
    unchanged(home, before)
    D.execute(lambda db: master.add(db, "company", {"名称": "丙"}), True)


def test_write_waits_for_restore_then_conflicts(lib, monkeypatch):
    """恢复做到一半时另一个写入只能等；等到以后按版本发现预览已过期，不会夹进去也不会丢。"""
    rev = D.execute(lambda db: master.add(db, "company", {"名称": "丙"}), False).data["库版本"]
    real, got, threads = D.backup, [], []

    def write():
        try:
            D.execute(lambda db: master.add(db, "company", {"名称": "丙"}), True, rev)
            got.append("写入了")
        except Conflict as e:
            got.append(str(e))

    def slow(target):
        threads.append(threading.Thread(target=write))
        threads[0].start()
        threads[0].join(0.3)
        assert threads[0].is_alive() and not got
        return real(target)
    monkeypatch.setattr(D, "backup", slow)
    D.restore(lib, True)
    threads[0].join(10)
    assert len(got) == 1 and "预览之后" in got[0]
    assert names() == ["甲"]


def test_broken_library_is_kept_and_replaced(lib, home):
    junk = b"not a database" * 500
    D.db_path().write_bytes(junk)
    out = D.restore(lib, True)
    assert out["主库损坏"] and Path(out["损坏的库"]).read_bytes() == junk
    assert names() == ["甲"]


def test_broken_library_stays_when_replace_fails(lib, home, monkeypatch):
    junk = b"not a database" * 500
    D.db_path().write_bytes(junk)

    def fail(*_):
        raise OSError("没有权限")
    monkeypatch.setattr(D.os, "replace", fail)
    with pytest.raises(StockError, match="没有变"):
        D.restore(lib, True)
    assert D.db_path().read_bytes() == junk


def test_bad_backup_and_foreign_database_are_refused(lib, home, tmp_path):
    before = D.db_path().read_bytes()
    bad, other = tmp_path / "bad.db", tmp_path / "other.db"
    bad.write_bytes(b"x" * 5000)
    with sqlite3.connect(other) as con:
        con.execute("CREATE TABLE t(a)")
    for f in (bad, other):
        with pytest.raises(StockError):
            D.restore(f, True)
        unchanged(home, before)


def test_library_never_lives_in_icloud(monkeypatch, tmp_path):
    monkeypatch.setenv("STOCK_HOME", str(tmp_path / "Library/Mobile Documents/x"))
    with pytest.raises(StockError, match="iCloud"):
        D.execute(lambda db: None, True)
    assert not (tmp_path / "Library").exists()


def test_preview_of_empty_library_leaves_no_files(home):
    D.execute(lambda db: master.add(db, "company", {"名称": "甲"}), False)
    assert not home.exists()
