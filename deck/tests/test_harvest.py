import os

import pytest

from deck.common import undo
from deck.guide import RUNS
from deck import harvest
from deck import cli
from deck import planner


def _project(root, name, title, *, mtime):
    p = root / "projects" / name
    for d in ("exports", "svg_output", "images", "sources", "notes"):
        (p / d).mkdir(parents=True)
    (p / "design_spec.md").write_text(f"<!-- x -->\n# {title} - Design Spec\n", encoding="utf-8")
    deck = p / "exports" / f"{name}_20261210_native.pptx"
    deck.write_bytes(name.encode())
    os.utime(deck, (mtime, mtime))
    return p


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(RUNS, "path", tmp_path / "runs.tsv")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    task = tmp_path / "Outputs/_general/2026-12-06-deck"
    p = _project(task, "deck_zj", "安消方案", mtime=2_000_000_000)
    _project(task, "deck_plain", "安消方案", mtime=1_900_000_000)
    (p / "svg_output/01.svg").write_text('<image href="../images/scene.png"/><image href="../images/dh_a.png"/>', encoding="utf-8")
    for name, data in {"scene.png": b"scene", "dh_a.png": b"devA", "unused.png": b"unused"}.items():
        (p / "images" / name).write_bytes(data)
    (p / "sources/0_球机DH-SDT-8C2425.pdf").write_bytes(b"sheet1")
    (p / "sources/10_复合型摄像机DH-HY-SAV849HA.pdf").write_bytes(b"wired")
    (p / "sources/11_复合型摄像机DH-HY-SAV849HA.pdf").write_bytes(b"wifi")
    (p / "sources/说明书.pdf").write_bytes(b"nomodel")
    (p / "sources/0_球机DH-SDT-8C2425.md").write_text("400 万像素", encoding="utf-8")
    (p / "notes/total.md").write_text("讲稿", encoding="utf-8")
    (task / "场景生图提示词.md").write_text("prompt", encoding="utf-8")
    (task / "设备确认表.xlsx").write_bytes(b"table")
    company = tmp_path / "Work/乙公司｜B"
    dest = company / "05_宣传推广/安防"
    dest.mkdir(parents=True)
    (company / "05_宣传推广/素材").mkdir()
    (company / "05_宣传推广/素材/旧图.png").write_bytes(b"devA")  # already in Work under another name
    kb = company / "00_项目库"
    kb.mkdir()
    (kb / "AGENTS.md").write_text("单一来源", encoding="utf-8")
    (kb / "产品体系.md").write_text("# 产品体系", encoding="utf-8")
    (kb / "资料索引.md").write_text("> 自动生成，不要手改：…", encoding="utf-8")
    monkeypatch.setenv("TIDY_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setattr(harvest, "STATE", tmp_path / "state/harvests.tsv")
    monkeypatch.setattr(cli, "refresh_kb", lambda paths: [])
    return task, p, company, dest


def test_editions_are_projects_with_an_export_newest_first(setup):
    task, p, _, _ = setup
    found = harvest.editions(task)
    assert [e.project.name for e in found] == ["deck_zj", "deck_plain"]
    assert found[0].title == "安消方案" and found[0].pdf is None


def test_only_images_the_slides_use(setup):
    _, p, _, _ = setup
    assert [i.name for i in harvest.used_images(p)] == ["dh_a.png", "scene.png"]


@pytest.mark.parametrize("name, want", [
    ("3_8口PoE交换机DH-S4100-8GT2GT-110.pdf", "DH-S4100-8GT2GT-110_8口PoE交换机_产品单页.pdf"),
    ("安消一体终端CTG-1021产品单页.PDF", "CTG-1021_安消一体终端_产品单页.pdf"),
    ("说明书.pdf", None),
])
def test_sheets_are_named_by_model(name, want):
    assert harvest.sheet_name(name) == want


def test_build_copies_deck_sheets_used_images_and_prompts_and_asks_the_rest(setup):
    task, _, company, dest = setup
    h = harvest.build(harvest.editions(task)[0], task, dest, "安防")
    got = {(i.reason, i.dst.relative_to(company).as_posix()) for i in h.items}
    assert got == {
        ("成品", "05_宣传推广/安防/安消方案.pptx"),
        ("产品单页", "03_技术资料/设备彩页/安防/DH-SDT-8C2425_球机_产品单页.pdf"),
        ("产品单页", "03_技术资料/设备彩页/安防/DH-HY-SAV849HA_复合型摄像机_产品单页.pdf"),
        ("素材", "05_宣传推广/素材/安防/scene.png"),
        ("生图提示词", "05_宣传推广/素材/安防/场景生图提示词.md"),
    }
    assert all(i.kind == "copy" for i in h.items)
    assert [s.name for s in h.present] == ["dh_a.png"]  # same bytes as 素材/旧图.png
    questions = {s.name: q for s, q in h.asks}
    assert "同名但内容不同" in questions["11_复合型摄像机DH-HY-SAV849HA.pdf"]  # two variants of one model
    assert "没有型号" in questions["说明书.pdf"]
    assert "工作底稿" in questions["设备确认表.xlsx"]


def test_a_deck_already_there_becomes_the_older_version(setup):
    task, _, _, dest = setup
    (dest / "安消方案.pptx").write_bytes(b"older")
    h = harvest.build(harvest.editions(task)[0], task, dest, "安防")
    moves = [(i.kind, i.dst.relative_to(dest).as_posix()) for i in h.items if "成品" in i.reason or i.kind == "move"]
    assert moves == [("move", "旧版本/安消方案_v1.0.pptx"), ("copy", "安消方案_v2.0.pptx")]


def test_cli_previews_then_copies_leaving_outputs_alone_and_undoes(setup, tmp_path):
    task, p, company, dest = setup
    assert cli.main(["harvest", str(task), "--project", "zj", "--to", str(dest), "--model", "none"]) == 3  # 不在终端又没加 -y：没有执行
    assert not (dest / "安消方案.pptx").exists()  # not in a terminal, no -y: nothing changes
    assert cli.main(["harvest", str(task), "--project", "zj", "--to", str(dest), "--model", "none", "-y"]) == 0
    plan = sorted((tmp_path / "out").glob("*-tidy-harvest*/harvest.tsv"))[-1]
    assert plan.is_file()
    deck = dest / "安消方案.pptx"
    assert deck.read_bytes() == b"deck_zj" and (p / "exports/deck_zj_20261210_native.pptx").exists()
    assert (company / "05_宣传推广/素材/安防/scene.png").read_bytes() == b"scene"
    (_, _, project, log), = [l.split("\t") for l in harvest.STATE.read_text(encoding="utf-8").splitlines()]
    assert project == str(p)
    assert undo(RUNS.latest().log) == []
    assert not deck.exists() and not (company / "03_技术资料/设备彩页").exists()


def test_several_editions_need_a_choice_without_a_terminal(setup, capsys):
    task, _, _, dest = setup
    assert cli.main(["harvest", str(task), "--to", str(dest), "--model", "none"]) == 2
    assert "--project" in capsys.readouterr().err


def test_the_draft_prompt_has_the_rules_notes_and_hand_written_pages_only(setup, monkeypatch, tmp_path):
    task, _, company, _ = setup
    edition = harvest.editions(task)[0]
    text = harvest.prompt(edition, task, company)
    assert "单一来源" in text and "讲稿" in text and "400 万像素" in text and "# 产品体系" in text
    assert "自动生成" not in text and "prompt" not in text.split("=====", 1)[1]
    seen = {}
    monkeypatch.setattr(planner, "structured", lambda prompt, schema, model: seen.update(schema=schema, model=model) or {
        "edits": [{"page": "产品体系.md", "section": "安防设备", "text": "| DH-SDT-8C2425 | 400 万 |",
                   "source": "0_球机DH-SDT-8C2425.md", "status": "已核实"}]})
    out = tmp_path / "draft"
    out.mkdir()
    md = harvest.write_draft(out, edition, harvest.draft(edition, task, company, "claude")).read_text(encoding="utf-8")
    assert seen == {"schema": harvest.KNOWLEDGE_SCHEMA, "model": "claude"}
    assert "## 产品体系.md" in md and "安防设备（已核实，出自 0_球机DH-SDT-8C2425.md）" in md and "没有改任何页面" in md


def test_knowledge_schema_is_strict():
    item = harvest.KNOWLEDGE_SCHEMA["properties"]["edits"]["items"]
    assert item["additionalProperties"] is False and set(item["required"]) == set(item["properties"])


def test_dry_run_has_no_side_effects(setup, tmp_path, monkeypatch):
    task, _, _, dest = setup
    monkeypatch.setattr(harvest, "draft", lambda *args: pytest.fail("preview must not contact a model"))
    monkeypatch.setattr(cli.common, "output_dir", lambda *args: pytest.fail("preview must not create a report"))
    assert cli.main(["harvest", str(task), "--project", "zj", "--to", str(dest), "--model", "claude", "-n"]) == 0


def test_copy_presentation_locally(tmp_path, monkeypatch):
    from zipfile import ZipFile
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.subprocess, "call", lambda *args: pytest.fail("unexpected external call"))
    src = tmp_path / "模板.pptx"
    with ZipFile(src, "w") as z:
        z.writestr("ppt/presentation.xml", "<presentation/>")
    dst = tmp_path / "汇报.pptx"
    args = ["new", "--from", "模板.pptx", "-o", "汇报.pptx"]
    assert cli.main([*args, "-n"]) == 0 and not dst.exists()
    assert cli.main([*args, "-y"]) == 0 and dst.read_bytes() == src.read_bytes()
    assert cli.main([*args, "-y"]) == 2


def test_archive_json_preview(setup, capsys):
    import json
    task, _, _, dest = setup
    assert cli.main(["harvest", str(task), "--project", "zj", "--to", str(dest), "--json", "-n"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert not result["已执行"] and result["模型"] == "none" and result["成品"]
