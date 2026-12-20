"""归位：只有截图和确认过的规则会自动移动；清理要明说；拿不准的都问。"""
import json
import os
import time
import zipfile

import pytest
from conftest import tree

from tidy import cli

OLD = time.time() - 3 * 86400


@pytest.fixture
def box(home, put):
    def make(name, text="内容", where="Downloads", old=True):
        p = put(home / where / name, text)
        if old:
            os.utime(p, (OLD, OLD))
        return p
    return make


@pytest.fixture
def sort(tidy):
    return lambda *a, code=0: json.loads(tidy("sort", *a, "--json", code=code))


def names(rows):
    return {r["文件"].rsplit("/", 1)[-1] for r in rows}


def test_screenshots_by_month(home, box, sort):
    box("截屏2026-11-05 10.00.00.png", where="Desktop")
    box("CleanShot 2026-10-01 at 1.png", "二")
    d = sort("-y")
    assert d["完成"] == [1, 2] and (home / "Pictures/Screenshots/2026-11/截屏2026-11-05 10.00.00.png").exists()
    assert (home / "Pictures/Screenshots/2026-10/CleanShot 2026-10-01 at 1.png").exists()


def test_yes_never_cleans(home, box, sort):
    for n, t in (("a.crdownload", "x"), ("空.txt", ""), ("App.dmg", "z"), ("~$锁.docx", "锁")):
        box(n, t)
    (home / "Downloads/空文件夹").mkdir()
    os.utime(home / "Downloads/空文件夹", (OLD, OLD))
    before = tree(home)
    d = sort("-y")
    assert names(d["清理"]) == {"a.crdownload", "空.txt", "App.dmg", "~$锁.docx", "空文件夹"} and not d["已执行"] and tree(home) == before
    d = sort("-y", "--quarantine")
    assert len(d["完成"]) == 5 and os.listdir(home / "Downloads") == []
    assert not (home / ".Trash").exists()


def test_quarantine_can_be_undone(home, box, sort, tidy):
    box("a.crdownload", "x")
    before = tree(home)
    op = sort("-y", "--quarantine")["操作"]
    assert tree(home) != before
    tidy("undo", op, "-y")
    assert tree(home) == before


def test_fresh_partial_download_left_alone(box, sort):
    box("a.crdownload", "x", old=False)
    d = sort("-n")
    assert not d["清理"] and not d["待定"] and "还在下载" in d["没动"][0]["原因"]


def test_stable_numbers_after_partial_run(home, box, sort, tidy):
    for m in ("01", "02", "03"):
        box(f"截屏2026-{m}-05 1.png", m)
    assert [r["编号"] for r in sort("-n")["归位"]] == [1, 2, 3]
    assert sort("--only", 2, "-y")["完成"] == [2]
    assert [r["编号"] for r in sort("-n")["归位"]] == [1, 3]
    assert "没有编号 2" in sort("--only", 2, "-y", code=2)["错误"]
    assert sort("--only", 1, "--only", 3, "-y")["完成"] == [1, 3]


def test_only_needs_a_plan_and_clean_needs_consent(box, sort):
    box("App.dmg")
    assert "请先 tidy sort -n" in sort("--only", 1, "-y", code=2)["错误"]
    sort("-n")
    assert "--quarantine" in sort("--only", 1, "-y", code=2)["错误"]
    assert sort("--only", 1, "-y", "--quarantine")["完成"] == [1]


def test_changed_after_plan_is_not_moved(box, sort):
    f = box("截屏2026-01-05 1.png")
    box("截屏2026-02-05 1.png", "二")
    sort("-n")
    f.write_text("改过了")
    d = sort("-y", code=1)
    assert f.exists() and d["完成"] == [2] and "内容改过" in d["归位"][0]["失效"]
    assert sort("--new", "-y")["完成"] == [1]


def test_taken_target_becomes_a_question(home, box, sort, put):
    put(home / "Pictures/Screenshots/2026-01/截屏2026-01-05 1.png", "别的")
    box("截屏2026-01-05 1.png")
    d = sort("-y")
    assert not d["归位"] and "同名" in d["待定"][0]["问题"]


