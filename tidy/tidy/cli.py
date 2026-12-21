"""命令行。改资料的命令都先列预览；终端里询问，脚本用 -y 执行。"""
from __future__ import annotations

import argparse
from . import usage
import json
import os
import re
import subprocess
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path

from . import TidyError, ai, archive, config, describe, dupes, external, filing, find, journal, learn, manual, paths, preview, protect, rename, store
from .config import Config, Scope

NOT_RUN = 3  # 没有执行（缺确认，或回答了不执行）
COMMANDS = {
    "sort": "整理散落或放错位置的文件",
    "rename": "按命名规则重命名文件",
    "archive": "将指定文件归档到指定目录",
    "ask": "处理待定问题（归位、指定目录或保留）",
    "find": "按名称查找文件（默认在 Work 中）",
    "dupes": "按内容查找重复文件（只看不动）",
    "keep": "固定文件的名字或位置",
    "rules": "查看或删除学到的归位规则",
    "check": "核对目录和 AGENTS.md 的表格",
    "health": "查看备份、磁盘空间和待定问题",
    "models": "列出归位建议可用的模型渠道",
    "history": "查看操作记录",
    "undo": "撤销一次操作",
}
GROUPS = [("整理归档", ["sort", "rename", "archive", "ask"]), ("查找与查重", ["find", "dupes"]), ("规则设置", ["keep", "rules"]), ("检查与记录", ["check", "health", "models", "history", "undo"])]
# -h 和 --describe-commands 共用
EXAMPLES = {
    "": ["tidy", "tidy sort -n", "tidy find 验收单"],
    "sort": ["tidy sort -n", "tidy sort --only 3 --only 5", "tidy sort --scope downloads --quarantine"],
    "rename": ["tidy rename -n", "tidy rename --scope documents", "tidy rename --root custom=~/Documents/资料 -n"],
    "archive": ["tidy archive ~/Downloads/验收单.docx --to ~/Documents/资料 -n", "tidy archive ~/Downloads/验收单.docx --to ~/Documents/资料 --new-version"],
    "ask": ["tidy ask", "tidy ask 3 place", "tidy ask 3 --to ~/Documents/资料"],
    "find": ["tidy find 滨江 验收", "tidy find 报价 --type 表格 --since 7d", "tidy find 验收单 --reveal --index 1"],
    "dupes": ["tidy dupes ~/Downloads", "tidy dupes --quarantine ~/Downloads/报价单副本.xlsx -n"],
    "keep": ["tidy keep", "tidy keep ~/Documents/资料/合同.docx --mode name", "tidy keep ~/Documents/资料/合同.docx --remove -n"],
    "rules": ["tidy rules", "tidy rules --remove 2 -n"],
    "check": ["tidy check"],
    "health": ["tidy health"],
    "models": ["tidy models"],
    "history": ["tidy history", "tidy history --json"],
    "undo": ["tidy undo", "tidy undo 20261219-101500 -n"],
}
HIDDEN = {"daily": "每天的命名检查（定时任务用）", "weekly": "每周的归位建议（定时任务用）", "preview": "预览一个文件（内部用）"}
SCOPES = {"work": "工作资料（iCloud 的 Work，可用 TIDY_WORK 指定）", "documents": "个人资料（文稿）", "downloads": "下载", "desktop": "桌面", "all": "全部范围"}
CHOICE = {"place": "放到建议的位置", "version": "作为新版本（已有的收进 旧版本/）", "keep": "保持原样，以后不再问", "clean": "移到隔离区（可撤销）",
          "rename": "按命名规则改名", "accept": "采用这条规则"}
ROOT = {"work": "按 Work 的规则", "documents": "按文稿的规则", "custom": "只按文件名规则（不要求顶层目录的写法）"}


# ── 输出和提问 ────────────────────────────────────

def width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def clean(text: object) -> str:
    """文件名里可能有换行和终端控制字符，显示时换掉。"""
    return "".join("�" if unicodedata.category(c) in ("Cc", "Cf", "Cs") else c for c in str(text))


def out(text: str = "", err: bool = False) -> None:
    print("\n".join(clean(x) for x in text.split("\n")), file=sys.stderr if err else sys.stdout, flush=True)


def dump(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str).encode("utf-8", "backslashreplace").decode())


def tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask(question: str) -> str:
    return input(f"{question}：").strip()


def tilde(p: Path | str) -> str:
    text, home = str(p), str(paths.real_dir(config.home()) or config.home())
    text = text.replace(f"{home}/Library/Mobile Documents/com~apple~CloudDocs", "icloud:")
    return "~" + text[len(home):] if text == home or text.startswith(home + "/") else text


def where(scopes: list[Scope]) -> list[dict]:
    return [{"名称": s.name, "标题": s.title, "路径": str(s.path)} for s in scopes]


def show_scopes(scopes: list[Scope], err: bool = False) -> None:
    out("范围  " + "、".join(f"{s.title}（{tilde(s.path)}）" if s.title != s.path.name or s.kind == "custom" else tilde(s.path) for s in scopes), err)


def agree(a: argparse.Namespace, question: str) -> bool:
    if a.dry_run:
        return False
    if a.yes:
        return True
    if a.json or not tty():
        return False
    return ask(f"{question}[y/N]").lower() in ("y", "yes", "是")


def refuse(a: argparse.Namespace, data: dict) -> int:
    """没有执行时的收尾：-n 返回 0；没有确认（不在终端又没加 -y，或回答不执行）返回 3。"""
    if a.json:
        dump(data | {"已执行": False})
    elif a.dry_run:
        out("（仅预览，没有执行）")
    else:
        out("没有执行" if tty() else "没有执行：不在终端里，确认无误后加 -y", err=True)
    return 0 if a.dry_run else NOT_RUN


def line(it: journal.Item) -> str:
    text = f"{it.src.name} → {it.dst.name if it.src.parent == it.dst.parent else tilde(it.dst)}"
    if len(it.moves) > 1:
        text += "；" + "；".join(f"已有的 {Path(s.source).name} → {Path(s.path).parent.name}/{Path(s.path).name}" for s in it.moves[:-1])
    return text


def row(it: journal.Item) -> dict:
    return {"编号": it.n, "原因": it.note, "步骤": [{"从": s.source, "到": s.path} for s in it.moves], "新建目录": [s.path for s in it.steps if s.kind == "mkdir"]}


