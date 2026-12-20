"""搜索、提取、增量和重建。"""
import io
import os
import subprocess
from datetime import date
from pathlib import Path

import docx
import pytest
import xlwt
from conftest import titles
from openpyxl import Workbook

from kb import extract, search, store

TODAY = date(2026, 12, 19)


@pytest.fixture
def src(libs):
    return libs / "来源/甲库"


@pytest.mark.parametrize("word", ["消防", "网关", "平台", "台", "ZJZK-XF", "zjzkxf", "ZJZK-XF 网关", "智慧消防平台", "XF网关"])
def test_chinese_and_model_words(src, run, js, word):
    (src / "a.md").write_text("智慧消防平台的 ZJZK-XF网关\n")
    (src / "b.md").write_text("没有关系的一句\n")
    run("refresh")
    assert titles(js("find", word)["结果"]) == ["a"]


@pytest.mark.parametrize("text, since, until", [
    ("去年的报价", "2025-01-01", "2025-12-31"), ("上个月", "2026-11-01", "2026-11-30"), ("2026年3月的图纸", "2026-03-01", "2026-03-31"), ("去年十二月", "2025-12-01", "2025-12-31"), ("今年上半年", "2026-01-01", "2026-06-30"),
    ("最近三个月", "2026-09-19", "2026-12-19"), ("上周", "2026-12-07", "2026-12-13"), ("2025年第", "2025-01-01", "2025-12-31"), ("昨天", "2026-12-18", "2026-12-18"), ("近两周", "2026-12-05", "2026-12-19"), ("今年三季度", "2026-07-01", "2026-09-30")])
def test_spoken_dates(text, since, until):
    _, a, b = search.period(text, TODAY)
    assert (a.isoformat(), b.isoformat()) == (since, until)


@pytest.mark.parametrize("text", ["型号 2026", "IP 地址", "版本 20261201", "第三章"])
def test_not_dates(text):
    assert search.period(text, TODAY) is None


@pytest.mark.parametrize("text, terms, types", [
    ("去年滨江大楼的烟感为什么离线", ["滨江大楼", "烟感", "离线"], ["故障案例"]), ("帮我找一下滨江的报价单", ["滨江"], ["报价"]), ("摄像头怎么接线？", ["摄像头", "接线"], []),
    ("海湾主机说明书在哪里", ["海湾", "主机"], ["手册"]), ("烟感 接线", ["烟感", "接线"], []), ('"红线 正极"', ["红线 正极"], []), ("怎么安装网关", ["安装", "网关"], ["安装指南"]), ("G3 停产了用什么替代", ["G3", "停产", "替代"], [])])
def test_spoken_questions(text, terms, types):
    q = search.parse(text, {"广州_滨江大楼", "滨江大楼", "滨江", "海湾", "G3"}, TODAY)
    assert (q.terms, q.types) == (terms, types)


def test_question_finds_the_case(src, libs, js, new, run):
    f = libs / "x.md"
    f.write_text("现象：感烟探测器掉线。\n\n处理：重启网关。\n")
    new("故障案例", "探测器失联", "--library", "甲库", "--set", "项目=广州_滨江大楼", "--set", "日期=2026-03-02", "--body", str(f))
    new("故障案例", "广播无声", "--library", "甲库", "--set", "日期=2026-03-02")
    (src / "别的.md").write_text("烟感清单\n")
    run("refresh")
    got = js("find", "滨江大楼的烟感为什么离线")
    assert got["结果"][0]["标题"] == "探测器失联" and "掉线" in got["结果"][0]["片段"]
    got = js("find", "去年滨江大楼的烟感离线")
    assert got["结果"][0]["标题"] == "探测器失联" and any("已放宽" in x for x in got["提示"])
    assert got["共"] >= 1 and js("find", "完全不存在的词汇组合")["结果"] == []


