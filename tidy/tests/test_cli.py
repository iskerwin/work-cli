"""真实进程里的命令行：查找、只读边界、旧写法、project 的调用方式、界面和补全。"""
import fcntl
import json
import os
import pty
import re
import select
import shlex
import shutil
import struct
import subprocess
import sys
import termios
import time
import unicodedata
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest
from conftest import tree

from tidy import cli, describe, tui

ROOT = Path(__file__).parents[1]
BIN = Path(sys.executable).with_name("tidy")


@pytest.fixture
def run(home):
    def go(*args, code=0, env=None):
        r = subprocess.run([BIN, *map(str, args)], capture_output=True, text=True, stdin=subprocess.DEVNULL, env=os.environ | (env or {}), check=False)
        assert r.returncode == code, r.stdout + r.stderr
        return r
    return go


def at(p, when):
    os.utime(p, (when, when))
    return p


@pytest.fixture
def docs(home, put):
    w = home / "Work/甲｜A"
    put(w / "汇报.key/Data/1.png"), put(w / ".hidden/报价单.txt")
    return [at(put(w / "Café 验收单.docx"), 3000), at(w / "汇报.key", 2000), at(put(w / "报价单.xlsx"), 1000)]


def test_find_is_compatible(run, docs):
    assert run("find").stdout.splitlines() == [str(p) for p in docs]
    r = run("find", unicodedata.normalize("NFD", "café"), "验收")
    assert r.stdout == f"{docs[0]}\n" and r.stderr == ""
    assert run("find", "没有", code=1).stdout == ""
    run("find", "单", "--index", 1, code=2)


def test_find_opens_only_the_pick(run, docs, base):
    r = run("find", "单", "--reveal", code=2)
    assert r.stdout.splitlines() == [f"1  {docs[0]}", f"2  {docs[2]}"] and not (base / "calls").exists()
    run("find", "单", "--reveal", "--index", 2, code=1)  # 替身 open 的退出码是 1
    assert (base / "calls").read_text() == f"open -R {docs[2]}\n"
    run("find", "单", "--open", "--index", 9, code=2)


def test_find_filters_and_scopes(run, docs, home, put, base):
    put(home / "Downloads/报价单.pdf"), put(base / "外/报价单.csv")
    find = lambda *a, code=0: [p.rsplit("/", 1)[-1] for p in json.loads(run("find", *a, "--json", code=code).stdout)["结果"]]  # noqa: E731
    assert find("--type", "表格") == ["报价单.xlsx"] and find("--type", ".docx", "--type", "演示") == ["Café 验收单.docx", "汇报.key"]
    assert set(find("报价", "--scope", "all")) == {"报价单.xlsx", "报价单.pdf"} and find("--scope", base / "外") == ["报价单.csv"]
    assert find("单", "--since", "7d", code=1) == [] and find("报价", "--scope", "downloads", "--since", "7d") == ["报价单.pdf"]
    assert find("单", "--until", "1970-01-01") == ["Café 验收单.docx", "报价单.xlsx"]
    run("find", "--since", "昨天", code=2), run("find", "--type", "奇怪/的", code=2), run("find", "--scope", "没有", code=2)


@pytest.mark.parametrize("args", [[], ["--json"], ["find", "单"], ["dupes"], ["history"], ["undo"], ["ask"], ["keep"], ["rules"], ["--describe"], ["--describe-commands"], ["--print-completion", "zsh"]])
def test_reading_writes_nothing(run, docs, home, args):
    before = tree(home)
    run(*args)
    assert tree(home) == before and not (home / ".local").exists() and not (home / ".config").exists()


def test_old_spellings(run, home):
    assert run("format", "-n").stdout == run("rename", "-n").stdout
    for old, new in describe.GONE.items():
        assert new in run(*old.split(), code=2).stderr


def test_project_can_call_it(run, docs, base, home):
    """project 的约定：先看 --help，用 TIDY_WORK 指定 Work，用 XDG_STATE_HOME 隔开记录。"""
    env = {"TIDY_WORK": str(home / "Work"), "XDG_STATE_HOME": str(base / "state"), "TIDY_OUTPUT": str(base / "o")}
    for c in ("find", "sort", "rename"):
        assert c in run(c, "--help", env=env).stdout
    assert str(docs[0]) in run("find", "验收", env=env).stdout
    run("sort", "-n", env=env)
    assert (base / "state/tidy-cli/tidy.db").exists() and not (home / ".local").exists()