def carry_out(a, cfg: Config, title: str, items: list[journal.Item], scopes: list[Scope], data: dict, *, explicit: bool = False,
              source: str = "", done: Callable[[str, list[journal.Item]], None] = lambda *_: None) -> int:
    """确认过之后：执行、记录、报告。"""
    def after(op: str, ok: list[journal.Item]) -> None:
        if source:
            with store.write() as con:
                for it in ok:
                    if "quarantine" not in it.dst.parts:
                        store.decide(con, it.src.name, it.dst.parent, "rule" if it.note.startswith("规则「") else source, op)
        done(op, ok)

    leaving = [it.src for it in items if it.basis is not None]
    op, ok, bad = journal.apply(title, journal.with_folders(items), [str(s.path) for s in scopes],
                                lambda it: filing.recheck(cfg, it, explicit=explicit, leaving=leaving), after)
    hints = external.after(cfg, [p for it in ok for p in (it.src, it.dst)]) if ok else []
    if a.json:
        dump(data | {"已执行": bool(ok), "操作": op, "完成": sorted(it.n for it in ok), "没做": [{"编号": it.n, "文件": str(it.src), "原因": why} for it, why in bad], "提示": hints})
    else:
        for it, why in bad:
            out(f"✗ {it.src.name}：{why}", err=True)
        out(f"✓ 完成 {len(ok)} 项" + (f"，没做 {len(bad)} 项" if bad else "") + (f"。撤销：tidy undo {op}" if ok else ""))
        for h in hints:
            out(f"! {h}", err=True)
    return 1 if bad else 0


# ── 查找 ──────────────────────────────────────────

def cmd_find(a) -> int:
    cfg = config.load()
    scopes = config.pick(cfg, a.scope, ("work",))
    if not scopes:
        raise TidyError(f"Work 不在：{cfg.missing.get('work')}")
    if not a.json and (a.scope or sys.stderr.isatty()):
        show_scopes(scopes, err=True)
    found = find.search(scopes, a.words, a.type, a.since or "", a.until or "")
    if a.index is not None and not (a.open or a.reveal):
        raise TidyError("--index 与 --open 或 --reveal 一起使用")
    if not found:
        place = "、".join(s.title for s in scopes)
        if a.json:
            dump({"范围": where(scopes), "结果": []})
        else:
            out(f"{place} 里没有名字含「{' '.join(a.words)}」的文件" + ("；搜正文用 kb find" if sys.stderr.isatty() else ""), err=True)
        return 1
    if a.open or a.reveal:
        if a.index is None and len(found) > 1:
            for n, p in enumerate(found, 1):
                print(f"{n}  {clean(p)}")
            out("请加 --index 编号 指定一个结果", err=True)
            return 2
        n = a.index if a.index is not None else 1
        if not 1 <= n <= len(found):
            raise TidyError(f"--index 编号应在 1–{len(found)} 之间")
        p = found[n - 1]
        dump({"范围": where(scopes), "结果": [str(p)]}) if a.json else print(p)
        return show_file(p, reveal=a.reveal)
    if a.json:
        dump({"范围": where(scopes), "结果": [str(p) for p in found]})
    else:
        print("\n".join(str(p) for p in found).encode("utf-8", "surrogateescape").decode("utf-8", "replace"))
    return 0


def show_file(p: Path, *, reveal: bool) -> int:
    return subprocess.run(["open", *(["-R"] if reveal else []), str(p)], check=False).returncode


def cmd_dupes(a) -> int:
    cfg = config.load()
    scopes = config.pick(cfg, [*(a.scope or []), *(str(Path(f).expanduser().absolute()) for f in a.folders)], ("work", "documents", "downloads", "desktop"))
    cfg = config.allow(cfg, scopes)
    protect.allow_scopes(cfg, scopes)
    if a.quarantine:
        return dupes_away(a, cfg, scopes)
    r = dupes.look(cfg, scopes)
    if a.json:
        dump({"范围": where(scopes), "看过": r.looked, "没核实": r.unchecked,
              "内容相同": [{"文件": [str(p) for p in g["files"]], "大小": g["size"], "说明": g["note"]} for g in r.same],
              "硬链接": [[str(p) for p in g] for g in r.links], "同名不同内容": [[str(p) for p in g] for g in r.namesakes], "相似版本": [[str(p) for p in g] for g in r.versions]})
        return 0
    show_scopes(scopes)
    for title, groups in (("内容完全相同", [(g["files"], g["note"] or "按内容核实") for g in r.same]), ("硬链接（同一个文件的几个名字，不占双份空间）", [(g, "") for g in r.links]),
                          ("同名，内容不同（不是重复）", [(g, "") for g in r.namesakes]), ("像同一份文件的不同版本（内容不同，不是重复）", [(g, "") for g in r.versions])):
        if groups:
            out(f"\n{title}：{len(groups)} 组")
        for g, note in groups:
            out(f"  {g[0].name}" + (f"（{note}）" if note else ""))
            for p in g:
                out(f"    {tilde(p)}")
    out(f"\n看过 {r.looked} 个文件" + (f"，{r.unchecked} 个还在 iCloud 或读不了，没有核实" if r.unchecked else "") + ("" if r.same else "，没有内容相同的"))
    if r.same:
        out("收走多余的一份：tidy dupes --quarantine <文件>（移到隔离区，可撤销）")
    return 0


def dupes_away(a, cfg: Config, scopes: list[Scope]) -> int:
    """把指明的重复文件移到隔离区；每个都要还有另一份相同的留在外面。"""
    items, pairs, gone = [], [], []
    for text in dict.fromkeys(a.quarantine):
        p = archive.source(cfg, text)
        if got := protect.guard(cfg, p) or protect.business(cfg, p):
            raise TidyError(f"不隔离 {p.name}：{got}")
        if protect.project(cfg, p):
            raise TidyError(f"不隔离 {p.name}：客户项目里的文件可能几个项目都要留")
        gone.append(p)
    for n, p in enumerate(gone, 1):
        others = [q for q in dupes.files([*{s.path: s for s in [*scopes, *cfg.filed()]}.values()], cfg)[0] if q not in gone]
        keep = _twin(p, others)
        if keep is None:
            raise TidyError(f"没有找到和它内容相同、会留下来的另一份：{p}")
        pairs.append(keep)
        items.append(journal.moving(p, filing.quarantine(p), n, "重复"))
        items[-1].basis = {"twin": str(keep)}
    data = {"范围": where(scopes), "改动": [row(i) | {"留下": str(k)} for i, k in zip(items, pairs)]}
    if not a.json:
        for i, k in zip(items, pairs):
            out(f"  {tilde(i.src)} → 隔离区（留下 {tilde(k)}）")
    if not agree(a, f"把这 {len(items)} 个移到隔离区？"):
        return refuse(a, data)
    return carry_out(a, cfg, "隔离重复文件", items, scopes, data, explicit=True)


