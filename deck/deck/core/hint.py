"""What to type next, for every command line in the package.

`Parser` is the ArgumentParser of every tool here. A command that is given too little, or the wrong thing, shows what it
takes instead of argparse's one-line English error: a group lists its commands with what each one needs, a command
lists what is still to be typed (a file, a month, a project) with the values there are to choose from. `steps(parser)`
gives the same text for a group run bare in a terminal."""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date

FILE_KINDS = ("_files",)  # completion kinds that mean a path: say it can be dragged in from Finder


class _Commands(argparse._SubParsersAction):
    """Subcommands that remember their one-line help, so a command can say what it does when it shows its hint."""

    def add_parser(self, name, **kw):
        parser = super().add_parser(name, **kw)
        help = kw.get("help")
        parser.summary = None if help is argparse.SUPPRESS else help
        return parser


class Parser(argparse.ArgumentParser):
    examples: tuple[str, ...] = ()
    effect: tuple[str, ...] = ()  # what it changes (does())
    undoable = False
    summary: str | None = None
    groups: list[tuple[str, list[str]]] | None = None  # the commands listed under headings, in this order

    def format_help(self) -> str:
        return steps(self, live=False) + "\n"

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.register("action", "parsers", _Commands)

    def error(self, message: str):
        print(steps(self), file=sys.stderr)
        print(f"\n{self.prog}：{_say(message)}", file=sys.stderr)
        self.exit(2)


EFFECTS = {"read": "只看，不改文件", "new": "新建文件", "move": "移动或改名", "rewrite": "改写文件", "trash": "把文件移到废纸篓",
           "model": "调用模型", "open": "打开其他程序"}


def does(parser: Parser, *effects: str, undo: bool = False) -> None:
    """Declare what a command changes, and whether `deck undo` takes it back: shown in its help, and cf runs only what
    is "read" without asking. Every public command says it (tests/test_commands.py)."""
    if unknown := set(effects) - set(EFFECTS):
        raise ValueError(f"{parser.prog}：没有这种影响 {sorted(unknown)}")
    if not effects or ("read" in effects and (len(effects) > 1 or undo)):
        raise ValueError(f"{parser.prog}：影响写得不对 {effects}")
    parser.effect, parser.undoable = effects, undo


def effect_line(parser: Parser) -> str:
    if not parser.effect:
        return ""
    if parser.effect == ("read",):
        return EFFECTS["read"]
    changes = set(parser.effect) - {"model", "open"}
    after = ("；可以用 deck undo 撤销" if parser.undoable else "；不能用 deck undo 撤销") if changes else ""
    return "会" + "、".join(EFFECTS[e] for e in parser.effect) + after


def iso_date(value: str) -> str:
    """Keep the CLI string contract, excluding compact dates and ISO week dates."""
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise argparse.ArgumentTypeError(f"日期「{value}」无效，请按 YYYY-MM-DD 输入，例如 2026-12-20")


def _say(message: str) -> str:
    """argparse's messages, in the words of the hint."""
    if m := re.fullmatch(r"argument (.+?): (日期「.*)", message, re.DOTALL):
        return f"{m[1]} 的{m[2]}"
    if m := re.search(r"the following arguments are required: (.*)", message):
        return f"还要输入 {m.group(1)}"
    if m := re.search(r"invalid choice: '([^']*)'", message):
        return f"没有「{m.group(1)}」这一项"
    if m := re.search(r"unrecognized arguments: (.*)", message):
        return f"不认识 {m.group(1)}"
    if m := re.search(r"expected one argument", message):
        return message.replace("expected one argument", "后面要跟一个值")
    return message


def _commands(parser: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    return next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)


def _name(a: argparse.Action) -> str:
    if a.metavar:
        return a.metavar if isinstance(a.metavar, str) else " ".join(a.metavar)
    return a.dest


def signature(parser: argparse.ArgumentParser) -> str:
    """`reimb archive <month>`: the command and what it takes, <required> and [optional]; options left out
    unless required."""
    words = [parser.prog]
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            words.append("<命令>")
        elif not a.option_strings and a.help is not argparse.SUPPRESS:
            name = _name(a)
            words.append({"?": f"[{name}]", "*": f"[{name}…]", "...": f"[{name}…]", "+": f"<{name}>…"}.get(a.nargs, f"<{name}>"))
        elif a.option_strings and a.required:
            words.append(f"{a.option_strings[-1]} <{_name(a)}>")
    return " ".join(words)


def _values(a: argparse.Action) -> list[str]:
    if a.choices and not isinstance(a, argparse._SubParsersAction):
        return [str(c) for c in a.choices]
    pick = getattr(a, "pick", None)
    try:
        return pick() if pick else []
    except Exception:  # noqa: BLE001 -- a list that can't be read now leaves the hint without it
        return []


def _about(a: argparse.Action, live: bool) -> str:
    """What one argument wants: its help, that a path can be dragged in, the values to choose from."""
    parts = [a.help] if a.help else []
    if any(k in str(getattr(a, "complete", {}).get("zsh", "")) for k in FILE_KINDS):
        parts.append("文件路径，可以从访达拖进终端")
    if values := (_values(a) if live else list(map(str, a.choices or ()))):
        shown = "、".join(values[:12]) + (f" 等 {len(values)} 个" if len(values) > 12 else "")
        parts.append(f"可选：{shown}")
    return "；".join(parts)


