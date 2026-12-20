"""报价测算：低价物料不能被单价取整吃掉；未知成本、混合单位、doc 底价单的差异都要挡住。"""
import json

import pytest

from stock import cli
from test_fields import play  # noqa: F401


@pytest.fixture(autouse=True)
def _base(sh):
    for c in (["config", "company", "甲"], ["config", "location", "仓"], ["config", "project", "滨江"], ["supplier", "add", "S"], ["item", "add", "网线", "--set", "单位=米,管理=分段"], ["item", "add", "扎带", "--set", "单位=件"],
              ["item", "add", "摄像机", "--set", "单位=台,管理=批次"], ["item", "add", "没价的", "--set", "单位=台"]):
        sh(*c, "-y")


CABLE, TIE, CAMERA, BLANK = "物品=网线,数量=380,单价=2", "物品=扎带,数量=100,单价=0.3", "物品=摄像机,数量=10,单价=500", "物品=没价的,数量=1"


def lines(*a):
    return [v for x in a for v in ("--line", x)]


@pytest.mark.parametrize("line, unit, total", [(CABLE, "2.30", "874.00"), (TIE, "0.345", "34.50"), ("物品=扎带,数量=10000,单价=0.0123", "0.014145", "141.45"), ("物品=扎带,数量=3,单价=0.01", "0.0115", "0.03")])
def test_cheap_goods_are_not_rounded_away(js, line, unit, total):
    got = js("price", "calc", *lines(line))
    assert (got["明细"][0]["报价单价"], got["明细"][0]["报价"], got["报价合计"]) == (unit, total, total)


def test_whole_yuan_is_explicit_and_shows_difference(js, sh):
    got = js("price", "calc", *lines(CABLE, TIE), "--rounding", "元")
    assert (got["报价合计"], got["精确合计"], got["取整差额"]) == ("760.00", "908.50", "-148.50")
    assert [(x["名称"], x["差额"], x["变成零"]) for x in got["取整影响"]] == [("网线", "-114.00", False), ("扎带", "-34.50", True)]
    assert "-148.50" in sh("price", "calc", *lines(CABLE, TIE), "--rounding", "元")


def test_doc_export_stops_on_difference(sh, js, tmp_path):
    f = tmp_path / "v.json"
    out = sh("price", "calc", *lines(CABLE), "--doc", f, code=2)
    assert "874.00 变成 760.00" in out and "--rounding 元" in out and not f.exists()
    got = js("price", "calc", *lines(CABLE), "--rounding", "元", "--doc", f)
    assert got["报价合计"] == "760.00" and f.exists()
    for extra in ([], ["--rounding", "元"]):
        assert "变成 0" in sh("price", "calc", *lines(CABLE, TIE), *extra, "--doc", tmp_path / "z.json", code=2)
    assert not (tmp_path / "z.json").exists()


def test_doc_export_matches_docs_formula(js, tmp_path):
    """没有差异时直接导出；按底价单自己的公式重算，合计要和测算一样。"""
    for n, args in enumerate(([CAMERA], [CAMERA, "物品=网线,数量=100,单价=10,系数=1.2"])):
        f = tmp_path / f"{n}.json"
        got = js("price", "calc", *lines(*args), "--install", "固定=300", "--doc", f)
        rows = [r for part in json.loads(f.read_text())["分项"] for r in part["明细"]]
        assert f"{sum(r[3] * int(r[4] * r[6] + 0.5) for r in rows):.2f}" == got["报价合计"]
    assert "安装调试" in cli_error(js, tmp_path, "--install", "固定=300.40")


def cli_error(js, tmp_path, *extra):
    return js("price", "calc", *lines(CAMERA), *extra, "--doc", tmp_path / "e.json", code=2)["错误"]


def test_unknown_cost_has_no_complete_total(js, sh, tmp_path):
    got = js("price", "calc", *lines(CABLE, BLANK), "--install", "比例=10%", code=cli.PENDING)
    assert got["完整"] is False and got["价格未知"] == ["没价的"] and got["安装费"] == "未知"
    for k in ("材料成本", "材料报价", "报价合计"):
        assert got[k].startswith("未知（已知部分 ")
    for extra in ([], ["--rounding", "元"]):
        assert "不完整" in sh("price", "calc", *lines(CAMERA, BLANK), *extra, "--doc", tmp_path / "u.json", code=2)
    assert not (tmp_path / "u.json").exists()


