"""笔记、资料卡、关联、版本、历史和撤销。"""
import json
import shutil

from conftest import titles

from kb import notes


def path(libs, name):
    return next((libs / "库").rglob(f"{name}.md"))


def test_templates_and_fields(libs, run, js):
    for kind in notes.TYPES:
        got = js("new", kind, f"{kind}样例", "--library", "甲库", "--yes")
        text = path(libs, f"{kind}样例").read_text()
        assert all(f"## {s}" in text for s in notes.SECTIONS[kind]) and got["标识"] in text
    i = js("new", "产品", "烟感", "--library", "甲库", "--set", "品牌=海湾", "--set", "参数.电压=24V", "--set", "设备=SB-1,SB-2", "--yes")["标识"]
    got = js("show", i)
    assert got["参数"] == {"电压": "24V"} and got["设备"] == ["SB-1", "SB-2"] and got["品牌"] == "海湾"
    run("edit", i, "--set", "参数.电压=", "--set", "品牌=", "--yes")
    assert "参数" not in js("show", i) and "品牌" not in js("show", i)
    for bad in ("类型=没有", "日期=昨天", "乱写=1", "级别=绝密"):
        run("edit", i, "--set", bad, "--yes", code=2)


def test_handwriting_survives_an_edit(libs, run, js):
    at = libs / "库/甲库/手写.md"
    at.write_text("---\n# 我的注释\naliases: [别名]\n自定义: 保留\ntags:\n  - 甲\n---\n# 手写标题\n\n正文 [[双链]]\n")
    run("edit", "手写标题", "--add-tag", "乙", "--yes")
    text = at.read_text()
    assert all(x in text for x in ("# 我的注释", "aliases: [别名]", "自定义: 保留", "正文 [[双链]]", "标识: kb-"))
    assert js("show", "手写标题")["标签"] == ["甲", "乙"]


def test_preview_conflict_and_expect(libs, run, js, new):
    i = new("自由笔记", "甲", "--library", "甲库")
    at = path(libs, "甲")
    old = at.read_bytes()
    got = js("edit", i, "--set", "摘要=一", code=3)
    assert at.read_bytes() == old and got["已执行"] is False
    run("edit", i, "--set", "摘要=一", "-n")
    assert at.read_bytes() == old
    at.write_text(at.read_text() + "\n手工加的一行\n")
    assert "重新预览" in run("edit", i, "--set", "摘要=一", "--expect", got["预览码"], "--yes", code=2)
    code = js("edit", i, "--set", "摘要=一", code=3)["预览码"]
    run("edit", i, "--set", "摘要=一", "--expect", code, "--yes")
    assert "手工加的一行" in at.read_text()


def test_undo_refuses_to_lose_later_work(libs, run, js, new):
    i = new("自由笔记", "甲", "--library", "甲库")
    at = path(libs, "甲")
    was = at.read_bytes()
    run("edit", i, "--set", "摘要=一", "--yes")
    run("edit", i, "--set", "摘要=二", "--yes")
    ops = [o["id"] for o in js("history") if o["title"] == "修改笔记"]
    assert "先撤销它" in run("undo", ops[1], "--yes", code=2)
    run("undo", ops[0], code=3)
    run("undo", ops[0], "--yes")
    run("undo", ops[1], "--yes")
    assert at.read_bytes() == was
    run("edit", i, "--set", "摘要=三", "--yes")
    at.write_text(at.read_text() + "后来写的\n")
    assert "之后被改过" in run("undo", "--yes", code=2) and "后来写的" in at.read_text()


def test_file_outside_is_copied_and_the_original_stays(libs, run, js):
    f = libs / "下载/说明书.md"
    f.parent.mkdir()
    f.write_text("要收录的正文\n")
    run("add", f, "--library", "甲库", "--set", "品牌=海湾", "--yes")
    assert f.read_text() == "要收录的正文\n" and (libs / "库/甲库/原件/说明书.md").read_text() == f.read_text()
    got = js("list", "--view", "待整理")
    assert titles(got) == ["说明书"] and got[0]["品牌"] == "海湾"
    assert "已经收录过" in run("add", f, "--library", "甲库", "--yes", code=2)
    assert js("find", "要收录的正文")["共"] == 1
    run("undo", "--yes")
    assert js("list") == [] and f.exists()


def test_file_in_a_source_gets_only_a_card(libs, run, js):
    f = libs / "来源/甲库/说明书.md"
    f.write_text("原地的正文\n")
    run("refresh")
    run("add", f, "--library", "甲库", "--yes")
    assert not (libs / "库/甲库/原件").exists() and f.read_text() == "原地的正文\n" and len(js("list")) == 1
    assert "另一个库" in run("add", f, "--library", "共享", "--yes", code=2)


def test_card_follows_a_moved_original(libs, run, js):
    src = libs / "来源/甲库"
    (src / "a.md").write_text("会移动的原件\n")
    run("refresh")
    run("edit", "a", "--set", "标签=重要", "--yes")
    i = js("list")[0]["标识"]
    (src / "新目录").mkdir()
    (src / "a.md").rename(src / "新目录/b.md")
    run("refresh")
    got = js("show", i)
    assert got["标签"] == ["重要"] and got["位置"].endswith("新目录/b.md") and "移动过" in got["说明"]
    card = next((libs / "库/甲库/资料卡").iterdir())
    assert "新目录" not in card.read_text()
    run("check", "--fix", "--yes")
    assert "新目录/b.md" in card.read_text() and js("check")["问题"] == []


