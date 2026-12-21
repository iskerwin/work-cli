"""命令行。会写文件的命令先列预览；终端里询问，脚本用 --yes 执行。口令只由 hdiutil 在终端里问。"""
from __future__ import annotations

import argparse
from . import usage
import json
import os
import re
import shlex
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path

from . import VaultError, actions, config, describe, scan, system, tree
from .tree import shown

NOT_RUN = 3  # 没有执行（缺确认，或回答了不执行）
COMMANDS = {
    "add": "加密保存文件，逐项核对（默认保留原件）",
    "get": "取回文件到指定位置（得到明文）",
    "list": "列出加密映像中的文件名",
    "open": "解锁加密映像并在访达中打开",
    "close": "推出加密映像（不强制）",
    "status": "查看映像是否可用、是否打开（不解锁）",
    "check": "按名称查找散落的密钥文件（不读内容）",
    "create": "新建加密映像（不覆盖已有文件）",
    "backup": "备份整个加密映像（需先推出）",
    "restore": "将备份恢复为另一份映像（不替换原映像）",
}
GROUPS = [("密钥存取", ["add", "get", "list"]), ("映像访问", ["open", "close", "status"]), ("密钥排查", ["check"]), ("映像管理", ["create", "backup", "restore"])]
# -h 和 --describe-commands 共用
EXAMPLES = {
    "": ["vault", "vault status", "vault add ~/Desktop/恢复码.txt 个人/恢复码.txt"],
    "add": ["vault add ~/Desktop/恢复码.txt -n", "vault add ~/Desktop/核心交换机 甲公司/核心交换机", "vault add ~/Desktop/恢复码.txt --trash"],
    "get": ["vault get vault:甲公司/核心交换机 ~/Desktop -n", "vault get 个人/恢复码.txt ~/Desktop/恢复码.txt"],
    "list": ["vault list", "vault list vault:甲公司", "vault list --find 交换机"],
    "open": ["vault open", "vault open -n"],
    "close": ["vault close", "vault close -n"],
    "status": ["vault status", "vault status --json"],
    "check": ["vault check ~/Downloads", "vault check ~/Downloads ~/Desktop --json"],
    "create": ["vault create -n", "vault create --size 500m", "vault create --image ~/Documents/备用.dmg"],
    "backup": ["vault backup /Volumes/备份盘 -n", "vault backup /Volumes/备份盘/密钥备份.dmg"],
    "restore": ["vault restore /Volumes/备份盘/密钥备份.dmg ~/Documents/恢复.dmg"],
}


# ── 输出和提问 ────────────────────────────────────

def width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def pad(text: str, n: int) -> str:
    return text + " " * max(0, n - width(text))


