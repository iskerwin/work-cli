"""在真正的 zsh 里按一次 Tab，核对给出的词和说明。"""
import os
import pty
import re
import select
import shutil
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

from vault import cli, describe

FOLDER = Path(__file__).parents[1] / "completions"


def commands():
    return describe.subs(cli.parser()).choices


def options(p):
    return {o: x.help for x in p._actions for o in x.option_strings}


def test_file_is_up_to_date(run):
    assert (FOLDER / "_vault").read_text() == run("--print-completion") == run("--print-completion", "zsh")


def test_help_style(run):
    for name, p in commands().items():
        text = re.sub(r"\s+", "", p.format_help())
        for x in p._actions:
            assert x.help and not x.help.endswith("。") and re.sub(r"\s+", "", x.help) in text, (name, x.dest)
            assert {"-n": "仅预览改动，不执行", "-y": "跳过确认，直接执行", "-h": "显示用法"}.get((x.option_strings or [""])[0], x.help) == x.help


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
        os.close(fd)
        os.kill(pid, 9)
        os.waitpid(pid, 0)


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
def test_one_tab_explains_every_word(tmp_path):
    todo = [("vault ", cli.COMMANDS), ("vault --json ", cli.COMMANDS), ("vault -", options(cli.parser()))]
    todo += [(f"vault {name} -", options(p)) for name, p in commands().items()]
    # 在进程池启动管理线程前创建主进程的伪终端。
    places = tab("vault get ", tmp_path / "p")
    with ProcessPoolExecutor(6) as pool:
        seen = list(pool.map(tab, [c[0] for c in todo], [tmp_path / str(n) for n in range(len(todo))]))
    missing = [(line, k) for (line, words), text in zip(todo, seen) for k, v in words.items() if not re.search(rf"{re.escape(k)}\b.* -- {re.escape(v[:20])}", text)]
    assert missing == []
    assert "--" not in places.partition("vault get")[2]  # 映像里的位置不列候选


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
def test_tab_lists_commands_under_their_group(tmp_path):
    """组名和顺序同 -h，各组的说明对齐在同一列。"""
    seen = tab("vault ", tmp_path / "g")
    lines = [x.rstrip() for x in seen.splitlines()]
    rows = [m.group(1) for x in lines if (m := re.match(r"([a-z]+) +-- ", x)) or (m := re.fullmatch(f"({'|'.join(t for t, _ in cli.GROUPS)})", x))]
    assert rows == [x for title, names in cli.GROUPS for x in (title, *names)], seen
    assert len({x.index(" -- ") for x in lines if re.match(r"[a-z]+ +-- ", x)}) == 1, seen
