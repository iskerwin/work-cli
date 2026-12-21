"""资料、归档、模板升级、接管、设备、进度、Excel、台账、索引、外部命令。"""
import os
import sqlite3
import stat
from datetime import date, timedelta

import pytest
from conftest import snapshot
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.table import Table

from project import config, excel, index, journal, model, overview

DAY = date.today()


def states(p):
    return {m.name: m.state for m in p.materials()}


# ── 资料 ──

def test_material_states_follow_phase_files_and_manual_settings(made, run, load):
    s = states(load(made))
    assert s["报价单"] == "待补充" and s["合同"] == "未到阶段"
    (made / "报价单.xlsx").write_text("x")
    run("edit", "滨江", "--status", "待验收", "--material", "点位表=不适用", "--yes")
    (made / "现场照片").mkdir()
    (made / "现场照片/IMG_1.jpg").write_text("x")
    s = states(load(made))
    assert (s["报价单"], s["合同"], s["点位表"], s["安装照片"], s["竣工验收单"]) == ("已具备", "待补充", "不适用", "已具备", "未到阶段")
    kinds = {i.text for i in load(made).issues() if i.kind == "缺失"}
    assert "实施准备：合同" in kinds and not any("培训记录" in k or "点位表" in k for k in kinds)


def test_longest_keyword_wins(made, load):
    (made / "合同设备清单.xlsx").write_text("x")
    own = {m.name: m.files for m in load(made).materials()}
    assert own["设备清单"] == ["合同设备清单.xlsx"] and own["合同"] == []


def test_history_and_secrets_are_not_materials(made, load):
    (made / "历史版本").mkdir()
    (made / "历史版本/报价单_v1_20260101.xlsx").write_text("x")
    (made / "报价单账号密码.txt").write_text("x")
    assert states(load(made))["报价单"] == "待补充" and load(made).files == []


def test_subsystems_combine(run, work, load):
    run("new", "深圳_综合楼", "--company", "乙公司", "--mode", "标准", "--category", "弱电智能化", "--systems", "视频监控,门禁管理", "--yes")
    folder = work / "乙公司/01_客户项目/深圳_综合楼"
    assert {"监控点位表", "门禁点位表", "施工方案"} <= states(load(folder)).keys() and "车道布置图" not in states(load(folder))
    run("edit", "综合楼", "--set", "子系统=视频监控、停车场管理", "--yes")
    s = states(load(folder))
    assert "车道布置图" in s and "门禁点位表" not in s and "监控点位表" in s


def test_every_listed_subsystem_exists():
    want = "网络工程 综合布线 机房建设 视频监控 门禁管理 入侵报警 楼宇对讲 停车场管理 公共广播 视频会议 信息发布".split()
    assert config.load().systems("弱电智能化") == want


# ── 归档 ──

def test_archive_versions_names_and_undo(made, run, tmp_path, load):
    src = tmp_path / "draft.docx"
    src.write_text("一")
    run("add", "滨江", src, "--as", "合同", "--yes")
    src.write_text("二")
    run("add", "滨江", src, "--as", "合同", "--yes")
    src.write_text("三")
    run("add", "滨江", src, "--as", "合同", "--yes")
    assert (made / "合同.docx").read_text() == "三" and src.exists()
    old = sorted((made / "历史版本").iterdir())
    assert [p.read_text() for p in old] == ["一", "二"] and old[0].name == f"合同_v1_{DAY:%Y%m%d}.docx"
    assert states(load(made))["合同"] == "已具备"
    run("undo", "--yes")
    assert (made / "合同.docx").read_text() == "二" and len(list((made / "历史版本").iterdir())) == 1


def test_archive_kinds(made, run, tmp_path, load):
    f = tmp_path / "扫描件001.pdf"
    f.write_text("x")
    run("add", "滨江", f, "--as", "方案书", "--kind", "对外", "--yes")
    run("add", "滨江", f, "--as", "合同", "--kind", "客户原件", "--yes")
    assert (made / "滨江大楼_方案书.pdf").exists() and (made / "扫描件001.pdf").exists()
    assert states(load(made))["合同"] == "已具备" and load(made).words("客户原件") == ["扫描件001.pdf"]


