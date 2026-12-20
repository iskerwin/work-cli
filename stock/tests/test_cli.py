"""命令行：真走每条命令；帮助的措辞和固定取值逐项核对。"""
import argparse
import json
import re

import pytest
from conftest import with_audit

from stock import cli, describe
from stock import db as D

TOP = cli.build()
NODES = list(describe.walk(TOP))


def no(result):
    return result["单据"][0]["单号"]


@pytest.fixture
def lib(sh):
    for c in (["config", "company", "甲公司"], ["config", "company", "乙公司"], ["config", "set", "默认公司", "甲公司"], ["config", "location", "主仓"], ["config", "location", "分仓"], ["config", "set", "默认位置", "主仓"],
              ["config", "project", "滨江", "--set", "公司=甲公司"], ["supplier", "add", "供应商一", "--set", "结算=账期,账期=30"], ["item", "add", "网线", "--set", "单位=米,管理=分段", "--pack", "箱=305", "--barcode", "690001"],
              ["item", "add", "摄像机", "--set", "单位=台,管理=序列号,质保=24"], ["item", "add", "水晶头", "--set", "单位=个,最低库存=50"]):
        sh(*c, "-y")


# ── 业务主线 ──

def test_whole_story(lib, sh, js, tmp_path):
    sh("purchase", "need", "网线", "380米", "--project", "滨江", "-y")
    po = no(js("purchase", "add", "网线", "5箱", "--price", "610", "--supplier", "供应商一", "--fee", "运费=15", "-y"))
    sh("inventory", "receive", po, "-y")
    sh("inventory", "reserve", "网线", "380", "--project", "滨江", "-y")
    out = no(js("inventory", "issue", "690001", "380米", "--project", "滨江", "-y"))
    sh("inventory", "return", "网线", "20", "--from", out, "-y")
    sh("inventory", "transfer", "网线", "1箱", "--to", "分仓", "--transit", "-y")
    sh("inventory", "arrive", js("history", "--kind", "调拨")[0]["单号"], "-y")
    loan = no(js("inventory", "lend", "网线", "10", "--person", "张三", "--due", "2026-12-01", "-y"))
    assert "借用逾期" in sh("report")
    sh("inventory", "giveback", "--from", loan, "-y")
    sh("settle", "pay", "3065", "--order", po, "--ref", "L1", "-y")
    sh("settle", "invoice", "24440001", "3065", "--order", po, "-y")
    row = js("list", "采购")[0]
    assert (row["交付"], row["付款"], row["发票"], row["应付日"]) == ("已收齐", "已付清", "已开齐", "2027-01-17")
    cost = js("report", "项目", "--project", "滨江")[-1]
    assert cost["物品"] == "合计" and cost["成本"] == f"{3065 / 1525 * 360:.2f}"
    bill = js("report", "对账", "--supplier", "供应商一")
    assert bill[-1]["余额"] == "0.00"
    for name in cli.reports.REPORT:
        if name not in ("对账", "预算"):
            js("report", name)
    assert js("report", "预算", "--project", "滨江")[0]["实际领用"] == "360"
    for what in cli.reports.LIST:
        assert js("list", what)
    for x in js("history", "--limit", "99"):
        assert js("show", x["单号"])["单号"] == x["单号"]
    blocked = js("undo", po, "-y", code=1)
    assert blocked["冲突"] and "先冲销" in blocked["错误"]
    with_audit()


def test_quick_purchase_is_one_transaction(lib, js, sh):
    before = js("config", "show")["库版本"]
    sh("purchase", "add", "水晶头", "100", "--price", "0.5", "--supplier", "供应商一", "--kind", "快速", "--paid", "51", "--location", "没有的仓库", "-y", code=2)
    assert js("config", "show")["库版本"] == before and js("list", "采购") == []
    got = js("purchase", "add", "水晶头", "100", "--price", "0.5", "--supplier", "供应商一", "--kind", "快速", "--paid", "全部", "--person", "张三", "-y")
    assert [d["类型"] for d in got["单据"]] == ["采购", "入库", "付款"]
    assert js("report", "垫付")[0]["报销"] == "待报销"


def test_preview_only_without_yes(lib, js, sh):
    sh("config", "company", "丙公司", "-n")
    got = js("config", "company", "丙公司", code=cli.NOT_RUN)
    assert got["已执行"] is False and "丙公司" not in sh("list", "公司")
    sh("config", "company", "丙公司", "-y", "--expect", got["库版本"])
    sh("config", "company", "丁公司", "-y", "--expect", got["库版本"], code=1)


def test_confirm_prompt(lib, sh, monkeypatch):
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda q="": "n")
    assert "没有执行" in sh("config", "company", "丙公司", code=cli.NOT_RUN)
    monkeypatch.setattr("builtins.input", lambda q="": "y")
    assert "已执行" in sh("config", "company", "丙公司")


def test_change_during_confirm_is_a_conflict(lib, sh, monkeypatch):
    monkeypatch.setattr(cli, "tty", lambda: True)

    def meanwhile(q=""):
        D.execute(lambda db: cli.master.add(db, "company", {"名称": "插队"}), True)
        return "y"
    monkeypatch.setattr("builtins.input", meanwhile)
    assert "重新预览" in sh("config", "company", "丙公司", code=1)


