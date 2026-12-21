"""选择界面：动作真走 cli，只换掉输入；另在伪终端里真的启动一次 fzf 界面和编号菜单。"""
import codecs
import fcntl
import os
import pty
import re
import select
import shutil
import struct
import sys
import termios
import time
from pathlib import Path

import pytest

from kb import cli, config, tui


@pytest.fixture
def play(libs, monkeypatch, capsys):
    monkeypatch.setenv("KB_TUI_SCOPE", "--company 甲公司 --level 内部")
    monkeypatch.setattr(cli, "tty", lambda: True)

    def go(what, id_, *answers, code=0):
        left = list(answers)
        monkeypatch.setattr("builtins.input", lambda q="": left.pop(0))
        got = tui.act(what, id_, config.load())
        out, err = capsys.readouterr()
        assert got == code and not left, f"{what} 退出码 {got}，剩下 {left}\n{out}{err}"
        return out + err
    return go


def number(table, key):
    return str(list(table).index(key) + 1)


def test_every_action(libs, play, js, new, monkeypatch, tmp_path):
    monkeypatch.setenv("KB_OPEN", "true")
    play("note", "", "界面里记的一句", "2", "y")
    i = js("find", "界面里记的")["结果"][0]["标识"]
    play("new", "", number(cli.notes.TYPES, "产品"), "新烟感", "海湾", "JTY-2", "2", "y")
    b = js("find", "新烟感")["结果"][0]["标识"]
    play("field", i, number(cli.notes.FIELD, "类型"), number(cli.notes.KINDS, "故障案例"), "y")
    play("field", i, number(cli.notes.FIELD, "摘要"), "一句摘要", "y")
    play("link", i, number(cli.notes.RELATION, "参考"), "新烟感", "1", "y")
    got = js("show", i)
    assert got["类型"] == "故障案例" and got["摘要"] == "一句摘要" and got["关联"][0]["标识"] == b
    play("version", b, "1", "初版", "y")
    assert js("version", b)["当前版本"] == 1
    play("version", b, "2", "1")
    play("ai", i, "1", "y")
    play("organize", i, "", "n", code=3)
    play("open", i)
    play("reveal", i)
    play("lookup", b)
    play("export", b, "n", code=3)
    f = tmp_path / "下载的.md"
    f.write_text("收录这份\n")
    play("file", "", str(f), "2", "y")
    assert js("find", "收录这份")["共"] == 1
    src = tmp_path / "新来源"
    src.mkdir()
    play("source", "", "2", str(src), "y")
    play("library", "", "丙库", str(tmp_path / "丙"), "丙公司", "y")
    play("refresh", "")
    play("check", "")
    play("config", "")
    play("undo", "", "n", code=3)
    for cancel in ("note", "file", "new", "library"):
        play(cancel, "", "")
    assert set(tui.ITEM) <= {"open", "reveal", "edit", "field", "link", "ai", "organize", "version", "lookup", "export"}


def test_edit_opens_the_editor(libs, play, new):
    i = new("自由笔记", "甲", "--library", "甲库")
    cli.main(["config", "set", "编辑器=true", "--yes"])
    play("edit", i)


CLEAR = "\x7f" * 12  # 退格清空；^U 在界面里是滚动预览


class Screen:
    """在伪终端里跑真正的 kb。"""

    def __init__(self, *args, env=None):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.environ |= {"TERM": "xterm-256color", "LANG": "en_US.UTF-8", **(env or {})}
            os.execv(sys.executable, [sys.executable, "-c", "from kb import cli, tui; a = cli.arguments([]); a.cfg = cli.config.load(); a.scope = a.cfg.scope(a.company, a.level); raise SystemExit(tui.run(a))", *args])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 160, 0, 0))
        self.text, self.decode = "", codecs.getincrementaldecoder("utf-8")("replace").decode  # 一个汉字可能分两次读到

    def _read(self):
        self.text += re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", self.decode(os.read(self.fd, 65536)))

    def until(self, word, limit=30):
        end = time.time() + limit
        while time.time() < end:
            if select.select([self.fd], [], [], 0.2)[0]:
                try:
                    self._read()
                except OSError:
                    break
            if word in self.text:
                return self.text
        raise AssertionError(f"没等到「{word}」：\n{re.sub(r'[\s─│]{2,}', '  ', self.text)[-3000:]}")

    def type(self, text):
        """画面停下来再按键，不然 fzf 还没开始读。text 为空时只等画面停。"""
        while select.select([self.fd], [], [], 1)[0]:
            self._read()
        if not text:
            return
        self.text = ""
        os.write(self.fd, text.encode())

    def close(self):
        try:
            os.kill(self.pid, 9)
        except ProcessLookupError:
            pass
        os.close(self.fd)  # 先关：macOS 上有没读完的输出时，子进程退不掉
        os.waitpid(self.pid, 0)


def bare(tmp_path, *names):
    """只有这几个命令的 PATH。"""
    d = tmp_path / "bin"
    d.mkdir()
    for n in names:
        (d / n).symlink_to(shutil.which(n))
    return str(d)


