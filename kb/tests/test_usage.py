"""任务帮助由正式解析器验证，禁止执行示例。"""
import json
import shlex
import sys

from kb import cli, usage


def test_task_help(monkeypatch, capsys):
    parser = cli.parser()
    for topic, (_, steps, _) in usage.FLOWS.items():
        monkeypatch.setattr(sys, "argv", ["kb", "help", topic, "--json"])
        assert (cli.main()) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["步骤"] == [list(pair) for pair in steps]
        for _, line in steps:
            args = parser.parse_args(shlex.split(line))
            if getattr(args, "dry_run", False):
                parser.parse_args(shlex.split(line.replace(" -n", " -y")))
    monkeypatch.setattr(sys, "argv", ["kb", "capabilities", "--json"])
    assert (cli.main()) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows["流程"] and all(row["path"].startswith("kb") for row in rows["commands"])
    assert all(row["effect"] == "read" for row in rows["commands"] if row["path"].split()[-1] in usage.COMMANDS)


def test_tab_uses_scoped_existing_index(libs, new, run):
    a = new("产品", "甲网关", "--library", "甲库")
    b = new("产品", "乙网关", "--company", "乙公司", "--library", "乙库")
    run("find", "网关")
    run("find", "网关", "--company", "乙公司")
    first = run("_complete", "item")
    assert a in first and b not in first
    second = run("_complete", "item", "--company", "乙公司")
    assert b in second and a not in second
    note = next((libs / "库/甲库").rglob("甲网关.md"))
    note.write_text(note.read_text() + "已变更")
    assert a not in run("_complete", "item")