def test_copied_note_gets_its_own_id(libs, run, js, new):
    i = new("自由笔记", "甲", "--library", "甲库")
    shutil.copy(path(libs, "甲"), libs / "库/甲库/甲 副本.md")
    assert "标识和另一篇重复" in run("check", code=1)
    run("check", "--fix", "--yes")
    ids = [x["标识"] for x in js("list")]
    assert len(set(ids)) == 2 and i in ids and all(x.startswith("kb-") for x in ids)


def test_relations_both_ways_with_pinned_version(libs, run, js, new):
    a, b = new("产品", "旧型", "--library", "甲库"), new("产品", "新型", "--library", "甲库")
    run("version", b, "save", "--note", "初版", "--yes")
    run("link", a, "停产替代", b, "--yes")
    assert js("show", a)["状态"] == "停产"
    run("edit", b, "--set", "参数.电压=12V", "--yes")
    got = js("version", b, "save", "--note", "改电压", "--yes")
    assert got["影响"][0]["标题"] == "旧型" and got["影响"][0]["引用版本"] == 1
    rel = js("show", a)["关联"][0]
    assert (rel["引用版本"], rel["当前版本"]) == (1, 2)  # 不自动改指新版
    assert js("show", b)["关联"][0]["关系"] == "接替停产的"
    run("link", a, "停产替代", b, "--remove", "--yes")
    assert js("show", b)["关联"] == []


def test_versions_diff_use_and_rollback(libs, run, js, new, tmp_path):
    f = tmp_path / "正文.md"
    f.write_text("第一版\n")
    i = new("安装指南", "甲", "--library", "甲库", "--body", str(f))
    assert "要写变更说明" in run("version", i, "save", "--yes", code=2)
    run("version", i, "save", "--note", "初版", "--yes")
    assert "不用升版" in run("version", i, "save", "--note", "x", "--yes", code=2)
    f.write_text("第二版\n")
    run("edit", i, "--body", f, "--yes")
    diff = run("version", i, "diff")
    assert "-第一版" in diff and "+第二版" in diff
    run("edit", i, "--add-tag", "后加的", "--yes")
    run("version", i, "use", "1", "--yes")
    got = js("show", i)
    assert got["版本"] == 1 and got["正文"][0]["文字"] == "第一版" and got["标签"] == ["后加的"]
    got = js("version", i)
    assert [v["版本"] for v in got["版本"]] == [1, 2] and got["有未保存的改动"] is False
    run("version", i, "use", "2", "--yes")
    assert "第二版" in run("show", i)
    run("undo", "--yes")
    assert "第一版" in run("show", i)


def test_version_keeps_its_own_level(libs, run, js, new):
    i = new("自由笔记", "甲", "--library", "甲库", "--set", "级别=机密", "--set", "摘要=x")
    top = ["--level", "机密"]
    run("version", i, "save", "--note", "机密时", *top, "--yes")
    run("edit", i, "--set", "级别=内部", *top, "--yes")
    assert js("version", i)["版本"] == []
    run("version", i, "diff", "1", code=2)
    run("edit", i, "--set", "摘要=y", "--yes")
    run("version", i, "use", "1", code=2)


def test_tampered_version_is_not_used(libs, run, new):
    i = new("自由笔记", "甲", "--library", "甲库")
    run("version", i, "save", "--note", "初版", "--yes")
    f = libs / "库/甲库/.kb/版本" / i / "0001.md"
    f.write_text(f.read_text() + "x")
    assert "被改过" in run("version", i, "diff", code=2)


def test_new_version_of_an_original(libs, run, js):
    src = libs / "来源/甲库"
    (src / "手册_v1.md").write_text("手册第一版\n")
    run("refresh")
    run("edit", "手册_v1", "--set", "标题=手册", "--yes")
    i = js("find", "手册第一版")["结果"][0]["标识"]
    (src / "手册_v2.md").write_text("手册第二版\n")
    run("version", i, "save", "--note", "厂家新版", "--file", src / "手册_v2.md", "--yes")
    run("refresh")
    assert js("show", i)["位置"].endswith("手册_v2.md") and (src / "手册_v1.md").read_text() == "手册第一版\n"
    run("version", i, "use", "1", "--yes")
    run("refresh")
    assert js("show", i)["位置"].endswith("手册_v1.md")


def test_broken_yaml_is_confidential_and_not_rewritten(libs, run, js):
    at = libs / "库/甲库/坏头.md"
    at.write_text("---\na: [\n---\n坏头正文\n")
    assert js("find", "坏头正文")["结果"] == []
    assert js("find", "坏头正文", "--level", "机密")["共"] == 1
    old = at.read_bytes()
    run("edit", "坏头", "--set", "摘要=x", "--level", "机密", "--yes", code=2)
    assert at.read_bytes() == old


def test_open_prints_or_runs(libs, run, js, new, monkeypatch, tmp_path):
    i = new("自由笔记", "甲", "--library", "甲库")
    assert run("open", i, "--print").strip().endswith("甲.md")
    log = tmp_path / "log"
    fake = tmp_path / "o.sh"
    fake.write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
    fake.chmod(0o700)
    monkeypatch.setenv("KB_OPEN", str(fake))
    run("open", i)
    run("open", i, "--reveal")
    (libs / "来源/甲库/脚本.sh").write_text("echo x\n")
    run("refresh")
    run("open", "脚本")
    lines = log.read_text().splitlines()
    assert not lines[0].startswith("-R") and lines[1].startswith("-R") and lines[2].startswith("-R")


def test_first_use_explains_itself(run, home):
    assert "还没有库" in run("find", "x") and "还没有库" in run("add", "一句", "--yes", code=2)
    assert "还没有库" in run() and "kb config library" in run()
    (home / "config.yaml").write_text("库: [")
    assert "YAML" in run("list", code=2)
    assert json.loads(run("list", "--json", code=2))["错误"]
