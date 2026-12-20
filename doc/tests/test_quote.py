"""报价：精度、归入、分摊、安装费、议价、方案、展开、合并和对外白名单。"""
import io
from decimal import Decimal as D

import openpyxl
import pytest

from doc import DocError, importer, merge, privacy, quote, sheets


@pytest.fixture
def q():
    q = quote.empty(标题="示例报价", 客户="示例客户", 项目="滨江大楼")
    quote.add(q, "摄像机", 品牌="甲牌", 规格型号="C1", 单位="台", 数量=10, 进价=500, 进项税率="13%", 供应商="秘密供应商")
    quote.add(q, "网线", 规格型号="六类", 单位="米", 数量=380, 进价=2, 进项税率="13%", 内部备注="老板亲戚")
    quote.add(q, "安装和布线", 单位="点", 数量=10, 进价="80.1234", 进项税率="3%")
    return q


def row(q, key, **kw):
    return next(r for r in quote.compute(q, **kw)["行"] if r["编号"] == key)


def write(data, path):
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("n, price, unit, total", [(380, 2, "2.30", "874.00"), (100, "0.30", "0.345", "34.50"), (1, "0.10", "0.115", "0.12"), (3, "0.01", "0.0115", "0.03"), (10000, "0.0123", "0.014145", "141.45")])
def test_unit_price_is_not_rounded_and_lines_round_to_cents(n, price, unit, total):
    q = quote.empty()
    quote.add(q, "料", 单位="件", 数量=n, 进价=price, 进项税率=0)
    got = quote.compute(q)
    assert (got["行"][0]["单价"], got["总价"]) == (D(unit), D(total))


def test_price_has_at_most_four_decimals():
    with pytest.raises(DocError, match="最多 4 位"):
        quote.add(quote.empty(), "料", 数量=1, 进价="0.12345")


def test_whole_yuan_is_optional_and_zero_is_serious(q):
    quote.add(q, "扎带", 单位="件", 数量=100, 进价="0.30")
    q["取整"] = "元"
    got = quote.compute(q)
    assert next(r for r in got["行"] if r["名称"] == "网线")["金额"] == 760
    assert any(g == "严重" and "变成 0" in t for g, t in got["提醒"])


def test_many_to_one_and_one_to_many(q):
    c, _ = quote.add(q, "支架", 单位="个", 数量=10, 进价=20, sale=False)
    quote.relate(q, c, [("L1", "")])
    assert row(q, "L1")["单价"] == D("598") and row(q, "L1")["成本"] == D("4624.78")
    quote.relate(q, c, [("L1", "3"), ("L2", "1")])
    assert row(q, "L1")["单价"] == D("592.25") and row(q, "L2")["单价"] == fine("2.4513")


def fine(x):
    return D(x)


def test_internal_only_costs_count_but_never_show(q):
    before = quote.compute(q)
    quote.add(q, "差旅", 单位="项", 数量=1, 进价=300, 系数=0, sale=False)
    got = quote.compute(q)
    assert got["总价"] == before["总价"] and got["成本"] == before["成本"] + 300
    assert "差旅" not in str(quote.public(q))


def test_shared_fee_goes_into_open_prices(q):
    quote.edit(q, "L2", 单价="3")
    c, _ = quote.add(q, "运费", 单位="项", 数量=1, 进价=100, 系数=1, sale=False)
    before = quote.compute(q)["总价"]
    quote.relate(q, c, [], "金额")
    got = quote.compute(q)
    assert abs(got["总价"] - before - 100) <= D("0.05") and row(q, "L2")["单价"] == 3


def test_install_ways_and_mixed_units(q):
    quote.remove(q, "L3")
    for how, want in (("比例=10%", "662.40"), ("按台=50/台", "500"), ("按台=50/台;2/米", "1260"), ("固定=3000", "3000")):
        q["安装"] = how
        assert next(r for r in quote.compute(q)["行"] if r["自动"])["金额"] == D(want), how
    q["安装"] = "按台=50"
    with pytest.raises(DocError, match="几种单位"):
        quote.compute(q)
    for bad in ("按台=50/个", "按台=50/台;60/台", "固定=-1", "比例="):
        q["安装"] = bad
        with pytest.raises(DocError):
            quote.compute(q)
    q["安装"] = "含价"
    assert not any(r["自动"] for r in quote.compute(q)["行"]) and "已含安装" in quote.public(q)["说明"][-1]