def test_bad_arguments_and_config(run, home, put):
    for a in (["nope"], ["sort", "--only", "x"], ["archive", "a"], ["find", "--open", "--reveal"], ["rename", "--root", "work"], ["rename", "--scope", "downloads"]):
        r = run(*a, code=2)
        assert r.stderr.startswith("✗") and "Traceback" not in r.stderr
    put(home / ".config/tidy-cli/config.toml", "[nope]\n")
    assert "不认识的设置" in run("sort", "-n", code=2).stderr


def test_too_wide_scopes_refused(run, home, base):
    for p in (home, base, "/", "/usr/share", home / ".config"):
        Path(p).mkdir(exist_ok=True)
        run("sort", "--scope", p, "-n", code=2)


def test_rename_respects_scope_inside_skip(run, home, put):
    put(home / "Documents/Adobe/a b.pdf")
    run("rename", "--root", f"custom={home / 'Documents/Adobe'}", "-y", code=0)
    assert (home / "Documents/Adobe/a b.pdf").exists()


def test_weird_names_do_not_reach_the_terminal(run, home, put):
    put(home / "Downloads/坏\x1b[2J\n名字.docx")
    assert "\x1b" not in run("sort", "-n").stdout


def test_kb_hint_only_when_published(run, home, put, base):
    put(home / "Work/甲｜A/00_甲项目库/索引.md"), put(home / "Work/甲｜A/资料/a b.pdf")
    assert "手动核对" in run("rename", "-y").stderr
    (base / "bin/kb").write_text('#!/bin/sh\necho \'{"version":1,"commands":[{"path":"kb refresh"}]}\'\n')
    put(home / "Work/甲｜A/资料/c d.pdf")
    assert "运行 kb refresh" in run("rename", "-y").stderr


def test_nothing_is_ever_deleted():
    """代码里没有删除和覆盖文件的调用；rmdir 只有收回自己建的空目录一处，os.replace 只换自己的记录。"""
    text = {p.name: p.read_text() for p in (ROOT / "tidy").glob("*.py")}
    for name, t in text.items():
        assert not re.search(r"\bunlink\(|os\.remove|rmtree|send2trash|\.Trash/|shutil\.(move|copy)|\.write_(text|bytes)\(", t) or name == "ai.py", name
        assert "os.rmdir" not in t or name == "paths.py"
        assert "os.replace" not in t or name == "journal.py"
        assert "import desk" not in t and "from desk" not in t


# ── 说明和补全 ────────────────────────────────────

def commands():
    return describe.subs(cli.parser())


def test_describe(run):
    tasks = [json.loads(x) for x in run("--describe").stdout.splitlines()]
    tree_ = json.loads(run("--describe-commands").stdout)
    paths = [c["path"] for c in tree_["commands"]]
    assert paths[0] == "tidy" and len(paths) == len(cli.COMMANDS) + 1 and not set(tree_["moved"]) & set(paths)
    for c in tree_["commands"]:
        assert re.split(r" [<\[]", c["usage"])[0] == c["path"] and c["desc"] and all(o["desc"] for o in c["options"])
    for t in tasks:
        n = int(t["source"].rsplit(":", 1)[1])
        if t["how"] == "auto":
            assert t["job"] in describe.JOBS
            continue
        assert t["run"] in (ROOT / "tidy/describe.py").read_text().splitlines()[n - 1] and t["how"] == "run"
        x = c["examples"]
        assert x and c["effect"] and all((e == c["path"] or e.startswith(c["path"] + " ")) and "<" not in e and e in c["help"] for e in x)
        for e in x:
            a = cli.parser().parse_args(shlex.split(e)[1:])
            assert c["path"] in ("tidy", f"tidy {a.command}")
    marks = {c["path"]: (c["effect"], c["undo"]) for c in tree_["commands"]}
    assert marks["tidy sort"] == ("move", True) and marks["tidy keep"] == marks["tidy rules"] == ("rewrite", False)
    assert {k for k, v in marks.items() if v[0] == "read"} == {"tidy", "tidy find", "tidy history", "tidy models", "tidy check", "tidy health", "tidy help", "tidy doctor", "tidy capabilities"}
    out = run("--help").stdout
    assert "--describe" in out and all(v in out for v in cli.COMMANDS.values())
    for title, names in cli.GROUPS:
        assert [x.split()[0] for x in out.partition(f"\n{title}\n")[2].partition("\n\n")[0].splitlines()] == names


