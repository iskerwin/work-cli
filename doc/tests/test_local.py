from pathlib import Path

import openpyxl
import pytest
from docx import Document
from openpyxl.styles import Font

from doc import library


@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def data(f, count=2, rows=1):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["名称", "规格型号", "单位", "数量", "含税单价"])
    for n in range(rows):
        ws.append(["烟感", "A" + str(n), "台", count, 15.25])
    wb.save(f)


def contract():
    doc = Document()
    doc.add_paragraph("合同编号：HT-TEST")
    doc.add_paragraph("项目名称：演示大楼")
    doc.add_paragraph("乙方负责安装、调试和培训，移交使用手册。")
    doc.add_paragraph("验收付款金额：5000 元")
    t = doc.add_table(rows=2, cols=5)
    for r, row in zip(t.rows, [["名称", "规格型号", "单位", "数量", "含税单价"], ["烟感", "A0", "台", "2", "15.25"]]):
        for c, v in zip(r.cells, row):
            c.text = v
    doc.save("合同.docx")


def test_local_contract(here, run, js):
    contract()
    data("清单.xlsx")
    before = Path("合同.docx").read_bytes()
    assert js("extract", "信息", "合同.docx")["结果"][0]["值"] == "HT-TEST"
    assert js("extract", "培训", "合同.docx")["结果"][0]["来源"].endswith("第 3 段")
    assert "重复" in run("format", "验收单", "合同.docx", "--attach", "清单.xlsx", "-n")
    assert not Path("合同_验收单.docx").exists()
    got = js("format", "验收资料", "合同.docx", "-y")
    assert len(got["结果"][0]["文件"]) == 4
    doc = Document("合同_验收单.docx")
    assert doc.tables[0].rows[1].cells[5].text == "2"
    assert not doc.tables[0].rows[1].cells[6].text
    assert not doc.tables[0].rows[1].cells[7].text
    text = str(library.plain(Path("合同_验收单.docx")))
    assert "HT-TEST" in text and "15.25" not in text and "5000" not in text
    assert "未变" in run("info", "合同_验收单.docx")
    assert Path("合同.docx").read_bytes() == before
    assert js("compare", "合同.docx", "清单.xlsx")["差异"] == 0
    data("盘点.xlsx", 3)
    assert js("compare", "合同.docx", "盘点.xlsx", code=1)["差异"] == 1
    assert "差异" in run("format", "验收单", "合同.docx", "--attach", "盘点.xlsx", "-n", code=2)


@pytest.mark.parametrize("qty", [1, 10, 50, 100])
def test_quote(here, run, qty):
    data("清单.xlsx", rows=qty)
    run("format", "报价单", "清单.xlsx", "-y")
    wb = openpyxl.load_workbook("清单_报价单.xlsx", data_only=True)
    assert 30.5 * qty in [c.value for c in wb.active["H"]]
    assert not any("其中增值税" in str(c.value) for c in wb.active["A"])
    assert "已存在" in run("format", "报价单", "清单.xlsx", "-y", code=2)


def test_versions(here, run, js):
    got = js("template", "edit", "报价单", "-y")
    f = Path(got["文件"][0])
    wb = openpyxl.load_workbook(f)
    wb.active["A1"].font = Font(name="宋体", bold=True, size=21)
    wb.save(f)
    run("template", "save", "报价单", "-y")
    data("清单.xlsx")
    run("format", "报价单", "清单.xlsx", "-o", "out/", "-y")
    assert openpyxl.load_workbook("out/清单_报价单.xlsx").active["A1"].font.sz == 21
    run("template", "reset", "报价单", "-y")
    assert "通用" in run("new", "报价单", "-n")
    run("template", "rollback", "报价单", "--version", "1", "-y")
    assert "v1" in run("new", "报价单", "-n")
    run("template", "save", "报价单", "清单.xlsx", "-y", code=2)
    assert js("template", "history", "报价单")["当前"] == 1


def test_no_config(here, run, js, monkeypatch):
    monkeypatch.delenv("DOC_WORK")
    assert "验收单" in js("capabilities")["模板"]
    assert "实收数量" in js("show", "验收单", "--schema")["留空"]
    for name in ("报价单", "购销合同", "验收单", "会议纪要"):
        run("new", name, "-y")
    data("表.xlsx")
    wb = openpyxl.load_workbook("表.xlsx")
    wb.active["F1"], wb.active["F2"] = "进价", 3
    wb.save("表.xlsx")
    run("format", "报价单", "表.xlsx", "-n", code=2)
    run("format", "报价单", "表.xlsx", "--map", "单价=含税单价", "-y")
    assert 3 not in [c.value for row in openpyxl.load_workbook("表_报价单.xlsx").active.rows for c in row]


def test_preview_and_sheet_completion(here, run):
    data("清单.xlsx")
    assert run("_sheets", "清单.xlsx").strip() == "Sheet"
    run("template", "preview", "验收单", "-o", "样表.docx", "-y")
    assert Document("样表.docx").tables[0].rows[0].cells[5].text == "合同数量"
    Path("坏文件.docx").write_bytes(b"bad")
    assert "无法读取" in run("extract", "验收", "坏文件.docx", code=2)