def test_archive_same_content_twice_is_a_no_op(made, run, tmp_path):
    f = tmp_path / "合同.pdf"
    f.write_text("x")
    run("add", "滨江", f, "--yes")
    n = len(journal.operations())
    assert "内容相同" in run("add", "滨江", f, "--yes")
    assert len(journal.operations()) == n


def test_archive_folder_into_category(made, run, tmp_path):
    (tmp_path / "照").mkdir()
    for n in "ab":
        (tmp_path / f"照/{n}.jpg").write_text(n)
    run("add", "滨江", tmp_path / "照", "--category", "照片", "--yes")
    assert len(list((made / "现场照片").iterdir())) == 2


def test_archive_cannot_replace_the_overview(made, run, tmp_path):
    f = tmp_path / overview.NAME
    f.write_text("x")
    run("add", "滨江", f, "--yes", code=2)


# ── 模板升级 ──

def test_upgrade_shows_diff_and_keeps_customised_items(made, run, js, load, tmp_path):
    run("edit", "滨江", "--material", "合同=已具备", "--add-material", "消防备案:验收:必备", "--remove-material", "培训记录", "--yes")
    path = made / overview.NAME
    path.write_text(path.read_text().replace("名称: 点位表\n    阶段: 实施\n    要求: 必备", "名称: 点位表\n    阶段: 实施\n    要求: 可选"))
    assert next(r for r in load(made).items("资料") if r["名称"] == "点位表")["要求"] == "可选"
    tmp_path.joinpath("config.yaml").write_text("""模板:
  智慧消防:
    版本: 2
    通用:
      - {名称: 报价单, 阶段: 前期, 要求: 按需}
      - {名称: 合同, 阶段: 前期, 要求: 必备}
      - {名称: 点位表, 阶段: 验收, 要求: 必备}
      - {名称: 培训记录, 阶段: 验收, 要求: 可选, 关键词: [培训]}
      - {名称: 联动测试, 阶段: 验收, 要求: 必备}
""")
    diff = {(c["类型"], c["资料"]) for c in js("config", "--upgrade")["广州_滨江大楼"]}
    assert {("更新", "报价单"), ("更新", "合同"), ("保留", "点位表"), ("新增", "联动测试"), ("移除", "方案书")} <= diff
    assert not any(n in ("培训记录", "消防备案") for _, n in diff)
    run("config", "--upgrade", "滨江", "--item", "联动测试", "--yes")
    assert load(made).get("模板版本") == 1 and "联动测试" in states(load(made)) and "方案书" in states(load(made))
    run("config", "--upgrade", "--all", "--yes")
    rows = {r["名称"]: r for r in load(made).items("资料")}
    assert load(made).get("模板版本") == 2 and rows["合同"]["阶段"] == "前期" and rows["合同"]["设置"] == "已具备"
    assert rows["点位表"]["要求"] == "可选" and "消防备案" in rows and "培训记录" not in rows and "方案书" not in rows
    assert "都已是最新" in run("config", "--upgrade", "--all", "--yes")


# ── 接管 ──

def _old(work, name="广州_旧楼消防", text=None):
    f = work / "甲公司/01_客户项目" / name
    (f / "商务").mkdir(parents=True)
    (f / "商务/合同.docx").write_text("合同")
    (f / "竣工验收记录.pdf").write_text("x")
    if text is not None:
        (f / overview.NAME).write_text(text)
    return f


