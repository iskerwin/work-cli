"""所有工具共用的命令目录和 zsh 补全零件。修改后从仓库根目录用 uv run --no-project tools/sync_usage.py 同步到各工具。

命令目录：--describe（任务）和 --describe-commands（命令树）给 can 和 AI 读，内容都从 argparse 来，和 -h 同源。
补全零件：引号、转义、按用途分组列出命令、把一个参数写成 _arguments 的写法。各工具的补全只写自己的候选词和布局。"""
# @internal
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


# ── 命令目录 ──

def subs(p: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    return next((x for x in p._actions if isinstance(x, argparse._SubParsersAction)), None)


def shown(p: argparse.ArgumentParser) -> list[argparse.Action]:
    """-h 里列出的参数：不含 -h 本身、子命令和隐藏的。"""
    return [x for x in p._actions if not isinstance(x, (argparse._HelpAction, argparse._SubParsersAction)) and x.help != argparse.SUPPRESS]


def text(x: argparse.Action) -> str:
    """参数说明，和 -h 显示的一样（%% 写成 %）。"""
    return (x.help or "").replace("%%", "%")


def option(x: argparse.Action) -> dict:
    return {"flag": x.option_strings[0] if x.option_strings else "", "value": "" if x.nargs == 0 else str(x.metavar or x.dest),
            "required": bool(x.required), "type": "int" if x.type is int else "str",
            "default": x.default if isinstance(x.default, str) and x.default not in ("", argparse.SUPPRESS) else None,
            "choices": list(x.choices or []), "desc": text(x)}


def marks(p: argparse.ArgumentParser) -> list[str]:
    """用法里的占位：可省的位置参数写 [ ]，必填的写 < >，必填的选项带上它的值。"""
    out = [f"[{x.metavar or x.dest}]" if x.nargs in ("?", "*") else f"<{x.metavar or x.dest}>" for x in shown(p) if not x.option_strings]
    return out + [f"{x.option_strings[0]} <{x.metavar or x.dest}>" for x in shown(p) if x.option_strings and x.required]


def walk(p: argparse.ArgumentParser, path: str, desc: str, parent: str = ""):
    """（路径，上级，说明，解析器），从上到下，包括子命令的子命令。"""
    yield path, parent, desc, p
    if s := subs(p):
        for c in s._choices_actions:
            yield from walk(s.choices[c.dest], f"{path} {c.dest}", c.help, path)


def commands(tool: str, top: argparse.ArgumentParser, summary: str, about, extra=None, moved: dict | None = None) -> dict:
    """--describe-commands 的内容。about(名称, 解析器) → (示例, 影响, 能否撤销)，名称是去掉工具名的路径；
    extra(节点, 解析器) → 额外的节点，例如第一个参数是动作词时每个动作单列一条。"""
    out = []
    for path, parent, desc, p in walk(top, tool, summary):
        examples, effect, undo = about(path.partition(" ")[2], p)
        node = {"path": path, "parent": parent, "usage": " ".join([path, *marks(p)]), "desc": desc, "help": p.format_help(),
                "options": [option(x) for x in shown(p)], "examples": list(examples), "effect": effect, "undo": undo}
        out += [node, *(extra(node, p) if extra else [])]
    return {"version": 1, "commands": out, "moved": moved or {}}


def tasks(source: str, group: str, rows, extra=()) -> list[dict]:
    """--describe 的内容。rows 是 (任务, 命令, 关键词, 下一步)，source 是写着它们的文件，记下每条所在的行。"""
    here = Path(source)
    where = "~/" + str(here.relative_to(Path.home())) if here.is_relative_to(Path.home()) else str(here)
    lines = here.read_text(encoding="utf-8").splitlines()

    def line(run: str) -> int:
        return next((n for n, x in enumerate(lines, 1) if json.dumps(run, ensure_ascii=False) in x), 0)

    return [{"group": group, "task": t, "how": "run", "run": run, "keywords": list(k), **({"then": then} if then else {}),
             "source": f"{where}:{line(run)}"} for t, run, k, then in rows] + [{**x, "source": f"{where}:{line(x.get('job', ''))}"} for x in extra]


def emit(flag: str, tasks, commands, completion) -> None:
    """--describe、--describe-commands、--print-completion [zsh] 三个给程序读的出口。"""
    if flag == "--describe":
        for t in tasks():
            print(json.dumps(t, ensure_ascii=False))
    elif flag == "--describe-commands":
        print(json.dumps(commands(), ensure_ascii=False))
    else:
        print(completion())


# ── zsh 补全零件 ──

def q(s: str) -> str:
    """单引号括起来。"""
    return "'" + s.replace("'", "'\\''") + "'"


def esc(s: str) -> str:
    """_arguments 说明里的 [ ] : \\ 要转义。"""
    return re.sub(r"([\[\]:\\])", r"\\\1", s)


def header(tool: str) -> list[str]:
    return [f"#compdef {tool}", f"# 由 {tool} --print-completion 生成，不要手改；改了命令后重新生成（tests 会核对）", ""]


def footer(tool: str) -> list[str]:
    """自动加载的第一次调用也要给出结果，直接 source 时则登记补全。"""
    return ["", f"if [[ ${{funcstack[1]-}} == _{tool} ]]; then", f'  _{tool} "$@"', "else", f"  compdef _{tool} {tool}", "fi"]


def grouped(groups, about: dict[str, str], quote=q, pad: str = "    ") -> list[str]:
    """按组列出命令的 zsh 语句，结果放在 ret。自己排版：_describe 每组各自对齐，组间会错开；
    local-ordered 是 dotfiles 里 fzf-tab 不重排的上下文。有候选要返回 0，否则 zsh 换匹配规则重跑，顺序会乱。"""
    wide = max(map(len, about))
    out = ['local curcontext="${curcontext%:*}:local-ordered"', "local -a found labels"]
    for title, names in groups:
        out += [f"found=( {' '.join(names)} )", f"labels=( {' '.join(quote(f'{n:<{wide}}  -- {about[n]}') for n in names)} )",
                f"compadd -V {quote(title)} -X {quote(title)} -l -d labels -a found && ret=0"]
    return [pad + x for x in out]


def spec(x: argparse.Action, values, quote=q) -> list[str]:
    """一个参数在 _arguments 里的写法。values(参数) 给出候选（如 _files、((词\\:说明))），没有候选写空格。
    可重复的选项前面加 *，值可省的选项多一个冒号；位置参数 * 和 + 都写成 *，? 写成 :。"""
    if isinstance(x, argparse._SubParsersAction) or x.help == argparse.SUPPRESS:
        return []
    tail = "" if x.nargs == 0 else f":{esc(str(x.metavar or x.dest))}:{values(x)}"
    if not x.option_strings:
        return [quote({"*": "*", "+": "*", "?": ":"}.get(x.nargs, "") + tail)]
    star = "*" if isinstance(x, argparse._AppendAction) else f"({' '.join(x.option_strings)})"
    tail = ":" + tail if x.nargs == "?" else tail
    return [quote(f"{star}{o}[{esc(text(x))}]{tail}") for o in x.option_strings]


def specs(p: argparse.ArgumentParser, values, quote=q) -> list[str]:
    return [s for x in p._actions for s in spec(x, values, quote)]


def table(words: dict[str, str], quote=q) -> str:
    """固定词连同说明，写在 _arguments 的候选位置：((词\\:说明 …))。"""
    return "((" + " ".join(f"{k}\\:{quote(v)}" for k, v in words.items()) + "))"
