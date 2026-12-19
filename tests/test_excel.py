"""Excel：公式注入、受控导入、盘点回填、去重。"""
import csv
import json

import pytest
from conftest import with_audit
from openpyxl import Workbook, load_workbook

from stock import excel
from stock.base import StockError


def book(path, rows):
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    wb.save(path)
    return path


@pytest.fixture(autouse=True)
def _base(sh):
    for c in (["config", "company", "甲公司"], ["config", "location", "主仓"], ["supplier", "add", "供应商一"], ["item", "add", "水晶头", "--set", "单位=个"], ["item", "add", "网线", "--set", "单位=米,管理=分段", "--pack", "箱=305"],
              ["item", "add", "录像机", "--set", "单位=台,管理=序列号"]):
        sh(*c, "-y")


def test_formula_injection_is_neutralised(sh, tmp_path):
    for n, bad in enumerate(("=1+1", "+1", "-1x", "@SUM(A1)", "\t=1")):
        sh("supplier", "add", f"坏{n}", "--set", f"备注={bad}x,供货==cmd|1", "-y")
    for f in ("a.xlsx", "a.csv"):
        sh("list", "供应商", "--export", tmp_path / f)
        sh("list", "供应商", "--export", tmp_path / f, code=2)
    for row in load_workbook(tmp_path / "a.xlsx").active.iter_rows():
        assert all(c.data_type != "f" for c in row)
    with open(tmp_path / "a.csv", encoding="utf-8-sig") as f:
        assert not [c for r in csv.reader(f) for c in r if c.startswith(("=", "+", "@", "\t")) or (c.startswith("-") and not c[1:].replace(".", "").isdigit())]
    assert excel.unsafe(excel.safe("=1")) == "=1" and excel.cell("编号", "00123") == "00123" and excel.cell("金额", "-12.50") == -12.5
    assert excel.cell("金额", "-1+cmd") == "'-1+cmd"


def test_item_import_diff_and_repeat(sh, js, tmp_path):
    f = book(tmp_path / "i.xlsx", [["某公司物料表"], ["名称", "规格", "单位", "最低库存", "包装", "条码"], ["水晶头", None, "个", 20, "袋=100", "00012"], ["插座", "86 型", "个", None, None, None]])
    out = sh("adopt", "物品", f, "-n")
    assert "新增 1，修改 1" in out and "最低库存 0 → 20" in out and len(js("list", "物品")) == 3
    sh("adopt", "物品", f, "-y")
    assert js("show", "00012")["包装"] == "1 袋 = 100 个"
    assert "没有要写入的" in sh("adopt", "物品", f, "-y", code=1)


def test_bad_row_stops_whole_import(sh, js, tmp_path):
    f = book(tmp_path / "s.xlsx", [["物品", "数量", "单价"], ["水晶头", 10, 1], ["没有的", 1, 1]])
    assert "第 3 行" in sh("adopt", "期初", f, "-y", code=2)
    assert js("list", "库存") == []
    g = book(tmp_path / "g.xlsx", [["物品", "数量"], ["水晶头", "=1+1"]])
    assert "公式" in sh("adopt", "期初", g, "-y", code=2)