def test_tax_modes(q):
    for mode in quote.MODE:
        q["计税"] = mode
        got = quote.compute(q)
        assert got["未税合计"] + got["税额合计"] == got["总价"] and [t["税率"] for t in got["税"]] == [D("0.13"), D("0.09")]
    q["计税"] = "未税"
    assert row(q, "L2")["单价"] == D("2.0354") and row(q, "L2")["金额"] == D("773.45")


@pytest.mark.parametrize("mode", quote.MODE)
@pytest.mark.parametrize("goal", ["7000", "6999.99", "8000.01"])
def test_target_total_keeps_locked_prices(q, mode, goal):
    q["计税"] = mode
    quote.edit(q, "L1", 单价="560")
    q["目标总价"] = goal
    got = quote.compute(q)
    assert row(q, "L1")["含税单价"] == 560
    assert got["总价"] == D(goal) or (mode == "未税" and abs(got["总价"] - D(goal)) <= D("0.02"))
    q["目标总价"] = "5600"
    with pytest.raises(DocError, match="不高于锁价"):
        quote.compute(q)


def test_discount_and_margin_warnings(q):
    q["折扣"] = "0.8"
    got = quote.compute(q)
    assert row(q, "L1")["单价"] == D("460") and any("低于成本" in t for _, t in got["提醒"]) and got["毛利"] < 0
    q["折扣"] = "1.2"
    with pytest.raises(DocError):
        quote.compute(q)


def test_unknown_cost_is_never_a_complete_margin(q):
    quote.add(q, "新料", 单位="件", 数量=1, 单价=10)
    got = quote.compute(q)
    assert got["总价"] is not None and got["成本"] is None and got["毛利率"] is None and got["底价"] is None


def test_plans_and_expansion(q):
    quote.option(q, "乙牌方案", "C1", 品牌="乙牌", 规格型号="D2", 进价="400")
    assert row(q, "L1", plan="乙牌方案")["品牌"] == "乙牌" and quote.compute(q, "乙牌方案")["总价"] < quote.compute(q)["总价"] and q["成本项"][0]["品牌"] == "甲牌"
    c, _ = quote.add(q, "水晶头", 单位="个", 数量=20, 进价=1, sale=False)
    quote.relate(q, c, [("L1", "")])
    got = {r["物品"]: r for r in quote.expand(q, "3", "乙牌方案")}
    assert got["摄像机"]["数量"] == "30" and got["摄像机"]["品牌"] == "乙牌" and got["水晶头"]["数量"] == "60" and "安装和布线" not in got
    assert all("价" not in k for r in got.values() for k in r)
    quote.edit(q, "L1", 数量=5)
    assert {r["物品"]: r["数量"] for r in quote.expand(q)}["水晶头"] == "10"


def test_public_sheet_holds_no_inside_information(q):
    quote.option(q, "备选", "C1", 供应商="另一家", 进价="423.5")
    inside = privacy.secrets(q)
    assert "秘密供应商" in inside["文字"] and D("80.1234") in inside["数"]
    for mode in quote.MODE:
        for shape in quote.STRUCTURE:
            data = sheets.public(q | {"计税": mode, "结构": shape})
            assert privacy.scan(data, ".xlsx", inside) == [], (mode, shape)
    bad = privacy.scan(sheets.internal(q), ".xlsx", inside)
    assert any("内部用语" in t for _, t in bad) and any("秘密供应商" in t for _, t in bad) and any("内部进价" in t for _, t in bad)