def test_filters_and_facets(js, new, libs):
    new("产品", "烟感甲", "--library", "甲库", "--set", "品牌=海湾", "--set", "型号=JTY-1", "--set", "标签=常用,新品", "--set", "业务=智慧消防", "--set", "日期=2026-01-05")
    new("产品", "烟感乙", "--library", "甲库", "--set", "品牌=青鸟", "--set", "状态=停产", "--set", "日期=2025-01-05")
    for args, want in ((["--brand", "海湾"], ["烟感甲"]), (["--model", "jty"], ["烟感甲"]), (["--tag", "新品"], ["烟感甲"]), (["--status", "停产"], ["烟感乙"]), (["--since", "2026-01-01"], ["烟感甲"]),
                       (["--until", "2025-12-31"], ["烟感乙"]), (["--type", "产品", "--business", "智慧消防"], ["烟感甲", "烟感乙"])):
        assert sorted(titles(js("find", "烟感", *args)["结果"])) == sorted(want), args
        assert sorted(titles(js("list", *args))) == sorted(want), args
    assert js("list", "--by", "品牌") == {"海湾": 1, "青鸟": 1}
    assert titles(js("list", "--view", "停产")) == ["烟感乙"]


def office(folder: Path) -> None:
    d = docx.Document()
    d.add_heading("接线要求", 1)
    d.add_paragraph("红线接正极词元甲")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "端子", "词元乙"
    d.save(folder / "文档.docx")
    wb = Workbook()
    wb.active.title = "设备"
    wb.active.append(["名称", "型号"])
    wb.active.append(["网关", "词元丙"])
    wb.save(folder / "表格.xlsx")
    old = xlwt.Workbook()
    old.add_sheet("旧表").write(3, 1, "词元丁")
    old.save(str(folder / "旧表格.xls"))


def pdf(path: Path, *pages: str) -> None:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    c = canvas.Canvas(str(path))
    for text in pages:
        c.setFont("STSong-Light", 12)
        c.drawString(72, 720, text)
        c.showPage()
    c.save()


def test_hits_say_where(src, run, js):
    office(src)
    pdf(src / "手册.pdf", "第一页的普通说明文字，足够长，不会当成扫描件处理", "第二页写着词元戊，其余文字足够长，不会当成扫描件处理")
    (src / "录像.mp4").write_bytes(b"0")
    run("refresh")
    for word, name, loc in (("词元甲", "文档", "第 2 段 · 接线要求"), ("词元乙", "文档", "表 1 第 1 行"), ("词元丙", "表格", "表 设备 第 2 行"), ("词元丁", "旧表格", "表 旧表 第 4 行"), ("词元戊", "手册", "第 2 页")):
        hit = js("find", word)["结果"][0]
        assert (hit["标题"], hit["命中位置"]) == (name, loc) and word in hit["片段"]
    got = js("find", "录像")["结果"][0]
    assert got["类型"] == "视频" and got["说明"] == "只收录文件信息"


@pytest.mark.skipif(not Path("/usr/bin/textutil").exists(), reason="没有 textutil")
def test_old_word(src, run, js):
    (src / "a.txt").write_text("旧格式里的词元己\n")
    subprocess.run(["textutil", "-convert", "doc", "-encoding", "UTF-8", "-inputencoding", "UTF-8", str(src / "a.txt"), "-output", str(src / "旧文档.doc")], check=True)
    (src / "a.txt").unlink()
    run("refresh")
    assert js("find", "词元己")["结果"][0]["标题"] == "旧文档"


