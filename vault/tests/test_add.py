"""放进映像：真的加密 DMG；废纸篓和 iCloud 用替身。"""
import os
import socket
import subprocess

import pytest
from conftest import content, create, in_vault

from vault import actions, image, system, tree


def test_copies_everything_and_keeps_the_original(vault, secret, run):
    before = content(secret)
    out = run("add", secret, "甲/资料", "-y")
    assert "vault:甲/资料" in out and "2 个" not in out and "3 个文件、3 个文件夹" in out and "仍是明文" in out
    assert content(secret) == before
    got = in_vault(vault)
    assert {k.removeprefix("甲/资料/"): v for k, v in got.items() if k.startswith("甲/资料/")} == before
    assert set(got) == {"甲", "甲/资料", *(f"甲/资料/{k}" for k in before)}


def test_trash_only_after_everything_passed(vault, secret, run, home, calls):
    before = content(secret)
    assert "Time Machine" in run("add", secret, "资料", "--trash", "-y")
    assert calls() == [["trash", [str(secret)]]] and not secret.exists() and content(home / "trash/资料") == before
    assert {k.removeprefix("资料/") for k in in_vault(vault)} == {"资料", *before}


def test_yes_does_not_imply_trash(vault, secret, run, calls):
    run("add", secret, "-y")
    assert secret.exists() and calls() == []


def test_default_place(home):
    h = home / "home"
    assert str(actions.default_place(h / actions.CLOUD / "Work/归档/密码.xlsx")) == "归档/密码.xlsx"
    assert str(actions.default_place(h / "Documents/恢复码")) == "恢复码"
    assert str(actions.default_place(h / ".ssh/id_x")) == ".ssh/id_x"
    assert str(actions.default_place(home / "x.txt")) == "x.txt"


def test_same_name_is_never_overwritten(vault, secret, run):
    run("add", secret / "a.txt", "x", "-y")
    first = in_vault(vault)
    (secret / "a.txt").write_text("新的")
    assert "没有覆盖" in run("add", secret / "a.txt", "x", "--trash", "-y", code=2)
    assert "没有覆盖" in run("add", secret, "x", "-y", code=2)
    assert "不是文件夹" in run("add", secret, "x/下面", "-y", code=2)
    assert in_vault(vault) == first and (secret / "a.txt").exists()


@pytest.mark.parametrize("extra", [["-n"], ["-n", "-y"], ["-n", "--trash"], []])
def test_preview_touches_nothing(vault, secret, run, calls, home, monkeypatch, extra):
    def never(*_, **__):
        raise AssertionError("预览不能挂载")

    monkeypatch.setattr(image, "attach", never)
    before, stamp = content(home), vault.stat().st_mtime_ns
    run("add", secret, *extra, code=0 if extra else 3)
    assert content(home) == before and vault.stat().st_mtime_ns == stamp and calls() == []


def test_refuses_links_special_files_and_nesting(vault, secret, run, home, calls):
    def refused(src, why, *more):
        assert why in run("add", src, "x", "-y", *more, code=2)

    (secret / "链接").symlink_to(secret / "a.txt")
    refused(secret, "软链接")
    refused(secret / "链接", "软链接")
    (secret / "链接").unlink()
    (home / "别名").symlink_to(secret)
    refused(home / "别名/a.txt", "经过软链接")
    os.mkfifo(secret / "管道")
    refused(secret, "管道")
    (secret / "管道").unlink()
    here = os.getcwd()
    os.chdir(secret)  # 套接字的路径不能太长
    s = socket.socket(socket.AF_UNIX)
    s.bind("s")
    os.chdir(here)
    refused(secret, "套接字")
    s.close()
    (secret / "s").unlink()
    refused(vault, "映像自己")
    refused(home, "映像自己")
    os.link(vault, secret / "硬链接.dmg")
    refused(secret, "映像自己")
    (secret / "硬链接.dmg").unlink()
    os.link(secret / "a.txt", home / "别处")
    refused(secret, "硬链接", "--trash")
    refused(home / "没有", "原件不在")
    assert in_vault(vault) == {} and calls() == []


def test_refuses_another_volume_inside_the_source(vault, secret, run, home):
    other = create(home / "别的.dmg")
    subprocess.run(["hdiutil", "attach", str(other), "-nobrowse", "-mountpoint", str(secret / "挂")], check=True, capture_output=True)
    try:
        assert "另一个卷" in run("add", secret, "x", "-y", code=2)
    finally:
        subprocess.run(["hdiutil", "detach", str(secret / "挂")], check=True, capture_output=True)
    assert in_vault(vault) == {}


def test_a_link_inside_the_vault_is_not_followed(vault, opened, secret, run, home):
    (home / "外面").mkdir()
    (opened / "跳").symlink_to(home / "外面")
    assert "软链接" in run("add", secret, "跳/x", "-y", code=2)
    assert "没有覆盖" in run("add", secret, "跳", "-y", code=2)
    assert content(home / "外面") == {}


