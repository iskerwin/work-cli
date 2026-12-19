"""公司之间、共享库、级别：每条读取路径都不能看到范围外的内容。"""
import json
import shutil

import pytest
from conftest import titles

from kb import cli, config, store, tui

MARK = "乙方独有词汇"


@pytest.fixture
def two(libs, run, js, new):
    """乙公司一篇笔记、一份来源文件；甲公司和共享各一篇。"""
    b = new("故障案例", f"{MARK}案例", "--company", "乙公司", "--library", "乙库", "--set", "项目=乙项目", "--set", "标签=乙标签", body="")
    (libs / "来源/乙库" / f"{MARK}资料.md").write_text(f"{MARK} 网关\n")
    a = new("产品", "甲网关", "--library", "甲库", "--set", "型号=AA-1")
    s = new("产品", "共享网关", "--library", "共享", "--set", "型号=SS-1")
    run("refresh")
    return {"甲": a, "乙": b, "共享": s}


def test_no_read_path_shows_the_other_company(two, libs, run, js, capsys, monkeypatch):
    b = two["乙"]
    for args in (["find", MARK], ["find", "网关"], ["find", "乙项目"], ["list"], ["list", "--by", "项目"], ["list", "--by", "标签"], ["list", "--by", "库"], ["check"], ["history", "--steps"], ["refresh"], ["lookup", "x"]):
        out = run(*args)
        assert MARK not in out.replace(f"没有找到（{MARK}", "") and "乙" not in out.replace(MARK, ""), args
    for args in (["show", b], ["open", b, "--print"], ["export", b], ["ai", b], ["version", b], ["edit", b, "--set", "摘要=x"], ["link", two["甲"], "参考", b], ["find", "网关", "--library", "乙库"]):
        out = run(*args, code=0 if args[0] == "find" else 2)
        assert "乙项目" not in out and "乙标签" not in out
    assert b not in json.dumps(js("list"), ensure_ascii=False)
    monkeypatch.setenv("KB_TUI_SCOPE", "--company 甲公司 --level 机密")
    monkeypatch.setenv("KB_TUI_STATE", str(libs))
    for args in (["rows", MARK], ["rows", ""], ["preview", b]):
        tui.helper(args)
        assert MARK not in capsys.readouterr().out.replace(f"全部:{MARK}\n", "")  # 行尾是自己输入的查询
    assert titles(js("find", MARK, "--company", "乙公司")["结果"])[0].startswith(MARK)


def test_completion_never_lists_stored_names(two, run):
    assert MARK not in run("--print-completion") and "甲库" not in run("--print-completion")


def test_undo_of_another_company_is_not_reachable(two, run, js):
    op = js("history", "--company", "乙公司")[0]["id"]
    only_b = next(o["id"] for o in js("history", "--company", "乙公司") if o["库"] == "乙库")
    assert op and "当前范围里没有操作" in run("undo", only_b, "--yes", code=2)


def test_out_of_scope_database_is_not_opened(two, js, monkeypatch):
    opened = []
    real = store.connect
    monkeypatch.setattr(store, "connect", lambda lib: opened.append(lib.name) or real(lib))
    js("find", "网关")
    assert set(opened) == {"共享", "甲库"}


def test_level_hides_confidential_everywhere(libs, run, js, new):
    low = new("自由笔记", "普通说明", "--library", "甲库")
    i = new("自由笔记", "绝密安排", "--library", "甲库", "--set", "级别=机密", "--set", "标签=绝密标签")
    run("link", low, "参考", i, "--level", "机密", "--yes")
    run("version", i, "save", "--note", "初版说明文字", "--level", "机密", "--yes")
    for args in (["find", "绝密"], ["list"], ["list", "--by", "标签"], ["show", low], ["history", "--steps"], ["check"]):
        out = run(*args, code=1 if args[0] == "check" else 0)
        assert "绝密安排" not in out and "绝密标签" not in out and "初版说明文字" not in out, args
    assert "不在当前范围" in run("show", low)
    assert titles(js("find", "绝密", "--level", "机密")["结果"]) == ["绝密安排"]


def test_content_raises_the_level_by_itself(libs, run, js):
    src = libs / "来源/甲库"
    (src / "价格.md").write_text("烟感底价 35 元\n")
    (src / "规划.md").write_text("---\n级别: 公开\n---\n网关 192.168.1.1\n")
    run("refresh")
    assert js("find", "烟感底价")["结果"] == []
    assert js("find", "烟感底价", "--level", "机密")["结果"][0]["级别"] == "机密"
    assert js("find", "网关", "--level", "公开")["结果"] == [] and js("find", "网关")["结果"][0]["级别"] == "内部"


def test_raised_level_takes_effect_before_any_refresh(libs, run, js, new):
    new("自由笔记", "临时说明", "--library", "甲库")
    at = next((libs / "库/甲库").rglob("临时说明.md"))
    at.write_text(at.read_text().replace("标题:", "级别: 机密\n标题:"))
    assert js("find", "临时说明")["结果"] == [] and js("list") == []