def test_scan_is_read_only_and_adopt_only_writes_the_overview(work, run, js, load):
    f = _old(work)
    (f / "归档清单.md").write_text("---\ntype: 智慧消防\ncreated: 2025-03-01\n---\n")
    before = snapshot(work)
    found = js("adopt")
    assert found[0]["推测"]["状态"] == "已竣工" and "状态" in found[0]["待确认"] and snapshot(work) == before
    run("adopt", "旧楼", "--mode", "标准", "--yes")
    after = snapshot(work)
    assert {k: v for k, v in after.items() if k in before} == before and len(after) == len(before) + 1
    p = load(f)
    assert p.get("项目类别") == "智慧消防" and p.get("创建日期") == date(2025, 3, 1) and p.words("待确认") == ["状态"]
    run("edit", "旧楼", "--confirm", "状态", "--yes")
    assert not load(f).pending()
    run("edit", "旧楼", "--set", "实际竣工=2025-06-01", "--yes")
    run("progress", "旧楼", "mode", "简单", "--yes")
    run("progress", "旧楼", "set", "验收", "实际=2025-06-01", "--yes")


def test_adopt_keeps_hand_written_overview(work, run, load):
    f = _old(work, text="---\n客户名称: 某客户\n合同额: 五万左右\n自定义: 保留我\n---\n# 我的标题\n\n我的说明\n")
    run("adopt", "旧楼", "--mode", "简单", "--yes")
    p = load(f)
    assert p.get("客户") == "某客户" and p.get("原合同金额") == "五万左右" and p.get("自定义") == "保留我"
    assert "# 我的标题\n\n我的说明\n" in p.ov.body


def test_adopt_archives_generated_overview_and_drops_the_mark(work, run):
    text = f"# 旧\n\n{overview.LEGACY_MARK}：由 `kb refresh` 每天重新生成。\n"
    f = _old(work, text=text)
    run("adopt", "旧楼", "--mode", "简单", "--yes")
    assert overview.LEGACY_MARK not in (f / overview.NAME).read_text()
    assert (f / f"历史版本/项目概览_v1_{DAY:%Y%m%d}.md").read_text() == text
    run("undo", "--yes")
    assert (f / overview.NAME).read_text() == text and not (f / "历史版本").exists()


def test_batch_adopt_and_organize_separately(work, run, load):
    a, b = _old(work), _old(work, "深圳_弱电改造")
    run("adopt", "--all", "--mode", "标准", "--yes")
    assert load(a).get("项目类别") == "智慧消防" and load(b).get("项目类别") == "弱电智能化"
    (a / "合同.docx").write_text("已有")
    assert "留在原处" in run("adopt", "旧楼", "--organize", "--yes")
    assert (a / "商务/合同.docx").exists()
    run("adopt", "弱电改造", "--organize", "--yes")
    assert (b / "合同.docx").read_text() == "合同"


# ── 设备和备注 ──

def test_device_modes(made, run, load):
    run("add", "滨江", "--device", "烟感", "--yes", code=2)
    run("edit", "滨江", "--set", "设备管理=简单", "--yes")
    run("add", "滨江", "--device", "烟感", "--qty", "20", "--yes")
    run("edit", "滨江", "--set", "设备管理=详细", "--yes")
    run("add", "滨江", "--device", "网关", "--yes", code=2)
    run("add", "滨江", "--device", "网关", "--sn", "A1", "--location", "一层", "--yes")
    run("add", "滨江", "--device", "网关", "--sn", "A1", "--yes", code=2)
    run("add", "滨江", "--device", "网线", "--material-item", "--qty", "305.5", "--unit", "米", "--yes")
    assert [(r["名称"], r["数量"]) for r in load(made).items("设备清单")] == [("烟感", 20), ("网关", 1), ("网线", 305.5)]
    run("edit", "滨江", "--set", "设备管理=不管理", "--yes")
    assert len(load(made).items("设备清单")) == 3


def test_note_goes_under_notes(made, run):
    run("add", "滨江", "--note", "客户来电", "--yes")
    run("add", "滨江", "--note", "第二条", "--yes")
    body = (made / overview.NAME).read_text().split("## 备注")[1]
    assert body.index("第二条") < body.index("客户来电")


# ── 进度 ──

@pytest.fixture
def tasks(made, run):
    run("progress", "滨江", "mode", "完整", "--yes")
    run("progress", "滨江", "set", "采购", "负责人=张工", "计划开始=2026-01-01", "计划结束=2026-01-10", "--yes")
    run("progress", "滨江", "set", "安装", "计划开始=2026-01-11", "计划结束=2026-01-20", "依赖=采购", "--yes")
    return made


