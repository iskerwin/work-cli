"""命令、-h、Tab 三处的固定词一致；在真正的 zsh 里按 Tab 核对。"""
import argparse
import json
import os
import pty
import re
import select
import shutil
import time
from pathlib import Path

import pytest

from doc import archive, books, bundle, checks, clauses, cli, convert, describe, finalize, library, merge, quote, quotes

FOLDER = Path(__file__).parents[1] / "completions"


def every(p=None, path="doc"):
    p = p or cli.parser()
    yield path, p
    for name, (_, sub) in describe.children(p).items():
        yield from every(sub, f"{path} {name}")


def test_file_is_up_to_date(run):
    assert (FOLDER / "_doc").read_text() == run("--print-completion")


@pytest.mark.parametrize("path, p", list(every()), ids=lambda v: v if isinstance(v, str) else "")
def test_help_explains_every_fixed_word(path, p):
    text = p.format_help()
    assert "usage" not in text and "optional arguments" not in text
    for x in p._actions:
        if isinstance(x, argparse._SubParsersAction):
            continue
        assert x.help and not x.help.endswith(("。", ".")), f"{path} {x.option_strings or x.dest}"
        if x.choices:
            assert getattr(x, "words", None), f"{path} {x.option_strings or x.dest} 的取值没有说明"
        for table in [getattr(x, "words", {}), *getattr(x, "notes", {}).values()]:
            for k, v in table.items():
                assert v and re.search(rf"^  {re.escape(k)}\s+{re.escape(v)}", text, re.M), f"{path}：{k}"


def test_describe(run):
    rows = [json.loads(x) for x in run("--describe").splitlines()]
    known = {path for path, _ in every()}
    for r in rows:
        words = r["run"].split()
        assert " ".join(words[:2]) in known and (len(words) < 2 or words[1] not in ("quote", "contract", "bundle", "template", "config") or " ".join(words[:3]) in known), r["run"]
    tree = json.loads(run("--describe-commands"))["commands"]
    assert {c["path"] for c in tree} == known
    effect = {c["path"]: c["effect"] for c in tree}
    assert effect["doc list"] == effect["doc quote show"] == "read" and effect["doc quote new"] == effect["doc finalize"] == effect["doc contract sign"] == "write"


# 进入编辑行和补全画完各由 zle 打印一个标记：读到标记才算完，不靠等多久没输出来猜，机器再忙也不会提前截断。
# 命令行回显里的标记是拆开写的，不会被当成真的；BAUDRATE=0 让 zle 有未读按键时也照样先画完补全列表
SETUP = """stty cols 200 rows 70; fpath=({folder} $fpath); autoload -Uz compinit; compinit -u -d {home}/dump
setopt no_list_beep auto_list no_list_ambiguous; LISTMAX=999; BAUDRATE=0; PS1='%% '
# 和日常的 shell 一样有几轮匹配规则：补全函数有候选却返回失败时，zsh 会逐轮重跑并打乱顺序
zstyle ':completion:*' matcher-list '' 'm:{{a-zA-Z}}={{A-Za-z}}' 'r:|=*' 'l:|=* r:|=*'
ended() {{ zle -R; print -n '<TAB-''DONE>' }}; zle -N ended; bindkey '^X^E' ended
started() {{ print -n '<ZLE-''READY>' }}; zle -N zle-line-init started
"""
LIMIT = 60  # 只防死等


