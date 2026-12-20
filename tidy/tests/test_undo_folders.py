"""撤销目录移动：后来放进去、改过的东西不能跟着搬走；同一次里子文件和上级目录都改名的，分开也能退、能再试。"""
import json
import os
import signal
import subprocess
import sys

import pytest

from tidy import journal, paths


@pytest.fixture
def d(home):
    return home / "Work/甲｜A/资料"


def move(*pairs):
    """一步一项。要动的文件在前一步改名的目录里时，指纹取自它原来的位置。"""
    first = pairs[0]
    real = [a if a.exists() else first[0] / a.relative_to(first[1]) for a, _ in pairs]
    op, ok, bad = journal.apply("t", [journal.moving(a, b, was=paths.fingerprint(p)) for (a, b), p in zip(pairs, real)], [])
    assert len(ok) == len(pairs), bad
    return op


def inside(p):
    return {str(x.relative_to(p)): x.read_text() if x.is_file() else None for x in p.rglob("*")}


@pytest.mark.parametrize("change, word", [
    (lambda b, put: put(b / "新.txt"), "多了 新.txt"), (lambda b, put: put(b / "深/新.txt"), "多了 深/新.txt"), (lambda b, put: (b / "空目录").mkdir(), "多了 空目录"),
    (lambda b, put: put(b / "x.txt", "改了"), "改过 x.txt"), (lambda b, put: (b / "x.txt").rename(b / "y.txt"), "多了 y.txt"),
    (lambda b, put: (b / "x.txt").unlink(), "少了 x.txt"), (lambda b, put: (b / "x.txt").replace(b / "深/x.txt"), "多了 深/x.txt"),
    (lambda b, put: ((b / "x.txt").unlink(), put(b / "x.txt")), "改过 x.txt")])
def test_later_changes_hold_the_folder(d, put, change, word):
    put(d / "a/x.txt"), put(d / "a/深/z.txt")
    op = move((d / "a", d / "b"))
    change(d / "b", put)
    now = inside(d)
    assert word in next(iter(journal.conflicts(journal.find(op)).values()))
    count, why = journal.undo(op)
    assert count == 0 and word in why[0] and inside(d) == now and not (d / "a").exists()
    assert journal.find(op)["status"] == "部分撤销"


def test_opening_in_finder_is_no_change(d, put):
    put(d / "a/x.txt")
    op = move((d / "a", d / "b"))
    put(d / "b/.DS_Store")
    assert journal.undo(op) == (1, [])


def test_preview_warns_and_retry_works_after_clearing(d, put, tidy):
    put(d / "a/x.txt")
    op = move((d / "a", d / "b"))
    new = put(d / "b/新.txt")
    got = json.loads(tidy("undo", op, "-y", "--json", code=1))
    assert "多了 新.txt" in got["不能退回"][0] and new.exists() and "多了 新.txt" in tidy("history", op)
    new.rename(d / "新.txt")
    tidy("undo", op, "-y")
    assert inside(d) == {"a": None, "a/x.txt": "内容", "新.txt": "内容"}


def test_child_and_parent_renamed_together(d, put):
    put(d / "x y/c d/a b.txt")
    before = inside(d)
    op = move((d / "x y/c d/a b.txt", d / "x y/c d/a_b.txt"), (d / "x y/c d", d / "x y/c_d"), (d / "x y", d / "x_y"))
    assert not journal.conflicts(journal.find(op)) and journal.undo(op) == (3, []) and inside(d) == before


@pytest.mark.parametrize("order", ["先子后父", "先父后子"])
def test_parent_stays_child_returns_then_retry(d, put, order):
    """上级目录里多了东西退不回去：子文件在改名后的目录里退回；清掉以后再撤销，目录也退回。"""
    put(d / "x y/a b.txt")
    before = inside(d)
    op = move(*([(d / "x y/a b.txt", d / "x y/a_b.txt"), (d / "x y", d / "x_y")] if order == "先子后父" else [(d / "x y", d / "x_y"), (d / "x_y/a b.txt", d / "x_y/a_b.txt")]))
    new = put(d / "x_y/新.txt")
    o = journal.find(op)
    assert journal.returns(o, journal.conflicts(o)) == [(str(d / "x_y/a_b.txt"), str(d / "x_y/a b.txt"))]
    assert journal.undo(op)[0] == 1 and inside(d) == {"x_y": None, "x_y/a b.txt": "内容", "x_y/新.txt": "内容"}
    assert "多了 新.txt" in journal.undo(op)[1][0]
    new.unlink()
    assert journal.undo(op) == (1, []) and inside(d) == before and journal.find(op)["status"] == "已撤销"


def test_retry_still_sees_new_changes(d, put):
    put(d / "x y/a b.txt")
    op = move((d / "x y/a b.txt", d / "x y/a_b.txt"), (d / "x y", d / "x_y"))
    new = put(d / "x_y/新.txt")
    journal.undo(op)
    new.unlink(), put(d / "x_y/a b.txt", "退回以后改的")
    assert journal.undo(op)[0] == 0 and (d / "x_y/a b.txt").read_text() == "退回以后改的"


def test_steps_of_one_item_go_back_together_or_not_at_all(d, put):
    put(d / "x y/a b.txt"), put(d / "别的")
    group = journal.Item([*journal.moving(d / "x y/a b.txt", d / "x y/a_b.txt").steps, *journal.moving(d / "x y", d / "x_y").steps])
    op, ok, bad = journal.apply("t", [group, journal.moving(d / "别的", d / "别的2")], [])
    assert len(ok) == 2, bad
    new = put(d / "x_y/新.txt")
    count, why = journal.undo(op)
    assert count == 1 and len(why) == 2 and (d / "x_y/a_b.txt").exists() and (d / "别的").exists()
    new.unlink()
    assert journal.undo(op) == (2, []) and (d / "x y/a b.txt").exists()


