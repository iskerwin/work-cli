"""选择界面的每个流程：真走 cli，只换掉输入；配置里的根目录是诱饵，任何动作都不能碰它。"""
import json
import os
import shutil
import subprocess
import sys
from datetime import date

import pytest
from conftest import snapshot
from openpyxl import Workbook, load_workbook

from project import cli, config, docs, flows, journal, model, tui

FAKE = r'''#!PYTHON
import json, os, sys
from pathlib import Path
name, args = Path(sys.argv[0]).name, sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps([name, args, os.environ.get("TIDY_WORK"), os.getcwd(), os.environ.get("XDG_STATE_HOME"), os.environ.get("TIDY_OUTPUT")], ensure_ascii=False) + "\n")
if "--help" in args:
    if name == "doc" and args[0] == "fill" and os.environ.get("FAKE_DOC") == "new":
        print("  -y, --yes   跳过确认，直接执行")
    sys.exit(0 if args[0] in ("list", "fill", "use", "new", "scan", "platform", "accept", "install", "service", "find") else 2)
if name == "doc" and args[0] == "fill" and len(args) > 2:
    if ("-y" in args) != (os.environ.get("FAKE_DOC") == "new"):
        sys.exit(3 if "-y" not in args else "doc：不认识 -y")
if args == ["list"]:
    print("合同    购销合同  项目合同\n报价采购  报价单\n清单    设备清单\n施工    开工报告\n\n说明  一行说明")
elif args[0] == "fill" and len(args) == 2:
    if args[1] == "开工报告":
        sys.exit("doc：「开工报告」不能按数据填，用 doc use 复制后再填")
    if args[1] == "会议纪要":
        print("表单    项目名称\n表单    议题")
        sys.exit(0)
    if args[1] == "设备清单":
        print(json.dumps({"标题": "x", "项目名称": "", "编制单位": "", "编制日期": "", "明细": []}, ensure_ascii=False))
    else:
        print("填      合同名称\n填      甲方名称\n填      乙方名称\n填      甲方联系人及电话\n填      合同总价（小写）\n填      税率\n选一项  甲方／乙方\n表格列  序号、名称、品牌、型号、单位、数量、单价、金额")
elif args[0] == "fill":
    Path(args[2]).write_text(Path(args[4]).read_text())
    print(args[2], "\n还有 1 处没填：税率")
    sys.exit(1)
elif args[0] == "use":
    place = next(Path(os.environ["TIDY_WORK"]).glob("*/01_客户项目/" + args[2]))
    (place / (args[1] + "_草稿.docx")).write_text("空白")
elif args[0] == "accept":
    (Path(args[1]) / "合同.docx").write_text("表")
'''


@pytest.fixture
def decoy(tmp_path, work, monkeypatch):
    """配置指向另一个根目录，里面有同名项目；环境变量不设，只靠 --root。"""
    real = tmp_path / "Real"
    monkeypatch.delenv("PROJECT_ROOT")
    (tmp_path / "config.yaml").write_text(f"根目录: {real}\n", encoding="utf-8")
    (real / "甲公司/01_客户项目/广州_滨江大楼").mkdir(parents=True)
    (real / "甲公司/01_客户项目/广州_滨江大楼/真实.txt").write_text("别动")
    before = snapshot(real)
    yield real
    assert snapshot(real) == before


@pytest.fixture
def cfg(work, decoy):
    return config.load(work)


@pytest.fixture
def made(work, decoy, run):
    run("new", "--root", work, "广州_滨江大楼", "--company", "甲公司", "--mode", "标准", "--category", "智慧消防", "--set", "客户=某客户",
        "--set", "联系人=张三", "--set", "合同金额=23000", "--yes")
    return work / "甲公司/01_客户项目/广州_滨江大楼"


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """假的 doc / device / tidy，和一个一运行就留下痕迹的旧 project。"""
    d, log = tmp_path / "bin", tmp_path / "calls.jsonl"
    d.mkdir()
    for name in ("doc", "device", "tidy"):
        (d / name).write_text(FAKE.replace("PYTHON", sys.executable), encoding="utf-8")
    (d / "project").write_text(f"#!/bin/sh\ntouch {tmp_path}/old-project-ran\nexit 9\n")
    for f in d.iterdir():
        f.chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(log))
    yield lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    assert not (tmp_path / "old-project-ran").exists()