def _export(run, tmp_path, name="表.xlsx"):
    path = tmp_path / name
    run("progress", "滨江", "export", "-o", path, "--yes")
    book = load_workbook(path)
    return path, book, book["进度"], {c.value: c.column for c in book["进度"][1]}


def test_tasks_dependencies_and_cycles(tasks, run, load):
    assert load(tasks).items("任务")[1]["依赖"] == ["T1"]
    assert "成环" in run("progress", "滨江", "set", "采购", "依赖=T2", "--yes", code=2)
    run("progress", "滨江", "set", "采购", "依赖=T9", "--yes", code=2)
    run("progress", "滨江", "set", "安装", "计划结束=2026-01-01", "--yes", code=2)
    assert "依赖它" in run("progress", "滨江", "remove", "采购", "--yes", code=2)
    assert "早于前置任务" in run("progress", "滨江", "set", "安装", "计划开始=2026-01-05", "--yes")


def test_switching_progress_mode_keeps_tasks(tasks, run, load):
    run("progress", "滨江", "mode", "简单", "--yes")
    run("progress", "滨江", "set", "开工", "计划=2026-01-01", "--yes")
    run("progress", "滨江", "mode", "完整", "--yes")
    assert len(load(tasks).items("任务")) == 2 and len(load(tasks).items("节点")) == 1


def test_excel_round_trip_without_edits_changes_nothing(tasks, run, tmp_path):
    path, *_ = _export(run, tmp_path)
    assert "一致" in run("progress", "滨江", "import", path, "--yes")


def test_import_merges_one_sided_changes_and_new_rows(tasks, run, tmp_path, load):
    path, book, ws, col = _export(run, tmp_path)
    ws.cell(2, col["实际结束"]).value = date(2026, 1, 12)
    ws.cell(4, col["名称"]).value, ws.cell(4, col["依赖"]).value = "调试", "安装"
    book.save(path)
    run("progress", "滨江", "set", "采购", "负责人=李工", "--yes")
    before = (tasks / overview.NAME).read_bytes()
    assert "调试" in run("progress", "滨江", "import", path, "--dry-run")
    assert (tasks / overview.NAME).read_bytes() == before
    run("progress", "滨江", "import", path, "--yes")
    a, _, c = load(tasks).items("任务")
    assert a["负责人"] == "李工" and a["实际结束"] == date(2026, 1, 12) and c["依赖"] == ["T2"] and c["编号"] == "T3"


def test_import_conflict_blocks_until_resolved(tasks, run, js, tmp_path, load):
    path, book, ws, col = _export(run, tmp_path)
    ws.cell(2, col["负责人"]).value = "王工"
    book.save(path)
    run("progress", "滨江", "set", "采购", "负责人=李工", "--yes")
    assert js("progress", "滨江", "import", path, "--yes", code=1)["冲突"] == {"T1.负责人": {"本地": "李工", "表格": "王工"}}
    assert load(tasks).items("任务")[0]["负责人"] == "李工"
    run("progress", "滨江", "import", path, "--resolve", "T9.负责人=表格", "--prefer", "本地", "--yes", code=2)
    run("progress", "滨江", "import", path, "--resolve", "T1.负责人=表格", "--yes")
    assert load(tasks).items("任务")[0]["负责人"] == "王工"


def test_import_clears_and_respects_deletions(tasks, run, tmp_path, load):
    path, book, ws, col = _export(run, tmp_path)
    ws.cell(2, col["负责人"]).value = None
    ws.cell(3, col["备注"]).value = "改了"
    book.save(path)
    run("progress", "滨江", "remove", "安装", "--yes")
    assert "T2.整项" in run("progress", "滨江", "import", path, "--yes", code=1)
    run("progress", "滨江", "import", path, "--resolve", "T2.整项=表格", "--yes")
    rows = load(tasks).items("任务")
    assert "负责人" not in rows[0] and rows[1]["备注"] == "改了"