def _twin(p: Path, others: list[Path]) -> Path | None:
    st = p.lstat()
    want = None
    for q in others:
        s = q.lstat()
        if s.st_size == st.st_size and (s.st_dev, s.st_ino) != (st.st_dev, st.st_ino):
            want = want or paths.digest(p)
            if paths.digest(q) == want:
                return q
    return None


# ── 归位 ──────────────────────────────────────────

SORT = ("work", "documents", "downloads", "desktop")


def analyze(cfg: Config, scopes: list[Scope], full: bool, sync: bool) -> filing.Found:
    """重新分析并存成当前方案。"""
    if sync:
        manual.sync(cfg)
    stamps = [store.get(f"filed_at:{s.path}") for s in scopes]
    since = None if full or not all(stamps) else min(float(x) for x in stamps)
    import time

    started = time.time()
    found = filing.analyze(cfg, scopes, since)
    filing.save(cfg, scopes, found)
    with store.write() as con:
        for s in scopes:
            store.put(con, f"filed_at:{s.path}", str(started))
    return found


def open_asks(cfg: Config, scopes: list[Scope] | None = None) -> list[store.Ask]:
    """还作数的待定问题：文件变了、没了的不算。"""
    out_ = []
    for q in store.asks():
        if q.kind != "rule":
            src = Path(q.data["src"])
            if not paths.lexists(src) or (q.kind == "place" and paths.changed(src, q.data["was"])) or (scopes is not None and not any(s.has(src) for s in scopes)):
                continue
        out_.append(q)
    return out_


def cmd_sort(a) -> int:
    cfg = config.load()
    scopes = config.pick(cfg, a.scope, SORT)
    cfg = config.allow(cfg, scopes)
    rows = [] if a.new or a.model else filing.current(scopes)
    if a.only and not rows:
        raise TidyError("--only 需要已有计划，请先 tidy sort -n")
    notes: list[tuple[Path, str]] = []
    reused = bool(rows) and (bool(a.only) or any(r.kind == filing.MOVE for r in rows) or a.quarantine) and not a.full
    if not reused:
        notes = analyze(cfg, scopes, a.full or a.new, a.scope is None).notes
        rows = filing.current(scopes)
    if a.model:
        use_model(a, cfg, scopes)
    asks = open_asks(cfg, scopes)
    if a.only and (bad := [n for n in a.only if n not in {r.n for r in rows}]):
        raise TidyError(f"方案里没有编号 {'、'.join(map(str, bad))}（或已经执行过）；tidy sort -n 查看")
    picked = [r for r in rows if not a.only or r.n in a.only]
    if a.only and not a.quarantine and (bad := [r.n for r in picked if r.kind == filing.CLEAN]):
        raise TidyError(f"编号 {'、'.join(map(str, bad))} 是清理建议，要移到隔离区得加 --quarantine")
    leaving = [r.src for r in picked if r.kind == filing.CLEAN] if a.quarantine else []
    why = {r.n: filing.state(r, leaving) for r in picked}
    todo = [r for r in picked if not why[r.n] and (r.kind == filing.MOVE or a.quarantine)]
    show = lambda r: {"编号": r.n, "文件": str(r.src), "目标": "隔离区" if r.kind == filing.CLEAN else str(r.dst), "原因": r.reason, "失效": why[r.n]}  # noqa: E731
    data = {"范围": where(scopes), "沿用上次方案": reused, "归位": [show(r) for r in picked if r.kind == filing.MOVE], "清理": [show(r) for r in picked if r.kind == filing.CLEAN],
            "待定": [{"编号": q.id, "问题": q.title, "文件": q.data.get("src", ""), "建议": q.data.get("dst", "")} for q in asks],
            "没动": [{"文件": str(p), "原因": t} for p, t in notes], "将执行": [r.n for r in todo]}
    if not a.json:
        show_scopes(scopes)
        if reused:
            out(f"用 {store.get('plan_at')} 的方案（--new 重新分析）")
        for title, kind in (("归位", filing.MOVE), ("清理建议（默认不动，加 --quarantine 才移到隔离区）", filing.CLEAN)):
            some = [r for r in picked if r.kind == kind]
            if some:
                out(f"\n{title}")
            for r in some:
                out(f"  {r.n}  {r.src.name} → {'隔离区' if kind == filing.CLEAN else tilde(r.dst)}　{r.reason}" + (f"　✗ {why[r.n]}" if why[r.n] else ""))
        if notes:
            out(f"\n没动（{len(notes)}）")
            for p, t in notes[:30]:
                out(f"  {p.name}：{t}")
            if len(notes) > 30:
                out(f"  … 共 {len(notes)} 个，--json 看全部")
        if asks:
            out(f"\n另有 {len(asks)} 件要你决定：tidy ask")
        if not rows and not asks:
            out("\n都放好了")
    stale = [r for r in picked if why[r.n]]
    if not todo:
        if a.json:
            dump(data | {"已执行": False})
        return 1 if stale and not a.dry_run else 0
    if not agree(a, f"移动这 {len(todo)} 个？"):
        return refuse(a, data)
    todo.sort(key=lambda r: r.kind != filing.CLEAN)  # 先清理：要留下的那份还在原处才核实得了，之后它可以归位
    code = carry_out(a, cfg, "整理归位", [filing.item(r) for r in todo], scopes, data, source="plan", done=lambda _, ok: filing.finish([i.n for i in ok]))
    return code or (1 if stale else 0)


def use_model(a, cfg: Config, scopes: list[Scope]) -> None:
    """请模型给待定文件提建议：先让用户看全部要发的内容，亲手输入「发送」。"""
    text, files, dirs, held = ai.payload(cfg, open_asks(cfg, scopes))
    if a.json or not tty():
        raise TidyError("--model 只能在终端里用：要先看过发送的内容并亲手确认，-y 不能代替")
    if not files or not dirs:
        out("没有可以发给模型的待定文件" + (f"（{held} 个名字敏感，不发送）" if held else ""))
        return
    out(f"将发给 {ai.MODELS[a.model]}，全文如下：\n\n{text}\n" + (f"\n另有 {held} 个文件名字敏感，不发送。" if held else ""))
    if a.dry_run or ask("输入「发送」才会发出，其他都算取消") != "发送":
        out("没有发送")
        return
    got = ai.accept(cfg, ai.send(cfg, a.model, text, ai.schema(files, dirs)), files, dirs)
    ai.record(got, cfg, a.model)
    out(f"收到 {len(got)} 条建议，都放进待定问题，由你决定")


