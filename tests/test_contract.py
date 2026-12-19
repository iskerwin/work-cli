"""各工具共同的约定：不带参数的现状、示例能用、-n / -y / 退出码、确认和取消。"""
import json
import os
import re
import shlex
import subprocess
import sys

import pytest
from conftest import snapshot

from project import cli, describe, journal


def bare(**env):
    return subprocess.run([sys.executable, "-m", "project"], env=os.environ | env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)


def everything(tmp_path):
    return {k: v for k, v in snapshot(tmp_path).items() if not k.startswith("home")}


def test_bare_unconfigured_says_how_to_start(tmp_path, monkeypatch):
    monkeypatch.delenv("PROJECT_ROOT")
    before = snapshot(tmp_path)
    done = bare()
    assert done.returncode == 0 and "还没有设置根目录" in done.stdout and "project config --set 根目录=" in done.stdout
    assert "用法：" not in done.stdout and snapshot(tmp_path) == before
    assert "根目录不存在" in bare(PROJECT_ROOT=str(tmp_path / "没有")).stdout


def test_bare_unconfigured_in_a_terminal_does_not_fail(monkeypatch, run):
    monkeypatch.delenv("PROJECT_ROOT")
    monkeypatch.setattr(cli, "tty", lambda: True)
    assert "下一步  project config --set 根目录=" in run()


def test_bare_reads_the_index_without_scanning(work, tmp_path, run, js):
    before = snapshot(tmp_path)
    out = bare().stdout
    assert "还没有检查过" in out and "下一步  project check" in out and snapshot(tmp_path) == before
    run("new", "广州_滨江大楼", "--company", "甲公司", "--mode", "标准", "--category", "智慧消防", "-y")
    (work / "乙公司/01_客户项目/深圳_空楼").mkdir()  # 还没检查过的不算进来
    before = snapshot(tmp_path)
    out = bare().stdout
    assert "1 个项目，进行中 1" in out and "滨江" not in out and snapshot(tmp_path) == before
    assert js()["项目"]["项目"] == 1


def test_examples_are_complete_commands():
    import argparse
    top = cli.parser()
    nodes = describe.commands(top)["commands"]
    sub = next(x for x in top._actions if isinstance(x, argparse._SubParsersAction))
    assert {n["path"] for n in nodes} == {"project", *(f"project {c}" for c in cli.COMMANDS)}
    assert sorted(cli.COMMANDS) == sorted(c for _, names in cli.GROUPS for c in names)
    for n in nodes:
        assert n["examples"] and not re.search(r"[<>…]", " ".join(n["examples"]))
        for x in n["examples"]:
            argv = shlex.split(x)
            assert x.startswith(n["path"]) and x in n["help"]
            cli.parser().parse_args(argv[1:argv.index("--")] if "--" in argv else argv[1:])
        writes = "-y" in {o for x in sub.choices.get(n["path"].partition(" ")[2], top)._actions for o in x.option_strings}
        assert set(n["effect"].split(",")) <= {"read", "new", "move", "rewrite"}
        assert (n["effect"] == "read") != writes and not (n["undo"] and n["effect"] == "read")


WRITES = [("new", "深圳_新楼", "--company", "甲公司", "--mode", "简单"), ("adopt", "空楼", "--mode", "简单"), ("edit", "滨江", "--set", "客户=某某"),
          ("add", "滨江", "--note", "备注"), ("progress", "滨江", "mode", "简单"), ("list", "--export", "OUT"),
          ("config", "--set", "临近天数=9"), ("undo",)]


@pytest.mark.parametrize("args", WRITES, ids=lambda a: a[0])
def test_write_commands_share_one_contract(args, made, work, tmp_path, run, js, monkeypatch):
    (work / "乙公司/01_客户项目/深圳_空楼").mkdir()
    args = [str(tmp_path / "汇总.xlsx") if a == "OUT" else a for a in args]
    before = everything(tmp_path)
    for more in (["-n"], ["-n", "-y"], ["-n", "--json"]):
        run(*args, *more)
        assert everything(tmp_path) == before, more
    ops = [o["id"] for o in journal.operations()]
    work_before = snapshot(work)
    assert "加 -y" in run(*args, code=3)
    json.loads(run(*args, "--json", code=3))
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    assert "已取消" in run(*args, code=3)

    def interrupt(*_):
        raise KeyboardInterrupt
    monkeypatch.setattr("builtins.input", interrupt)
    run(*args, code=130)
    assert snapshot(work) == work_before and [o["id"] for o in journal.operations()] == ops
    monkeypatch.setattr("builtins.input", lambda *_: "是")
    run(*args)
    assert everything(tmp_path) != before


def test_preview_never_opens_anything(made, run, monkeypatch):
    def never(*a, **k):
        raise AssertionError(a)
    monkeypatch.setattr(subprocess, "run", never)
    monkeypatch.setattr(cli, "tty", lambda: True)
    assert "会打开" in run("open", "滨江", "-n") and "会用编辑器打开" in run("edit", "滨江", "-n")
