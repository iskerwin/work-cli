"""任务帮助由正式解析器验证，禁止执行示例。"""
import json
import shlex
import sys

from stock import cli, usage


def test_task_help(monkeypatch, capsys):
    parser = cli.build()
    for topic, (_, steps, _) in usage.FLOWS.items():
        monkeypatch.setattr(sys, "argv", ["stock", "help", topic, "--json"])
        assert (cli.main()) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["步骤"] == [list(pair) for pair in steps]
        for _, line in steps:
            args = parser.parse_args(shlex.split(line))
            if getattr(args, "dry_run", False):
                parser.parse_args(shlex.split(line.replace(" -n", " -y")))
    monkeypatch.setattr(sys, "argv", ["stock", "capabilities", "--json"])
    assert (cli.main()) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows["流程"] and all(row["path"].startswith("stock") for row in rows["commands"])
    assert all(row["effect"] == "read" for row in rows["commands"] if row["path"].split()[-1] in usage.COMMANDS)


def test_tab_does_not_create_database(sh):
    from stock import db
    assert not db.db_path().exists()
    assert not sh("_complete", "编号").strip()
    assert not db.db_path().exists()
    sh("item", "add", "网线", "--set", "单位=米", "-y")
    assert "网线" in sh("_complete", "物品")
