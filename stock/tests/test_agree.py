"""写入约定：-n 返回 0，非交互没有 -y 返回 3，两者都不留下任何改动；-y 照样检查。还有无参现状和命令说明。"""
import hashlib
import json
import re
import shlex
from pathlib import Path

import pytest

from stock import cli, describe, tui
from stock import db as D


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "" for p in root.rglob("*")}


@pytest.fixture
def lib(sh, tmp_path, monkeypatch):
    for c in (["config", "company", "甲公司"], ["config", "location", "主仓"], ["supplier", "add", "供应商一"], ["item", "add", "水晶头", "--set", "单位=个"], ["inventory", "add", "水晶头", "10", "--price", "1"]):
        sh(*c, "-y")
    monkeypatch.setattr(cli, "tty", lambda: False)
    monkeypatch.chdir(tmp_path)


NEW = [(["config", "backup", "备份/b.db"], "备份/b.db"), (["inventory", "count", "新/盘点.xlsx", "--export"], "新/盘点.xlsx"), (["adopt", "物品", "物品.xlsx", "--template"], "物品.xlsx"), (["item", "label", "水晶头", "--out", "标签.html"], "标签.html")]


@pytest.mark.parametrize("args, made", NEW, ids=lambda v: " ".join(v[:2]) if isinstance(v, list) else "")
def test_nothing_is_written_until_agreed(args, made, lib, sh, js, tmp_path):
    before = tree(tmp_path)
    assert made in sh(*args, "-n")
    assert "加 -y" in sh(*args, code=cli.NOT_RUN)
    assert js(*args, "-n")["已执行"] is False and js(*args, code=cli.NOT_RUN)["已执行"] is False
    sh(*args, "-n", "-y")
    assert tree(tmp_path) == before
    got = js(*args, "-y")
    assert got["已执行"] and got["文件"] == made and got["sha256"] == D.sha256(tmp_path / made)
    for flag in ("-y", "-n"):
        assert "不覆盖" in sh(*args, flag, code=2)


def test_default_backup_place(lib, sh, home):
    before = tree(home)
    sh("config", "backup", "-n")
    sh("config", "backup", code=cli.NOT_RUN)
    assert tree(home) == before
    sh("config", "backup", "-y")
    assert list((home / "backup").glob("manual-*.db"))


@pytest.mark.parametrize("args", [["config", "company", "丙公司"], ["inventory", "issue", "水晶头", "2", "--person", "张三"], ["config", "set", "报价系数", "1.3"]], ids=" ".join)
def test_records_keep_the_same_promise(args, lib, sh, js, tmp_path):
    before = tree(tmp_path)
    sh(*args, "-n")
    assert "加 -y" in sh(*args, code=cli.NOT_RUN)
    js(*args, code=cli.NOT_RUN)
    assert tree(tmp_path) == before


def test_restore_keeps_the_promise(lib, sh, js, tmp_path):
    sh("config", "backup", "b.db", "-y")
    before = tree(tmp_path)
    sh("config", "restore", "b.db", "-n")
    assert "加 -y" in sh("config", "restore", "b.db", code=cli.NOT_RUN)
    assert js("config", "restore", "b.db", code=cli.NOT_RUN)["已执行"] is False
    assert tree(tmp_path) == before


