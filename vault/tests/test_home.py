"""不带参数的现状、帮助里的分组和示例、确认规则。"""
import json
import shlex

import pytest

from vault import cli, describe, image


@pytest.fixture
def locked(monkeypatch):
    """看现状不能解锁，也不能列内容。"""
    def no(*_, **__):
        pytest.fail("不能自动解锁")
    monkeypatch.setattr(image, "attach", no)
    monkeypatch.setattr(image, "session", no)


def test_home_without_an_image_says_how_to_start(home, run, js, locked):
    out = run()
    assert "还没有加密映像" in out and "下一步" in out and "vault create" in out and "用法" not in out and len(out.splitlines()) < 6
    assert js()["下一步"][0]["命令"] == "vault create"
    assert js("--image", home / "别 处.dmg")["下一步"][0]["命令"] == f"vault --image '{home / '别 处.dmg'}' create"
    assert not (home / "state").exists()


def test_home_with_a_closed_image(vault, run, js, locked):
    out = run()
    assert "已关闭" in out and "vault add <文件>" in out and "用法" not in out
    assert js()["打开"] is False


def test_home_with_an_open_image_suggests_closing(opened, run, js):
    assert "已打开" in run() and js()["下一步"][0]["命令"] == "vault close"


def test_home_with_something_that_is_not_an_image(home, run, js, locked):
    (home / "库.dmg").symlink_to(home / "无.dmg")
    assert "软链接" in run() and js()["下一步"][0]["命令"] == "vault status"
    run("status", code=1)  # status 的退出码照旧


def test_every_node_has_examples_that_parse(run):
    nodes = json.loads(run("--describe-commands"))["commands"]
    assert [n["path"] for n in nodes] == ["vault", *(f"vault {c}" for c in cli.COMMANDS)]
    for n in nodes:
        assert n["examples"] and n["effect"] and n["undo"] is False
        for x in n["examples"]:
            assert (x == n["path"] or x.startswith(n["path"] + " ")) and "<" not in x and x in n["help"]
            a = cli.parser().parse_args(shlex.split(x)[1:])
            assert n["path"] in ("vault", f"vault {a.command}")
    effect = {n["path"]: n["effect"] for n in nodes}
    assert effect["vault add"] == "new,move" and effect["vault get"] == "new"
    assert {k for k, v in effect.items() if v == "read"} == {"vault", "vault list", "vault status", "vault check", "vault help", "vault capabilities", "vault doctor"}
    assert set(describe.EFFECT) == set(cli.COMMANDS)


def test_help_is_grouped(capfd):
    with pytest.raises(SystemExit):
        cli.main(["-h"])
    out = capfd.readouterr().out
    assert sorted(x for _, names in cli.GROUPS for x in names) == sorted(cli.COMMANDS)
    for title, names in cli.GROUPS:
        block = out.partition(f"\n{title}\n")[2].partition("\n\n")[0].splitlines()
        assert [x.split()[0] for x in block] == names
    assert "130 取消" in out and "示例\n  vault\n" in out


def test_confirmation_rules(home, run, js, monkeypatch):
    new = home / "新.dmg"
    create = ("create", "--image", new)
    assert "仅预览" in run(*create, "-n") and "仅预览" in run(*create, "-n", "-y")
    assert "加 -y" in run(*create, code=3) and js(*create, code=3)["已执行"] is False
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda q="": "n")
    assert "-y" not in run(*create, code=3)

    def stop(q=""):
        raise KeyboardInterrupt
    monkeypatch.setattr("builtins.input", stop)
    assert "已取消" in run(*create, code=130)
    assert not new.exists()
    new.write_text("已有")
    assert "没有覆盖" in run(*create, "-y", code=2) and new.read_text() == "已有"  # -y 仍然核对
