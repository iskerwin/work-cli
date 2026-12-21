"""选择界面：编号菜单走完整业务；fzf 界面在真的伪终端里按键。"""
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import time

import pytest
from conftest import with_audit
from test_fields import play  # noqa: F401  同一套按顺序回答的夹具

from stock import cli, describe, tui


def test_metres_of_a_boxed_cable_are_boxes(js, sh):
    """按米收 1525 米的整箱线是 5 段，不是一根 1525 米的。"""
    for c in (["config", "company", "甲"], ["config", "location", "仓"], ["item", "add", "网线", "--set", "单位=米,管理=分段", "--pack", "箱=305"]):
        sh(*c, "-y")
    sh("inventory", "add", "网线", "700", "--price", "2", "-y")
    assert [x["数量"] for x in js("list", "库存")] == ["305", "305", "90"] and sum(float(x["成本"]) for x in js("list", "库存")) == 1400


def test_every_leaf_command_is_reachable():
    """每个动作都能从界面进入；只给脚本用的不算。"""
    source = (tui.Path(tui.__file__)).read_text(encoding="utf-8")
    for path, _, p in describe.walk(cli.build()):
        words = path.split()[1:]
        if not describe.subs(p) and words and words[0] not in cli.usage.COMMANDS:
            joined = '"' + '", "'.join(words) + '"'
            assert joined in source or f'spend("{words[-1]}")' in source or (words[0] == "config" and 'new_master("' + words[-1] + '")' in source), path


def test_shortcuts_and_views_exist():
    text = (tui.SCRIPT).read_text(encoding="utf-8")
    for key in re.findall(r"become\(echo (\S+?)\)", text):
        assert key in tui.ENTRIES
    assert re.search(r"\$view (.+)$", text, re.M)[1].split() == list(tui.VIEWS)
    assert {x[0] for x in tui.ENTRIES.values()} | {"常用"} == set(tui.VIEWS)


def test_numbered_menu_whole_story(play, js, sh):  # noqa: F811
    assert tui.empty() == ["new-company", "new-location", "new-supplier", "new-item"]
    play("new-company", "甲公司", 1, "y")
    sh("config", "location", "主仓", "-y")
    sh("supplier", "add", "供应商一", "-y")
    sh("item", "add", "网线", "--set", "单位=米,管理=分段", "--pack", "箱=305", "-y")
    sh("item", "add", "录像机", "--set", "单位=台,管理=序列号", "-y")
    sh("config", "project", "滨江", "--set", "公司=甲公司", "-y")
    assert tui.empty() == []
    item = {x["物品"]: n for n, x in enumerate(js("list", "物品"), 2)}
    # 采购：正式；供应商；网线 5箱 600，税率，项目跳过；再加录像机 2 台
    play("buy", 1, 2, item["网线"], "5箱", "600", "13%", 1, "y", item["录像机"], "2", "1500", "", 1, "n", "运费=60", "", "", "y")
    po = js("list", "采购")[0]
    assert po["应付"] == "6060.00"
    # 入库：有按台的，逐行问
    play("receive", 1, "1525", "", "", "", "2", "S1;S2", "", "", 1, 1, "y")
    # 领用：网线 380 米，不用几段拼（比整箱长自动拼）；再领一台 S2
    play("issue", 3, item["网线"], "380", "1", "n", "y", item["录像机"], 2, "n", "y")
    out = js("history", "--kind", "领用")[0]["单号"]
    # 退库：网线 20;10
    play("return", 1, 1, "20;10", 1, 1, "y")
    assert sorted(float(x["数量"]) for x in js("list", "库存", "网线")) == [10, 20, 230, 305, 305, 305]
    # 付款：选这张单，默认全额
    play("pay", 2, "", 1, 1, "L1", "", 1, "y")
    play("invoice", 2, "244400", "6060", "", "", "y")
    assert [js("list", "采购")[0][k] for k in ("交付", "付款", "发票")] == ["已收齐", "已付清", "已开齐"]
    # 借出录像机 S1，再归还
    play("lend", item["录像机"], 1, "n", "张三", "", "y")
    play("giveback", 1, 1, "y")
    assert "网线" in play("find", item["网线"])
    # 冲销领用：有退库在后面，先挡住
    n = [x["单号"] for x in js("history", "--limit", "99")].index(out) + 1
    assert "先冲销" in play("undo", n, "", code=1)
    with_audit()


