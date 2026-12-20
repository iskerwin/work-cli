"""Tab completion for every command line in the package, generated from the argparse parsers themselves (shtab).

Every argument that takes a value is added with `arg()` and says what Tab offers for it: a kind below, or argparse
`choices`. tests/test_completion.py walks the whole `tidy` tree and fails on one that says nothing, so a new argument
cannot quietly complete the wrong thing. A value with a `pick` function completes from what is there now (`tidy --pick`). `tidy --print-completion zsh` prints the script; the dotfiles cache it
(see completions.zsh there), the same way for every Python tool that offers `--print-completion zsh`.
"""

from __future__ import annotations

import argparse
import re
import shlex
from collections.abc import Callable, Iterator

# shtab is imported only to print the script, so a tool env without it loses Tab completion, not the commands.
FILE = {"zsh": "_files"}  # any file or folder
DIR = {"zsh": "_files -/"}  # folders only
TEXT = {"zsh": ""}  # words, names, months: nothing to complete (said on purpose, unlike forgetting)


def files(*exts: str) -> dict:
    """Files with one of these extensions, any case (folders still offered, to walk into)."""
    return {"zsh": f"_files -g '(#i)*.({'|'.join(exts)})'"}


def words(*items: str) -> dict:
    """A fixed list to pick from, where argparse `choices` would be too strict (the command checks itself)."""
    return {"zsh": f"({' '.join(items)})"}


def arg(parser: argparse.ArgumentParser, *names: str, complete: dict | str, pick=None, **kw) -> argparse.Action:
    """`parser.add_argument`, saying what Tab offers for the value. `pick` is a function giving the values there are
    to choose from (the project folders, the months ready to archive): Tab lists them, by running `tidy --pick`."""
    action = parser.add_argument(*names, **kw)
    action.complete = complete
    action.pick = pick
    if pick is not None:
        key = f"{pick.__module__}.{pick.__qualname__}"
        PICKS[key] = pick
        label = action.metavar or action.dest
        action.complete = {"zsh": f"_work_pick {key} {label}"}
    return action


# What `arg(pick=…)` registered, by the key the completion script asks `tidy --pick` for
PICKS: dict[str, Callable[[], list[str]]] = {}

# Runs the command itself for the values, so Tab always lists what is there now
PICK_ZSH = """
# _work_pick <compadd options…> <key> <label>: values to choose from, given by `<command> --pick <key>`;
# _arguments puts its compadd options (group, the description shown above the list) before the two words
_work_pick() {
  local key=$argv[-2] label=$argv[-1]
  # _arguments keeps positional arguments in line, independent of intervening flags.
  local -x TIDY_PICK_PATH="${(Q)line[1]}" TIDY_PICK_PROJECT="${(Q)opt_args[--project]}"
  local -x TIDY_PICK_FIRST="$TIDY_PICK_PATH"
  local -a items
  items=( ${(f)"$(%s --pick $key 2>/dev/null)"} )
  if [[ $label == 设备编号 ]]; then
    [[ -n $TIDY_PICK_PATH ]] || { _message -r "先在命令后填入照片目录"; return 1 }
    (( $#items )) || { _message -r "没有可选设备，请检查目录中的设备安装记录.xlsx 或先运行 device scan"; return 1 }
  fi
  if [[ $label == 选项 && -z $TIDY_PICK_FIRST ]]; then
    _message -r "请先选择待办编号"
    return 1
  fi
  (( $#items )) || { _message -r "$label：现在没有可选的"; return 1 }
  if [[ $items[1] == *$'\\t'* ]]; then
    local -a ids descriptions
    local item
    for item in "$items[@]"; do
      ids+=("${item%%$'\\t'*}")
      descriptions+=("${item/$'\\t'/  }")
    done
    compadd "${@[1,-3]}" -l -d descriptions -a ids
    return
  fi
  local -a suffix
  if [[ $label == 字段=值 ]]; then suffix=(-S ""); fi
  compadd "$suffix[@]" "${@[1,-3]}" -a items
}
"""