def test_yes_still_checks(sh, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for flag in ("-y", "-n"):
        assert "还没有库" in sh("config", "backup", "b.db", flag, code=2)
        assert "结尾" in sh("adopt", "物品", "a.txt", "--template", flag, code=2)
        assert "没有要盘的" in sh("inventory", "count", "a.xlsx", "--export", flag, code=2)
        sh("item", "label", "没有", "--out", "a.html", flag, code=2)
    assert tree(tmp_path) == {}


def test_nothing_to_change_is_done(lib, sh, js):
    sh("config", "set", "报价系数", "1.3", "-y")
    assert "没有变化" in sh("config", "set", "报价系数", "1.3")
    assert js("config", "set", "报价系数", "1.3")["已执行"] is False


def test_query_exports_can_be_previewed(lib, sh, js, tmp_path):
    """查询命令的 --export、--doc 写明了新文件，不用 -y；-n 只看。"""
    calc = ["price", "calc", "水晶头", "10", "--source", "库存价", "--rounding", "元", "--doc"]
    for args, made in ((["list", "物品", "--export"], "a.xlsx"), (["report", "库存", "--export"], "b.csv"), (calc, "c.json")):
        before = tree(tmp_path)
        assert made in sh(*args, made, "-n")
        assert tree(tmp_path) == before
        sh(*args, made)
        assert (tmp_path / made).is_file()
        sh(*args, made, "-n", code=2)


def test_prompt(lib, sh, js, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "tty", lambda: True)
    for n, (answer, code) in enumerate((("n", 3), ("", 3), ("否", 3), ("随便", 3), ("y", 0), ("Yes", 0), ("是", 0))):
        monkeypatch.setattr("builtins.input", lambda q, x=answer: (print(q), x)[1])
        for args in (["config", "company", f"公司{n}"], ["config", "backup", f"{n}.db"]):
            out = sh(*args, code=code)
            assert "执行以上改动？[y/N]" in out and ("已取消，没有执行" in out) == bool(code)
        assert (tmp_path / f"{n}.db").exists() != bool(code) and (f"公司{n}" in sh("list", "公司")) != bool(code)
        assert tui.yes("再加一种") == (not code)

    def stop(_):
        raise KeyboardInterrupt
    monkeypatch.setattr("builtins.input", stop)
    assert "已取消" in sh("config", "backup", "x.db", code=130) and not (tmp_path / "x.db").exists()


def test_sending_out_takes_its_own_y(lib, sh, monkeypatch, tmp_path):
    """把原件发给外部模型：-y 不代替，yes、是也不算。"""
    (tmp_path / "单.png").write_bytes(b"x")
    monkeypatch.setattr(cli.scan, "prepare", lambda *a: pytest.fail("发出去了"))
    args = ["scan", "add", "单.png", "--model", "claude"]
    sh(*args, "-n")
    sh(*args, "-y", code=cli.NOT_RUN)
    monkeypatch.setattr(cli, "tty", lambda: True)
    for answer in ("", "yes", "是", "n"):
        monkeypatch.setattr("builtins.input", lambda _, x=answer: x)
        assert "没有发送" in sh(*args, "-y", code=cli.NOT_RUN)


# ── 无参：现状和下一步 ──

def test_status_guides_a_new_library(sh, js, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "tty", lambda: False)
    out = sh()
    assert "还没有" in out and "stock config company" in out and len(out.splitlines()) == 2 and tree(tmp_path) == {}
    for c, step in ((["config", "company", "机密公司"], "config location"), (["config", "location", "主仓"], "supplier add"), (["supplier", "add", "机密供应商"], "item add"), (["item", "add", "机密物品", "--set", "单位=个"], "purchase add")):
        sh(*c, "-y")
        assert step in js()["下一步"]
    before = tree(tmp_path)
    assert "1 种物品，1 家供应商" in sh() and "机密" not in sh()
    assert tree(tmp_path) == before
    sh("item", "edit", "机密物品", "--set", "最低库存=5", "-y")
    assert js()["待处理"] == "1 项" and js()["下一步"].startswith("stock report") and "选「待处理」" in tui.head()
    D.db_path().write_bytes(b"broken" * 500)
    assert "stock config restore" in sh()


# ── 给 can 的说明和补全 ──

def test_examples_effects_and_flags(sh):
    every = {path: p for path, _, p in describe.walk(cli.build())}
    assert set(describe.EXAMPLES) == set(every) and describe.READS | describe.NO_UNDO <= {p.partition(" ")[2] for p in every}
    assert sorted(n for names in cli.GROUPS.values() for n in names) == sorted(cli.COMMANDS)
    for c in json.loads(sh("--describe-commands"))["commands"]:
        path, flags = c["path"], {o for x in every[c["path"]]._actions for o in x.option_strings}
        assert c["examples"]
        for x in c["examples"]:
            assert not re.search(r"[<>…\[\]]", x) and x in c["help"], x
            words = shlex.split(x)
            assert " ".join(words).startswith(path), x
            cli.build().parse_args(words[1:])
        assert ("-y" in flags) == (c["effect"] == "write"), path
        assert not c["undo"] or c["effect"] == "write"


def test_completion_both_forms(sh):
    assert sh("--print-completion") == sh("--print-completion", "zsh")
    sh("--print-completion", "bash", code=2)
