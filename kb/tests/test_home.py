"""不带参数的现状和下一步、帮助和示例、refresh 的预览和确认、统一的退出码。"""
import json
import shlex
from pathlib import Path

import pytest

from kb import cli, store


def snap(root):
    return {str(p): p.read_bytes() if p.is_file() else None for p in sorted(root.rglob("*"))}


@pytest.fixture
def pages(tmp_path, run):
    """甲公司的项目库：两个生成的页面都还没有。"""
    company = tmp_path / "甲公司资料"
    (company / "03_技术资料").mkdir(parents=True)
    (company / "03_技术资料/手册_v2.0.pdf").write_text("x")
    at = company / "00_项目库"
    at.mkdir()
    (at / "首页.md").write_text("[手册](<../03_技术资料/手册_v1.0.pdf>)\n")
    run("config", "library", "甲库", "--dir", tmp_path / "库", "--owner", "甲公司", "--yes")
    run("config", "source", "甲库", "--dir", company, "--yes")
    run("config", "set", "默认公司=甲公司", f"项目库.公司目录={company}", f"项目库.目录={at}", "--yes")
    return at


# ── 现状 ──

def test_home_without_settings_writes_nothing(home, run, js):
    before = snap(home)
    out = run()
    assert out.splitlines()[0] == "还没有库" and "下一步  kb config library" in out and "用法" not in out
    assert js()["下一步"]["命令"] == cli.START and snap(home) == before


def test_home_never_scans_or_writes(libs, run, js, new, monkeypatch):
    new("自由笔记", "甲的笔记", "--library", "甲库")
    (libs / "来源/甲库/说明.md").write_text("正文\n")
    for name in ("walk", "connect", "refresh"):
        monkeypatch.setattr(store, name, lambda *_, **__: pytest.fail("看现状不能扫描"))
    before = snap(libs)
    out = run()
    assert "来源还没扫描过" in out and "下一步  kb refresh" in out and "甲的笔记" not in out and "乙库" not in out
    assert shlex.split(js("--company", "乙公司")["下一步"]["命令"]) == ["kb", "--company", "乙公司", "refresh"] and snap(libs) == before


def test_home_follows_the_work(libs, run, js):
    step = lambda *a: js(*a)["下一步"]["命令"]  # noqa: E731
    run("refresh")
    assert step() == "kb find <内容>" and "扫描" in run()
    run("add", "随手记一句", "--library", "甲库", "--yes")
    run("refresh")
    assert step() == "kb list --view 待整理" and shlex.split(step("--level", "机密"))[:4] == ["kb", "--level", "机密", "list"]
    (libs / "来源/甲库/坏.xlsx").write_text("不是表格")
    run("refresh")
    assert step() == "kb check"


def test_home_counts_respect_the_level(libs, run, js, new):
    new("自由笔记", "机要", "--library", "甲库", "--set", "级别=机密")
    run("refresh")
    count = lambda *a: next(x["条目"] for x in js(*a)["库"] if x["库"] == "甲库")  # noqa: E731
    assert count() == 0 and count("--level", "机密") == 1


def test_home_without_a_default_company(home, run, js):
    run("config", "library", "甲库", "--dir", home / "库", "--owner", "甲公司", "--yes")
    assert "默认公司" in js()["下一步"]["命令"] and "甲公司" not in run()


# ── refresh ──

def test_refresh_preview_touches_nothing(pages, home, run, js):
    before = snap(home)
    for args in (["-n"], ["-n", "-y"], ["--rebuild", "-n"]):
        out = run("refresh", *args)
        assert "索引" in out and "重新生成 资料索引.md" in out and "链接改到 手册_v2.0.pdf" in out and "仅预览" in out
    got = js("refresh", "-n")
    assert got["已执行"] is False and got["改动"] == [] and len(got["待更新"]) == 3 and got["预览码"]
    assert snap(home) == before


def test_refresh_updates_the_index_but_asks_before_writing_pages(pages, run, js):
    before = snap(pages)
    assert "加 -y" in run("refresh", code=3) and snap(pages) == before
    assert js("find", "手册", "--type", "手册")["共"] == 1  # 索引已经更新
    assert js("refresh", code=3)["已执行"] is False and snap(pages) == before
    code = js("refresh", "-n")["预览码"]
    (pages / "首页.md").write_text((pages / "首页.md").read_text() + "手写的一行\n")
    assert "重新预览" in run("refresh", "-y", "--expect", code, code=2) and not (pages / "资料索引.md").exists()
    out = run("refresh", "-y")
    assert "写回了 3 处" in out and "手写的一行" in (pages / "首页.md").read_text() and "v2.0" in (pages / "首页.md").read_text()
    assert "链接都正常" in run("refresh") and js("refresh")["已执行"] is False  # 没有要写回的就不问，返回 0
    undo = out.partition("撤销：")[2].splitlines()[0]
    run(*shlex.split(undo)[1:], "-y")
    assert snap(pages) == {**before, str(pages / "首页.md"): before[str(pages / "首页.md")] + "手写的一行\n".encode()}


