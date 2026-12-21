"""写入约定：-n 返回 0，非交互没有 -y 返回 3，两者都不留下任何改动；-y 照样检查。还有无参现状和命令说明。"""
import hashlib
import json
import os
import pty
import re
import shlex
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
from docx import Document

from doc import cli, convert, db, describe, keychain


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "" for p in root.rglob("*")}


@pytest.fixture
def desk(tmp_path, run, monkeypatch):
    """要用的原件，和一个有内容的档案库。Office 换成替身，没执行时不许打开。"""
    run("quote", "new", "监控报价", "--project", "滨江大楼", "--item", "名称=料,单位=件,数量=1,进价=100", "-y")
    d = Document()
    d.add_paragraph("一、概况")
    d.save(tmp_path / "方案.docx")
    (tmp_path / "旧.doc").write_bytes(b"old")
    (tmp_path / "旧.xls").write_bytes(b"old")
    (tmp_path / "值.json").write_text('{"合同名称": "x"}')
    (tmp_path / "底价.json").write_text('{"标题": "x"}')
    (tmp_path / "错.json").write_text('{"没有这个": "x"}')
    wb = openpyxl.Workbook()
    for r in (["序号", "名称", "规格型号", "单位", "数量"], [1, "烟感", "X", "只", 2]):
        wb.active.append(r)
    wb.save(tmp_path / "清单.xlsx")
    opened = []

    def office(source, out):
        convert.check(source, out)
        opened.append(source.name)
        out.write_bytes(b"made")
        return out
    monkeypatch.setattr(convert, "office", office)
    monkeypatch.setattr(convert.sys, "platform", "darwin")
    monkeypatch.setattr(cli, "tty", lambda: False)
    monkeypatch.chdir(tmp_path)
    return opened


NEW = [  # 命令，生成的文件，执行后的退出码
    (["fill", "购销合同", "a.docx", "--values", "值.json"], "a.docx", 1),
    (["fill", "底价单", "新目录/a.xlsx", "--values", "底价.json"], "新目录/a.xlsx", 0),
    (["restyle", "方案.docx"], "方案_排版.docx", 0),
    (["form", "清单.xlsx", "--acceptance", "设备"], "清单_验收单.docx", 0),
    (["convert", "旧.doc", "新.docx"], "新.docx", 0),
    (["config", "backup", "备份/b.db"], "备份/b.db", 0),
]


@pytest.mark.parametrize("args, made, code", NEW, ids=lambda v: " ".join(v[:2]) if isinstance(v, list) else "")
def test_nothing_is_written_until_agreed(args, made, code, desk, run, js, tmp_path):
    before = tree(tmp_path)
    assert made in run(*args, "-n")
    assert "加 -y" in run(*args, code=cli.NOT_RUN)
    assert js(*args, code=cli.NOT_RUN)["已执行"] is False
    assert js(*args, "-n")["已执行"] is False
    run(*args, "-n", "-y")
    assert tree(tmp_path) == before and desk == []
    got = js(*args, "-y", code=code)
    assert got["已执行"] and got["文件"] == str(tmp_path / made) and (tmp_path / made).stat().st_size
    kept = (tmp_path / made).read_bytes()
    for flag in ("-y", "-n"):
        assert "没有覆盖" in run(*args, flag, code=2)
    assert (tmp_path / made).read_bytes() == kept


@pytest.mark.parametrize("args", [
    ["list", "--archive", "--export", "x.xlsx"], ["quote", "edit", "监控报价", "--set", "系数=1.3"], ["quote", "expand", "监控报价", "-o", "x.json"], ["contract", "new", "保密协议", "--party", "示例公司"],
    ["template", "preview", "通知", "-o", "x.docx"], ["template", "preview", "通知", "-o", "x.pdf"], ["finalize", "监控报价"], ["check", "方案.docx", "--fix"], ["adopt", "方案.docx", "--register"], ["use", "开工报告", "滨江大楼"], ["edit", "监控报价", "--set", "备注=x"],
    ["bundle", "save", "自己的"], ["config", "set", "报价系数=1.2"], ["config", "base", "init"], ["config", "secret", "set", "密码"], ["config", "secret", "remove", "密码"], ["undo"], ["restyle", "旧.doc"], ["form", "旧.xls"],
], ids=" ".join)
def test_every_other_write_keeps_the_same_promise(args, desk, run, tmp_path, monkeypatch):
    for name in ("store", "remove"):
        monkeypatch.setattr(keychain, name, lambda *_: pytest.fail("动了钥匙串"))
    before = tree(tmp_path)
    run(*args, "-n")
    assert "加 -y" in run(*args, code=cli.NOT_RUN)
    assert json.loads(run(*args, "--json", code=cli.NOT_RUN))
    assert tree(tmp_path) == before and desk == []