def dump(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask(question: str) -> str:
    return input(f"{question}：").strip()


def finish(a: argparse.Namespace, lines: list[str], do: Callable[[actions.Say], dict], question: str = "执行以上操作？") -> int:
    """预览 → 确认 → 执行。-n 返回 0；没有确认（不在终端又没加 -y，或回答不执行）返回 3。"""
    if not a.json:
        print("\n".join(f"  {x}" for x in lines))
    asking = not (a.dry_run or a.yes or a.json) and tty()
    go = not a.dry_run and (a.yes or asking and ask(f"{question}[y/N]").lower() in ("y", "yes", "是"))
    if not go:
        if a.json:
            dump({"预览": lines, "已执行": False})
        elif a.dry_run:
            print("（仅预览，没有执行）")
        else:
            print("没有执行" if asking else "没有执行：不在终端里，确认无误后加 -y", file=sys.stderr)
        return 0 if a.dry_run else NOT_RUN
    result = do(say(a))
    if a.json:
        dump({"预览": lines, "已执行": True, **result})
    return 0


def say(a: argparse.Namespace) -> actions.Say:
    return lambda text: print(text, file=sys.stderr if a.json else sys.stdout, flush=True)


# ── 命令 ──────────────────────────────────────────

def cmd_add(a) -> int:
    p = actions.plan_add(a.image, a.src, a.place, a.trash)
    return finish(a, p.lines(), lambda s: actions.add(p, s), "放入映像，核对后把原件移到废纸篓？" if a.trash else "放入映像？")


def cmd_get(a) -> int:
    p = actions.plan_get(a.image, a.place, a.dest)
    return finish(a, p.lines(), lambda s: actions.get(p, s), "取回为明文？")


def cmd_list(a) -> int:
    rows, left = actions.listing(a.image, a.place, a.find)
    if a.json:
        dump({"内容": rows, "未完成残留": left})
    else:
        for r in rows:
            print(shown(r["位置"]) + ("/" if r["类型"] == "文件夹" else ""))
        if left:
            print(f"! 映像里有 {left} 个中断时没删掉的临时文件夹（{tree.STAGE} 开头），打开映像后可以删除", file=sys.stderr)
        if not rows:
            print("没有找到" if a.find else "映像是空的", file=sys.stderr)
    return 0 if rows or not a.find else 1


def cmd_open(a) -> int:
    if a.dry_run:
        image, at, already = actions.plan_open(a.image)
        lines = [f"映像  {shown(image)}", f"挂载  {shown(at)}" + ("（已经打开）" if already else ""), "在访达中打开"]
        dump({"预览": lines, "已执行": False}) if a.json else print("\n".join(f"  {x}" for x in lines))
        return 0
    got = actions.open_(a.image, say(a))
    if a.json:
        dump(got)
    return 0


def cmd_close(a) -> int:
    if a.dry_run:
        text = "推出映像" if actions.status(a.image).get("打开") else "映像没有打开"
        dump({"预览": [text], "已执行": False}) if a.json else print(f"  {text}")
        return 0
    got = actions.close(a.image, say(a))
    if a.json:
        dump(got)
    return 0


def status_lines(s: dict) -> list[str]:
    out = [f"映像    {shown(s['映像'])}"]
    if "加密" in s:
        out += [f"加密    {'是' if s['加密'] else '否'}", f"大小    {actions.size(s['大小'])}，{s['修改时间']} 改过",
                f"状态    {'已打开（内容处于解锁状态）' if s['打开'] else '已关闭'}"]
    if s.get("挂载点"):
        out.append(f"挂载点  {shown(s['挂载点'])}")
    return out + ([f"! {s['说明']}"] if s["说明"] else [])


def next_steps(s: dict, given: str | None = None) -> list[tuple[str, str]]:
    """当前状态下可以直接运行的命令和用途。只看 status 的结果，不解锁。given 是命令行里指定的映像，后面的命令也要带上。"""
    vault = "vault" + (f" --image {shlex.quote(given)}" if given else "")
    if "加密" not in s:
        if os.path.lexists(s["映像"]):  # 软链接、文件夹或还在 iCloud：原因已写在说明里
            return [(f"{vault} status", "按上面的说明处理后再看")]
        return [(f"{vault} create", "新建加密映像（先列预览再问）"), ("vault --image <映像> status", "映像在别处时指定它")]
    if not s["可用"]:
        return [(f"{vault} status", "按上面的说明处理后再看"), ("vault --image <映像> status", "改用别处的映像")]
    if s["打开"]:
        return [(f"{vault} close", "用完推出"), (f"{vault} add <文件>", "加密保存文件")]
    return [(f"{vault} add <文件>", "加密保存文件"), (f"{vault} list", "列出文件名（要输口令）")]


def home_lines(s: dict, given: str | None = None) -> list[str]:
    """不带参数时的现状和下一步，选择界面也用它。"""
    missing = "加密" not in s and not os.path.lexists(s["映像"])
    now = [f"还没有加密映像：{shown(s['映像'])}"] if missing else status_lines(s)
    steps = next_steps(s, given)
    size = max(width(c) for c, _ in steps)
    return now + [f"{'下一步' if not n else '':<{5 if not n else 8}}{pad(shown(c), size)}  {why}" for n, (c, why) in enumerate(steps)]


def home(a) -> int:
    s, given = actions.status(a.image), str(a.image) if a.given else None
    if a.json:
        dump(s | {"下一步": [{"命令": c, "说明": why} for c, why in next_steps(s, given)]})
    else:
        print("\n".join(home_lines(s, given)))
    return 0


def cmd_status(a) -> int:
    got = actions.status(a.image)
    dump(got) if a.json else print("\n".join(status_lines(got)))
    return 0 if got["可用"] else 1


def cmd_check(a) -> int:
    got = scan.look([tree.strict(x) for x in a.folders], Path(a.image))
    if a.json:
        dump({"疑似": [str(p) for p in got.paths], "没看的文件夹": got.skipped})
    else:
        for p in got.paths:
            print(shown(p))
        tail = f"；{got.skipped} 个文件夹没看（隐藏的、软件包、还在 iCloud 或没有权限）" if got.skipped else ""
        print(f"{len(got.paths)} 个文件名像密钥{tail}。只看了名字，要加密用 vault add <文件>", file=sys.stderr)
    return 1 if got.paths else 0


def cmd_create(a) -> int:
    dest = actions.plan_create(a.image, a.size)
    lines = [f"新建  {shown(dest)}", f"容量  {a.size}，AES-256 加密", "口令由系统询问两次；丢了谁也打不开，请另外保管"]

    def do(s: actions.Say) -> dict:
        from . import image

        image.create(dest, a.size)
        s(f"✓ 已新建，口令已试过能解锁：{shown(dest)}")
        return {"映像": str(dest)}

    return finish(a, lines, do, "新建映像？")


def cmd_backup(a) -> int:
    p = actions.plan_backup(a.image, a.dest)
    return finish(a, p.lines(), lambda s: actions.copy_image(p, s), "备份？")


def cmd_restore(a) -> int:
    p = actions.plan_restore(a.backup, a.dest)
    return finish(a, p.lines(), lambda s: actions.copy_image(p, s), "恢复？")


# ── 参数 ──────────────────────────────────────────

ARG_ERRORS = [(r"^argument ([^:]+): ", r"\1："), (r"invalid choice: (.+?) \(choose from (.*)\)", r"没有 \1；可选：\2"),
              (r"expected one argument", "后面要写一个值"), (r"unrecognized arguments: .*", "有不认识的参数"),
              (r"the following arguments are required: ", "缺少："), (r"ambiguous option: (\S+) could match (.*)", r"\1 不明确，可能是 \2")]


COMMANDS.update(usage.COMMANDS)
GROUPS.append(("使用说明", list(usage.COMMANDS)))
EXAMPLES.update(usage.EXAMPLES)


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kw):
        super().__init__(*args, **{**kw, "add_help": False, "allow_abbrev": False, "formatter_class": argparse.RawDescriptionHelpFormatter})
        self._optionals.title, self._positionals.title = "选项", "参数"

    def error(self, message: str):
        for pattern, text in ARG_ERRORS:
            message = re.sub(pattern, text, message)
        raise VaultError(f"{message}\n用法见 {self.prog} -h")

    def format_help(self) -> str:
        text = super().format_help().replace("usage: ", "用法：", 1)
        if self.prog == "vault":  # 命令按用途分组
            groups = "\n".join(f"{title}\n" + "".join(f"  {pad(n, 14)}{COMMANDS[n]}\n" for n in names) for title, names in GROUPS)
            text = re.sub(r"^命令:\n(?:[ ]+.*\n)+", lambda _: groups, text, flags=re.M)
        text = re.sub(r"^(参数|选项):$", r"\1", text, flags=re.M)
        return f"{text.rstrip()}\n\n示例\n" + "".join(f"  {x}\n" for x in EXAMPLES[self.prog.partition(' ')[2]])