# ── 待定 ──────────────────────────────────────────

def choices(cfg: Config, q: store.Ask) -> list[str]:
    """这个问题可以怎么答。"""
    if q.kind == "name":
        return ["keep", "rename"]
    if q.kind == "rule":
        return ["accept", "keep"]
    src, dst = Path(q.data["src"]), Path(q.data["dst"]) if q.data["dst"] else None
    got = []
    if dst:
        got = ["version"] if paths.lexists(dst) else ["place"] if not filing.target(cfg, src, dst) else []
    return [*got, "keep", "clean"]


def cmd_ask(a) -> int:
    if a.import_legacy:
        from . import legacy
        if a.id or a.to or a.choice:
            raise TidyError("导入和回答问题请分开运行")
        result = legacy.migrate()
        if not a.json:
            out(str(result))
        if result.get("已导入"):
            if a.json:
                dump(result)
            return 0
        if not agree(a, "导入旧待办和归位决定？"):
            return refuse(a, result)
        result = legacy.migrate(True)
        dump(result) if a.json else out(str(result))
        return 0
    cfg = config.load()
    asks = open_asks(cfg)
    if a.id is None:
        if a.json:
            dump([{"编号": q.id, "类别": q.kind, "问题": q.title, "文件": q.data.get("src", ""), "建议": q.data.get("dst", ""), "可选": choices(cfg, q)} for q in asks])
            return 0
        for q in asks:
            out(f"{q.id}  {q.title}")
            if q.data.get("dst") and q.kind == "place":
                out(f"     建议 {tilde(q.data['dst'])}")
            out("     " + "  ".join(f"{c} {CHOICE[c]}" for c in choices(cfg, q)))
        out("回答：tidy ask <编号> <选择>，或 tidy ask <编号> --to <目录>" if asks else "没有待定问题")
        return 0
    q = next((x for x in asks if x.id == a.id), None)
    if q is None:
        raise TidyError(f"没有待定问题 {a.id}（可能已经答过，或文件变了）；tidy ask 查看")
    if bool(a.choice) == bool(a.to):
        raise TidyError(f"要写一个选择（{'、'.join(choices(cfg, q))}），或用 --to 指定目录")
    if a.to and q.kind != "place":
        raise TidyError("只有归位问题能指定目录")
    if a.choice and a.choice not in choices(cfg, q):
        raise TidyError(f"这个问题不能选 {a.choice}；可选：{'、'.join(choices(cfg, q))}")
    return answer(a, cfg, q)


def answer(a, cfg: Config, q: store.Ask) -> int:
    said = a.choice or "to"
    data = {"编号": q.id, "问题": q.title, "选择": said}
    if said in ("keep", "accept"):
        if not a.json:
            out(f"  {q.title}\n  → {CHOICE[said] if q.kind != 'rule' or said == 'accept' else '不要这条规则'}")
        if not agree(a, "就这样定？"):
            return refuse(a, data)
        with journal.lock(), store.write() as con:
            if said == "accept":
                if not learn.allowed(cfg, Path(q.data["dst"])):
                    raise TidyError(f"规则的目录现在不能用：{q.data['dst']}")
                con.execute("INSERT INTO rule (word, folder, at, support) VALUES (?, ?, ?, ?)", (q.data["word"], q.data["dst"], store.now(), q.data["support"]))
            elif q.kind != "rule":
                store.keep(con, Path(q.data["src"]), "place" if q.kind == "place" else "name", "你选择保留")
            con.execute("UPDATE ask SET status = '已答', answer = ? WHERE id = ?", (said, q.id))
        dump(data | {"已执行": True}) if a.json else out("✓ 记下了")
        return 0
    src = archive.source(cfg, q.data["src"], only_file=False)
    if said == "clean":
        if got := protect.business(cfg, src) or (protect.project(cfg, src) and "客户项目里的文件"):
            raise TidyError(f"不隔离 {src.name}：{got}")
        item, notes = journal.moving(src, filing.quarantine(src), 1, "清理"), []
    elif said == "rename":
        dst = Path(q.data["dst"])
        if why := filing.target(cfg, src, dst):
            raise TidyError(why)
        item, notes = journal.moving(src, dst, 1, "改名"), []
    else:
        dst = archive.folder(cfg, a.to) / src.name if a.to else Path(q.data["dst"])
        p = archive.build(cfg, src, dst, version=said == "version", cross=a.cross)
        item, notes = p.item, p.notes
    data |= {"改动": row(item), "提示": notes}
    if not a.json:
        out(f"  {line(item) if said != 'clean' else f'{src.name} → 隔离区'}")
        for n in notes:
            out(f"  ! {n}")
    if not agree(a, "执行？"):
        return refuse(a, data)

    def done(_: str, __: list) -> None:
        with store.write() as con:
            con.execute("UPDATE ask SET status = '已答', answer = ? WHERE id = ?", (said, q.id))
            if said == "rename":
                store.unkeep(con, Path(q.data["dst"]))

    return carry_out(a, cfg, "回答待定问题", [item], [], data, explicit=True, source="ask" if said != "rename" else "", done=done)


# ── 改名、归档 ────────────────────────────────────

def roots(cfg: Config, a) -> list[Scope]:
    """--root 区域=路径（沿用旧写法），或 --scope；都不写就是 Work 和文稿。"""
    got = []
    for text in a.root or []:
        kind, eq, path = text.partition("=")
        if not eq or kind not in ROOT or not path:
            raise TidyError(f"--root 写成 work=路径 或 documents=路径，不是「{text}」")
        s = config.adhoc(cfg, Path(path).expanduser(), kind)
        base = cfg.scopes.get(kind) or config.load_scope(kind)
        got.append(s if cfg.of(s.path) or not base else Scope(kind, base.title, s.path, kind, base.skip, base.shelves, base.tag_top))
    if a.scope:
        got += config.pick(cfg, a.scope, ())
    for s in got:
        if s.kind == "inbox" and a.scope != ["all"]:
            raise TidyError(f"{s.title}是收件箱，不按规则改名；归位用 tidy sort")
    return [s for s in got if s.kind != "inbox"] or config.pick(cfg, None, ("work", "documents"))