def test_opening_history_and_map(sh, js, tmp_path):
    f = book(tmp_path / "s.xlsx", [["货品", "数量", "单价", "暂估", "分段", "序列号"], ["水晶头", 10, None, None, None, None], ["网线", "2箱", 610, "是", None, None], ["录像机", 2, 1500, None, None, "A1；A2"]])
    sh("adopt", "期初", f, "--map", "货品=物品", "-y")
    assert "没有重复入账" in sh("adopt", "期初", f, "--map", "货品=物品", "-y", code=1)
    assert len(js("list", "库存")) == 5
    assert {x["说明"].split()[-1] for x in js("report", "提醒") if x["事项"] == "待定价"} == {"价格未知", "暂估"}
    h = book(tmp_path / "h.xlsx", [["供应商", "日期", "物品", "数量", "单价", "单号"], ["供应商一", "2025-03-01", "水晶头", 100, 0.5, "A-1"], ["供应商一", "2025-03-01", "网线", "1箱", 580, "A-1"], ["供应商一", "2025-06-01", "水晶头", 100, 0.6, "A-2"]])
    sh("adopt", "历史采购", h, "-y")
    assert len(js("list", "采购")) == 2 and len(js("list", "库存")) == 5
    again = book(tmp_path / "h2.xlsx", [["供应商", "日期", "物品", "数量", "单价", "单号"], ["供应商一", "2025-03-01", "水晶头", 100, 0.5, "A-1"]])
    sh("adopt", "历史采购", again, "-y", code=1)
    assert js("price", "compare", "水晶头")["历史最低"] == "0.50"
    with_audit()


def test_count_round_trip(sh, js, tmp_path):
    sh("inventory", "add", "水晶头", "100", "--price", "1", "-y")
    sh("inventory", "add", "网线", "1箱", "--price", "610", "-y")
    f = tmp_path / "盘点.xlsx"
    sh("inventory", "count", f, "--export", "-y")
    wb = load_workbook(f)
    ws = wb.active
    col = {c.value: c.column for c in ws[1]}
    for r in range(2, ws.max_row + 1):
        if "水晶头" in ws.cell(r, col["物品"]).value:
            ws.cell(r, col["实盘"], 97)
            ws.cell(r, col["原因"], "丢失")
    wb.save(f)
    assert "盘亏 3" in sh("inventory", "count", f, "-n")
    sh("inventory", "count", f, "-y")
    sh("inventory", "count", f, "-y", code=1)
    assert js("report", "盘点")[0]["差异"] == "-3"
    g = tmp_path / "二.xlsx"
    sh("inventory", "count", g, "--export", "-y")
    wb = load_workbook(g)
    for r in range(2, wb.active.max_row + 1):
        wb.active.cell(r, col["实盘"], 1)
    wb.save(g)
    sh("inventory", "issue", "水晶头", "1", "--person", "张三", "-y")
    assert "变过" in sh("inventory", "count", g, "-y", code=1)


@pytest.mark.parametrize("kind", list(excel.KIND))
def test_every_template_reads_back(kind, sh, tmp_path):
    f = tmp_path / f"{kind}.xlsx"
    sh("adopt", kind, f, "--template", "-y")
    assert "没有数据" in sh("adopt", kind, f, "-n", code=2)


def test_project_json_and_device_handoff(sh, js, tmp_path):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"文件夹": "/w/广州_滨江", "数据": {"项目名称": "滨江", "所属公司": "甲公司"}, "资料": []}, ensure_ascii=False))
    sh("adopt", "项目", f, "-y")
    sh("adopt", "项目", f, "-y", code=1)
    sh("inventory", "add", "--line", "物品=录像机,数量=1,序列号=A1", "-y")
    sh("inventory", "add", "水晶头", "10", "-y")
    link = book(tmp_path / "d.xlsx", [["序列号", "设备编号"], ["A1", "SB-0001"]])
    sh("adopt", "设备编号", link, "-y")
    out = js("inventory", "issue", "--line", "物品=录像机,序列号=A1", "--line", "物品=水晶头,数量=4", "--project", "滨江", "-y")["单据"][0]["单号"]
    got = js("report", "交接")
    assert [(x["交接记录编号"], x["设备编号"], x["数量"]) for x in got] == [(f"{out}-1", "SB-0001", "1"), (f"{out}-2", "", "4")]
    assert js("show", "SB-0001")["序列号"] == "A1"


def test_read_refuses_unknown_files(tmp_path):
    (tmp_path / "x.xls").write_bytes(b"x")
    with pytest.raises(StockError, match="另存为"):
        excel.read(tmp_path / "x.xls")
