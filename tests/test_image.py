"""确认映像和挂载点：真的 hdiutil；伪装的情形改写系统返回的清单。"""
import os
import pty
import select
import shutil
import signal
import subprocess
import sys
import termios
import time

import pytest
import seam
from conftest import content, create, in_vault

from vault import image, system


def test_round_trip_of_open_and_close(vault, home, run, js, calls):
    assert js("status")["打开"] is False
    assert "已打开" in run("open") and calls() == [["open", [str(home / "opened")]]]
    s = js("status")
    assert s["打开"] and s["可用"] and s["挂载点"] == str(home / "opened")
    assert "原来就打开" in run("open")
    run("close", "-n")
    assert os.path.ismount(home / "opened")
    assert "已推出" in run("close") and "没有打开" in run("close") and not (home / "opened").exists()


def test_unencrypted_and_fake_images_are_refused(home, run, secret, js):
    db = home / "库.dmg"
    assert "没有映像" in run("add", secret, "x", "-y", code=2)
    create(db)
    for args in (["add", secret, "x", "-y"], ["list"], ["open"], ["get", "x", home / "y", "-y"], ["backup", home / "b.dmg", "-y"]):
        assert "不是加密映像" in run(*args, code=2)
    assert js("status", code=1)["加密"] is False
    db.unlink()
    db.write_text("假的")
    assert "不是加密映像" in run("add", secret, "x", "-y", code=2)
    db.unlink()
    db.symlink_to(home / "别处.dmg")
    assert "不能是软链接" in run("add", secret, "x", "-y", code=2)


def test_a_folder_at_the_mount_point_is_not_the_vault(vault, home, secret, run):
    (home / "opened").mkdir()
    (home / "opened/假").touch()
    assert "已被占用" in run("open", code=2)
    run("add", secret, "x", "-y")
    assert content(home / "opened") == {"假": b""}


def test_another_images_volume_is_refused(vault, home, run, secret):
    """挂载点上是另一个（未加密的）映像。"""
    other = create(home / "另一个.dmg")
    subprocess.run(["hdiutil", "attach", str(other), "-nobrowse", "-mountpoint", str(home / "opened")], check=True, capture_output=True)
    try:
        assert "已被占用" in run("open", code=2)
        assert "没有打开" in run("close") and os.path.ismount(home / "opened")
        run("add", secret, "x", "-y")
        assert not (home / "opened/x").exists()
    finally:
        subprocess.run(["hdiutil", "detach", str(home / "opened")], check=True, capture_output=True)


@pytest.mark.parametrize("lie, why", [("未加密", "不是加密映像"), ("设备不符", "不属于这个加密映像"), ("普通文件夹", "不属于这个加密映像"), ("没有卷", "没有正常挂载"), ("两个卷", "没有正常挂载")])
def test_a_mount_that_does_not_belong_is_refused(vault, opened, home, secret, run, monkeypatch, lie, why):
    real = image._info
    (home / "假卷").mkdir()

    def info():
        got = real()
        for i in got:
            for e in [e for e in i["system-entities"] if "mount-point" in e]:
                if lie == "未加密":
                    i["image-encrypted"] = False
                elif lie == "设备不符":
                    e["dev-entry"] = "/dev/null"
                elif lie == "普通文件夹":
                    e["mount-point"] = str(home / "假卷")
                elif lie == "没有卷":
                    del e["mount-point"]
                else:
                    i["system-entities"].append(dict(e))
        return got

    monkeypatch.setattr(image, "_info", info)
    assert why in run("add", secret, "x", "-y", code=2)
    assert not (opened / "x").exists() and content(home / "假卷") == {}
    monkeypatch.setattr(image, "_info", real)


def test_wrong_passphrase(vault, home, run, monkeypatch):
    monkeypatch.setattr(system, "passphrase", lambda: seam.piped("不对的口令"))
    assert "口令不对" in run("list", code=2)
    assert list((home / "t").iterdir()) == []


