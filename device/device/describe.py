"""给 can 读的自我说明：--describe 每行一件登记的事，--describe-commands 给出命令树，--print-completion 输出 zsh 补全。
_complete 给补全脚本动态取设备、照片和项目。安装到 PATH 后 can 才看得到。"""
from __future__ import annotations

import argparse
from . import usage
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
# 命令 → (会改什么, 能不能用 device undo 撤销, 示例)。改什么：read 只读，new 新建文件，move 移动，rewrite 改写已有文件
PLATFORM = {
    "platform export": ("new,rewrite", True, ["device platform export ~/Work/甲公司/01_客户项目/广州_滨江大楼/安装照片 -n",
                                              "device platform export 滨江大楼 --from list --ready -o ~/Desktop/入库表.xlsx"]),
    "platform import": ("new,rewrite", True, ["device platform import ~/Desktop/安装照片 --all-success",
                                              "device platform import ~/Desktop/入库表.xlsx --project 滨江大楼 --result ~/Desktop/平台结果.xlsx -n"]),
    "platform points": ("new", True, ["device platform points --list",
                                      "device platform points ~/Desktop/点位表.xls ~/Desktop/点位导入模版.xlsx --host 海湾-GST5000H -n"]),
}
LEDGER = {
    "ledger export": ("new", True, ["device ledger export -o ~/Desktop/设备汇总.xlsx", "device ledger export --company 甲公司 -y"]),
    "ledger collect": ("new", True, ["device ledger collect -n", "device ledger collect --company 甲公司 -y"]),
    "ledger split": ("new,rewrite", True, ["device ledger split --company 甲公司 -n"]),
}
ABOUT = {
    "": ("read", False, ["device", "device list --view 待入库", "device scan ~/Desktop/安装照片 --project ~/Work/甲公司/01_客户项目/广州_滨江大楼 -n",
                         "device accept 滨江大楼 --style 安装"]),
    "scan": ("new,rewrite", True, ["device scan ~/Desktop/安装照片 -n", "device scan ~/Desktop/安装照片 --model local --batch-name 一期"]),
    "edit": ("rewrite", True, ["device edit 滨江大楼 --in 清单 --device SB-7K2M9QXA --set 安装位置=展厅", "device edit ~/Desktop/安装照片 --set 品牌=海湾 -n"]),
    "install": ("rewrite", True, ["device install 滨江大楼 SB-7K2M9QXA 安装 --location 一层走廊", "device install 滨江大楼 '序列号 SN001' 移机 --location 二层机房 -n"]),
    "platform": ("new,rewrite", True, [example for _, _, examples in PLATFORM.values() for example in examples]),
    "list": ("read", False, ["device list", "device list 滨江大楼 --view 待验收", "device list --ident 'SN SN001' --json"]),
    "show": ("read", False, ["device show SB-7K2M9QXA", "device show '序列号 SN001' --project 滨江大楼"]),
    "add": ("new,rewrite", True, ["device add 滨江大楼 --set 设备类型=烟感 --set 设备序列号=SN001", "device add 滨江大楼 --kind 材料 --set 名称=RVV2*1.0 --set 数量=100 -y"]),
    "point": ("new,rewrite", True, ["device point 滨江大楼", "device point 滨江大楼 add P-01 --set 点位名称=一层走廊", "device point 滨江大楼 link P-01 --device SB-7K2M9QXA -n"]),
    "ledger": ("new,rewrite", True, [example for _, _, examples in LEDGER.values() for example in examples]),
    "adopt": ("new,move,rewrite", True, ["device adopt", "device adopt 滨江大楼 -n", "device adopt --all -y"]),
    "accept": ("new,rewrite", True, ["device accept 滨江大楼 --style 安装 --pending -n", "device accept 滨江大楼 --confirm-date 2026-12-20"]),
    "service": ("rewrite", True, ["device service 滨江大楼 SB-7K2M9QXA 维修 --note 误报", "device service 滨江大楼 SB-7K2M9QXA 更换 --set 设备序列号=SN002 -n"]),
    "backup": ("new,rewrite", True, ["device backup 滨江大楼", "device backup 滨江大楼 --list", "device backup 滨江大楼 config SB-7K2M9QXA --file vault:网络/交换机 -n"]),
    "check": ("read", False, ["device check", "device check 滨江大楼 --json"]),
    "config": ("new,rewrite", True, ["device config", "device config --set 根目录=~/Work", "device config 滨江大楼 --set 平台项目=滨江大楼 -n"]),
    "history": ("read", False, ["device history", "device history 滨江大楼 --limit 5 --steps"]),
    "undo": ("move,rewrite", False, ["device undo -n", "device undo 20261219-101500"]),
    **PLATFORM, **LEDGER,
}


ABOUT.update({key: ("read", False, examples) for key, examples in usage.EXAMPLES.items()})


def shown(name: str) -> str:
    """-h 里的示例一节。"""
    return "示例\n" + "\n".join(f"  {x}" for x in ABOUT[name][2])


def tasks() -> list[dict]:
    here = Path(__file__)
    source = "~/" + str(here.relative_to(Path.home())) if here.is_relative_to(Path.home()) else str(here)
    return [{"group": "设备", "task": t, "how": "run", "run": run, "keywords": k, **({"then": then} if then else {}), "source": f"{source}:{n}"}
            for n, (t, run, k, then) in enumerate(TASKS, 13)]


def _sub(top):
    return next(x for x in top._actions if isinstance(x, argparse._SubParsersAction))