def pick(key: str) -> list[str]:
    """The values `arg(pick=…)` offers under this key; none for a key no parser registered."""
    fn = PICKS.get(key)
    return [str(v) for v in fn()] if fn else []


def _takes_value(a: argparse.Action) -> bool:
    return a.nargs != 0 and a.help != argparse.SUPPRESS and not isinstance(
        a, (argparse._HelpAction, argparse._VersionAction, argparse._SubParsersAction))


def actions(parser: argparse.ArgumentParser) -> Iterator[tuple[str, argparse.Action]]:
    """Every argument of the parser and its subcommands (aliases once), with the prog it belongs to."""
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            seen: set[int] = set()
            for sub in a.choices.values():
                if id(sub) not in seen:
                    seen.add(id(sub))
                    yield from actions(sub)
        elif _takes_value(a):
            yield parser.prog, a


def unmarked(parser: argparse.ArgumentParser) -> list[str]:
    """Arguments that take a value but say nothing about completing it."""
    return [f"{prog} {a.option_strings[0] if a.option_strings else a.dest}"
            for prog, a in actions(parser) if a.choices is None and getattr(a, "complete", None) is None]


def _word(name: str) -> str:
    """shtab's name for a command in its function names (its `wordify`)."""
    return re.sub(r"\W", "_", name)


def _commands(parser, prefix):
    """Replace shtab's alphabetical command lists with the groups used by -h."""
    from .hint import command_groups

    for a in parser._actions:
        if not isinstance(a, argparse._SubParsersAction):
            continue
        lines = ['  local ret=1']
        for title, names in command_groups(parser, a):
            entries = []
            for name in names:
                sub = a.choices[name]
                needed = [x.option_strings[-1] if x.option_strings else f"<{x.metavar or x.dest}>"
                          for x in sub._actions if x.required and not isinstance(x, argparse._SubParsersAction)
                          and x.nargs not in ("?", "*", "...") and x.help != argparse.SUPPRESS]
                mark = f"【必填】{' '.join(needed)}  " if needed else ""
                entries.extend([name, mark + (getattr(sub, "summary", "") or "")])
            lines.append(f"  _work_group {shlex.quote(title)} {shlex.join(entries)} && ret=0")
        lines.append('  return $ret')
        yield prefix, "\n".join(lines)
        for name, sub in a.choices.items():
            yield from _commands(sub, f"{prefix}_{_word(name)}")


# Shared option families in display order. Other flags retain their declaration order.
_CATEGORIES = {
    "项目信息": ("--type", "--city", "--manager", "--code", "--title"),
    "时间安排": ("--start", "--end", "--date"),
    "报销信息": ("--person", "--buyer-name", "--buyer-id"),
    "报销额度": ("--subsidy", "--large"),
    "识别与模型": ("--model", "--from-read", "--refresh"),
    "设备与字段": ("--device", "--set"),
    "项目与批次": ("--project", "--project-name", "--batch-name", "--company"),
    "文件与模板": ("--template", "--contract", "--output", "--to"),
    "导出范围": ("--ready", "--pending"),
    "保存方式": ("--new-version", "--overwrite"),
    "执行与帮助": ("--dry-run", "--yes", "--help"),
}


def _flags(parser):
    groups = {flag: name for name, flags in _CATEGORIES.items() for flag in flags}
    rank = {flag: i for i, flag in enumerate(groups)}
    actions = [a for a in parser._actions if a.option_strings and a.help != argparse.SUPPRESS]
    for a in sorted(actions, key=lambda a: rank.get(a.option_strings[-1], -1)):
        flag = a.option_strings[-1]
        short = a.option_strings[0] if len(a.option_strings) > 1 else ""
        desc = "显示用法" if isinstance(a, argparse._HelpAction) else a.help or ""
        yield from (flag, short, groups.get(flag, "常用选项"), desc,
                    "repeat" if isinstance(a, argparse._AppendAction) else "once")


