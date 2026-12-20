"""清理的依据：预览之后、确认期间、同一批里前一项做完以后，只要依据不成立就不动，最后一份内容一定留在外面。"""
import json
import os
import time
import zipfile

import pytest

from tidy import cli, config, filing, paths, store

OLD = time.time() - 3 * 86400
CLEAN = ("sort", "--quarantine", "-y", "--json")


@pytest.fixture(params=["有内容指纹", "超过 HASH_LIMIT"])
def limit(request, monkeypatch):
    if request.param != "有内容指纹":
        monkeypatch.setattr(paths, "HASH_LIMIT", 0)


@pytest.fixture
def pair(home, put):
    a, b = put(home / "Work/甲｜A/资料/手册.pdf", "v1"), put(home / "Downloads/手册(1).pdf", "v1")
    os.utime(b, (OLD, OLD))
    return a, b


def edit_keeping_stat(p):
    """内容变了，大小和修改时间都一样：只有读内容才看得出。"""
    st = p.stat()
    p.write_text("v2")
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))


CHANGES = {"改成 v2": lambda a, b: a.write_text("v2"), "改了但时间大小不变": lambda a, b: edit_keeping_stat(a), "删掉": lambda a, b: a.unlink(),
           "改名": lambda a, b: a.rename(a.with_name("别的.pdf")), "换成软链接": lambda a, b: (a.unlink(), a.symlink_to(b)),
           "换成硬链接": lambda a, b: (a.unlink(), os.link(b, a)), "上层换成软链接": lambda a, b: (a.parent.rename(a.parents[2] / "搬走"), a.parent.symlink_to(a.parents[2] / "搬走"))}


@pytest.mark.parametrize("change", CHANGES)
def test_sort_plan_after_original_changed(tidy, pair, limit, change):
    a, b = pair
    assert len(json.loads(tidy("sort", "--new", "-n", "--json"))["清理"]) == 1
    CHANGES[change](a, b)
    d = json.loads(tidy(*CLEAN, code=1))
    assert not d["已执行"] and "留下的那份" in d["清理"][0]["失效"] and b.read_text() == "v1"


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("args", [("sort", "--quarantine"), ("dupes", "--quarantine")])
def test_original_changed_while_asking(tidy, pair, limit, monkeypatch, args, change):
    """预览时还相同，确认的时候变了：锁里那次核实要拦住。"""
    a, b = pair
    monkeypatch.setattr(cli, "agree", lambda *_: (CHANGES[change](a, b), True)[1])
    out = tidy(*args, *([b] if args[0] == "dupes" else []), code=1)
    assert "留下的那份" in out and b.read_text() == "v1" and not b.is_symlink()


def test_still_identical_goes_and_comes_back(tidy, pair, limit):
    a, b = pair
    tidy("sort", "-n")
    d = json.loads(tidy(*CLEAN))
    assert d["完成"] == [1] and a.read_text() == "v1" and not b.exists()
    tidy("undo", d["操作"], "-y")
    assert b.read_text() == "v1"


def test_kept_copy_also_selected(tidy, home, put):
    """x.zip 已解压可以清理，x (1).zip 的依据却是 x.zip 还在：不能两份都走。"""
    z = home / "Downloads/x.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("a.txt", "甲")
    put(home / "Downloads/x/a.txt", "甲")
    twin = home / "Downloads/x (1).zip"
    twin.write_bytes(z.read_bytes())
    for p in (z, twin):
        os.utime(p, (OLD, OLD))
    d = json.loads(tidy(*CLEAN, code=1))
    assert len(d["清理"]) == 2 and not z.exists() and twin.exists()
    assert "也在这次移走的里面" in next(r["失效"] for r in d["清理"] if r["文件"] == str(twin))


