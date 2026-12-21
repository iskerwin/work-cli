"""Exercise the default Finder workflow without touching the user's home."""
from openpyxl import load_workbook
from conftest import number, sheet, xml
from reimb import book


def move(box, n, folder):
    for f in box.rec["invoices"][number(n)]["files"]:
        p = box.home / f["path"]
        p.rename(folder / p.name)


def test_blank_and_manual_entry(box):
    dst = box.home / "待提交/202612/费用报销/202612报销.xlsx"
    box.run("format", "-n")
    assert not dst.exists()
    box.run("format", "-y")
    wb = load_workbook(dst)
    ws = wb.active
    assert ws["E2"].data_type == "f" and ws["D32"].data_type == "f"
    assert len(ws.data_validations.dataValidation) >= 2
    assert all(ws[c + str(i)].value is None for c in "BCDFGH" for i in range(2, 32))
    ws["B2"], ws["D2"], ws["F2"], ws["H2"] = "2026-12-02", 45, "交通", "收据"
    wb.save(dst)
    assert "核对通过" in box.run("check", "202612", "-y")
    assert "不覆盖" in box.run("format", "-y", ok=1)
    assert book.read(dst).spent == 4500


def test_manual_pools_check_and_archive(box):
    box.give((1, "10.00"), (2, "40.00"), (3, "1200.00"), (4, "1200.00"))
    f = sheet(box.root / "Ledger.xlsx", ("2026-08-01", 50, "车费", "发票"), ("2026-12-04", 7, "餐费", "无"))
    box.run("format", f, "-y")
    month = box.home / "待提交/202612"
    expense = month / "费用报销"
    assert book.read(expense / "202612报销.xlsx").spent == 5700
    assert all(box.use(i) == ("待分配", "") for i in range(1, 5))
    move(box, 1, expense)
    move(box, 2, expense)
    move(box, 3, box.home / "可分配")
    box.run("sort", "-y")
    assert box.use(3) == ("定额报销", "202612") and box.use(4) == ("待分配", "")
    assert box.use(1) == box.use(2) == ("费用报销", "202612")
    assert "1 行待核" in box.run("check", "202612", "-y", ok=1)
    path = month / "配票核对.xlsx"
    wb = load_workbook(path)
    assert wb["已选发票"].max_row == 5 and "、" in wb.active["G4"].value
    wb.active["F4"] = number(1) + "," + number(2)
    wb.save(path)
    assert "核对通过" in box.run("check", "202612", "-y")
    assert not path.exists()
    box.run("pack", "202612", "-y")
    assert len(list(month.glob("*.zip"))) == 2
    box.run("pack", "202612", "--only", "费用", "--submitted", "-y")
    assert (box.home / "已提交/202612/费用报销/202612报销.xlsx").exists()
    assert (month / "定额报销").exists()
    box.run("archive", "202612", "--only", "费用", "-y")
    assert (box.home / "已报销/2026/202612/费用报销/202612报销.xlsx").exists()
    box.use(1)
    box.use(2)


def test_template_sample_cleared_and_history_ignored(box):
    folder = box.home / "模板"
    folder.mkdir()
    src = sheet(folder / "报销模板.xlsx", ("2026-10-01", 900, "样例", "发票"))
    blank = box.root / "手填.xlsx"
    box.run("format", "-o", blank, "-y")
    assert load_workbook(blank).active["F2"].value is None
    (box.home / ".reimb").mkdir()
    (box.home / ".reimb/records.json").write_text("bad")
    dst = box.root / "全表.xlsx"
    box.run("format", src, "-o", dst, "-y")
    assert book.read(dst).spent == 90000


def test_pool_only_and_filename(box):
    (box.down / "新票.xml").write_bytes(xml(1, "1200.00").replace(b"<Header>", "<SellerName>商家</SellerName><Header>".encode()))
    box.run("collect", "-y")
    assert list((box.home / "待分配").glob("20261105_商家_餐饮_1200.00元.xml"))
    box.run("sort", "-y")
    assert box.use(1) == ("待分配", "")
    move(box, 1, box.home / "可分配")
    box.run("sort", "-n")
    assert len(list((box.home / "可分配").glob("*.xml"))) == 1
    box.run("sort", "-y")
    assert box.use(1) == ("定额报销", "202612")


def test_partial_move_and_locked_package(box):
    from conftest import pdf
    (box.down / "票.pdf").write_bytes(pdf(7, "1200.00"))
    box.give((7, "1200.00"))
    src = next((box.home / "待分配").glob("*.pdf"))
    src.rename(box.home / "可分配" / src.name)
    assert "放在一起" in box.run("sort", "-y", ok=1)
    other = next((box.home / "待分配").glob("*.xml"))
    other.rename(box.home / "可分配" / other.name)
    box.run("sort", "-y")
    assert (box.home / "可分配").is_dir()
    box.run("pack", "202612", "-y")
    move(box, 7, box.home / "待分配")
    assert "请放回" in box.run("sort", "-y", ok=1)


def test_ready_can_return_to_pool_and_no_claims_needed(box):
    box.give((1, "1200.00"))
    move(box, 1, box.home / "可分配")
    box.run("collect", "-y")
    assert box.use(1) == ("可分配", "")
    move(box, 1, box.home / "待分配")
    box.run("sort", "-y")
    assert box.use(1) == ("待分配", "")
    assert "可分配  0 张" in box.run("list")


def test_legacy_mode_refuses_a_manual_workspace(legacy_box):
    (legacy_box.home / "待提交").mkdir()
    assert "请关闭 REIMB_LEGACY" in legacy_box.run("list", ok=1)


def test_check_reports_open_rows_without_writing(box):
    box.give((1, "10.00"), (2, "40.00"))
    box.run("format", sheet(box.root / "Ledger.xlsx", ("2026-12-01", 50, "车费", "发票")), "-y")
    expense = box.home / "待提交/202612/费用报销"
    move(box, 1, expense)
    move(box, 2, expense)
    for args, code in ((("-n",), 1), ((), 3)):  # a preview reports what waits; a script without -y did not run
        out = box.run("check", "202612", *args, ok=code)
        assert "1 行待核" in out
    assert not (box.home / "待提交/202612/配票核对.xlsx").exists()