def test_passphrase_comes_only_from_a_terminal(home, template, run):
    """不用测试管道：标准输入不是终端时，连 hdiutil 都不启动。"""
    shutil.copyfile(template, home / "库.dmg")
    r, w = os.pipe()
    os.write(w, b"x\0")
    os.close(w)
    old = os.dup(0)
    os.dup2(r, 0)
    try:
        for args in (["list"], ["open"], ["create", "--image", home / "新.dmg", "-y"]):
            assert "终端" in run(*args, code=2)
    finally:
        os.dup2(old, 0)
        os.close(old)
        os.close(r)
    assert not (home / "新.dmg").exists() and list((home / "t").iterdir()) == []


def test_create(vault, home, run, monkeypatch):
    new = home / "新.dmg"
    assert "AES-256" in run("create", "--image", new, "-n") and not new.exists()
    run("create", "--image", new, "--size", "16m", "-y")
    assert image.is_encrypted(new) and new.stat().st_mode & 0o77 == 0 and in_vault(new) == {}
    data = new.read_bytes()
    assert "没有覆盖" in run("create", "--image", new, "-y", code=2) and new.read_bytes() == data
    assert "容量" in run("create", "--image", home / "a.dmg", "--size", "5", "-y", code=2)
    # 第二次口令和第一次不同：不留下映像
    words = iter([seam.TOKEN, "另一个"])
    monkeypatch.setattr(system, "passphrase", lambda: seam.piped(next(words)))
    real = image.session
    monkeypatch.setattr(image, "session", lambda p, readonly: _second(real, p, readonly, monkeypatch))
    assert "口令不对" in run("create", "--image", home / "错.dmg", "--size", "16m", "-y", code=2)
    assert not [p for p in home.iterdir() if p.name.startswith(".vault") or p.name == "错.dmg"]


def _second(real, path, readonly, monkeypatch):
    monkeypatch.setattr(system, "passphrase", lambda: seam.piped("另一个"))
    return real(path, readonly)


@pytest.mark.parametrize("spot", ["copy", "attach", "list"])
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_interrupts_eject_and_leave_nothing(vault, home, secret, spot, sig):
    p = seam.child(home, *(["list"] if spot == "list" else ["add", secret, "甲/x", "--trash", "-y"]), TEST_PAUSE=spot)
    end = time.time() + 20
    while not (home / "paused").exists() and time.time() < end and p.poll() is None:
        time.sleep(0.05)
    assert image._info(), "中断前应当挂着"
    p.send_signal(sig)
    out = "".join(p.communicate(timeout=30))
    assert p.returncode == 130 and "已取消" in out and seam.TOKEN not in out
    assert not image._info() and list((home / "t").iterdir()) == [] and secret.exists() and not any((home / "trash").iterdir())
    assert in_vault(vault) == {}


@pytest.mark.parametrize("args", [["list"], ["create", "--image", "新.dmg", "-y"]])
def test_the_real_prompt_belongs_to_hdiutil(home, template, args):
    """不用任何替换的生产路径：伪终端里由 hdiutil 提示，回显已关。只看提示，不输入口令，按 ^C 取消。"""
    shutil.copyfile(template, home / "库.dmg")
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(home)
        code = ("import sys, tempfile; from vault import cli, image; import seam; "
                f"tempfile.tempdir = {str(home / 't')!r}; image._info = seam.only_under({str(home)!r}); sys.exit(cli.main(sys.argv[1:]))")
        os.environ["PYTHONPATH"] = os.path.dirname(seam.__file__)
        os.execv(sys.executable, [sys.executable, "-c", code, *args])
    out, end = b"", time.time() + 20
    while b"passphrase" not in out and time.time() < end:
        if select.select([fd], [], [], 0.2)[0]:
            out += os.read(fd, 9999)
    time.sleep(0.3)
    echo = termios.tcgetattr(fd)[3] & termios.ECHO
    os.write(fd, b"\x03")
    try:
        while time.time() < end:
            if select.select([fd], [], [], 0.2)[0] and not os.read(fd, 9999):
                break
    except OSError:
        pass
    os.close(fd)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 130
    assert b"Enter disk image passphrase" in out and not echo
    assert list((home / "t").iterdir()) == [] and not (home / "新.dmg").exists() and not image._info()
    assert not [p for p in home.iterdir() if p.name.startswith(".vault")]