def test_import_refuses_other_projects_file(tasks, run, tmp_path):
    path, *_ = _export(run, tmp_path)
    run("new", "广州_别的", "--company", "甲公司", "--mode", "简单", "--yes")
    run("progress", "别的", "mode", "完整", "--yes")
    assert "别的项目" in run("progress", "别的", "import", path, "--yes", code=2)


def test_history_excel_with_mapping(tasks, run, tmp_path, load):
    book = Workbook()
    ws = book.active
    ws.append(["某项目进度"])
    ws.append(["工作内容", "责任人", "完成时间"])
    ws.append(["采购", None, "2026/1/9"])
    ws.append(["验收", "赵工", "2026-03-01"])
    path = tmp_path / "旧表.xlsx"
    book.save(path)
    run("progress", "滨江", "import", path, "--yes", code=2)
    run("progress", "滨江", "import", path, "--map", "工作内容=名称", "--map", "责任人=负责人", "--map", "完成时间=实际结束", "--yes")
    a, _, c = load(tasks).items("任务")
    assert a["负责人"] == "张工" and a["实际结束"] == date(2026, 1, 9) and c["名称"] == "验收" and c["编号"] == "T3"


def test_formula_like_text_stays_text(tasks, run, tmp_path):
    run("progress", "滨江", "set", "采购", "备注==1+1", "--yes")
    _, _, ws, col = _export(run, tmp_path)
    assert ws.cell(2, col["备注"]).data_type == "s"


def test_checks_for_dates(made, run, load):
    run("progress", "滨江", "mode", "简单", "--yes")
    for name, plan, done in (("甲", -2, ""), ("乙", 3, ""), ("丙", -30, -10), ("丁", 60, "")):
        run("progress", "滨江", "set", name, f"计划={DAY + timedelta(plan)}", f"实际={DAY + timedelta(done) if done else ''}", "--yes")
    got = {(i.kind, i.text.split()[0]) for i in load(made).issues()}
    assert {("逾期", "甲"), ("临近", "乙"), ("偏差", "丙")} <= got and not any(t == "丁" for _, t in got)
    later = load(made).issues(DAY + timedelta(40))
    assert any(i.kind == "长期未跟进" for i in later)


def test_broken_links(made, load):
    path = made / overview.NAME
    path.write_text(path.read_text() + "\n[没了](没有.pdf) [网](https://a.cn) [在](项目概览.md#备注)\n")
    assert load(made).broken_links() == ["没有.pdf"]


# ── 汇总和台账 ──

def test_summary_export(made, run, tmp_path):
    run("list", "--export", tmp_path / "汇总.xlsx", "--yes")
    ws = load_workbook(tmp_path / "汇总.xlsx").active
    assert [c.value for c in ws[1]][:3] == ["所属公司", "城市", "项目名称"] and ws["C2"].value == "滨江大楼"
    run("list", "--export", tmp_path / "汇总.xlsx", "--yes", code=2)


def test_default_export_goes_to_dated_outputs(made, run, tmp_path):
    run("list", "--export", "--yes")
    assert (tmp_path / f"home/Outputs/project/{DAY}-项目汇总/项目汇总.xlsx").is_file()


def _ledger(work):
    book = Workbook()
    ws = book.active
    ws.title = excel.SHEET
    ws.append(["标题"])
    ws.append(["序号", "项目名称", "客户单位", "竣工日期", "人工备注", "项目文件夹"])
    ws.append(["=ROW()-2", "滨江大楼（正式名）", None, None, "别动", "广州_滨江大楼"])
    ws.add_table(Table(displayName="项目清单", ref="A2:F3"))
    book.create_sheet("设备台账")["A1"] = "=1+1"
    path = work / "甲公司/01_客户项目/总台账.xlsx"
    book.save(path)
    return path


