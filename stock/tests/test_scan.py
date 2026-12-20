"""识别：本机抽取 → 待确认 → 入账；外部模型要单独确认，测试只接假命令。"""
import json
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest
from conftest import with_audit
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFont

from stock import scan


@pytest.fixture(autouse=True)
def _base(sh):
    for c in (["config", "company", "甲公司"], ["config", "location", "主仓"], ["supplier", "add", "供应商一"], ["item", "add", "水晶头", "--set", "单位=个"], ["item", "add", "网线", "--set", "单位=米,管理=分段", "--pack", "箱=305"]):
        sh(*c, "-y")


@pytest.fixture
def docx(tmp_path):
    def make(name, paragraphs, rows):
        w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        p = lambda t: f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>"
        table = "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in r) + "</w:tr>" for r in rows) + "</w:tbl>"
        with zipfile.ZipFile(tmp_path / name, "w") as z:
            z.writestr("word/document.xml", f"<w:document {w}><w:body>{''.join(map(p, paragraphs))}{table}</w:body></w:document>")
        return tmp_path / name
    return make


def test_excel_order_then_word_delivery(sh, js, docx, tmp_path):
    wb = Workbook()
    for r in (["供应商一 采购单"], ["日期：2026-12-01"], ["品名", "数量", "单位", "单价"], ["水晶头", 100, "个", 0.5], ["网线", 2, "箱", 600]):
        wb.active.append(r)
    wb.save(tmp_path / "po.xlsx")
    code = js("scan", "add", tmp_path / "po.xlsx", "--kind", "采购", "-y")["单据"][0]["单号"]
    assert js("list", "采购") == [] and "识别待确认" in sh("report")
    assert "已识别过" in sh("scan", "add", tmp_path / "po.xlsx", "-y", code=1)
    po = js("scan", "confirm", code, "-y")["单据"][0]["单号"]
    assert js("list", "采购")[0]["应付"] == "1250.00"
    sh("scan", "confirm", code, "-y", code=1)
    note = docx("送货单.docx", ["供应商一送货单", "单号：SH-20261202"], [["名称", "数量", "单位"], ["水晶头", "60", "个"], ["合计", "60", ""]])
    code = js("scan", "add", note, "--order", po, "-y")["单据"][0]["单号"]
    assert js("show", code)["种类"] == "送货单"
    got = js("scan", "confirm", code, "-y")["单据"][0]["单号"]
    assert js("list", "采购")[0]["交付"] == "部分收货" and js("show", got)["附件"][0]["路径"] == str(note.resolve())
    sh("undo", got, "-y")
    assert js("show", code)["状态"] == "待确认"
    with_audit()


@pytest.mark.parametrize("kind, text, codes, want", [
    ("发票", "电子发票 发票号码：24442000000012345678 开票日期：2026年12月02日 销售方 供应商一 价税合计（小写）¥1,250.00 税额：143.81", [], {"发票号": "24442000000012345678", "金额": "1250.00", "税额": "143.81", "日期": "2026-12-02", "供应商": "供应商一"}),
    ("发票", "看不清", ["01,32,,24442000000012345678,99.50,20261203,,1234"], {"发票号": "24442000000012345678", "金额": "99.50", "日期": "2026-12-03"}),
    ("发票", "看不清", ["01,10,044001900111,12345678,88.50,20201203,123"], {"发票号": "12345678", "日期": "2020-12-03"}),
    ("付款凭证", "转账成功 收款人 供应商一 金额 ¥6,000.00 流水号：202612020001 2026-12-02", [], {"金额": "6000.00", "流水号": "202612020001", "日期": "2026-12-02", "供应商": "供应商一"})])
def test_extract(kind, text, codes, want):
    assert scan.extract(kind, {"text": text, "codes": codes, "rows": []}, ["供应商一"]) == want
    assert text == "看不清" or scan.guess(text) == kind


def test_confirm_payment_with_fix(sh, js, docx):
    po = js("purchase", "add", "水晶头", "100", "--price", "1", "--supplier", "供应商一", "-y")["单据"][0]["单号"]
    f = docx("回单.docx", ["电子回单 付款凭证", "金额：¥90.00 流水号：X1234567", "2026-12-02"], [])
    code = js("scan", "add", f, "-y")["单据"][0]["单号"]
    sh("scan", "confirm", code, "--order", po, "--set", "金额=100", "-y")
    row = js("report", "付款")[0]
    assert (row["金额"], row["流水号"], row["日期"]) == ("100.00", "X1234567", "2026-12-02")


