"""命令行。会改文件的命令先列预览；--yes 直接执行，--dry-run 只看，--json 给脚本和 AI。"""
from __future__ import annotations

import argparse
from . import usage
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import unicodedata
from datetime import date
from pathlib import Path

from . import KbError, ai, config, describe, export, external, guard, journal, legacy, notes, search, store, versions, work
from .config import Scope
from .journal import Plan
from .store import Item, View

NOT_RUN = 3  # 没有执行（缺确认，或回答了不执行）
COMMANDS = {
    "find": "搜索资料和笔记（可直接写问题）", "show": "查看条目的内容、关联和版本", "open": "打开原件或笔记，或在访达中定位", "add": "记一条笔记，或收录文件",
    "new": "按模板新建产品档案、案例和指南", "list": "按分类浏览，或统计各类数量", "edit": "修改字段、标签和正文", "link": "关联产品、案例、资料和笔记",
    "version": "保存、比较和指定版本", "ai": "辅助分类、写摘要和整理笔记", "export": "导出脱敏后的文字", "lookup": "查询 stock、device、project、doc（只读）",
    "refresh": "扫描来源并更新索引和项目库页面", "check": "检查问题、重复和失效链接", "config": "管理库、扫描来源和设置", "history": "查看操作历史", "undo": "撤销指定操作（先检查后续改动）",
}
GROUPS = [("检索与查阅", ["find", "list", "show", "open", "lookup"]), ("收录与整理", ["add", "new", "edit", "link", "version", "ai"]), ("资料外发", ["export"]),
          ("索引维护", ["refresh", "check"]), ("系统设置", ["config"]), ("操作记录", ["history", "undo"])]
# -h 和 --describe-commands 共用
EXAMPLES = {
    "": ["kb", "kb --company 甲公司 --level 机密", "kb find 去年滨江的烟感为什么离线"],
    "find": ["kb find 去年滨江的烟感为什么离线", "kb find 网关 --type 产品 --brand 海湾 --since 2026-01-01"],
    "list": ["kb list --view 待整理", "kb list --by 品牌", "kb list --type 故障案例 --project 滨江"],
    "show": ["kb show JTY-2", "kb show JTY-2 --full"],
    "open": ["kb open JTY-2", "kb open JTY-2 --reveal"],
    "lookup": ["kb lookup JTY-2", "kb lookup JTY-2 --tool stock --level 机密"],
    "add": ["kb add 滨江项目网关换过电源模块", "kb add ~/Downloads/JTY-2说明书.pdf --type 手册 --set 品牌=海湾 -n"],
    "new": ["kb new 产品 烟感 JTY-2 --set 品牌=海湾 --set 型号=JTY-2", "kb new 故障案例 滨江烟感离线 -n"],
    "edit": ["kb edit JTY-2", "kb edit JTY-2 --set 状态=停产 --add-tag 烟感 -n"],
    "link": ["kb link JTY-2 停产替代 JTY-3 -n", "kb link JTY-2 案例 滨江烟感离线"],
    "version": ["kb version JTY-2", "kb version JTY-2 save --note 补充接线图", "kb version JTY-2 use 1 -n"],
    "ai": ["kb ai 滨江烟感离线", "kb ai 滨江烟感离线 --do 整理 -n", "kb ai 滨江烟感离线 --model claude"],
    "export": ["kb export JTY-2 -n", "kb export --project 滨江 -o ~/Desktop/外发"],
    "refresh": ["kb refresh -n", "kb refresh", "kb refresh --library 甲库 --no-ocr"],
    "check": ["kb check", "kb check --fix -n"],
    "history": ["kb history", "kb history --steps --limit 5"],
    "undo": ["kb undo -n", "kb undo 20261219-101500"],
    "config": ["kb config", "kb config library 甲库 --dir ~/Documents/甲库 --owner 甲公司", "kb config source 甲库 --dir ~/Documents/技术资料 --skip 缓存", "kb config set 默认公司=甲公司"],
}


# ── 输出 ──────────────────────────────────────────

def width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def pad(text: str, n: int) -> str:
    return text + " " * max(0, n - width(text))


