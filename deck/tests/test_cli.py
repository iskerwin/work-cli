"""The commands of deck that need no PPT workspace: copying a deck, undo and build checks."""
import json
import zipfile

import pytest

from deck import cli
from deck.guide import RUNS


def pptx(path, *, valid=True):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/presentation.xml" if valid else "word/document.xml", "<p/>")
        z.writestr("ppt/notesSlides/notesSlide1.xml", "讲稿")
    return path


def test_new_from_previews_copies_once_and_keeps_notes(tmp_path, capsys):
    src, out = pptx(tmp_path / "模板.pptx"), tmp_path / "成品/汇报.pptx"
    assert cli.main(["new", "--from", str(src), "-o", str(out), "-n"]) == 0
    assert not out.exists() and "仅预览" in capsys.readouterr().out
    assert cli.main(["new", "--from", str(src), "-o", str(out), "-y"]) == 0
    assert out.read_bytes() == src.read_bytes()
    assert cli.main(["new", "--from", str(src), "-o", str(out), "-y"]) == 2
    assert "已存在" in capsys.readouterr().err and out.read_bytes() == src.read_bytes()


def test_new_from_into_a_folder_and_json(tmp_path, capsys):
    src = pptx(tmp_path / "模板.pptx")
    capsys.readouterr()
    assert cli.main(["new", "--from", str(src), "-o", str(tmp_path), "-y", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["已执行"] and got["目标"] == str(tmp_path / "模板_副本.pptx")
    assert (tmp_path / "模板_副本.pptx").is_file()


@pytest.mark.parametrize("args", [["--from", "{bad}"], ["--from", "{src}", "-o", "{doc}"], ["-o", "x.pptx"], ["-y"]])
def test_new_refuses_what_it_cannot_copy(tmp_path, args):
    names = {"bad": pptx(tmp_path / "坏.pptx", valid=False), "src": pptx(tmp_path / "模板.pptx"), "doc": tmp_path / "x.docx"}
    assert cli.main(["new", *(a.format(**names) for a in args)]) == 2
    assert not (tmp_path / "x.docx").exists() and not (tmp_path / "坏_副本.pptx").exists()


def test_undo_unknown_and_build_unknown(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(RUNS, "path", tmp_path / "runs.tsv")
    monkeypatch.setattr(cli, "COURSES", tmp_path / "decks-repo")
    assert cli.main(["undo", "nope", "-y"]) == 1
    assert cli.main(["build", "没有的课", "-y"]) == 2
    assert "没有课程" in capsys.readouterr().err


def test_interrupt_exits_130(monkeypatch, capsys):
    from deck import commands

    def stop(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "main", stop)
    monkeypatch.setattr("sys.argv", ["deck", "history"])
    assert commands.main() == 130 and "已取消" in capsys.readouterr().err
