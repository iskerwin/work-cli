"""给 can 读的自我说明：--describe 每行一件登记的事，--describe-commands 给出命令树，--print-completion 输出 zsh 补全。
_complete 给补全脚本动态取设备、照片和项目。安装到 PATH 后 can 才看得到。"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

TASKS = [
    ("识别安装照片，生成设备安装记录", "device scan <照片目录>", ["安装照片", "读照片", "铭牌", "水印", "识别"], "核对后 device platform export <照片目录>"),
    ("生成消防平台设备批量入库表", "device platform export <照片目录或项目>", ["入库表", "批量入库", "平台", "IMEI"], "上传后 device platform import <来源> --all-success"),
    ("按平台结果登记入库，写进项目设备清单", "device platform import <照片目录>", ["入库结果", "回填", "登记", "项目设备清单"], ""),
    ("消防主机点位表转平台点位导入表", "device platform points <点位表> <模版> --host <规则>", ["点位表", "回路点位", "海湾", "三江", "主机"], ""),
    ("列出、筛选设备", "device list", ["设备清单", "待入库", "待验收", "维修中"], ""),
    ("查看设备详情、照片和履历", "device show <设备>", ["设备详情", "履历", "IMEI"], ""),
    ("登记设备、批量设备、材料、点位或合同项", "device add <项目>", ["登记设备", "材料", "合同清单", "交接记录"], ""),
    ("修改设备字段或照片关联", "device edit <目录>", ["补充", "改位置", "照片关联", "消歧"], ""),
    ("登记安装、移机、拆除", "device install <项目> <设备> <动作>", ["安装", "移机", "拆除", "点位"], ""),
    ("登记维修、送修、更换、回收、质保、报废", "device service <项目> <设备> <动作>", ["维修", "更换", "报废", "质保"], ""),
    ("生成验收单，登记签收日期", "device accept <项目>", ["验收单", "验收", "签收", "合同核对"], "签收后 device accept <项目> --confirm-date <日期>"),
    ("检查设备清单和跨项目标识冲突，重建索引", "device check", ["检查", "冲突", "索引"], ""),
    ("汇总设备，更新公司台账", "device ledger", ["台账", "汇总", "拆分"], "进台账：device ledger collect"),
    ("接管旧清单、安装记录和台账", "device adopt [项目]", ["接管", "迁移", "旧清单"], ""),
    ("撤销设备操作", "device undo [编号]", ["撤销", "回退", "历史"], ""),
]
MOVED = {"device batch": "device platform export", "device import": "device platform import", "device collect": "device ledger collect",
         "device split": "device ledger split", "device change": "device service", "device points": "device platform points",
         "device status": "device list"}
READS = ("list", "show", "check", "history")


def tasks() -> list[dict]:
    here = Path(__file__)
    source = "~/" + str(here.relative_to(Path.home())) if here.is_relative_to(Path.home()) else str(here)
    return [{"group": "设备", "task": t, "how": "run", "run": run, "keywords": k, **({"then": then} if then else {}), "source": f"{source}:12"}
            for t, run, k, then in TASKS]


def _sub(top):
    return next(x for x in top._actions if isinstance(x, argparse._SubParsersAction))


def commands(top: argparse.ArgumentParser) -> dict:
    sub = _sub(top)
    help_of = {c.dest: c.help for c in sub._choices_actions}
    out = [_node("device", "", top.description, top, "device")]
    for name, p in sub.choices.items():
        marks = [f"[{x.metavar or x.dest}]" if x.nargs in ("?", "*") else f"<{x.metavar or x.dest}>" for x in p._actions if not x.option_strings]
        out.append(_node(f"device {name}", "device", help_of[name], p, " ".join([f"device {name}", *marks])))
        # 动作是第一个参数的（platform export、ledger collect）：每个动作也算一个子命令。point、backup 的动作在项目之后，
        # 按 can 的规则（插入到第一个占位符为止）写不成子命令，留在命令本身的说明里
        action = p._actions and next((x for x in p._actions if x.dest == '动作' and getattr(x, 'words', None)), None)
        positional = [x for x in p._actions if not x.option_strings]
        if action and positional and positional[0] is action:
            rest = marks[1:]
            for word, desc in action.words.items():
                node = _node(f"device {name} {word}", f"device {name}", desc, p, ' '.join([f'device {name} {word}', *rest]))
                node['options'] = [o for o in node['options'] if not (o['flag'] == '' and o['value'] == action.metavar)]
                out.append({**node, 'help': ''})
    return {"version": 1, "commands": out, "moved": MOVED}


def _node(path, parent, desc, p, usage) -> dict:
    options = [{"flag": x.option_strings[0] if x.option_strings else "", "value": "" if x.nargs == 0 else str(x.metavar or x.dest),
                "required": x.required, "type": "str", "default": None, "choices": list(x.choices or []), "desc": x.help or ""}
               for x in p._actions if not isinstance(x, (argparse._HelpAction, argparse._SubParsersAction))]
    name = path.rpartition(" ")[2]
    return {"path": path, "parent": parent, "usage": usage, "desc": desc, "help": p.format_help(), "options": options, "examples": [],
            "effect": "read" if name in READS or not parent else "write", "undo": name not in (*READS, "undo") and bool(parent)}


def q(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def esc(text: str) -> str:
    return re.sub(r"([\[\]:\\])", r"\\\1", text)


def completion(top: argparse.ArgumentParser) -> str:
    """completions/_device：命令、选项和每个固定词都带说明，与 -h 同源；设备、照片按当前目录动态取。"""
    from . import cli, listbook as lb

    sub = _sub(top)

    def words(name, table):
        return f"  local -a {name}=( {' '.join(q(f'{k}:{v}') for k, v in table.items())} )"

    def offer(table):
        return "((" + " ".join(f"{esc(k)}\\:{q(v)}" for k, v in table.items()) + "))"

    def values(x):
        if getattr(x, "fields", None):
            return "_device_fields"
        if getattr(x, "keys", None):
            return "_device_keys"
        if x.dest in ("device", "link", "unlink", "replacement", "设备"):
            return "_device_devices"
        if x.dest == "photo":
            return "_device_photos"
        table = getattr(x, "words", None)
        if table:
            return offer(table)
        if x.dest in ("项目", "projects", "目录", "目标", "project", "来源", "root"):
            return "_files -/"
        return "_files" if x.type is Path or x.metavar in ("文件", "模板文件", "合同文件", "结果表", "清单") else " "

    out = ["#compdef device", "# 由 device --print-completion 生成，不要手改；改了命令后重新生成（tests 会核对）", "",
           "_device_fields() {", words("fields", cli.FIELD)]
    for field, table in lb.CHOICES.items():
        if field in cli.FIELD:
            out += [words("found", table), f"  if compset -P {q(field + '=')}; then _describe -t values {q(field)} found; return; fi"]
    out += ["  if compset -P '*='; then _message 值; return; fi", "  _describe -t fields 字段 fields -S '='", "}",
            "_device_keys() {", words("found", {**cli.rules.SETTINGS, **cli.rules.PREFIXES}),
            words("channels", cli.CHANNEL), "  if compset -P '读图渠道='; then _describe -t values 渠道 channels; return; fi",
            "  if compset -P '(根目录|模板)='; then _files; return; fi",
            "  if compset -P '*='; then _message 值; return; fi", "  _describe -t keys 键 found -S '='", "}",
            "# 设备和照片按命令行里第一个目录动态取（device _complete 只读，不改文件）",
            "_device_where() { local w; for w in ${words[2,-1]}; do [[ $w != -* && -d ${~w} ]] && { print -r -- ${~w}; return; }; done }",
            "_device_devices() {", "  local -a found; found=( ${(f)\"$(command device _complete devices \"$(_device_where)\" 2>/dev/null)\"} )",
            "  _describe -t devices 设备 found", "}",
            "_device_photos() {", "  local -a found; found=( ${(f)\"$(command device _complete photos \"$(_device_where)\" 2>/dev/null)\"} )",
            "  _describe -t photos 照片 found", "}", "",
            "_device() {", "  local -a commands=("]
    out += [f"    {q(f'{c.dest}:{c.help}')}" for c in sub._choices_actions]
    out += ["  )", "  if (( CURRENT == 2 )); then", "    _describe -t commands 命令 commands",
            "    [[ $PREFIX == -* ]] && _arguments " + " ".join(q(f"{o}[{esc(x.help)}]" + ("" if x.nargs == 0 else f":{esc(x.metavar)}:_files -/"))
                                                               for x in top._actions for o in x.option_strings),
            "    return", "  fi", "  local cmd=$words[2]", "  shift words; (( CURRENT-- ))", "  case $cmd in"]
    for name, p in sub.choices.items():
        specs = []
        for x in p._actions:
            meta = esc(x.metavar or x.dest)
            tail = "" if x.nargs == 0 else f":{meta}:{values(x)}"
            if x.option_strings:
                star = "*" if isinstance(x, argparse._AppendAction) else f"({' '.join(x.option_strings)})"
                specs += [q(f"{star}{o}[{esc(x.help or '')}]{tail}") for o in x.option_strings]
            else:
                specs.append(q({"*": "*", "?": ":"}.get(x.nargs, "") + tail))
        out += [f"    {name}) _arguments -s " + " \\\n      ".join(specs) + " ;;"]
    return "\n".join([*out, "  esac", "}", "", "if [[ ${funcstack[1]-} == _device ]]; then", '  _device "$@"', "else",
                      "  compdef _device device", "fi", ""])


def complete(args: list[str]) -> int:
    """device _complete devices|photos <目录>：每行 值:说明，给补全用；出错时安静地什么都不给。"""
    from . import listbook as lb, photos, records as rec

    if len(args) < 2 or not args[1]:
        return 0
    kind, folder = args[0], Path(args[1]).expanduser()
    try:
        if kind == "devices" and ((folder / rec.NAME).is_file()):
            for line in rec.choices(folder):
                v, _, d = line.partition("\t")
                print(f"{v.replace(':', chr(92) + ':')}:{d}")
        elif kind == "devices" and (path := lb.the_list(folder.resolve())):
            book = lb.ListBook.open(folder.resolve(), path, create=False)
            for d in book.devices():
                print(f"{d['设备编号']}:{d.get('设备类型') or ''} {d.get('IMEI码') or d.get('设备序列号') or ''} {d.get('安装位置') or ''}".rstrip())
        elif kind == "photos":
            for p in photos.photos(folder):
                print(f"{p.name.replace(':', chr(92) + ':')}:照片")
    except Exception:  # 补全不能因为一份坏表格报错打断输入
        return 0
    return 0


def emit(flag: str, top: argparse.ArgumentParser) -> None:
    if flag == "--describe":
        for t in tasks():
            print(json.dumps(t, ensure_ascii=False))
    elif flag == "--print-completion":
        sys.stdout.write(completion(top))
    else:
        print(json.dumps(commands(top), ensure_ascii=False))