def test_number_menu_without_fzf(libs, new, tmp_path):
    new("产品", "菜单里的烟感", "--library", "甲库")
    s = Screen(env={"PATH": bare(tmp_path, "open")})
    try:
        s.until("下一步")
        s.until("菜单里的烟感")
        s.type("/烟感\n")
        s.until("搜索：烟感")
        s.type("q\n")
        assert os.waitpid(s.pid, 0)[1] == 0
    finally:
        os.close(s.fd)


@pytest.mark.skipif(not tui.fzf_ready(), reason="没有 fzf 0.58")
@pytest.mark.parametrize("ui", ["", str(Path.home() / ".local/share/zsh/plugins/zsh-ui")])
def test_fzf_screen(libs, run, new, ui):
    if ui and not Path(ui, "ui.zsh").exists():
        pytest.skip("没有 zsh-ui")
    f = libs / "正文.md"
    f.write_text("网关供电异常\n")
    new("故障案例", "探测器失联", "--library", "甲库", "--body", str(f))
    new("产品", "海湾主机", "--library", "甲库")
    s = Screen(env={"ZSH_UI_DIR": ui})
    try:
        assert "知识库 · 甲公司" in s.until("海湾主机") or s.until("知识库")
        s.until("下一步")
        s.type("供电异常")  # 搜的是正文
        s.until("供电异常")
        s.type("\r")
        s.until("关联其他内容")
        s.type("\x1b")
        s.until("知识库")
        s.type(CLEAR + "查无此项")  # 搜不到时，更多里的动作照样能用
        s.until("没有符合条件的内容")
        s.type("\x07")
        s.until("收录文件")
        s.type("\x1b")
        s.until("知识库")
        s.type("\x1b")
        end = time.time() + 15
        while time.time() < end and os.waitpid(s.pid, os.WNOHANG)[0] == 0:
            select.select([s.fd], [], [], 0.1)[0] and _drain(s.fd)
            time.sleep(0.1)
        assert time.time() < end
        s.pid = 0
    finally:
        s.close() if s.pid else os.close(s.fd)


@pytest.mark.skipif(not tui.fzf_ready(), reason="没有 fzf 0.58")
def test_keys_faster_than_the_search_never_touch_old_results(libs, new, tmp_path):
    """输入后立刻回车或 ^O：屏幕上还是上一次的结果，不能对它操作。"""
    f = libs / "正文.md"
    f.write_text("网关供电异常\n")
    new("故障案例", "探测器失联", "--library", "甲库", "--body", str(f))
    new("产品", "海湾主机", "--library", "甲库", "--set", "日期=2027-01-01")  # 日期最新，排在第一行
    log, opener = tmp_path / "opened", tmp_path / "opener"
    opener.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n')
    opener.chmod(0o755)
    s = Screen(env={"ZSH_UI_DIR": "", "KB_OPEN": str(opener)})
    try:
        s.until("海湾主机")
        s.type("供电异常\x0f")
        s.until("1/1")  # 回到新查询的结果
        s.type("")
        assert not log.exists()
        s.type("\x0f")
        s.until("知识库")
        s.type("")
        assert "探测器失联" in log.read_text() and "海湾主机" not in log.read_text()
        s.type(CLEAR + "海湾\r")  # 清空后换一个词，立刻回车
        s.until("知识库")
        s.type("")
        assert "关联其他内容" not in s.text
        s.type("\r")
        s.until("关联其他内容")
        s.until("海湾主机")  # 预览里是新选的这一条
        s.type("\x1b")
        s.until("知识库")
        s.type(CLEAR + "查无此项\r")
        s.until("没有符合条件的内容")
        s.type("\r")  # 空结果上回车什么也不做
        s.until("没有符合条件的内容")
        assert "关联其他内容" not in s.text and len(log.read_text().splitlines()) == 1
    finally:
        s.close()


def test_rows_say_which_query_they_answer(libs, new, monkeypatch, capsys):
    new("产品", "海湾主机", "--library", "甲库")
    monkeypatch.setenv("KB_TUI_SCOPE", "--company 甲公司")
    monkeypatch.setenv("KB_TUI_STATE", str(libs))
    for text, id_ in (("海湾", True), ("查无此项", False)):
        tui.helper(["rows", text])
        cells = capsys.readouterr().out.rstrip("\n").split("\t")
        assert bool(cells[0]) is id_ and cells[-1] == f"全部:{text}" and ("没有符合条件的内容" in cells[1]) is not id_


def _drain(fd):
    try:
        os.read(fd, 65536)
    except OSError:
        pass


def test_first_run_only_explains_library_setup(monkeypatch, home, capsys):
    monkeypatch.setattr(cli, "tty", lambda: True)
    left = ["甲库", str(home / "新库"), "", "y"]
    monkeypatch.setattr("builtins.input", lambda q="": left.pop(0))
    assert cli.main([]) == 0 and not (home / "新库").exists() and "kb help 建库" in capsys.readouterr().out
