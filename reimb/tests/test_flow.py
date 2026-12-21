"""collect, sort, pack, archive, check and the settings, on made-up files."""

import io
import json
import shutil
import sys
import zipfile

import pytest
from conftest import COMPANY, TAX, number, ofd, pdf, picture, sheet, text, xml

Q, C, POOL = "定额报销", "费用报销", "待分配"


def zipped(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)


def test_collect_takes_the_sound_and_leaves_the_rest(box):
    put = {"a.pdf": pdf(1, "20.00"), "a copy.pdf": pdf(1, "20.00"), "same.ofd": ofd(1, "20.00"), "b.pdf": pdf(2, "20.00"),
           "other.pdf": pdf(3, "30.00", company="别家公司"), "tax.xml": xml(4, "40.00", tax="91440000MA99999999"),
           "合同.pdf": b"%PDF-1.4 broken", "发票坏了.pdf": b"%PDF-1.4 broken", "发票金额32.00元.png": b"png", "photo.png": b"png2",
           "data.xml": b"<a><b>1</b></a>", "red.xml": xml(5, "-50.00")}
    for n, d in put.items():
        (box.down / n).write_bytes(d)
    zipped(box.down / "票.zip", {"x/c.xml": xml(6, "60.00"), "x/c.pdf": pdf(6, "60.00"), "x/dup.pdf": pdf(1, "20.00"), "__MACOSX/c.xml": b"x"})
    seen = box.files()
    out = box.run("collect", "-n")
    assert box.files() == seen and not (box.home / ".reimb").exists()
    for line in ("other.pdf：抬头或税号不对", "tax.xml：抬头或税号不对", "发票坏了.pdf：读不出文字", "发票金额32.00元.png：图片上读不到发票二维码", "red.xml：红字或负数发票"):
        assert line in out
    assert "内容相同" in out and "合同.pdf" not in out and "photo" not in out
    assert not (box.user / ".local/state/reimb").exists()
    box.run("collect", "-y")
    inv = box.rec["invoices"]
    assert set(inv) == {number(1), number(2), number(6)}  # 1 and 2 have the same amount and day: not a duplicate
    assert [len(inv[number(n)]["files"]) for n in (1, 2, 6)] == [2, 1, 2]
    left = {p.name for p in box.down.iterdir()}
    assert len(left & {"a.pdf", "a copy.pdf"}) == 1 and left >= {"other.pdf", "tax.xml", "票.zip", "合同.pdf", "发票坏了.pdf", "发票金额32.00元.png", "red.xml"}
    assert "没有要改的" in box.run("collect", "-y")
    box.run("collect", "--accept", box.down / "发票金额32.00元.png", "-y")
    assert len(box.rec["invoices"]) == 4
    assert "抬头或税号不对，不能收" in box.run("collect", "--accept", box.down / "other.pdf", "-y")


def test_another_format_later_joins_and_paid_history_blocks(legacy_box):
    box = legacy_box
    (box.down / "a.pdf").write_bytes(pdf(1, "1200.00"))
    box.run("collect", "-y")
    (box.down / "a.xml").write_bytes(xml(1, "1200.00"))
    assert "补一种格式" in box.run("collect", "-y")
    assert len(box.rec["invoices"][number(1)]["files"]) == 2
    box.run("sort", "202611", "--no-claims", "-y")
    box.run("pack", "-y")
    box.run("archive", "202611", "-y")
    assert "没有要改的" in box.run("archive", "202611", "-y")
    assert sorted(p.name for p in (box.home / "已报销/2026/202611").iterdir()) == ["定额报销", "打包"] and not (box.home / "202611").exists()
    (box.down / "again.ofd").write_bytes(ofd(1, "1200.00"))
    assert "重复：同一张票已打包或已报销（已报销/2026/202611" in box.run("collect", "-y")
    assert (box.down / "again.ofd").exists()


def test_old_invoice_needs_its_code(box):
    from reimb import invoice

    t = f"增值税电子普通发票 发票代码：044002000111 发票号码：12345678 开票日期：2026年11月05日 {COMPANY} {TAX} ¥20.00"
    d = invoice.from_text(t, COMPANY, TAX)
    assert d.id == "044002000111-12345678" and not d.issues
    assert "旧版发票缺发票代码" in invoice.from_text(t.replace("发票代码：044002000111", ""), COMPANY, TAX).issues[0]


def test_sort_covers_earliest_months_and_asks_about_missing_sheets(legacy_box):
    box = legacy_box
    box.give((1, "700.00", "2026-09-01"), (2, "500.00", "2026-09-02"), (3, "1300.00", "2026-10-05"), (4, "100.00"))
    out = box.run("sort", "--from", "202609", "--until", "202611", "-y", ok=1)
    assert "还没导入报销表" in out
    out = box.run("sort", "--from", "202609", "--until", "202611", "--no-claims", "-y")
    assert box.use(1) == box.use(2) == (Q, "202609") and box.use(3) == (Q, "202610") and box.use(4) == (POOL, "")
    assert "202611 定额报销已有 0.00 元，待分配可用 100.00 元，还差 1100.00 元的票" in out
    assert "没有要改的" in box.run("sort", "--until", "202611", "--no-claims", "-y")


def test_sort_says_to_import_first_even_when_nothing_can_be_covered(legacy_box):
    box = legacy_box
    box.down.joinpath("a.xml").write_bytes(xml(1, "100.00"))
    step = "下一步    reimb import <202611 的报销单.xlsx>"
    assert step in box.run("collect", "-y")
    for args in (("sort", "-y"), ("sort", "-n")):
        out = box.run(*args)
        assert "202611 还没导入报销表：先 reimb import" in out and "还差 1100.00 元的票" in out
    assert step in box.run()
    f = sheet(box.root / "202611.xlsx", ("2026-11-05", 100, "打车", "发票"))
    box.run("import", f, "-y")
    assert "还没导入报销表" not in box.run("sort", "-y") and "reimb import" not in box.run()


def test_sort_names_a_month_without_a_sheet_once(legacy_box):
    box = legacy_box
    box.give((1, "1200.00"))
    assert box.run("sort", "202611", "-n").count("还没导入报销表") == 1
    box.run("sort", "202611", "--no-claims", "-y")
    assert "还没导入报销表" not in box.run("sort", "202611", "-y")


def test_sort_in_a_terminal_keeps_back_what_the_user_names(legacy_box):
    box = legacy_box
    box.give((1, "1200.00"), (2, "1300.00"))
    out = box.talk("sort", "202611", say=[number(1), "没有", "y"])
    assert "有要留给实报的吗" in out and box.use(1) == (POOL, "") and box.use(2) == (Q, "202611")
    out = box.talk("sort", "202610", say=["没有", f"留 {number(2)}", "n"])
    assert box.use(2) == (Q, "202611")


