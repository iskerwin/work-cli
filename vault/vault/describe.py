"""给 can 读的自我说明和 zsh 补全。只读代码里的固定文字，不碰映像和配置。说明都和 -h 同源。"""
from __future__ import annotations

import argparse
from . import usage
import json
import re
from pathlib import Path

TASKS = [
    ("加密保存文件，逐项核对", "vault add <文件>", ["密钥", "密码", "私钥", "恢复码", "加密", "映像", "保存恢复码"], "核对后移走原件：vault add <文件> --trash"),
    ("从加密映像取回文件", "vault get <位置> <目标>", ["取回", "导出密钥", "解密", "恢复码"], "用完删除取回的明文"),
    ("列出和查找加密映像中的文件名", "vault list", ["找密钥", "凭据位置", "vault 引用"], ""),
    ("解锁加密映像并在访达中打开", "vault open", ["打开映像", "挂载"], "用完 vault close"),
    ("推出加密映像", "vault close", ["推出映像", "卸载"], ""),
    ("按名称查找散落的密钥文件", "vault check <目录>", ["明文密钥", "散落", "检查密码文件"], "收进映像：vault add <文件>"),
    ("备份加密映像", "vault backup <目标>", ["备份密钥", "整库备份"], "恢复：vault restore <备份> <目标>"),
    ("将加密映像的备份恢复为另一份", "vault restore <备份> <目标>", ["恢复备份", "还原"], ""),
    ("新建加密映像", "vault create", ["建库", "新建映像"], ""),
]
MOVED = {"vault ls": "vault list"}
# 最多会改什么：read 不改，new 新建文件，move 移走原件（add --trash），open 只解锁或推出映像。都没有撤销：那要另存一份明文
EFFECT = {"list": "read", "status": "read", "check": "read", "add": "new,move", "get": "new", "create": "new", "backup": "new", "restore": "new", "open": "open", "close": "open"}


EFFECT.update(dict.fromkeys(usage.COMMANDS, "read"))


def tasks() -> list[dict]:
    here = Path(__file__)
    source = "~/" + str(here.relative_to(Path.home())) if here.is_relative_to(Path.home()) else str(here)
    return [{"group": "加密资料", "task": t, "how": "run", "run": run, "keywords": k, **({"then": then} if then else {}), "source": f"{source}:{n}"}
            for n, (t, run, k, then) in enumerate(TASKS, 11)]


def subs(top: argparse.ArgumentParser) -> argparse._SubParsersAction:
    return next(x for x in top._actions if isinstance(x, argparse._SubParsersAction))


def commands(top: argparse.ArgumentParser) -> dict:
    sub = subs(top)
    out = [_node("vault", "", "管理加密映像中的密钥和恢复码", top, "vault")]
    for c in sub._choices_actions:
        p = sub.choices[c.dest]
        marks = [f"[{x.metavar}]" if x.nargs == "?" else f"<{x.metavar}>" for x in p._actions if not x.option_strings]
        out.append(_node(f"vault {c.dest}", "vault", c.help, p, " ".join([f"vault {c.dest}", *marks])))
    return {"version": 1, "commands": out, "moved": MOVED}


def _node(path: str, parent: str, desc: str, p: argparse.ArgumentParser, usage: str) -> dict:
    options = [{"flag": x.option_strings[0] if x.option_strings else "", "value": "" if x.nargs == 0 else str(x.metavar or x.dest), "required": x.required,
                "type": "str", "default": None, "choices": [], "desc": x.help or ""}
               for x in p._actions if not isinstance(x, (argparse._HelpAction, argparse._SubParsersAction))]
    from .cli import EXAMPLES

    name = path.partition(" ")[2]
    return {"path": path, "parent": parent, "usage": usage, "desc": desc, "help": p.format_help(), "options": options, "examples": EXAMPLES[name],
            "effect": EFFECT[name] if name else "read", "undo": False}


def grouped(groups, about: dict[str, str], quote, pad: str = "    ") -> list[str]:
    """按组列出命令的 zsh 语句，结果放在 ret。自己排版：_describe 每组各自对齐，组间会错开；
    local-ordered 是 dotfiles 里 fzf-tab 不重排的上下文。有候选要返回 0，否则 zsh 换匹配规则重跑，顺序会乱。"""
    wide = max(map(len, about))
    out = ['local curcontext="${curcontext%:*}:local-ordered"', "local -a found labels"]
    for title, names in groups:
        out += [f"found=( {' '.join(names)} )", f"labels=( {' '.join(quote(f'{n:<{wide}}  -- {about[n]}') for n in names)} )",
                f"compadd -V {quote(title)} -X {quote(title)} -l -d labels -a found && ret=0"]
    return [pad + x for x in out]


def completion(top: argparse.ArgumentParser) -> str:
    """只补命令、选项和本机文件名。映像里的位置只提示怎么写：列出来要先解锁，还会留在终端里。"""
    from . import cli

    sub = subs(top)

    def q(text: str) -> str:
        return "'" + text.replace("'", "'\\''") + "'"

    def esc(text: str) -> str:
        return re.sub(r"([\[\]:\\])", r"\\\1", text)

    def values(x: argparse.Action) -> str:
        if x.dest == "topic":
            return "((" + " ".join(f"{k}\\:{v}" for k, v in usage.TOPICS.items()) + "))"
        return "_files -/" if x.metavar == "目录" else "_files" if x.metavar in ("文件", "目标") else "_files -g \"*.dmg(-.)\"" if x.metavar in ("映像", "备份") else " "

    def specs(p: argparse.ArgumentParser) -> list[str]:
        out = []
        for x in p._actions:
            if isinstance(x, argparse._SubParsersAction):
                continue
            tail = "" if x.nargs == 0 else f":{esc(x.metavar)}:{values(x)}"
            if x.option_strings:
                out += [q(f"({' '.join(x.option_strings)}){o}[{esc(x.help)}]{tail}") for o in x.option_strings]
            else:
                out.append(q({"+": "*", "?": ":"}.get(x.nargs, "") + tail))
        return out

    out = ["#compdef vault", "# 由 vault --print-completion 生成，不要手改；改了命令后重新生成（tests 会核对）", "",
           "_vault() {", "  local curcontext=$curcontext state line ret=1", "  typeset -A opt_args",
           "  _arguments -C " + " \\\n    ".join([*specs(top), "'1: :->command'", "'*:: :->rest'"]) + " && ret=0",
           "  if [[ $state == command ]]; then", *grouped(cli.GROUPS, {c.dest: c.help for c in sub._choices_actions}, q), "    return ret", "  fi",
           "  [[ $state == rest ]] || return ret", "  case $line[1] in"]
    out += [f"    {name}) _arguments -s " + " \\\n      ".join(specs(p)) + " ;;" for name, p in sub.choices.items()]
    return "\n".join([*out, "  esac", "}", "", "if [[ ${funcstack[1]-} == _vault ]]; then", '  _vault "$@"', "else", "  compdef _vault vault", "fi"])


def emit(flag: str, top: argparse.ArgumentParser) -> None:
    if flag == "--describe":
        for t in tasks():
            print(json.dumps(t, ensure_ascii=False))
    elif flag == "--print-completion":
        print(completion(top))
    else:
        print(json.dumps(commands(top), ensure_ascii=False))
