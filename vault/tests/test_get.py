"""取回、列出、引用：真的加密 DMG。"""
import os

import pytest
from conftest import content

from vault import cli, image, tree


@pytest.fixture
def filled(vault, secret, run):
    run("add", secret, "甲公司/核心交换机", "-y")
    return vault


def test_get_is_private_and_never_overwrites(filled, secret, home, run):
    out = run("get", "vault:甲公司/核心交换机", home / "取回", "-y")
    assert content(home / "取回") == content(secret) and "明文" in out and "合成" not in out
    for p in [home / "取回", *(home / "取回").rglob("*")]:
        assert p.stat().st_mode & 0o77 == 0
    assert "没有覆盖" in run("get", "甲公司/核心交换机", home / "取回/a.txt", "-y", code=2)
    run("get", "甲公司/核心交换机/a.txt", home / "home", "-y")
    assert (home / "home/a.txt").read_bytes() == (secret / "a.txt").read_bytes()
    assert "没有覆盖" in run("get", "甲公司/核心交换机/a.txt", home / "home", "-y", code=2)


def test_get_preview_and_refusals(filled, home, run, monkeypatch):
    before = content(home)
    run("get", "甲公司", home / "x", "-n")
    run("get", "甲公司", home / "x", code=3)
    assert "没有这个文件夹" in run("get", "甲公司", home / "无/x", "-y", code=2)
    assert "映像里没有" in run("get", "乙", home / "x", "-y", code=2)
    assert "没有这个位置" in run("get", "乙/丙", home / "x", "-y", code=2)
    (home / "链").symlink_to(home / "home")
    assert "软链接" in run("get", "甲公司", home / "链/x", "-y", code=2)
    (home / "链").unlink()
    after = content(home)
    assert {k: v for k, v in after.items() if not k.startswith("state")} == {k: v for k, v in before.items() if not k.startswith("state")}


def test_failed_get_leaves_no_plaintext(filled, home, run, monkeypatch):
    def differs(*_):
        raise tree.VaultError("内容不一致：x")

    monkeypatch.setattr(tree, "compare", differs)
    before = set(home.iterdir())
    assert "内容不一致" in run("get", "甲公司", home / "x", "-y", code=2)
    assert set(home.iterdir()) == before


def test_get_refuses_writing_into_the_vault(filled, opened, home, run):
    assert "加密映像里" in run("get", "甲公司", opened / "x", "-y", code=2)
    run("get", "甲公司", home / "x", "-y")
    assert os.path.ismount(opened)


def test_list_shows_names_only(filled, js, capfd):
    def run(*args, code=0):  # 标准输出里只有文件名，提示都走标准错误
        capfd.readouterr()
        assert cli.main(list(args)) == code
        out, err = capfd.readouterr()
        if code == 0:
            assert "输入映像口令" not in out
            assert "输入映像口令" in err
            return out
        return out + err

    out = run("list")
    assert out.splitlines() == ["甲公司/核心交换机/a.txt", "甲公司/核心交换机/子/.隐藏", "甲公司/核心交换机/子/空/", "甲公司/核心交换机/子/空文件"]
    assert run("list", "vault:甲公司/核心交换机/a.txt").splitlines() == ["甲公司/核心交换机/a.txt"]
    rows = js("list", "--find", "隐藏")["内容"]
    assert [r["引用"] for r in rows] == ["vault:甲公司/核心交换机/子/.隐藏"]
    assert "没有找到" in run("list", "--find", "不存在", code=1)
    assert "映像里没有" in run("list", "vault:乙", code=2)


def test_leftovers_are_reported_not_listed(vault, opened, run):
    (opened / ".vault-tmp-abc").mkdir()
    (opened / ".vault-tmp-abc/x").touch()
    out = run("list")
    assert "1 个中断" in out and "abc" not in out


def test_names_are_not_kept_anywhere(filled, home, run):
    run("list")
    run("status")
    for p in [*(home / "state").rglob("*"), *(home / "t").rglob("*"), *(home / "home").rglob("*")]:
        assert "核心交换机" not in p.name and (p.is_dir() or p.read_bytes() == b"")


def test_control_characters_do_not_reach_the_terminal(vault, opened, run):
    (opened / "a\x1b[31m").touch()
    assert "\x1b" not in run("list")


def test_clean_errors_name_both_reasons(filled, home, run, monkeypatch):
    real = image.eject

    def stuck(path, mine):
        real(path, mine)
        raise image.VaultError("推不出映像")

    monkeypatch.setattr(image, "eject", stuck)
    out = run("get", "乙", home / "x", "-y", code=2)
    assert "映像里没有 乙" in out and "推不出映像" in out
    assert cli.reasons(KeyboardInterrupt()) == ["操作被中断"]