def cmd_rename(a) -> int:
    cfg = config.load()
    scopes = roots(cfg, a)
    cfg = config.Config(**{**cfg.__dict__, "scopes": {**{k: s for k, s in cfg.scopes.items() if s.path not in {x.path for x in scopes}}, **{f"{n}:{s.name}": s for n, s in enumerate(scopes)}}})
    if not a.root and not a.scope:
        manual.sync(cfg)
    plan = rename.build(cfg, scopes, store.kept("name"))
    moves = sum(i.note == "移到旧版本" for i in plan.items)
    data = {"范围": where(scopes), "改动": [row(i) for i in plan.items], "没动": [{"文件": str(p), "原因": why} for p, why in plan.notes], "没读到链接的文档": plan.unread}
    if not a.json:
        show_scopes(scopes)
        for i in plan.items:
            out(f"  {i.src.name} → {i.dst.name if i.note == '改名' else '旧版本/' + i.dst.name}")
        for p, why in plan.notes:
            out(f"  ! {p.name}：{why}")
        if plan.unread:
            out(f"  ! {plan.unread} 个文档读不了或还在 iCloud，它们引用的文件可能没有认出来")
        out(f"将改名 {len(plan.items) - moves}，移到旧版本 {moves}，需人工处理 {len(plan.notes)}")
    if not plan.items:
        if a.json:
            dump(data | {"已执行": False})
        return 0
    if not agree(a, f"改这 {len(plan.items)} 个？"):
        return refuse(a, data)
    return carry_out(a, cfg, "按规则改名", plan.items, scopes, data)


def cmd_archive(a) -> int:
    cfg = config.load()
    p = archive.plan(cfg, a.file, a.to, name=a.name or "", rule=a.rule, version=a.new_version, cross=a.cross)
    data = {"来源": str(p.item.src), "目标": str(p.item.dst), "方式": p.kind, "改动": row(p.item), "提示": p.notes}
    if not a.json:
        out(f"  {tilde(p.item.src)}\n  → {tilde(p.item.dst)}")
        for s in p.item.moves[:-1]:
            out(f"  已有的 {Path(s.source).name} → {filing.OLD_VERSIONS}/{Path(s.path).name}")
        for n in p.notes:
            out(f"  ! {n}")
    if not agree(a, "移动？"):
        return refuse(a, data)
    return carry_out(a, cfg, "归档文件", [p.item], [], data, explicit=True, source="archive")


# ── 固定、规则 ────────────────────────────────────

def cmd_keep(a) -> int:
    cfg = config.load()
    if not a.files:
        got = [{"文件": r[0], "方式": r[1], "原因": r[2]} for r in store.rows("SELECT path, mode, why FROM keep ORDER BY since DESC")]
        if a.json:
            dump(got)
        else:
            for r in got:
                out(f"{r['方式']:<6} {tilde(r['文件'])}　{r['原因']}")
            if not got:
                out("没有固定的文件")
        return 0
    found = [paths.entry(Path(f)) for f in a.files]
    for p in found:
        if cfg.of(p) is None:
            raise TidyError(f"不在任何范围里：{p}")
    modes = ("name", "place") if a.mode == "all" else (a.mode,)
    kept = {m: store.kept(m) for m in ("name", "place")}
    if a.remove:
        todo = [p for p in found if any(store.ident(p) in k for k in kept.values())]
    else:
        todo = [p for p in found if any(store.ident(p) not in kept[m] for m in modes)]
    what = "取消固定（不动文件）" if a.remove else store.KEEP[a.mode]
    data = {"文件": [str(p) for p in found], "方式": "取消" if a.remove else a.mode, "将改": [str(p) for p in todo]}
    if not todo:
        dump(data | {"已执行": False}) if a.json else out("没有要改的：" + ("都没有固定过" if a.remove else "已经固定了"))
        return 0
    if not a.json:
        for p in todo:
            out(f"  {tilde(p)}：{what}")
    if not agree(a, f"{'取消固定' if a.remove else '固定'}这 {len(todo)} 个？"):
        return refuse(a, data)
    with journal.lock(), store.write() as con:
        for p in todo:
            if a.remove:
                store.unkeep(con, p)
            else:
                store.keep(con, p, a.mode, "你指定的")
    if a.json:
        dump(data | {"已执行": True})
    else:
        out(f"✓ {'已取消固定' if a.remove else '已固定'} {len(todo)} 个" + ("" if a.remove else "；取消：tidy keep <文件> --remove"))
    return 0


def cmd_rules(a) -> int:
    cfg = config.load()
    got = store.rules()
    if a.remove is not None:
        rule = next((r for r in got if r[0] == a.remove), None)
        if rule is None:
            raise TidyError(f"没有规则 {a.remove}；tidy rules 查看编号")
        _, word, folder, support = rule
        data = {"删除": a.remove, "规则": {"含": word, "目录": str(folder), "依据": support}}
        if not a.json:
            out(f"  删除规则 {a.remove}：名字含「{word}」→ {tilde(folder)}（文件不动，删除后不能撤销）")
        if not agree(a, "删除这条规则？"):
            return refuse(a, data)
        with journal.lock(), store.write() as con:
            if not con.execute("DELETE FROM rule WHERE id = ? AND word = ? AND folder = ?", (a.remove, word, str(folder))).rowcount:
                raise TidyError(f"规则 {a.remove} 刚才变了，没有删除；tidy rules 重新查看")
        dump(data | {"已执行": True}) if a.json else out("✓ 已删除这条规则（文件不动）")
        return 0
    if a.json:
        dump([{"编号": n, "含": w, "目录": str(f), "依据": s, "可用": learn.allowed(cfg, f)} for n, w, f, s in got])
        return 0
    for n, w, f, s in got:
        out(f"{n}  名字含「{w}」→ {tilde(f)}（{s} 次归位）" + ("" if learn.allowed(cfg, f) else "　! 目录现在不能用"))
    if not got:
        out("还没有规则；同一类文件归位三次以后，tidy ask 会问要不要定")
    return 0


# ── 记录 ──────────────────────────────────────────