def test_restore_keeps_the_promise(desk, run, js, tmp_path):
    run("config", "backup", "b.db", "-y")
    run("config", "set", "报价系数=1.2", "-y")
    before = tree(tmp_path)
    run("config", "restore", "b.db", "-n")
    assert js("config", "restore", "b.db", code=cli.NOT_RUN)["内容"]["档案"] == 1
    assert tree(tmp_path) == before
    assert js("config", "restore", "b.db", "-y")["已执行"]


def test_yes_still_checks(desk, run, js, tmp_path):
    before = tree(tmp_path)
    for flag in ("-y", "-n"):
        assert "没写" in run("fill", "购销合同", "b.docx", "--values", "错.json", flag, code=2)
        assert "没有" in run("restyle", "没有.docx", flag, code=2)
        assert "没有" in run("form", "没有.xlsx", flag, code=2)
        assert "一起用" in run("form", "清单.xlsx", "--title", "x", flag, code=2)
        assert "不能转成" in run("convert", "旧.doc", "b.xlsx", flag, code=2)
    assert "都要写" in run("fill", "购销合同", "b.docx", "-y", code=2)
    assert "错误" in js("form", "清单.xlsx", "--columns", "没有这列", "-y", code=2)
    assert tree(tmp_path) == before


def test_preview_with_something_left_still_returns_0(desk, run, tmp_path):
    run("adopt", "方案.docx", "--register", "-y")
    (tmp_path / "方案.docx").unlink()
    run("adopt", "--relocate", "-n")
    run("adopt", "--relocate", "-y", code=1)


def test_form_may_redo_a_named_output_but_not_its_source(desk, run, tmp_path):
    (tmp_path / "v.docx").write_text("旧的")
    assert "替换已有文件" in run("form", "清单.xlsx", "v.docx", "--acceptance", "设备", "-n") and (tmp_path / "v.docx").read_text() == "旧的"
    run("form", "清单.xlsx", "v.docx", "--acceptance", "设备", "-y")
    assert Document(tmp_path / "v.docx").tables
    assert "没有覆盖" in run("form", "清单.xlsx", "清单.xlsx", "--acceptance", "设备", "-y", code=2)
    assert "没有覆盖" in run("form", "清单.xlsx", "v.docx", "--template", "v.docx", "-y", code=2)


def test_prompt(desk, run, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "tty", lambda: True)
    for answer, code in (("n", cli.NOT_RUN), ("", cli.NOT_RUN), ("否", cli.NOT_RUN), ("随便", cli.NOT_RUN), ("y", 0), ("Yes", 0), ("是", 0)):
        (tmp_path / "方案_排版.docx").unlink(missing_ok=True)
        monkeypatch.setattr("builtins.input", lambda q: (print(q), answer)[1])
        out = run("restyle", "方案.docx", code=code)
        assert "执行以上改动？[y/N]" in out and ("已取消，没有执行" in out) == bool(code)
        assert (tmp_path / "方案_排版.docx").exists() != bool(code)

    def stop(_):
        raise KeyboardInterrupt
    monkeypatch.setattr("builtins.input", stop)
    assert "已取消" in run("config", "backup", "b.db", code=130) and not (tmp_path / "b.db").exists()


def test_handing_over_to_a_model_takes_its_own_y(desk, run, monkeypatch):
    """内容会发给外部模型：回车、yes、是都不算，也没有 -y 可以代替。"""
    monkeypatch.setattr(cli, "tty", lambda: True)
    opened = []
    monkeypatch.setattr(cli.agent, "launch", lambda *a: opened.append(a) or 0)
    for answer in ("", "yes", "是", "n"):
        monkeypatch.setattr("builtins.input", lambda _, x=answer: x)
        assert "没有打开" in run("ask", "检查条款", "方案.docx", code=cli.NOT_RUN)
    assert not opened and "不认识" in run("ask", "检查条款", "-y", code=2)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    run("ask", "检查条款", "方案.docx")
    assert len(opened) == 1


