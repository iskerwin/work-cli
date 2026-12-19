"""备份和恢复：真的加密 DMG。"""
import fcntl
import os
import subprocess

import seam
from conftest import content, in_vault

from vault import actions, image, tree


def names(folder):
    return sorted(p.name for p in folder.iterdir())


def test_backup_and_restore(vault, secret, home, run):
    run("add", secret, "资料", "-y")
    data = vault.read_bytes()
    (home / "盘").mkdir()
    out = run("backup", home / "盘", "-y")
    made = next((home / "盘").glob("*.dmg"))
    assert made.read_bytes() == data == vault.read_bytes() and "不代表能解锁" in out and "同一个磁盘卷" in out
    assert subprocess.run(["/usr/bin/shasum", "-a", "256", "-c", made.name + ".sha256"], cwd=home / "盘", capture_output=True, check=False).returncode == 0
    assert "没有覆盖" in run("backup", home / "盘", "-y", code=2)
    run("restore", made, home / "恢复.dmg", "-y")
    assert (home / "恢复.dmg").stat().st_mode & 0o77 == 0 and vault.read_bytes() == data
    assert {k.removeprefix("资料/"): v for k, v in in_vault(home / "恢复.dmg").items() if k != "资料"} == content(secret)
    assert "没有覆盖" in run("restore", made, vault, "-y", code=2) and vault.read_bytes() == data


def test_previews_write_nothing(vault, home, run):
    before = content(home)
    run("backup", home / "b.dmg", "-n")
    run("backup", home / "b.dmg", code=3)
    assert content(home) == before


def test_needs_a_closed_image(vault, opened, home, run):
    assert "vault close" in run("backup", home / "b.dmg", "-y", code=2)
    assert not (home / "b.dmg").exists()


def test_the_image_cannot_be_opened_while_it_is_copied(vault, home, run, monkeypatch):
    seen = []
    real = actions._digest

    def check(fd):
        with seam.piped(seam.TOKEN) as r:
            seen.append(subprocess.run(["hdiutil", "attach", str(vault), "-nobrowse", "-mountpoint", str(home / "t/m"), "-stdinpass"], stdin=r, capture_output=True, check=False).returncode)
        return real(fd)

    monkeypatch.setattr(actions, "_digest", check)
    run("backup", home / "b.dmg", "-y")
    assert seen == [1]


def test_in_use_by_another_program(vault, home, run):
    fd = os.open(vault, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert "别的程序使用" in run("backup", home / "b.dmg", "-y", code=2)
        assert "别的程序" in run("list", code=2)
    finally:
        os.close(fd)


def test_damaged_or_unverified_backups_are_not_restored(vault, home, run):
    (home / "盘").mkdir()
    run("backup", home / "盘/b.dmg", "-y")
    with open(home / "盘/b.dmg", "r+b") as f:
        f.seek(5 << 20)
        f.write(b"damage")
    assert "对不上" in run("restore", home / "盘/b.dmg", home / "r.dmg", "-y", code=2)
    (home / "盘/b.dmg.sha256").unlink()
    assert "没有校验文件" in run("restore", home / "盘/b.dmg", home / "r.dmg", "-y", code=2)
    assert not (home / "r.dmg").exists() and not [n for n in names(home) if n.startswith(tree.STAGE)]


def test_failure_leaves_no_backup(vault, home, run, monkeypatch):
    (home / "盘").mkdir()
    real = actions._digest
    monkeypatch.setattr(actions, "_digest", lambda fd: "0" * 64)
    assert "不一致" in run("backup", home / "盘/b.dmg", "-y", code=2) and names(home / "盘") == []
    monkeypatch.setattr(actions, "_digest", real)
    publish = tree.publish

    def late(src, name, dst, final):  # 放映像之前别人占了名字
        if final == "b.dmg":
            (home / "盘/b.dmg").write_text("别人的")
        publish(src, name, dst, final)

    monkeypatch.setattr(tree, "publish", late)
    assert "没有覆盖" in run("backup", home / "盘/b.dmg", "-y", code=2)
    assert names(home / "盘") == ["b.dmg"] and (home / "盘/b.dmg").read_text() == "别人的"


def test_changed_while_copying(vault, home, run, monkeypatch):
    real = actions._digest

    def touch(fd):
        os.utime(vault)
        return real(fd)

    monkeypatch.setattr(actions, "_digest", touch)
    assert "有改动" in run("backup", home / "b.dmg", "-y", code=2) and not (home / "b.dmg").exists()
    assert image.is_encrypted(vault)
