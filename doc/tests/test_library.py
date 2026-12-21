"""模板库、匿名模板和共享基础资料。"""
import io
import zipfile

import openpyxl
import pytest
from docx import Document

from doc import DocError, books, cli, config, journal, library

SECRET = ("广州示范消防科技有限公司", "深圳样例物业管理有限公司", "91440101MA5ABCDE1X", "13800138000", "6222 0000 1111 2222 333", "张三丰", "88,000.00", "捌万捌仟元整", "2025年3月8日")


def test_template_display(run, js, monkeypatch):
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("COLUMNS", "100")
    rows = run("list").splitlines()
    assert all(r.index("│") == 3 for r in rows if "│" in r)
    assert "报价 │ 报价单" in rows[1]
    assert "报价采购" in js("list")
    starts = [cli.width(next(r for r in rows if name in r).split(name)[0])
              for name in ("项目合同", "底价单", "会议纪要")]
    assert len(set(starts)) == 1
    info = js("show", "会议纪要")
    text = run("show", "会议纪要")
    assert text.startswith("模板  会议纪要  ·  行政  ·  DOCX")
    assert info["文件"].endswith("会议纪要.docx") and info["文件"] not in text
    assert "填写  " + "\n      ".join(info["要填"]) in text


@pytest.mark.parametrize("columns", [32, 40, 48, 80])
def test_template_width(run, js, monkeypatch, columns):
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("COLUMNS", str(columns))
    listing = run("list")
    for names in js("list").values():
        for name in names:
            assert name in listing
    for text in (listing, run("show", "报价单"), run("show", "项目合同")):
        for row in text.splitlines():
            assert cli.width(row) <= columns
            assert not row.lstrip().startswith(("、", "。", "，", "；", "）"))


def contract(path):
    d = Document()
    d.core_properties.author = "某某"
    d.add_heading("消防设备购销合同", 0)
    for t in ("甲方：深圳样例物业管理有限公司", "乙方：广州示范消防科技有限公司", "统一社会信用代码：91440101MA5ABCDE1X", "联系人：张三丰 电话：13800138000", "账号：6222 0000 1111 2222 333",
              "合同总价为人民币捌万捌仟元整（¥88,000.00）。", "乙方广州示范消防科技有限公司应于2025年3月8日前交货。", "依据《中华人民共和国民法典》和 GB 50166-2019 订立。"):
        d.add_paragraph(t)
    p = d.add_paragraph("签订日期：")
    p.add_run("2025年").bold = True
    p.add_run("3月8日")
    t = d.add_table(0, 5)
    for r in (["序号", "名称", "规格型号", "单位", "数量"], ["1", "独家烟感", "X-9", "只", "12"], ["2", "手报", "Y-1", "只", "3"], ["合计", "", "", "", "15"]):
        for c, v in zip(t.add_row().cells, r):
            c.text = v
    d.save(path)
    return path


def words(path):
    return "\n".join(library.plain(path))


def test_fifteen_builtin_templates():
    got = [t for t in library.load() if t.builtin]
    assert len(got) == 15 and all(t.path.is_file() for t in got) and all(t.sample.is_file() for t in got if t.example)


def test_anonymous_word_template(tmp_path):
    plan, found = library.add(contract(tmp_path / "旧合同.docx"), "购销合同", "客户", "深圳样例物业管理有限公司")
    journal.apply(plan)
    f = library.file_of("客户", "深圳样例物业管理有限公司", "购销合同")
    text = words(f)
    for s in SECRET:
        assert s not in text, s
    assert "独家烟感" not in text and "规格型号" in text and "中华人民共和国民法典" in text and "GB 50166-2019" in text
    assert "甲方：【甲方名称】" in text and "乙方【乙方名称】应于【" in text and "甲方名称" in found
    with zipfile.ZipFile(f) as z:
        assert "某某".encode() not in z.read("docProps/core.xml")
    raw = b"".join(zipfile.ZipFile(f).read(n) for n in zipfile.ZipFile(f).namelist()).decode("utf-8", "replace")
    assert not any(s in raw for s in SECRET)


