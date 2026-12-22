"""给 can 读的自我说明和 zsh 补全。只读代码里的固定文字，不碰资料和记录。说明都和 -h 同源。"""
from __future__ import annotations

import argparse
import json

from . import catalog, usage

JOBS = {
    "com.iskerwin.tidy-daily": "每天整理文件名、提醒安装照片、刷新知识库",
    "com.iskerwin.tidy-weekly": "每周生成归位建议、核对目录和检查备份",
}

TASKS = [
    ("核对目录和说明表格", "tidy check", ["目录结构", "核对目录"], "按提示核对目录和 AGENTS.md"),
    ("检查备份、磁盘空间和待定问题", "tidy health", ["备份", "体检"], "查看各目录大小和剩余空间"),
    ("整理散落的文件：下载、桌面归位，截图按月归档", "tidy sort", ["下载", "整理下载", "整理下载文件夹", "桌面", "Downloads", "Desktop", "散落", "归位", "重复文件", "安装包", "截图", "清理"],
     "先列方案再问；tidy sort --only <编号> 只做其中几项，拿不准的在 tidy ask"),
    ("按命名规则重命名文件，旧版移到 旧版本/", "tidy rename", ["文件名", "命名", "改名", "重命名文件", "批量改名", "旧版本"], "撤销：tidy undo <编号>"),
    ("按名称查找文件", "tidy find <词…>", ["找文件", "搜索", "打开", "定位", "find", "Work"], "--open 打开，--reveal 在访达中定位；搜正文用 kb find"),
    ("按内容查找重复文件", "tidy dupes", ["重复", "查重", "重复文件", "相同文件", "硬链接", "占空间"], "收走多余的一份：tidy dupes --quarantine <文件>"),
    ("将指定文件归档到指定目录", "tidy archive <文件> --to <目录>", ["归档", "移动文件", "存到项目", "新版本"], "撤销：tidy undo <编号>"),
    ("处理整理时待定的问题", "tidy ask", ["待办", "待定", "归到哪里", "问题"], "回答：tidy ask <编号> <选择>"),
    ("固定文件的名字或位置，整理时跳过", "tidy keep <文件>", ["固定", "忽略", "不要改名", "不要移动"], "取消：tidy keep <文件> --remove"),
    ("撤销一次文件整理", "tidy undo <编号>", ["撤销刚才的操作", "撤销", "撤销整理", "回退", "恢复", "undo"], "编号见 tidy history"),
]
# 这些旧写法不在独立版里：提示新的命令，不代为运行。can 用 moved 认出还在用旧写法的地方
GONE = {
    "projects": "project", "projects audit": "project check", "projects plan": "project progress new",
    "devices": "device", "devices read": "device scan", "devices batch": "device batch --from photos", "devices export": "device batch --from ledger",
    "doc": "doc", "kb": "kb", "kb run": "kb refresh", "vault": "vault", "vault ls": "vault list", "deliver": "project deliver", "harvest": "deck harvest",
    "inbox": "tidy ask", "status": "tidy",
}
MOVED = {"tidy format": "tidy rename", **{f"tidy {old}": new for old, new in GONE.items()}}
# (最多会改什么, 能不能用 tidy undo 撤销)：move 移动或改名，rewrite 只改 tidy 自己的记录；没写的只读
EFFECT = {"sort": ("move", True), "rename": ("move", True), "archive": ("move", True), "ask": ("move", True), "dupes": ("move", True), "undo": ("move", False),
          "keep": ("rewrite", False), "rules": ("rewrite", False)}


def gone(argv: list[str]) -> str:
    """旧写法对应的新命令，取最长的；不是旧写法就是空的。"""
    for n in range(min(2, len(argv)), 0, -1):
        if new := GONE.get(" ".join(argv[:n])):
            return new
    return ""


subs = catalog.subs  # 测试按这个名字取子命令


def tasks() -> list[dict]:
    return catalog.tasks(__file__, "文件整理", TASKS, [{"group": "自动运行", "task": title, "how": "auto", "job": job} for job, title in JOBS.items()])


def commands(top: argparse.ArgumentParser) -> dict:
    from .cli import EXAMPLES

    return catalog.commands("tidy", top, "整理文件：归位、命名、查找、查重", lambda name, p: (EXAMPLES[name], *EFFECT.get(name, ("read", False))), moved=MOVED)


def completion(top: argparse.ArgumentParser) -> str:
    """固定词逐个带说明；待定和操作的编号不查，免得按 Tab 时读记录。"""
    sub = catalog.subs(top)
    q = catalog.q

    def table(words: dict[str, str]) -> str:
        return "((" + " ".join(f"{k}\\:{json.dumps(v, ensure_ascii=False)}" for k, v in words.items()) + "))"

    def values(x: argparse.Action) -> str:
        if x.dest == "topic":
            return table(usage.TOPICS)
        if x.dest == "id" and x.type is not int:
            return "_tidy_history"
        if hasattr(x, "words"):
            name = {"范围": "scope", "区域=路径": "root"}.get(x.metavar)
            return f"_tidy_{name}" if name else table(x.words)
        return "_files -/" if x.metavar == "目录" else "_files" if x.metavar == "文件" else " "

    def specs(p: argparse.ArgumentParser) -> list[str]:
        return catalog.specs(p, values)

    def pairs(words: dict[str, str]) -> list[str]:
        return [f"    {q(f'{k}:{v}')}" for k, v in words.items()]

    from . import cli

    shown = [c.dest for c in sub._choices_actions]
    scope = next(x.words for x in sub.choices["sort"]._actions if x.metavar == "范围")
    root = next(x.words for x in sub.choices["rename"]._actions if x.metavar == "区域=路径")
    history = ["_tidy_history() {", '  local -a rows; rows=(${(f)"$(command tidy _complete history "$line[1]" 2>/dev/null)"})',
               "  _describe -t operations 记录 rows", "}"]
    out = [*catalog.header("tidy"), *history, "",
           "_tidy_scope() {", "  local -a scopes=(", *pairs(scope), "  )", "  _describe -t scopes 范围 scopes", "  _files -/", "}", "",
           "_tidy_root() {", "  if compset -P '*='; then", "    _files -/", "    return", "  fi", "  local -a roots=(", *pairs(root), "  )", "  _describe -t roots 区域 roots -S =", "}", "",
           "_tidy() {", "  local curcontext=$curcontext state line ret=1", "  typeset -A opt_args",
           "  _arguments -C " + " \\\n    ".join([*specs(top), "'1: :->command'", "'*:: :->rest'"]) + " && ret=0",
           "  if [[ $state == command ]]; then", *catalog.grouped(cli.GROUPS, {c.dest: c.help for c in sub._choices_actions}), "    return ret", "  fi",
           "  [[ $state == rest ]] || return ret", "  case $line[1] in"]
    out += [f"    {name}) _arguments -s " + " \\\n      ".join(specs(sub.choices[name])) + " ;;" for name in shown]
    return "\n".join([*out, "  esac", "}", *catalog.footer("tidy")])


def emit(flag: str, top: argparse.ArgumentParser) -> None:
    catalog.emit(flag, tasks, lambda: commands(top), lambda: completion(top))
