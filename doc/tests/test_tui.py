"""选择界面：真走 cli，只换掉输入；fzf 那条路用替身。"""
import os
import shutil
import subprocess
import sys

import pytest

from doc import archive, cli, config, tui


@pytest.fixture
def play(monkeypatch, capsys, work):
    monkeypatch.setattr(cli, "tty", lambda: True)

    def go(what, key, *answers, code=0):
        left = [str(a) for a in answers]
        monkeypatch.setattr("builtins.input", lambda q="": (print(q), left.pop(0))[1])
        got = tui.act(config.load(), what, key)
        out = "".join(capsys.readouterr())
        assert got == code and not left, f"{what} 退出码 {got}，没用到的回答 {left}\n{out}"
        return out
    return go


def test_quote_then_contract_by_hand(play, work):
    play("quote", "", "2", "监控报价", "示例公司", "", "名称=摄像机,单位=台,数量=2,进价=100,进项税率=13%", "", "y")
    q = archive.search(kind="报价")[0]
    key = f"a:{q['id']}"
    assert "230.00" in play("detail", key)
    play("set", key, str(1 + list(tui.quotes.HEAD).index("折扣")), "0.9", "y")
    play("set", key, "", code=130)
    play("contract", key, "1", "y")
    c = archive.search(kind="合同")[0]
    play("fill", f"a:{c['id']}", "质保期=2 年", "", "n", code=cli.NOT_RUN)
    assert len(archive.versions(c["id"])) == 1
    assert {k for k, _ in tui.rows(config.load(), "合同")} == {f"a:{c['id']}"}


def test_every_action_exists_for_its_kind(play, run, js):
    for table in (tui.GLOBAL, tui.TEMPLATE, tui.QUOTE, tui.CONTRACT, tui.OTHER):
        assert all(label and callable(flow) for label, flow in table.values())
    assert "购销合同" in tui.preview("t:购销合同")


def test_numbered_menu(monkeypatch, capsys, work):
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr(tui, "fzf_ready", lambda: False)
    answers = iter(["/开工", "1", "1", "q"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert tui.run(config.load()) == 0
    out = capsys.readouterr().out
    assert "搜索：开工" in out and "开工报告  ·  施工" in out


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
def test_fzf_path(work, tmp_path, run):
    run("quote", "new", "界面报价", "--project", "滨江大楼", "--item", "名称=料,单位=件,数量=1,进价=1", "-y")
    d = tmp_path / "fake"
    d.mkdir()
    (d / "doc").write_text(f"#!/bin/sh\ntouch {tmp_path}/old-doc-ran\n")
    (d / "fzf").write_text(f'''#!/bin/sh
case "$*" in *--version*) echo 0.60.0; exit;; esac
cat > {tmp_path}/rows.$$
[ -e {tmp_path}/second ] && exit 130
touch {tmp_path}/second
printf 'q\\nmore\\n'
''')
    for f in d.iterdir():
        f.chmod(0o755)
    env = os.environ | {"PATH": f"{d}:{os.environ['PATH']}"}
    got = subprocess.run([sys.executable, "-c", "from doc import config, tui; tui.run(config.load())"], env=env, timeout=60, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    rows = "".join(f.read_text() for f in tmp_path.glob("rows.*"))
    assert "界面报价" in rows and "补齐资料草稿" in rows, got.stderr
    assert not (tmp_path / "old-doc-ran").exists()