def test_unclear_things_are_only_asked(home, box, sort, put):
    put(home / "Work/甲公司｜Jia/资料/x")
    put(home / "Work/乙公司｜Yi/资料/y")
    put(home / "Work/乙公司｜Yi/资料/甲公司 说明.docx", "错放")
    put(home / "Work/散落.docx", "散")
    for n, t in (("甲公司和乙公司.docx", "1"), ("甲公司 介绍.docx", "2"), ("setup.exe", "3"), ("随便.docx", "4")):
        box(n, t)
    before = tree(home)
    d = sort("-y")
    asked = {q["文件"].rsplit("/", 1)[-1]: q for q in d["待定"]}
    assert set(asked) == {"甲公司和乙公司.docx", "甲公司 介绍.docx", "setup.exe", "随便.docx", "甲公司 说明.docx", "散落.docx"} and tree(home) == before
    assert "几家公司" in asked["甲公司和乙公司.docx"]["问题"] and "放错" in asked["甲公司 说明.docx"]["问题"]


def test_protected_things_get_a_hint_and_stay(home, box, sort):
    box("恢复码.txt"), box("发票 1.pdf", "票"), box("我的.pem", "k")
    before = tree(home)
    d = sort("-y", "--quarantine")
    why = {x["文件"].rsplit("/", 1)[-1]: x["原因"] for x in d["没动"]}
    assert "vault add" in why["恢复码.txt"] and "reimb" in why["发票 1.pdf"] and "vault" in why["我的.pem"]
    assert not d["待定"] and not d["清理"] and tree(home) == before


def test_duplicate_in_inbox(home, box, sort, put):
    put(home / "Work/甲｜A/资料/说明书.pdf", "一样的内容")
    box("说明书 (1).pdf", "一样的内容"), box("说明书.pdf", "大小一样不同")
    d = sort("-n")
    assert names(d["清理"]) == {"说明书 (1).pdf"} and "内容完全相同" in d["清理"][0]["原因"]


def test_unpacked_zip(home, box, sort, put):
    z = home / "Downloads/资料包.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("a.txt", "甲")
    os.utime(z, (OLD, OLD))
    put(home / "Downloads/资料包/a.txt", "乙")
    assert not sort("-n")["清理"]
    put(home / "Downloads/资料包/a.txt", "甲")
    assert names(sort("--new", "-n")["清理"]) == {"资料包.zip"}


def test_answers(home, box, sort, tidy):
    box("setup.exe", "1"), box("留着.docx", "2"), box("归档.docx", "3"), box("垃圾.docx", "4")
    ids = {q["文件"].rsplit("/", 1)[-1]: q["编号"] for q in sort("-n")["待定"]}
    tidy("ask", ids["留着.docx"], "keep", code=3)
    tidy("ask", ids["留着.docx"], "keep", "-y")
    tidy("ask", ids["归档.docx"], "--to", home / "Work/甲｜A/资料", "-y")
    tidy("ask", ids["垃圾.docx"], "clean", "-y")
    assert "不能选" in tidy("ask", ids["setup.exe"], "place", "-y", code=2)
    assert (home / "Work/甲｜A/资料/归档.docx").exists() and not (home / "Downloads/垃圾.docx").exists()
    assert {q["编号"] for q in sort("--new", "-n")["待定"]} == {ids["setup.exe"]}


def test_learned_rule_works_only_after_consent(home, box, sort, tidy):
    to = home / "Work/甲｜A/资料"
    for n in range(3):
        tidy("archive", box(f"海湾控制器手册{n}.pdf", str(n)), "--to", to, "-y")
    box("海湾控制器手册9.pdf", "九")
    d = sort("-y")
    assert not d["归位"]
    q = next(q for q in json.loads(tidy("ask", "--json")) if q["类别"] == "rule")
    tidy("ask", q["编号"], "accept", "-y")
    d = sort("--new", "-y")
    assert d["完成"] == [1] and (to / "海湾控制器手册9.pdf").exists()
    n = json.loads(tidy("rules", "--json"))[0]["编号"]
    for args, code in ((["-n"], 0), (["-n", "-y"], 0), ([], 3)):
        assert "控制器手册" in tidy("rules", "--remove", n, *args, code=code)
    assert json.loads(tidy("rules", "--remove", n, "--json", code=3))["已执行"] is False and len(json.loads(tidy("rules", "--json"))) == 1
    tidy("rules", "--remove", n + 1, "-y", code=2)  # -y 仍然核对
    d = json.loads(tidy("rules", "--remove", n, "-y", "--json"))
    assert d["删除"] == n and d["已执行"] and not json.loads(tidy("rules", "--json"))
    box("海湾控制器手册8.pdf", "八")
    assert not sort("--new", "-n")["归位"]