def test_rows_without_invoice_are_left_alone_and_ties_wait(legacy_box):
    box = legacy_box
    box.give((1, "8.20", "2026-11-02"), (2, "8.20", "2026-11-03"), (3, "15.00", "2026-11-04"))
    f = sheet(box.root / "202611.xlsx", ("2026-11-01", 500, "备用金", "收入"), ("2026-11-04", 15, "手套", "收据"), ("2026-11-04", 15, "停车", "无"),
              ("2026-11-09", 8.2, "打车", "发票"), ("2026-11-02", 8.2, "打车", "发票", "打车"), ("2026-11-06", -5, "退款", "发票"), ("2026-11-07", 99, "材料", "发票"))
    out = box.run("import", f, "-y")
    rows = {r["line"]: r for r in box.rec["claims"]["202611"]["rows"]}
    assert box.use(3) == (POOL, "") and [rows[i]["state"] for i in range(2, 9)] == ["none", "none", "none", "wait", "done", "none", "wait"]
    assert rows[6]["inv"] == [number(1)] and "没有同额的发票" in out
    assert "第 8 行 99.00 元没配上票" in box.run("pack", "-y", ok=1)
    box.run("import", f, "--pick", "8=收据", "--pick", f"5={number(2)}", "-y")
    assert "没有要改的" in box.run("import", f, "-y")  # 收据 stands though the sheet still says 发票
    box.run("pack", "-y")
    assert box.packs() == ["报销人甲_202611_费用报销（140.40元）.zip"]
    from reimb import book
    assert book.read(box.home / "202611/费用报销/202611报销.xlsx").spent == 14040


def test_csv_and_wrong_totals(legacy_box):
    box = legacy_box
    box.give((1, "8.20"))
    f = box.root / "报销单-202611.csv"
    f.write_text(f'﻿No.,Date,Merchant,Description,Paid with,Amount,Currency,Attachments\r\n1,2026-11-05,店,"打车, 回程",支付宝,8.20,CNY,dzfp_{number(1)}_x.pdf\r\nTotal,,,,,8.20,CNY,\r\n', encoding="utf-8")
    box.run("import", f, "-y")
    assert box.use(1) == (C, "202611")
    f.write_text(f.read_text(encoding="utf-8").replace("Total,,,,,8.20", "Total,,,,,9.20"), encoding="utf-8")
    assert "先核对" in box.run("import", f, "-y", ok=1)
    f.write_text(f.read_text(encoding="utf-8").replace("CNY", "HKD"), encoding="utf-8")
    assert "只能导入人民币" in box.run("import", f, "-y", ok=1)


def test_stale_or_tampered_things_are_caught(legacy_box):
    box = legacy_box
    box.give((1, "1200.00"))
    box.run("sort", "202611", "--no-claims", "-y")
    box.run("pack", "-y")
    orig = box.home / "202611/定额报销/发票金额1200.00元.xml"
    data = orig.read_bytes()
    orig.write_bytes(data + b" ")
    assert "原件内容被改过" in box.run("check", ok=1)
    orig.write_bytes(data)
    pack = box.home / "打包" / box.packs()[0]
    whole = pack.read_bytes()
    pack.write_bytes(whole + b"x")
    assert "包的内容被改过" in box.run("check", "202611", ok=1) and "别交" in box.run("pack", "202611", "--submitted", "-y", ok=1)
    pack.write_bytes(whole)
    assert box.run("check", "202611").strip() == "没有问题"
    orig.unlink()
    assert "原件不见了" in box.run("check", "--missing", ok=1)


def test_records_are_rebuilt_from_files(legacy_box):
    box = legacy_box
    box.give((1, "1200.00"), (2, "300.00"), (3, "77.00"))
    box.run("import", sheet(box.root / "202611.xlsx", ("2026-11-05", 300, "餐费", "发票")), "-y")
    box.run("sort", "202611", "-y")
    box.run("pack", "-y")
    box.run("archive", "202611", "--only", "定额", "-y")
    before = box.rec
    shutil.rmtree(box.home / ".reimb")
    shutil.rmtree(box.user / ".local/state/reimb")
    assert "重复      0 处" in box.run()
    assert "没有记录备份" in box.run("folder", "recover", "-y", ok=1)
    out = box.run("folder", "recover", "--from-files", "-y")
    assert "会丢" in out and number(3)[-8:] in out
    box.run("sort", "--until", "202611", "--reserve", number(3), "-y")
    after = box.rec
    short = lambda r: {i: (v["use"], v["month"], v["amount"]) for i, v in r["invoices"].items()}
    assert short(after) == short(before) and set(after["packages"]) == set(before["packages"])
    assert after["packages"]["202611/定额报销"]["state"] == "paid" and after["packages"]["202611/费用报销"]["state"] == "unknown"
    assert after["claims"]["202611"]["rows"][0]["inv"] == [number(2)]


def legacy(box):
    """What the earlier tool leaves: paid months flat and by year, one only as a ZIP, a packed month, an open one, loose files."""
    old = {"已报销/甲_202607_定额报销/公交(1200)/发票金额1200.00元.pdf": pdf(1, "1200.00"),
           "已报销/2026/甲_202608_补贴替票（1200.00元）/发票金额1200.00元.pdf": pdf(2, "1200.00"),
           "甲_202610_定额报销（1200.00元）/发票金额1200.00元.pdf": pdf(4, "1200.00"),
           "甲_202611_定额报销（200.00元）/发票金额200.00元.png": b"png",
           "发票金额1000.00元.pdf": pdf(5, "1000.00")}
    for name, data in old.items():
        p = box.home / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    zipped(box.home / "已报销/甲_202609_定额报销（1200.00元）.zip", {"甲_202609_定额报销（1200.00元）/发票金额1200.00元.pdf": pdf(3, "1200.00")})
    zipped(box.home / "甲_202610_定额报销（1200.00元）.zip", {"甲_202610_定额报销（1200.00元）/发票金额1200.00元.pdf": pdf(4, "1200.00")})


def test_earlier_tools_folders_are_read_where_they_are(legacy_box):
    box = legacy_box
    legacy(box)
    assert "待收      0 张" in box.run()  # loose files outside Downloads require an explicit source
    box.run("folder", "add", box.home, "-y")
    seen = box.files()
    out = box.run()
    assert box.files() == seen
    assert "待收      1 张" in out and "定额 202610  1200.00 元，已打包，没记录交没交" in out and "定额 202611  200.00 元，差 1000.00 元" in out
    for n in (1, 2, 3, 4):
        (box.down / f"{n}.xml").write_bytes(xml(n, "1200.00"))
    out = box.run("collect", "-y")
    assert out.count("已打包或已报销") == 4 and box.use(5) == (POOL, "")
    box.run("sort", "--no-claims", "-y")
    assert box.use(5) == (Q, "202611")
    after = box.files()
    assert all(after.get(k) == v for k, v in seen.items() if not k.endswith("发票金额1000.00元.pdf"))
    assert "202611" in box.run("pack", "-y")
    assert box.packs() == ["报销人甲_202611_定额报销（1200.00元）.zip"]
    out = box.run("sort", "--reserve", number(4), "-y", ok=1)
    assert "没记录交没交财务" in out
    box.run("archive", "202610", "-y")
    assert (box.home / "已报销/2026/202610/甲_202610_定额报销（1200.00元）/发票金额1200.00元.pdf").exists()