def test_anonymous_excel_template(tmp_path):
    wb = openpyxl.Workbook()
    for r in (["设备报价单"], ["客户", "深圳样例物业管理有限公司", "电话", "13800138000"], ["序号", "名称", "规格型号", "单位", "数量", "单价", "金额"], [1, "烟感", "X-9", "只", 12, 80, "=E4*F4"], [2, "手报", "Y", "只", 3, 60, "=E5*F5"],
              ["合计", None, None, None, None, None, "=SUM(G4:G5)"]):
        wb.active.append(r)
    wb.save(tmp_path / "a.xlsx")
    plan, _ = library.add(tmp_path / "a.xlsx", "报价单", "公司", "甲公司")
    journal.apply(plan)
    ws = openpyxl.load_workbook(library.file_of("公司", "甲公司", "报价单")).active
    values = [c.value for r in ws.iter_rows() for c in r if c.value is not None]
    assert "深圳样例物业管理有限公司" not in values and "烟感" not in values and 80 not in values and "=E4*F4" in values and "=SUM(G4:G5)" in values


def test_versions_rollback_and_priority(tmp_path):
    t = library.get("购销合同")
    assert library.choose(t, "甲客户", "某项目", "甲公司")[1] == "通用"
    f = contract(tmp_path / "a.docx")
    for scope, owner in (("公司", "甲公司"), ("项目", "某项目"), ("客户", "甲客户")):
        journal.apply(library.add(f, "购销合同", scope, owner)[0])
        assert library.choose(t, "甲客户", "某项目", "甲公司")[1] == f"{scope} {owner}"
    assert library.choose(t, "甲客户", "某项目", "甲公司", "公司")[1] == "公司 甲公司"
    assert library.choose(t, "甲客户", "某项目", "甲公司", "通用")[1] == "通用"
    d = Document(f)
    d.add_paragraph("新增一款约定。")
    d.save(tmp_path / "b.docx")
    journal.apply(library.add(tmp_path / "b.docx", "购销合同", "公司", "甲公司")[0])
    one, two = (library.file_of("公司", "甲公司", "购销合同", n) for n in (1, 2))
    assert library.diff(one, two)[2:] == ["+新增一款约定。"]
    journal.apply(library.rollback("购销合同", "公司", "甲公司", 1))
    assert library.file_of("公司", "甲公司", "购销合同") == one and two.is_file()
    with pytest.raises(DocError, match="没有第 9 版"):
        library.rollback("购销合同", "公司", "甲公司", 9)
    with pytest.raises(DocError):
        library.add(f, "购销合同", "公司", "../外面")


@pytest.mark.parametrize("style", library.STYLE)
def test_styles_open_and_change_fonts(style, tmp_path):
    raw = library.restyle(library.get("购销合同").path.read_bytes(), style)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        assert library.FONTS[style][0] in z.read("word/theme/theme1.xml").decode()


def test_shared_books_keep_ids_across_roles(work):
    cfg = config.load()
    journal.apply(books.init(cfg))
    plan, a = books.add(cfg, "客户", {"名称": "示例贸易有限公司", "简称": "示例", "银行账号": "0012345678901234567"})
    journal.apply(plan)
    plan, b = books.add(cfg, "供应商", {"名称": "示例贸易有限公司"})
    journal.apply(plan)
    assert a == b
    got = books.find(cfg, "示例")
    assert got["角色"] == ["客户", "供应商"] and got["银行账号"] == "0012345678901234567" and books.read(cfg, "供应商")[0]["银行账号"] == "0012345678901234567"
    journal.apply(books.add(cfg, "联系人", {"单位": "示例", "姓名": "李四", "电话": "13800000000"})[0])
    snap = books.snapshot(cfg, got)
    assert snap["联系人"] == "李四 13800000000" and snap["快照日期"] == "2026-12-19"
    with pytest.raises(DocError, match="已经有"):
        books.add(cfg, "客户", {"名称": "示例贸易有限公司"})
    assert books.problems(cfg) == []


def test_passwords_never_live_in_the_books(work):
    cfg = config.load()
    journal.apply(books.init(cfg))
    f = books.path(cfg, "客户")
    wb = openpyxl.load_workbook(f)
    ws = wb.active
    at, names = books._head(ws, f.name, "客户")
    ws.cell(at, max(names) + 1, "平台密码")
    wb.save(f)
    with pytest.raises(DocError, match="钥匙串"):
        books.read(cfg, "客户")


def test_seals_are_only_listed(work):
    cfg = config.load()
    journal.apply(books.init(cfg))
    for n in ("标志.png", "公章.png", "张三签名.png"):
        (cfg.base / books.BRAND / n).write_bytes(b"x")
    assert dict(books.brand(cfg)) == {"公章.png": True, "张三签名.png": True, "标志.png": False}
