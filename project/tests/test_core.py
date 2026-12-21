"""概览读写、路径边界、新建、编辑、改名、撤销。"""
import os
import re
from datetime import date

import pytest
from conftest import snapshot

from project import ProjectError, config, journal, naming, overview


def test_public_commands():
    from project import cli
    assert list(cli.COMMANDS) == "list show new adopt edit check add progress open config history undo help capabilities doctor".split()


def test_overview_keeps_unknown_fields_comments_and_text():
    text = "---\n类型: project\n我的字段: {a: 1}  # 说明\n电话: '0138'\n---\n# 标题\n\n自己写的 | 文字\n"
    assert overview.parse(text).render() == text


def test_managed_section_keeps_hand_edits():
    ov = overview.parse("---\n类型: project\n---\n前\n")
    one = overview.parse(ov.render({"进度": "表一"}))
    edited = overview.parse(one.render().replace("表一", "表一\n我加的"))
    two = edited.render({"进度": "表二"})
    assert "> 我加的" in two and "表二" in two and "前\n" in two
    assert overview.parse(two).render({"进度": "表二"}) == two


def test_bad_yaml_is_reported_not_overwritten(made, run):
    path = made / overview.NAME
    path.write_text("---\n状态: [坏\n---\n正文\n")
    before = path.read_bytes()
    assert "YAML 有错" in run("edit", "滨江", "--set", "客户=甲", "--yes", code=2)
    assert path.read_bytes() == before
    assert "读取错误" in run("check", code=1)


@pytest.mark.parametrize("name", ["广州_../../x", "广州_a/b", "广州_.x", "_x", "广州_", "广州_a:b"])
def test_new_refuses_names_that_escape(work, run, name):
    before = snapshot(work)
    run("new", name, "--company", "甲公司", "--mode", "简单", "--yes", code=2)
    run("new", "广州_甲", "--company", "../甲公司", "--mode", "简单", "--yes", code=2)
    assert snapshot(work) == before


def test_symlinked_client_folder_outside_root_is_refused(work, tmp_path, run):
    (tmp_path / "别处").mkdir()
    (work / "丙公司").mkdir()
    (work / "丙公司/01_客户项目").symlink_to(tmp_path / "别处")
    assert "超出范围" in run("new", "广州_甲", "--company", "丙公司", "--mode", "简单", "--yes", code=2)
    assert not list((tmp_path / "别处").iterdir())


def test_preview_writes_nothing(work, run, js):
    before = snapshot(work)
    args = ("new", "广州_甲", "--company", "甲公司", "--mode", "简单")
    run(*args, "--dry-run")
    run(*args, "--dry-run", "--yes")
    run(*args, code=3)
    assert js(*args, code=3)["已执行"] is False
    assert snapshot(work) == before and not journal.operations()


def test_new_needs_a_mode_choice_and_skip_works(work, run, load):
    assert "--mode" in run("new", "广州_甲", "--company", "甲公司", "--yes", code=2)
    run("new", "广州_甲", "--company", "甲公司", "--mode", "跳过", "--yes")
    p = load(work / "甲公司/01_客户项目/广州_甲")
    assert p.get("管理模式") == "未选择" and not p.items("资料") and p.status == "跟进中"


def test_switching_mode_keeps_data(made, run, load):
    run("edit", "滨江", "--material", "培训记录=不适用", "--yes")
    run("edit", "滨江", "--mode", "简单", "--yes")
    assert "原有设置已保留" in (made / overview.NAME).read_text()
    run("edit", "滨江", "--mode", "标准", "--yes")
    assert next(r for r in load(made).items("资料") if r["名称"] == "培训记录")["设置"] == "不适用"


def test_status_change_keeps_folder_and_queues_follow_ups(made, run, load):
    run("edit", "滨江", "--status", "待实施", "--set", "合同金额=12,000", "--set", "签约日期=2026/11/6", "--yes")
    p = load(made)
    assert p.folder.is_dir() and p.words("待办") == ["登记台账", "设备清单", "进度计划"]
    assert p.get("合同金额") == 12000 and p.get("签约日期") == date(2026, 11, 6)
    run("edit", "滨江", "--done", "登记台账", "--yes")
    assert "登记台账" not in load(made).words("待办")


def test_status_edited_in_markdown_waits_for_confirmation(made, run, js, load):
    path = made / overview.NAME
    path.write_text(path.read_text().replace("状态: 跟进中", "状态: 实施中", 1))
    assert any(i["kind"] == "待确认" for i in js("show", "滨江")["待处理"])
    run("edit", "滨江", "--confirm", "状态", "--yes")
    p = load(made)
    assert p.get("已确认状态") == "实施中" and "进度计划" in p.words("待办")


def test_pause_keeps_the_phase(made, run, load):
    run("edit", "滨江", "--status", "实施中", "--yes")
    run("edit", "滨江", "--status", "已暂停", "--yes")
    assert load(made).phase == "实施"


