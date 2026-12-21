"""定额票后来要实报：the twelve cases of the requirement, through the real command line."""

import fcntl
import hashlib
import subprocess
import sys
import zipfile

import pytest
from conftest import number, ofd, pdf, sheet, xml

Q, C = "定额报销", "费用报销"


@pytest.fixture
def nov(legacy_box):
    box = legacy_box
    """202611 定额 1250 = 950 + 300."""
    box.give((1, "950.00"), (2, "300.00"))
    out = box.run("sort", "202611", "--no-claims", "-y")
    assert "1250.00" in out and box.use(2) == (Q, "202611")
    return box


def claim(box, *rows, name="202612.xlsx"):
    return sheet(box.root / name, *(rows or [("2026-12-02", 300, f"客户餐费 {number(2)}", "发票")]))


def test_exact_number_across_months_refills_to_1200(nov):  # 跨月、精确票号、补 250
    nov.give((3, "250.00"))
    f = claim(nov)
    seen = nov.files()
    out = nov.run("import", f, "-n")
    assert nov.files() == seen
    for part in ("202611 定额报销 → 202612 报销表第 2 行", "1250.00 → 950.00", "250.00", "→ 1200.00 元", "票号一致"):
        assert part in out
    nov.run("import", f, "-y")
    assert nov.use(2) == (C, "202612") and nov.use(3) == (Q, "202611") and nov.use(1) == (Q, "202611")
    nov.run("pack", "-y")
    assert nov.packs() == ["报销人甲_202611_定额报销（1200.00元）.zip", "报销人甲_202612_费用报销（300.00元）.zip"]


def test_no_spare_leaves_gap_250_and_claim_still_packs(nov):  # 无票补足
    out = nov.run("import", claim(nov), "-y")
    assert "还差 250.00 元" in out
    out = nov.run("pack", "-y", ok=1)
    assert "202611 定额报销不打包" in out and "差 250.00 元" in out
    assert nov.packs() == ["报销人甲_202612_费用报销（300.00元）.zip"]


def test_refill_never_touches_other_months(nov):
    nov.give((4, "1200.00"))
    nov.run("sort", "202610", "--no-claims", "-y")
    nov.run("import", claim(nov), "-y")
    assert nov.use(4) == (Q, "202610") and nov.use(1) == (Q, "202611")


def test_same_amount_is_never_taken_by_itself(nov):  # 同额歧义
    f = claim(nov, ("2026-12-02", 300, "客户餐费", "发票"))
    out = nov.run("import", f, "-y")
    assert nov.use(2) == (Q, "202611") and "没有自动调" in out and "202611 定额报销" in out
    nov.give((5, "300.00", "2026-12-01"))  # now one free, one in 定额: still a question
    out = nov.run("sort", "202611", "-n")
    assert "张同额" in out
    nov.run("import", f, "--pick", f"2={number(2)}", "-y")  # the user settles it
    assert nov.use(2) == (C, "202612") and nov.rec["claims"]["202612"]["rows"][0]["basis"] == "你指定"


def test_all_formats_of_the_invoice_move_together(legacy_box):  # 同票多格式
    box = legacy_box
    (box.down / "a.pdf").write_bytes(pdf(2, "300.00"))
    (box.down / "b.ofd").write_bytes(ofd(2, "300.00"))
    (box.down / "c.xml").write_bytes(xml(2, "300.00"))
    box.give((1, "950.00"))
    assert len(box.rec["invoices"]) == 2 and len(box.rec["invoices"][number(2)]["files"]) == 3
    box.run("sort", "202611", "--no-claims", "-y")
    box.run("import", claim(box), "-y")
    assert {p.name for p in (box.home / "202612/费用报销").iterdir()} == {"202612报销.xlsx", *(f"发票金额300.00元.{e}" for e in ("pdf", "ofd", "xml"))}
    assert [p.name for p in (box.home / "202611/定额报销").iterdir()] == ["发票金额950.00元.xml"]


