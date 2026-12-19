"""执行和撤销：不覆盖、认得出变化、中断能接上、撤销不盖掉后来的修改。"""
import json
import os
import subprocess
import sys
import unicodedata

import pytest

from tidy import TidyError, journal, paths


@pytest.fixture
def d(home):
    return home / "Work/甲｜A/资料"


def test_failed_group_rolls_back_and_others_go_on(d, put):
    a, b, c = put(d / "a"), put(d / "b"), put(d / "c")
    group = journal.Item([*journal.moving(a, d / "x/a").steps, *journal.moving(b, d / "c").steps])
    op, ok, bad = journal.apply("t", journal.with_folders([group, journal.moving(c, d / "y/c")]), [])
    assert a.exists() and b.exists() and not (d / "x").exists() and (d / "y/c").exists() and len(ok) == len(bad) == 1
    assert journal.find(op)["status"] == "部分完成"
    assert journal.undo(op) == (1, []) and c.exists() and not (d / "y").exists()


def test_changed_source_and_new_target_stop(d, put):
    a, b = put(d / "a"), put(d / "b")
    items = [journal.moving(a, d / "a2"), journal.moving(b, d / "b2")]
    a.write_text("改了")
    put(d / "b2", "后来的")
    _, ok, bad = journal.apply("t", items, [])
    assert not ok and len(bad) == 2 and a.read_text() == "改了" and (d / "b2").read_text() == "后来的" and b.exists()


def test_case_and_unicode_only_renames(d, put):
    a, b = put(d / "A.PDF"), put(d / unicodedata.normalize("NFD", "é.txt"))
    _, ok, bad = journal.apply("t", [journal.moving(a, d / "A.pdf"), journal.moving(b, d / "é.txt")], [])
    assert len(ok) == 2 and not bad and {"A.pdf", "é.txt"} <= set(os.listdir(d))


def test_symlinked_parent_never_followed(d, put, home):
    a = put(d / "a")
    (d / "link").symlink_to(home / "Desktop")
    _, ok, bad = journal.apply("t", [journal.moving(a, d / "link/a")], [])
    assert not ok and "软链接" in bad[0][1] and os.listdir(home / "Desktop") == []


def test_undo_keeps_later_edits_and_occupied_places(d, put):
    files = [put(d / n, n) for n in "abc"]
    op, *_ = journal.apply("t", [journal.moving(f, d / f"{f.name}2") for f in files], [])
    (d / "a2").write_text("后来改的")
    put(d / "b", "新的")
    count, why = journal.undo(op)
    assert count == 1 and len(why) == 2 and (d / "a2").read_text() == "后来改的" and (d / "b").read_text() == "新的" and (d / "c").exists()
    (d / "b").rename(d / "别处")
    assert journal.undo(op)[0] == 1 and (d / "b").read_text() == "b"


def test_undo_order_across_operations(d, put):
    put(d / "a")
    one, *_ = journal.apply("t", [journal.moving(d / "a", d / "b")], [])
    two, *_ = journal.apply("t", [journal.moving(d / "b", d / "c")], [])
    assert two in journal.undo(one)[1][0]
    assert journal.undo(two) == (1, []) and journal.undo(one) == (1, []) and (d / "a").exists()
    with pytest.raises(TidyError):
        journal.undo(one)


def test_folder_renamed_after_its_files(d, put):
    put(d / "x y/a b.txt")
    items = [journal.moving(d / "x y/a b.txt", d / "x y/a_b.txt"), journal.moving(d / "x y", d / "x_y")]
    op, ok, bad = journal.apply("t", items, [])
    assert len(ok) == 2 and (d / "x_y/a_b.txt").exists()
    assert journal.undo(op) == (2, []) and (d / "x y/a b.txt").exists()


def test_created_folder_with_new_content_stays(d, put):
    op, *_ = journal.apply("t", journal.with_folders([journal.moving(put(d / "a"), d / "新/a")]), [])
    put(d / "新/别的")
    assert journal.undo(op) == (1, []) and (d / "新/别的").exists()


@pytest.mark.parametrize("when", ["移动前", "移动后"])
def test_killed_half_way_can_be_undone(d, put, when):
    put(d / "a"), put(d / "b")
    code = f"""
import os, signal
from pathlib import Path
from tidy import journal, paths
d = Path({str(d)!r}); real = paths.move; n = []
def move(*a):
    n.append(1)
    if len(n) == 2 and {when!r} == '移动前': os.kill(os.getpid(), signal.SIGKILL)
    real(*a)
    if len(n) == 2: os.kill(os.getpid(), signal.SIGKILL)
paths.move = move
journal.apply('t', [journal.moving(d/'a', d/'a2'), journal.moving(d/'b', d/'b2')], [])
"""
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == -9
    op = journal.operations()[0]["id"]
    moved = 1 if when == "移动前" else 2
    assert journal.undo(op) == (moved, []) and (d / "a").exists() and (d / "b").exists()


def test_second_writer_waits_out(d, put):
    with journal.lock(), pytest.raises(TidyError, match="另一个 tidy"):
        with journal.lock():
            pass


def test_other_volume_refused(d, put, monkeypatch):
    a = put(d / "a")
    ino, real = a.lstat().st_ino, os.fstat
    with monkeypatch.context() as m:
        m.setattr(paths.os, "fstat", lambda fd: type("S", (), {"st_dev": real(fd).st_dev + 1})())
        with pytest.raises(TidyError, match="不同的卷"):
            paths.move(a, d / "b", ino)
    assert a.exists()


def test_records_are_private_and_complete(d, put, home):
    op, *_ = journal.apply("t", [journal.moving(put(d / "a"), d / "b")], [])
    folder = home / ".local/state/tidy-cli/history" / op
    assert folder.stat().st_mode & 0o77 == 0 and json.loads((folder / "op.json").read_text())["steps"][0]["state"] == "完成"