def cmd_history(a) -> int:
    if a.legacy:
        from . import legacy
        records = legacy.history(a.id)
        if a.json:
            dump(records)
        else:
            for r in records:
                out("{编号}  {时间}  {类别}  {状态}".format(**r))
        return 0
    if a.id:
        op = journal.find(a.id)
        bad = journal.conflicts(op)
        rows = [{"状态": s["state"], "从": s["source"], "到": s["path"], "不能撤销": bad.get(n, "")} for n, s in enumerate(op["steps"]) if s["kind"] == "move"]
        if a.json:
            dump({"编号": op["id"], "时间": op["time"], "操作": op["title"], "状态": op["status"], "改动": rows})
            return 0
        out(f"{op['id']}  {op['title']}  {op['status']}")
        for r in rows:
            out(f"  {r['状态']}  {tilde(r['从'])} → {tilde(r['到'])}" + (f"　! {r['不能撤销']}" if r["不能撤销"] else ""))
        return 0
    ops = journal.operations()[:50]
    rows = [{"编号": o["id"], "时间": o["time"][:19], "操作": o["title"], "状态": o["status"], "个数": sum(s["kind"] == "move" and s["state"] != "没做" for s in o["steps"]),
             "可撤销": journal.undoable(o)} for o in ops]
    if a.json:
        dump(rows)
    else:
        for r in rows:
            out(f"{r['编号']}  {r['操作']}  {r['个数']} 个  {r['状态']}")
        if not rows:
            out("还没有操作记录")
    return 0


def cmd_undo(a) -> int:
    if a.legacy:
        from . import legacy
        if not a.id:
            return cmd_history(a)
        items = legacy.plan(a.id)
        data = {"旧编号": a.id, "改动": [row(i) for i in items]}
        if not a.json:
            for i in items:
                out(f"{i.src} → {i.dst}")
        if not agree(a, "退回旧操作（旧移动记录没有内容指纹，请先核实文件）？"):
            return refuse(a, data)
        result = legacy.undo(a.id, items)
        dump(result) if a.json else out(str(result))
        return int(bool(result["失败"]))
    if not a.id:
        ops = [o for o in journal.operations() if journal.undoable(o)][:20]
        if a.json:
            dump([{"编号": o["id"], "操作": o["title"], "时间": o["time"][:19]} for o in ops])
        else:
            for o in ops:
                out(f"tidy undo {o['id']}  {o['title']}")
            if not ops:
                out("没有可以撤销的操作")
        return 0
    op = journal.find(a.id)
    if not journal.undoable(op):
        raise TidyError(f"操作 {a.id} 没有可以撤销的改动（{op['status']}）")
    bad = journal.conflicts(op)
    back = journal.returns(op, bad)
    data = {"编号": a.id, "操作": op["title"], "退回": [{"从": x, "到": y} for x, y in back], "不能退回": list(bad.values())}
    if not a.json:
        for x, y in back:
            out(f"  {tilde(x)} → {tilde(y)}")
        for why in bad.values():
            out(f"  ✗ {why}", err=True)
    if not back:
        dump(data | {"已执行": False}) if a.json else out("都不能撤销，没有改动", err=True)
        return 0 if a.dry_run else 1
    if not agree(a, f"退回这 {len(back)} 个？"):
        return refuse(a, data)
    count, why = journal.undo(a.id)
    cfg = config.load()
    hints = external.after(cfg, [Path(y) for _, y in back])
    if a.json:
        dump(data | {"已执行": True, "退回个数": count, "不能退回": why, "提示": hints})
    else:
        out(f"✓ 退回了 {count} 个" + (f"，{len(why)} 处没有退回" if why else ""))
        for h in hints:
            out(f"! {h}", err=True)
    return 1 if why else 0


# ── 定时任务和内部用的 ────────────────────────────

def cmd_models(a):
    dump(ai.MODELS) if a.json else out("\n".join(f"{k}  {v}" for k, v in ai.MODELS.items()))
    return 0


def cmd_check(a):
    from dataclasses import asdict
    from . import layout

    spec = layout.load()
    findings = layout.check_tree(spec) + layout.check_agents(spec)[0]
    if a.json:
        dump([asdict(f) for f in findings])
    else:
        for f in findings:
            out(f"{f.where}  {f.text}")
        out(f"检查了 {len(spec.scopes)} 个目录")
    return int(any(f.level == "error" for f in findings))


def cmd_health(a):
    from dataclasses import asdict
    from . import health

    h = health.measure(len(open_asks(config.load())))
    line, details = health.report(h, health.load_last())
    dump(asdict(h)) if a.json else out("\n".join([line, *details]))
    return 0


def cmd_daily(a) -> int:
    """按配置执行每日命名检查。"""
    cfg = config.load()
    if a.yes and cfg.owner != "tidy":
        raise TidyError("定时改名已停用，启用请在配置里写 [jobs] owner = 'tidy'")
    return cmd_rename(argparse.Namespace(root=None, scope=None, yes=a.yes, dry_run=not a.yes, json=a.json))


def cmd_weekly(a) -> int:
    """每周：只出建议，从不移动文件，从不用模型。"""
    cfg = config.load()
    scopes = config.pick(cfg, None, SORT)
    analyze(cfg, scopes, False, True)
    rows, asks = filing.current(scopes), open_asks(cfg, scopes)
    n = {k: sum(r.kind == k for r in rows) for k in (filing.MOVE, filing.CLEAN)}
    text = f"归位建议 {n[filing.MOVE]}，清理建议 {n[filing.CLEAN]}，待定 {len(asks)}"
    dump({"范围": where(scopes), "归位": n[filing.MOVE], "清理": n[filing.CLEAN], "待定": len(asks), "已执行": False}) if a.json else out(text + "。查看：tidy sort -n、tidy ask")
    if cfg.owner == "tidy" and os.environ.get("TIDY_SCHEDULED") and (rows or asks):
        external.notify(text)
    return 0


def cmd_preview(a) -> int:
    if a.src:
        out(preview.text(Path(a.src).expanduser().absolute(), a.dst))
    return 0


def status(cfg: Config) -> dict:
    """现状：只看 tidy 自己的记录，不翻目录，不写东西。"""
    rows = filing.current()
    return {"范围": where(list(cfg.scopes.values())), "不在": {config.load_title(k): str(v) for k, v in cfg.missing.items()}, "上次分析": store.get("plan_at") or "",
            "归位建议": sum(r.kind == filing.MOVE for r in rows), "清理建议": sum(r.kind == filing.CLEAN for r in rows), "待定问题": len(open_asks(cfg)),
            "中断的操作": [o["id"] for o in journal.operations() if o["status"] in ("执行中", "撤销中", "中断") and journal.undoable(o)]}