def test_packed_and_unknown_is_locked_until_the_user_says(nov):  # 已打包、未知提交状态
    nov.run("pack", "-y")
    packed = nov.home / "打包" / nov.packs()[0]
    digest = hashlib.sha256(packed.read_bytes()).hexdigest()
    out = nov.run("import", claim(nov), "-y")
    assert "没记录交没交财务" in out and nov.use(2) == (Q, "202611") and packed.exists()
    out = nov.run("import", claim(nov), "--not-submitted", "202611", "-y")
    assert nov.use(2) == (C, "202612") and nov.packs() == [] and "要重新打包" in out
    kept = list((nov.home / ".reimb/撤下").rglob("*定额报销*.zip"))
    assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in kept] == [digest]


def test_the_question_is_asked_in_a_terminal(nov):
    nov.run("pack", "-y")
    out = nov.talk("import", claim(nov), say=["3", "y"])
    assert "没记录交没交" in out and nov.use(2) == (Q, "202611")
    out = nov.talk("import", claim(nov), say=["1", "y"])
    assert nov.use(2) == (C, "202612"), out


def test_submitted_needs_finance_to_give_it_back(nov):  # 已提交
    nov.run("pack", "-y")
    nov.run("pack", "202611", "--submitted", "-y")
    f = claim(nov)
    out = nov.run("import", f, "--not-submitted", "202611", "-y")
    assert "已交财务，先撤回" in out and nov.use(2) == (Q, "202611") and len(nov.packs()) == 1
    nov.run("import", f, "--returned", "202611", "-y")
    assert nov.use(2) == (C, "202612") and nov.packs() == []


def test_archived_is_a_conflict_unless_finance_authorises(nov):  # 已归档
    nov.run("pack", "-y")
    nov.run("archive", "202611", "-y")
    nov.give((3, "250.00"))
    f = claim(nov)
    out = nov.run("import", f, "--not-submitted", "202611", "--returned", "202611", "-y")
    assert "202611 定额报销已报销归档" in out and nov.use(2) == (Q, "202611")
    assert "已报销/2026/202611" in nov.rec["invoices"][number(2)]["files"][0]["path"]
    nov.run("import", f, "--correct", "202611=财务邮件 12-08", "-y")
    assert nov.use(2) == (C, "202612") and nov.use(3) == ("待分配", "")
    pkg = nov.rec["packages"]["202611/定额报销"]
    assert pkg["state"] == "paid" and pkg["corrections"][0]["authority"] == "财务邮件 12-08" and (nov.home / pkg["file"]).exists()
    out = nov.run("sort", "202611", "--no-claims", "-y")
    assert nov.use(3) == ("待分配", "")  # a paid month is not filled again


def test_claimed_invoice_is_not_claimed_twice(nov):
    nov.run("import", claim(nov), "-y")
    out = nov.run("import", claim(nov, ("2027-01-03", 300, f"又一次 {number(2)}", "发票"), name="202701.xlsx"), "-y")
    assert "已用于 202612 报销表第 2 行" in out and nov.use(2) == (C, "202612")


def test_importing_again_changes_nothing(nov):  # 重复导入
    f = claim(nov)
    nov.run("import", f, "-y")
    seen = nov.files()
    assert "没有要改的" in nov.run("import", f, "-y")
    assert "没有要改的" in nov.run("import", claim(nov, name="报销单-2026-12 副本.xlsx"), "-y")
    assert nov.files().items() >= seen.items() and nov.rec == nov.rec
    assert "可能重复报销" in nov.run("import", f, "--month", "202701", "-y", ok=1)


