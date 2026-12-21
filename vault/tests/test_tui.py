"""选择界面：编号菜单换掉输入；fzf 界面在伪终端里真的启动。"""
import fcntl
import os
import pty
import select
import struct
import sys
import termios
import time

import pytest
from conftest import content

from vault import cli, config, image, tui


@pytest.fixture
def play(monkeypatch, capfd, home):
    """编号菜单：按顺序回答提问，答案要正好用完。"""
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr(tui, "fzf_ready", lambda: False)

    def go(*answers, code=0):
        left = [str(x) for x in answers]
        monkeypatch.setattr("builtins.input", lambda q="": (print(q), left.pop(0))[1])
        got = tui.run(cli.argparse.Namespace(image=config.image(), given=None, json=False, dry_run=False, yes=False))
        out = "".join(capfd.readouterr())
        assert got == code and not left, f"没用到的回答 {left}\n{out}"
        return out
    return go


def number(home, what):
    return tui.offered(tui.actions.status(config.image())).index(what) + 1


def test_every_action_has_a_place(vault, home):
    shown = {k for s in ({}, {"加密": True, "可用": True, "打开": True}, {"加密": True, "可用": True, "打开": False}) for k in tui.offered(s)}
    assert shown == set(tui.ACTIONS)


def test_opening_the_menu_unlocks_nothing(vault, play, monkeypatch):
    monkeypatch.setattr(image, "attach", lambda *_, **__: pytest.fail("不能自动解锁"))
    out = play("")
    assert "已关闭" in out and "下一步" in out and "vault add <文件>" in out


def test_add_find_and_get_with_one_unlock(vault, secret, home, play, calls, monkeypatch):
    out = play(number(home, "add"), f"'{secret}'", "甲/资料", "", "y", "", "")
    assert "逐项核对一致" in out and secret.exists() and calls() == []
    assert "甲/资料/a.txt" in play(number(home, "find"), "a.TXT", "", "")
    unlocked = []
    real = image.attach
    monkeypatch.setattr(image, "attach", lambda *a, **k: (unlocked.append(1), real(*a, **k))[1])
    play(number(home, "get"), home / "home", "y", "/a.txt", 1, "", "")
    assert (home / "home/a.txt").read_bytes() == (secret / "a.txt").read_bytes() and unlocked == [1]


def test_cancel_and_refusal_return_to_the_menu(vault, secret, home, play):
    before = content(secret)
    play(number(home, "add"), "", "", "")
    play(number(home, "add"), secret, "x", "y", "n", "", "")
    assert content(secret) == before
    assert "原件不在" in play(number(home, "add"), home / "无", "", "", "", "")


def test_without_an_image_only_safe_actions_are_offered(home, play):
    out = play("")
    assert "没有映像" in out and "新建映像" in out and "加密保存" not in out


@pytest.mark.skipif(not tui.fzf_ready(), reason="没有够新的 fzf")
@pytest.mark.parametrize("ui", ["自带", "zsh-ui"])
def test_fzf_really_starts(home, ui):
    folder = next((p for p in (os.path.expanduser("~kerwin/Developer/zsh-ui"),) if os.path.exists(p + "/ui.zsh")), None) if ui == "zsh-ui" else ""
    if folder is None:
        pytest.skip("没有 zsh-ui")
    pid, fd = pty.fork()
    if pid == 0:
        os.environ |= {"TERM": "xterm-256color", "ZSH_UI_DIR": folder, "FZF_DEFAULT_OPTS": f"--history={home}/fzf-history"}
        os.execv(sys.executable, [sys.executable, "-c", "from vault import tui; print('选了', tui.choose('加密资料', ['甲 一', '乙 二'], '执行', '退出', '状态 已关闭' + chr(10) + '下一步 试一下'))"])
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    out, end, sent = b"", time.time() + 20, False
    again = 0
    try:
        while time.time() < end:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    got = os.read(fd, 65536)
                except OSError:
                    break
                if not got:
                    break
                out += got
                if b"\x1b[6n" in got:
                    os.write(fd, b"\x1b[1;1R")
            if not sent and "乙".encode() in out and "加密资料".encode() in out:
                time.sleep(0.3)
                os.write(fd, "二\r".encode())  # 紧接着回车：不能选中搜索前的第一行
                sent, again = True, time.time() + 1.5
            elif sent and again and time.time() > again:
                os.write(fd, b"\r")  # 回到列表后再按一次；已经选好的话这个回车没有作用
                again = 0
    finally:
        os.close(fd)
        os.waitpid(pid, 0)
    text = out.decode(errors="replace")
    assert "选了 1" in text and "状态 已关闭" in text and "下一步 试一下" in text, text
    log = home / "fzf-history"  # fzf 读到选项时会建出空文件，但搜索的词不能写进去
    assert not log.exists() or log.read_bytes() == b""