def test_ledger_keeps_manual_content_and_other_sheets(made, work, run, load):
    run("edit", "滨江", "--status", "待实施", "--set", "客户=某客户", "--yes")
    run("new", "广州_新楼", "--company", "甲公司", "--mode", "简单", "--set", "状态=实施中", "--yes")
    path = _ledger(work)
    before = path.read_bytes()
    out = run("list", "--ledger", path, "--dry-run")
    assert "新增行 广州_新楼" in out and "保留台账的" in out
    run("list", "--ledger", path, "--yes")
    assert path.read_bytes() == before
    book = load_workbook(path.with_name(f"总台账_更新{DAY:%Y%m%d}.xlsx"))
    ws = book["项目表"]
    assert [c.value for c in ws[3]] == ["=ROW()-2", "滨江大楼（正式名）", "某客户", None, "别动", "广州_滨江大楼"]
    assert ws["A4"].value == "=ROW()-2" and ws["B4"].value == "新楼" and ws.tables["项目清单"].ref == "A2:F4"
    assert book["设备台账"]["A1"].value == "=1+1" and "登记台账" not in load(made).words("待办")


def _parts(path):
    import zipfile
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


def test_ledger_leaves_every_other_part_byte_identical(made, work, run):
    """动态数组的元数据、图表、扩展下拉都不经过 openpyxl。"""
    import zipfile
    run("edit", "滨江", "--status", "待实施", "--set", "客户=A&B <公司>", "--set", "实际竣工=2026-05-06", "--yes")
    for n in ("一", "二"):
        run("new", f"广州_{n}楼", "--company", "甲公司", "--mode", "简单", "--set", "状态=实施中", "--set", "实际竣工=2026-01-02", "--yes")
    path = _ledger(work)
    parts = _parts(path)
    sheet = parts["xl/worksheets/sheet1.xml"].decode()
    ext = '<extLst><ext uri="{CCE6A557}" xmlns:x14="urn:x14"><x14:dataValidations count="1"/></ext></extLst>'
    parts["xl/worksheets/sheet1.xml"] = sheet.replace("</worksheet>", ext + "</worksheet>").encode()
    parts |= {"xl/metadata.xml": b"<metadata/>", "xl/charts/chart1.xml": b"<x/>"}
    with zipfile.ZipFile(path, "w") as z:
        for n, data in parts.items():
            z.writestr(n, data)
    run("list", "--ledger", path, "--yes")
    new = path.with_name(f"总台账_更新{DAY:%Y%m%d}.xlsx")
    after = _parts(new)
    assert list(after) == list(parts)
    assert {n for n in parts if parts[n] != after[n]} <= {"xl/worksheets/sheet1.xml", "xl/tables/table1.xml", "xl/styles.xml", "xl/workbook.xml"}
    assert ext in after["xl/worksheets/sheet1.xml"].decode()
    ws = load_workbook(new)["项目表"]
    assert ws["C3"].value == "A&B <公司>" and ws["D3"].value.date() == date(2026, 5, 6) and ws["D3"].is_date
    assert [ws.cell(r, 1).value for r in (3, 4, 5)] == ["=ROW()-2"] * 3 and ws.tables["项目清单"].ref == "A2:F5"
    assert ws["D5"].value.date() == date(2026, 1, 2) and {ws["B4"].value, ws["B5"].value} == {"一楼", "二楼"}


def test_ledger_fills_blank_rows_inside_the_table(made, work, run):
    run("edit", "滨江", "--status", "待实施", "--yes")
    path = _ledger(work)
    book = load_workbook(path)
    ws = book["项目表"]
    ws["F3"], ws["B3"] = "广州_别的", "别的"
    ws.tables["项目清单"].ref = "A2:F6"
    ws["B8"] = "表格下面的说明"
    book.save(path)
    run("list", "--ledger", path, "--yes")
    ws = load_workbook(path.with_name(f"总台账_更新{DAY:%Y%m%d}.xlsx"))["项目表"]
    assert ws["F4"].value == "广州_滨江大楼" and ws.tables["项目清单"].ref == "A2:F6" and ws["B8"].value == "表格下面的说明"


# ── 索引、视图 ──