@pytest.fixture
def play(cfg, monkeypatch, capsys):
    """执行一个菜单动作，按顺序回答提问；答案要正好用完。"""
    monkeypatch.setattr(cli, "tty", lambda: True)

    def go(what, folder, *answers, code=0):
        left = [str(a) for a in answers]
        monkeypatch.setattr("builtins.input", lambda q="": (print(q), left.pop(0))[1])
        got = tui.act(cfg, what, str(folder))
        out = "".join(capsys.readouterr())
        assert got == code and not left, f"{what} 退出码 {got}，没用到的回答 {left}\n{out}"
        return out
    return go


def meta(folder, cfg):
    return model.load(folder, cfg)


# ── 文档 ──

def test_make_document_with_project_fields(made, cfg, play, tools):
    # 第 1 个模板，带入资料，我方乙方，全部带入，补一个，继续，对外，确认
    out = play("doc", made, 1, 1, "", "all", "税率=13%", "", "", "y")
    drafts = [f for f in made.rglob("*草稿*") if f.is_file()]
    assert len(drafts) == 1, out
    got = json.loads(drafts[0].read_text())
    assert got["甲方名称"] == "某客户" and got["乙方名称"] == "甲公司" and got["甲方联系人及电话"] == "张三"
    assert got["合同总价（小写）"] == "23,000.00" and got["税率"] == "13%"
    assert all(c[2] == str(cfg.root) for c in tools())
    # 草稿不算已签的合同，索引已经更新
    assert next(m for m in meta(made, cfg).materials() if m.name == "合同").state != "已具备"
    from project import index
    assert index.scan(cfg)[1] == 0


def test_make_document_choose_fields_or_none(made, cfg, play, tools):
    play("doc", made, 1, 1, "甲方", "1-2", "", "", "y")
    got = json.loads(next(f for f in made.rglob("*草稿*") if f.is_file()).read_text())
    assert len(got) == 2
    play("doc", made, 1, 2, "税率=6%", "", "", "n", code=cli.NOT_RUN)
    assert len([f for f in made.rglob("*草稿*") if f.is_file()]) == 1


def test_document_undo_removes_only_the_draft(made, cfg, play, tools):
    before = snapshot(made)
    play("doc", made, 1, 1, "", "all", "", "", "y")
    ops = [o for o in journal.operations(str(made)) if journal.undoable(o)]
    assert ops[0]["title"].startswith("制作文档")
    assert not [o for o in journal.operations(str(made)) if o["status"] == "失败"]
    play("undo", made, 1, "y")
    assert {k: v for k, v in snapshot(made).items() if v is not None} == {k: v for k, v in before.items() if v is not None}


def test_blank_template_stays_under_root(made, cfg, play, tools):
    play("doc", made, 5, 3)
    assert (made / "开工报告_草稿.docx").exists()
    assert "不能按数据填" in play("doc", made, 5, 1, code=2)


def test_cli_document(made, work, cfg, run, tools):
    run("add", "滨江", "--root", work, "--doc", "购销合同", "--side", "甲方", "--fill", "税率=9%", "--fill", "甲方名称=", "--yes")
    got = json.loads(next(f for f in made.rglob("*草稿*") if f.is_file()).read_text())
    assert got["乙方名称"] == "某客户" and got["税率"] == "9%" and "甲方名称" not in got
    assert "没有这些空" in run("add", "滨江", "--root", work, "--doc", "购销合同", "--fill", "没有的=1", code=2)


