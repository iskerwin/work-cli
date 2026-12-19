"""真的打开 Word、Excel，真的编译和运行识别程序：DOC_OFFICE_TESTS=1 uv run pytest tests/test_office.py"""
import subprocess
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import openpyxl
import pytest
from docx import Document
from pypdf import PdfReader
from test_flow import folder, made, sample  # noqa: F401

from doc import checks, convert, importer, library, ocr

pytestmark = pytest.mark.office


def pdf_text(path):
    return "".join(p.extract_text() for p in PdfReader(path).pages).replace(" ", "")


def cells(path):
    return [c.value for ws in openpyxl.load_workbook(path, data_only=True).worksheets for r in ws.iter_rows() for c in r]


def test_final_quote_matches_excel(folder, run, js):  # noqa: F811
    """半分、四位进价、多税率：Excel 重算后的数和 doc 算的一分不差。"""
    items = ["名称=网线,单位=米,数量=380,进价=2,进项税率=13%", "名称=扎带,单位=件,数量=100,进价=0.30,进项税率=13%", "名称=垫片,单位=个,数量=1,进价=0.10,进项税率=13%",
             "名称=螺丝,单位=个,数量=7,进价=0.1235,进项税率=13%", "名称=调试,单位=项,数量=1,进价=100,进项税率=6%,税率=9%"]
    got = js("quote", "new", "精度报价", "--project", "滨江大楼", "--customer", "示例物业有限公司", *[a for i in items for a in ("--item", i)], "-y")
    lines = {r["名称"]: f"{Decimal(r['金额']):.2f}" for r in js("quote", "show", got["编号"])["行"]}
    assert (lines["网线"], lines["扎带"], lines["垫片"]) == ("874.00", "34.50", "0.12")
    run("finalize", got["编号"], "-y")
    values = cells(folder / "精度报价_报价单_v1_定稿.xlsx")
    total = Decimal(got["总价"])
    assert any(isinstance(v, (int, float)) and Decimal(str(round(v, 6))) == total for v in values), (total, values)
    assert f"{total:,.2f}" in pdf_text(folder / "精度报价_报价单_v1_定稿.pdf")
    run("finalize", got["编号"], "--kind", "底价", "-y")
    inner = next((folder / "内部资料").glob("*定稿*.xlsx"))
    assert any(isinstance(v, (int, float)) and Decimal(str(round(v, 6))) == total for v in cells(inner))
    cost = Decimal(js("quote", "show", got["编号"])["成本"])
    assert any(isinstance(v, (int, float)) and Decimal(str(round(v, 6))) == cost for v in cells(inner)), cost
    assert not [f for f in folder.glob("*底价*")]


def test_two_conversions_at_once(made, folder):  # noqa: F811
    """两个转换同时用 Excel：各开各的副本，互不影响，也不留下打开的工作簿。"""
    raw = (folder / "监控报价_报价单_草稿.xlsx").read_bytes()
    with ThreadPoolExecutor(2) as pool:
        got = list(pool.map(lambda to: convert.office_bytes(raw, ".xlsx", to), (".pdf", ".xlsx")))
    assert got[0].startswith(b"%PDF") and got[1].startswith(b"PK")
    left = subprocess.run(["osascript", "-e", 'tell application "Microsoft Excel" to get name of every workbook'], capture_output=True, text=True, check=True).stdout
    assert "convert-" not in left and "out-" not in left


def test_concurrent_exports_never_replace_each_other(made, folder, tmp_path):  # noqa: F811
    source = folder / "监控报价_报价单_草稿.xlsx"
    target = tmp_path / "同名.pdf"
    def export(_):
        return subprocess.run(["zsh", str(convert.SCRIPT), str(source), str(target)],
                              capture_output=True, text=True)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(export, range(2)))
    assert sorted(r.returncode for r in results) == [0, 2], results
    assert any("already exists" in r.stderr for r in results)
    assert target.read_bytes().startswith(b"%PDF")


def test_sample_is_recalculated(made, folder, run, tmp_path):  # noqa: F811
    run("finalize", made, "--sample", sample(tmp_path / "样表.xlsx"), "-y")
    f = next(folder.glob("*定稿*.xlsx"))
    assert 6624 in cells(f) and "6624" in pdf_text(f.with_suffix(".pdf")).replace(",", "")


def test_final_contract(made, folder, run, js):  # noqa: F811
    got = js("contract", "new", "设备购销", "--quote", made, "-y")
    assert "没填" in run("finalize", got["编号"], "-y", code=2)  # 还有空，不能定稿
    fill = [a for k in got["要填"] for a in ("--fill", f"{k}=1")]
    run("contract", "edit", got["编号"], *fill, "-y")
    draft = next(folder.glob("*合同_草稿.docx"))
    left = [t for g, t in checks.run(draft, "contract") if g == "严重"]
    if left:
        pytest.fail(f"填完还有严重问题：{left}")
    run("finalize", got["编号"], "-y")
    assert {p.suffix for p in folder.glob("*合同*定稿*")} == {".docx", ".pdf"}
    assert "6,624.00" in pdf_text(next(folder.glob("*合同*定稿*.pdf")))