def test_settings(box):
    c = box.user / ".config/reimb/config.toml"
    c.unlink()
    (box.home / "报销模板.xlsx").write_bytes(b"x")
    assert "reimb config set person" in box.run()
    old = box.user / ".config/tidy/reimb.toml"
    old.parent.mkdir()
    old.write_text(f'person = "乙"\nbuyer_name = "{COMPANY}"\nbuyer_id = "{TAX}"\nsubsidy = 1500\nlarge = 500\n', encoding="utf-8")
    out = box.run("config")
    assert "乙" in out and "1500.00" in out and "沿用旧设置" in out and not c.exists()
    assert str(box.home).replace(str(box.user), "~") in box.run("folder")  # the one 报销 folder with a template
    was = old.read_bytes()
    box.run("config", "set", "amount", "1200", "-n")
    assert not c.exists()
    box.run("config", "set", "amount", "1200", "-y")
    assert "1200.00" in box.run("config") and old.read_bytes() == was
    box.run("config", "set", "mode", "sometimes", "-y", ok=1)
    extra = box.root / "票"
    extra.mkdir()
    box.run("folder", "add", extra, "-y")
    box.run("folder", "remove", box.down, "-y")
    out = box.run("folder")
    assert str(extra) in out and "~/Downloads\n" not in out


def test_daily_reminds_once_and_auto_takes_only_the_sound(box):
    told = box.root / "told.txt"
    (box.down / "a.xml").write_bytes(xml(1, "20.00"))
    (box.down / "b.xml").write_bytes(xml(2, "30.00", company="别家"))
    seen = box.files()
    box.run("_daily")
    assert "1 张新发票，运行 reimb collect；1 张要你看" in told.read_text()
    box.run("_daily")
    assert told.read_text().count("\n") == 1
    assert {k: v for k, v in box.files().items() if k != "told.txt"} == seen
    box.run("_daily", REIMB_TODAY="2026-12-25")
    assert "202612 报销表还没导入" in told.read_text()
    box.run("_daily", REIMB_TODAY="2026-12-26")
    assert told.read_text().count("报销表还没导入") == 1
    box.run("config", "set", "mode", "manual", "-y")
    (box.down / "c.xml").write_bytes(xml(3, "20.00"))
    assert box.run("_daily") == ""
    box.run("config", "set", "mode", "auto", "-y")
    box.run("_daily")
    assert set(box.rec["invoices"]) == {number(1), number(3)} and (box.down / "b.xml").exists()


def test_job_is_only_turned_on_for_the_installed_new_tool(box):
    plist = box.user / "Library/LaunchAgents/com.iskerwin.reimb.plist"
    assert "还没正式安装" in box.run("config", "set", "reminder", "09:30", "-y") and not plist.exists()
    for tool in ("desk", "reimb"):
        exe = box.user / f".local/share/uv/tools/{tool}/bin/reimb"
        exe.parent.mkdir(parents=True)
        exe.touch()
        link = box.user / ".local/bin/reimb"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.unlink(missing_ok=True)
        link.symlink_to(exe)
        out = box.run("config", "set", "reminder", "09:30" if tool == "desk" else "10:00", "-y")
        assert plist.exists() == (tool == "reimb"), out
    assert b"_daily" in plist.read_bytes() and "已启用" in box.run("config")
    box.run("config", "set", "reminder", "off", "-y")
    assert not plist.exists()


def test_public_commands_show(box):
    tree = json.loads(box.run("--describe-commands"))["commands"]
    assert [n["path"] for n in tree] == ["reimb", *(f"reimb {c}" for c in ("help", "capabilities", "list", "show", "history", "doctor", "template", "collect", "format", "sort", "pack", "archive", "check", "folder", "config"))]
    for text in (box.run("-h"), box.run("--print-completion", "zsh"), box.run("--describe-commands")):
        assert "_daily" not in text
    paths = {n["path"] for n in tree}
    assert all(t.get("run", "reimb") in paths for t in map(json.loads, box.run("--describe").splitlines()))
    assert "不认识" in box.run("collect", "--nope", ok=2)
    from reimb import cli, config
    assert list(cli.SETTINGS) == list(config.KEYS) and list(cli.PARTS) == list(cli.ONLY)
    subs = next(a for a in cli.parser()._actions if a.dest == "cmd").choices.values()
    assert all(hasattr(a, "about") for p in subs for a in p._actions if a.choices)
    assert "没有这个选项" in box.run("folder", "nope", ok=2)


def test_fixed_words_say_what_they_do(box):
    """In -h, and in Tab as zsh itself splits the list: one entry a word, its description whole."""
    import re
    import subprocess

    from reimb import cli

    tab = box.run("--print-completion", "zsh")
    lists = re.findall(r'^  "[^"]*:\(\((.*)\)\)"$', tab, re.M)
    script = "".join(f'x="{x}"; eval "ws=( $x )"; print -rl -- $ws; print -- ---\n' for x in lists)
    said = subprocess.run(["zsh", "-fc", script], capture_output=True, text=True, check=True).stdout.split("---\n")[:-1]
    got = sorted([tuple(line.split(":", 1)) for line in x.splitlines()] for x in said)
    wanted = [cli.SETTINGS, {"set": "修改设置"}, cli.PARTS, cli.PARTS]  # --only of pack and of archive
    assert got == sorted(list(w.items()) for w in wanted)
    for cmd, words in (("folder", cli.ACTIONS), ("config", cli.SETTINGS), ("pack", cli.PARTS), ("archive", cli.PARTS)):
        text = box.run(cmd, "-h")
        assert all(re.search(rf"^ +{re.escape(w)} +{re.escape(about)}$", text, re.M) for w, about in words.items()), cmd
    assert "不移动文件" in cli.ACTIONS["set"] and "10:00" in cli.SETTINGS["reminder"]


