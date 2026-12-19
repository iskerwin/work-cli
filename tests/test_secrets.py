"""凭据不能落盘：索引、日志、历史、版本、导出、提示。值都是合成的。"""
import io
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

from kb import ai, cli, store

S = "SIMULATION2026"
BODIES = [f"密码：xxx{S}", f"Authorization: Bearer {S}", f"密码：\n{S}", f"-----BEGIN PRIVATE KEY-----\n{S}\n-----END PRIVATE KEY-----"]


def holds(root: Path, word: str) -> list[str]:
    """哪些文件的名字或内容里有这个词（连 SQLite 的空页一起查）。"""
    return [str(p) for p in root.rglob("*") if word in p.name or (p.is_file() and (word.encode() in p.read_bytes() or word.lower().encode() in p.read_bytes() or word.encode("utf-16-le") in p.read_bytes()))]


def clean(home: Path) -> None:
    for at in ("state", "库", "xdg", "导出"):
        if (home / at).exists():
            assert holds(home / at, S) == []


def test_contents_never_reach_the_disk(libs, run, js):
    src = libs / "来源/甲库"
    for n, body in enumerate(BODIES):
        (src / f"说明{n}.md").write_text(f"# 设备说明\n\n独特正文{n}\n\n{body}\n")
    wb = Workbook()
    wb.active.append(["设备", "登录密码"])
    wb.active.append(["网关", S])
    wb.active["A5"].comment = __import__("openpyxl").comments.Comment("口令：" + S, "x")
    wb.save(src / "设备表.xlsx")
    run("refresh")
    for args in (["find", "独特正文"], ["list"], ["check"], ["refresh", "--rebuild"], ["daily"]):
        assert S not in run(*args, code=1 if args == ["check"] else 0)
    assert js("find", "独特正文")["结果"] == []
    assert "疑似含凭据" in js("find", "说明0")["结果"][0]["说明"]
    clean(libs)


def test_secret_added_later_is_wiped_from_the_index(libs, run, js):
    f = libs / "来源/甲库/说明.md"
    f.write_text("曾经收录的正文甲乙丙\n" * 300)
    run("refresh")
    f.write_text(f"曾经收录的正文甲乙丙\n密码：{S}\n")
    run("refresh")
    clean(libs)
    assert holds(libs / "state/index", "曾经收录的正文甲乙丙") == []


@pytest.mark.parametrize("rel", [f"密码：{S}/说明.md", f"密码_{S}/深层/说明.md", f"平台密码{S}.md", f"账号密码/{S}.md", f"password={S}/x/说明.pdf"])
def test_path_with_a_secret_is_not_stored_or_shown(libs, run, js, rel):
    for base in (libs / "来源/甲库", libs / "库/甲库"):
        at = base / rel
        at.parent.mkdir(parents=True, exist_ok=True)
        at.write_text("普通正文\n")
    (libs / "来源/甲库/正常.md").write_text("正常内容\n")
    out = run("refresh") + run("check", code=1) + run("find", "普通正文") + run("list") + run("daily") + run("history", "--steps") + json.dumps(js("check", code=1))
    assert S not in out and "2 个文件的文件名或上级目录疑似含凭据" in out and len(js("find", "正常内容")["结果"]) == 1
    assert holds(libs / "state", S) == []
    for x in (libs / "来源/甲库" / rel, libs / "库/甲库" / rel):
        assert S not in run("add", x, "--library", "甲库", "--yes", code=2)
        assert S not in run("open", x, code=2).replace(str(x), "")
    assert holds(libs / "state", S) == []


def test_file_renamed_to_a_secret_path_leaves_the_index(libs, run):
    f = libs / "来源/甲库/说明.md"
    f.write_text("正文\n")
    run("refresh")
    (f.parent / f"密码 {S}").mkdir()
    f.rename(f.parent / f"密码 {S}" / "说明.md")
    run("refresh")
    assert holds(libs / "state", S) == [] and "没有找到" in run("find", "说明")