def status_lines(s: dict) -> list[str]:
    rows = [f"范围      {'、'.join(x['标题'] for x in s['范围']) or '（都不在）'}" + (f"；不在：{'、'.join(s['不在'])}" if s["不在"] else ""),
            f"归位建议  {s['归位建议']} 条，清理建议 {s['清理建议']} 条" + (f"（{s['上次分析'][:16].replace('T', ' ')} 分析）" if s["上次分析"] else "（还没有分析过）"),
            f"待定问题  {s['待定问题']} 个"]
    return rows + [f"! 操作 {x} 上次中断了：tidy history {x} 查看，tidy undo {x} 退回" for x in s["中断的操作"]]


def next_step(s: dict) -> tuple[str, str]:
    """最该先做的一件事：能直接运行的命令和原因。"""
    if s["中断的操作"]:
        return f"tidy undo {s['中断的操作'][0]}", "退回上次中断的操作（先列预览再问）"
    if not s["范围"]:
        return "TIDY_WORK=<目录> tidy sort -n", f"临时指定资料目录；长期使用写进 {tilde(config.config_file())}"
    if s["待定问题"]:
        return "tidy ask", "回答待定问题"
    if s["归位建议"]:
        return "tidy sort", "按建议归位（先列预览再问）"
    if s["清理建议"]:
        return "tidy sort --quarantine", "将清理建议移到隔离区（先列预览再问）"
    if not s["上次分析"]:
        return "tidy sort -n", "第一次使用：看看有什么要归位，不移动文件"
    return "tidy sort --new -n", "没有要处理的；有新文件时重新分析"


def home_lines(s: dict) -> list[str]:
    """不带参数时的现状和下一步，选择界面也用它。"""
    command, why = next_step(s)
    return [*status_lines(s), f"下一步    {command}  {why}"]


# ── 参数 ──────────────────────────────────────────

ARG_ERRORS = [(r"^argument ([^:]+): ", r"\1："), (r"invalid choice: (.+?) \(choose from (.*)\)", r"没有 \1；可选：\2"), (r"invalid int value: (.*)", r"要写数字，不是 \1"),
              (r"expected (?:one|at least one) argument", "后面要写一个值"), (r"unrecognized arguments: .*", "有不认识的参数"), (r"not allowed with argument (\S+)", r"不能和 \1 一起用"),
              (r"the following arguments are required: ", "缺少：")]


COMMANDS.update(usage.COMMANDS)
GROUPS.append(("使用说明", list(usage.COMMANDS)))
EXAMPLES.update(usage.EXAMPLES)


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kw):
        super().__init__(*args, **{**kw, "add_help": False, "allow_abbrev": False, "formatter_class": argparse.RawDescriptionHelpFormatter})
        self._optionals.title, self._positionals.title = "选项", "参数"

    def error(self, message: str):
        for pattern, text in ARG_ERRORS:
            message = re.sub(pattern, text, message)
        raise TidyError(f"{message}\n用法见 {self.prog} -h")

    def format_help(self) -> str:
        text = super().format_help().replace("usage: ", "用法：", 1)
        name = self.prog.partition(" ")[2]
        if not name:  # 命令按用途分组
            groups = "\n".join(f"{title}\n" + "".join(f"  {n:<9} {COMMANDS[n]}\n" for n in names) for title, names in GROUPS)
            text = re.sub(r"^命令:\n(?:[ ]+.*\n)+", lambda _: groups, text, flags=re.M)
        text = re.sub(r"^(参数|选项):$", r"\1", text, flags=re.M)
        return text if name in HIDDEN else f"{text.rstrip()}\n\n示例\n" + "".join(f"  {x}\n" for x in EXAMPLES[name])


def words(action: argparse.Action, table: dict[str, str], title: str = "") -> argparse.Action:
    """参数的固定词和说明，-h 和 Tab 都用它。"""
    action.words, action.words_title = table, title or action.metavar
    return action