def test_home_says_the_next_step(run, home, put):
    r = run()
    assert "还没有分析过" in r.stdout and "下一步" in r.stdout and "tidy sort -n" in r.stdout and len(r.stdout.splitlines()) < 6 and "tidy archive" not in r.stdout
    step = lambda: json.loads(run("--json").stdout)["下一步"]["命令"]  # noqa: E731
    put(home / "Downloads/截屏2026-01-05 1.png", "图")
    run("sort", "-n")
    assert step() == "tidy sort"
    put(home / "Downloads/随便.docx", "字")
    run("sort", "--new", "-n")
    assert step() == "tidy ask"
    run("sort", "-y")
    n = json.loads(run("ask", "--json").stdout)[0]["编号"]
    run("ask", n, "keep", "-y")
    assert step() == "tidy sort --new -n"


def test_next_step_puts_interrupted_work_first():
    s = {"范围": [1], "不在": {}, "中断的操作": ["20261219-101500"], "待定问题": 2, "归位建议": 1, "清理建议": 1, "上次分析": "x"}
    assert cli.next_step(s)[0] == "tidy undo 20261219-101500"
    assert "TIDY_WORK" in cli.next_step(s | {"中断的操作": [], "范围": []})[0]
    assert cli.next_step(s | {"中断的操作": [], "待定问题": 0, "归位建议": 0})[0] == "tidy sort --quarantine"


def test_help_style():
    for name in cli.COMMANDS:
        p = commands().choices[name]
        text = re.sub(r"\s+", "", p.format_help())
        for x in p._actions:
            assert x.help and not x.help.endswith("。") and re.sub(r"\s+", "", x.help) in text, (name, x.dest)
            assert {"-n": "仅预览改动，不执行", "-y": "跳过确认，直接执行", "-h": "显示用法"}.get((x.option_strings or [""])[0], x.help) == x.help
            assert not re.search(r"[㐀-鿿][A-Za-z0-9]|[A-Za-z0-9][㐀-鿿]", x.help), x.help
            for k, v in getattr(x, "words", {}).items():
                assert re.search(rf"{re.escape(k)}\s+{re.escape(v)}", p.format_help())
            assert not x.choices or hasattr(x, "words"), (name, x.dest)


def test_completion_is_up_to_date(run):
    assert (ROOT / "completions/_tidy").read_text() == run("--print-completion").stdout == run("--print-completion", "zsh").stdout