def test_edited_sheet_keeps_pairs_and_releases_dropped(nov):  # 修改版
    nov.give((6, "80.00", "2026-12-03"), (7, "66.00", "2026-12-04"))
    two = [("2026-12-02", 300, f"客户餐费 {number(2)}", "发票"), ("2026-12-03", 80, "餐费", "发票"), ("2026-12-04", 66, "餐费", "发票")]
    nov.run("import", claim(nov, *two), "-y")
    assert nov.use(6) == nov.use(7) == (C, "202612")
    out = nov.run("import", claim(nov, two[0], ("2026-12-03", 80, "和客户吃饭", "发票")), "-y")
    assert nov.use(6) == (C, "202612") and nov.use(7) == ("待分配", "") and nov.use(2) == (C, "202612")
    assert "退回待分配" in out
    assert len([r for r in nov.rec["claims"]["202612"]["rows"]]) == 2


CRASH = """
import os, sys
from pathlib import Path
from reimb import cli, store
real, n = store.rename, [0]
def rename(a, b):
    n[0] += 1
    if n[0] > int(sys.argv[1]):
        {how}
    real(a, b)
store.rename = rename
raise SystemExit(cli.main(sys.argv[2:]))
"""


@pytest.mark.parametrize("after", [0, 1, 2, 3])
@pytest.mark.parametrize("how", ["raise OSError('盘满了')", "os._exit(9)"])
def test_cut_off_run_is_taken_back_whole(nov, after, how):  # 中途中断回滚
    nov.give((3, "250.00"))
    nov.run("pack", "-y")
    f, seen = claim(nov), None
    seen = nov.files()
    args = ["import", str(f), "--not-submitted", "202611", "-y"]
    r = subprocess.run([sys.executable, "-c", CRASH.format(how=how), str(after), *args], env=nov.env, capture_output=True, text=True, cwd=nov.root)
    assert r.returncode
    if "_exit" in how:
        assert (nov.home / ".reimb/journal.json").exists()
        assert "中途断了" in nov.run("import", f, "-n", ok=1)
        assert "已还原" in nov.run("pack", "202611", "-y")
    assert nov.files() == seen
    nov.run(*args)
    assert nov.use(2) == (C, "202612") and nov.use(3) == (Q, "202611")


def test_two_writers_never_overlap(nov):  # 并发防重复
    lock = next((nov.user / ".local/state/reimb").glob("*.lock"))
    seen = nov.files()
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert "另一个 reimb 正在修改" in nov.run("import", claim(nov), "-y", ok=1)
        nov.run()  # looking is still fine
    (nov.root / "202612.xlsx").unlink()
    assert nov.files() == seen
    f = claim(nov)
    both = [subprocess.Popen([sys.executable, "-m", "reimb.cli", "import", str(f), "-y"], env=nov.env, cwd=nov.root, stdout=-1, stderr=-1) for _ in range(4)]
    for p in both:
        p.communicate()
    if "202612" not in nov.rec["claims"]:
        nov.run("import", f, "-y")
    assert len(nov.rec["claims"]) == 1 and sum("import" in x["what"] for x in nov.rec["log"]) == 1


def test_reserve_before_any_sheet_takes_it_out_and_a_later_sheet_uses_it(nov):  # 没有表时标记预留
    nov.give((3, "250.00"))
    out = nov.run("sort", "202611", "--reserve", number(2), "--no-claims", "-y")
    assert "1200.00" in out and nov.use(2) == ("待分配", "") and nov.use(3) == (Q, "202611")
    nov.give((8, "900.00"))
    nov.run("sort", "202610", "--no-claims", "-y")
    assert nov.use(2) == ("待分配", "")  # 900 + 300 would reach 1200, but 300 is kept back
    nov.run("import", claim(nov, ("2026-11-20", 300, "客户餐费", "发票")), "--month", "202612", "-y")
    assert nov.use(2) == (C, "202612")


def test_package_holds_the_originals(nov):
    nov.run("pack", "-y")
    with zipfile.ZipFile(nov.home / "打包" / nov.packs()[0]) as z:
        top = "报销人甲_202611_定额报销（1250.00元）/"
        assert sorted(z.namelist()) == [top + "发票金额300.00元.xml", top + "发票金额950.00元.xml"]
        assert z.read(top + "发票金额300.00元.xml") == xml(2, "300.00")