def _rows(rows: list[tuple[str, str]]) -> list[str]:
    from ..common import width

    w = min(max((width(k) for k, _ in rows), default=0) + 2, 40)
    return [f"  {k}{' ' * max(w - width(k), 2)}{v}".rstrip() for k, v in rows]


def command_groups(parser, commands):
    """Canonical, public commands in the same order for help and completion."""
    shown = [c.dest for c in commands._choices_actions]
    groups = [(title, [n for n in names if n in shown]) for title, names in getattr(parser, "groups", None) or ()]
    listed = {n for _, names in groups for n in names}
    groups.append(("其他" if groups else "命令", [n for n in shown if n not in listed]))
    return [(title, names) for title, names in groups if names]


def steps(parser: argparse.ArgumentParser, *, live: bool = True) -> str:
    """The hint: for a group, each command with what it takes; for a command, what each argument wants."""
    head = parser.prog + (f"：{parser.summary}" if getattr(parser, "summary", None) else "")
    lines = [head]
    if commands := _commands(parser):
        lines += ["", "工具目录使用 --describe、--describe-commands，补全使用 --print-completion zsh"]
        groups = command_groups(parser, commands)
        rows = [(signature(commands.choices[n]), commands.choices[n].summary or "") for _, names in groups for n in names]
        formatted = iter(_rows(rows))
        for title, names in groups:
            lines += ["", title if parser.groups else "下一步，敲其中一个："] + [next(formatted) for _ in names]
    else:
        lines += ["", "  " + signature(parser)]
        if about := [t for t in (parser.description, effect_line(parser)) if t]:
            lines += ["", *about]
        wants = [(f"<{_name(a)}>" if a.nargs not in ("?", "*", "...") else f"[{_name(a)}]", about) for a in parser._actions
                 if not a.option_strings and a.help is not argparse.SUPPRESS and (about := _about(a, live))]
        if wants:
            lines += [""] + _rows(wants)
    if alternatives := getattr(parser, "completion_one_of", ()):
        lines += ["", "至少指定一项  " + "、".join(alternatives)]
    for value, flag, label in getattr(parser, "completion_rules", ()):
        lines.append(f"  {value}需要 {flag} <{label}>")
    if examples := getattr(parser, "examples", ()):
        lines += ["", "示例"] + ["  " + parser.prog + (" " + e if e else "") for e in examples]
    conditional = set(getattr(parser, "completion_one_of", ()))
    conditional.update(rule[1] for rule in getattr(parser, "completion_rules", ()))
    for required, title in [(True, "必填参数"), (False, "可以加：" if commands else "可以加（不加就用默认）：")]:
        if conditional and not required:
            title = "选项"
        options = [(a.option_strings[-1] + (f" <{_name(a)}>" if a.nargs != 0 else ""), _about(a, live))
                   for a in parser._actions if a.option_strings and a.required == required
                   and a.help != argparse.SUPPRESS and not isinstance(a, argparse._HelpAction)]
        if options:
            lines += ["", title] + _rows(options)
    return "\n".join(lines)


def terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def show(parser: argparse.ArgumentParser) -> int:
    """A group run bare in a terminal: say what can be typed next."""
    print(steps(parser))
    return 0


def unlisted(commands: argparse._SubParsersAction, *names: str) -> None:
    """Commands run by launchd or another command, not by hand: they work, but neither --help nor the hint lists
    them. Add them without help, then call this after the last command is added."""
    missing = [n for n in names if n not in commands.choices]
    if missing:
        raise ValueError(f"没有这些命令：{missing}")
    commands.metavar = "{" + ",".join(c.dest for c in commands._choices_actions) + "}"
    commands.unlisted = set(names)  # nor does Tab (completion.zsh)

def command_tree(parser: Parser):
    """Static metadata for interactive clients. Never evaluate live completion providers."""
    group = _commands(parser)
    args = [a for a in parser._actions if a.help is not argparse.SUPPRESS
            and not isinstance(a, (argparse._HelpAction, argparse._SubParsersAction))]
    options = []
    for a in args:
        flag = a.option_strings[-1] if a.option_strings else ""
        options.append({
            "flag": flag, "value": _name(a) if a.nargs != 0 else "", "required": a.required,
            "type": "bool" if a.nargs == 0 else getattr(a.type, "__name__", "str"),
            "default": a.default if isinstance(a.default, (str, bool, int, float)) else None,
            "choices": list(map(str, a.choices or ())), "desc": _about(a, False),
        })
    yield {
        "path": parser.prog, "parent": parser.prog.rpartition(" ")[0],
        "usage": parser.prog if group else signature(parser), "desc": parser.summary or parser.prog,
        "help": steps(parser, live=False), "options": options,
        "examples": [(parser.prog + " " + e).rstrip() for e in parser.examples],
        "effect": "read" if group else ",".join(parser.effect), "undo": parser.undoable,  # a group alone never writes
    }
    if group:
        for action in group._choices_actions:
            yield from command_tree(group.choices[action.dest])