def test_scan_sees_what_the_page_hides(q, tmp_path):
    from openpyxl.comments import Comment
    wb = openpyxl.load_workbook(io.BytesIO(sheets.public(q)))
    ws = wb.active
    ws.row_dimensions[7].hidden = True
    ws.column_dimensions["I"].hidden = True
    ws["B8"].comment = Comment("压到八折", "某某")
    ws["B10"].hyperlink = "file:///Users/x/a.xlsx"
    wb.create_sheet("备用").sheet_state = "hidden"
    wb.properties.creator = "某某"
    wb.save(tmp_path / "x.xlsx")
    text = "；".join(t for _, t in privacy.scan(tmp_path / "x.xlsx"))
    for want in ("第 7 行隐藏", "I 列隐藏", "批注", "本机文件", "隐藏的工作表", "作者"):
        assert want in text


def test_internal_sheet_round_trips(q, tmp_path):
    q["成本项"][1]["停用"] = True
    f = write(sheets.internal(q), tmp_path / "底价.xlsx")
    assert sheets.read_internal(f, q) == q


def edited(data, path, sheet, **cells):
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws = wb[sheet] if sheet else wb.active
    for k, v in cells.items():
        ws[k] = v
    wb.save(path)
    return path


def at(data, sheet, name):
    ws = openpyxl.load_workbook(io.BytesIO(data))[sheet]
    return next(c.row for r in ws.iter_rows() for c in r if c.value == name)


def test_three_way_merge_keeps_private_costs(q, tmp_path):
    inside, outside = sheets.internal(q), sheets.public(q)
    a, b = at(inside, "成本", "摄像机"), at(outside, "报价单", "网线")
    mine = sheets.read_internal(edited(inside, tmp_path / "i.xlsx", "成本", **{f"H{a}": 480.5}), q)
    theirs = edited(outside, tmp_path / "o.xlsx", "报价单", **{f"F{b}": 400, f"G{b}": 2.2})
    out, conflicts, _ = merge.merge(q, mine, theirs)
    assert not conflicts
    assert out["成本项"][0]["进价"] == "480.5" and (out["报价项"][1]["数量"], out["报价项"][1]["单价"]) == ("400", "2.2")
    assert out["成本项"][1]["数量"] == "400" and out["成本项"][1]["备注"] == "老板亲戚"


def test_merge_conflict_blocks_until_a_side_is_chosen(q, tmp_path):
    inside, outside = sheets.internal(q), sheets.public(q)
    a, b = at(inside, "对外", "网线"), at(outside, "报价单", "网线")
    mine = sheets.read_internal(edited(inside, tmp_path / "i.xlsx", "对外", **{f"G{a}": 390}), q)
    theirs = edited(outside, tmp_path / "o.xlsx", "报价单", **{f"F{b}": 400})
    _, conflicts, _ = merge.merge(q, mine, theirs)
    assert [c["项"] for c in conflicts] == ["L2.数量"]
    assert merge.merge(q, mine, theirs, {"L2.数量": "对外"})[0]["报价项"][1]["数量"] == "400"
    assert merge.merge(q, mine, theirs, prefer="内部")[0]["报价项"][1]["数量"] == "390"
    with pytest.raises(DocError, match="没有这处冲突"):
        merge.merge(q, mine, theirs, {"L9.数量": "对外", "L2.数量": "对外"})


def test_merge_added_and_removed_lines(q, tmp_path):
    wb = openpyxl.load_workbook(io.BytesIO(sheets.public(q)))
    ws = wb.active
    r = at(sheets.public(q), "报价单", "网线")
    for c, v in zip("BCDEFG", ["录像机", "", "N8", "台", 1, 1200]):
        ws[f"{c}{r}"] = v
    wb.save(tmp_path / "o.xlsx")
    out, conflicts, notes = merge.merge(q, None, tmp_path / "o.xlsx")
    assert not conflicts and [x["名称"] for x in out["报价项"]] == ["摄像机", "安装和布线", "录像机"]
    assert next(c for c in out["成本项"] if c["名称"] == "网线")["停用"] and out["成本项"][1]["备注"] == "老板亲戚"
    assert quote.compute(out)["成本"] is None and any("进价还没有填" in n for n in notes)


def test_compare(q):
    import copy
    b = copy.deepcopy(q)
    quote.edit(b, "L1", 单价="600")
    quote.remove(b, "L2")
    got = quote.compare(q, b)
    assert {x["项"] for x in got["明细"]} == {"摄像机", "网线"} and got["总价"][0] != got["总价"][1]