@pytest.mark.parametrize("bad", ["状态=完工", "合同金额=很多", "签约日期=2026-13-40", "标识=x", "项目类别=别的"])
def test_bad_values_are_refused(made, run, bad):
    before = (made / overview.NAME).read_bytes()
    run("edit", "滨江", "--set", bad, "--yes", code=2)
    assert (made / overview.NAME).read_bytes() == before


def _rename_setup(made):
    (made / "滨江大楼_合同.docx").write_text("a")
    (made / "广州_滨江大楼_方案.docx").write_text("b")
    (made / "滨江大楼客户来函.pdf").write_text("c")
    (made / "历史版本").mkdir()
    (made / "历史版本/滨江大楼_合同_v1_20260101.docx").write_text("d")
    other = made.parent / "说明.md"
    other.write_text("[合同](广州_滨江大楼/滨江大楼_合同.docx) [[广州_滨江大楼/项目概览|概览]] [网](https://x.cn/广州_滨江大楼) 正文 广州_滨江大楼\n")
    return other


def test_rename_updates_folder_prefixes_and_links_then_undo_restores_all(made, work, run):
    other = _rename_setup(made)
    before = snapshot(work)
    out = run("edit", "滨江", "--set", "项目名称=珠江大楼", "--dry-run")
    assert "珠江大楼_合同.docx" in out and snapshot(work) == before
    run("edit", "滨江", "--set", "项目名称=珠江大楼", "--yes")
    new = made.with_name("广州_珠江大楼")
    assert not made.exists()
    assert {p.name for p in new.iterdir()} >= {"珠江大楼_合同.docx", "广州_珠江大楼_方案.docx", "滨江大楼客户来函.pdf"}
    assert (new / "历史版本/滨江大楼_合同_v1_20260101.docx").exists()
    assert other.read_text() == ("[合同](广州_珠江大楼/珠江大楼_合同.docx) [[广州_珠江大楼/项目概览|概览]] "
                                 "[网](https://x.cn/广州_滨江大楼) 正文 广州_滨江大楼\n")
    assert "# 广州_珠江大楼" in (new / overview.NAME).read_text()
    run("undo", "--yes")
    assert snapshot(work) == before


def test_rename_from_markdown_is_pending_until_applied(made, run, js):
    path = made / overview.NAME
    path.write_text(path.read_text().replace("城市: 广州", "城市: 深圳", 1))
    run("add", "滨江", "--note", "一条", "--yes")
    assert made.exists()
    assert any("深圳_滨江大楼" in i["text"] for i in js("show", "滨江")["待处理"])
    run("edit", "滨江", "--apply", "--yes")
    assert made.with_name("深圳_滨江大楼").is_dir() and not made.exists()


def test_rename_refuses_taken_names(made, work, run):
    made.with_name("广州_珠江大楼").mkdir()
    before = snapshot(work)
    assert "已经有" in run("edit", "广州_滨江大楼", "--set", "项目名称=珠江大楼", "--yes", code=2)
    assert snapshot(work) == before


def test_moving_company_recomputes_relative_links(made, work, run):
    (made.parent / "共用.md").write_text("x")
    path = made / overview.NAME
    path.write_text(path.read_text() + "\n[共用](../共用.md)\n")
    run("edit", "滨江", "--set", "所属公司=乙公司", "--yes")
    new = work / "乙公司/01_客户项目/广州_滨江大楼"
    assert "[共用](../../../甲公司/01_客户项目/共用.md)" in (new / overview.NAME).read_text()


# ── 撤销 ──

def test_undo_refuses_after_later_edits(made, run):
    run("add", "滨江", "--note", "第一条", "--yes")
    path = made / overview.NAME
    path.write_text(path.read_text() + "手写\n")
    assert "之后被改过" in run("undo", "--yes", code=2)
    assert path.read_text().endswith("手写\n")


def test_undo_an_earlier_operation_names_the_later_one(made, run):
    first = journal.operations()[0]["id"]
    run("add", "滨江", "--note", "一条", "--yes")
    later = journal.operations()[0]["id"]
    assert later in run("undo", first, "--yes", code=2)
    run("undo", later, "--yes")
    run("undo", first, "--yes")
    assert not made.exists()


def test_undo_new_keeps_files_added_since(made, run):
    (made / "别人放的.pdf").write_text("x")
    run("undo", "--yes")
    assert (made / "别人放的.pdf").read_text() == "x"


def test_undo_independent_operation_out_of_order(work, run):
    for n in ("甲", "乙"):
        run("new", f"广州_{n}", "--company", "甲公司", "--mode", "简单", "--yes")
    run("undo", journal.operations()[1]["id"], "--yes")
    assert [p.name for p in (work / "甲公司/01_客户项目").iterdir()] == ["广州_乙"]


