"""给 can 读的自我说明：--describe 每行一件登记的事，--describe-commands 给出命令树。安装到 PATH 后才起作用。"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

TASKS = [
    ("浏览、检索文档档案和模板", "doc", ["文档", "档案", "查合同", "查报价"], ""),
    ("列出有哪些模板和档案", "doc list", ["有哪些模板", "模板", "模版"], "看要填什么：doc show <模板>"),
    ("制作报价单和内部底价单", "doc quote new <标题>", ["报价单", "底价单", "工程量清单", "客户清单", "成本测算"], "看成本和毛利：doc quote show <编号>"),
    ("议价，改系数、安装费、折扣和目标总价", "doc quote edit <编号>", ["议价", "锁价", "目标总价", "毛利", "备选品牌"], "定稿：doc finalize <编号>"),
    ("合并底价单和报价单里的手工改动", "doc quote sync <编号>", ["客户改了报价", "合并报价", "冲突"], ""),
    ("查进价历史，导入供应商报价", "doc quote price [关键词]", ["进价", "供应商报价", "常用明细"], ""),
    ("起草合同和协议", "doc contract new <类型>", ["购销合同", "施工合同", "分包", "维保", "补充协议", "保密协议", "起草"], "填空：doc contract edit <编号> --fill 空=值"),
    ("比较两稿合同，列出修订摘要", "doc contract compare <原稿> <修订稿>", ["对比合同", "修订", "审合同"], ""),
    ("核对合同有没有填全", "doc contract review <合同>", ["检查合同", "合同漏填"], ""),
    ("登记合同签署件", "doc contract sign <编号> <签署件>", ["已签合同", "盖章件", "签署"], ""),
    ("列出到期和久未签署的档案", "doc list --due", ["合同到期", "提醒"], ""),
    ("按项目类型和阶段补齐资料草稿", "doc bundle make <项目>", ["资料清单", "缺什么资料", "竣工资料", "验收资料"], "只看缺项：doc bundle check <项目>"),
    ("检查 Word、Excel 和 PDF", "doc check <文件>", ["检查合同", "公式排错", "大小写金额", "隐藏内容", "元数据"], "只修排版：doc check <文件> --fix"),
    ("转换格式，处理 PDF 和图片", "doc convert <文件>", ["转 PDF", "doc 转 docx", "xls 转 xlsx", "合并 PDF", "拆分", "水印", "识别", "压缩"], ""),
    ("生成定稿文件，有严重问题就停下", "doc finalize <档案或文件>", ["定稿", "出 PDF", "客户样表"], ""),
    ("登记历史文件，找回移动过的文件", "doc adopt <文件>", ["接管", "历史合同", "去重"], "核对后登记签署：doc contract sign <编号> <文件>"),
    ("保存和回退私有模板", "doc template add <文件> --as <模板> --scope <范围> --owner <名称>", ["模板库", "客户模板", "匿名", "模版"], ""),
    ("按数据填模板，复制空白模板", "doc fill <模板>", ["填合同", "填模板", "套模板"], "复制到项目：doc use <模板> <项目>"),
    ("将 Excel 清单转为 Word 验收单", "doc form <清单>", ["设备验收单", "软件验收单"], ""),
    ("检查合同条款，逐条说明依据", "doc ask <要求>", ["审合同", "合同风险"], "只查格式和空项：doc contract review <合同>"),
    ("让模型起草或处理文档", "doc ask <要求>", ["整理表格", "改文档", "做文档"], ""),
    ("管理共享基础资料", "doc config base", ["公司资料", "客户资料", "供应商资料", "联系人", "开票信息"], ""),
    ("备份和恢复文档档案库", "doc config backup", ["备份档案"], "恢复：doc config restore <文件>"),
]
READS = {"list", "show", "history", "compare", "review", "remind", "expand", "ask", "new"}
NO_UNDO = {"convert", "secret", "backup", "restore", "fill", "restyle", "form", "undo"}


def tasks() -> list[dict]:
    source = "~/" + str(Path(__file__).relative_to(Path.home())) if Path(__file__).is_relative_to(Path.home()) else __file__
    return [{"group": "文档", "task": t, "how": "run", "run": run, "keywords": k, **({"then": then} if then else {}), "source": f"{source}:10"} for t, run, k, then in TASKS]


def children(p: argparse.ArgumentParser) -> dict[str, tuple[str, argparse.ArgumentParser]]:
    sub = next((x for x in p._actions if isinstance(x, argparse._SubParsersAction)), None)
    if not sub:
        return {}
    text = {c.dest: c.help for c in sub._choices_actions}
    return {name: (text[name], q) for name, q in sub.choices.items()}


def commands(top: argparse.ArgumentParser) -> dict:
    out = []

    def walk(path: str, parent: str, desc: str, p: argparse.ArgumentParser) -> None:
        marks = [f"[{x.metavar}]" if x.nargs in ("?", "*") else f"<{x.metavar}>" for x in p._actions if not x.option_strings and not isinstance(x, argparse._SubParsersAction)]
        options = [{"flag": x.option_strings[0] if x.option_strings else "", "value": "" if x.nargs == 0 else str(x.metavar or x.dest), "required": x.required, "type": "str", "default": None,
                    "choices": list(x.choices or []), "desc": x.help or ""} for x in p._actions if not isinstance(x, (argparse._HelpAction, argparse._SubParsersAction))]
        parts = path.split()
        read = len(parts) == 1 or (parts[1] not in ("quote", "contract", "bundle", "config", "template") and parts[1] in READS) or (len(parts) > 2 and parts[2] in READS - {"new"}) or bool(children(p))
        out.append({"path": path, "parent": parent, "usage": " ".join([path, *marks]), "desc": desc, "help": p.format_help(), "options": options, "examples": [],
                    "effect": "read" if read else "write", "undo": not read and not NO_UNDO & set(parts)})
        for name, (text, q) in children(p).items():
            walk(f"{path} {name}", path, text, q)

    walk("doc", "", "工作文档的模板、报价、合同、检查、定稿和档案", top)
    return {"version": 1, "commands": out, "moved": {}}


FILES = ("文件", "输出", "清单", "样板", "样表", "签署件", "文件夹", "值.json", "档案或文件", "原稿", "修订稿")


def completion(top: argparse.ArgumentParser) -> str:
    """completions/_doc 的内容：每一级命令、选项和固定词都带说明，说明与 -h 同源。"""
    from . import archive, bundle, cli, config, library, merge, quote, quotes

    def q(text: str) -> str:
        return "'" + text.replace("'", "'\\''") + "'"

    def esc(text: str) -> str:
        return re.sub(r"([\[\]:\\])", r"\\\1", text)

    def words(name: str, table: dict[str, str]) -> str:
        return f"  local -a {name}=( {' '.join(q(esc_key(k) + ':' + v) for k, v in table.items())} )"

    def esc_key(k: str) -> str:
        return k.replace(":", "\\:")

    def offer(table: dict[str, str]) -> str:
        return "((" + " ".join(f"{k.replace(' ', chr(92) + ' ')}\\:{q(v)}" for k, v in table.items()) + "))"

    def keyed(name: str, what: str, table: dict[str, str], fixed: dict[str, dict[str, str]]) -> list[str]:
        """字段=值：先补字段，等号后面补该字段的固定词。"""
        out = [f"{name}() {{", words("fields", table)]
        for field, vals in fixed.items():
            out += [words("found", vals), f"  if compset -P {q(field + '=')}; then _describe -t values {q(field)} found; return; fi"]
        return [*out, "  if compset -P '*='; then _message 值; return; fi", f"  _describe -t fields {what} fields -S '='", "}"]

    fixed = {"计税": quote.MODE, "取整": quote.ROUNDING, "结构": quote.STRUCTURE, "安装": quote.INSTALL}
    settings = {k: v[1] for k, v in config.KEYS.items()}
    special = {("set", "quote new"): "_doc_quote_set", ("set", "quote edit"): "_doc_quote_set", ("set", "edit"): "_doc_fields", ("values", "config set"): "_doc_settings", ("values", "config base"): "_doc_base", ("item", ""): "_doc_item", ("change", ""): "_doc_change",
               ("relate", ""): "_doc_relate", ("option", ""): "_doc_option", ("link", ""): "_doc_link", ("resolve", ""): "_doc_side", ("add", ""): "_doc_need", ("system", ""): "_doc_system"}
    out = ["#compdef doc", "# 由 doc --print-completion 生成，不要手改；改了命令后重新生成（tests 会核对）", "",
           *keyed("_doc_quote_set", "设置", quotes.HEAD, fixed), *keyed("_doc_fields", "字段", archive.FIELD, {}),
           *keyed("_doc_settings", "设置", settings, {"取整": quote.ROUNDING, "计税": quote.MODE, "文档风格": library.STYLE, "编号重置": {"年月": "每月从 1 开始（默认）", "年": "每年从 1 开始", "连续": "一直往后编"},
                                                    "AI": {"claude": "用 Claude Code", "codex": "用 Codex"}}),
           *keyed("_doc_base", "字段", {k: v for k, v in {**{"单位": "所属单位（联系人）"}, **_books()}.items()}, {}),
           "_doc_item() {", words("fields", cli.ITEM), words("scopes", {"仅内部": "只算成本，不对外", "仅对外": "只报价，没有成本"}),
           "  compset -P '*[,，]'", "  if compset -P '范围='; then _describe -t scopes 范围 scopes; return; fi", "  if compset -P '*='; then _message 值; return; fi", "  _describe -t fields 字段 fields -S '='", "}",
           "_doc_change() { if compset -P '*:'; then _doc_item; else _message '编号:字段=值'; fi }",
           "_doc_option() { if compset -P '*:*:'; then _doc_item; else _message '方案:编号:字段=值'; fi }",
           "_doc_relate() {", words("shares", quote.SHARE), words("how", {"仅内部": "只算成本，不归入报价项", "分摊": "分摊到未锁价的单价"}),
           "  if compset -P '*=分摊:'; then _describe -t shares 分摊方式 shares; elif compset -P '*='; then _describe -t how 归入 how; else _message '成本=归入'; fi", "}",
           "_doc_link() {", words("kinds", archive.LINK), "  if compset -P '*:'; then _describe -t kinds 关系 kinds; else _message '档案:关系'; fi", "}",
           "_doc_side() {", words("sides", merge.SIDE), "  if compset -P '*='; then _describe -t sides 一边 sides; else _message '项.字段=一边'; fi", "}",
           "_doc_need() {", words("stages", bundle.STAGE), words("needs", bundle.NEED),
           "  if compset -P '*:*:'; then _describe -t needs 要求 needs; elif compset -P '*:'; then _message 文件; else _describe -t stages 阶段 stages -S ':'; fi", "}",
           "_doc_system() {", words("systems", bundle.SYSTEM), "  compset -P '*[,，、]'", "  _describe -t systems 系统 systems", "}",
           "_doc_templates() {", words("templates", {t.name: f"{t.group}，{'、'.join(t.docs) or '行政文件'}" for t in library.load()}), "  _describe -t templates 模板 templates", "}", ""]

    def value(path: list[str], x: argparse.Action) -> str:
        for key in (x.dest, " ".join(path)), (x.dest, ""):
            if f := special.get(key):
                return f
        table = getattr(x, "words", None) or getattr(x, "notes", {}).get("")
        if x.metavar in ("模板", "模板或需求", "模板或档案"):
            return "_doc_templates"
        if table:
            return offer(table)
        return "_files" if x.metavar in FILES else " "

    def func(path: list[str], p: argparse.ArgumentParser) -> None:
        kids = children(p)
        for name, (_, sub) in kids.items():
            func([*path, name], sub)
        out.append(f"{'_'.join(['_doc', *(['cmd'] if path else []), *path])}() {{")
        if kids:
            level = [q(f"{name}:{text}") for name, (text, _) in kids.items()]
            flags = " ".join(q(f"{o}[{esc(x.help)}]") for x in p._actions for o in x.option_strings)
            out.extend([f"  local -a commands=( {' '.join(level)} )", "  if (( CURRENT == 2 )); then", f"    _describe -t commands {'动作' if path else '命令'} commands",
                        f"    [[ $PREFIX == -* ]] && _arguments {flags}", "    return", "  fi", "  local cmd=$words[2]", "  shift words; (( CURRENT-- ))",
                        "  case $cmd in", *[f"    {name}) {'_'.join(['_doc_cmd', *path, name])} ;;" for name in kids], "  esac", "}"])
            return
        specs = []
        for x in p._actions:
            tail = "" if x.nargs == 0 else f":{esc(str(x.metavar))}:{value(path, x)}"
            if x.option_strings:
                star = "*" if isinstance(x, argparse._AppendAction) else f"({' '.join(x.option_strings)})"
                tail = ":" + tail if x.nargs == "?" else tail
                specs += [q(f"{star}{o}[{esc(x.help)}]{tail}") for o in x.option_strings]
            else:
                specs.append(q({"*": "*", "+": "*", "?": ":"}.get(x.nargs, "") + tail))
        out.append("  _arguments -s " + " \\\n    ".join(specs))
        out.append("}")

    func([], top)
    # 自动加载的第一次调用也要给出结果，直接 source 时则登记补全
    return "\n".join([*out, "", "if [[ ${funcstack[1]-} == _doc ]]; then", '  _doc "$@"', "else", "  compdef _doc doc", "fi"])


def _books() -> dict[str, str]:
    from . import books

    return {k: v for k, v in {**books.PERSON, **books.UNIT}.items() if k not in ("编号", "单位编号")}


def emit(flag: str, top: argparse.ArgumentParser) -> None:
    if flag == "--describe":
        for t in tasks():
            print(json.dumps(t, ensure_ascii=False))
    elif flag == "--print-completion":
        print(completion(top))
    else:
        print(json.dumps(commands(top), ensure_ascii=False))
