"""路径、配置、查找、口令入口和给 can 的说明；不需要映像。"""
import inspect
import json
import os
import re
from pathlib import Path

import pytest

from vault import VaultError, cli, config, describe, tree

SOURCE = Path(cli.__file__).parent


@pytest.mark.parametrize("bad", ["", "/etc/x", "../x", "a/../b", "a//b", "./a", "a/.", "vault:", "vault:/x", "vault:../x", "a\nb", "a\x00b", "a\x1b", ".vault-tmp-x", "a/.vault-tmp-x"])
def test_bad_places(bad):
    with pytest.raises(VaultError):
        tree.place(bad)


def test_references_work_with_kb():
    """kb 的写法：vault:位置/名称（kb/kb/guard.py 的 vault_ref）。"""
    assert tree.place("vault:甲公司/核心交换机") == tree.place("甲公司/核心交换机/") == Path("甲公司/核心交换机")
    assert re.fullmatch(r"vault:[^\s:=：＝][^\n:=：＝]{0,200}", f"vault:{tree.place('甲公司/核心交换机')}")


def test_strict_paths(home, monkeypatch):
    (home / "真").mkdir()
    (home / "链").symlink_to(home / "真")
    monkeypatch.chdir(home)
    assert tree.strict("真/../真/x") == home / "真/x"
    for p in ("链", "链/x", "链/../真"):
        with pytest.raises(VaultError, match="软链接"):
            tree.strict(p)
    assert tree.strict("/tmp/x") == Path("/private/tmp/x")


def test_config(home, monkeypatch):
    assert config.image("~/x.dmg") == home / "home/x.dmg"
    monkeypatch.delenv("VAULT_IMAGE")
    monkeypatch.delenv("VAULT_MOUNT")
    assert config.image() == home / "home/Documents/密钥｜Vault.dmg" and str(config.mount()) == "/Volumes/Vault"
    (home / "config.toml").write_text('image = "~/别处.dmg"\n')
    assert config.image() == home / "home/别处.dmg"
    (home / "config.toml").write_text('password = "x-secret"\n')
    with pytest.raises(VaultError) as e:
        config.image()
    assert "x-secret" not in str(e.value)


def test_there_is_no_way_to_pass_a_passphrase(run):
    words = re.compile(r"pass|pwd|secret|口令|密码|keychain", re.I)
    for p in (cli.parser(), *describe.subs(cli.parser()).choices.values()):
        for x in p._actions:
            assert not words.search(" ".join([*x.option_strings, x.dest, x.metavar or ""]))
    code = "".join(f.read_text() for f in SOURCE.glob("*.py"))
    names = set(re.findall(r"environ(?:\.get\(|\[)\"(\w+)\"", code))
    assert names == {"VAULT_CONFIG", "VAULT_STATE", "VAULT_IMAGE", "VAULT_MOUNT"}
    assert "-passphrase" not in code and "-force" not in code and '"-ov"' not in code and "/usr/bin/security" not in code
    assert "abc123" not in run("add", "x", "--password", "abc123", code=2)


def test_check_goes_by_name_only(home, run, js, monkeypatch):
    d = home / "找"
    hits = ["a/设备账号密码.xlsx", "gpg-private-key.asc", "MetaMask.txt", "c/server.pem"]
    for n in [*hits, "书.epub/7700_wallet.xhtml", "课程/密码清除.doc", ".git/password.txt", "合同.docx"]:
        (d / n).parent.mkdir(parents=True, exist_ok=True)
        (d / n).write_text("内容不能出现")
        (d / n).chmod(0)  # 读不了也不影响：只看名字
    (d / "链").symlink_to(home)
    before = sorted(str(p) for p in d.rglob("*"))
    got = js("check", d, code=1)
    assert got["疑似"] == sorted(str(d / n) for n in hits) and got["没看的文件夹"] == 2
    assert "内容不能出现" not in run("check", d, d / "a", code=1) and sorted(str(p) for p in d.rglob("*")) == before
    assert "缺少" in run("check", code=2)
    (home / "空").mkdir()
    run("check", home / "空")


def test_status_without_an_image(js):
    assert js("status", code=1)["可用"] is False


def test_no_arguments_without_a_terminal_only_prints_help(run, home):
    before = sorted(home.rglob("*"))
    assert "用法" in run() and sorted(home.rglob("*")) == before


def test_describe(run, monkeypatch, home):
    monkeypatch.setattr(config, "image", lambda *_: pytest.fail("说明不能读配置和映像"))
    rows = [json.loads(x) for x in run("--describe").splitlines()]
    tree_ = json.loads(run("--describe-commands"))
    paths = {c["path"]: c for c in tree_["commands"]}
    assert set(paths) == {"vault", *(f"vault {c}" for c in cli.COMMANDS)}
    for r in rows:
        assert {"group", "task", "how", "run", "keywords", "source"} <= r.keys()
        assert " ".join(r["run"].split()[:2]) in paths
        line = int(r["source"].rpartition(":")[2])
        assert r["task"] in inspect.getsource(describe).splitlines()[line - 1]
    for c in paths.values():
        assert {"path", "parent", "usage", "desc", "help", "options", "effect"} <= c.keys() and c["desc"]
    assert tree_["moved"] == {"vault ls": "vault list"} and "--describe" in cli.parser().format_help()