def tab(line: str, home: Path) -> str:
    """全新的 zsh 里输入 line 再按一次 Tab，返回屏幕上的文字。"""
    home.mkdir(parents=True)
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(home)
        os.execvpe("zsh", ["zsh", "-f"], {"PATH": "/usr/bin:/bin", "HOME": str(home), "TERM": "xterm", "LANG": "en_US.UTF-8", "COLUMNS": "200"})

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
        os.write(fd, f"stty cols 200 rows 80; fpath=({ROOT}/completions $fpath); autoload -Uz compinit; compinit -u -d {home}/dump; "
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
def test_one_tab_explains_every_word(base):
    sub = commands()
    opts = lambda p: {o: x.help for x in p._actions for o in x.option_strings}  # noqa: E731
    words = {(n, x.metavar): x.words for n in cli.COMMANDS for x in sub.choices[n]._actions if hasattr(x, "words")}
    todo = [("tidy ", cli.COMMANDS), ("tidy -", opts(cli.parser())), *((f"tidy {n} -", opts(sub.choices[n])) for n in cli.COMMANDS)]
    todo += [("tidy sort --scope ", words["sort", "范围"]), ("tidy sort --model ", words["sort", "模型"]), ("tidy rename --root ", words["rename", "区域=路径"]),
             ("tidy ask 1 ", words["ask", "选择"]), ("tidy find --type ", words["find", "类型"]), ("tidy keep --mode ", words["keep", "方式"])]
    assert {m for _, m in words} == {"范围", "模型", "区域=路径", "选择", "类型", "方式"}  # 新加的固定词也要在这里测
    tab("tidy ", base / "warm")
    with ProcessPoolExecutor(6) as pool:
        seen = list(pool.map(tab, [c[0] for c in todo], [base / f"z{n}" for n in range(len(todo))]))
    missing = [(line, k) for (line, w), text in zip(todo, seen) for k, v in w.items() if not re.search(rf"{re.escape(k)}\b.* -- {re.escape(v[:20])}", text)]
    assert missing == []


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
def test_tab_lists_commands_under_their_group(base):
    """组名和顺序同 -h，各组的说明对齐在同一列。"""
    seen = tab("tidy ", base / "g")
    lines = [x.rstrip() for x in seen.splitlines()]
    rows = [m.group(1) for x in lines if (m := re.match(r"([a-z]+) +-- ", x)) or (m := re.fullmatch(f"({'|'.join(t for t, _ in cli.GROUPS)})", x))]
    assert rows == [x for title, names in cli.GROUPS for x in (title, *names)], seen
    assert len({x.index(" -- ") for x in lines if re.match(r"[a-z]+ +-- ", x)}) == 1, seen


# ── 选择界面 ──────────────────────────────────────

@pytest.fixture
def play(monkeypatch, capfd, home):
    """编号菜单：按顺序回答提问，答案要正好用完。"""
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr(tui, "fzf_ready", lambda: False)

    def go(*answers):
        left = [str(x) for x in answers]
        monkeypatch.setattr("builtins.input", lambda q="": (print(q), left.pop(0))[1])
        assert tui.run() == 0 and not left
        return "".join(capfd.readouterr())
    return go


def number(what):
    return list(tui.ACTIONS).index(what) + 1


def test_menu(play, home, put):
    f = put(home / "Downloads/随便.docx")
    before = tree(home)
    assert "下一步    tidy sort -n" in play("")
    assert tree(home) == before and not (home / ".local").exists()
    play(number("sort"), "", number("ask"), 1, 3, home / "Work/甲｜A/资料", "y", "", "")
    assert (home / "Work/甲｜A/资料/随便.docx").exists() and not f.exists()
    play(number("undo"), 1, "n", "", "")
    assert not f.exists()
    play(number("undo"), 1, "y", "", "")
    assert f.exists()
    assert "已取消" in play(number("archive"), "", "", "")


def test_menu_find(play, home, put, base):
    f = put(home / "Work/甲｜A/资料/验收.docx")
    play(number("find"), 1, "验收", 1, 2, "", "", "")
    assert (base / "calls").read_text() == f"open -R {f}\n"


FZF = shutil.which("fzf")


@pytest.mark.skipif(not FZF, reason="没有 fzf")
@pytest.mark.parametrize("ui", ["自带", "zsh-ui"])
def test_fzf_really_starts(home, ui, base):
    folder = ROOT.parents[1] / "zsh-ui" if ui == "zsh-ui" else ""
    if folder and not (folder / "ui.zsh").exists():
        pytest.skip("没有 zsh-ui")
    pid, fd = pty.fork()
    if pid == 0:
        os.environ |= {"TERM": "xterm-256color", "ZSH_UI_DIR": str(folder), "PATH": f"{Path(FZF).parent}:/usr/bin:/bin"}
        os.execv(sys.executable, [sys.executable, "-c", "from tidy import tui; print('选了', tui.choose('整理文件', ['甲 一', '乙 二'], '执行', '退出', '范围 下载' + chr(10) + '下一步 试一下'))"])
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    out, end, sent, accepted = b"", time.monotonic() + 20, False, False
    try:
        while time.monotonic() < end:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    got = os.read(fd, 65536)
                except OSError:
                    break
                if not got:
                    break
                out += got
                if b"\x1b[6n" in got:
                    os.write(fd, b"\x1b[1;1R")
            if not sent and "乙".encode() in out and "整理文件".encode() in out:
                os.write(fd, "二".encode())
                sent = True
            elif sent and not accepted and b"1/2" in out:
                # 等 fzf 筛到唯一一项后再确认，避免在旧结果上按回车。
                os.write(fd, b"\r")
                accepted = True
    finally:
        os.close(fd)
        os.waitpid(pid, 0)
    text = out.decode(errors="replace")
    assert "选了 1" in text and "范围 下载" in text and "下一步 试一下" in text