def test_edited_source_file_is_hidden_until_it_is_read_again(libs, run, js):
    f = libs / "来源/甲库/说明.md"
    f.write_text("蓝色外壳\n")
    run("refresh")
    f.write_text("蓝色外壳，底价 9 元\n")
    got = js("find", "蓝色外壳")
    assert got["结果"] == [] and "改过" in got["提示"][0]
    run("refresh")
    assert js("find", "蓝色外壳")["结果"] == []


def test_confidential_file_moved_or_copied_to_shared_stays_out(libs, run, js):
    a, s = libs / "来源/甲库/清单.md", libs / "来源/共享/清单.md"
    a.write_text("内容甲乙丙\n")
    run("refresh")
    run("edit", "清单", "--set", "级别=机密", "--yes")
    run("refresh")
    shutil.copy(a, s)
    run("refresh")
    assert len(js("find", "内容甲乙丙", "--level", "机密")["结果"]) == 1
    a.unlink()
    run("refresh", "--rebuild")  # 移走之后重建，仍然认得
    got = js("find", "清单", "--level", "机密")["结果"]
    assert [r["库"] for r in got] == ["甲库"] and got[0]["说明"] == "原件不在"
    shutil.copy(s, libs / "来源/乙库/别名.md")
    run("refresh")
    assert js("find", "内容甲乙丙", "--company", "乙公司", "--level", "机密")["结果"] == []


def test_copy_in_the_same_library_follows_the_card_level(libs, run, js):
    src = libs / "来源/甲库"
    (src / "a.md").write_text("同样的正文\n")
    run("refresh")
    run("edit", "a", "--set", "级别=机密", "--yes")
    shutil.copy(src / "a.md", src / "b.md")
    run("refresh")
    assert js("find", "同样的正文")["结果"] == []
    (src / "a.md").rename(src / "c.md")
    run("refresh")
    assert js("find", "同样的正文")["结果"] == []


def test_shared_library_refuses_company_material(libs, run, js):
    (libs / "来源/共享/报价.md").write_text("采购价 88 元\n")
    (libs / "来源/共享/客户.md").write_text("客户：某某医院\n")
    run("refresh")
    assert js("find", "采购价", "--level", "机密")["结果"] == []
    assert "限公司内部" in run("new", "自由笔记", "x", "--library", "共享", "--set", "摘要=底价 5 元", "--yes", code=2)
    n = next((libs / "库/甲库").parent.glob("甲库"))
    run("new", "自由笔记", "甲的笔记", "--library", "甲库", "--yes")
    moved = next(n.rglob("甲的笔记.md"))
    moved.rename(libs / "库/共享/甲的笔记.md")  # 在 Finder 里拖进共享库
    run("refresh")
    assert js("list") == []


def test_links_cannot_point_from_shared_to_company(two, run):
    assert "只能关联" in run("link", two["共享"], "参考", two["甲"], "--yes", code=2)
    run("link", two["甲"], "兼容", two["共享"], "--yes")
    assert "甲网关" in run("show", two["共享"])
    assert "甲网关" not in run("show", two["共享"], "--company", "乙公司")


def test_overlapping_or_broad_roots_are_refused(libs, run, tmp_path):
    assert "互相包含" in run("config", "source", "共享", "--dir", libs / "来源", "--yes", code=2)
    assert "互相包含" in run("config", "library", "丙", "--dir", libs / "库/甲库/子", "--owner", "丙公司", "--yes", code=2)
    for bad in ("/", "/Users", str(tmp_path / "home"), "/etc/ssh"):
        run("config", "source", "甲库", "--dir", bad, "--yes", code=2)
    assert "完整路径" in run("config", "source", "甲库", "--dir", "相对", "--yes", code=2)


def test_removed_source_and_library_disappear_at_once(two, libs, run, js):
    (libs / "来源/甲库/旧文.md").write_text("即将移除\n")
    run("refresh")
    run("config", "remove", "甲库", "--dir", libs / "来源/甲库", "--yes")
    assert js("find", "即将移除")["结果"] == []
    key = next(x for x in config.load().libraries if x.name == "乙库").key
    run("config", "remove", "乙库", "--yes")
    run("refresh")
    assert not list((libs / "state/index").glob(f"{key}.db*")) and (libs / "库/乙库").is_dir()


def test_symlinks_are_not_followed(libs, run, js):
    out = libs / "外面"
    out.mkdir()
    (out / "私密.md").write_text("外面的内容\n")
    src = libs / "来源/甲库"
    (src / "链接.md").symlink_to(out / "私密.md")
    (src / "目录链接").symlink_to(out)
    run("refresh")
    assert js("find", "外面的内容")["结果"] == []
    (src / "真.md").write_text("真的内容\n")
    run("refresh")
    i = js("find", "真的内容")["结果"][0]["标识"]
    (src / "真.md").unlink()
    (src / "真.md").symlink_to(out / "私密.md")
    run("open", i, "--print", code=2)
    linked = libs / "库/甲库/产品"
    linked.symlink_to(out)
    assert "不在库" in run("new", "产品", "越界", "--library", "甲库", "--yes", code=2) and not (out / "越界.md").exists()


def test_unknown_company_and_library(libs, run):
    assert "没有登记公司" in run("find", "x", "--company", "丁公司", code=2)
    assert cli.main(["find", "x", "--level", "绝密"]) == 2
