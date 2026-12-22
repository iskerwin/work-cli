"""给 can 读的自我说明和 zsh 补全。只读代码里的固定文字，不碰映像和配置。说明都和 -h 同源。"""
from __future__ import annotations

import argparse

from . import catalog, usage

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


subs = catalog.subs  # 测试按这个名字取子命令


def tasks() -> list[dict]:
    return catalog.tasks(__file__, "加密资料", TASKS)


def commands(top: argparse.ArgumentParser) -> dict:
    from .cli import EXAMPLES

    return catalog.commands("vault", top, "管理加密映像中的密钥和恢复码", lambda name, p: (EXAMPLES[name], EFFECT[name] if name else "read", False), moved=MOVED)


def completion(top: argparse.ArgumentParser) -> str:
    """只补命令、选项和本机文件名。映像里的位置只提示怎么写：列出来要先解锁，还会留在终端里。"""
    from . import cli

    sub = catalog.subs(top)

    def values(x: argparse.Action) -> str:
        if x.dest == "topic":
            return "((" + " ".join(f"{k}\\:{v}" for k, v in usage.TOPICS.items()) + "))"
        return "_files -/" if x.metavar == "目录" else "_files" if x.metavar in ("文件", "目标") else "_files -g \"*.dmg(-.)\"" if x.metavar in ("映像", "备份") else " "

    out = [*catalog.header("vault"), "_vault() {", "  local curcontext=$curcontext state line ret=1", "  typeset -A opt_args",
           "  _arguments -C " + " \\\n    ".join([*catalog.specs(top, values), "'1: :->command'", "'*:: :->rest'"]) + " && ret=0",
           "  if [[ $state == command ]]; then", *catalog.grouped(cli.GROUPS, {c.dest: c.help for c in sub._choices_actions}), "    return ret", "  fi",
           "  [[ $state == rest ]] || return ret", "  case $line[1] in"]
    out += [f"    {name}) _arguments -s " + " \\\n      ".join(catalog.specs(p, values)) + " ;;" for name, p in sub.choices.items()]
    return "\n".join([*out, "  esac", "}", *catalog.footer("vault")])


def emit(flag: str, top: argparse.ArgumentParser) -> None:
    catalog.emit(flag, tasks, lambda: commands(top), lambda: completion(top))
