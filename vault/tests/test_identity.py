"""移走原件之前的身份核对：映像、挂载、原件任何一个不是确认过的那个，都保留原件，也不推出别人的卷。
挂载、推出、再挂载都是真的 hdiutil；废纸篓是替身。"""
import os
import shutil
import subprocess
from dataclasses import replace

import pytest
import seam
from conftest import content, create, in_vault

from vault import VaultError, actions, cli, image, system


def test_eject_rechecks_after_retry_delay(home, monkeypatch):
    """第一次推出未成功，等待期间另一个挂载复用了设备号。"""
    mine = image.Attached("/dev/test", "/dev/tests1", home / "vol", True, 100)
    current = mine
    attempts = []

    def remount(_):
        nonlocal current
        current = replace(mine, process=101)

    with monkeypatch.context() as m:
        m.setattr(image, "attached", lambda _: current)
        m.setattr(image, "_on_device", lambda _: True)
        m.setattr(image.time, "sleep", remount)
        m.setattr(system, "run", lambda *a, **kw: attempts.append(current.process))
        with pytest.raises(VaultError, match="挂载和刚才不一样"):
            image.eject(home / "库.dmg", mine)
    assert attempts == [100]


def attach(path, at):
    with seam.piped(seam.TOKEN) as r:
        subprocess.run(["hdiutil", "attach", str(path), "-nobrowse", "-mountpoint", str(at), "-stdinpass"], stdin=r, check=True, capture_output=True)


def detach(at):
    subprocess.run(["hdiutil", "detach", str(at)], check=True, capture_output=True)


@pytest.fixture
def kept(secret, calls, home):
    """测试结束时原件必须原样都在，废纸篓没有被调用。"""
    before = content(secret)
    yield secret
    assert content(secret) == before and not [c for c in calls() if c[0] == "trash"] and not any((home / "trash").iterdir())


def during_eject(monkeypatch, before=None, after=None):
    real = image.eject

    def eject(path, mine):
        if before:
            before(mine)
        real(path, mine)
        if after:
            after(mine)

    monkeypatch.setattr(image, "eject", eject)


def test_mounted_elsewhere_before_ejecting(vault, kept, home, run, monkeypatch):
    """别的程序推出后又挂到另一个位置：不推出它，原件保留。"""
    other = home / "别人"

    def move(mine):
        detach(mine.mount)
        attach(vault, other)

    during_eject(monkeypatch, before=move)
    out = run("add", kept, "资料", "--trash", "-y", code=2)
    assert "挂载和刚才不一样" in out and os.path.ismount(other)
    detach(other)


def test_remounted_at_the_same_place(vault, kept, home, run, monkeypatch):
    """位置相同、但已经是另一次挂载：同样不推出。"""
    places = []

    def again(mine):
        detach(mine.mount)
        attach(vault, mine.mount)
        places.append(mine.mount)

    during_eject(monkeypatch, before=again)
    assert "挂载和刚才不一样" in run("add", kept, "资料", "--trash", "-y", code=2)
    assert os.path.ismount(places[0])
    detach(places[0])


def test_ejected_by_someone_else(vault, kept, run, monkeypatch):
    during_eject(monkeypatch, before=lambda mine: detach(mine.mount))
    assert "别的程序推出" in run("add", kept, "资料", "--trash", "-y", code=2)


def test_reopened_after_ejecting(vault, kept, home, run, monkeypatch):
    during_eject(monkeypatch, after=lambda _: attach(vault, home / "别人"))
    assert "又被打开" in run("add", kept, "资料", "--trash", "-y", code=2)
    assert os.path.ismount(home / "别人")
    detach(home / "别人")


def test_a_foreign_volume_over_the_mount_point(vault, kept, home, run, monkeypatch):
    """自己的挂载点上盖了别的卷：不推出那个卷。"""
    other = create(home / "外来.dmg")
    seen = []

    def cover(mine):
        subprocess.run(["hdiutil", "attach", str(other), "-nobrowse", "-mountpoint", str(mine.mount)], check=True, capture_output=True)
        seen.append(mine)

    during_eject(monkeypatch, before=cover)
    assert "没有推出" in run("add", kept, "资料", "--trash", "-y", code=2)
    assert image.attached(other.resolve()) is not None
    detach(image.attached(other.resolve()).device)
    detach(seen[0].device)


@pytest.mark.parametrize("when", ["推出前", "推出后", "最后核对时"])
@pytest.mark.parametrize("how", ["换掉", "消失"])
def test_image_file_replaced_or_gone(vault, template, kept, home, run, monkeypatch, when, how):
    def swap(*_, done=[]):  # noqa: B006 只换一次
        if done:
            return
        done.append(1)
        vault.rename(home / "真库.dmg")
        if how == "换掉":
            shutil.copyfile(template, vault)

    if when == "最后核对时":
        real = actions.tree.read
        monkeypatch.setattr(actions.tree, "read", lambda fd, name: (swap() if name == kept.name else None, real(fd, name))[1])
    else:
        during_eject(monkeypatch, **{"before" if when == "推出前" else "after": swap})
    out = run("add", kept, "资料", "--trash", "-y", code=2)
    assert "原件没有移走" in out and "换掉或移走" in out
    assert "资料/a.txt" in in_vault(home / "真库.dmg")


