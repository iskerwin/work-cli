"""给 can 读的自我说明：--describe 每行一件登记的事，--describe-commands 给出命令树，--print-completion 生成补全。说明都和 -h 同源。"""
from __future__ import annotations

import argparse

from . import catalog, usage

TASKS = [
    ("搜索公司和共享的技术资料", "kb find <内容>", ["知识库", "找资料", "搜索", "说明书", "手册", "怎么接线", "为什么离线"], "打开原件：kb open <标识>"),
    ("记一条笔记，或把文件收进知识库", "kb add <内容>", ["速记", "笔记", "收录", "归档", "待整理"], "分类和写摘要：kb ai <标识>"),
    ("新建产品档案、故障案例和安装调试指南", "kb new <类型> <标题>", ["产品档案", "品牌型号", "故障案例", "安装指南", "调试", "网络配置", "施工经验"], "关联：kb link <条目> <关系> <对方>"),
    ("登记产品停产、替代和配套关系", "kb link <条目> <关系> <对方>", ["停产", "替代", "兼容", "配套", "升级"], ""),
    ("保存笔记和资料的新版本，比较和回退", "kb version <条目>", ["版本", "升版", "对比", "回退", "变更说明"], ""),
    ("导出脱敏后的资料文字", "kb export <条目>", ["脱敏", "外发", "导出"], ""),
    ("更新知识库索引和项目库页面，修复版本链接", "kb refresh", ["知识库", "项目库", "资料索引", "报价速览", "智慧消防", "断链", "扫描"], ""),
    ("检查知识库的问题、重复和失效链接", "kb check", ["断链", "重复", "坏文件", "待整理"], "修正移动过的原件：kb check --fix"),
]
MOVED = {"kb run": "kb refresh"}
# (最多会改什么, 能不能用 kb undo 撤销)：new 新建文件，rewrite 改写已有文件；没写的只读。check 只有 --fix 会改，refresh 能撤销的是写回的页面
EFFECT = {"add": ("new", True), "new": ("new", True), "edit": ("new,rewrite", True), "link": ("new,rewrite", True), "version": ("new,rewrite", True), "ai": ("new,rewrite", True),
          "export": ("new", False), "refresh": ("new,rewrite", True), "check": ("rewrite", True), "config": ("new,rewrite", True), "undo": ("rewrite", False)}


_subs = catalog.subs  # 测试按这个名字取子命令


def tasks() -> list[dict]:
    return catalog.tasks(__file__, "知识库", TASKS)


def commands(top: argparse.ArgumentParser) -> dict:
    from .cli import EXAMPLES

    return catalog.commands("kb", top, "分库管理、统一搜索技术资料、产品档案和笔记", lambda name, p: (EXAMPLES[name], *EFFECT.get(name, ("read", False))), moved=MOVED)


def complete(kind, args):
    """只用范围内的已有索引，条目以标识补全。"""
    from . import config, store
    flags = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    flags.add_argument("--company", action="append")
    flags.add_argument("--level", default="内部", choices=config.LEVELS)
    opts, _ = flags.parse_known_args(args)
    cfg = config.load()
    scope = cfg.scope(opts.company, opts.level)
    if kind == "company":
        for name in cfg.companies:
            print(name)
    elif kind == "library":
        for lib in scope.libraries:
            print(lib.name)
    else:
        for ident, title in store.cached_titles(scope):
            if ident.isprintable() and title.isprintable():
                print(f"{ident}:{title}")
    return 0


def completion(top: argparse.ArgumentParser) -> str:
    """命令、选项和每个固定词都带说明。只补固定词，不读配置和索引：补全不看范围，列出库名或标题会漏。"""
    from . import cli, notes

    sub = catalog.subs(top)
    q, esc = catalog.q, catalog.esc

    def words(name: str, table: dict[str, str]) -> str:
        return f"  local -a {name}=( {' '.join(q(f'{esc(k)}:{v}') for k, v in table.items())} )"

    def offer(table: dict[str, str]) -> str:
        return "((" + " ".join(f"{k}\\:{q(v)}" for k, v in table.items()) + "))"

    def values(command: str, x: argparse.Action) -> str:
        if x.dest == "topic":
            return offer(usage.TOPICS)
        if x.dest in ("item", "items", "target", "company", "library"):
            return "_kb_cached " + x.dest
        if x.dest == "set":
            return "_kb_fields"
        if command == "config" and x.dest == "args":
            return "_kb_settings"
        if table := getattr(x, "words", None):
            return offer(table)
        return "_files -/" if x.metavar == "目录" else "_files" if x.metavar == "文件" or (command, x.dest) == ("add", "content") else " "

    plain = {k: v for k, v in notes.FIELD.items()} | {"参数.": "规格参数（如 参数.电压=24V）"}
    out = [*catalog.header("kb"), "# 字段=值：先补字段，等号后面补该字段的固定词", "_kb_fields() {", words("fields", plain)]
    for field, table in notes.VALUES.items():
        out += [words("found", table), f"  if compset -P {q(field + '=')}; then", f"    _describe -t values {q(field)} found; return", "  fi"]
    out += ["  if compset -P '*='; then _message 值; return; fi", "  _describe -t fields 字段 fields -S '='", "}",
            "_kb_settings() {", words("found", cli.SETTING), "  [[ ${words[(r)set]-} == set ]] || { _message 库名; return }",
            "  if compset -P '(项目库.*|导出目录)='; then _files -/; return; fi", "  if compset -P '*='; then _message 值; return; fi", "  _describe -t settings 设置 found -S '='", "}", "",
            "_kb_cached() {", '  local -a rows; rows=(${(f)"$(command kb _complete "$1" "${kb_args[@]}" 2>/dev/null)"})',
            '  case $1 in company|library) compadd -a rows ;; *) _describe -t items 条目 rows ;; esac', "}",
            "_kb() {", '  local -a kb_args=("${words[@]}")']
    top_options = [q(f"{'' if x.nargs == 0 else '*'}{o}[{esc(x.help)}]" + ("" if x.nargs == 0 else f":{x.metavar}:{values('', x)}")) for x in top._actions if x.help != argparse.SUPPRESS for o in x.option_strings]
    # 公共选项也可以写在命令前面（kb --level 机密 find …），所以命令不一定是第二个词
    out += ["  local curcontext=$curcontext state line ret=1", "  typeset -A opt_args",
            "  _arguments -C " + " \\\n    ".join([*top_options, "'1: :->command'", "'*:: :->rest'"]) + " && ret=0",
            "  if [[ $state == command ]]; then", *catalog.grouped(cli.GROUPS, {c.dest: c.help for c in sub._choices_actions}), "    return ret", "  fi",
            "  [[ $state == rest ]] || return ret", "  case $line[1] in"]
    for name, p in sub.choices.items():
        out += [f"    {name}) _arguments -s " + " \\\n      ".join(catalog.specs(p, lambda x, name=name: values(name, x))) + " ;;"]
    return "\n".join([*out, "  esac", "}", *catalog.footer("kb")])


def emit(flag: str, top: argparse.ArgumentParser) -> None:
    catalog.emit(flag, tasks, lambda: commands(top), lambda: completion(top))
