import json
import subprocess
import sys

from deck import commands


def test_catalog_and_completion(capsys, monkeypatch):
    def emit(arg):
        monkeypatch.setattr(sys, "argv", ["deck", arg])
        commands.main()
        return capsys.readouterr().out

    assert "--describe" in commands.parser().format_help()
    paths = {c["path"] for c in json.loads(emit("--describe-commands"))["commands"]}
    tasks = [json.loads(line) for line in emit("--describe").splitlines()]
    assert {t["run"].split(" <")[0] for t in tasks} == paths - {"deck"}
    script = emit("--print-completion")
    assert "none" in script and "跳过起草" in script
    subprocess.run(["zsh", "-n"], input=script, text=True, check=True)


def test_completion_uses_a_shell_safe_picker():
    from deck.core import completion
    script = completion.zsh(commands.parser())
    assert "deck.cli.archive_ids" in script and "<lambda>" not in script