def test_failure_midway_rolls_back(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("旧")
    plan = journal.Plan("试")
    plan.write(a, "新")
    plan.write(b, "新")
    b.write_text("别人刚写的")
    with pytest.raises(ProjectError, match="已经退回"):
        journal.apply(plan)
    assert a.read_text() == "旧" and b.read_text() == "别人刚写的"


def test_stale_preview_is_refused(tmp_path):
    a = tmp_path / "a"
    a.write_text("旧")
    plan = journal.Plan("试")
    plan.write(a, "新")
    a.write_text("别人改的")
    with pytest.raises(ProjectError, match="预览之后被改过"):
        journal.apply(plan)
    assert a.read_text() == "别人改的"


def test_write_keeps_permissions(tmp_path):
    a = tmp_path / "a"
    a.write_text("旧")
    os.chmod(a, 0o600)
    plan = journal.Plan("试")
    plan.write(a, "新")
    journal.apply(plan)
    assert a.stat().st_mode & 0o777 == 0o600


def test_config_rejects_paths_and_undo_restores(work, run, tmp_path):
    cfg = tmp_path / "config.yaml"
    run("config", "--set", "历史目录=../x", "--yes", code=2)
    assert not cfg.exists()
    cfg.write_text("# 我的注释\n临近天数: 5\n")
    run("config", "--set", "临近天数=9", "--yes")
    assert cfg.read_text() == "# 我的注释\n临近天数: 9\n" and config.load()["临近天数"] == 9
    run("undo", "--yes")
    assert config.load()["临近天数"] == 5


def test_split_old_names():
    assert naming.split("2026_滨江_滨江大楼") == ("", "滨江大楼")
    assert naming.split("广州_滨江_大楼") == ("广州", "滨江_大楼")


def test_describe_matches_what_can_reads(run):
    import json
    from project import cli
    nodes = json.loads(run("--describe-commands"))["commands"]
    paths = [n["path"] for n in nodes]
    assert len(paths) == len(set(paths)) == len(cli.COMMANDS) + 1 and all(n["desc"] and n["help"] for n in nodes)
    assert "--describe" in cli.parser().format_help() and "--describe" in nodes[0]["help"]
    for n in nodes:
        assert re.split(r"\s+[<\[]", n["usage"], maxsplit=1)[0] == n["path"]
    for t in map(json.loads, run("--describe").splitlines()):
        run_ = re.split(r"\s+(?:[<\[]|--)", t["run"], maxsplit=1)[0]
        assert run_ in paths and t["how"] == "run"


def test_every_fixed_word_is_explained_in_help(run):
    import argparse
    from project import cli, index, model
    from project.config import NEEDS, PHASES
    cfg = config.load()
    for table, real in ((cli.VIEW, index.VIEWS), (cli.STATUS, model.STATUSES), (cli.MODE, model.MODES), (cli.PHASE, PHASES), (cli.NEED, NEEDS),
                        (cli.DEVICE, model.DEVICE_MODES), (cli.PROGRESS_MODE, model.PROGRESS_MODES), (cli.SETTING, (*model.SETTINGS, "自动")),
                        (cli.FIELD, model.FIELDS), (cli.CATEGORY, cfg.categories), (cli.SYSTEM, cfg.systems("弱电智能化")),
                        (cli.FOLDER, cfg["分类目录"]), (cli.SETTING_KEY, [k for k, v in cfg.data.items() if not isinstance(v, dict)])):
        assert set(table) == set(real)
    assert set(cli.ITEM) == {*model.TASK_FIELDS, "计划", "实际"}
    sub = next(x for x in cli.parser()._actions if isinstance(x, argparse._SubParsersAction))
    for p in sub.choices.values():
        text = p.format_help()
        by_flag = {o: x.help for x in p._actions for o in x.option_strings}
        assert by_flag["-h"] == "显示用法"
        if "-y" in by_flag:
            assert by_flag["-y"] == "跳过确认，直接执行" and by_flag["-n"] == "仅预览改动，不执行"
        for x in p._actions:
            assert x.help and not x.help.endswith("。") and "(" not in x.help
            assert not re.search(r"[\u4e00-\u9fff][A-Za-z0-9]|[A-Za-z0-9][\u4e00-\u9fff]", x.help), x.help
            assert not x.choices or list(x.choices) == list(x.words)
            for table in ([x.words] if x.choices else getattr(x, "notes", {}).values()):
                assert all(re.search(rf"^  {re.escape(k)} +{re.escape(v)}$", text, re.M) for k, v in table.items())


def test_argument_errors_are_chinese(run):
    assert "没有 '完工'" in run("edit", "x", "--status", "完工", code=2)
    assert "不认识的参数" in run("show", "x", "--bad", code=2)
    assert "缺少：项目" in run("show", code=2)
