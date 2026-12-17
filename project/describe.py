"""给 can 读的自我说明：--describe 每行一件登记的事，--describe-commands 给出命令树。安装到 PATH 后才起作用。"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

TASKS = [
    ("浏览、筛选客户项目，查看待处理事项", "project", ["项目管理", "客户项目", "待处理", "进行中", "已归档"], ""),
    ("新建客户项目", "project new <城市_项目名>", ["新建项目", "建项目", "开项目", "立项"], "成交后 project edit <项目> --status 待实施 正式立项"),
    ("接管已有的项目文件夹", "project adopt [项目]", ["历史项目", "旧项目", "接管", "迁移"], "确认推测的字段：project edit <项目> --confirm all"),
    ("修改项目状态和资料，重命名项目", "project edit <项目>", ["项目改名", "改状态", "竣工", "暂停", "简单", "标准"], ""),
    ("检查项目缺失资料、逾期和待确认", "project check [项目]", ["项目缺什么资料", "逾期", "必备资料", "失效链接"], ""),
    ("将文件归档到项目，旧版移入历史版本", "project add <项目> <文件>", ["交付文件", "归档", "版本", "设备清单"], ""),
    ("导出和回填项目进度 Excel", "project progress <项目> export", ["导出进度", "进度表", "任务", "回填", "Excel"], "同事填好后 project progress <项目> import <表.xlsx>"),
    ("导出项目汇总，更新公司台账", "project list --export", ["项目汇总", "台账", "项目表", "Excel"], "台账：project list --ledger <台账.xlsx>"),
    ("升级项目的资料模板", "project config --upgrade", ["模板", "资料要求", "资料标准"], ""),
    ("撤销项目操作", "project undo [编号]", ["撤销", "回退", "历史"], ""),
]
# desk 旧命令 → 现在的写法；can 用它换掉还没更新的登记
MOVED = {"project standard": "project config", "project rename": "project edit", "project deliver": "project add",
         "project close": "project edit", "project shelve": "project edit", "project register": "project list",
         "project fix": "project adopt", "project progress export": "project progress", "project progress import": "project progress",
         "project progress new": "project progress"}
READS = ("list", "show", "check", "open", "history")


def tasks() -> list[dict]:
    source = "~/" + str(Path(__file__).relative_to(Path.home())) if Path(__file__).is_relative_to(Path.home()) else __file__
    return [{"group": "项目", "task": t, "how": "run", "run": run, "keywords": k, **({"then": then} if then else {}), "source": f"{source}:10"}
            for t, run, k, then in TASKS]


def commands(top: argparse.ArgumentParser) -> dict:
    sub = next(x for x in top._actions if isinstance(x, argparse._SubParsersAction))
    help_of = {c.dest: c.help for c in sub._choices_actions}
    out = [_node("project", "", "管理客户项目的资料、进度和状态", top, "project")]
    for name, p in sub.choices.items():
        marks = [f"[{x.metavar}]" if x.nargs in ("?", "*") else f"<{x.metavar}>" for x in p._actions if not x.option_strings]
        out.append(_node(f"project {name}", "project", help_of[name], p, " ".join([f"project {name}", *marks])))
    return {"version": 1, "commands": out, "moved": MOVED}


def _node(path: str, parent: str, desc: str, p: argparse.ArgumentParser, usage: str) -> dict:
    options = [{"flag": x.option_strings[0] if x.option_strings else "", "value": "" if x.nargs == 0 else str(x.metavar or x.dest),
                "required": x.required, "type": "str", "default": None, "choices": list(x.choices or []), "desc": x.help or ""}
               for x in p._actions if not isinstance(x, (argparse._HelpAction, argparse._SubParsersAction))]
    name = path.rpartition(" ")[2]
    return {"path": path, "parent": parent, "usage": usage, "desc": desc, "help": p.format_help(), "options": options, "examples": [],
            "effect": "read" if name in READS or not parent else "write", "undo": name not in (*READS, "undo") and bool(parent)}


def completion(top: argparse.ArgumentParser) -> str:
    """completions/_project 的内容：命令、选项和每个固定词都带说明，说明与 -h 同源。"""
    from . import cli

    sub = next(x for x in top._actions if isinstance(x, argparse._SubParsersAction))

    def q(text: str) -> str:
        return "'" + text.replace("'", "'\\''") + "'"

    def esc(text: str) -> str:
        return re.sub(r"([\[\]:\\])", r"\\\1", text)

    def words(name: str, table: dict[str, str]) -> str:
        return f"  local -a {name}=( {' '.join(q(f'{k}:{v}') for k, v in table.items())} )"

    def offer(table: dict[str, str]) -> str:
        return "((" + " ".join(f"{k}\\:{q(v)}" for k, v in table.items()) + "))"

    def values(command: str, x: argparse.Action) -> str:
        special = {("config", "set"): "_project_keys", ("progress", "args"): "_project_item", ("progress", "map"): "_project_map"}
        if f := special.get((command, x.dest)) or {"set": "_project_fields", "material": "_project_setting", "resolve": "_project_side",
                                                   "add_material": "_project_need", "systems": "_project_systems"}.get(x.dest):
            return f
        table = getattr(x, "words", None) or next(iter(getattr(x, "notes", {}).values()), None)
        return offer(table) if table else "_files" if x.metavar in ("文件", "台账", "目录") else " "

    out = ["#compdef project", "# 由 project --print-completion 生成，不要手改；改了命令后重新生成（tests 会核对）", "",
           "# 字段=值：先补字段，等号后面补该字段的固定词", "_project_fields() {", words("fields", cli.FIELD)]
    for n, (field, table) in enumerate(cli.VALUES.items()):
        out += [words("found", table), f"  if compset -P {q(field + '=')}; then"]
        out += ["    compset -P '*[,，、]'"] if field == "子系统" else []
        out += [f"    _describe -t values {q(field)} found; return", "  fi"]
    out += ["  if compset -P '*='; then _message 值; return; fi", "  _describe -t fields 字段 fields -S '='", "}"]
    for name, what, table in (("_project_keys", "配置项", cli.SETTING_KEY),):
        out += [f"{name}() {{", words("found", table), "  if compset -P '(根目录|导出目录|关联目录)='; then _files -/; return; fi",
                "  if compset -P '*='; then _message 值; return; fi", f"  _describe -t keys {what} found -S '='", "}"]
    for name, what, table in (("_project_setting", "设置", cli.SETTING), ("_project_side", "一边", cli.SIDE), ("_project_map", "字段", {"编号": "任务编号", **cli.ITEM})):
        out += [f"{name}() {{", words("found", table), "  if compset -P '*='; then "
                f"_describe -t values {what} found; else _message '名称={what}'; fi", "}"]
    out += ["_project_need() {", words("phases", cli.PHASE), words("needs", cli.NEED),
            "  if compset -P '*:*:'; then _describe -t needs 要求 needs", "  elif compset -P '*:'; then _describe -t phases 阶段 phases -S ':'",
            "  else _message '名称:阶段:要求'; fi", "}",
            "_project_systems() {", words("found", cli.SYSTEM), "  compset -P '*[,，、]'", "  _describe -t systems 子系统 found", "}",
            "_project_item() {", words("modes", cli.PROGRESS_MODE), words("items", cli.ITEM),
            "  case ${words[(r)(show|mode|set|remove|export|import|link)]-} in", "    mode) _describe -t modes 模式 modes ;;",
            "    set) if [[ $words[CURRENT-1] == set ]]; then _message '编号或名称'", "         elif compset -P '*='; then _message 值",
            "         else _describe -t fields 字段 items -S '='; fi ;;", "    import) _files -g '*.xls[xm](-.)' ;;", "    *) _message 内容 ;;", "  esac", "}", "",
            "_project() {", "  local -a commands=("]
    out += [f"    {q(f'{c.dest}:{c.help}')}" for c in sub._choices_actions]
    out += ["  )", "  if (( CURRENT == 2 )); then", "    _describe -t commands 命令 commands",
            "    [[ $PREFIX == -* ]] && _arguments " + " ".join(q(f"{o}[{esc(x.help)}]" + ("" if x.nargs == 0 else f":{x.metavar}:_files -/"))
                                                               for x in top._actions for o in x.option_strings),
            "    return", "  fi", "  local cmd=$words[2]", "  shift words; (( CURRENT-- ))", "  case $cmd in"]
    for name, p in sub.choices.items():
        specs = []
        for x in p._actions:
            tail = "" if x.nargs == 0 else f":{esc(x.metavar)}:{values(name, x)}"
            if x.option_strings:
                star = "*" if isinstance(x, argparse._AppendAction) else f"({' '.join(x.option_strings)})"
                tail = ":" + tail if x.nargs == "?" else tail
                specs += [q(f"{star}{o}[{esc(x.help)}]{tail}") for o in x.option_strings]
            else:
                specs.append(q({"*": "*", "?": ":"}.get(x.nargs, "") + tail))
        out += [f"    {name}) _arguments -s " + " \\\n      ".join(specs) + " ;;"]
    # 自动加载的第一次调用也要给出结果，直接 source 时则登记补全
    return "\n".join([*out, "  esac", "}", "", "if [[ ${funcstack[1]-} == _project ]]; then", '  _project "$@"', "else",
                      "  compdef _project project", "fi"])


def emit(flag: str, top: argparse.ArgumentParser) -> None:
    if flag == "--describe":
        for t in tasks():
            print(json.dumps(t, ensure_ascii=False))
    elif flag == "--print-completion":
        print(completion(top))
    else:
        print(json.dumps(commands(top), ensure_ascii=False))