def test_reading_customer_lists(tmp_path):
    from docx import Document
    head = ["序号", "设备名称", "规格型号", "单位", "数量", "单价（元）", "金额"]
    body = [["一", "监控系统", "", "", "", "", ""], [1, "摄像机", "400 万", "台", "12台", "100", "1200"], [2, "硬盘", "8T", "块", "约两块", "", ""], ["", "小计", "", "", "", "", "1200"], ["合计", "", "", "", "", "", "1200"]]
    wb = openpyxl.Workbook()
    for r in (["某某采购清单"], head, *body):
        wb.active.append(r)
    wb.save(tmp_path / "a.xlsx")
    d = Document()
    t = d.add_table(0, 7)
    for r in (head, *body):
        for c, v in zip(t.add_row().cells, r):
            c.text = str(v)
    d.save(tmp_path / "a.docx")
    for name in ("a.xlsx", "a.docx"):
        got = importer.read(tmp_path / name)
        assert [(r["名称"], r["分项"], r["数量"], r["单位"]) for r in got.rows] == [("摄像机", "监控系统", "12", "台"), ("硬盘", "监控系统", "", "块")], name
        assert any("约两块" in n for n in got.notes) and not got.check


def test_reading_a_text_pdf_is_marked_for_checking(tmp_path):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    c = canvas.Canvas(str(tmp_path / "a.pdf"))
    c.setFont("STSong-Light", 10)
    for y, r in enumerate((["序号", "名称", "规格型号", "单位", "数量"], ["1", "摄像机", "C400", "台", "12"], ["2", "交换机", "S24", "台", "3"])):
        for x, v in zip((50, 100, 250, 380, 450), r):
            c.drawString(x, 750 - 20 * y, v)
    c.save()
    got = importer.read(tmp_path / "a.pdf")
    assert got.check and [(r["名称"], r["规格型号"], r["数量"]) for r in got.rows] == [("摄像机", "C400", "12"), ("交换机", "S24", "3")]
    q = quote.empty()
    importer.into(q, got, {}, "参考")
    assert q["待核对"] == ["L1", "L2"] and any(g == "严重" and "没核对" in t for g, t in quote.compute(q)["提醒"])


def test_stock_json(tmp_path):
    """形状照 stock/pricing.py 的 estimate 写的合成数据。"""
    import json
    f = tmp_path / "calc.json"
    f.write_text(json.dumps({"明细": [{"编号": "W1", "名称": "网线", "规格型号": "六类", "单位": "米", "数量": "380", "成本单价": "2.00", "税率": "未知", "成本": "760.00", "系数": "1.15", "报价单价": "2.30", "报价": "874.00", "依据": "手工填写"},
                                      {"编号": "Z1", "名称": "扎带", "规格型号": "", "单位": "件", "数量": "100", "成本单价": "0.30", "税率": "13%", "成本": "30.00", "系数": "1.15", "报价单价": "0.345", "报价": "34.50", "依据": "手工填写"}],
                             "取整": "分", "安装费方式": "单位=2/米", "价格未知": [], "完整": True, "底价单数据": {}}, ensure_ascii=False))
    q = quote.empty()
    importer.into(q, importer.read(f), {})
    got = quote.compute(q)
    assert got["总价"] == D("1668.50") and q["安装"] == "按台=2/米" and any("进项税率未知" in t for _, t in got["提醒"])


def test_cost_total_adds_rounded_lines():
    """成本也是逐条到分再相加：先加后取整会和底价单的合计差一分。"""
    q = quote.empty()
    for name, n, price in (("摄像机", "10", "500"), ("网线", "380", "2"), ("扎带", "100", "0.30")):
        quote.add(q, name, 数量=n, 进价=price, 进项税率="13%", 税率="13%", 单位="件")
    got = quote.compute(q)
    assert [str(r["成本"]) for r in got["行"]] == ["4424.78", "672.57", "26.55"] and str(got["成本"]) == "5123.90"