def test_lock_check_refuses_kept_copy_in_the_same_batch(home, pair):
    a, b = pair
    assert "也在这次移走的里面" in filing.unfounded(b, {"twin": str(a)}, [b, a])
    assert "也在这次移走的里面" in filing.unfounded(b, {"twin": str(a)}, [a.parent])
    assert filing.unfounded(b, {"twin": str(a)}, [b]) == ""


def test_original_changed_by_an_earlier_item_of_the_batch(tidy, home, put, monkeypatch):
    """两份多余的都靠同一份原件；做完第一项后原件变了，第二项不能再做。"""
    a = put(home / "Work/甲｜A/资料/手册.pdf", "v1")
    extra = [put(home / f"Downloads/手册({n}).pdf", "v1") for n in (1, 2)]
    tidy("sort", "-n")
    real, done = paths.move, []

    def move(*args):
        real(*args)
        done.append(args) or a.write_text("v2")

    monkeypatch.setattr(paths, "move", move)
    d = json.loads(tidy(*CLEAN, code=1))
    assert len(done) == 1 and len(d["没做"]) == 1 and sum(p.exists() for p in extra) == 1


def test_screenshot_and_its_copy_in_one_go(tidy, home, put):
    """留下的那份这次也要归位：先清理再归位，两件都做成。"""
    put(home / "Downloads/截屏2026-11-05 1.png", "图"), put(home / "Downloads/截屏2026-11-05 1 (1).png", "图")
    d = json.loads(tidy(*CLEAN))
    assert d["完成"] == [1, 2] and (home / "Pictures/Screenshots/2026-11/截屏2026-11-05 1.png").exists() and not os.listdir(home / "Downloads")


@pytest.fixture
def unpacked(home, put):
    z = home / "Downloads/包.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("a.txt", "甲")
    os.utime(z, (OLD, OLD))
    return z, put(home / "Downloads/包/a.txt", "甲")


@pytest.mark.parametrize("asking", [False, True])
@pytest.mark.parametrize("change", [lambda f: f.write_text("乙"), lambda f: f.unlink(), lambda f: f.parent.rename(f.parents[1] / "别处")])
def test_unpacked_folder_changed(tidy, unpacked, monkeypatch, asking, change):
    z, f = unpacked
    tidy("sort", "-n")
    if asking:
        monkeypatch.setattr(cli, "agree", lambda *_: (change(f), True)[1])
    else:
        change(f)
    assert "依据不再成立" in tidy("sort", "--quarantine", "-y", code=1) and z.exists()


@pytest.mark.parametrize("asking", [False, True])
def test_folder_touched_again_is_no_longer_stale(tidy, home, monkeypatch, asking):
    """空文件夹刚被用过（时间新了，里面还是空的）：过期这一条不成立。"""
    d = home / "Downloads/空"
    d.mkdir()
    os.utime(d, (OLD, OLD))
    tidy("sort", "-n")
    if asking:
        monkeypatch.setattr(cli, "agree", lambda *_: (os.utime(d), True)[1])
    else:
        os.utime(d)
    assert "依据不再成立" in tidy("sort", "--quarantine", "-y", code=1) and d.exists()


def test_plan_saved_without_basis_is_refused(tidy, pair):
    _, b = pair
    tidy("sort", "-n")
    with store.write() as con:
        was = json.loads(con.execute("SELECT fp FROM plan").fetchone()[0])
        del was["basis"]
        con.execute("UPDATE plan SET fp = ?", (json.dumps(was),))
    assert "--new" in tidy("sort", "--quarantine", "-y", code=1) and b.exists()


def test_two_installers_are_judged_on_their_own(tidy, home, put):
    put(home / "Downloads/App.dmg", "d"), put(home / "Downloads/App (1).dmg", "d")
    assert json.loads(tidy(*CLEAN))["完成"] == [1, 2]


def test_every_clean_row_has_a_basis(home, pair):
    cfg = config.load()
    assert all(i.basis for i in filing.analyze(cfg, list(cfg.scopes.values()), None).clean)