@pytest.mark.parametrize("version", ["old", "new"])
def test_doc_fill_gets_yes_only_after_confirmation(version, made, work, run, js, tools, monkeypatch):
    """新版 doc fill 没有 -y 就退出 3，旧版不认识 -y；预览和没确认时都不生成。"""
    monkeypatch.setenv("FAKE_DOC", version)
    fills = lambda: [c[1] for c in tools() if c[1][0] == "fill" and len(c[1]) > 2 and "--help" not in c[1]]
    args = ("add", "滨江", "--root", work, "--doc", "报价单")
    before, ops = snapshot(made), len(journal.operations())
    out = run(*args, "-n") + run(*args, "-n", "-y")
    assert "草稿" in out and "没填" in out and "税率" in out
    assert "没有执行" in run(*args, code=3) and js(*args, code=3)["已执行"] is False
    assert snapshot(made) == before and len(journal.operations()) == ops and fills() == []
    run(*args, "-y")
    [call] = fills()
    assert ("-y" in call) == (version == "new") and [f for f in made.rglob("*草稿*") if f.is_file()]


def test_external_not_run_is_not_a_failure(made, work, run, tools, tmp_path):
    (tmp_path / "bin/device").write_text('#!/bin/sh\n[ "$2" = --help ] && exit 0\nexit 3\n')
    out = run("open", "滨江", "--root", work, "--tool", "device", "--", "accept", made, code=3)
    assert "没有执行" in out and "-y" in out and journal.operations()[0]["status"] == "未执行"


def test_devices_go_into_the_list(made, work, cfg, run, tools):
    run("edit", "滨江", "--root", work, "--set", "设备管理=简单", "--yes")
    run("add", "滨江", "--root", work, "--device", "烟感", "--model", "JTY", "--qty", "20", "--unit", "只", "--yes")
    p = meta(made, cfg)
    assert docs.carry(p, docs.form(cfg, "购销合同"), "乙方")["表格"] == [["1", "烟感", "", "JTY", "只", "20", "", ""]]
    assert docs.carry(p, docs.form(cfg, "设备清单"), "乙方")["明细"][0][5] == 20


# ── 设备、外部命令 ──

def test_device_flow(made, cfg, play, tools):
    modes = list(model.DEVICE_MODES)
    play("device", made, 1, modes.index("详细") + 1, "y", "主机", "GST", "SN1", "消控室", "y")
    [item] = meta(made, cfg).items("设备清单")
    assert item["名称"] == "主机" and item["序列号"] == "SN1"
    assert "主机" in play("device", made, 4)
    out = play("device", made, 7, "y")  # 验收单生成后，概览里的文件清单跟着刷新
    assert "刷新概览" in out and (made / "合同.docx").exists()
    play("device", made, 5, "")
    play("device", made, 6, "")
    play("device", made, 8, "序列号 SN1", "移机", "大厅", "")
    play("device", made, 8, "序列号 SN1", "维修", "漏报")
    assert [c[1][:2] for c in tools() if c[0] == "device" and "--help" not in c[1]][-3:] == [
        ["platform", "export"], ["install", str(made)], ["service", str(made)]]
    calls = [c for c in tools() if c[0] == "device" and "--help" not in c[1]]
    assert all(str(made) in c[1] and c[2] == str(cfg.root) for c in calls)


def test_external_dry_run_does_not_start_it(made, work, run, tools):
    run("open", "滨江", "--root", work, "--tool", "device", "--dry-run", "--", "accept", made)
    assert [c[1] for c in tools()] == [["accept", "--help"]]


def test_rehearsal_keeps_tool_state_out_of_the_real_one(made, work, run, tools, tmp_path, monkeypatch):
    """另一个根目录：记录和产物改放别处，会动其他目录的 tidy 不运行；配置里的根目录照常。"""
    run("open", "滨江", "--root", work, "--tool", "doc", "--", "new", "通知")
    assert all(c[4].startswith(str(tmp_path / "state")) and c[5].startswith(str(tmp_path / "state")) for c in tools())
    seen = len(tools())
    assert "只能用 tidy find" in run("open", "滨江", "--root", work, "--tool", "tidy", "--", "sort", "--yes", code=2)
    assert len(tools()) == seen
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    (tmp_path / "config.yaml").write_text(f"根目录: {work}\n", encoding="utf-8")
    run("open", "滨江", "--tool", "doc", "--", "new", "通知")
    assert tools()[-1][4] is None and tools()[-1][2] == str(work)