def test_root_with_a_secret_path_is_refused(libs, run, tmp_path):
    bad = tmp_path / f"密码：{S}"
    bad.mkdir()
    assert S not in run("config", "source", "甲库", "--dir", bad, "--yes", code=2)
    assert S not in run("config", "library", "新", "--dir", bad / "x", "--yes", code=2)
    (tmp_path / "config.yaml").write_text(f"库:\n  甲: {{目录: '{bad}'}}\n")
    assert S not in run("refresh", code=2)
    assert holds(tmp_path / "state", S) == []


@pytest.mark.parametrize("body", BODIES)
def test_writes_are_refused_without_echo(libs, run, new, body, tmp_path):
    i = new("自由笔记", "普通", "--library", "甲库")
    f = tmp_path / "正文.md"
    f.write_text(body)
    for args in (["add", body, "--library", "甲库"], ["edit", i, "--body", f], ["edit", i, "--set", f"摘要={body.splitlines()[0]}{S}"], ["new", "自由笔记", "甲", "--body", f, "--library", "甲库"], ["add", f, "--library", "甲库"],
                 ["version", i, "save", "--note", f"密码：{S}"], ["lookup", f"密码：{S}"]):
        assert S not in run(*args, *([] if args[0] == "lookup" else ["--yes"]), code=2)
    clean(libs)


def test_note_that_already_has_a_secret_is_never_snapshotted(libs, run, js):
    at = libs / "库/甲库/手写.md"
    at.write_text(f"# 手写\n\n密码：{S}\n")
    run("refresh")
    i = js("find", "手写")["结果"][0]["标识"]
    for args in (["edit", i, "--set", "标签=a"], ["version", i, "save", "--note", "x"], ["ai", i]):
        assert S not in run(*args, "--yes", code=2)
    assert S not in run("export", i, "--yes") and S not in run("show", i)
    assert holds(libs / "state", S) == [] and at.read_text().endswith(f"密码：{S}\n")


def test_unreadable_or_partly_read_files_are_not_copied(libs, run, tmp_path):
    for name, data in (("录像.mp4", b"xx"), ("坏.docx", b"PK\x03\x04"), ("图.png", b"\x89PNG")):
        f = tmp_path / name
        f.write_bytes(data)
        assert "不能确认" in run("add", f, "--library", "甲库", "--yes", code=2) and f.exists()
    assert not (libs / "库/甲库/原件").exists()


def test_credentials_are_only_references(libs, run, js, new):
    i = new("网络配置", "核心交换机", "--library", "甲库", "--set", "凭据=vault:甲公司/核心交换机")
    assert js("show", i)["凭据"] == "vault:甲公司/核心交换机"
    assert S not in run("edit", i, "--set", f"凭据={S}", "--yes", code=2)
    clean(libs)


def test_errors_from_parsers_do_not_carry_text(libs, run, js):
    (libs / "来源/甲库/坏.xlsx").write_bytes(b"PK\x03\x04" + S.encode())
    (libs / "来源/甲库/坏.pdf").write_bytes(b"%PDF-1.4 " + S.encode())
    assert S not in run("refresh") + run("check", code=1)
    assert holds(libs / "state", S) == []


def test_files_are_private(libs, run):
    run("refresh")
    state = libs / "state"
    assert state.stat().st_mode & 0o077 == 0
    assert all(p.stat().st_mode & 0o077 == 0 for p in state.rglob("*") if p.is_file())
    with store.connect(next(iter(__import__("kb.config").config.load().libraries))) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "delete" and db.execute("PRAGMA secure_delete").fetchone()[0] == 1


# ── 模型和导出 ──────────────────────────────────

@pytest.fixture
def terminal(monkeypatch):
    """假装在终端里，按顺序回答提问。"""
    def go(*answers):
        left = list(answers)
        monkeypatch.setattr(cli, "tty", lambda: True)
        monkeypatch.setattr("builtins.input", lambda q="": left.pop(0))
        return left
    return go


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """模型替身：记下收到的文字，回答写好的 JSON。"""
    got, answer = tmp_path / "收到.txt", tmp_path / "回答.json"
    script = tmp_path / "fake.py"
    script.write_text(f"import sys,pathlib\npathlib.Path({str(got)!r}).write_text(sys.stdin.read())\nprint(pathlib.Path({str(answer)!r}).read_text())\n")
    monkeypatch.setenv("KB_MODEL_CMD", f"{sys.executable} {script}")
    return got, answer