def _requirements(parser: argparse.ArgumentParser) -> Iterator[str]:
    """Compile parser metadata into a zsh case tree. No command or validator runs on Tab."""
    subs = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
    if subs:
        yield 'case "$1" in'
        for name, sub in subs.choices.items():
            yield f"  {shlex.quote(name)}) shift"
            yield from _requirements(sub)
            yield "  ;;"
        yield "  *) return 0 ;;"
        yield "esac"
        return

    positional, required, values = [], [], []
    for a in parser._actions:
        if a.option_strings:
            if _takes_value(a):
                values.extend(a.option_strings)
            if a.required:
                required.append(a.option_strings[-1])
        elif a.nargs not in ("?", "*", "...") and a.help != argparse.SUPPRESS:
            positional.append(str(a.metavar or a.dest))
    if bypass := getattr(parser, "completion_unless", None):
        skip, extra = bypass
        yield f"bypass={shlex.quote(skip)}"
        positional = [a.metavar or a.dest for a in parser._actions if not a.option_strings]
        required.extend(extra)
    requires = getattr(parser, "completion_requires", ())
    rules = getattr(parser, "completion_rules", ())
    alternatives = getattr(parser, "completion_one_of", ())
    yield f"entries=({shlex.join(_flags(parser))})"
    for group in parser._mutually_exclusive_groups:
        flags = [a.option_strings[-1] for a in group._group_actions if a.option_strings]
        for flag in flags:
            for other in flags:
                if flag != other:
                    yield f"conflicts+=({shlex.join([flag, other])})"
    args = [a for a in parser._actions if not a.option_strings]
    # A free-text tail has no candidates of its own after the first word.
    # Keep offering actual repeatable choices (e.g. project names) via _arguments.
    if any(a.nargs in ("*", "...", "+") and getattr(a, "complete", None) != TEXT for a in args):
        yield "more=yes"
    elif any(a.nargs in ("?", "*", "...", "+") for a in args):
        yield f"capacity={len(args)}"
    for key, items in [("wanted", positional), ("required", required), ("values", values),
                       ("requires", requires), ("alternatives", alternatives), ("rules", [v for rule in rules for v in rule])]:
        if items:
            yield f"{key}=({shlex.join(items)})"