def parser() -> Parser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-h", "--help", action="help", help="显示用法")
    common.add_argument("--image", metavar="映像", default=argparse.SUPPRESS, help="指定加密映像（默认取配置，再默认 ~/Documents/密钥｜Vault.dmg）")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON")
    look = argparse.ArgumentParser(add_help=False)
    look.add_argument("-n", "--dry-run", action="store_true", help="仅预览改动，不执行")
    write = argparse.ArgumentParser(add_help=False, parents=[look])
    write.add_argument("-y", "--yes", action="store_true", help="跳过确认，直接执行")
    top = Parser(prog="vault", parents=[common], description="vault：管理加密映像中的密钥和恢复码",
                 epilog="显示现状、下一步和常用任务（都不解锁）。\n"
                        "会写文件的命令先列出预览再问：-n 仅预览，-y 跳过确认（仍会核对）；不在终端又没加 -y 时不执行。\n"
                        "open、close 不写文件，直接执行，没有 -y。\n"
                        "口令只由系统在终端里询问，没有任何传口令的参数。映像里的位置可以写成 vault:位置。\n"
                        "退出码：0 完成或仅预览，1 有发现、没找到或映像不可用，2 出错，3 没有执行（缺确认），130 取消。\n"
                        "--describe、--describe-commands 供 can 读取，--print-completion [zsh] 输出补全。")
    sub = top.add_subparsers(dest="command", metavar="<命令>", title="命令", parser_class=Parser)

    def cmd(name: str, *parents, more: str = "") -> Parser:
        c = sub.add_parser(name, help=COMMANDS[name], description=f"vault {name}：{COMMANDS[name]}", epilog=more, parents=[common, *parents])
        c.set_defaults(run=globals()[f"cmd_{name}"])
        return c

    c = cmd("add", write, more="原件默认留在原处，库外仍有明文。加 --trash 时，只有核对一致、映像已推出、原件没有再改动，才移到废纸篓。")
    c.add_argument("src", metavar="文件", help="待加密的文件或文件夹")
    c.add_argument("place", metavar="位置", nargs="?", help="映像内的目标路径（默认保留相对 Work、Documents 或主目录的路径）")
    c.add_argument("--trash", action="store_true", help="核对并推出后将原件移到废纸篓（映像已打开时不可用）")
    c = cmd("get", write)
    c.add_argument("place", metavar="位置", help="映像内的文件或文件夹（如 vault:甲公司/核心交换机）")
    c.add_argument("dest", metavar="目标", help="写到哪里（已有文件夹时放到里面，不覆盖同名文件）")
    c = cmd("list")
    c.add_argument("place", metavar="位置", nargs="?", help="仅列出该位置（如 vault:甲公司）")
    c.add_argument("--find", metavar="词", help="仅列出文件名或路径含该词的（不查内容）")
    cmd("open", look)
    cmd("close", look)
    cmd("status")
    c = cmd("check")
    c.add_argument("folders", metavar="目录", nargs="+", help="要查找的文件夹（需明确指定，不改名也不收走）")
    c = cmd("create", write)
    c.add_argument("--size", metavar="容量", default="200m", help="指定映像容量（如 500m、2g，默认 200m）")
    c = cmd("backup", write)
    c.add_argument("dest", metavar="目标", help="备份文件或存放的文件夹（另存一个 .sha256 校验文件）")
    c = cmd("restore", write)
    c.add_argument("backup", metavar="备份", help="vault backup 生成的 .dmg（旁边要有校验文件）")
    c.add_argument("dest", metavar="目标", help="新映像的路径（不能已存在）")
    usage.register(sub, [common])
    return top