def test_old_doc_to_docx(run, tmp_path):
    d = Document()
    d.add_paragraph("旧格式通知")
    d.save(tmp_path / "a.docx")
    subprocess.run(["textutil", "-convert", "doc", str(tmp_path / "a.docx"), "-output", str(tmp_path / "旧 文件.doc")], check=True)
    run("convert", tmp_path / "旧 文件.doc", tmp_path / "新.docx", "-y")
    assert "旧格式通知" in "".join(library.plain(tmp_path / "新.docx"))
    run("convert", tmp_path / "旧 文件.doc", "-y")
    assert "旧格式通知" in pdf_text(tmp_path / "旧 文件.pdf")


def picture(path):
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 30)
    img = Image.new("RGB", (1500, 420), "white")
    d = ImageDraw.Draw(img)
    for y, row in enumerate([["序号", "名称", "规格型号", "单位", "数量", "单价"], ["1", "摄像机", "DS-200", "台", "10", "575.00"], ["2", "交换机", "S24", "台", "2", "888.50"]]):
        for x, t in zip((40, 180, 480, 800, 960, 1180), row):
            d.text((x, 60 + y * 100), t, fill="black", font=font)
    img.save(path)
    return path


def test_screenshot_becomes_a_quote_to_confirm(run, js, tmp_path):
    f = picture(tmp_path / "截图.png")
    assert "摄像机" in ocr.text(f)
    rows = importer.read(f).rows
    assert [(r["名称"], r["数量"]) for r in rows] == [("摄像机", "10"), ("交换机", "2")]
    got = js("quote", "new", "截图报价", "--from", f, "-y")
    q = js("quote", "show", got["编号"])["模型"]
    assert q["待核对"] and "核对" in run("finalize", got["编号"], "--no-pdf", "-y", code=2)


def test_scanned_pdf_text(run, tmp_path):
    f = picture(tmp_path / "a.png")
    run("convert", f, "--pdf", "图片转 PDF", "-o", tmp_path / "a.pdf", "-y")
    run("convert", tmp_path / "a.pdf", "--pdf", "识别", "-o", tmp_path / "a.txt", "-y")
    assert "888.50" in (tmp_path / "a.txt").read_text()


@pytest.mark.parametrize("structure, tax", [("简单", "含税"), ("分项", "未税"), ("多级", "并列"), ("多表", "含税"), ("多表", "并列"), ("多级", "未税")])
def test_every_layout_totals_the_same_in_excel(structure, tax, folder, run, js):  # noqa: F811
    got = js("quote", "new", "结构报价", "--project", "滨江大楼", "--customer", "示例物业有限公司", "--set", f"结构={structure}", "--set", f"计税={tax}", "--set", "安装=比例=10%",
             "--item", "名称=摄像机,单位=台,数量=7,进价=333.33,进项税率=13%,分项=设备、材料/监控", "--item", "名称=网线,单位=米,数量=381,进价=2.0123,进项税率=13%,分项=设备、材料/布线",
             "--item", "名称=平台服务,单位=年,数量=1,进价=1000,进项税率=6%,税率=6%,分项=软件、技术服务", "-y")
    run("finalize", got["编号"], "-y")
    f = next(folder.glob("*定稿*.xlsx"))
    total = Decimal(got["总价"])
    assert any(isinstance(v, (int, float)) and Decimal(str(round(v, 6))) == total for v in cells(f)), (total, [v for v in cells(f) if isinstance(v, (int, float))])
    assert f"{total:,.2f}" in pdf_text(f.with_suffix(".pdf"))
    assert len(openpyxl.load_workbook(f).sheetnames) == (3 + 1 if structure == "多表" else 1)  # 设备、软件、安装各一张，加汇总


@pytest.mark.parametrize("kind, source, formats", [("方案", ".docx", {".pdf"}), ("采购", ".xlsx", {".pdf"}), ("通知", ".docx", {".pdf"}), ("清单", ".xlsx", {".xlsx"}), ("验收", ".docx", {".docx", ".pdf"})])
def test_final_formats(kind, source, formats, run, tmp_path):
    f = tmp_path / f"样例{kind}{source}"
    if source == ".docx":
        d = Document()
        d.add_paragraph("样例内容")
        d.save(f)
    else:
        wb = openpyxl.Workbook()
        for r in (["序号", "名称", "单位", "数量"], [1, "烟感", "只", 2]):
            wb.active.append(r)
        wb.save(f)
    before = f.read_bytes()
    run("finalize", f, "--kind", kind, "-y")
    assert {p.suffix for p in tmp_path.glob("*定稿*")} == formats and f.read_bytes() == before