def test_hand_to_model_then_archive(made, cfg, play, tools, tmp_path):
    (tmp_path / "成品.docx").write_text("x")
    play("doc", made, 1, 4, "是", "急", tmp_path / "成品.docx", "合同", "", "", "y")
    call = next(c for c in tools() if c[1][0] == "new" and "--help" not in c[1])
    assert "客户：某客户" in " ".join(call[1]) and (made / "合同.docx").exists()


# ── 进度 ──

def test_progress_flow_round_trip(made, cfg, play, tmp_path):
    play("progress", made, 2, 2, "y")
    assert meta(made, cfg).get("进度模式") == "简单"
    blanks = [""] * (len([k for k in flows.progress.fields_of("节点") if k != "名称"]) - 1)
    play("progress", made, 3, "进场", "2026-12-20", *blanks, "y")
    book = tmp_path / "进度.xlsx"
    play("progress", made, 5, book, "y")
    wb = load_workbook(book)
    for row in wb["进度"].iter_rows():
        for c in row:
            if str(c.value)[:10] == "2026-12-20":
                c.value = date(2026, 12, 25)
    wb.save(book)
    play("progress", made, 6, book, "y")
    [node] = meta(made, cfg).items("节点")
    assert node["名称"] == "进场" and node["计划"] == date(2026, 12, 25)
    play("progress", made, 4, "进场", "y")
    assert meta(made, cfg).items("节点") == []


def test_import_old_table_guesses_columns(made, cfg, play, tmp_path):
    play("progress", made, 2, "完整", "y")
    wb = Workbook()
    wb.active.title = "计划"
    wb.active.append(["WBS 编号", "任务名称", "计划开始", "计划完成", "交付物"])
    wb.active.append(["1.1", "布线", date(2026, 1, 2), date(2026, 1, 9), "图"])
    wb.save(tmp_path / "旧.xlsx")
    play("progress", made, 6, tmp_path / "旧.xlsx", "", "", "", "", "y")
    [t] = meta(made, cfg).items("任务")
    assert (t["编号"], t["名称"], t["计划结束"]) == ("1.1", "布线", date(2026, 1, 9))


# ── 资料、撤销、模板、配置 ──

def test_material_not_applicable_then_undo_chosen(made, cfg, play):
    play("material", made, 1, 1, "不适用", "y")
    assert meta(made, cfg).materials()[0].state == "不适用"
    play("note", made, "后来的备注", "y")
    play("material", made, 2, "专家意见", 1, 1, "y")
    assert "专家意见" in [m.name for m in meta(made, cfg).materials()]
    play("undo", made, 1, "y")
    assert "专家意见" not in [m.name for m in meta(made, cfg).materials()]


def test_config_flow_writes_only_the_config(made, cfg, play, tmp_path, monkeypatch):
    key = list(cli.SETTING_KEY)[0]
    assert "根目录" in play("config", "", 1)
    before = (tmp_path / "config.yaml").read_bytes()
    play("config", "", 2, key, "")
    assert (tmp_path / "config.yaml").read_bytes() == before
    bad = tmp_path / "bad-editor"
    bad.write_text('#!/bin/sh\necho "根目录: [没写完" >> "$1"\n')
    bad.chmod(0o755)
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("EDITOR", str(bad))
    play("config", "", 3, "", code=2)  # 改坏了就改回
    assert (tmp_path / "config.yaml").read_bytes() == before


def test_template_upgrade_flow(made, work, cfg, play, tmp_path):
    name = next(m.name for m in meta(made, cfg).materials())
    play("material", made, 3, 1, "y")
    assert name not in [m.name for m in meta(made, cfg).materials()]
    assert "最新" in play("upgrade", made) and "最新" in play("templates", "")  # 主动移除的不会再加回来


