"""在真正的 zsh 里按一次 Tab。用例从解析器里取：每个固定词都要同时在 Tab 和 -h 里有说明。"""
import argparse
import os
import pty
import re
import select
import shutil
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

from kb import cli, describe, notes

FOLDER = Path(__file__).parents[1] / "completions"


def commands():
    return describe._subs(cli.parser()).choices


def cases():
    """(输入的一行, {词: 说明})。"""
    out = [("kb ", cli.COMMANDS), ("kb --level ", notes.LEVEL), ("kb --level 机密 ", cli.COMMANDS), ("kb --level 机密 find --level ", notes.LEVEL), ("kb config set ", cli.SETTING), ("kb edit x --set ", notes.FIELD), ("kb add x --set ", notes.FIELD)]
    out += [(f"kb edit x --set {k}=", v) for k, v in notes.VALUES.items()]
    for name, p in commands().items():
        before = ""
        for x in p._actions:
            if not x.option_strings:
                if hasattr(x, "words"):
                    out.append((f"kb {name} {before}", x.words))
                    before += next(iter(x.words)) + " "
                else:
                    before += "x "
            elif hasattr(x, "words"):
                out.append((f"kb {name} {x.option_strings[-1]} ", x.words))
    return out


def test_every_option_and_word_is_explained(run):
    for name, p in commands().items():
        text = run_help(p)
        for x in p._actions:
            assert x.help and not x.help.endswith("。"), (name, x.dest)
            for k, v in getattr(x, "words", {}).items():
                assert v and re.search(rf"^  {re.escape(k)}\s+{re.escape(v)}$", text, re.M), (name, k)
            if x.choices and not isinstance(x, argparse._SubParsersAction):
                assert hasattr(x, "words"), (name, x.dest)
            assert {"-n": "仅预览改动，不执行", "-y": "跳过确认，直接执行", "-h": "显示用法"}.get((x.option_strings or [""])[0], x.help) == x.help


def run_help(p):
    return p.format_help()


def test_file_is_up_to_date(run):
    assert (FOLDER / "_kb").read_text() == run("--print-completion") == run("--print-completion", "zsh")


def tab(line: str, home: Path) -> str:
    """全新的 zsh 里输入 line 再按一次 Tab，返回屏幕上的文字。"""
    home.mkdir()
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(home)
        os.execvpe("zsh", ["zsh", "-f"], {"PATH": os.environ["PATH"], "HOME": str(home), "TERM": "xterm", "LANG": "en_US.UTF-8", "COLUMNS": "200"})

    def read(until: str, limit: float) -> str:
        out, end, quiet = b"", time.time() + limit, 0.0
        while time.time() < end:
            if select.select([fd], [], [], 0.1)[0]:
                out, quiet = out + os.read(fd, 65536), 0.0
            else:
                quiet += 0.1
                if quiet > 1 and until.encode() in out:
                    break
        return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", out.decode(errors="replace"))

    try:
        os.write(fd, f"stty cols 200 rows 80; fpath=({FOLDER} $fpath); autoload -Uz compinit; compinit -u -d {home}/dump; "
                     "setopt no_list_beep auto_list no_list_ambiguous; LISTMAX=999; PS1='%% '; "
                     # 和日常的 shell 一样有几轮匹配规则：有候选却返回失败时，zsh 会逐轮重跑并打乱顺序
                     "zstyle ':completion:*' matcher-list '' 'm:{a-zA-Z}={A-Za-z}' 'r:|=*' 'l:|=* r:|=*'; print RE''ADY\n".encode())
        assert "READY" in read("READY", 30)
        os.write(fd, line.encode() + b"\t")
        return read("", 10)
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        os.close(fd)


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
def test_one_tab_lists_every_word_with_its_description(tmp_path):
    todo = [*cases(), ("kb edit x -", {"-n": "仅预览改动，不执行", "-y": "跳过确认，直接执行", "-h": "显示用法"})]
    assert len(todo) > 30
    with ProcessPoolExecutor(6) as pool:
        seen = list(pool.map(tab, [c[0] for c in todo], [tmp_path / str(n) for n in range(len(todo))]))
    # 只有一个词时 zsh 直接补上，不列说明
    missing = [(line, k) for (line, words), text in zip(todo, seen) for k, v in words.items() if not (line + k in text if len(words) == 1 else re.search(rf"{re.escape(k)}.* -- {re.escape(v[:30])}", text))]
    assert missing == []


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
def test_tab_lists_commands_under_their_group(tmp_path):
    """组名和顺序同 -h，各组的说明对齐在同一列。"""
    seen = tab("kb ", tmp_path / "g")
    lines = [x.rstrip() for x in seen.splitlines()]
    rows = [m.group(1) for x in lines if (m := re.match(r"([a-z]+) +-- ", x)) or (m := re.fullmatch(f"({'|'.join(t for t, _ in cli.GROUPS)})", x))]
    assert rows == [x for title, names in cli.GROUPS for x in (title, *names)], seen
    assert len({x.index(" -- ") for x in lines if re.match(r"[a-z]+ +-- ", x)}) == 1, seen
