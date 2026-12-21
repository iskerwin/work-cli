"""在真正的 zsh 里按一次 Tab，核对 completions/_project 给出的词和说明。"""
import os
import pty
import re
import select
import shutil
import time
from pathlib import Path

import pytest

from project import cli

FOLDER = Path(__file__).parents[1] / "completions"
pytestmark = pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")


def test_file_is_up_to_date(run):
    assert (FOLDER / "_project").read_text() == run("--print-completion") == run("--print-completion", "zsh")


def tab(line: str, home: Path) -> str:
    """全新的 zsh 里输入 line 再按一次 Tab，返回屏幕上的文字。"""
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(home)
        os.execvpe("zsh", ["zsh", "-f"], {"PATH": os.environ["PATH"], "PROJECT_ROOT": os.environ["PROJECT_ROOT"], "HOME": str(home), "TERM": "xterm", "LANG": "en_US.UTF-8", "COLUMNS": "200"})

    def read(until: str, limit: float) -> str:
        out, end, quiet = b"", time.time() + limit, 0.0
        while time.time() < end:
            if select.select([fd], [], [], 0.1)[0]:
                out, quiet = out + os.read(fd, 65536), 0.0
            else:
                quiet += 0.1
                if quiet > 0.6 and until.encode() in out:
                    break
        return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", out.decode(errors="replace"))

    try:
        os.write(fd, f"stty cols 200 rows 60; fpath=({FOLDER} $fpath); autoload -Uz compinit; compinit -u -d {home}/dump; "
                     "setopt no_list_beep auto_list no_list_ambiguous; LISTMAX=999; PS1='%% '; "
                     # 和日常的 shell 一样有几轮匹配规则：有候选却返回失败时，zsh 会逐轮重跑并打乱顺序
                     "zstyle ':completion:*' matcher-list '' 'm:{a-zA-Z}={A-Za-z}' 'r:|=*' 'l:|=* r:|=*'; print RE''ADY\n".encode())
        assert "READY" in read("READY", 15)
        os.write(fd, line.encode() + b"\t")
        return read("", 6)
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        os.close(fd)


@pytest.mark.parametrize("line, words", [
    ("project ", cli.COMMANDS),
    ("project list --view ", cli.VIEW),
    ("project edit x --status ", cli.STATUS),
    ("project new a_b --mode ", cli.MODE_OR_SKIP),
    ("project check --kind ", cli.ISSUE),
    ("project add x --kind ", cli.NAMING),
    ("project add x --category ", cli.FOLDER),
    ("project open x --tool ", cli.TOOL),
    ("project progress x ", cli.PROGRESS),
    ("project progress x mode ", cli.PROGRESS_MODE),
    ("project progress x set 安装 ", cli.ITEM),
    ("project progress x import --prefer ", cli.SIDE),
    ("project progress x import --resolve T1.负责人=", cli.SIDE),
    ("project progress x import --map 责任人=", cli.ITEM),
    ("project edit x --material 合同=", cli.SETTING),
    ("project edit x --add-material 备案:", cli.PHASE),
    ("project edit x --add-material 备案:验收:", cli.NEED),
    ("project edit x --confirm ", cli.CONFIRM),
    ("project edit x --set ", cli.FIELD),
    ("project edit x --set 设备管理=", cli.DEVICE),
    ("project edit x --set 进度模式=", cli.PROGRESS_MODE),
    ("project new a_b --category ", cli.CATEGORY),
    ("project new a_b --systems 视频监控,", cli.SYSTEM),
    ("project config --set ", cli.SETTING_KEY),
    ("project edit x -", {"-n": "仅预览改动，不执行", "-y": "跳过确认，直接执行", "-h": "显示用法"}),
])
def test_one_tab_lists_every_word_with_its_description(line, words, tmp_path):
    seen = tab(line, tmp_path)
    for k, v in words.items():
        assert re.search(rf"{re.escape(k)}.* -- {re.escape(v)}", seen), f"{k}：{v}\n{seen}"


@pytest.mark.skipif(not shutil.which("zsh"), reason="没有 zsh")
def test_tab_lists_commands_under_their_group(tmp_path):
    """组名和顺序同 -h，各组的说明对齐在同一列。"""
    seen = tab("project ", tmp_path)
    lines = [x.rstrip() for x in seen.splitlines()]
    rows = [m.group(1) for x in lines if (m := re.match(r"([a-z]+) +-- ", x)) or (m := re.fullmatch(f"({'|'.join(t for t, _ in cli.GROUPS)})", x))]
    assert rows == [x for title, names in cli.GROUPS for x in (title, *names)], seen
    assert len({x.index(" -- ") for x in lines if re.match(r"[a-z]+ +-- ", x)}) == 1, seen


@pytest.mark.parametrize("prefix", ["project show ", "project edit ", "project check ", "project progress "])
def test_tab_lists_live_projects(prefix, made, work, tmp_path):
    other = work / "乙公司/01_客户项目/深圳_科技 园"
    other.mkdir()
    (other / "项目概览.md").write_bytes((made / "项目概览.md").read_bytes())
    text = tab(prefix, tmp_path)
    assert "广州_滨江大楼" in text and "甲公司" in text and "深圳_科技 园" in text and "乙公司" in text, text


def test_tab_root_and_company(work, tmp_path):
    assert "乙公司" in tab("project new 广州_校园 --company ", tmp_path)
    other = tmp_path / "其他 根目录/丙公司/01_客户项目/北京_中心"
    other.mkdir(parents=True)
    (other / "项目概览.md").touch()
    for line in ("project show --root '其他 根目录' ", "project --root '其他 根目录' show "):
        assert "北京_中心" in tab(line, tmp_path)


def test_same_name_uses_company_even_for_unmanaged_twin(made, work):
    from project import config

    cfg = config.load()
    other = work / "乙公司/01_客户项目" / made.name
    other.mkdir()
    rows = cli.candidates(cfg, "edit")
    assert len(rows) == 1 and rows[0][0] == f"甲公司/{made.name}"
    assert cli.locate(cfg, rows[0][0]) == made
    assert {cli.locate(cfg, key) for key, label in cli.candidates(cfg, "show")} == {made, other}