# ── 批量 ──

def test_adopt_many(work, cfg, play):
    for n in ("深圳_甲楼", "深圳_乙楼", "深圳_丙楼"):
        (work / "乙公司/01_客户项目" / n).mkdir()
    play("adopt_many", "", "1,3", "简单", "y")
    managed = [p.name for p in model.folders(cfg) if cli._managed(p)]
    assert len(managed) == 2


def test_ledger_flow_writes_a_new_version(made, work, cfg, play, run):
    from test_work import _ledger
    run("edit", "滨江", "--root", work, "--status", "待实施", "--yes")
    path = _ledger(work)
    before = path.read_bytes()
    play("ledger", "", 1, "", "y")
    assert path.read_bytes() == before and len(list(path.parent.glob("总台账_更新*.xlsx"))) == 1


def test_batch_template_upgrade(made, work, decoy, cfg, play, tmp_path):
    run_cfg = config.load()
    data = {"根目录": str(decoy), "模板": json.loads(json.dumps(run_cfg["模板"], default=str))}
    name = next(m.name for m in meta(made, cfg).materials())
    text = json.dumps(data, ensure_ascii=False).replace(f'"{name}"', '"改了名的资料"')
    (tmp_path / "config.yaml").write_text(text, encoding="utf-8")
    cfg.data.update(config.load(work).data)
    play("templates", "", "all", "y")
    assert "改了名的资料" in [m.name for m in meta(made, config.load(work)).materials()]


def test_summary_and_ledger(made, work, cfg, play, tmp_path):
    play("summary", "", tmp_path / "汇总.xlsx", "y")
    assert (tmp_path / "汇总.xlsx").exists()
    play("ledger", "", tmp_path / "没有的台账.xlsx", "", "甲公司", code=2)


# ── 根目录 ──