def test_failed_check_leaves_nothing(vault, secret, run, monkeypatch, calls):
    real = tree.read

    def damaged(parent, name):
        got = real(parent, name)
        k = next(k for k, v in got.items() if not v.folder)
        return got | {k: tree.Item(False, got[k].size, "坏", (), got[k].ident)}

    monkeypatch.setattr(tree, "read", damaged)
    assert "内容不一致" in run("add", secret, "甲/乙", "--trash", "-y", code=2)
    assert in_vault(vault) == {} and secret.exists() and calls() == []


def test_full_image_leaves_nothing(vault, home, run, calls):
    big = home / "大"
    big.write_bytes(os.urandom(20 << 20))
    assert "空间不够" in run("add", big, "甲/大", "--trash", "-y", code=2)
    assert in_vault(vault) == {} and big.exists() and calls() == []


@pytest.mark.parametrize("change", ["改内容", "多一个", "换掉", "同样大小和时间", "加硬链接"])
def test_a_change_after_the_check_keeps_the_original(vault, secret, run, monkeypatch, calls, change):
    real = image.eject

    def eject(path, mine):
        real(path, mine)
        a = secret / "a.txt"
        st = a.stat()
        if change == "改内容":
            a.write_text("后来写的")
        elif change == "多一个":
            (secret / "子/空/新").touch()
        elif change == "换掉":
            data = a.read_bytes()
            a.unlink()
            a.write_bytes(data)
        elif change == "加硬链接":
            os.link(a, secret.parent / "别处")
        else:
            a.write_bytes(os.urandom(st.st_size))
            os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns))

    monkeypatch.setattr(image, "eject", eject)
    assert "原件没有移走" in run("add", secret, "资料", "--trash", "-y", code=2)
    assert secret.exists() and calls() == []


def test_original_stays_when_the_image_cannot_be_ejected(vault, secret, run, monkeypatch, calls, home):
    """真的占住卷里的文件：hdiutil 推不出，不强制，原件不动。"""
    holder = []
    real = image.eject

    def busy(path, mine):
        at = image.attached(path).mount
        holder.append(subprocess.Popen(["/usr/bin/tail", "-f", str(at / "资料/a.txt")], stdout=subprocess.DEVNULL))
        import time

        time.sleep(0.5)
        real(path, mine)

    monkeypatch.setattr(image, "EJECT_TRIES", 2)
    monkeypatch.setattr(image, "eject", busy)
    try:
        out = run("add", secret, "资料", "--trash", "-y", code=2)
        assert "推不出" in out and "没有强制" in out and secret.exists() and calls() == []
        assert image.attached(image.locate(vault)).mount.is_dir()
    finally:
        for p in holder:
            p.kill()
            p.wait()
        real(image.locate(vault), image.attached(image.locate(vault)))


def test_trash_failure_is_reported(vault, secret, run, monkeypatch):
    monkeypatch.setattr(system, "TRASH", ["/usr/bin/false"])
    assert "没能把原件移到废纸篓" in run("add", secret, "资料", "--trash", "-y", code=2) and secret.exists()


def test_open_session_is_kept_and_refuses_trash(vault, opened, secret, run, calls):
    n = len(calls())
    assert "vault close" in run("add", secret, "x", "--trash", "-y", code=2)
    assert not (opened / "x").exists()
    assert "没有推出" in run("add", secret, "x", "-y")
    assert content(opened / "x") == content(secret) and os.path.ismount(opened) and len(calls()) == n
    assert "已经在加密映像里" in run("add", opened / "x/a.txt", "y", "-y", code=2)


def test_lost_tags_keep_the_original(vault, secret, run, monkeypatch, calls):
    subprocess.run(["/usr/bin/xattr", "-w", "com.example.tag", "值", str(secret / "a.txt")], check=True)
    run("add", secret, "好", "-y")
    with image.session(image.locate(vault), readonly=True) as s:
        assert subprocess.run(["/usr/bin/xattr", "-p", "com.example.tag", str(s.mount / "好/a.txt")], capture_output=True, text=True, check=True).stdout.strip() == "值"
    monkeypatch.setattr(system, "set_xattr", lambda *_: None)
    assert "附加信息" in run("add", secret, "差", "--trash", "-y", code=2)
    assert secret.exists() and calls() == []


def test_waits_for_icloud_and_never_copies_a_placeholder(vault, secret, run, monkeypatch, calls):
    ghost = secret / ".b.txt.icloud"
    ghost.touch()
    assert "从 iCloud 下载 1 项" in run("add", secret, "资料", "-n") and calls() == []
    monkeypatch.setattr(actions, "FETCH_WAIT", -1)
    assert "没有下载到本机" in run("add", secret, "资料", "--trash", "-y", code=2)
    assert in_vault(vault) == {} and secret.exists()
    monkeypatch.setattr(actions, "FETCH_WAIT", 30)
    with open(system.BRCTL[0], "a") as f:  # 替身真的「下载」
        f.write(f"\nos.rename({str(ghost)!r}, {str(secret / 'b.txt')!r})\n")
    run("add", secret, "资料", "-y")
    assert "资料/b.txt" in in_vault(vault) and [c[0] for c in calls()] == ["brctl", "brctl"]
