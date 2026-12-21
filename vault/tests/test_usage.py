"""任务帮助由正式解析器验证，禁止执行示例。"""
import json
import shlex
import sys

from vault import cli, usage


def test_task_help(monkeypatch, capfd):
    parser = cli.parser()
    for topic, (_, steps, _) in usage.FLOWS.items():
        monkeypatch.setattr(sys, "argv", ["vault", "help", topic, "--json"])
        assert (cli.main()) == 0
        result = json.loads(capfd.readouterr().out)
        assert result["步骤"] == [list(pair) for pair in steps]
        for _, line in steps:
            args = parser.parse_args(shlex.split(line))
            if getattr(args, "dry_run", False):
                parser.parse_args(shlex.split(line.replace(" -n", " -y")))
    monkeypatch.setattr(sys, "argv", ["vault", "capabilities", "--json"])
    assert (cli.main()) == 0
    rows = json.loads(capfd.readouterr().out)
    assert rows["流程"] and all(row["path"].startswith("vault") for row in rows["commands"])
    assert all(row["effect"] == "read" for row in rows["commands"] if row["path"].split()[-1] in usage.COMMANDS)