def note(new, libs, tmp_path):
    f = tmp_path / "正文.txt"
    f.write_text("滨江大楼烟感离线。\n联系人：张工\n网关 192.168.8.1，电话 13800138000，更换模块花了 350 元。\n")
    return new("自由笔记", "滨江大楼离线", "--library", "甲库", "--set", "项目=广州_滨江大楼", "--body", str(f))


def test_model_is_never_called_without_a_terminal(libs, run, js, new, fake, tmp_path):
    i = note(new, libs, tmp_path)
    run("ai", i, "--model", "claude", "--yes", code=3)
    got = js("ai", i, "--model", "claude", "--yes", code=3)
    assert got["发送"] is False and not fake[0].exists()


def test_model_gets_only_the_confirmed_redacted_text(libs, run, js, new, fake, terminal, tmp_path):
    i = note(new, libs, tmp_path)
    terminal("y")
    run("ai", i, "--model", "claude", "--yes", code=3)  # --yes 不等于同意发送
    assert not fake[0].exists()
    fake[1].write_text(json.dumps({"类型": "故障案例", "标签": ["离线"], "摘要": "[项目1]的网关 [IP1] 模块损坏", "正文": "# 整理\n\n网关 [IP1] 更换模块"}, ensure_ascii=False))
    terminal("发送", "y")
    out = run("ai", i, "--model", "claude", "--do", "分类", "--do", "摘要", "--do", "整理")
    sent = fake[0].read_text()
    for raw in ("滨江大楼", "192.168.8.1", "13800138000", "张工", "350", "甲公司", str(libs)):
        assert raw not in sent
    assert "少了这些数字" in out
    got = js("show", i)
    assert got["类型"] == "故障案例" and "192.168.8.1" in got["摘要"]
    assert "电话 13800138000" in next((libs / "库/甲库/.kb/版本" / i).glob("0001.md")).read_text()
    run("version", i, "use", "1", "--yes")
    assert "电话 13800138000" in run("show", i)


def test_model_refuses_confidential_and_bad_answers(libs, run, new, fake, terminal, tmp_path):
    i = new("自由笔记", "机要", "--library", "甲库", "--set", "级别=机密", "--set", "摘要=x")
    assert "机密内容不交给模型" in run("ai", i, "--model", "claude", "--level", "机密", code=2)
    j = note(new, libs, tmp_path)
    for answer in ("不是 JSON", "[]", json.dumps({"摘要": f"密码：{S}"})):
        fake[1].write_text(answer)
        terminal("发送", "y")
        assert S not in run("ai", j, "--model", "claude", code=2)


def test_export_is_redacted_and_previewed(libs, run, js, new, tmp_path):
    i = note(new, libs, tmp_path)
    got = js("export", i, "-o", tmp_path / "导出", code=3)
    assert not (tmp_path / "导出").exists() and got["文件"][0]["隐去"]["IP"] == 1
    run("export", i, "-o", tmp_path / "导出", "--yes")
    files = list((tmp_path / "导出").iterdir())
    text = files[0].name + files[0].read_text()
    for raw in ("滨江大楼", "192.168.8.1", "13800138000", "张工", "350", i, str(libs)):
        assert raw not in text
    assert "没有覆盖" in run("export", i, "-o", tmp_path / "导出", "--yes", code=2)
    run("export", i, "-o", libs / "库/甲库/x", "--yes", code=2)


def test_local_rules_keep_every_word(libs, run, new, tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("现象：烟感离线\n\n原因是网关断电\n\n更换电源后恢复\n\n甲乙丙丁戊\n")
    i = new("故障案例", "整理我", "--library", "甲库", "--body", str(f))
    run("ai", i, "--do", "整理", "--yes")
    at = next((libs / "库/甲库").rglob("整理我.md")).read_text()
    assert all(x in at for x in ("烟感离线", "网关断电", "更换电源后恢复", "甲乙丙丁戊")) and at.index("## 原因") < at.index("网关断电") < at.index("## 处理")
    assert ai.lost("型号 A1 35", "型号 A1") == ["35"]


def test_stdin_note(libs, js, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("从输入读取的一句\n"))
    js("add", "--library", "甲库", "--yes")
    assert js("find", "从输入读取")["共"] == 1