def test_field_lookup_is_only_the_data(run, tmp_path):
    """project 把标准输出和错误合在一起解析，多一行都不行。"""
    before = tree(tmp_path)
    assert json.loads(run("fill", "报价单")) and json.loads(run("fill", "报价单", "-n"))
    assert {x.split()[0] for x in run("fill", "项目合同").splitlines()} <= {"填", "选一项", "表单", "表格列"}
    assert tree(tmp_path) == before


# ── 无参：现状和下一步 ─────────────────────────────

def test_status_without_a_terminal(run, js, work, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "tty", lambda: False)
    monkeypatch.delenv("DOC_WORK")
    before = tree(tmp_path)
    out = run()
    assert "还没有设置" in out and "doc config set 根目录=" in out and len(out.splitlines()) == 3
    assert tree(tmp_path) == before
    monkeypatch.setenv("DOC_WORK", str(work))
    assert "config base init" in js()["下一步"]
    run("config", "base", "init", "-y")
    assert js()["下一步"].startswith("doc quote new")
    run("quote", "new", "机密标题", "--customer", "机密客户", "--item", "名称=料,单位=件,数量=1,进价=1", "-y")
    before = tree(tmp_path)
    assert "1 份，0 份待处理" in run() and "机密" not in run()
    assert tree(tmp_path) == before
    run("edit", "机密标题", "--set", "到期=2026-12-20", "-y")
    assert js()["下一步"].startswith("doc list --due")
    db.path().write_bytes(b"broken" * 500)
    assert "doc config restore" in run()


def test_terminal_prints_usage_and_returns(run, monkeypatch):
    monkeypatch.delenv("DOC_WORK")
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("不应等待输入"))
    out = run()
    assert "还没有设置" in out and "doc help" in out and "doc form" in out
    assert "^G" not in out


def test_terminal_exits_without_input():
    main, side = pty.openpty()
    try:
        got = subprocess.run([sys.executable, "-m", "doc"], stdin=side, stdout=side,
                             stderr=subprocess.PIPE, timeout=10, start_new_session=True)
        assert got.returncode == 0
        assert "doc help" in os.read(main, 65536).decode()
    finally:
        os.close(main)
        os.close(side)


# ── 给 can 的说明和补全 ─────────────────────────────

def nodes(p=None, path="doc"):
    p = p or cli.parser()
    yield path, p
    for name, (_, sub) in describe.children(p).items():
        yield from nodes(sub, f"{path} {name}")


def test_examples_effects_and_flags(run):
    every = dict(nodes())
    assert set(describe.EXAMPLES) == set(every) and describe.READS | describe.NO_UNDO <= {p.partition(" ")[2] for p in every}
    assert {n for names in cli.GROUPS.values() for n in names} == set(cli.COMMANDS)
    for c in json.loads(run("--describe-commands"))["commands"]:
        path, flags = c["path"], {o for x in every[c["path"]]._actions for o in x.option_strings}
        assert c["examples"]
        for x in c["examples"]:
            assert not re.search(r"[<>…\[\]]", x) and x in c["help"], x
            words = shlex.split(x)
            assert " ".join(words).startswith(path), x
            cli.parser().parse_args(words[1:])
        if c["effect"] == "write":
            assert {"-n", "-y", "--json"} <= flags, path
        else:
            assert not c["undo"]
            assert "-y" not in flags or path in ("doc list", "doc check", "doc quote expand", "doc contract compare"), path


def test_completion_both_forms(run):
    assert run("--print-completion") == run("--print-completion", "zsh")
    run("--print-completion", "bash", code=2)


def test_local_help(run, js, tmp_path):
    from doc import guide

    before = tree(tmp_path)
    parser = cli.parser()
    for topic, (_, steps, _) in guide.FLOWS.items():
        out = run("help", topic)
        for _, line in steps:
            assert line in out
            args = parser.parse_args(shlex.split(line)[1:])
            assert args.command != "ask" and not getattr(args, "agent", None)
    assert "doc quote edit" in run("help", "改价")
    assert "doc convert" in run("help", "合并", "PDF")
    assert js("help", "quote", "edit")["匹配"][0]["命令"] == "doc quote edit"
    assert "不支持 doc fill" in run("show", "通知")
    assert "doc fill 会议纪要 --example" in run("show", "会议纪要")
    assert "没找到" in run("help", "不存在的任务", code=2)
    assert tree(tmp_path) == before