def test_image_replaced_after_the_preview(vault, template, kept, home, run, monkeypatch):
    real = actions.plan_add

    def plan(*a):
        p = real(*a)
        vault.rename(home / "真库.dmg")
        shutil.copyfile(template, vault)
        return p

    monkeypatch.setattr(actions, "plan_add", plan)
    assert "换掉或移走" in run("add", kept, "资料", "--trash", "-y", code=2)
    assert in_vault(vault) == {} and in_vault(home / "真库.dmg") == {}


def test_an_open_image_whose_file_was_replaced(vault, template, opened, kept, home, run):
    """打开着的是旧文件：不往里写，也不当成现在这个去推出。"""
    vault.rename(home / "真库.dmg")
    shutil.copyfile(template, vault)
    assert "换掉" in run("add", kept, "x", "-y", code=2) and not (opened / "x").exists()
    assert "换掉" in run("close", code=2) and os.path.ismount(opened)
    detach(opened)


def test_the_image_stays_locked_until_the_original_is_gone(vault, secret, home, run, monkeypatch):
    """移走原件的那一刻，别的程序打不开映像。"""
    seen = []
    real = system.run

    def watch(args, **kw):
        if args[:1] == system.TRASH:
            seen.append(image.in_use(vault))
        return real(args, **kw)

    monkeypatch.setattr(system, "run", watch)
    run("add", secret, "资料", "--trash", "-y")
    assert seen == [True] and not secret.exists()


CHANGES = {
    "换掉同名文件": lambda d: ((d / "a.txt").unlink(), (d / "a.txt").write_text("没确认过的")),
    "整个换掉": lambda d: (d.rename(d.parent / "旧"), shutil.copytree(d.parent / "旧", d)),
    "多了文件": lambda d: (d / "新.txt").write_text("没确认过的"),
    "少了文件": lambda d: (d / "a.txt").unlink(),
    "加硬链接": lambda d: os.link(d / "a.txt", d.parent / "别处"),
    "改内容但大小时间不变": lambda d: _quiet(d / "a.txt"),
}


def _quiet(f):
    st = f.stat()
    f.write_bytes(os.urandom(st.st_size))
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("when", ["确认时", "复制前"])
def test_original_changed_after_the_preview(vault, secret, run, monkeypatch, calls, change, when):
    if when == "确认时":  # 预览已经显示，用户还在看
        monkeypatch.setattr(cli, "tty", lambda: True)
        monkeypatch.setattr("builtins.input", lambda _: (CHANGES[change](secret), "y")[1])
        args = ("add", secret, "资料", "--trash")
    else:
        real = actions._put
        monkeypatch.setattr(actions, "_put", lambda *a: (CHANGES[change](secret), real(*a))[1])
        args = ("add", secret, "资料", "--trash", "-y")
    assert "和预览时不一样" in run(*args, code=2)
    assert secret.exists() and calls() == [] and in_vault(vault) == {}


def test_changed_at_the_last_moment(vault, secret, run, monkeypatch, calls):
    """最后一次完整核对刚结束，又多了硬链接。"""
    real = actions.tree.read

    def read(fd, name):
        got = real(fd, name)
        if name == secret.name:
            os.link(secret / "a.txt", secret.parent / "别处")
        return got

    monkeypatch.setattr(actions.tree, "read", read)
    assert "原件没有移走" in run("add", secret, "资料", "--trash", "-y", code=2)
    assert secret.exists() and calls() == []


def test_downloading_only_excuses_the_change_time(secret):
    seen = actions.tree.survey(secret)
    now = {k: v for k, (_, v) in seen.items.items()}
    later = now | {"a.txt": (*now["a.txt"][:-1], 1)}
    assert actions.tree.unchanged(seen, now) and not actions.tree.unchanged(seen, later)
    cloud = replace(seen, items=seen.items | {"a.txt": (True, seen.items["a.txt"][1])})
    assert actions.tree.unchanged(cloud, later)
    assert not actions.tree.unchanged(cloud, now | {"a.txt": (now["a.txt"][0], 1, *now["a.txt"][2:])})


def test_a_missing_row_in_the_system_list_is_not_trusted(vault, kept, home, run, monkeypatch):
    """hdiutil info 偶尔漏报：单次漏报不能当成已推出；一直漏报时，卷还挂着就保留原件。"""
    real, n = image._info, []
    monkeypatch.setattr(image, "_info", lambda: (n.append(1), real() if len(n) % 2 == 0 else [])[1])
    assert "vault:资料" in run("add", kept, "资料", "-y") and real() == []
    during_eject(monkeypatch, before=lambda _: monkeypatch.setattr(image, "_info", list))
    assert "卷还挂着" in run("add", kept, "资料2", "--trash", "-y", code=2)
    monkeypatch.setattr(image, "_info", real)
    detach(image.attached(image.locate(vault)).device)


def test_the_moment_between_unmounting_and_detaching(vault, kept, run, monkeypatch):
    """推出后系统短暂还列着同一次挂载、没有卷：等它结束，不当成外来的。"""
    real, rows = image._info, []

    def info():
        got = real()
        if got:
            rows[:] = got
        elif rows and len(rows) < 3:
            rows.append(None)
            return [rows[0] | {"system-entities": []}]
        return got

    monkeypatch.setattr(image, "_info", info)
    assert "vault:资料" in run("add", kept, "资料", "-y") and len(rows) == 3