def dump(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask(question: str, default: str = "") -> str:
    return input(f"{question}{f'（{default}）' if default else ''}：").strip() or default


def choose(question: str, options: list[str], default: str = "") -> str:
    while True:
        print(f"{question}：" + "  ".join(f"{n}) {o}" for n, o in enumerate(options, 1)))
        got = ask("选编号" + ("，回车跳过" if not default else ""), default)
        if not got or got in options:
            return got
        if got.isdigit() and 1 <= int(got) <= len(options):
            return options[int(got) - 1]


def agree(a, question: str) -> bool:
    """-y 直接执行，-n 和 --json 不问，其余在终端里问一次。"""
    if a.dry_run:
        return False
    return a.yes or not a.json and tty() and ask(f"{question}[y/N]").lower() in ("y", "yes", "是")


def not_done(a) -> int:
    """没有执行时的说明和退出码：-n 为 0，没有确认为 3。"""
    if a.json:
        pass
    elif a.dry_run:
        print("（仅预览，没有执行）")
    else:
        print("没有执行" if tty() else "没有执行：不在终端里，确认无误后加 -y", file=sys.stderr)
    return 0 if a.dry_run else NOT_RUN


def finish(a, plans: Plan | list[Plan], extra: dict | None = None) -> int:
    """预览 → 确认 → 执行 → 更新索引。"""
    plans = plans if isinstance(plans, list) else [plans]
    work_ = [p for p in plans if p.steps]
    code = "-".join(p.code for p in work_)
    out = {"预览": [{"操作": p.title, "步骤": p.lines()} for p in plans], "预览码": code, "已执行": False, "历史": [], **(extra or {})}
    if not a.json:
        for p in plans:
            print(p.title)
            for line in p.lines() or ["没有需要改动的内容"]:
                print(f"  {line}")
    if not work_:
        if a.json:
            dump(out)
        return 0
    if a.expect and a.expect != code:
        raise KbError("和预览时不一样了，没有执行；重新预览一次")
    go = agree(a, "执行以上改动？")
    if go:
        for p in work_:
            try:
                out["历史"].append(journal.apply(p))
            except KbError as e:
                done = "、".join(out["历史"])
                raise KbError(str(e) + (f"\n前面的已完成，历史编号：{done}" if done else "")) from e
        out["已执行"] = True
        for lib in {p.library.key: p.library for p in work_ if p.library}.values():
            store.refresh(lib, a.cfg.libraries, quick=True, wait=False)
    if a.json:
        dump(out)
    elif go:
        print(f"✓ 完成；撤销：kb undo {out['历史'][-1]}")
    return 0 if go else not_done(a)


def view(a) -> View:
    return View(a.scope, a.cfg.libraries)


def pairs(values: list[str] | None, what: str = "--set") -> list[tuple[str, str]]:
    out = []
    for v in values or []:
        k, sep, x = v.partition("=")
        if not sep or not k.strip():
            raise KbError(f"{what} 要写成 名称=值")
        out.append((k.strip(), x.strip()))
    return out


def day(text: str | None) -> date | None:
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise KbError(f"日期要写成 2026-12-01：{text}") from None


def line(i: Item) -> str:
    facts = [i.type, *(i.get("项目") or []), " ".join(x for x in (i.get("品牌"), i.get("型号")) if x), i.status if i.status not in ("", "在用") else "", i.library.name, i.level if i.level == "机密" else "", i.date]
    return f"{i.title}  {i.id}\n    {' · '.join(x for x in facts if x)}" + (f"\n    ! {i.note}" if i.note else "")


# ── 查看 ──────────────────────────────────────────

def wanted(a) -> dict[str, list[str]]:
    return {"type": a.type, "project": a.project, "business": a.business, "brand": a.brand, "model": a.model, "tag": a.tag, "status": a.status, "library": a.library and [a.library]}


def cmd_find(a) -> int:
    text = " ".join(a.query)
    with view(a) as v:
        r = search.find(v, text, wanted(a), day(a.since), day(a.until), a.old, a.limit)
    if a.json:
        dump({"问题": text, "理解为": r.query.explain(), "提示": r.notes, "共": r.total, "结果": [h.json() for h in r.hits]})
        return 0
    if r.query.explain() not in ("", f"关键词 {text}"):
        print(f"理解为：{r.query.explain()}")
    for n in r.notes:
        print(f"! {n}")
    for h in r.hits:
        print(f"\n{line(h.item)}")
        if h.snippet:
            print(f"    {h.loc}：{h.snippet}" if h.loc else f"    {h.snippet}")
        print(f"    {h.item.path}" + (f"（另有 {h.same} 份相同）" if h.same else ""))
    if not r.hits:
        print(f"当前范围里没有找到（{'、'.join(x.name for x in a.scope.libraries) or '还没有库'}，最高{a.scope.level}）")
    elif r.total > len(r.hits):
        print(f"\n共 {r.total} 条，只列出前 {len(r.hits)} 条；--limit 可以加多")
    return 0


VIEWS = {"全部": lambda i: True, "待整理": lambda i: i.status == "待整理", "产品": lambda i: i.type == "产品", "案例": lambda i: i.type in ("故障案例", "施工经验"), "停产": lambda i: i.status == "停产"}


def cmd_list(a) -> int:
    with view(a) as v:
        items = [i for i in search.keep(v.items(), wanted(a), day(a.since), day(a.until), a.old) if VIEWS[a.view](i)]
        hint = v.unscanned()
    items.sort(key=lambda i: (i.date, i.title), reverse=True)
    if a.by:
        rows = search.facets(items, search.FILTERS[a.by])
        if a.json:
            dump({k: n for k, n in rows})
        else:
            size = max((width(k) for k, _ in rows), default=0)
            print("\n".join(f"{pad(k, size)}  {n}" for k, n in rows) or "没有内容")
        return 0
    if a.json:
        dump([i.json() for i in items[:a.limit]])
        return 0
    print("\n".join(line(i) for i in items[:a.limit]) or "没有符合条件的内容")
    if len(items) > a.limit:
        print(f"\n共 {len(items)} 条，只列出前 {a.limit} 条；--limit 可以加多")
    if hint:
        print(f"! {'、'.join(hint)} 的来源还没扫描过：kb refresh")
    return 0


def relations(v: View, i: Item) -> list[dict]:
    """两个方向的关联。对方不在当前范围时不说是什么。"""
    out = []
    for r in i.get("关联") or []:
        b = v.by_id(r["目标"])
        now = b.get("版本") or None if b else None
        out.append({"关系": r["类型"], "标题": b.title if b else "（不在当前范围，或已移除）", "标识": b.id if b else "", "引用版本": r.get("版本") or None, "当前版本": now})
    out += [{"关系": notes.MIRROR.get(r["关系"], "被引用"), "标题": r["标题"], "标识": r["标识"], "引用版本": None, "当前版本": None} for r in versions.impact(v, i)]
    return out


def details(v: View, i: Item, limit: int = 80) -> str:
    out = [f"{i.title}  {i.id}", ""]
    rows = [("类型", i.type), ("级别", i.level), ("库", i.library.name), *((k, "、".join(x) if isinstance(x, list) else x) for k in ("业务", "品牌", "型号", "项目", "设备", "标签", "状态", "摘要", "凭据") if (x := i.get(k))),
            ("日期", i.date), ("位置", str(i.path)), *([("资料卡", i.card)] if i.card and i.card != str(i.path) else []), *([("版本", str(i.get("版本")))] if i.get("版本") else []), *([("说明", i.note)] if i.note else [])]
    out += [f"{pad(k, 8)}{x}" for k, x in rows]
    if p := i.get("参数"):
        out += ["", "参数", *(f"  {pad(k, 14)}{x}" for k, x in p.items())]
    if found := relations(v, i):
        out += ["", "关联"]
        for r in found:
            stale = f"，引用版本 {r['引用版本']}，当前 {r['当前版本']}" if r["引用版本"] and r["当前版本"] != r["引用版本"] else ""
            out.append(f"  {pad(r['关系'], 12)}{r['标题']}{f'  {r["标识"]}' if r['标识'] else ''}{stale}")
    text = [f"[{loc}] {t}" if i.kind == "file" else t for _, loc, t in v.chunks(i) if loc != "标题"]
    if text and i.kind == "note":
        text = [notes.load(i.path).body.strip()]
    lines = "\n".join(text).splitlines()
    out += ["", *lines[:limit]]
    if len(lines) > limit:
        out.append(f"…还有 {len(lines) - limit} 行；--full 显示全部")
    return "\n".join(out)


def cmd_show(a) -> int:
    with view(a) as v:
        i = v.locate(a.item)
        if a.json:
            dump(i.json() | {"关联": relations(v, i), "版本记录": [x.json() for x in versions.read(i.library, i.id) if a.scope.sees(x.level)],
                             "正文": [{"位置": loc, "文字": t} for _, loc, t in v.chunks(i) if loc != "标题"]})
        else:
            print(details(v, i, 10**9 if a.full else 80))
    return 0


RUNS = (".command", ".sh", ".zsh", ".py", ".exe", ".scpt", ".workflow", ".terminal", ".tool", ".pkg", ".dmg", ".jar", ".webloc", ".inetloc", ".fileloc")


def cmd_open(a) -> int:
    with view(a) as v:
        i = v.locate(a.item)
    target = i.file if a.card and i.file else i.path
    if not any(store.inside(target, s.path) for s in i.library.roots):
        raise KbError(f"文件不在了，或被换成了软链接：{target}")
    if a.print or a.json:
        dump({"位置": str(target)}) if a.json else print(target)
        return 0
    reveal = a.reveal or target.suffix.lower() in RUNS
    command = [*shlex.split(os.environ.get("KB_OPEN") or "open"), *(["-R"] if reveal else []), str(target)]
    if subprocess.run(command, check=False).returncode:
        raise KbError(f"打不开 {target}")
    print(f"{'已在访达中定位' if reveal else '已打开'} {target}")
    return 0


# ── 记录和整理 ──────────────────────────────────────

def fields(a) -> list[tuple[str, str]]:
    return [*pairs(a.set), *([("类型", a.type)] if getattr(a, "type", None) else [])]


def cmd_add(a) -> int:
    lib = a.scope.target(a.library)
    given = a.content or ([sys.stdin.read()] if not sys.stdin.isatty() else [ask("记什么（第一行作标题）")])
    files = [Path(x).expanduser() for x in given]
    if all(f.exists() for f in files if f) and a.content:
        with view(a) as v:
            return finish(a, [work.collect(a.cfg, lib, f, fields(a), v)[0] for f in files])
    if len(given) == 1 and re.match(r"(?:[/~]|\.{1,2}/)\S*$", given[0]):
        raise KbError(f"没有这个文件：{guard.shown(given[0])}")
    text = " ".join(given) if len(given) > 1 else given[0]
    return finish(a, work.quick(lib, text, fields(a))[0])


def cmd_new(a) -> int:
    lib = a.scope.target(a.library)
    title = " ".join(a.title) or (ask("标题") if tty() else "")
    if not title:
        raise KbError("缺少标题：kb new <类型> <标题>")
    plan, n = work.new(lib, a.kind, title, pairs(a.set), _file_text(a.body) if a.body else "")
    code = finish(a, plan, {"标识": n.id, "位置": str(n.path)})
    if not code and not a.json and not a.dry_run:
        print(f"{n.id}  {n.path}\n在 Obsidian 里继续写，或 kb edit {n.id}")
    return code


def _file_text(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    at = Path(path).expanduser()
    if not at.is_file():
        raise KbError(f"没有这个文件：{guard.shown(at)}")
    return notes.load(at).body


def cmd_edit(a) -> int:
    with view(a) as v:
        i = v.locate(a.item)
        change = a.set or a.add_tag or a.remove_tag or a.body
        if not change:
            if not i.file:
                raise KbError("原件不在这里改；加 --set 会建一张资料卡，打开原件用 kb open")
            if a.dry_run:
                dump({"打开": str(i.file), "已执行": False}) if a.json else print(f"用编辑器打开 {i.file}")
                return not_done(a)
            if not tty():
                raise KbError("缺少要改的内容：--set、--add-tag、--remove-tag 或 --body")
            editor = str(a.cfg["编辑器"] or os.environ.get("VISUAL") or os.environ.get("EDITOR") or "open")
            code = subprocess.run([*shlex.split(editor), str(i.file)], check=False).returncode
            store.refresh(i.library, a.cfg.libraries, quick=True, wait=False)
            return code
        return finish(a, work.edit(v, i, pairs(a.set), a.add_tag or [], a.remove_tag or [], _file_text(a.body) if a.body else None))


def cmd_link(a) -> int:
    with view(a) as v:
        return finish(a, work.link(v, v.locate(a.item), a.relation, v.locate(a.target), a.pin, a.remove))


def cmd_version(a) -> int:
    with view(a) as v:
        i = v.locate(a.item)
        n = notes.load(i.file) if i.file else None
        every = [x for x in versions.read(i.library, i.id) if a.scope.sees(x.level)]
        numbers = []
        for x in a.numbers:
            if not x.isdigit() or int(x) not in [e.number for e in every]:
                raise KbError(f"没有版本 {x}")
            numbers.append(int(x))
        if a.action == "list":
            dirty = bool(n) and bool(every) and versions.unsaved(i.library, n)
            if a.json:
                dump({"当前版本": i.get("版本") or None, "有未保存的改动": dirty, "版本": [x.json() for x in every], "被引用": versions.impact(v, i)})
                return 0
            for x in every:
                print(f"{'*' if x.number == i.get('版本') else ' '} {x.number:>3}  {x.time[:16].replace('T', ' ')}  {x.note}")
            print("现在的内容还没存成版本：kb version <条目> save --note <说明>" if dirty else "" if every else "还没有存过版本")
            return 0
        if a.action == "diff":
            if not n or not every:
                raise KbError("还没有存过版本")
            number = numbers[0] if numbers else i.get("版本")
            left = versions.get(i.library, i.id, number)
            if not a.scope.sees(left.level):
                raise KbError(f"没有版本 {number}")
            right = notes.load(versions.get(i.library, i.id, numbers[1]).file) if len(numbers) > 1 else n
            guard.refuse_secret(n.raw, i.title)
            rows = versions.diff(notes.load(left.file), right, f"版本 {left.number}", f"版本 {numbers[1]}" if len(numbers) > 1 else "现在")
            dump({"差异": rows}) if a.json else print("\n".join(rows) or "没有差异")
            return 0
        if a.action == "save":
            if not a.note:
                raise KbError("要写变更说明：--note <说明>")
            plan, _ = work.upgrade(v, i, a.note, Path(a.file) if a.file else None)
        else:
            if len(numbers) != 1:
                raise KbError("要写一个版本号：kb version <条目> use <版本>")
            plan = work.switch(v, i, numbers[0])
        hit = versions.impact(v, i)
        plan.notes += [f"{x['标题']}（{x['类型']}，{x['关系']}）引用了它" + (f"的版本 {x['引用版本']}" if x["引用版本"] else "") + "，不会自动改" for x in hit]
        plan.notes.append("历史项目、报价和已签合同里的内容不会跟着变；只核对了当前范围里的引用")
        return finish(a, plan, {"影响": hit})


def cmd_ai(a) -> int:
    with view(a) as v:
        i = v.locate(a.item)
        n, _ = work.editable(v, i)
        guard.refuse_secret(n.raw, i.title)
        do = list(dict.fromkeys(a.do or ["分类", "标签", "摘要"]))
        if a.model:
            safe = ai.prompt(a.cfg, v, i, n, do)
            if a.json:
                dump({"发送": False, "要发送的内容": safe.text, "隐去": safe.counts(), "说明": "只有在终端里确认后才会发送"})
                return not_done(a)
            print(f"下面的文字会发给 {a.model}（{notes_of(safe)}；原件不发）：\n\n{safe.text}\n")
            print("自动脱敏不能保证找全，请核对上面还有没有不能外发的内容。")
            if a.dry_run:
                print("（仅预览，没有发送）")
                return 0
            if not tty():
                print("没有发送；只有在终端里确认后才会发送", file=sys.stderr)
                return NOT_RUN
            if ask(f"同意把以上文字发给 {a.model}？输入 发送 确认") != "发送":
                print("没有发送")
                return NOT_RUN
            got, how = ai.result(safe, ai.call(a.model, safe.text), do), "模型"
        else:
            got, how = ai.local(v, i, n, do), "整理"
        if not got:
            dump({"建议": {}, "已执行": False}) if a.json else print("没有建议")
            return 0
        if not a.json:
            for k, x in got.items():
                print(f"{k}：{'、'.join(x) if isinstance(x, list) else x if k != '正文' else ''}")
                if k == "正文":
                    print(x)
            if "正文" in got and (miss := ai.lost(n.body, got["正文"])):
                print(f"! 整理后少了这些数字或型号，请核对：{'、'.join(miss)}")
        plan = work.adopt(v, i, got, how)
        plan.notes.append("原文存在版本里，可以用 kb version 找回") if "正文" in got else None
        return finish(a, plan, {"建议": got})


def notes_of(r: guard.Redacted) -> str:
    return "已隐去 " + "、".join(f"{k} {n} 处" for k, n in r.counts().items()) if r.found else "没有找到要隐去的内容"


def cmd_export(a) -> int:
    with view(a) as v:
        items = [v.locate(x) for x in a.items]
        if not items:
            if not any(wanted(a).values()) and not a.since and not a.until:
                raise KbError("要写导出哪些：条目，或用 --type、--project 等筛选")
            items = search.keep(v.items(), wanted(a), day(a.since), day(a.until), a.old)
        made, skipped = export.build(v, items, ai.names(a.cfg, v))
    to = Path(a.output).expanduser() if a.output else export.folder(a.cfg["导出目录"])
    if any(x.owns(to.resolve()) for x in a.cfg.libraries):
        raise KbError("不能导出到库或来源目录里，会被重新收录")
    if a.json:
        out = {"目录": str(to), "文件": [{"名称": n, "隐去": r.counts(), "文字": r.text} for n, r in made], "跳过": skipped, "已执行": False}
    else:
        for n, r in made:
            print(f"── {n}  {notes_of(r)}\n{r.text}")
        for s in skipped:
            print(f"! {s}")
        print(f"导出到 {to}/\n自动脱敏不能保证找全，外发前请逐份核对；原件和图片不导出。")
    go = bool(made) and agree(a, f"导出 {len(made)} 份？")
    if go:
        to.mkdir(parents=True, exist_ok=True)
        if taken := [n for n, _ in made if (to / n).exists()]:
            raise KbError(f"{to} 里已经有 {taken[0]}，没有覆盖")
        for n, r in made:
            journal.atomic(to / n, r.text.encode())
    if a.json:
        dump(out | {"已执行": go})
    elif go:
        print(f"✓ 已导出 {len(made)} 份")
    return 0 if go or not made else not_done(a)


def cmd_lookup(a) -> int:
    text = " ".join(a.text)
    with view(a) as v:
        try:
            text = v.locate(text).get("型号") or text
        except KbError:
            pass
    guard.refuse_secret(text, "要查的内容")
    rows = [r for t in (a.tool or config.TOOLS) for r in external.query(a.cfg, a.scope, t, text)]
    if a.json:
        dump(rows)
        return 0
    for r in rows:
        print(f"{r['工具']}{' ' + r['内容'] if r['内容'] else ''}" + (f"  {len(r['结果'])} 条" if "结果" in r else ""))
        for x in r.get("结果", [])[:20]:
            print("  " + "  ".join(f"{k} {x[k]}" for k in x if x[k] not in ("", None, [], {}) and not isinstance(x[k], (list, dict)))[:300])
        if r.get("说明"):
            print(f"  ! {r['说明']}")
    return 0


# ── 现状 ──────────────────────────────────────────

START = "kb config library <名称> --dir <目录> [--owner <公司>]"


def status(a) -> dict:
    """不带参数时的现状：只读配置和已有的索引，不扫描目录，不建文件，范围外的库不看。"""
    libs = [store.summary(x, a.scope) for x in a.scope.libraries]
    for row, lib in zip(libs, a.scope.libraries):
        row["没扫描过"] = bool(lib.sources) and not row["上次扫描"]
    command, why = next_step(a, libs)
    return {"库": libs, "下一步": {"命令": command, "说明": why}}


def same_scope(a, level: str = "") -> str:
    """给用户照着运行的命令开头：带上这次指定的公司和级别，和默认一样的不写。"""
    company, level = a.company if a.company and list(a.company) != a.cfg["默认公司"] else [], level or a.level
    return shlex.join(["kb", *(x for c in company for x in ("--company", c)), *(["--level", level] if level != "内部" else [])])


def next_step(a, libs: list[dict]) -> tuple[str, str]:
    kb = same_scope(a)
    if not a.cfg.libraries:
        return START, "先建一个库（目录可以是 Obsidian 库里的文件夹）"
    if not libs:
        return "kb config set 默认公司=<公司>", "当前范围里没有库；公司名见 kb config"
    if gone := [x["库"] for x in libs if not x["目录在"]]:
        return "kb config", f"库目录不在：{'、'.join(gone)}；核对位置"
    if any(x["没扫描过"] for x in libs):
        return f"{kb} refresh", "第一次扫描来源"
    if any(x["要看"] for x in libs):
        return f"{kb} check", "查看有问题的文件"
    if any(x["待整理"] for x in libs):
        return f"{kb} list --view 待整理", "整理刚收录的内容"
    return f"{kb} find <内容>", "搜索资料和笔记"


def home_lines(s: dict) -> list[str]:
    out = []
    for x in s["库"]:
        seen = "目录不在" if not x["目录在"] else "来源还没扫描过" if x["没扫描过"] else f"{x['上次扫描'][5:16].replace('T', ' ')} 扫描" if x["上次扫描"] else ""
        facts = [f"{x['条目']} 条", f"待整理 {x['待整理']}" if x["待整理"] else "", f"要看 {x['要看']}" if x["要看"] else "", seen]
        out.append(f"{x['库']}  " + " · ".join(f for f in facts if f))
    return [*(out or ["还没有库" if s["下一步"]["命令"] == START else "当前范围里没有库"]), f"下一步  {s['下一步']['命令']}  {s['下一步']['说明']}"]


def cmd_home(a) -> int:
    s = status(a)
    dump(s) if a.json else print("\n".join(home_lines(s)))
    return 0


# ── 维护 ──────────────────────────────────────────

def pages_at(a) -> legacy.Place | None:
    if not a.old_pages and not a.cfg["项目库"] and not a.cfg.libraries:
        work = Path(os.environ.get("TIDY_WORK") or Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/Work")
        company = work / "中健中科｜ZJZK"
        pages = company / "00_数智消防项目库"
        if pages.is_dir() and not pages.is_symlink() and not company.is_symlink():
            return legacy.place(a.cfg, company, pages)
    return legacy.place(a.cfg, a.old_company, a.old_pages)


def cmd_refresh(a) -> int:
    """索引是可以重建的缓存，直接更新；写回项目库页面会改用户的文件，先列出来再问。"""
    at = pages_at(a)
    if not a.cfg.libraries and not at:
        raise KbError(f"还没有库：{START}")
    only = [a.scope.library(a.library)] if a.library else None
    job, changes, problems = legacy.plan(at) if at and not only else (None, [], [])
    code = job.code if job and job.steps else ""
    if a.expect and a.expect != code:
        raise KbError("项目库页面和预览时不一样了，没有执行；重新预览一次")
    names = [x.name for x in a.scope.libraries]
    mine = not at or not at.library or at.library.name in names
    reports = []
    if not a.old_pages and not a.dry_run:
        bar = (lambda s: print(f"\r\033[K{s}", end="", file=sys.stderr)) if sys.stderr.isatty() and not a.json else (lambda _: None)
        reports = store.refresh_all(a.cfg.libraries, only, rebuild=a.rebuild, use_ocr=not a.no_ocr, say=bar)
        bar("")
    shown = [r for r in reports if r.library in names]
    if not a.json:
        if a.dry_run and not a.old_pages and names:
            print(f"将{'删除索引后重建' if a.rebuild else '扫描并更新索引'}：{'、'.join(x.name for x in only or a.scope.libraries)}（不改笔记和原件；执行时不另外询问）")
        for r in shown:
            d = r.json(a.scope)
            print(f"{r.library}：" + "，".join(f"{k} {d[k]}" for k in ("新增", "更新", "移动", "移除") if d[k]) + ("，" if any(d[k] for k in ("新增", "更新", "移动", "移除")) else "") + f"共 {r.total} 条" + (f"，{len(d['问题'])} 处要看：kb check" if d["问题"] else ""))
        if len(shown) < len(reports):
            print("当前范围以外的库也已更新")
        if code:
            print("写回项目库页面" + ("" if mine else f"：{len(changes)} 处改动，在当前范围以外，加上它的 --company 看明细"))
            for c in changes if mine else []:
                print(f"  {c}")
        _report([], problems, mine, bool(at) and not only and not code)
    go = bool(code) and agree(a, f"写回这 {len(changes)} 处？")
    done = journal.apply(job) if go else ""
    if go and not a.old_pages and at.library:
        store.refresh(at.library, a.cfg.libraries, wait=False, use_ocr=not a.no_ocr)
    if a.json:
        dump({"库": [r.json(a.scope) for r in shown], "改动": changes if mine and go else [], "待更新": changes if mine and not go else [], "问题": problems if mine else [],
              "预览码": code, "已执行": go, "历史": done if mine else ""})
    elif go:
        print(f"✓ 写回了 {len(changes)} 处" + (f"；撤销：{same_scope(a, '机密')} undo {done}" if mine and at.library else ""))
    if a.dry_run or code and not go:
        return not_done(a)
    return 1 if problems else 0


def _report(changes: list[str], problems: list[str], mine: bool, has_pages: bool) -> None:
    if not mine:
        if problems:
            print("! 范围以外的项目库有问题，加上它的 --company 再看")
        return
    for c in changes:
        print(f"✓ {c}")
    for p in problems:
        print(f"! {p}")
    if has_pages and not changes and not problems:
        print("✓ 链接都正常，生成页面无变化")


def cmd_check(a) -> int:
    at = pages_at(a)
    changes, problems, _ = legacy.refresh(at, False) if at else ([], [], "")
    mine = not at or not at.library or at.library.name in {x.name for x in a.scope.libraries}
    if a.old_pages:
        _report(changes, problems, True, True)
        return 1 if problems else 0
    with view(a) as v:
        if a.fix:
            plans = work.repair(v)
            if not plans:
                dump({"预览": [], "已执行": False}) if a.json else print("没有能自动修正的")
                return 0
            return finish(a, plans)
        found = [f"{lib.name}：{t}" for lib, t in v.problems()]
        items = v.items()
        ids = {i.id for i in items}
        by_sha: dict[tuple, list[Item]] = {}
        for i in items:
            if i.sha and not i.get("旧版"):
                by_sha.setdefault((i.library.name, i.sha), []).append(i)
            found += [f"{i.library.name}：{i.title} 的关联「{r['类型']}」指向的内容不在当前范围，或已移除" for r in i.get("关联") or [] if r["目标"] not in ids]
        same = [f"{g[0].library.name}：内容相同 {'、'.join(str(i.path) for i in g)}" for g in by_sha.values() if len(g) > 1]
        hint = [f"{x} 的来源还没扫描过：kb refresh" for x in v.unscanned()]
        todo = sum(i.status == "待整理" for i in items)
    if a.json:
        dump({"问题": found + (problems if mine else []), "待更新": changes if mine else [], "重复": same, "待整理": todo, "提示": hint})
        return 1 if found or problems else 0
    for x in found:
        print(f"! {x}")
    _report(changes, problems, mine, bool(at))
    for x in [*same, *hint]:
        print(f"  {x}")
    if todo:
        print(f"  待整理 {todo} 条：kb list --view 待整理")
    if not found and not at:
        print("✓ 没有问题" if a.cfg.libraries else f"还没有库：{START}")
    return 1 if found or problems else 0


def cmd_daily(a) -> int:
    """定时任务用：日志里只有个数，不写文件名和内容。"""
    code = 0
    try:
        for r in store.refresh_all(a.cfg.libraries):
            print(f"kb: 新增 {r.added}，更新 {r.changed}，移动 {r.moved}，移除 {r.removed}，要看 {len(r.problems)}")
        if at := pages_at(a):
            changes, problems, _ = legacy.refresh(at, True)
            print(f"kb: 项目库改动 {len(changes)}，问题 {len(problems)}")
            if problems:
                legacy.notify("知识库", f"项目库有 {len(problems)} 处链接或页面有问题，终端运行 kb check 查看")
                code = 1
    except Exception as e:  # noqa: BLE001 -- 没人看着，出错要通知到
        print(f"kb: 运行失败（{type(e).__name__}）")
        legacy.notify("知识库", "每日刷新失败，终端运行 kb refresh 查看")
        return 1
    return code


def cmd_config(a) -> int:
    path = config.user_file()
    raw = path.read_text(encoding="utf-8") if path.is_file() else ""
    if a.action == "show":
        if a.json:
            dump({"配置文件": str(path), "状态目录": str(config.state_dir()), **a.cfg.data})
            return 0
        print(f"配置  {path}\n索引和历史  {config.state_dir()}")
        for x in a.cfg.libraries:
            print(f"\n{x.name}  {x.company or '共享'}  {x.level}\n  {x.path}")
            for s in x.sources:
                print(f"  来源 {s.path}  {s.level}" + (f"  排除 {'、'.join(s.skip)}" if s.skip else ""))
        for k in ("默认公司", "编辑器", "导出目录", "脱敏词", "外部命令", "项目库"):
            if x := a.cfg[k]:
                print(f"\n{k}  " + ("、".join(x) if isinstance(x, list) else "  ".join(f"{p}={q}" for p, q in x.items()) if isinstance(x, dict) else str(x)), end="")
        print()
        return 0
    config.parse(raw)
    y = notes.yaml()
    data = y.load(raw) or {}
    plan = Plan("修改配置", None, "公开")
    libs = data.setdefault("库", {})
    if a.action in ("library", "source", "remove"):
        if len(a.args) != 1:
            raise KbError(f"要写一个库名：kb config {a.action} <库名>")
        name = a.args[0]
        now = libs.get(name)
        if a.action != "library" and now is None:
            raise KbError(f"没有库「{name}」；可用：{'、'.join(libs) or '无'}")
        if a.action == "library":
            if now is None and not a.dir:
                raise KbError("新库要写目录：--dir <目录>")
            now = libs.setdefault(name, {})
            if a.dir:
                at = config.folder(a.dir, "库目录", create=True)
                plan.mkdir(at)
                now["目录"] = str(at)
            for key, value in (("公司", a.owner), ("级别", a.default_level), ("公司目录", a.folder)):
                if value is not None:
                    now[key] = str(config.folder(value, key)) if key == "公司目录" else value
        elif a.action == "source":
            if not a.dir:
                raise KbError("要写扫描的目录：--dir <目录>")
            at = str(config.folder(a.dir, "来源"))
            rows = now.setdefault("来源", [])
            one = next((r for r in rows if str(Path(r["目录"]).expanduser().resolve()) == at), None)
            if one is None:
                one = {"目录": at}
                rows.append(one)
            if a.default_level:
                one["级别"] = a.default_level
            if a.skip:
                one["排除"] = a.skip
            plan.notes.append("来源只读：不移动、不改名、不写入；登记后运行 kb refresh 开始收录")
        elif a.dir:
            at = str(Path(a.dir).expanduser().resolve())
            rest = [r for r in now.get("来源") or [] if str(Path(r["目录"]).expanduser().resolve()) != at]
            if len(rest) == len(now.get("来源") or []):
                raise KbError("这个库没有登记这个来源")
            now["来源"] = rest
            plan.notes.append("不删除目录和文件")
        else:
            del libs[name]
            plan.notes.append("不删除目录和笔记；索引在下次 refresh 时清掉")
    else:
        for key, value in pairs(a.args, "设置"):
            top, _, sub = key.partition(".")
            if key not in SETTING:
                raise KbError(f"没有设置「{key}」；可选：{'、'.join(SETTING)}")
            if sub:
                table = data.setdefault(top, {})
                if value:
                    table[sub] = str(config.folder(value, key)) if top == "项目库" else value
                else:
                    table.pop(sub, None)
            elif value:
                data[key] = notes.words(value) if key in ("默认公司", "脱敏词") else value
            else:
                data.pop(key, None)
        if not a.args:
            raise KbError("要写 设置=值，如 kb config set 默认公司=甲公司")
    import io

    out = io.StringIO()
    y.dump(data, out)
    config.build(config.parse(out.getvalue()))
    plan.write(path, out.getvalue(), seen=journal.file_hash(path))
    return finish(a, plan)


def steps_in(scope: Scope, op: dict) -> list[dict]:
    """能显示的步骤：配置的操作会带着别家公司的库目录，那些不列。"""
    mine = str(config.user_file())
    return [s for s in op["steps"] if op["library"] or s["path"] == mine or any(x.owns(Path(s["path"])) for x in scope.libraries)]


def cmd_history(a) -> int:
    ops = journal.operations(a.scope)[:a.limit]
    if a.json:
        dump([{k: o[k] for k in ("id", "time", "title", "status")} | {"steps": steps_in(a.scope, o), "库": o["library"].name if o["library"] else ""} for o in ops])
        return 0
    for o in ops:
        print(f"{o['id']}  {pad(o['status'], 8)}{o['title']}" + (f"  {o['library'].name}" if o["library"] else ""))
        if a.steps:
            for s in steps_in(a.scope, o):
                print(f"    {journal.Step(**{k: s[k] for k in ('kind', 'path', 'source', 'note', 'before')}).line()}")
    if not ops:
        print("当前范围里没有操作记录")
    return 0


def cmd_undo(a) -> int:
    op = journal.find(a.scope, a.id or "")
    why = journal.conflicts(a.scope, op)
    if not a.json:
        print(f"撤销 {op['id']}  {op['title']}")
        for s in reversed(steps_in(a.scope, op)):
            print(f"  退回 {journal.Step(**{k: s[k] for k in ('kind', 'path', 'source', 'note', 'before')}).line()}")
        if why:
            raise KbError("不能撤销：\n  " + "\n  ".join(why))
    go = not why and agree(a, "撤销？")
    if go:
        journal.undo(a.scope, op)
        if op["library"]:
            store.refresh(op["library"], a.cfg.libraries, quick=True, wait=False)
    if a.json:
        dump({"编号": op["id"], "操作": op["title"], "冲突": why, "已撤销": go})
        return 1 if why else 0 if go else not_done(a)
    if go:
        print("✓ 已撤销")
    return 0 if go else not_done(a)


# ── 解析器 ──────────────────────────────────────────

# 固定取值的说明：-h 和 Tab 补全都用它
VIEW = {"全部": "全部内容", "待整理": "刚收录、还没分类的", "产品": "产品档案", "案例": "故障案例和施工经验", "停产": "已停产的产品"}
BY = {"类型": "按内容类型统计", "项目": "按项目统计", "业务": "按业务统计", "品牌": "按品牌统计", "型号": "按型号统计", "标签": "按标签统计", "状态": "按状态统计", "级别": "按级别统计", "库": "按库统计"}
VERSION = {"list": "列出版本和引用", "save": "将当前内容存为新版本（需 --note）", "diff": "比较两个版本（默认当前版本和现在的内容）", "use": "指定当前版本或回退（未保存的内容先自动保存）"}
CONFIG = {"show": "查看库、来源和设置", "library": "新建或修改库", "source": "添加或修改扫描来源", "remove": "移除库或扫描来源（不删除目录）", "set": "修改设置（设置=值）"}
SETTING = {"默认公司": "不写 --company 时查看的公司", "编辑器": "编辑笔记的命令（默认 $EDITOR）", "导出目录": "脱敏导出的目录", "脱敏词": "导出时要隐去的词，多个用逗号分隔",
           "项目库.公司目录": "数智消防项目库所属的公司文件夹", "项目库.目录": "数智消防项目库页面所在的目录", "外部命令.stock": "运行 stock 的命令", "外部命令.device": "运行 device 的命令",
           "外部命令.project": "运行 project 的命令", "外部命令.doc": "运行 doc 的命令"}
TOOL = {"stock": "库存、价格和供应商（机密）", "device": "设备和安装位置", "project": "客户项目和状态", "doc": "合同、报价等文档档案（机密）"}
FIELDS = {"字段": notes.FIELD | {"参数.<名称>": "规格参数（如 参数.电压=24V）"}, **{f"{k}（{k}=）": v for k, v in notes.VALUES.items()}}

ARG_ERRORS = [(r"^argument ([^:]+): ", r"\1："), (r"invalid choice: (.+?) \(choose from (.*)\)", r"没有 \1；可选：\2"), (r"expected one argument", "后面要写一个值"),
              (r"expected at least one argument", "后面至少写一个值"), (r"invalid int value: (.+)", r"\1 不是整数"), (r"unrecognized arguments: ", "不认识的参数："),
              (r"the following arguments are required: ", "缺少："), (r"ambiguous option: (\S+) could match (.*)", r"\1 不明确，可能是 \2")]


COMMANDS.update(usage.COMMANDS)
GROUPS.append(("使用说明", list(usage.COMMANDS)))
EXAMPLES.update(usage.EXAMPLES)


class Parser(argparse.ArgumentParser):
    """-h 的末尾逐个说明固定取值。"""

    def __init__(self, *args, **kw):
        super().__init__(*args, **{**kw, "add_help": False, "formatter_class": argparse.RawDescriptionHelpFormatter})
        self._optionals.title, self._positionals.title = "选项", "参数"

    def words(self, *names: str, words: dict[str, str], **kw) -> None:
        self.add_argument(*names, choices=list(words), **kw).words = words

    def error(self, message: str):
        for pattern, text in ARG_ERRORS:
            message = re.sub(pattern, text, message)
        raise KbError(f"{message}\n用法见 {self.prog} -h")

    def format_help(self) -> str:
        text, name = super().format_help().replace("usage: ", "用法：", 1), self.prog.partition(" ")[2]
        if not name:  # 命令按用途分组
            groups = "\n".join(f"{title}\n" + "".join(f"  {pad(n, 14)}{COMMANDS[n]}\n" for n in names) for title, names in GROUPS)
            text = re.sub(r"^命令:\n(?:[ ]+.*\n)+", lambda _: groups, text, flags=re.M)
        text = re.sub(r"^(参数|选项|命令):$", r"\1", text, flags=re.M)
        for x in self._actions:
            if x.help == argparse.SUPPRESS:
                continue
            flag = x.option_strings[0] if x.option_strings else f"<{x.metavar or x.dest}>"
            for what, words in ({"": x.words} if hasattr(x, "words") else getattr(x, "notes", {})).items():
                text += f"\n{flag}{f' 的{what}' if what else ''} 可选\n" + "\n".join(f"  {pad(k, 16)}{v}" for k, v in words.items()) + "\n"
        return f"{text.rstrip()}\n\n示例\n" + "".join(f"  {x}\n" for x in EXAMPLES[name])


def parser() -> Parser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-h", "--help", action="help", help="显示用法")
    common.add_argument("--company", metavar="公司", action="append", default=argparse.SUPPRESS, help="指定公司（可重复，默认取设置；共享库始终包含）")
    common.add_argument("--level", metavar="级别", choices=list(notes.LEVEL), default=argparse.SUPPRESS, help="指定最高级别（默认内部）")
    next(x for x in common._actions if x.dest == "level").words = notes.LEVEL
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON")
    write = argparse.ArgumentParser(add_help=False)
    write.add_argument("-y", "--yes", action="store_true", help="跳过确认，直接执行")
    write.add_argument("-n", "--dry-run", action="store_true", help="仅预览改动，不执行")
    write.add_argument("--expect", metavar="预览码", help="指定预览码（文件在预览后改过就不执行）")
    top = Parser(prog="kb", parents=[common], description="kb：分库管理、统一搜索技术资料、产品档案和笔记",
                 epilog="显示现状、下一步和常用任务（不扫描）。\n"
                        "改笔记、页面和配置的命令先列出预览再问：-n 仅预览，-y 跳过确认（仍会核对）；不在终端又没加 -y 时不执行。\n"
                        "退出码：0 完成或仅预览，1 有问题待处理，2 出错，3 没有执行（缺确认），130 取消。\n"
                        "--describe、--describe-commands 供 can 读取，--print-completion [zsh] 输出补全。")
    top.add_argument("--kb", dest="old_pages", type=Path, default=None, help=argparse.SUPPRESS)
    sub = top.add_subparsers(dest="command", metavar="<命令>", title="命令", parser_class=Parser)

    def cmd(name: str, *parents) -> Parser:
        c = sub.add_parser(name, help=COMMANDS[name], description=f"kb {name}：{COMMANDS[name]}", parents=[common, *parents])
        c.set_defaults(run=globals()[f"cmd_{name}"])
        return c

    def item(c: Parser, dest: str = "item", meta: str = "条目", text: str = "标识、标题、型号或路径") -> None:
        c.add_argument(dest, metavar=meta, help=text)

    def into(c: Parser) -> None:
        c.add_argument("--library", metavar="库", help="指定写入的库（默认当前公司的库）")

    def put(c: Parser) -> None:
        c.add_argument("--set", action="append", metavar="字段=值", help="填写字段（可重复，值留空为清除）").notes = FIELDS

    def filters(c: Parser) -> None:
        c.words("--type", words=notes.KINDS, metavar="类型", action="append", help="仅列出该类型（可重复）")
        c.add_argument("--project", metavar="项目", action="append", help="仅列出该项目（可写一部分，可重复）")
        c.add_argument("--business", metavar="业务", action="append", help="仅列出该业务（如 智慧消防）")
        c.add_argument("--brand", metavar="品牌", action="append", help="仅列出该品牌")
        c.add_argument("--model", metavar="型号", action="append", help="仅列出该型号（可写一部分）")
        c.add_argument("--tag", metavar="标签", action="append", help="仅列出带该标签的（可重复）")
        c.words("--status", words=notes.STATUS, metavar="状态", action="append", help="仅列出该状态")
        c.add_argument("--library", metavar="库", help="仅列出该库")
        c.add_argument("--since", metavar="日期", help="指定起始日期（如 2026-01-01）")
        c.add_argument("--until", metavar="日期", help="指定截止日期")
        c.add_argument("--old", action="store_true", help="包含旧版本目录里的文件")

    c = cmd("find")
    c.add_argument("query", metavar="内容", nargs="+", help="关键词或问题（如 去年滨江的烟感为什么离线）")
    filters(c)
    c.add_argument("--limit", type=int, default=20, metavar="条数", help="指定最多显示的条数（默认 20）")
    c = cmd("show")
    item(c)
    c.add_argument("--full", action="store_true", help="显示全部正文（默认前 80 行）")
    c = cmd("open")
    item(c)
    c.add_argument("--reveal", action="store_true", help="在访达中定位")
    c.add_argument("--card", action="store_true", help="打开资料卡（默认打开原件）")
    c.add_argument("--print", action="store_true", help="仅显示路径，不打开")
    c = cmd("add", write)
    c.add_argument("content", metavar="内容", nargs="*", help="一段文字或文件（省略时从输入读取；来源外的文件复制入库，原件保留）")
    into(c)
    c.words("--type", words=notes.KINDS, metavar="类型", help="指定类型（默认自由笔记，文件按名称判断）")
    put(c)
    c = cmd("new", write)
    c.words("kind", words=notes.TYPES, metavar="类型", help="要新建的类型")
    c.add_argument("title", metavar="标题", nargs="*", help="标题（产品写名称和型号）")
    into(c)
    put(c)
    c.add_argument("--body", metavar="文件", help="用文件内容作正文（- 为从输入读取，默认用模板）")
    c = cmd("list")
    c.words("--view", words=VIEW, metavar="视图", default="全部", help="指定视图（默认全部）")
    c.words("--by", words=BY, metavar="分类", help="统计各类数量")
    filters(c)
    c.add_argument("--limit", type=int, default=50, metavar="条数", help="指定最多显示的条数（默认 50）")
    c = cmd("edit", write)
    item(c, text="标识、标题、型号或路径（不加选项时用编辑器打开）")
    put(c)
    c.add_argument("--add-tag", metavar="标签", action="append", help="添加标签（可重复）")
    c.add_argument("--remove-tag", metavar="标签", action="append", help="移除标签（可重复）")
    c.add_argument("--body", metavar="文件", help="用文件内容替换正文（- 为从输入读取；原文先存为版本）")
    c = cmd("link", write)
    item(c)
    c.words("relation", words=notes.RELATION, metavar="关系", help="两者的关系")
    item(c, "target", "对方", "对方的标识、标题、型号或路径（同一个库或共享库）")
    c.add_argument("--pin", type=int, metavar="版本", help="指定引用的版本（默认对方当前版本）")
    c.add_argument("--remove", action="store_true", help="移除这条关联（不删除内容）")
    c = cmd("version", write)
    item(c)
    c.words("action", words=VERSION, metavar="动作", nargs="?", default="list", help="要做的动作（默认 list）")
    c.add_argument("numbers", metavar="版本", nargs="*", help="版本号（diff 可写两个，use 写一个）")
    c.add_argument("--note", metavar="说明", help="填写变更说明（save 时必填）")
    c.add_argument("--file", metavar="文件", help="指定新版原件（需在来源目录里，旧原件不动）")
    c = cmd("ai", write)
    item(c)
    c.words("--do", words=ai.ACTIONS, metavar="事项", action="append", help="指定要做的事（可重复，默认分类、标签和摘要）")
    c.words("--model", words=ai.MODELS, metavar="模型", help="交给模型处理（默认本地规则；发送前列出脱敏后的文字，另行确认）")
    c = cmd("export", write)
    c.add_argument("items", metavar="条目", nargs="*", help="要导出的条目（省略时按筛选条件）")
    filters(c)
    c.add_argument("-o", "--output", metavar="目录", help="指定导出目录（默认按日期新建，不覆盖已有文件）")
    c = cmd("lookup")
    c.add_argument("text", metavar="内容", nargs="+", help="产品条目、型号、项目或关键词（需指定一家公司）")
    c.words("--tool", words=TOOL, metavar="工具", action="append", help="仅查询该工具（可重复，默认全部）")
    c = cmd("refresh", write)
    c.epilog = "索引直接更新，不询问；写回项目库页面（重新生成、改链接）先列出改动再问。-n 两样都不做。\n每日任务 kb daily 没人看着，直接更新并写回。"
    c.add_argument("--library", metavar="库", help="仅更新该库（默认全部库）")
    c.add_argument("--rebuild", action="store_true", help="删除索引后重建（不影响笔记和原件）")
    c.add_argument("--no-ocr", action="store_true", help="跳过图片文字识别")
    c = cmd("check", write)
    c.add_argument("--fix", action="store_true", help="修正移动过的原件位置和重复标识（先列预览）")
    c = cmd("config", write)
    c.words("action", words=CONFIG, metavar="动作", nargs="?", default="show", help="要做的动作（默认 show）")
    c.add_argument("args", metavar="库名或设置", nargs="*", help="库名，或 设置=值（值留空为清除）").notes = {"设置": SETTING}
    c.add_argument("--dir", metavar="目录", help="指定库目录或来源目录（完整路径）")
    c.add_argument("--owner", metavar="公司", help="指定库所属的公司（留空为共享）")
    c.words("--default-level", words=notes.LEVEL, metavar="级别", help="指定默认级别（默认内部）")
    c.add_argument("--folder", metavar="目录", help="指定公司资料文件夹（核对外部查询结果用）")
    c.add_argument("--skip", metavar="名称", action="append", help="排除子目录或文件（可重复，可用 * 通配）")
    c = cmd("history")
    c.add_argument("--limit", type=int, default=20, metavar="条数", help="指定最多显示的条数（默认 20）")
    c.add_argument("--steps", action="store_true", help="列出每一步改动")
    c = cmd("undo", write)
    c.add_argument("id", metavar="编号", nargs="?", help="历史编号（默认最近一次）")
    usage.register(sub, [common])
    return top


DEFAULTS = {"json": False, "yes": False, "dry_run": False, "expect": None, "company": None, "level": "内部", "old_company": None, "old_pages": None, "library": None, "rebuild": False,
            "no_ocr": False, "fix": False}


def arguments(argv: list[str]) -> argparse.Namespace:
    tail = next((n for n, x in enumerate(reversed(argv)) if x not in ("-y", "--yes", "-n", "--dry-run", "--json")), 0)
    body, flags = argv[:len(argv) - tail], argv[len(argv) - tail:]
    if body[-1:] == ["run"] and (len(body) == 1 or "--kb" in body):
        argv = [*body[:-1], "refresh", *flags]  # 更早的写法
    daily = argv[-1:] == ["daily"] and (len(argv) == 1 or argv[-2] not in COMMANDS)
    a = parser().parse_args(argv[:-1] if daily else argv)
    for k, v in DEFAULTS.items():
        if not hasattr(a, k) or getattr(a, k) is None:
            setattr(a, k, v)
    if a.old_pages:  # 旧写法 --company <公司文件夹> --kb <页面目录>
        a.old_company, a.company = Path((a.company or [""])[0]), None
    if daily:
        a.command, a.run = "daily", cmd_daily
    return a


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    os.umask(0o077)
    try:
        if argv in (["--describe"], ["--describe-commands"], ["--print-completion"], ["--print-completion", "zsh"]):
            describe.emit(argv[0], parser())
            return 0
        if argv[:1] == ["_tui"]:
            from . import tui

            return tui.helper(argv[1:])
        if argv[:1] == ["_complete"] and len(argv) >= 2:
            return describe.complete(argv[1], argv[2:])
        a = arguments(argv)
        if a.command in usage.COMMANDS:
            return usage.render(a, describe.commands(parser()))
        a.cfg = config.load()
        a.scope = a.cfg.scope(a.company, a.level)
        if a.command is None:
            if tty() and not a.json and not a.old_pages:
                print(usage.overview(), end="\n\n")
            a.run = cmd_check if a.old_pages else cmd_home  # 旧写法 --kb 不带命令时仍是检查
        return a.run(a)
    except (KbError, OSError, sqlite3.DatabaseError) as e:
        text = str(e) if isinstance(e, KbError) else f"{e.strerror}：{guard.shown(e.filename or '')}" if isinstance(e, OSError) else "索引读不出：kb refresh --rebuild"
        if "--json" in argv:
            dump({"错误": text})
        else:
            print(f"✗ {text}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\n已取消", file=sys.stderr)
        return 130
    except BrokenPipeError:
        sys.stderr.close()
        return 141