def reasons(e: BaseException) -> list[str]:
    """清理时又出错的，先前的原因也要说。"""
    out = []
    while e is not None:
        if isinstance(e, VaultError):
            out.append(str(e))
        elif isinstance(e, KeyboardInterrupt):
            out.append("操作被中断")
        elif isinstance(e, OSError) and not out:
            out.append(shown(f"{e.strerror or type(e).__name__}{f'：{e.filename}' if e.filename else ''}"))
        e = None if e.__suppress_context__ else e.__context__
    return list(dict.fromkeys(reversed(out)))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv in (["--describe"], ["--describe-commands"], ["--print-completion"], ["--print-completion", "zsh"]):
            describe.emit(argv[0], parser())
            return 0
        a = parser().parse_args(argv)
        for key, value in (("json", False), ("yes", False), ("dry_run", False)):
            if not hasattr(a, key):
                setattr(a, key, value)
        if a.command in usage.COMMANDS:
            return usage.render(a, describe.commands(parser()))
        a.given = getattr(a, "image", None)
        a.image = config.image(a.given)
        with system.interruptible():
            if a.command is None:
                if tty() and not a.json:
                    print(usage.overview(), end="\n\n")
                return home(a)
            return a.run(a)
    except BrokenPipeError:
        sys.stderr.close()
        return 141
    except (VaultError, OSError) as e:
        why = reasons(e)
        if "--json" in argv:
            dump({"错误": "\n".join(why)})
        else:
            print("\n".join(f"✗ {w}" for w in why), file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\n已取消", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