def test_tab_groups_commands_like_help_does(box):
    import re
    import subprocess

    from reimb import cli

    tab, text = box.run("--print-completion", "zsh"), box.run("-h")
    assert '"' + ":要执行的操作\\（省略时列出当前设置\\）:_reimb_folder_action" + '"' in tab

    def offered(function: str) -> list[tuple[str, list[str], list[str]]]:
        """(title, lines shown, words inserted) of each group, as zsh is given them."""
        body = re.search(rf"^{function}\(\) \{{\n.*?^\}}$", tab, re.M | re.S).group(0)
        script = body + '\ncompadd() { print -r -- "$2|$4|${(j:|:)labels}|${(j:|:)found}" }\n' + function
        out = subprocess.run(["zsh", "-fc", script], capture_output=True, text=True, check=True).stdout
        rows = [line.split("|") for line in out.splitlines()]
        assert all(x[0] == x[1] for x in rows)
        return [(x[0], x[2:(len(x) + 2) // 2], x[(len(x) + 2) // 2:]) for x in rows]

    got = offered("_shtab_reimb_commands")
    assert [(title, words) for title, _, words in got] == [(g, list(x)) for g, x in cli.command_groups().items()]
    assert all(f"\n{title}\n" in text for title, _, _ in got)
    folder = offered("_reimb_folder_action")
    assert sorted(w for _, _, words in folder for w in words) == sorted(cli.ACTIONS)
    for groups, about in ((got, {k: v[1] for k, v in cli.COMMANDS.items()}), (folder, cli.ACTIONS)):
        lines = [(w, x) for _, shown, words in groups for w, x in zip(words, shown, strict=True)]
        assert all(re.fullmatch(rf"{w} +-- {re.escape(about[w])}", x) for w, x in lines)
        assert len({x.index(" -- ") for _, x in lines}) == 1  # one column for every group


def test_setting_values_are_offered_by_setting(box):
    """mode and reminder offer their own words with what they mean; every other setting is typed freely."""
    import re
    import subprocess

    from reimb import cli, config

    assert list(cli.VALUES["mode"]) == list(config.MODES)
    tab = box.run("--print-completion", "zsh")
    function = re.search(r"^_reimb_value\(\) \{\n.*?^\}$", tab, re.M | re.S).group(0)
    assert '"' + ":设置的值:_reimb_value" + '"' in tab

    def offered(*words) -> dict[str, str]:
        """What zsh hands to its list, a colon inside a word written \\:"""
        script = function + '\n_message() { }\n_describe() { print -rl -- ${(P)4} }\nwords=( "$@" "" ); CURRENT=$#words; _reimb_value'
        out = subprocess.run(["zsh", "-fc", script, "zsh", *words], capture_output=True, text=True)
        assert not out.stderr
        pairs = [re.fullmatch(r"((?:[^:\\]|\\.)*):(.*)", x).groups() for x in out.stdout.splitlines()]
        return {w.replace("\\:", ":"): about for w, about in pairs}

    for key in config.KEYS:
        assert offered("config", "set", key) == offered("config", "-n", "set", key, "-y") == cli.VALUES.get(key, {}), key
    text = box.run("config", "-h")
    for key, words in cli.VALUES.items():
        assert all(re.search(rf"^ +{key} {w} +{re.escape(about)}$", text, re.M) for w, about in words.items())
    for key, value in (("reminder", "08:30"), ("reminder", "off"), ("reminder", "10:00"), ("mode", "auto"), ("mode", "manual"), ("mode", "remind"), ("person", "off")):
        box.run("config", "set", key, value, "-y")
    box.run("config", "set", "mode", "off", "-y", ok=1)
    box.run("config", "set", "reminder", "auto", "-y", ok=1)


def test_pack_says_when_the_month_is_needed(box):
    text = box.run("pack", "-h")
    assert "打包时默认全部，标记状态时需指定" in text and text.count("（需指定月份）") == 3
    for flag in ("--submitted", "--not-submitted", "--returned"):
        assert "写上月份" in box.run("pack", flag, "-y", ok=1)


def test_layouts_that_real_invoices_have():
    from reimb import invoice

    words = invoice.in_words
    assert [words(x) for x in ("叁佰圆整", "肆拾叁圆陆角壹分", "壹仟零伍圆零叁分", "壹万贰仟元整", "拾陆圆捌角整", "伍角整", "没有")] == [30000, 4361, 100503, 1200000, 1680, 50, None]
    head = f"电子发票 发票号码：{number(1)} 2026年11月05日 {COMPANY} {TAX} "
    read = lambda t: invoice.from_text(head + t, COMPANY, TAX)
    assert (d := read("43.61¥ 1.27¥ 42.34¥ 肆拾叁圆陆角壹分 *交通运输服务*客运服务费")).amount == 4361 and not d.issues  # the sign after the figure
    assert (d := read("¥90.61 ¥8.93 ¥-0.47 ¥-0.04 ¥90.14 ¥8.89 ¥99.03")).amount == 9903 and not d.issues  # a discount line
    assert "红字或负数发票" in read("¥-90.14 ¥-8.89 ¥-99.03").issues
    assert invoice.category("*金融服务*意外-航空铁路意外-应税") == "保险"
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("Doc_0/Pages/Page_0/Content.xml", "<ofd:Page xmlns:ofd='http://www.ofdspec.org/2016'>" + "".join(
            f"<ofd:TextCode X='1'><![CDATA[{t}]]></ofd:TextCode>" for t in text(1, "200.00").split()) + "</ofd:Page>")
    d = invoice.read("a.ofd", b.getvalue(), COMPANY, TAX)
    assert (d.number, d.amount, d.day, d.issues) == (number(1), 20000, "2026-11-05", [])


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Vision")
def test_image_is_read_by_its_qr_code(box):
    picture(box.down / "IMG_1.png", 7, "32.00")
    picture(box.down / "别家.png", 8, "40.00", company="另一家贸易有限公司", tax="91440000MA99999999")
    picture(box.down / "改过.png", 9, "50.00", shown="60.00")
    (box.down / "7.xml").write_bytes(xml(7, "32.00"))
    out = box.run("collect", "-y")
    assert "别家.png：图片上读不到公司税号" in out and "改过.png：二维码和图上的票号或金额对不上" in out
    v = box.rec["invoices"]
    assert list(v) == [number(7)] and v[number(7)]["amount"] == 3200 and len(v[number(7)]["files"]) == 2  # one with its XML


def test_unwinding_puts_every_file_back(legacy_box):
    box = legacy_box
    import subprocess
    import sys
    from pathlib import Path

    legacy(box)
    for n, cash in ((6, "900.00"), (7, "1300.00")):
        (box.down / f"{n}.xml").write_bytes(xml(n, cash))
    seen = box.files()
    box.run("collect", "-y")
    box.run("sort", "--no-claims", "-y")
    box.run("pack", "202611", "-y")
    box.run("archive", "202610", "-y")
    tool = Path(__file__).parents[1] / "tools/unwind.py"
    r = subprocess.run([sys.executable, tool, box.home, "--go"], env=box.env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert {k: v for k, v in box.files().items() if "/.reimb/" not in k and "/打包/" not in k} == seen


def test_hand_edited_sheet_blocks_packing_until_imported_again(legacy_box):
    box = legacy_box
    box.give((1, "8.20"))
    f = sheet(box.root / "202611.xlsx", ("2026-11-05", 8.2, "打车", "发票"))
    box.run("import", f, "-y")
    made = box.home / "202611/费用报销/202611报销.xlsx"
    good = made.read_bytes()
    sheet(made, ("2026-11-05", 88.2, "打车", "发票"))
    assert "被手工改过" in box.run("pack", "-y", ok=1)
    box.run("import", f, "-y")
    from reimb import book
    assert book.read(made).spent == 820 and book.read(next((box.home / ".reimb/撤下").rglob("202611报销.xlsx"))).spent == 8820
    box.run("pack", "-y")


# ── records.json lost ──


@pytest.fixture
def kept(legacy_box):
    box = legacy_box
    """202610 handed in; an invoice reserved out of the pool, which leaves no trace in any file; 202611 still open."""
    box.give((1, "1200.00"))
    box.run("sort", "202610", "--no-claims", "-y")
    box.run("pack", "202610", "-y")
    box.run("pack", "202610", "--submitted", "-y")
    box.give((2, "1300.00"))
    box.run("sort", "--reserve", number(2), "--until", "202610", "-y")
    assert box.rec["invoices"][number(2)]["reserve"]
    return box


def lose(box):
    (box.home / ".reimb/records.json").unlink()


def marker(box):
    return next((box.user / ".local/state/reimb").glob("*.last"))


WRITES = (("sort", "202611", "--no-claims"), ("collect",), ("pack",), ("archive", "202610"), ("pack", "202610", "--not-submitted"))


def refused(box):
    """Every command that writes stops, and nothing moves."""
    seen = box.files()
    for args in WRITES:
        assert "reimb folder recover" in box.run(*args, "-y", ok=1), args
        assert "reimb folder recover" in box.run(*args, "-n", ok=1), args
    f = sheet(box.root / "202611.xlsx", ("2026-11-05", 1300, "餐费", "发票"))
    assert "reimb folder recover" in box.run("import", f, "-y", ok=1)
    f.unlink()
    assert box.files() == seen
    assert "下一步    reimb folder recover" in box.run() and "记录" in box.run("check", ok=1)


def test_last_backup_is_used_and_keeps_what_was_reserved(kept):
    before = kept.rec
    lose(kept)
    assert "最后一份备份" in kept.run()
    assert not (kept.home / ".reimb/records.json").exists()  # looking puts nothing back
    kept.run("sort", "202611", "--no-claims", "-y")
    assert kept.use(2) == (POOL, "") and kept.rec["invoices"][number(2)]["reserve"]
    assert kept.rec["packages"]["202610/定额报销"]["state"] == before["packages"]["202610/定额报销"]["state"] == "submitted"


def test_recover_puts_the_same_records_back(kept):
    before = kept.rec
    lose(kept)
    assert "不能确认" not in kept.run("folder", "recover", "-y")
    assert {k: v for k, v in kept.rec.items() if k != "log"} == {k: v for k, v in before.items() if k != "log"}
    assert "记录还在" in kept.run("folder", "recover", "-y", ok=1)


@pytest.mark.parametrize("how", ["no marker", "newest backup gone", "files moved on", "no backup", "nothing left"])
def test_unsure_records_stop_every_write(kept, how):
    backups = sorted((kept.home / ".reimb/记录备份").glob("*.json"))
    if how == "no marker":
        marker(kept).unlink()
    elif how == "newest backup gone":  # the one that knows of the reservation
        backups[-1].unlink()
    elif how == "files moved on":
        f = kept.home / kept.rec["invoices"][number(2)]["files"][0]["path"]
        (kept.home / "202611/定额报销").mkdir(parents=True)
        f.rename(kept.home / "202611/定额报销" / f.name)
    else:
        shutil.rmtree(kept.home / ".reimb/记录备份")
    if how == "nothing left":
        shutil.rmtree(kept.home / ".reimb")
        marker(kept).unlink()
    else:
        lose(kept)
    refused(kept)
    if how == "no marker":
        assert "不能确认这是最后一份" in kept.run("folder", "recover", "-y")
        kept.run("sort", "202611", "--no-claims", "-y")
        assert kept.use(2) == (POOL, "")
    elif how in ("no backup", "nothing left"):
        assert "会丢" in kept.run("folder", "recover", "--from-files", "-y")
        assert "没记录交没交" in kept.run("pack", "202610", "-y")  # locked until the user says


def test_lost_records_in_auto_mode_collect_nothing(kept):
    marker(kept).unlink()
    lose(kept)
    kept.run("config", "set", "mode", "auto", "-y")
    (kept.down / "5.xml").write_bytes(xml(5, "50.00"))
    seen = kept.files()
    out = kept.run("_daily")
    assert "reimb folder recover" in out and (kept.down / "5.xml").exists()
    assert {k: v for k, v in kept.files().items() if k != "told.txt"} == {k: v for k, v in seen.items() if k != "told.txt"}
    assert "recover" not in kept.run("_daily")  # said once


def test_corrected_paid_month_survives_lost_records(legacy_box):
    box = legacy_box
    box.give((1, "950.00"), (2, "300.00"))
    box.run("sort", "202611", "--no-claims", "-y")
    box.run("pack", "-y")
    box.run("archive", "202611", "-y")
    box.run("import", sheet(box.root / "202612.xlsx", ("2026-12-02", 300, number(2), "发票")), "--correct", "202611=财务邮件同意冲正", "-y")
    before = box.rec
    assert "财务邮件同意冲正" in json.dumps(before, ensure_ascii=False)
    lose(box)
    box.run("folder", "recover", "-y")
    assert {k: v for k, v in box.rec.items() if k != "log"} == {k: v for k, v in before.items() if k != "log"}
    assert box.rec["log"][:-1] == before["log"]


def test_interrupted_run_leaves_the_backup_trustworthy(kept):
    """Rolled back: the records as they were are the last word again."""
    (kept.down / "5.xml").write_bytes(xml(5, "50.00"))
    code = ("import os, sys\nfrom reimb import cli, store\nreal = store.rename\n"
            "def cut(a, b):\n    real(a, b)\n    os._exit(9)\nstore.rename = cut\nsys.exit(cli.main(['collect', '-y']))")
    import subprocess
    assert subprocess.run([sys.executable, "-c", code], env=kept.env, capture_output=True).returncode == 9
    assert not list((kept.user / ".local/state/reimb").glob("*.last"))
    assert "已还原" in kept.run("folder", "recover", "-y", ok=1)  # the records are there
    lose(kept)
    assert "最后一份备份" in kept.run()


# ── image recognition that fails ──


def fake(box, script):
    """An osascript that does as told, ahead of the real one."""
    d = box.root / "bin"
    d.mkdir(exist_ok=True)
    (d / "osascript").write_text(f"#!/bin/sh\n{script}\n")
    (d / "osascript").chmod(0o755)
    return {"PATH": f"{d}:{box.env['PATH']}"}


FAILS = {"denied": "echo 'execution error: Error: Error: 沙箱不允许 (-2700)' >&2; exit 1", "silent exit": "exit 3",
         "garbage": "echo 'not json'", "empty": "exit 0", "half an answer": "echo '{\"text\": []}'"}


@pytest.mark.parametrize("script", FAILS.values(), ids=FAILS)
def test_failed_recognition_is_reported_and_tried_again(box, script):
    (box.down / "IMG_1.png").write_bytes(b"p1")  # an ordinary name: nothing else hints at an invoice
    zipped(box.down / "图.zip", {"IMG_2.jpg": b"p2"})
    (box.down / "发票金额32.00元.png").write_bytes(b"p3")
    (box.down / "1.xml").write_bytes(xml(1, "10.00"))
    bad = fake(box, script)
    assert "没看成    3 张图片" in box.run(**bad)
    out = box.run("collect", "-y", **bad)
    assert "3 张图片没有识别成功" in out and "IMG_1.png" in out
    assert list(box.rec["invoices"]) == [number(1)] and (box.down / "发票金额32.00元.png").exists()
    good = fake(box, f"""echo '{{"text": ["发票号码:{number(2)}", "名称:{COMPANY}", "{TAX}", "¥20.00"], "codes": ["01,32,,{number(2)},20.00,20261105,,AB12"]}}'""")
    assert "没有识别成功" not in box.run("collect", "-y", **good)  # the failure was not remembered
    assert number(2) in box.rec["invoices"]


def test_seen_without_an_invoice_is_not_a_failure(box):
    (box.down / "IMG_1.png").write_bytes(b"p1")
    ok = fake(box, """echo '{"text": ["一只猫"], "codes": []}'""")
    assert "没看成" not in box.run(**ok) and "没有要改的" in box.run("collect", "-y", **ok)
    assert "没看成" not in box.run(**fake(box, "exit 1"))  # looked at before, and remembered


def test_failed_recognition_timeout_and_giving_up(monkeypatch):
    from reimb import invoice

    calls = []

    def slow(*a, **k):
        calls.append(1)
        raise invoice.subprocess.TimeoutExpired("osascript", k["timeout"])
    monkeypatch.setattr(invoice, "_failures", [])
    monkeypatch.setattr(invoice.subprocess, "run", slow)
    docs = [invoice.read("IMG.png", b"x", COMPANY, TAX) for _ in range(5)]
    assert all("120 秒" in d.unseen and d.issues for d in docs) and len(calls) == 2  # not two minutes for each of them


def test_a_person_can_still_accept_an_unseen_image(box):
    f = box.down / "IMG_1.png"
    f.write_bytes(b"p1")
    box.run("collect", "--accept", f"{f}=32", "-y", **fake(box, "exit 1"))
    (v,) = box.rec["invoices"].values()
    assert v["amount"] == 3200 and not v["issues"]


def test_daily_says_once_that_images_were_not_seen(box):
    (box.down / "IMG_1.png").write_bytes(b"p1")
    bad = fake(box, "exit 1")
    assert "1 张图片没识别成功" in box.run("_daily", **bad)
    assert "没识别成功" not in box.run("_daily", **bad)
    box.run("config", "set", "mode", "auto", "-y")
    box.run("_daily", **bad)
    assert (box.down / "IMG_1.png").exists() and not (box.home / ".reimb/records.json").exists()


def test_unseen_image_already_filed_stops_writes(box):
    """Its number can't be compared and its amount may be wrong, so totals and duplicates are not known."""
    legacy(box)
    (box.down / "7.xml").write_bytes(xml(7, "900.00"))
    seen = box.files()
    bad = fake(box, "exit 1")
    for args in (("collect",), ("sort",)):
        assert "没识别成功" in box.run(*args, "-y", ok=1, **bad)
    assert {k: v for k, v in box.files().items() if not k.startswith("bin/")} == seen
    box.run("collect", "-y")


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Vision")
def test_real_recognition_tells_a_plain_picture_from_no_service(tmp_path, monkeypatch):
    """The real script: a picture without an invoice is seen; kept from the system's services, it fails out loud."""
    import subprocess

    from reimb import invoice

    picture(tmp_path / "a.png", 7, "32.00")
    data = (tmp_path / "a.png").read_bytes()
    monkeypatch.setattr(invoice, "_failures", [])
    assert invoice.see(data, ".png")[1] and invoice.see(b"not a picture", ".png") == ([], [])
    real = subprocess.run
    monkeypatch.setattr(invoice.subprocess, "run", lambda cmd, **k: real(["sandbox-exec", "-p", "(version 1)(allow default)(deny mach-lookup)", *cmd], **k))
    with pytest.raises(invoice.Unseen):
        invoice.see(data, ".png")


def test_month_review_without_ai(legacy_box, tmp_path):
    box = legacy_box
    assert "配票" in box.run("help", "配票")
    assert "设置" in box.run("doctor")
    assert not json.loads(box.run("capabilities", "--json"))["外部模型"]
    box.give((1, "300"), (2, "300"))
    f = sheet(tmp_path / "202611.xlsx", ("2026-11-06", 300, "餐费", "发票"))
    before = box.rec
    assert "选 1–" not in box.talk("import", f, "-n", say=["1", "n"])
    preview = json.loads(box.run("import", f, "-n", "--json"))
    assert not preview["已执行"] and len(preview["待配"]["202611"][0]["候选"]) == 2
    assert before == box.rec
    box.run("import", f, "-y")
    assert "202611" in box.run("_tab", "month")
    assert number(1) in box.run("_tab", "pick")
    assert r":月份\:行号=票号:_reimb_pick" in box.run("--print-completion", "zsh")
    assert "300.00" in box.run("list")
    info = json.loads(box.run("show", "202611", "--json"))
    assert info["待配"] == 1 and info["待选"][0]["行号"] == 2
    box.run("sort", "202611", "--pick", "202611:2=" + number(1), "-y")
    assert json.loads(box.run("--json", "show", "202611"))["待配"] == 0
    assert "sort" in box.run("history")
    out = tmp_path / "模板.xlsx"
    box.run("template", "-o", out, "-n")
    assert not out.exists()
    box.run("template", "-o", out, "-y")
    assert out.is_file()
    box.run("template", "-o", out, "-y", ok=1)


def test_month_table_alignment():
    import unicodedata
    from reimb.inspectors import month_table

    rows = [
        {"月份": "202612", "实报": "未导入", "费用包": "未打包", "待配": 0,
         "定额": "259.32", "定额包": "没记录交没交", "差额": "940.68"},
        {"月份": "202608", "实报": "123456.78", "费用包": "已报销", "待配": 0,
         "定额": "1309.33", "定额包": "已交财务", "差额": "0.00"},
    ]

    def width(text):
        return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)

    header, rule, first, second, _, note = month_table(rows, 80).splitlines()
    assert len({width(s) for s in (header, rule, first, second)}) == 1
    assert [width(s) for s in first.split("│")] == [width(s) for s in second.split("│")]
    assert "未导入" in first and "待确认" in first and "已打包" in note
    assert "已提交" in second and "123456.78" in second
    assert rows[0]["定额包"] == "没记录交没交"
    narrow = month_table(rows, 32)
    assert all(width(s) <= 32 for s in narrow.splitlines())
    assert "940.68" in narrow and "123456.78" in narrow


def test_import_formula_template(legacy_box):
    box = legacy_box
    from openpyxl import load_workbook
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    from reimb import book

    template = box.home / "报销模板.xlsx"
    base = book._blank()
    ws = base.active
    ws.insert_rows(3, 41)
    ws["A2"] = '=IF(COUNT(C2:D2)=0,"",ROW()-1)'
    ws["E2"] = '=IF(COUNT(C2:D2)=0,"",ROUND(SUM(C$2:C2)-SUM(D$2:D2),2))'
    ws["B3"].fill = PatternFill("solid", fgColor="FF123456")
    ws["K1"].fill = PatternFill("solid", fgColor="FF008877")
    ws.column_dimensions["J"].width = 19
    ws.page_setup.fitToHeight = 1
    for col, name in [("J", "停车费"), ("M", "收据")]:
        for i, label in enumerate([name, book.BLANK, "总计"], 2):
            ws[f"{col}{i}"] = label
    ws.conditional_formatting.add("K4", FormulaRule(formula=["K4<>$D$44"]))
    ws.conditional_formatting.add("G2:H43", FormulaRule(formula=['G2=""']))
    ws.add_data_validation(DataValidation(type="custom", formula1="ISNUMBER(C2)", sqref="C2:D43"))
    base.save(template)
    f = box.root / "202611.xlsx"
    row = ("2026-11-01", 12.5, "费用", "收据", "新分类")
    sheet(f, row, row)
    box.run("import", f, "-y")
    made = box.home / "202611/费用报销/202611报销.xlsx"
    out = load_workbook(made).active
    assert out["B3"].fill.fgColor.rgb == "FF123456" and out["K1"].fill.fgColor.rgb == "FF008877"
    assert out["E3"].value == '=IF(COUNT(C3:D3)=0,"",ROUND(SUM(C$2:C3)-SUM(D$2:D3),2))'
    assert out["J3"].value == "新分类" and out.column_dimensions["J"].width == 19
    assert out.conditional_formatting["K5"][0].formula == ["K5<>$D$4"]
    assert out.conditional_formatting["G2:H3"]
    assert {str(d.sqref) for d in out.data_validations.dataValidation} == {"C2:D3", "G2:G3", "H2:H3"}
    assert load_workbook(made, data_only=True).active["K5"].value == 25
    assert out.page_setup.fitToHeight == 1
    ws.column_dimensions["J"].width = 23
    base.save(template)
    assert "重新生成" in box.run("import", f, "-n")
    assert load_workbook(made).active.column_dimensions["J"].width == 19
    box.run("import", f, "-y")
    assert load_workbook(made).active.column_dimensions["J"].width == 23
    assert "没有要改的" in box.run("import", f, "-y")
    sheet(f, *([row] * 45))
    box.run("import", f, "-y")
    out = load_workbook(made).active
    assert out["A47"].value == "合计" and out.page_setup.fitToHeight == 0
    assert out.conditional_formatting["K5"][0].formula == ["K5<>$D$47"]
    assert out.conditional_formatting["G2:H46"] and "$D$46" in out["K3"].value
    assert load_workbook(made, data_only=True).active["D47"].value == 562.5
    box.run("pack", "-y")
    ws.column_dimensions["J"].width = 25
    base.save(template)
    packed = box.files()
    assert "已打包" in box.run("import", f, "-y")
    assert box.packs() and box.files() == packed


def test_import_cross_month_period(legacy_box):
    box = legacy_box
    assert "202608-12" in box.run("help", "跨月")
    from reimb import book
    f = sheet(box.root / "报销单--float-demo-20260831.xlsx",
              ("2026-12-03", 20, "餐费", "收据"), ("2026-08-10", 100, "备用金", "收入"),
              ("2026-09-02", 15, "车费", "无"))
    seen = box.files()
    assert "合并到 202612" in box.run("import", f, "-n")
    assert "选中 2/3 行" in box.run("import", f, "--month", "202609-12", "-n")
    assert "没有报销明细" in box.run("import", f, "--month", "202610-11", "-y", ok=1)
    for bad in ("202612-08", "202608-13", "202608-202601", "202608-"):
        assert "月份范围" in box.run("import", f, "--month", bad, "-n", ok=2)
    assert seen == box.files()
    box.run("import", f, "--month", "202608-12", "-y")
    dst = box.home / "202612/费用报销/202612报销.xlsx"
    made = book.read(dst)
    assert (made.spent, made.received) == (3500, 10000)
    assert [r["day"] for r in made.rows] == ["2026-12-03", "2026-08-10", "2026-09-02"]
    assert "没有要改的" in box.run("import", f, "-y")
    assert "未覆盖原表" in box.run("import", f, "--month", "202612-12", "-y", ok=1)


def test_import_cross_year_filter_keeps_source_lines(legacy_box):
    box = legacy_box
    f = sheet(box.root / "账单.xlsx", ("2026-11-04", 10, "旧", "无"), ("2026-12-01", 20, "餐费", "发票"),
              ("2027-01-02", 30, "交通", "收据"))
    box.run("import", f, "--month", "202612-202701", "--pick", "3=无", "-y")
    rows = box.rec["claims"]["202701"]["rows"]
    assert [(r["line"], r["voucher"]) for r in rows] == [(3, "无"), (4, "收据")]


def test_import_checks_old_claim_dates_across_folders(legacy_box):
    box = legacy_box
    old = box.home / "已报销/甲_202608_报销发票（20.00元）"
    old.mkdir(parents=True)
    (old / "票.xml").write_bytes(xml(1, "20.00"))
    sheet(old / "202608报销.xlsx", ("2026-09-03", 20, "旧备注", "收据"))
    box.run("collect", "-y")
    f = sheet(box.root / "账单.xlsx", ("2026-09-03", 20, "新备注", "收据"), ("2026-12-03", 30, "交通", "无"))
    assert "可能重复报销" in box.run("import", f, "-n")
    assert "可能重复报销" in box.run("import", f, "-y", ok=1)
    assert not (box.home / "202612").exists()
    assert "选中 1/2 行" in box.run("import", f, "--month", "202610-12", "-n")


@pytest.mark.parametrize("with_zip", [True, False])
def test_submitted_legacy_statement_and_incremental_import(legacy_box, with_zip):
    box = legacy_box
    folder = box.home / "已提交/甲_202608_报销发票（20.00元）"
    folder.mkdir(parents=True)
    (folder / "票.xml").write_bytes(xml(1, "20.00"))
    old = sheet(folder / "202608报销.xlsx", ("2026-09-03", 20, "旧备注", "发票"))
    if with_zip:
        zipped(folder.parent / (folder.name + ".zip"), {f"{folder.name}/{p.name}": p.read_bytes() for p in folder.iterdir()})
    f = sheet(box.root / "累计.xlsx", ("2026-09-03", 20, "新备注", "发票"), ("2026-10-27", 30, "其他", "收据"),
              ("2026-12-05", -2, "退款", "无"))
    assert "已提交" in box.run("list")
    assert "--from-date 2026-10-27" in box.run("import", f, "-y", ok=1)
    assert "日期写成" in box.run("import", f, "--from-date", "2026-02-30", "-n", ok=2)
    assert "没有明细" in box.run("import", f, "--from-date", "2027-01-01", "-n", ok=1)
    args = ("import", f, "--month", "202608-12", "--from-date", "2026-10-27")
    before = box.files()
    assert "选中 2/3 行" in box.run(*args, "-n")
    assert box.files() == before
    assert "28.00 元" in box.run(*args, "-y")
    assert box.rec["packages"]["202608/费用报销"]["state"] == "submitted"
    assert box.use(1) == (C, "202608")
    assert [r["line"] for r in box.rec["claims"]["202612"]["rows"]] == [3, 4]
    assert "没有要改的" in box.run(*args, "-y")
    box.run("archive", "202608", "-y")
    assert box.rec["packages"]["202608/费用报销"]["state"] == "paid"
    assert not old.exists() and (box.home / "已报销/2026/202608" / folder.name / old.name).is_file()
    assert box.rec["invoices"][number(1)]["files"][0]["path"].startswith("已报销/2026/202608/")
    assert "可能重复报销" in box.run("import", f, "-y", ok=1)


def test_import_summary_and_next_step(legacy_box):
    box = legacy_box
    f = sheet(box.root / "202612.xlsx", *[("2026-12-01", n, "餐费", "发票") for n in range(1, 12)])
    preview = box.run("import", f, "-n")
    assert "待配 11 行" in preview and "未导入" in preview and "第 12 行" not in preview
    assert "第 12 行" in box.run("import", f, "--details", "-n")
    assert "第 12 行" in box.run("import", f, "--json", "-n")
    result = box.run("import", f, "-y")
    assert "已导入 202612" in result and "reimb show 202612" in result


def test_inbox_import_and_sort(legacy_box):
    box = legacy_box
    inbox = box.home / "Inbox"
    inbox.mkdir()
    assert "Inbox  ~/Downloads" in box.run("folder")
    box.run("folder", "inbox", inbox, "-y")
    assert "~/Downloads" not in box.run("folder")
    for i, amount in enumerate(["22.50", "1200.00", "30.00", "30.00"], 1):
        (inbox / f"{i}.xml").write_bytes(xml(i, amount, "2026-12-02"))
    box.run("collect", "-y")
    assert not list(inbox.iterdir())
    assert all(box.use(i) == (POOL, "") for i in range(1, 5))
    f = sheet(box.root / "累计.xlsx", ("2026-12-02", 22.5, "快递", ""), ("2026-12-02", 30, "交通", "发票"))
    out = box.talk("import", f, say=["y"])
    assert "用哪张" not in out and "202612/费用报销" in out
    assert {p.name for p in (box.home / "202612/费用报销").iterdir()} == {"202612报销.xlsx", "发票金额22.50元.xml"}
    box.run("sort", "-y")
    assert "1 行待配" in box.run("sort", "-n")
    assert "2 张同额" in box.run("sort", "-n", "--details")
    assert box.use(2) == (POOL, "")
    import openpyxl
    path = box.home / "202612/202612配票核对.xlsx"
    wb = openpyxl.load_workbook(path)
    wb.active["F4"] = "收据"
    wb.save(path)
    box.run("sort", "-y")
    assert not path.exists()
    assert box.use(1) == (C, "202612") and box.use(2) == (Q, "202612")
    assert box.use(3) == box.use(4) == (POOL, "")


def test_plain_import_confirms_cumulative_cutoff(legacy_box):
    box = legacy_box
    folder = box.home / "已提交/甲_202608_报销发票（30.00元）"
    folder.mkdir(parents=True)
    (folder / "票.xml").write_bytes(xml(1, "30.00"))
    rows = [("2026-08-03", 20, "旧", "发票"), ("2026-09-03", 10, "交通", "收据")]
    sheet(folder / "202608报销.xlsx", *rows)
    f = sheet(box.root / "累计.xlsx", *rows, ("2026-12-01", 5, "快递", "发票"))
    assert "可能重复报销" in box.run("import", f, "-y", ok=1)
    assert "拟从 2026-12-01" in box.run("import", f, "-n")
    assert "确认只导入" in box.talk("import", f, say=["n"])
    assert not (box.home / "202612").exists()
    box.talk("import", f, say=["y"])
    assert [r["line"] for r in box.rec["claims"]["202612"]["rows"]] == [4]
    assert box.use(1) == (C, "202608")


def test_review_split_and_format(legacy_box):
    box = legacy_box
    import openpyxl
    from reimb import book

    f = sheet(box.root / "账.xlsx", ("2026-12-02", 53, "快递", "发票"), ("2026-12-03", 80, "交通", ""))
    box.run("format", f, "-n")
    dst = box.root / "账_格式化.xlsx"
    assert not dst.exists()
    box.run("format", f, "-y")
    assert book.read(dst).spent == 13300 and not (box.home / "202612").exists()
    assert "不覆盖" in box.run("format", f, "-y", ok=1)
    box.give((1, "23.00"), (2, "30.00"), (3, "1200.00"))
    box.run("import", dst, "-y")
    path = box.home / "202612/202612配票核对.xlsx"
    wb = openpyxl.load_workbook(path)
    assert "、" in wb.active["G4"].value and wb["待分配"].max_row == 6
    wb.active["F4"] = number(1)
    wb.save(path)
    assert "合计" in box.run("sort", "-y", ok=1)
    wb.active["F4"] = f"{number(1)}，{number(2)}"
    wb.save(path)
    assert "暂不分配" in box.run("sort", "-y")
    assert box.use(1) == box.use(2) == (C, "202612") and box.use(3) == (POOL, "")
    wb = openpyxl.load_workbook(path)
    assert wb.active.max_row == 4 and wb.active["C4"].value == "交通"
    wb.active["F4"] = "无"
    wb.save(path)
    box.run("sort", "-n")
    assert box.use(3) == (POOL, "")
    box.run("sort", "-y")
    assert box.use(3) == (Q, "202612") and not path.exists()
    assert book.read(box.home / "202612/费用报销/202612报销.xlsx").rows[1]["voucher"] == "无"


def test_optional_ranking_cannot_make_a_pick(monkeypatch):
    from reimb import suggest

    class Local:
        def request(self, *args):
            assert "秘密" not in str(args)

        def getresponse(self):
            return self

        status = 200

        def read(self, limit):
            return b'{"response":"{\\"choice\\":2}"}'

        def close(self):
            pass

    monkeypatch.setattr(suggest.http.client, "HTTPConnection", lambda *a, **kw: Local())
    row = dict(day="2026-12-01", type="快递", amount=100, note="秘密")
    data = {i: dict(day=row["day"], category="快递", amount=v) for i, v in enumerate([50, 50, 30, 70])}
    groups = suggest.options(row, data)
    assert len(groups) == 2
    assert suggest.rank("", row, data, groups) is None
    assert suggest.rank("test", row, data, groups) == 1
