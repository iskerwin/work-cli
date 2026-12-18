"""在真正的 zsh 里按 Tab：从命令定义里取出每个命令、选项和固定取值，逐个核对词和说明。"""
import argparse
import os
import pty
import re
import select
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from stock import cli, describe

FOLDER = Path(__file__).parents[1] / "completions"
pytestmark = pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")


def cases():
    """（输入，应该出现的词和说明）。"""
    for path, _, p in describe.walk(cli.build()):
        if s := describe.subs(p):
            yield f"{path} ", {c.dest: c.help for c in s._choices_actions}
        real = [x for x in p._actions if not isinstance(x, argparse._SubParsersAction)]
        yield f"{path} --", {x.option_strings[-1]: x.help % {} for x in real if x.option_strings}
        yield f"{path} -", {o: x.help % {} for x in real for o in x.option_strings if len(o) == 2}
        before = [x for x in real if not x.option_strings]
        for x in real:
            lead = f"{path} {x.option_strings[-1]} " if x.option_strings else f"{path} " + "x " * before.index(x)
            if t := getattr(x, "words", None) or getattr(x, "words_lead", None):
                yield lead, t
            if t := getattr(x, "words_tail", None):
                yield f"{lead}运费=1:", t
            if t := getattr(x, "fields", None):
                yield lead, t
                yield f"{lead}{next(iter(t))}=1,", t
                for k in t:
                    if deep := cli.field_words(x, k):
                        yield f"{lead}{k}=", deep


def session(jobs, home: Path) -> list[str]:
    """一个全新的 zsh 依次试几条输入，返回对不上的。"""
    home.mkdir()
    main, side = pty.openpty()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "TERM": "xterm", "LANG": "en_US.UTF-8"}
    p = subprocess.Popen(["zsh", "-f"], stdin=side, stdout=side, stderr=side, env=env, cwd=home, start_new_session=True)
    os.close(side)

    def read(until: str, limit: float) -> str:
        out, end = b"", time.time() + limit
        while time.time() < end and not re.search(until.encode(), out):
            if select.select([main], [], [], 0.1)[0]:
                out += os.read(main, 65536)
        return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", out.decode(errors="replace"))

    bad = []
    try:
        os.write(main, (f"stty cols 240 rows 100; fpath=({FOLDER} $fpath); autoload -Uz compinit; compinit -u -d {home}/dump; setopt no_list_beep auto_list no_list_ambiguous no_always_last_prompt; "
                        "LISTMAX=9999; PS1='RDY> '; done-mark() { zle -I; BUFFER=; print DO''NE }; zle -N done-mark; bindkey '^X^D' done-mark; print RE''ADY\n").encode())
        assert "READY" in read(r"READY\s[\s\S]*RDY>", 20)
        for text, want in jobs:
            os.write(main, text.encode() + b"\t\x18\x04")
            seen = read(r"DONE\s[\s\S]*RDY>", 15)
            flat = re.sub(r"\s+", " ", seen)
            for k, v in want.items():
                if len(want) == 1 and re.search(rf"{re.escape(k)}\s", flat):
                    continue  # 只有一个可选时 zsh 直接补上
                if not re.search(rf"(?<![\w-]){re.escape(k)}\S* .*?-- {re.escape(v)}", flat):
                    bad.append(f"「{text}」没有 {k}：{v}\n{seen[-1500:]}")
                    break
    finally:
        p.kill()
        p.wait()
        os.close(main)
    return bad


def test_file_is_up_to_date(sh):
    assert (FOLDER / "_stock").read_text() == sh("--print-completion")


def test_tab_lists_every_word_with_its_description(tmp_path):
    every = [(t, w) for t, w in cases() if w]
    assert len(every) > 200
    n = 6
    with ThreadPoolExecutor(n) as pool:
        bad = [x for got in pool.map(lambda i: session(every[i::n], tmp_path / f"z{i}"), range(n)) for x in got]
    assert not bad, f"{len(bad)} / {len(every)} 处不对\n" + "\n".join(bad[:3])