def test_refresh_code_tells_pending_from_problems(pages, run):
    (pages / "旧页.md").write_text("[没有](<../没有.pdf>)\n")
    assert "找不到文件" in run("refresh", code=3)  # 有没写回的，先说没执行
    run("refresh", "-n")
    run("refresh", "-y", code=1)
    run("refresh", code=1)


def test_refresh_answers(pages, run, monkeypatch):
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda q="": "n")
    assert "-y" not in run("refresh", code=3) and not (pages / "资料索引.md").exists()
    monkeypatch.setattr("builtins.input", lambda q="": (_ for _ in ()).throw(KeyboardInterrupt))
    assert "已取消" in run("refresh", code=130) and not (pages / "资料索引.md").exists()
    monkeypatch.setattr("builtins.input", lambda q="": "y")
    run("refresh")
    assert (pages / "资料索引.md").exists()


def test_one_library_or_out_of_scope(pages, run, home):
    run("refresh", "--library", "甲库")  # 只更新一个库时不碰页面
    run("config", "set", "默认公司=", "--yes")
    out = run("refresh", code=3)
    assert "3 处改动，在当前范围以外" in out and "首页" not in out and not (pages / "资料索引.md").exists()


def test_daily_writes_without_asking(pages, run):
    assert "项目库改动 3" in run("daily") and (pages / "资料索引.md").exists()


def test_old_run_follows_the_same_rule(pages, run):
    run("run", code=3)
    run("run", "-n")
    run("run", "-y")
    assert (pages / "资料索引.md").exists()


# ── 其他写入命令 ──

def test_preview_is_always_zero(libs, run, js, new, monkeypatch):
    i, other = new("自由笔记", "甲", "--library", "甲库"), new("自由笔记", "乙", "--library", "甲库")
    run("version", i, "save", "--note", "一", "--yes")
    at = Path(js("show", i)["位置"])
    at.write_text(at.read_text() + "\n存过之后又写的\n")
    new("自由笔记", "丙", "--library", "甲库")  # 最近一次操作没有冲突，undo 才预览得了
    files = lambda: {k: v for k, v in snap(libs).items() if "/index/" not in k and "/state/" not in k}  # noqa: E731
    before = files()
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda q="": pytest.fail("预览不提问"))
    monkeypatch.setattr(cli.subprocess, "run", lambda *_, **__: pytest.fail("预览不打开程序"))
    for args in (["add", "一句"], ["new", "产品", "乙"], ["edit", i, "--set", "摘要=x"], ["edit", i], ["link", i, "参考", other], ["version", i, "save", "--note", "二"], ["ai", i], ["ai", i, "--model", "claude"],
                 ["export", i], ["undo"], ["check", "--fix"], ["config", "set", "编辑器=x"], ["refresh"]):
        run(*args, "-n"), js(*args, "-n"), run(*args, "-n", "-y")
    assert files() == before


# ── 说明 ──

def test_every_node_has_examples_that_parse(run):
    nodes = json.loads(run("--describe-commands"))["commands"]
    assert {n["path"] for n in nodes} == {"kb", *(f"kb {c}" for c in cli.COMMANDS)}
    for n in nodes:
        assert n["examples"] and n["effect"]
        for x in n["examples"]:
            assert (x == n["path"] or x.startswith(n["path"] + " ")) and "<" not in x and x in n["help"]
            a = cli.arguments(shlex.split(x)[1:])
            assert n["path"] in ("kb", f"kb {a.command}")
    marks = {n["path"].partition(" ")[2]: (n["effect"], n["undo"]) for n in nodes}
    assert {k for k, v in marks.items() if v[0] == "read"} == {"", "find", "show", "open", "list", "lookup", "history", "help", "doctor", "capabilities"}
    assert marks["refresh"] == ("new,rewrite", True) and marks["export"] == ("new", False) and marks["undo"][1] is False


def test_help_is_grouped():
    out = cli.parser().format_help()
    assert sorted(x for _, names in cli.GROUPS for x in names) == sorted(cli.COMMANDS)
    for title, names in cli.GROUPS:
        assert [x.split()[0] for x in out.partition(f"\n{title}\n")[2].partition("\n\n")[0].splitlines()] == names
    assert "130 取消" in out
