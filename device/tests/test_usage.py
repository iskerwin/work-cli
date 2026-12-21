"""任务帮助由正式解析器验证，禁止执行示例。"""
import json
import shlex
import sys

from device import cli, usage


def test_task_help(monkeypatch, capsys):
    parser = cli.parser()
    for topic, (_, steps, _) in usage.FLOWS.items():
        monkeypatch.setattr(sys, "argv", ["device", "help", topic, "--json"])
        assert (cli.main()) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["步骤"] == [list(pair) for pair in steps]
        for _, line in steps:
            args = parser.parse_args(shlex.split(line))
            if getattr(args, "dry_run", False):
                parser.parse_args(shlex.split(line.replace(" -n", " -y")))
    monkeypatch.setattr(sys, "argv", ["device", "capabilities", "--json"])
    assert (cli.main()) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows["流程"] and all(row["path"].startswith("device") for row in rows["commands"])
    assert all(row["effect"] == "read" for row in rows["commands"] if row["path"].split()[-1] in usage.COMMANDS)


def test_project_completion_and_list_by_keyword(work, project, capsys):
    from conftest import run
    code, choices = run("_complete", "projects", work, capsys=capsys)
    assert not code and str(project) in choices and "深圳_别的" in choices.splitlines()
    assert run("add", "别的", "--set", "设备类型=烟感", "--set", "设备序列号=SN001", "-y") == 0
    code, rows = run("list", "别的", capsys=capsys)
    assert not code and "SN001" in rows
    code, ids = run("_complete", "devices", "深圳_别的", capsys=capsys)
    assert not code and "SB-" in ids and "SN001" in ids