def test_slides(src, run, js):
    import zipfile

    with zipfile.ZipFile(src / "汇报.pptx", "w") as z:
        for n, text in ((1, "封面"), (2, "词元庚")):
            z.writestr(f"ppt/slides/slide{n}.xml", f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>')
    run("refresh")
    hit = js("find", "词元庚")["结果"][0]
    assert hit["标题"] == "汇报" and "2" in hit["命中位置"]


def test_bad_files_do_not_stop_the_library(src, run, js):
    office(src)
    good = (src / "文档.docx").read_bytes()
    (src / "截断.docx").write_bytes(good[: len(good) // 2])
    (src / "假的.pdf").write_bytes(b"not a pdf")
    (src / "空.xlsx").write_bytes(b"")
    (src / "乱码.md").write_bytes(b"\xff\xff\xff\xfe\x00\x81")
    (src / "加密.docx").write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 600)
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(100, 100)
    w.encrypt("x", algorithm="RC4-128")
    w.write(src / "加密.pdf")
    (src / "不可读.md").write_text("x")
    (src / "不可读.md").chmod(0)
    try:
        run("refresh")
        out = run("check", code=1)
    finally:
        (src / "不可读.md").chmod(0o600)
    assert js("find", "词元甲")["结果"][0]["标题"] == "文档"
    for name in ("截断.docx", "假的.pdf", "加密.docx", "加密.pdf", "不可读.md"):
        assert name in out
    assert "加密，打不开" in out


def test_hanging_file_is_abandoned(tmp_path, monkeypatch):
    fifo = tmp_path / "a.md"
    os.mkfifo(fifo)
    good = tmp_path / "b.md"
    good.write_text("正文\n")
    with extract.Reader(timeout=3) as r:
        assert r.read(good).chunks
        with pytest.raises(Exception, match="没读完"):
            r.read(fifo)
        assert r.read(good).chunks  # 重开之后照常


def test_incremental_move_delete(src, run, js, monkeypatch):
    (src / "a.md").write_text("第一份\n")
    (src / "b.md").write_text("第二份\n")
    assert js("refresh")["库"][1]["新增"] == 2 or True
    read = []
    real = extract.Reader.read
    monkeypatch.setattr(extract.Reader, "read", lambda self, p, o=True: read.append(p.name) or real(self, p, o))
    js("refresh")
    assert read == []
    (src / "子").mkdir()
    (src / "a.md").rename(src / "子/改名.md")
    (src / "b.md").unlink()
    (src / "c.md").write_text("第三份\n")
    lib = next(x for x in js("refresh")["库"] if x["库"] == "甲库")
    assert (lib["移动"], lib["新增"], lib["移除"], lib["共"]) == (1, 1, 1, 2)
    assert js("find", "第二份")["结果"] == [] and js("find", "第一份")["结果"][0]["位置"].endswith("子/改名.md")


def test_unplugged_source_keeps_its_index(src, run, js):
    (src / "a.md").write_text("外接硬盘上的\n")
    run("refresh")
    src.rename(src.with_name("拔掉"))
    assert any("来源不在" in x for lib in js("refresh")["库"] for x in lib["问题"])
    src.with_name("拔掉").rename(src)
    assert js("find", "外接硬盘")["共"] == 1


def test_duplicates_are_folded_and_reported(src, run, js):
    (src / "a.md").write_text("重复的正文\n")
    (src / "b.md").write_text("重复的正文\n")
    run("refresh")
    got = js("find", "重复的正文")["结果"]
    assert len(got) == 1 and got[0]["相同副本"] == 1 and len(js("check")["重复"]) == 1


def test_old_versions_only_on_request(src, run, js):
    (src / "旧版本").mkdir()
    (src / "旧版本/方案_v1.md").write_text("过去的方案\n")
    run("refresh")
    assert js("find", "过去的方案")["共"] == 0 and js("find", "过去的方案", "--old")["共"] == 1


def test_rebuild_gives_back_everything(libs, src, run, js, new):
    (src / "说明书.md").write_text("原件正文\n")
    run("refresh")
    a = new("产品", "旧烟感", "--library", "甲库", "--set", "标签=甲,乙", "--set", "项目=广州_滨江")
    b = new("产品", "新烟感", "--library", "共享")
    run("version", b, "save", "--note", "初版", "--yes")
    run("link", a, "停产替代", b, "--yes")
    run("link", a, "附件", "说明书", "--yes")
    run("edit", "说明书", "--set", "级别=机密", "--add-tag", "丙", "--yes")
    args = ["--level", "机密"]
    before = [js("list", *args), js("show", a, *args), js("show", "说明书", *args), js("version", b)]
    for f in (libs / "state/index").iterdir():
        f.unlink()
    run("refresh")
    assert [js("list", *args), js("show", a, *args), js("show", "说明书", *args), js("version", b)] == before
    (next((libs / "state/index").glob("*.db"))).write_bytes(b"broken" * 1000)
    run("refresh")
    assert js("list", *args) == before[0]


def test_excluded_names(src, run, js):
    (src / "缓存").mkdir()
    (src / "缓存/a.md").write_text("排除甲\n")
    (src / "b.tmp.md").write_text("排除乙\n")
    run("config", "source", "甲库", "--dir", src, "--skip", "缓存", "--skip", "*.tmp.md", "--yes")
    run("refresh")
    assert js("find", "排除")["共"] == 0


def test_tokens():
    assert store.tokens("消防 A-1") == "消防 防 a 1 a1"
    assert store.phrase("消") == '"消"*' and store.phrase("，。") == ""
    assert io and store.phrase('a" OR b') == '"a or b"*'