def test_index_is_incremental_and_rebuildable(made, work, tmp_path):
    cfg = config.load()
    assert index.scan(cfg)[1] == 0  # 新建时已更新
    (made / "Finder放的.pdf").write_text("x")
    assert index.scan(cfg)[1] == 1
    (tmp_path / "state/index.sqlite").write_bytes(b"broken" * 500)
    rows, fresh = index.scan(cfg)
    assert fresh == 1 and rows[0].fields["项目名称"] == "滨江大楼"
    made.rename(work / "搬走")
    assert index.scan(cfg)[0] == []
    with sqlite3.connect(tmp_path / "state/index.sqlite") as db:
        assert db.execute("SELECT count(*) FROM projects").fetchone()[0] == 0


def test_views_and_filters(made, work, run, js):
    run("new", "深圳_乙楼", "--company", "乙公司", "--mode", "标准", "--category", "智慧消防", "--set", "状态=实施中", "--yes")
    run("new", "深圳_丙楼", "--company", "乙公司", "--mode", "标准", "--category", "弱电智能化", "--set", "状态=未成交", "--yes")
    names = lambda *a: [r["名称"] for r in js("list", *a)]
    assert sorted(names("--view", "进行中")) == ["广州_滨江大楼", "深圳_乙楼"] and names("--view", "已归档") == ["深圳_丙楼"]
    assert names("--city", "深圳", "--status", "实施中") == ["深圳_乙楼"] and names("--category", "弱电智能化") == ["深圳_丙楼"]
    run("show", "丙楼")
    assert names("--view", "最近使用")[0] == "深圳_丙楼" and names("滨江 甲公司") == ["广州_滨江大楼"]


def test_ambiguous_names_are_refused(made, run):
    run("new", "广州_滨江二期", "--company", "甲公司", "--mode", "简单", "--yes")
    assert "多个项目" in run("show", "滨江", code=2)


# ── 外部命令、TUI 辅助 ──

@pytest.fixture
def doc(tmp_path, monkeypatch):
    d = tmp_path / "bin"
    d.mkdir()
    f = d / "doc"
    f.write_text('#!/bin/sh\n[ "$1" = use ] || exit 2\n[ "$2" = --help ] && exit 0\necho "$PWD $*"\nexit 4\n')
    f.chmod(f.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}/usr/bin:/bin")


def test_external_tool_is_probed_recorded_and_not_undoable(made, run, doc):
    out = run("open", "滨江", "--tool", "doc", "--", "use", "购销合同", "--dry-run", code=4)
    assert f"{made.resolve()} use 购销合同 --dry-run" in out
    op = journal.operations()[0]
    assert op["title"] == "外部命令 doc use" and op["status"] == "失败" and not journal.undoable(op)
    assert "不能撤销" in run("undo", op["id"], "--yes", code=2)
    assert "没有子命令" in run("open", "滨江", "--tool", "doc", "--", "nope", code=2)
    assert "没有子命令" in run("open", "滨江", "--tool", "tidy", "--", "find", code=2)  # macOS 自带的 HTML tidy 不是它
    assert "本机没有 device" in run("open", "滨江", "--tool", "device", "--", "status", code=2)


def test_tui_helper(made, run, tmp_path, monkeypatch):
    (tmp_path / "tui").mkdir()
    monkeypatch.setenv("PROJECT_TUI_STATE", str(tmp_path / "tui"))
    assert str(made) in run("_tui", "rows")
    run("_tui", "view", "-1")
    assert run("_tui", "rows") == ""
    run("_tui", "view", "1")
    run("_tui", "filter", "city", "深圳")
    assert run("_tui", "rows") == ""
    run("_tui", "filter", "", "清除筛选")
    assert str(made) in run("_tui", "rows")
    assert "滨江大楼" in run("_tui", "preview", made)