def commands(top: argparse.ArgumentParser) -> dict:
    sub = _sub(top)
    help_of = {c.dest: c.help for c in sub._choices_actions}
    out = [_node("device", "", top.description.partition("\n")[0], top, "device")]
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
                out.append(node)
    return {"version": 1, "commands": out, "moved": MOVED}


def _node(path, parent, desc, p, usage) -> dict:
    options = [{"flag": x.option_strings[0] if x.option_strings else "", "value": "" if x.nargs == 0 else str(x.metavar or x.dest),
                "required": x.required, "type": "str", "default": None, "choices": list(x.choices or []), "desc": x.help or ""}
               for x in p._actions if not isinstance(x, (argparse._HelpAction, argparse._SubParsersAction))]
    effect, undo, examples = ABOUT[path.partition(" ")[2]]
    return {"path": path, "parent": parent, "usage": usage, "desc": desc, "help": p.format_help(), "options": options, "examples": examples,
            "effect": effect, "undo": undo}


def q(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def esc(text: str) -> str:
    return re.sub(r"([\[\]:\\])", r"\\\1", text)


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
    """completions/_device：命令、选项和每个固定词都带说明，与 -h 同源；设备、照片按当前目录动态取。"""
    from . import cli

    sub = _sub(top)

    def words(name, table):
        return f"  local -a {name}=( {' '.join(q(f'{k}:{v}') for k, v in table.items())} )"

    def offer(table):
        return "((" + " ".join(f"{esc(k)}\\:{q(v)}" for k, v in table.items()) + "))"

    def values(x):
        if x.dest == "topic":
            return offer(usage.TOPICS)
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
        if x.dest in ("项目", "projects", "目录", "目标", "project"):
            return "_device_projects"
        if x.dest in ("项目", "projects", "目录", "目标", "project", "来源", "root"):
            return "_files -/"
        return "_files" if x.type is Path or x.metavar in ("文件", "模板文件", "合同文件", "结果表", "清单") else " "

    out = ["#compdef device", "# 由 device --print-completion 生成，不要手改；改了命令后重新生成（tests 会核对）", "",
           "_device_fields() {", words("fields", cli.FIELD)]
    for field, table in cli.VALUES.items():
        if field in cli.FIELD:
            out += [words("found", table), f"  if compset -P {q(field + '=')}; then _describe -t values {q(field)} found; return; fi"]
    out += ["  if compset -P '*='; then _message 值; return; fi", "  _describe -t fields 字段 fields -S '='", "}",
            "_device_keys() {", words("found", {**cli.rules.SETTINGS, **cli.rules.PREFIXES}),
            words("channels", cli.CHANNEL), "  if compset -P '读图渠道='; then _describe -t values 渠道 channels; return; fi",
            "  if compset -P '(根目录|模板)='; then _files; return; fi",
            "  if compset -P '*='; then _message 值; return; fi", "  _describe -t keys 键 found -S '='", "}",
            "# 设备和照片按命令行里第一个目录动态取（device _complete 只读，不改文件）",
            "_device_projects() {", '  local -a names; names=(${(f)"$(command device _complete projects "$device_root" "$cmd" 2>/dev/null)"})',
            "  compadd -a names", "  _files -/", "}",
            "_device_where() { local w; for w in ${words[2,-1]}; do [[ $w != -* && $w != $device_root ]] && { print -r -- $w; return; }; done }",
            "_device_devices() {", "  local -a found; found=( ${(f)\"$(command device _complete devices \"$(_device_where)\" \"$device_root\" 2>/dev/null)\"} )",
            "  _describe -t devices 设备 found", "}",
            "_device_photos() {", "  local -a found; found=( ${(f)\"$(command device _complete photos \"$(_device_where)\" 2>/dev/null)\"} )",
            "  _describe -t photos 照片 found", "}", "",
            "_device() {", '  local device_root="" i', '  for (( i=2; i<CURRENT; i++ )); do [[ $words[i] == --root ]] && device_root=$words[i+1]; done', "  if (( CURRENT == 2 )); then", "    local ret=1", *grouped(cli.GROUPS, {c.dest: c.help for c in sub._choices_actions}, q),
            "    [[ $PREFIX == -* ]] && _arguments " + " ".join(q(f"{o}[{esc(x.help)}]" + ("" if x.nargs == 0 else f":{esc(x.metavar)}:_files -/"))
                                                               for x in top._actions for o in x.option_strings) + " && ret=0",
            "    return ret", "  fi", "  local cmd=$words[2]", "  shift words; (( CURRENT-- ))", "  case $cmd in"]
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

    if args[:1] == ["projects"]:
        from collections import Counter
        from . import company, rules
        root = rules.root(args[1] if len(args) > 1 else "")
        if root and root.is_dir():
            paths = company.all_projects(root)
            counts = Counter(p.name for p in paths)
            for p in paths:
                value = p.name if args[2:3] != ["show"] and counts[p.name] == 1 and not Path(p.name).exists() else str(p)
                if value.isprintable():
                    print(value)
        return 0
    if len(args) < 2 or not args[1]:
        return 0
    kind, folder = args[0], Path(args[1]).expanduser()
    try:
        if kind == "devices" and not folder.is_dir():
            from argparse import Namespace
            from . import ui
            folder = ui.locate(Namespace(root=args[2] if len(args) > 2 else None), args[1])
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
    elif flag.startswith("--print-completion"):
        sys.stdout.write(completion(top))
    else:
        print(json.dumps(commands(top), ensure_ascii=False))