# Use only complete words before the cursor. Keep ordinary _arguments matches alongside the hint.
REMAINING = r"""
# Preserve the order of these lists in fzf-tab as well as in native zsh.
zstyle ':completion:*:work-ordered' sort false
_work_group() {
  local curcontext="${curcontext%:*}:work-ordered" title=$1
  shift
  local -a keys labels
  local display
  while (( $# >= 2 )); do
    keys+=("$1")
    display=$1
    (( $#display < 16 )) && display="${(r:16:)display}"
    labels+=("$display  $2")
    shift 2
  done
  (( $#keys )) || return 1
  compadd -V "$title" -X "$title" -l -d labels -a keys
}

_work_options() {
  local -a categories=('必填' '至少选一项') pairs
  local -aU titles
  local category key brief detail mark
  local -i n
  for (( n=1; n <= $#entries; n+=5 )); do
    key=$entries[n]
    brief=$entries[n+1]
    category=$entries[n+2]
    if [[ $entries[n+4] != repeat ]] && (( seen[(Ie)$key] || seen[(Ie)$brief] )); then continue; fi
    (( blocked[(Ie)$key] )) && continue
    mark=''
    if (( required[(Ie)$key] && ! seen[(Ie)$key] )); then
      category=必填
      mark='【必填】'
    elif (( alternatives[(Ie)$key] )); then
      category=至少选一项
      mark='【至少选一项】'
    fi
    categories+=("$category")
    detail="$mark${entries[n+3]}"
    [[ -n $brief ]] && detail+="  ($brief)"
    pairs+=("$category" "$key" "$detail")
  done
  titles=("$categories[@]")
  local -a matches
  for category in "$titles[@]"; do
    matches=()
    for (( n=1; n <= $#pairs; n+=3 )); do
      [[ $pairs[n] == "$category" ]] && matches+=("$pairs[n+1]" "$pairs[n+2]")
    done
    if (( $#matches )); then _work_group "$category" "$matches[@]" && _work_handled=1; fi
  done
  return 0
}

_work_remaining() {
  local -a entries conflicts blocked
  local more='' capacity=0
  local -a wanted required values requires alternatives rules given seen missing
  local token flag waiting='' literal='' bypass=''
  %s
  for token in "$@"; do
    if [[ -n $waiting ]]; then
      waiting=''
    elif [[ -n $literal || $token != -* ]]; then
      given+=("$token")
    elif [[ $token == -- ]]; then
      literal=yes
    else
      flag=${token%%=*}
      seen+=("$flag")
      if [[ $token != *=* ]] && (( values[(Ie)$flag] )); then waiting=$flag; fi
    fi
  done
  if [[ -n $bypass ]] && (( seen[(Ie)$bypass] )); then return 0; fi
  [[ -n $waiting ]] && missing+=("$waiting 的值")
  local i
  for (( i=$#given+1; i <= $#wanted; i++ )); do missing+=("<$wanted[i]>"); done
  if (( $#requires && seen[(Ie)$requires[1]] )); then
    required+=("$requires[2]")
    alternatives=()
  fi
  for flag in "$required[@]"; do
    (( seen[(Ie)$flag] )) || missing+=("$flag")
  done
  for (( i=1; i <= $#conflicts; i+=2 )); do
    if (( seen[(Ie)$conflicts[i]] )); then blocked+=("$conflicts[i+1]"); fi
  done
  for (( i=1; i <= $#rules; i+=3 )); do
    flag=$rules[i+1]
    (( $#given == $#wanted )) || continue
    if [[ $given[-1] != $rules[i] ]]; then
      blocked+=("$flag")
    elif (( ! seen[(Ie)$flag] )); then
      required+=("$flag")
      missing+=("$flag <$rules[i+2]>")
    fi
  done
  for flag in "$alternatives[@]"; do
    if (( seen[(Ie)$flag] )); then alternatives=(); break; fi
  done
  (( $#alternatives )) && missing+=("${(j: 或 :)alternatives}")
  # Do not let an automatic common prefix hide missing inputs on the first Tab.
  if [[ -z $PREFIX && -z $waiting ]] && (( $#missing && $#given >= $#wanted )); then
    compstate[insert]=''
  fi
  if (( $#missing )) && [[ $PREFIX == (|-|--) ]]; then _message -r "还需 ${(j:  :)missing}"; fi
  if [[ -n ${_work_handled-} && -z $waiting && -z $literal && $CURRENT == $#words &&
        ( $PREFIX == -* || ( -z $PREFIX && -z $more && $#given -ge $capacity && $#given -ge $#wanted ) ) ]]; then
    _work_options
    if (( _work_handled )) && [[ $PREFIX == (|-|--) ]]; then compstate[insert]=''; fi
  fi
  return 0
}
"""


def zsh(parser: argparse.ArgumentParser) -> str:
    """The zsh script. Aliases (`点位` for `points`) still complete their arguments but are not offered as
    subcommands of their own, so Tab lists each subcommand once; the commands launchd runs are not offered."""
    import shtab

    preamble = PICK_ZSH % parser.prog + REMAINING.replace("%s", "\n  ".join(_requirements(parser)))
    script = shtab.complete(parser, "zsh", preamble=preamble)
    start = f"_shtab_{_word(parser.prog)}() {{\n"
    hook = """  local _work_handled=0
  if (( CURRENT > 2 )); then
    _work_remaining "${(@)words[2,CURRENT-1]}"
    (( _work_handled )) && return 0
  fi
"""
    script = script.replace(start, start + hook, 1)
    for prefix, body in _commands(parser, _word(f"_shtab_{parser.prog}")):
        head = f"{prefix}_commands() {{\n"
        if head in script:
            start = script.index(head) + len(head)
            end = script.index("\n}", start)
            script = script[:start] + body + script[end:]
    # shtab escapes every punctuation mark in the help; zsh needs it only for ASCII ones and shows `\，` as it is
    script = re.sub(r"\\([^\x00-\x7f])", r"\1", script)
    script = script.replace("(codex claude ollama none)", r"((codex\\:OpenAI claude\\:Anthropic ollama\\:本机模型 none\\:跳过起草))")
    return script.replace("show this help message and exit", "显示用法")