def test_undone_moves_are_not_learned(home, box, tidy, sort):
    for n in range(3):
        op = json.loads(tidy("archive", box(f"海湾控制器手册{n}.pdf", str(n)), "--to", home / "Work/甲｜A/资料", "-y", "--json"))["操作"]
        tidy("undo", op, "-y")
    sort("-n")
    assert not [q for q in json.loads(tidy("ask", "--json")) if q["类别"] == "rule"]


def test_kept_place_is_never_asked(home, box, sort, tidy):
    f = box("随便.docx")
    tidy("keep", f, "--mode", "place", "-y")
    assert not sort("-n")["待定"]
    tidy("keep", f, "--remove", "-y")
    assert sort("--new", "-n")["待定"]


def test_keep_previews_then_asks(home, base, box, put, tidy):
    f, g = box("甲.docx", "1"), box("乙.docx", "2")
    for args, code in ((["-n"], 0), (["-n", "-y"], 0), ([], 3)):
        assert "名字和位置都不动" in tidy("keep", f, *args, code=code)
    assert "加 -y" in tidy("keep", f, code=3) and not json.loads(tidy("keep", f, "--json", code=3))["已执行"]
    assert not (home / ".local").exists()  # 预览和没确认都不建记录
    d = json.loads(tidy("keep", f, "--mode", "name", "-y", "--json"))
    assert d["已执行"] and d["文件"] == [str(f)] and [x["方式"] for x in json.loads(tidy("keep", "--json"))] == ["name"]
    assert "已经固定" in tidy("keep", f, "--mode", "name")  # 没有要改的就不问
    assert json.loads(tidy("keep", f, g, "-n", "--json"))["将改"] == [str(f), str(g)]  # 名字固定了，位置还没有
    assert "都没有固定过" in tidy("keep", g, "--remove")
    tidy("keep", f, "--remove", "-n")
    assert json.loads(tidy("keep", "--json"))
    tidy("keep", f, "--remove", "-y")
    assert json.loads(tidy("keep", "--json")) == []
    tidy("keep", put(base / "外/丙.docx"), "-y", code=2), tidy("keep", home / "Downloads/没有.docx", "-y", code=2)  # -y 仍然核对


def test_answering_no_and_cancel(home, box, tidy, monkeypatch, capfd):
    f = box("甲.docx")
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda q="": "n")
    assert cli.main(["keep", str(f)]) == 3 and "-y" not in "".join(capfd.readouterr())

    def stop(q=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", stop)
    assert cli.main(["keep", str(f)]) == 130 and "已取消" in capfd.readouterr().err
    monkeypatch.setattr("builtins.input", lambda q="": "y")
    assert cli.main(["keep", str(f)]) == 0 and "✓ 已固定 1 个" in capfd.readouterr().out


def test_custom_scope(home, base, put, sort):
    put(base / "别处/~$a.docx", "锁")
    d = sort("--scope", base / "别处", "-n")
    assert [s["路径"] for s in d["范围"]] == [str(base / "别处")] and not (base / "别处").joinpath(".tidy").exists()


def test_weekly_only_suggests(home, box, tidy, base):
    box("截屏2026-01-05 1.png"), box("App.dmg", "d")
    before = tree(home)
    d = json.loads(tidy("weekly", "--json"))
    assert d["归位"] == 1 and d["清理"] == 1 and tree(home) == before and not (base / "calls").exists()


def test_daily_needs_ownership(home, put, tidy, base):
    f = put(home / "Work/甲｜A/资料/a b.pdf")
    put(home / ".config/tidy-cli/config.toml", '[jobs]\nowner = "off"\n')
    tidy("daily")
    assert "停用" in tidy("daily", "-y", code=2) and f.exists()
    put(home / ".config/tidy-cli/config.toml", '[jobs]\nowner = "tidy"\n')
    tidy("daily", "-y")
    assert not f.exists()