def test_restore_through_cli(lib, sh, js, tmp_path, monkeypatch):
    f = tmp_path / "b.db"
    sh("config", "backup", f, "-y")
    sh("config", "backup", f, "-y", code=2)
    sh("config", "company", "丙公司", "-y")
    assert js("config", "restore", f, code=cli.NOT_RUN)["已执行"] is False
    monkeypatch.setattr(cli, "tty", lambda: True)

    def meanwhile(q=""):
        D.execute(lambda db: cli.master.add(db, "company", {"名称": "插队"}), True)
        return "y"
    monkeypatch.setattr("builtins.input", meanwhile)
    assert "新的改动" in sh("config", "restore", f, code=1)
    assert "插队" in sh("list", "公司")
    sh("config", "restore", f, "-y")
    assert "丙公司" not in sh("list", "公司")


def test_setting_undo(lib, sh, js):
    sh("config", "set", "报价系数", "1.3", "-y")
    sh("config", "set", "报价系数", "1.4", "-y")
    sh("config", "set", "报价系数", "abc", "-y", code=2)
    sh("undo", js("history")[0]["单号"], "-y")
    assert js("config", "show")["设置"]["报价系数"] == "1.3"
    sh("undo", js("history", "--limit", "5")[2]["单号"], "-y")
    assert js("config", "show")["设置"]["报价系数"] == "（默认）"


def test_calc_for_doc(lib, js, sh, tmp_path):
    sh("purchase", "add", "水晶头", "100", "--price", "10", "--supplier", "供应商一", "--kind", "历史", "-y")
    got = js("price", "calc", "水晶头", "10", "--install", "比例=10%", "--rounding", "元", "--doc", tmp_path / "底价.json")
    assert (got["材料成本"], got["材料报价"], got["安装费"], got["报价合计"]) == ("100.00", "120.00", "12.00", "132.00")  # 11.5 取整到 12 元
    assert (got["精确合计"], got["取整差额"]) == ("126.50", "5.50")
    rows = json.loads((tmp_path / "底价.json").read_text())["分项"][0]["明细"]
    assert rows == [["水晶头", "", "个", 10, 10, "", 1.15, "进项税率未知，不含税成本和毛利待核"]]
    assert js("price", "calc", "网线", "10", code=1)["价格未知"] == ["网线"]


def test_errors_are_chinese(sh):
    for args in (["nope"], ["list", "x"], ["inventory"], ["settle", "pay"], ["undo"], ["list", "--bad"], ["purchase", "add", "--kind", "x"]):
        out = sh(*args, code=2)
        assert out.startswith("✗") and not re.search(r"\b(the|argument|invalid|required|choose|expected|unrecognized)\b", out), out


# ── 帮助 ──

def test_fourteen_commands():
    assert list(describe.subs(TOP).choices) == list(cli.COMMANDS) and len(cli.COMMANDS) == 14


def every_text():
    for path, text, p in NODES:
        yield path, text
        for x in p._actions:
            if not isinstance(x, argparse._SubParsersAction):
                yield f"{path} {x.option_strings or x.metavar}", (x.help or "") % {}
            for attr in ("words", "fields", "words_tail", "words_lead"):
                for k, v in (getattr(x, attr, None) or {}).items():
                    yield f"{path} {k}", v


def test_help_style():
    for where, text in every_text():
        assert text, where
        assert not text.endswith(("。", ".")), (where, text)
        assert not re.search(r"[()]", text), (where, text)
        assert not re.search(r"[\u4e00-\u9fff][A-Za-z0-9]|[A-Za-z0-9%][\u4e00-\u9fff]", re.sub(r"（[^）]*如 [^）]*）", "", text)), (where, text)


def test_fixed_words_in_help():
    for path, _, p in NODES:
        out = p.format_help()
        assert "-h, --help" in out and "显示用法" in out
        for x in p._actions:
            assert "-n" not in x.option_strings or x.help == "仅预览改动，不执行"
            assert "-y" not in x.option_strings or x.help == "跳过确认，直接执行"
            for attr in ("words", "fields", "words_tail", "words_lead"):
                for k, v in (getattr(x, attr, None) or {}).items():
                    assert re.search(rf"^  {re.escape(k)} +{re.escape(v)}$", out, re.M), (path, k)


def test_every_write_has_preview_and_yes():
    for path, _, p in NODES:
        name = path.partition(" ")[2]
        if not describe.subs(p) and name not in describe.READS:
            flags = {o for x in p._actions for o in x.option_strings}
            assert {"-n", "-y", "--json"} <= flags, path


def test_describe_for_can(sh):
    assert "--describe" in sh("-h")
    for t in map(json.loads, sh("--describe").splitlines()):
        assert {"group", "task", "how", "run"} <= set(t)
        # can 截到第一个参数占位符，固定选项可以附在命令后，位置参数不能当成子命令。
        path = re.split(r"\s+[<\[]", t["run"], maxsplit=1)[0].partition(" -")[0]
        assert path in {p for p, *_ in NODES}, t
        for flag in re.findall(r"--[a-z-]+", t["run"]):
            assert flag in next(q for p, _, q in reversed(NODES) if t["run"].startswith(p)).format_help(), t
    tree = json.loads(sh("--describe-commands"))
    assert {c["path"] for c in tree["commands"]} == {p for p, *_ in NODES}