def tab(line: str, home: Path) -> str:
    """全新的 zsh 里输入 line 再按一次 Tab，返回屏幕上的文字。"""
    (home / "setup.zsh").write_text(SETUP.format(folder=FOLDER, home=home), encoding="utf-8")
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(home)
        os.execvpe("zsh", ["zsh", "-f"], {"PATH": os.environ["PATH"], "HOME": str(home), "TERM": "xterm", "LANG": "en_US.UTF-8", "COLUMNS": "200"})

    def read(until: str) -> str:
        out, end = b"", time.monotonic() + LIMIT
        while until.encode() not in out:
            left = end - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                raise AssertionError(f"{LIMIT} 秒没有等到 {until}：{out.decode(errors='replace')}")
            out += os.read(fd, 65536)
        return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", out.decode(errors="replace"))

    try:
        os.write(fd, b"source ./setup.zsh\n")
        read("<ZLE-READY>")
        os.write(fd, line.encode() + b"\t\x18\x05")
        return read("<TAB-DONE>")
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        os.close(fd)


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
@pytest.mark.parametrize("line, words", [
    ("doc ", cli.COMMANDS),
    ("doc quote ", quotes.ACTION),
    ("doc contract ", {name: text for name, (text, _) in describe.children(describe.children(cli.parser())["contract"][1]).items()}),
    ("doc list --kind ", archive.KIND),
    ("doc list --state ", archive.STATE),
    ("doc edit x --set ", archive.FIELD),
    ("doc edit x --link HT-1:", archive.LINK),
    ("doc quote new x --prices ", quotes.PRICES),
    ("doc quote new x --item ", cli.ITEM),
    ("doc quote new x --item 名称=a,范围=", {"仅内部": "只算成本，不对外"}),
    ("doc quote edit x --set ", quotes.HEAD),
    ("doc quote edit x --set 计税=", quote.MODE),
    ("doc quote edit x --set 取整=", quote.ROUNDING),
    ("doc quote edit x --set 结构=", quote.STRUCTURE),
    ("doc quote edit x --set 安装=", quote.INSTALL),
    ("doc quote edit x --relate C5=分摊:", quote.SHARE),
    ("doc quote edit x --change C1:", cli.ITEM),
    ("doc quote sync x --prefer ", merge.SIDE),
    ("doc quote sync x --resolve L1.数量=", merge.SIDE),
    ("doc contract new ", {k: v[2] for k, v in clauses.TYPES.items()}),
    ("doc contract new 设备购销 --side ", clauses.SIDE),
    ("doc contract new 设备购销 --with ", {k: v[1] for k, v in clauses.OPTIONAL.items()}),
    ("doc contract new 设备购销 --no ", archive.NUMBERING),
    ("doc contract state x ", archive.CONTRACT_STATE),
    ("doc bundle make x --type ", bundle.TYPE),
    ("doc bundle make x --stage ", bundle.STAGE),
    ("doc bundle make x --system 视频监控,", {k: v for k, v in bundle.SYSTEM.items() if k != "视频监控"}),
    ("doc bundle save x --add 施工:照片册:", bundle.NEED),
    ("doc check x --profile ", checks.PROFILE),
    ("doc convert x --pdf ", convert.PDF),
    ("doc finalize x --kind ", finalize.DESC),
    ("doc template preview 通知 --style ", library.STYLE),
    ("doc config ", cli.CONFIG),
    ("doc config base ", cli.BASE_ACTION),
    ("doc config base add ", books.ROLE),
    ("doc config secret ", cli.SECRET_ACTION),
    ("doc config set 取整=", quote.ROUNDING),
    ("doc form x --acceptance ", cli.ACCEPT),
    ("doc use 购销合同 x --from ", library.SCOPE),
    ("doc undo -", {"-n": "仅预览改动，不执行", "-y": "跳过确认，直接执行", "-h": "显示用法"}),
])
def test_one_tab_lists_every_word_with_its_description(line, words, tmp_path):
    seen = tab(line, tmp_path)
    for k, v in words.items():
        assert re.search(rf"{re.escape(k)}.* -- {re.escape(v)}", seen), f"{k}：{v}\n{seen}"


def test_every_command_is_in_one_group():
    top = describe.children(cli.parser())
    for names, groups in [(top, cli.GROUPS), *((describe.children(top[c][1]), g) for c, g in cli.ACTION_GROUPS.items())]:
        listed = [n for group in groups.values() for n in group]
        assert sorted(listed) == sorted(names)


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
@pytest.mark.parametrize("line, groups", [("doc ", cli.GROUPS), *((f"doc {c} ", g) for c, g in cli.ACTION_GROUPS.items())])
def test_tab_lists_commands_under_their_group(line, groups, tmp_path):
    seen = tab(line, tmp_path)
    lines = [x.rstrip() for x in seen.splitlines()]
    rows = [m.group(1) for x in lines if (m := re.match(r"([a-z]+) +-- ", x)) or (m := re.fullmatch(f"({'|'.join(groups)})", x))]
    assert rows == [x for title, names in groups.items() for x in (title, *names)], seen
    assert len({x.index(" -- ") for x in lines if re.match(r"[a-z]+ +-- ", x)}) == 1, seen  # 各组的说明对齐在同一列


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
def test_local_cli_topics_and_fields(tmp_path):
    assert "验收" in tab("doc help ", tmp_path)
    templates = tab("doc fill ", tmp_path)
    assert "会议纪要" in templates and "通知" not in templates
    fields = tab("doc fill 会议纪要 纪要.docx --set ", tmp_path)
    assert "议题" in fields and "会议时间" in fields and "主持人" in fields
