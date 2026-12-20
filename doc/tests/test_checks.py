"""分级检查、安全修复和 PDF 处理。"""
import io

import openpyxl
import pytest
from docx import Document
from pypdf import PdfReader, PdfWriter

from doc import DocError, checks, convert, library, quote, sheets


@pytest.fixture
def book(tmp_path):
    q = quote.empty(标题="x")
    quote.add(q, "料", 单位="件", 数量=2, 进价=100, 进项税率="13%")
    f = tmp_path / "报价单.xlsx"
    f.write_bytes(sheets.public(q))
    return f


def test_our_quote_has_nothing_blocking(book):
    assert checks.blocking(checks.run(book, outgoing=True)) == []


@pytest.mark.parametrize("cell, value, want", [("H7", 999, "公式和|手填|≠|不一致"), ("F7", "2", "文本")])
def test_wrong_numbers_block(book, cell, value, want):
    import re
    wb = openpyxl.load_workbook(book)
    wb.active[cell] = value
    wb.save(book)
    assert any(re.search(want, t) for t in checks.blocking(checks.run(book))), checks.run(book)


def test_wrong_words_block(tmp_path):
    d = Document()
    d.add_paragraph("合同总价为人民币壹万元整（¥12,000.00）。")
    d.save(tmp_path / "合同.docx")
    assert any("大写金额和数字不一致" in t for t in checks.blocking(checks.run(tmp_path / "合同.docx", "contract")))


def test_fix_only_touches_layout(tmp_path):
    wb = openpyxl.Workbook()
    for r in (["名称", "数量", "单价", "金额"], ["料", 2, 3, "=B2*C2"], ["件", 1, 4, "=B3*C3"]):
        wb.active.append(r)
    wb.active["A2"].font = openpyxl.styles.Font(name="楷体")
    wb.save(tmp_path / "a.xlsx")
    raw, _, done = checks.fix(tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(io.BytesIO(raw)).active
    assert ws["D2"].value == "=B2*C2" and ws["A2"].font.name != "楷体" and ws.freeze_panes == "A2" and len(done) >= 4
    d = Document()
    d.add_paragraph("一、概况").runs[0].bold = True
    d.add_paragraph("金额 100 元")
    d.save(tmp_path / "a.docx")
    raw, suffix, _ = checks.fix(tmp_path / "a.docx")
    (tmp_path / "b.docx").write_bytes(raw)
    assert library.plain(tmp_path / "b.docx") == library.plain(tmp_path / "a.docx")


def test_fix_refuses_to_lose_pictures(tmp_path):
    from PIL import Image as I
    from openpyxl.drawing.image import Image
    I.new("RGB", (9, 9)).save(tmp_path / "p.png")
    wb = openpyxl.Workbook()
    wb.active.add_image(Image(str(tmp_path / "p.png")))
    wb.save(tmp_path / "a.xlsx")
    with pytest.raises(DocError, match="会丢失"):
        checks.fix(tmp_path / "a.xlsx")


def test_broken_file_is_explained(tmp_path):
    (tmp_path / "a.docx").write_bytes(b"no")
    with pytest.raises(DocError, match="读不了"):
        checks.run(tmp_path / "a.docx")


@pytest.fixture
def pdf(tmp_path):
    from PIL import Image
    Image.effect_noise((1600, 2200), 60).convert("RGB").save(tmp_path / "p.png")
    f = tmp_path / "三页.pdf"
    f.write_bytes(convert.images([tmp_path / "p.png"] * 3))
    return f


def pages(raw):
    return len(PdfReader(io.BytesIO(raw)).pages)


def test_pdf_tools(pdf, tmp_path):
    one = lambda *a, **k: convert.run(*a, **k)[0][1]
    assert pages(one("合并", [pdf, tmp_path / "p.png"])) == 4
    assert [p.name for p, _ in convert.run("拆分", [pdf])] == ["三页_1.pdf", "三页_2.pdf", "三页_3.pdf"]
    assert [pages(b) for _, b in convert.run("拆分", [pdf], pages="1-2,3")] == [2, 1]
    assert pages(one("提取", [pdf], pages="2-")) == 2
    assert "仅供核对" in PdfReader(io.BytesIO(one("水印", [pdf], text="仅供核对"))).pages[0].extract_text()
    assert len(one("压缩", [pdf], quality=30)) < pdf.stat().st_size
    assert len(convert.run("取图", [pdf])) == 3
    for bad in ("4", "0", "2-1", "x"):
        with pytest.raises(DocError, match="页码"):
            convert.run("提取", [pdf], pages=bad)
    with pytest.raises(DocError, match="一次处理一个"):
        convert.run("拆分", [pdf, pdf])


def test_encrypted_pdf(pdf, tmp_path):
    w = PdfWriter(clone_from=str(pdf))
    w.encrypt("秘密")
    w.write(tmp_path / "e.pdf")
    with pytest.raises(DocError, match="有密码"):
        convert.run("拆分", [tmp_path / "e.pdf"])
    assert len(convert.run("拆分", [tmp_path / "e.pdf"], password="秘密")) == 3


def test_excel_is_opened_the_way_that_works():
    """Excel 16.105 对 open POSIX file 没有反应，定稿会等 20 秒再失败；真打开见 test_office.py。"""
    from doc import convert
    text = convert.SCRIPT.read_text()
    assert 'open="open workbook workbook file name inPath"' in text and text.count("open POSIX file inPath") == 1


def test_subtotal_code_is_not_a_hardcoded_number(tmp_path):
    from openpyxl import Workbook

    from doc import checks
    wb = Workbook()
    for r in (["名称", "金额"], ["a", 1.5], ["b", 2.5], ["合计", "=SUBTOTAL(9,B2:B3)"], ["加价", "=B4*1.37"]):
        wb.active.append(r)
    wb.save(tmp_path / "a.xlsx")
    found = [t for _, t in checks.run(tmp_path / "a.xlsx", "general") if "写死" in t]
    assert len(found) == 1 and "1.37" in found[0]