def test_numbered_menu_keeps_root(made, work, decoy, tools, monkeypatch, capsys):
    """没有 fzf：project --root X 进菜单再做事，也只动 X。"""
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr(tui, "fzf_ready", lambda: False)
    note = list(flows.PROJECT).index("note") + 1
    answers = iter(["1", str(note), "菜单里记的", "y", "g", "", "q"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert tui.run(cli.config.load(work)) == 0
    out = capsys.readouterr().out
    assert "1 个项目，进行中 1" in out and "下一步  project list" in out
    assert "菜单里记的" in (made / "项目概览.md").read_text()


def test_fzf_helper_keeps_root(made, work, decoy, tmp_path):
    """fzf 那条路：tui.run 把根目录交给子进程，PATH 上的旧 project 不会被叫到。"""
    if not shutil.which("zsh"):
        pytest.skip("没有 zsh")
    d = tmp_path / "fake"
    d.mkdir()
    (d / "project").write_text(f"#!/bin/sh\ntouch {tmp_path}/old-project-ran\n")
    (d / "fzf").write_text(f'''#!/bin/sh
case "$*" in *--version*) echo 0.60.0; exit;; esac
cat > {tmp_path}/rows.$$
[ -e {tmp_path}/second ] && exit 130
touch {tmp_path}/second
printf 'q\\nmore\\n'
''')
    for f in d.iterdir():
        f.chmod(0o755)
    env = os.environ | {"PATH": f"{d}:{os.environ['PATH']}"}
    subprocess.run([sys.executable, "-c", f"from project import config, tui; from pathlib import Path; tui.run(config.load(Path({str(work)!r})))"],
                   env=env, timeout=60, stdin=subprocess.DEVNULL, capture_output=True)
    rows = "".join(f.read_text() for f in tmp_path.glob("rows.*"))
    assert str(made) in rows and str(decoy) not in rows and "批量接管" in rows
    assert not (tmp_path / "old-project-ran").exists()


def test_undo_never_crosses_roots(made, work, decoy, run, tmp_path):
    """演练目录里的操作，在别的根目录下看不到、也撤不了。"""
    other = tmp_path / "Other"
    (other / "丙公司/01_客户项目").mkdir(parents=True)
    op = next(o for o in journal.operations(str(made)) if journal.undoable(o))
    assert "没有可以撤销" in run("undo", "--root", other, "--yes", code=2)
    assert "另一个根目录" in run("undo", op["id"], "--root", other, "--yes", code=2)
    assert op["id"] not in run("history", "--root", other)
    run("undo", "--root", work, "--yes")


def test_fzf_header_shows_state_and_next_key(made, work, cfg, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PROJECT_TUI_STATE", str(tmp_path))
    (work / "乙公司/01_客户项目/深圳_空楼").mkdir()
    tui._rows(cfg)
    assert (tmp_path / "now").read_text().startswith("2 个项目，进行中 1，待处理") and "下一步  " in (tmp_path / "now").read_text()
    script = tui.SCRIPT.read_text()
    assert '--header="$now"' in script and "transform-header" in script


def test_linked_folders_only_for_the_configured_root(tmp_path, work, decoy):
    vault = tmp_path / "vault"
    vault.mkdir()
    (tmp_path / "config.yaml").write_text(f"根目录: {decoy}\n关联目录: [{vault}]\n", encoding="utf-8")
    assert config.load(work).linked() == [] and config.load().linked() == [vault.resolve()]


def test_every_cli_job_has_a_menu_entry():
    labels = {v[0] for t in (flows.PROJECT, flows.GLOBAL, flows.LOOSE) for v in t.values()}
    assert {"制作文档", "管理设备", "管理进度", "管理资料", "撤销指定操作", "修改配置和模板", "更新公司台账", "批量接管", "升级资料模板"} <= labels


# ── 简单项目 ──

def test_simple_project_has_no_business_status(work, cfg, run, js):
    folder = work / "乙公司/01_客户项目/深圳_空楼"
    folder.mkdir()
    out = run("adopt", folder, "--root", work, "--mode", "简单", "--yes")
    p = meta(folder, cfg)
    assert p.pending() == [] and "推测" not in out and p.get("状态") is None and p.get("项目类别") is None
    [row] = js("list", "--root", work)
    assert row["状态"] == "简单" and js("list", "--root", work, "--status", "简单")[0]["名称"] == "深圳_空楼"
    assert js("list", "--root", work, "--view", "进行中") == [] == js("list", "--root", work, "--view", "待处理")


def test_mode_switch_keeps_status(made, work, cfg, run, js):
    run("edit", "滨江", "--root", work, "--status", "实施中", "--yes")
    before = [m.name for m in meta(made, cfg).materials()]
    run("edit", "滨江", "--root", work, "--mode", "简单", "--yes")
    assert meta(made, cfg).get("状态") == "实施中" and js("list", "--root", work)[0]["状态"] == "简单"
    run("edit", "滨江", "--root", work, "--mode", "标准", "--yes")
    p = meta(made, cfg)
    assert p.status == "实施中" and p.get("项目类别") == "智慧消防" and [m.name for m in p.materials()] == before


def test_paused_only_in_all_and_filter(made, work, run, js):
    names = lambda *a: [r["名称"] for r in js("list", "--root", work, *a)]
    assert names("--view", "进行中") == ["广州_滨江大楼"]
    run("edit", "滨江", "--root", work, "--status", "已暂停", "--yes")
    assert names("--view", "进行中") == names("--view", "已归档") == []
    run("show", "滨江", "--root", work)
    assert names("--view", "最近使用") == names("--view", "待处理") == []
    assert names("--view", "待处理", "--status", "已暂停") == ["广州_滨江大楼"]
    assert names("--view", "全部") == names("--status", "已暂停") == ["广州_滨江大楼"]


def test_doc_form_fields(made, cfg, tools):
    form = docs.form(cfg, "会议纪要")
    assert form.fields == ["项目名称", "议题"] and not form.sheet