def parser() -> Parser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-h", "--help", action="help", help="显示用法")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON")
    write = argparse.ArgumentParser(add_help=False)
    write.add_argument("-n", "--dry-run", action="store_true", help="仅预览改动，不执行")
    write.add_argument("-y", "--yes", action="store_true", help="跳过确认，直接执行")
    top = Parser(prog="tidy", parents=[common], description="tidy：整理文件：归位、命名、查找、查重",
                 epilog="显示现状、下一步和常用任务。\n"
                        "改动都先列出预览再问：-n 仅预览，-y 跳过确认（仍会核对）；不在终端又没加 -y 时不执行。\n"
                        "从不删除文件：清理只移到隔离区，可以撤销。\n"
                        "退出码：0 完成或仅预览，1 有没做成的或没找到，2 出错，3 没有执行（缺确认），130 取消。\n"
                        "设置：~/.config/tidy-cli/config.toml，记录：~/.local/state/tidy-cli。\n"
                        "--describe、--describe-commands 供 can 读取，--print-completion [zsh] 输出补全。")
    sub = top.add_subparsers(dest="command", metavar="<命令>", title="命令", parser_class=Parser)

    def cmd(name: str, *parents, more: str = "") -> Parser:
        hidden = name in HIDDEN
        text = HIDDEN.get(name) or COMMANDS[name]
        c = sub.add_parser(name, **({} if hidden else {"help": text}), description=f"tidy {name}：{text}", epilog=more, parents=[common, *parents])
        c.set_defaults(run=globals()[f"cmd_{name}"])
        return c

    def scope(c: Parser, default: str) -> None:
        words(c.add_argument("--scope", metavar="范围", action="append", help=f"指定范围或目录（可重复，默认 {default}）"), SCOPES)

    c = cmd("sort", write, more="-y 只执行归位，不包括清理建议。放哪里拿不准的、换公司的都放进 tidy ask，不替你选。")
    c.add_argument("--new", action="store_true", help="重新生成归位建议")
    c.add_argument("--only", metavar="编号", type=int, action="append", help="仅执行指定编号的建议（可重复，其余保留）")
    c.add_argument("--full", action="store_true", help="检查全部文件（默认仅检查有改动的文件）")
    c.add_argument("--quarantine", action="store_true", help="同时将清理建议移到隔离区（可撤销，不删除）")
    words(c.add_argument("--model", metavar="模型", choices=list(ai.MODELS), help="请模型给待定文件提建议（默认不用，发送前需亲手确认）"), ai.MODELS)
    scope(c, "Work、文稿、下载、桌面")
    c = cmd("rename", write, more="同时将旧版文件移到 旧版本/。被引用的、已签的合同、手动定的名字不改。")
    words(c.add_argument("--root", metavar="区域=路径", action="append", help="指定区域和目录，如 work=…（可重复，默认 Work 和文稿）"), ROOT, "区域")
    scope(c, "Work、文稿")
    c = cmd("archive", write, more="移动这一个文件，原处不留副本；目录要已经在。同名文件不覆盖。不分析、不登记业务数据：登记项目资料用 project add，收录笔记用 kb add。")
    c.add_argument("file", metavar="文件", help="待归档的单个文件")
    c.add_argument("--to", metavar="目录", required=True, help="目标目录（需已存在，在归档范围内）")
    c.add_argument("--name", metavar="文件名", help="指定新文件名（不能换扩展名）")
    c.add_argument("--rule", action="store_true", help="按命名规则改名（默认保留原名）")
    c.add_argument("--new-version", action="store_true", help="已有同名文件时作为新版本（已有的收进 旧版本/）")
    c.add_argument("--cross", action="store_true", help="允许换公司、换项目或换范围（默认拒绝）")
    c = cmd("ask", write)
    c.add_argument("--import-legacy", action="store_true", help="导入旧待办和归位决定（不移动文件）")
    c.add_argument("id", metavar="编号", type=int, nargs="?", help="待定问题的编号（不写则列出全部）")
    words(c.add_argument("choice", metavar="选择", nargs="?", choices=list(CHOICE), help="选择处理方式"), CHOICE)
    c.add_argument("--to", metavar="目录", help="指定目标目录（需已存在）")
    c.add_argument("--cross", action="store_true", help="允许换公司、换项目或换范围（默认拒绝）")
    c = cmd("find", more="只搜文件名和路径；搜正文用 kb find。")
    c.add_argument("words", metavar="词", nargs="*", help="匹配文件名中的全部关键词，忽略大小写")
    words(c.add_argument("--type", metavar="类型", action="append", help="指定文件类型或扩展名，如 .dwg（可重复）"), {k: v[0] for k, v in find.TYPES.items()})
    c.add_argument("--since", metavar="日期", help="仅列出该日期之后改过的（如 2026-12-01、7d）")
    c.add_argument("--until", metavar="日期", help="仅列出该日期之前改过的（含当天）")
    how = c.add_mutually_exclusive_group()
    how.add_argument("--open", action="store_true", help="打开匹配文件")
    how.add_argument("--reveal", action="store_true", help="在访达中定位文件")
    c.add_argument("--index", metavar="编号", type=int, help="指定要打开或定位的结果编号")
    scope(c, "Work")
    c = cmd("dupes", write, more="按内容核实。同名不同内容、硬链接、相似版本分开列出，都不算重复。")
    c.add_argument("folders", metavar="目录", nargs="*", help="要查找的目录（默认 Work、文稿、下载、桌面）")
    c.add_argument("--quarantine", metavar="文件", action="append", help="将指定的重复文件移到隔离区（可重复，需有另一份相同的）")
    scope(c, "Work、文稿、下载、桌面")
    c = cmd("keep", write)
    c.add_argument("files", metavar="文件", nargs="*", help="要固定的文件或目录（不写则列出已固定的）")
    words(c.add_argument("--mode", metavar="方式", choices=list(store.KEEP), default="all", help="指定固定方式（默认 all）"), store.KEEP)
    c.add_argument("--remove", action="store_true", help="取消固定（不动文件）")
    c = cmd("rules", write)
    c.add_argument("--remove", metavar="编号", type=int, help="删除一条规则（不动文件，不能撤销）")
    cmd("health")
    cmd("models")
    cmd("check")
    c = cmd("history")
    c.add_argument("--legacy", action="store_true", help="查看旧操作记录")
    c.add_argument("id", metavar="编号", nargs="?", help="操作编号（不写则列出最近的）")
    c = cmd("undo", write, more="之后又改过的文件、里面有新增或改动的目录、原位置被占的不退回，其余照退。处理好后可以再撤销一次。")
    c.add_argument("id", metavar="编号", nargs="?", help="操作编号（不写则列出可以撤销的）")
    c.add_argument("--legacy", action="store_true", help="退回旧操作（保留原日志和空目录）")
    for job in (cmd("daily", write), cmd("weekly")):
        job.add_argument("--scheduled", action="store_true", help="运行配套定时检查")
    c = cmd("preview")
    c.add_argument("src", metavar="文件")
    c.add_argument("dst", metavar="目标", nargs="?", default="")
    for c in {id(c): c for c in sub.choices.values()}.values():  # 固定词逐个写进 -h
        tables = [f"{x.words_title}：\n" + "\n".join(f"  {k}{' ' * max(2, 12 - width(k))}{v}" for k, v in x.words.items()) for x in c._actions if hasattr(x, "words")]
        c.epilog = "\n\n".join([*tables, *([c.epilog] if c.epilog else [])])
    usage.register(sub, [common])
    return top


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv[:1] and argv[0] in ("--describe", "--describe-commands", "--print-completion") and argv[1:] in ([], ["zsh"]):
            describe.emit(argv[0], parser())
            return 0
        if argv[:2] == ["_complete", "history"]:
            for op in journal.operations()[:50]:
                if argv[2:] != ["undo"] or journal.undoable(op):
                    print(f"{op['id']}:{' '.join(op['title'].split())}")
            return 0
        if argv[:1] == ["format"]:
            argv[0] = "rename"
        if new := describe.gone(argv):
            raise TidyError(f"旧写法 tidy {argv[0]} 现在是：{new}")
        a = parser().parse_args(argv)
        for k in ("json", "yes", "dry_run"):
            if not hasattr(a, k):
                setattr(a, k, False)
        if a.command in usage.COMMANDS:
            return usage.render(a, describe.commands(parser()))
        if a.command is None:
            if tty() and not a.json:
                print(usage.overview(), end="\n\n")
            s = status(config.load())
            command, why = next_step(s)
            dump(s | {"下一步": {"命令": command, "说明": why}}) if a.json else out("\n".join(home_lines(s)))
            return 0
        if getattr(a, "scheduled", False):
            if a.dry_run:
                raise TidyError("预览请用 tidy daily -n")
            from . import jobs
            return jobs.run(a.command, a.yes)
        return a.run(a)
    except BrokenPipeError:
        sys.stderr.close()
        return 141
    except (TidyError, OSError) as e:
        text = str(e) if isinstance(e, TidyError) else f"{e.strerror or type(e).__name__}：{e.filename or ''}"
        dump({"错误": text}) if "--json" in argv else out(f"✗ {text}", err=True)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\n已取消", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