def test_item_is_put_back_when_undo_stops_half_way(d, put, monkeypatch):
    put(d / "x y/a b.txt")
    group = journal.Item([*journal.moving(d / "x y/a b.txt", d / "x y/a_b.txt").steps, *journal.moving(d / "x y", d / "x_y").steps])
    op, *_ = journal.apply("t", [group], [])
    real, n = paths.move, []

    def move_(*a):
        n.append(1)
        if len(n) == 2:
            raise OSError("坏了")
        real(*a)

    monkeypatch.setattr(paths, "move", move_)
    count, why = journal.undo(op)
    assert count == 0 and "坏了" in why[0] and inside(d) == {"x_y": None, "x_y/a_b.txt": "内容"}
    assert journal.undo(op) == (2, []) and inside(d) == {"x y": None, "x y/a b.txt": "内容"}


def test_moved_into_and_out_of_a_moved_folder(d, put):
    put(d / "a/x.txt"), put(d / "外.txt"), put(d / "盒/y.txt")
    before = inside(d)
    items = [journal.moving(d / "a", d / "b")]
    items += [journal.Item([journal.Step("move", str(b), str(a), paths.fingerprint(p))]) for a, b, p in (
        (d / "b/x.txt", d / "x.txt", d / "a/x.txt"), (d / "外.txt", d / "b/新建/外.txt", d / "外.txt"), (d / "盒", d / "b/盒", d / "盒"))]
    items[2].steps.insert(0, journal.Step("mkdir", str(d / "b/新建")))
    op, ok, bad = journal.apply("t", items, [])
    assert len(ok) == 4, bad
    assert inside(d / "b") == {"新建": None, "新建/外.txt": "内容", "盒": None, "盒/y.txt": "内容"}
    assert journal.undo(op) == (4, []) and inside(d) == before


def test_newer_operation_inside_is_named(d, put):
    put(d / "a/x y.txt")
    one = move((d / "a", d / "b"))
    two = move((d / "b/x y.txt", d / "b/x_y.txt"))
    assert f"操作 {two} 动过" in journal.undo(one)[1][0]
    assert journal.undo(two) == (1, []) and journal.undo(one) == (1, []) and (d / "a/x y.txt").exists()


def test_change_between_preview_and_undo(d, put, monkeypatch):
    """核对完冲突、真正移动之前又多了文件。"""
    put(d / "a/x.txt")
    op, real = move((d / "a", d / "b")), journal.conflicts
    monkeypatch.setattr(journal, "conflicts", lambda o: (real(o), put(d / "b/新.txt"))[0])
    count, why = journal.undo(op)
    assert count == 0 and "多了 新.txt" in why[0] and (d / "b/新.txt").exists()


KILL = """
import os, signal
from pathlib import Path
from tidy import journal, paths
d = Path({d!r}); real = paths.move; n = []
def move(*a):
    n.append(1)
    if len(n) == {at} and {before}: os.kill(os.getpid(), signal.SIGKILL)
    real(*a)
    if len(n) == {at}: os.kill(os.getpid(), signal.SIGKILL)
paths.move = move
{do}
"""


@pytest.mark.parametrize("torn", [False, True])
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.parametrize("phase", ["执行", "撤销"])
def test_killed_then_undone(d, put, home, phase, at, before, torn):
    """执行或撤销中途被杀，再撤销：都退得回去，中间多出来的文件也认得出。"""
    put(d / "x y/a b.txt")
    was = inside(d)
    pairs = ((d / "x y/a b.txt", d / "x y/a_b.txt"), (d / "x y", d / "x_y"))
    do = f"journal.apply('t', [journal.moving(Path(a), Path(b)) for a, b in {[(str(a), str(b)) for a, b in pairs]!r}], [])"
    if phase == "撤销":
        do = f"journal.undo({move(*pairs)!r})"
    code = KILL.format(d=str(d), at=at, before=before, do=do)
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == -signal.SIGKILL
    op = journal.operations()[0]["id"]
    if torn:
        with (home / ".local/state/tidy-cli/history" / op / "steps.log").open("a") as f:
            f.write('["开')
    if not journal.undoable(journal.find(op)):
        assert inside(d) == was
        return
    if (d / "x_y").exists():
        new = put(d / "x_y/新.txt")
        assert "多了 新.txt" in "".join(journal.undo(op)[1]) and new.exists()
        new.unlink()
    if journal.undoable(journal.find(op)):
        assert not journal.undo(op)[1]
    assert inside(d) == was


def test_folder_rename_through_the_cli(tidy, home, put, d):
    put(d / "客户 资料/说明 书.docx")
    op = json.loads(tidy("rename", "-y", "--json"))["操作"]
    new = put(d / "客户_资料/后来写的.docx", "新写的")
    out = tidy("undo", op, "-y", code=1)
    assert "多了 后来写的.docx" in out and new.read_text() == "新写的" and (d / "客户_资料/说明 书.docx").exists()
    tidy("rename", "-n")
    assert json.loads(tidy("ask", "--json")) == []  # 在改名后的目录里退回的，也不算手动改的
    os.rename(new, d / "后来写的.docx")
    tidy("undo", op, "-y")
    assert (d / "客户 资料/说明 书.docx").exists()
