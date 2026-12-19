"""命令行。会写文件的命令先列预览；终端里询问，脚本用 --yes 执行。口令只由 hdiutil 在终端里问。"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path

from . import VaultError, actions, config, describe, scan, system, tree
from .tree import shown

NOT_RUN = 3  # 只预览、没有执行（缺确认）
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
    """预览 → 确认 → 执行。"""
    if not a.json:
        print("\n".join(f"  {x}" for x in lines))
    go = a.yes and not a.dry_run
    if not go and not a.dry_run and not a.json and tty():
        go = ask(f"{question}[y/N]").lower() == "y"
    if not go:
        if a.json:
            dump({"预览": lines, "已执行": False})
        elif not a.dry_run:
            print("没有执行；确认无误后加 --yes", file=sys.stderr)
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


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kw):
        super().__init__(*args, **{**kw, "add_help": False, "allow_abbrev": False, "formatter_class": argparse.RawDescriptionHelpFormatter})
        self._optionals.title, self._positionals.title = "选项", "参数"

    def error(self, message: str):
        for pattern, text in ARG_ERRORS:
            message = re.sub(pattern, text, message)
        raise VaultError(f"{message}\n用法见 {self.prog} -h")

    def format_help(self) -> str:
        return re.sub(r"^(参数|选项|命令):$", r"\1", super().format_help().replace("usage: ", "用法：", 1), flags=re.M)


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
                 epilog="不带参数进入选择界面。会写文件的命令先列出预览，非交互时需加 --yes 才执行；退出码 3 表示没有执行。\n"
                        "口令只由系统在终端里询问，没有任何传口令的参数。映像里的位置可以写成 vault:位置。\n"
                        "--describe、--describe-commands 供 can 读取，--print-completion 输出 zsh 补全。")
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
        if argv in (["--describe"], ["--describe-commands"], ["--print-completion"]):
            describe.emit(argv[0], parser())
            return 0
        a = parser().parse_args(argv)
        for key, value in (("json", False), ("yes", False), ("dry_run", False)):
            if not hasattr(a, key):
                setattr(a, key, value)
        if a.command is None and not tty():
            parser().print_help()
            return 0
        a.image = config.image(getattr(a, "image", None))
        with system.interruptible():
            if a.command is None:
                from . import tui

                return tui.run(a)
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