def test_ignore_keeps_original(sh, js, docx):
    f = docx("a.docx", ["报价"], [])
    code = js("scan", "add", f, "-y")["单据"][0]["单号"]
    sh("scan", "ignore", code, "-y")
    assert f.is_file() and js("show", code)["状态"] == "已忽略"


def test_nothing_is_sent_without_explicit_permission(sh, js, docx, tmp_path, monkeypatch):
    f, log = docx("a.docx", ["报价"], []), tmp_path / "sent"
    fake = tmp_path / "fake.py"
    fake.write_text(f"import json,sys\nx=json.load(sys.stdin)\nopen({str(log)!r},'a').write(x['model'])\nprint(json.dumps({{'供应商':'供应商一','日期':'2026-12-01','明细':[{{'物品':'水晶头','单价':'0.4'}}]}}))\n")
    assert "测试中不能" in sh("scan", "add", f, "--model", "claude", "--allow-send", "-y", code=2)
    monkeypatch.setenv("STOCK_VISION_CMD", f"{sys.executable} {fake}")
    sh("scan", "add", f, "--model", "claude", "-y", code=3)
    sh("scan", "add", f, "--model", "claude", "--allow-send", "-n")
    assert not log.exists()
    code = js("scan", "add", f, "--model", "claude", "--allow-send", "-y")["单据"][0]["单号"]
    assert log.read_text() == "claude"
    sh("scan", "confirm", code, "-y")
    assert js("price", "compare", "水晶头")["最近有效价"] == "0.40"


def test_bad_files(sh, tmp_path):
    for name in ("a.docx", "a.pdf", "a.txt"):
        (tmp_path / name).write_bytes(b"bad")
        sh("scan", "add", tmp_path / name, "-y", code=2)
    with zipfile.ZipFile(tmp_path / "x.docx", "w") as z:
        z.writestr("word/document.xml", "<!DOCTYPE x [<!ENTITY a 'b'>]><x>&a;</x>")
    assert "不允许" in sh("scan", "add", tmp_path / "x.docx", "-y", code=2)


def test_label_html_is_escaped(sh, js, tmp_path):
    sh("item", "add", "<script>x</script>", "--set", "单位=个", "-y")
    sh("item", "label", "水晶头", "<script>x</script>", "--out", tmp_path / "l.html", "-y")
    text = (tmp_path / "l.html").read_text()
    assert text.count("<svg") == 2 and "<script>" not in text


def test_photo_codes_and_text(sh, js, tmp_path, monkeypatch):
    """真正的本机识别。编译要半分钟，结果按源码指纹留在系统临时目录，改了源码才重编。"""
    monkeypatch.setenv("STOCK_OCR_CACHE", str(Path(tempfile.gettempdir()) / "stock-test-ocr"))
    if not scan.ocr_binary():
        pytest.skip("没有 macOS Vision 或 swiftc")
    code = js("show", "水晶头")["编号"]
    sh("item", "label", "水晶头", "--out", tmp_path / "q.png", "-y")
    assert js("scan", "code", tmp_path / "q.png")["编号"] == code
    im = Image.new("RGB", (1400, 500), "white")
    font = ImageFont.truetype("/System/Library/Fonts/Hiragino Sans GB.ttc", 48)
    ImageDraw.Draw(im).multiline_text((40, 40), "转账成功\n金额 ¥6,000.00\n流水号：202612020001\n2026-12-02", fill="black", font=font, spacing=30)
    im.save(tmp_path / "pay.png")
    im.save(tmp_path / "pay.pdf")
    for f in ("pay.png", "pay.pdf"):  # PDF 是扫描件，没有文字层
        got = js("scan", "add", tmp_path / f, "-n")
        assert "付款凭证" in got["内容"][0] and "Vision" in got["内容"][0]
        assert "  金额：6000.00" in got["内容"] and "  流水号：202612020001" in got["内容"], got