def test_cancel_returns_to_menu(play):  # noqa: F811
    assert "已取消" in play("buy", "", code=cli.CANCELLED)


def test_menu_loop_without_fzf(monkeypatch, capsys):
    monkeypatch.setattr(tui, "fzf_ready", lambda: False)
    answers = ["99", "v", "7", "v", "1", "q"]
    monkeypatch.setattr("builtins.input", lambda q="": (print(q), answers.pop(0))[1])
    assert tui.start() == 0 and not answers
    out = capsys.readouterr().out
    assert "新库" in out and "先 添加公司" in out and "没有这个编号" in out and "采购库存 · 资料" in out


def test_no_fzf_on_path(monkeypatch, tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/zsh").symlink_to(shutil.which("zsh"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert not tui.fzf_ready()


@pytest.mark.skipif(not tui.fzf_ready(), reason="没有 fzf 0.58+")
@pytest.mark.parametrize("ui", [True, False], ids=["zsh-ui", "fallback"])
def test_real_fzf(ui, sh):
    """真的 fzf：空库引导、切换分组、新增公司并确认，然后退出。"""
    here = os.path.expanduser("~")
    main, side = pty.openpty()
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF") and k != "ZSH_UI_DIR"} | {"TERM": "xterm-256color", "LANG": "en_US.UTF-8", "LINES": "40", "COLUMNS": "160"}
    if ui:
        folder = tui.Path(__file__).parents[3] / "zsh-ui"
        if not folder.is_dir():
            pytest.skip("没有 zsh-ui")
        env["ZSH_UI_DIR"] = str(folder)
    subprocess.run(["stty", "cols", "160", "rows", "40"], stdin=side, check=True)
    p = subprocess.Popen([sys.executable, "-c", "from stock import tui; raise SystemExit(tui.start())"], stdin=side, stdout=side, stderr=side, env=env, cwd=here if os.path.isdir(here) else None, start_new_session=True)
    os.close(side)

    def until(text, limit=20):
        out, end = b"", time.time() + limit
        while time.time() < end:
            if select.select([main], [], [], 0.1)[0]:
                try:
                    out += os.read(main, 65536)
                except OSError:
                    break
            if text in re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", out.decode(errors="replace")):
                time.sleep(0.2)
                return
        raise AssertionError(f"没有出现「{text}」\n" + re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", out.decode(errors="replace"))[-2500:])

    try:
        until("添加公司")
        os.write(main, b"\t")
        until("计划下单")
        os.write(main, b"\x1b[Z")
        until("添加供应商")
        os.write(main, "添加公司".encode())
        until(" 1/")  # 等筛选到只剩一项再回车
        os.write(main, b"\r")
        until("公司名称")
        os.write(main, "甲公司\r".encode())
        until("客户提供")
        os.write(main, b"\r")
        until("执行以上改动")
        os.write(main, b"y\r")
        until("按任意键返回")
        os.write(main, b" ")
        until("添加位置")
        os.write(main, b"\x1b")
        end = time.time() + 10
        while p.poll() is None and time.time() < end:  # 边读边等：没人读时对方会卡在写屏幕上
            if select.select([main], [], [], 0.1)[0]:
                try:
                    os.read(main, 65536)
                except OSError:
                    break
        assert p.wait(5) == 0
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
        os.close(main)
    assert "甲公司" in sh("list", "公司")
