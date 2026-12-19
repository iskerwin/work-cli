"""编号、登记、撤销、接管、找回、备份恢复。"""
import shutil

import openpyxl
import pytest
from docx import Document

from doc import DocError, archive, config, db, journal
from doc.journal import Plan


def make(kind="报价", how="自动", company="甲公司", **kw):
    plan = Plan("登记")
    no = archive.issue(plan, config.load(), company, kind, how)
    key = archive.register(plan, kind, kw.pop("title", "示例"), company=company, no=no, **kw)
    archive.add_version(plan, key, {"a": 1})
    return no, key, journal.apply(plan)


def test_numbers_reset_by_month_company_and_kind(monkeypatch):
    assert [make()[0] for _ in range(2)] == ["BJ-202612-001", "BJ-202612-002"]
    assert make("合同")[0] == "HT-202612-001" and make(company="乙公司")[0] == "BJ-202612-001"
    monkeypatch.setenv("DOC_TODAY", "2027-01-05")
    assert make()[0] == "BJ-202701-001"


def test_continuous_numbers_and_company_code(monkeypatch):
    config.path().write_text('["公司"."甲公司"]\n"编号重置" = "连续"\n"公司代号" = "JG"\n"编号格式" = "{公司}{类型}{年}-{序号:4}"\n')
    assert make()[0] == "JGBJ2026-0001"
    monkeypatch.setenv("DOC_TODAY", "2027-01-05")
    assert make()[0] == "JGBJ2027-0002"


def test_manual_none_and_stock_numbers():
    assert make(how="无")[0] == "" and make(how="无")[0] == ""
    assert make(how="XS-261219-A7-0003")[0] == "XS-261219-A7-0003"
    with pytest.raises(DocError, match="已经有编号"):
        make(how="XS-261219-A7-0003")
    make(how="BJ-202612-001")
    assert make()[0] == "BJ-202612-002"


def test_undo_frees_rows_and_refuses_after_later_changes():
    no, key, op = make()
    a = archive.find(no)
    plan = Plan("改")
    archive.edit(plan, a, {"备注": "x", "金额": "12.345", "到期": "2027年1月5日"})
    later = journal.apply(plan)
    assert archive.find(no)["amount"] == "12.35" and archive.find(no)["due"] == "2027-01-05"
    with pytest.raises(DocError, match="之后又改过"):
        journal.undo(journal.find(op))
    journal.undo(journal.find(later))
    journal.undo(journal.find(op))
    assert db.rows("SELECT * FROM archive") == [] and make()[0] == "BJ-202612-001"


def test_contract_cannot_be_signed_without_a_signed_copy():
    no, *_ = make("合同")
    with pytest.raises(DocError, match="签署件"):
        archive.edit(Plan("x"), archive.find(no), {}, "已签署")
    with pytest.raises(DocError, match="可选"):
        archive.edit(Plan("x"), archive.find(no), {}, "已报出")


@pytest.fixture
def old(work):
    folder = work / "甲公司/01_客户项目/广州_滨江大楼"
    d = Document()
    for t in ("合同编号：HT-OLD-7", "甲方：示例物业有限公司", "合同总价（¥12,000.00）", "签订日期：2025年3月8日"):
        d.add_paragraph(t)
    d.save(folder / "购销合同.docx")
    shutil.copy(folder / "购销合同.docx", folder / "购销合同 副本.docx")
    d.add_paragraph("补充一句")
    d.save(folder / "购销合同_已签.docx")
    (folder / "内部资料").mkdir()
    wb = openpyxl.Workbook()
    wb.active["A1"] = "底价单"
    wb.save(folder / "内部资料/底价单.xlsx")
    (folder / "照片.jpg").write_bytes(b"x")
    return folder


def test_adopt_old_files_once(old):
    cfg = config.load()
    before = {p: p.read_bytes() for p in old.rglob("*") if p.is_file()}
    plans, notes = archive.adopt(cfg, archive.candidates(old))
    for p in plans:
        journal.apply(p)
    rows = db.rows("SELECT * FROM archive ORDER BY kind")
    assert [(r["kind"], r["no"], r["amount"], r["party_name"]) for r in rows] == [("合同", "HT-OLD-7", "12000.00", "示例物业有限公司"), ("底价", "", "", "")]
    assert rows[0]["date"] == "2025-03-08" and len(archive.versions(rows[0]["id"])) == 2
    assert any("内容相同" in n for n in notes) and any("照片" in n for n in notes)
    assert before == {p: p.read_bytes() for p in old.rglob("*") if p.is_file()}
    again, notes = archive.adopt(cfg, archive.candidates(old))
    assert again == [] and sum("已经登记" in n for n in notes) == 3


def test_moved_files_are_found_by_fingerprint(old, work):
    cfg = config.load()
    for p in archive.adopt(cfg, [old / "购销合同.docx"])[0]:
        journal.apply(p)
    new = work / "甲公司/01_客户项目/广州_新名字"
    old.rename(new)
    (new / "购销合同.docx").rename(new / "改名的合同.docx")
    (new / "购销合同 副本.docx").unlink()
    plan, lost = archive.relocate(cfg, archive.search())
    assert not lost
    journal.apply(plan)
    assert db.rows("SELECT path FROM file")[0]["path"] == str(new / "改名的合同.docx")


def test_search_and_export(tmp_path):
    make(title="滨江大楼 100% 报价", amount="10")
    make("合同", title="别的")
    assert [a["title"] for a in archive.search("滨江 100%")] == ["滨江大楼 100% 报价"] and archive.search("100_") == []
    (tmp_path / "a.xlsx").write_bytes(archive.excel(archive.search()))
    ws = openpyxl.load_workbook(tmp_path / "a.xlsx").active
    assert {ws["C3"].value, ws["C4"].value} == {"滨江大楼 100% 报价", "别的"}


def test_reminders():
    make("合同", due="2027-01-10")
    make("合同", due="2026-12-01")
    make("合同", due="2028-01-01")
    assert sorted(t for _, t in archive.reminders(config.load())) == ["22 天后到期", "已到期 18 天"]


def test_backup_and_restore(tmp_path):
    make()
    db.backup(tmp_path / "b.db")
    make()
    kept = db.restore(tmp_path / "b.db")
    assert len(db.rows("SELECT * FROM archive")) == 1 and db.verify(kept)["archive"] == 2
    (tmp_path / "bad.db").write_bytes(b"no")
    with pytest.raises(DocError):
        db.restore(tmp_path / "bad.db")
    with pytest.raises(DocError, match="没有覆盖"):
        db.backup(tmp_path / "b.db")


def test_failed_write_leaves_nothing(tmp_path):
    plan = Plan("x")
    plan.write(tmp_path / "a.txt", "1")
    plan.row("archive", "k", {"kind": None, "title": "x"})
    with pytest.raises(DocError, match="已经退回"):
        journal.apply(plan)
    assert not (tmp_path / "a.txt").exists()


def test_file_undo_never_overwrites_later_edits(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("旧")
    plan = Plan("x")
    plan.write(f, "新")
    op = journal.apply(plan)
    f.write_text("别人改的")
    with pytest.raises(DocError, match="之后被改过"):
        journal.undo(journal.find(op))
    f.write_text("新")
    journal.undo(journal.find(op))
    assert f.read_text() == "旧"
    plan = Plan("y")
    plan.write(f, "再新")
    f.write_text("预览后改了")
    with pytest.raises(DocError, match="预览之后"):
        journal.apply(plan)
    assert f.read_text() == "预览后改了"
