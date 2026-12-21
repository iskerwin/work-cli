"""任务帮助由正式解析器验证，禁止执行示例。"""
import json
import shlex
import sys

from project import cli, usage


def test_task_help(monkeypatch, capsys):
    parser = cli.parser()
    for topic, (_, steps, _) in usage.FLOWS.items():
        monkeypatch.setattr(sys, "argv", ["project", "help", topic, "--json"])
        assert (cli.main()) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["步骤"] == [list(pair) for pair in steps]
        for _, line in steps:
            args = parser.parse_args(shlex.split(line))
            if getattr(args, "dry_run", False):
                parser.parse_args(shlex.split(line.replace(" -n", " -y")))
    monkeypatch.setattr(sys, "argv", ["project", "capabilities", "--json"])
    assert (cli.main()) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows["流程"] and all(row["path"].startswith("project") for row in rows["commands"])
    assert all(row["effect"] == "read" for row in rows["commands"] if row["path"].split()[-1] in usage.COMMANDS)