def test_unknown_cost_in_issue_and_reports(js, sh):
    sh("purchase", "add", "没价的", "2", "--supplier", "S", "-y")
    sh("inventory", "add", "没价的", "2", "-y")
    sh("inventory", "add", "扎带", "10", "--price", "0.3", "-y")
    got = js("inventory", "issue", *lines("物品=没价的,数量=1", "物品=扎带,数量=10"), "--project", "滨江", "-y")
    want = "未知（已知部分 3.00）"
    assert got["成本"] == want
    assert js("report", "项目")[0]["合计"] == want and js("report", "项目", "--project", "滨江")[-1]["成本"] == want
    assert js("list", "供应商")[0]["未付"].startswith("未知") and js("report", "对账", "--supplier", "S")[-1]["余额"].startswith("未知")


def test_install_fee_never_adds_different_units(js, sh):
    both = lines(CABLE, CAMERA)
    out = sh("price", "calc", *both, "--install", "单位=50", code=2)
    assert "几种单位" in out and "米、台" in out and "单位=50/" in out
    got = js("price", "calc", *both, "--install", "单位=50/台")
    assert got["安装费"] == "500.00" and "米 不计" in got["安装费算法"]
    assert js("price", "calc", *both, "--install", "单位=50/台;2/米")["安装费"] == "1260.00"
    assert js("price", "calc", *lines(CAMERA), "--install", "单位=50")["安装费"] == "500.00"
    for bad in ("单位=50/个", "单位=50/台;60/台", "单位=x/台", "单位=-5/台", "固定=-1", "比例="):
        sh("price", "calc", *both, "--install", bad, code=2)


def test_partly_priced_stock_is_unknown(js, sh, tmp_path):
    """库存里有一部分没有价格：不能拿已知部分的均价当全部的价格。"""
    sh("inventory", "add", "扎带", "10", "--price", "3", "-y")
    assert js("price", "calc", *lines("物品=扎带,数量=10"), "--source", "库存价")["报价合计"] == "34.50"
    sh("inventory", "add", "扎带", "5", "-y")
    got = js("price", "calc", *lines("物品=扎带,数量=10"), "--source", "库存价", code=cli.PENDING)
    assert got["完整"] is False and "5 件价格未知" in got["明细"][0]["依据"]
    sh("price", "calc", *lines("物品=扎带,数量=10"), "--source", "库存价", "--rounding", "元", "--doc", tmp_path / "s.json", code=2)
    assert not (tmp_path / "s.json").exists()


def test_totals_in_every_report_admit_unknown(js, sh):
    for item in ("摄像机", "扎带"):  # 批次和加权各一种
        sh("inventory", "add", item, "2", "--price", "3", "-y")
        sh("inventory", "add", item, "2", "-y")
        sh("inventory", "issue", item, "4", "--project", "滨江", "-y")
        sh("purchase", "add", item, "1", "--supplier", "S", "-y")
        sh("purchase", "add", item, "1", "--price", "5", "--supplier", "S", "-y")
    for args, keys in ((("report", "项目"), ("物料成本", "合计")), (("report", "项目", "--project", "滨江"), ("成本",)), (("report", "预算", "--project", "滨江"), ("实际成本", "差额")),
                       (("report", "供应商"), ("采购", "未付", "待退", "未开票")), (("list", "供应商"), ("采购", "未付", "待退", "未开票"))):
        for row in js(*args):
            assert all(row[k].startswith("未知") for k in keys), (args, row)
    assert js("report", "对账", "--supplier", "S")[-1]["余额"].startswith("未知")


def test_calc_from_menu(play, js, tmp_path):  # noqa: F811
    from stock import pricing
    item = {x["物品"]: n for n, x in enumerate(js("list", "物品"), 2)}
    per_unit, yuan = list(pricing.INSTALL).index("单位") + 1, list(pricing.ROUNDING).index("元") + 1
    goods = [1, item["网线"], "380", "2", "", 1, "y", item["摄像机"], "10", "500", "", 1, "n", 1, "1.15", per_unit]
    assert "几种单位" in play("calc", *goods, "50", 1, "", code=2)
    out = play("calc", *goods, "50/台", yuan, tmp_path / "m.json")
    assert "-114.00" in out and (tmp_path / "m.json").exists()