def test_menu_without_fzf(made, monkeypatch, capsys):
    from project import tui
    answers = iter(["v", "3", "/滨江", "1", "1", "q"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert tui.menu(config.load()) == 0
    out = capsys.readouterr().out
    assert "待处理 1" in out and str(made) in out


def test_model_fields_cover_the_requirements():
    want = "项目名称 城市 所属公司 项目类别 子系统 管理模式 状态 客户 联系人 电话 地址 项目经理 项目编号 创建日期 计划开始 计划结束 实际竣工 报价金额 合同金额 签约日期"
    assert set(want.split()) <= set(model.FIELDS) and len(model.STATUSES) == 8


PM = ("WBS 编号=编号", "任务名称=名称", "计划完成=计划结束", "实际完成=实际结束", "前置任务=依赖")  # 与 docs/迁移方案.md 的写法一致


def test_import_from_pm_export_layout(made, run, tmp_path, load):
    book = Workbook()
    ws = book.active
    ws.title = "进度计划"
    ws.append(["某项目 进度计划"])
    ws.append(["序号", "WBS 编号", "任务名称", "交付物", "负责人", "前置任务", "里程碑", "计划开始", "计划完成", "实际开始", "实际完成"])
    ws.append([1, "1.1", "合同签订", "合同", "张工", None, "是", date(2026, 1, 1), date(2026, 1, 1), None, None])
    ws.append([2, "2.1", "深化设计", "施工图", "李工", "1.1", None, date(2026, 1, 2), date(2026, 1, 9), None, None])
    path = tmp_path / "pm.xlsx"
    book.save(path)
    run("progress", "滨江", "mode", "完整", "--yes")
    run("progress", "滨江", "import", path, "--sheet", "进度计划", *(x for m in PM for x in ("--map", m)), "--yes")
    rows = load(made).items("任务")
    assert [r["编号"] for r in rows] == ["1.1", "2.1"] and rows[1]["依赖"] == ["1.1"] and rows[1]["计划结束"] == date(2026, 1, 9)


def test_batch_failure_reports_what_was_done(work, run, monkeypatch):
    _old(work), _old(work, "深圳_弱电改造")
    real = journal.apply

    def flaky(plan):
        if "深圳" in plan.title:
            from project import ProjectError
            raise ProjectError("磁盘满")
        return real(plan)
    monkeypatch.setattr(journal, "apply", flaky)
    out = run("adopt", "--all", "--mode", "标准", "--yes", code=2)
    assert "磁盘满" in out and "前面 1 个已完成" in out and journal.operations()[0]["id"] in out


def test_show_requires_name_even_in_terminal(made, run, js, monkeypatch):
    from project import cli

    monkeypatch.setattr(cli, "tty", lambda: True)
    assert "按 Tab 选择" in run("show", code=2)
    assert "缺少：项目" in js("show", code=2)["错误"]
    assert "滨江大楼" in run("show", "滨江")


def test_show_summary_matches_preview_and_preserves_json(made, run, js, monkeypatch):
    run("edit", "滨江", "--status", "待验收", "--material", "培训记录=已具备", "-y")
    text = run("show", "滨江")
    assert text.index("待处理") < text.index("当前必备") < text.index("基本信息") < text.index(str(made))
    assert text.count("点位表") == 1 and "点位表、安装照片" in text
    assert "培训记录（可选）" in text and "未到阶段" in text and "竣工验收单" in text
    assert "按需" in text and "方案书" in text and "缺 6 份必备资料" in text
    assert "当前必备 0/6" in text and "1/10 已具备" in text
    assert run("_tui", "preview", made).strip() == text.split(str(made))[0].strip()
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("UI_COLOR", "always")
    assert "\033[" in run("show", "滨江")
    monkeypatch.setenv("NO_COLOR", "1")
    assert "\033[" not in run("show", "滨江")
    obj = js("show", "滨江")
    assert len(obj["资料"]) == 10 and sum(i["kind"] == "缺失" for i in obj["待处理"]) == 6


def test_show_unmanaged_is_read_only(work, run, tmp_path):
    folder = work / "乙公司/01_客户项目/深圳_旧项目"
    folder.mkdir()
    (folder / "报价单.xlsx").touch()
    for old in (False, True):
        if old:
            (folder / overview.NAME).write_text("# 历史记录")
        before = snapshot(tmp_path)
        out = run("show", "旧项目")
        assert "未接管" in out and "报价单.xlsx" in out
        assert ("旧版概览" if old else "没有项目概览") in out
        assert "还没有接管" in run("show", "旧项目", "--json", code=2)
        assert snapshot(tmp_path) == before
