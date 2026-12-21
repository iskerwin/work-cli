"""reimb：收票、配报销表、凑定额、打包、归档。"""

from __future__ import annotations

import argparse
import copy
import io
from contextlib import redirect_stdout
import json
import re
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from datetime import date
from pathlib import Path

from . import book, confirm, manual, review, inspectors, claims, config, cover, daily, store, ui, work
from .base import month_of, today, CLAIM, KINDS, QUOTA, Stop, now, tilde, yuan
from .claims import Answers, Work
from .home import HANDED, MONTH, NOT_YET, PAID_STATE, STATE_NAME, State, describe, load, ref
from .work import key

ONLY = {"定额": (QUOTA,), "费用": (CLAIM,)}


# ── the one way a command writes ──


def confirmed(a: argparse.Namespace, what: str, more: str = "") -> str:
    """y to go ahead, empty not to, or what else the user typed when `more` is offered.
    The rules and messages are confirm.py's, shared by every tool; `stopped` gives the exit code when it is empty."""
    if a.dry_run:
        if getattr(a, "cmd", None) == "import":
            print("仅预览，未导入" if a.import_blocked else "仅预览，未导入。确认范围无误后，去掉 -n 或 --dry-run 再运行")
        else:
            print(confirm.PREVIEW)
        return ""
    if not more:
        return "y" if confirm.agree(a, what, ui.tty()) else ""
    if a.yes:
        return "y"
    if getattr(a, "json", False) or not ui.tty():
        print(confirm.NO_TERMINAL, file=sys.stderr)
        return ""
    said = ui.ask(f"{what}？[y/N{more}]")
    if ui.yes(said):
        return "y"
    if said and said.lower() not in ("n", "no", "否"):
        return said
    print(confirm.DECLINED, file=sys.stderr)
    return ""


def stopped(a: argparse.Namespace, pending: bool = False) -> int:
    """Exit code when nothing was written: 0 for -n (1 when something waits on the user), 3 otherwise."""
    if a.dry_run:
        return int(pending)
    return confirm.NOT_RUN


def write(a: argparse.Namespace, what: str, plan, ans: Answers | None = None, more: str = "", typed=None, strict: bool = False,
          recover=None) -> int:
    """Plan on a copy of the state, show it, ask, commit. `typed` takes a correction typed at the question, and the plan
    is worked out again with it. `strict`: exit 1 when something was held back. `recover` gives the records
    to start from when records.json is gone; without it nothing is written then. The lock is held from reading to committing."""
    cfg = config.load()
    home, ans = cfg.need(), ans or Answers()
    with nullcontext() if a.dry_run else store.lock(home):
        if a.dry_run and store.interrupted(home):
            raise Stop("上次的操作中途断了；先不带 -n 运行一次，会自动还原")
        if not a.dry_run and (said := store.recover(home)):
            print(said)
        base = load(cfg, recover(home) if recover else None)
        sync_files = False
        if not config.LEGACY and not recover:
            saved = store.read(home)
            # mtime is only a cache hint (notably after extracting ZIP members).
            sync_files = any(saved["invoices"].get(i, {}).get("use") != v["use"] or
                             [f["path"] for f in saved["invoices"][i]["files"]] != [f["path"] for f in v["files"]]
                             for i, v in base.invoices.items())
            sync_files |= a.cmd == "check" and base.claims != saved["claims"]
        if base.blocked:
            raise Stop(base.blocked)
        while True:
            st = State(cfg, home, copy.deepcopy(base.rec), base.reader, list(base.problems))
            w = Work(st, store.Txn(home, " ".join(["reimb", *sys.argv[1:]]) or what), ans)
            plan(w)
            init = a.cmd == "collect" and bool(st.invoices) and not config.LEGACY and not (home / config.READY).exists()
            if init:
                w.lines.append("建立可分配和待提交目录")
            if sync_files:
                w.lines.append("同步访达中的文件变动")
            st.settle(w.txn)
            a.data = {"步骤": list(w.lines), "异常": list(w.warn),
                      "待配": {m: items for m in st.claims if (items := inspectors.choices(st, m))}}
            if base.restored and not recover:
                w.lines.insert(0, "· 记录文件不见了，用最后一份备份放回去（内容完整）")
            for line in w.lines:
                print(line)
            for line in w.warn:
                print(f"! {line}")
            if not w.txn.steps and st.rec == base.rec and not (recover or base.restored or sync_files or init):
                print("没有要改的")
                if not a.dry_run:
                    base.reader.save()
                    if a.cmd not in ("check", "sort"):
                        say_next(load(cfg), [])
                return int(strict and bool(w.warn))
            go = confirmed(a, f"确认只导入 {w.cutoff} 起的明细" if w.cutoff else what, "" if w.cutoff else more)
            if not go:  # previewed or not confirmed: -n still reports what is held back, otherwise 3
                return stopped(a, strict and bool(w.warn))
            if go == "y":
                break
            try:
                typed(go)
            except Stop as e:
                print(e)
            print()
        if not config.LEGACY:
            for folder in (config.READY, "待分配", config.OPEN, "模板"):
                (home / folder).mkdir(exist_ok=True)
        w.txn.commit(st.rec)
        a.executed = True
        st.reader.save()
    if getattr(a, "cmd", None) == "import":
        print(f"✓ 已导入 {a.import_month}，本次未提交财务")
        print(f"文件夹  {tilde((home / st.claims[a.import_month]['book']).parent)}")
        if not claims.pending(st):
            print(f"剩余分配  reimb sort {a.import_month}    查看明细  reimb show {a.import_month}")
        else:
            print(f"核对后运行 reimb sort    查看明细  reimb show {a.import_month}")
        return 0
    print("✓ 完成" + (f"；还有 {len(w.warn)} 件事要你处理" if w.warn else ""))
    if a.cmd not in ("check", "sort"):
        say_next(load(cfg), [])
    return int(strict and bool(w.warn))


def say_next(st: State, found: list[work.Found]) -> None:
    if step := work.next_step(st, found):
        print(f"\n下一步    {step}")


def month(s: str) -> str:
    if not MONTH.fullmatch(s):
        raise argparse.ArgumentTypeError(f"月份写成 YYYYMM：{s}")
    return s


def import_date(s: str) -> str:
    try:
        if date.fromisoformat(s).isoformat() == s:
            return s
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("日期写成 YYYY-MM-DD，例如 2026-10-27")


def import_month(s: str) -> str:
    if "-" not in s:
        return month(s)
    first, end = s.split("-", 1)
    last = first[:4] + end if len(end) == 2 else end
    if not MONTH.fullmatch(first) or not MONTH.fullmatch(last) or last < first:
        raise argparse.ArgumentTypeError("月份范围写成 202608-12，跨年写成 202612-202701，截止月份不能早于起始月份")
    return f"{first}-{last}"


def parse_pick(s: str) -> tuple[tuple[str, int], list[str]]:
    m = re.fullmatch(r"\s*(?:(\d{6})[:：])?(\d+)\s*=\s*(.+)", s)
    if not m:
        raise Stop(f"写成 行号=票号（多张用逗号隔开，或 行号=无、行号=收据）：{s}")
    return (m.group(1) or "", int(m.group(2))), [x.strip() for x in re.split(r"[,，、]", m.group(3)) if x.strip()]


def answers(a: argparse.Namespace) -> Answers:
    correct = {}
    for c in a.correct or []:
        m, _, why = c.partition("=")
        if not MONTH.fullmatch(m) or not why.strip():
            raise Stop("写成 --correct YYYYMM=<财务授权的依据>")
        correct[m] = why.strip()
    return Answers(set(a.not_submitted or []), set(a.returned or []), correct, dict(parse_pick(p) for p in a.pick or []))


# ── commands ──


def cmd_status(a: argparse.Namespace) -> int:
    cfg = config.load()
    if cfg.missing or not cfg.home:
        for k in cfg.missing:
            print(f"还没设置{config.KEYS[k]}")
        print("下一步    " + (f"reimb config set {cfg.missing[0]} <{config.KEYS[cfg.missing[0]]}>" if cfg.missing else "reimb folder set <目录>"))
        return 0
    if store.interrupted(cfg.need()):
        print("上次的操作中途断了，下一个会改文件的命令会先把它还原\n")
    st = load(cfg)
    found = work.scan(st, [])
    a.data = {"月份": [inspectors.summary(st, m) for m in inspectors.months(st.rec)],
              "可用": len(st.free()), "下一步": work.next_step(st, found)}
    if not config.LEGACY:
        print(f"待收  {sum(f.kind == 'new' for f in found)} 张    待分配  {len(st.used_for('待分配', ''))} 张    可分配  {len(st.free())} 张")
        for line in work.status(st, found):
            if line.startswith(("没看成", "记录 ", "! ")):
                print(line)
        if a.data["月份"]:
            print(inspectors.month_table(a.data["月份"], 100))
    else:
        print("\n".join(work.status(st, found)))
    say_next(st, found)
    return 0


def cmd_folder(a: argparse.Namespace) -> int:
    cfg = config.load()
    if not a.action:
        print(f"主目录    {tilde(cfg.home) if cfg.home else '未设置：reimb folder set <目录>'}")
        if cfg.home:
            t = config.template_path(cfg.home)
            print(f"模板      {t.relative_to(cfg.home) if t.exists() else '没有，用内置版式'}")
        sources = config.sources(cfg)
        if not sources:
            print("Inbox  未设置，运行 reimb folder add ~/Downloads 添加")
        for i, (p, deep) in enumerate(sources):
            print(f"{'Inbox' if not i else '        '}  {tilde(p)}" + ("" if deep else "（只看这一层）") + ("" if p.is_dir() else "（不存在）"))
        return 0
    if a.action == "recover":
        return recover(a)
    if a.from_files:
        raise Stop("--from-files 只和 reimb folder recover 一起用")
    if a.action == "open":
        if a.dry_run or a.json:
            print(f"目录  {cfg.need()}")
            return 0
        return subprocess.run(["open", str(cfg.need())], check=False).returncode
    if not a.dir:
        raise Stop(f"写上目录：reimb folder {a.action} <目录>")
    p = Path(a.dir).expanduser().absolute()
    if a.action != "remove" and not p.is_dir():
        raise Stop(f"没有这个目录：{p}")
    listed = [x for x, _ in config.sources(cfg)]
    if a.action == "set":
        new, say = replace(cfg, home=p), f"主目录：{tilde(cfg.home) if cfg.home else '未设置'} → {tilde(p)}（文件不移动）"
    elif a.action == "inbox":
        default = Path.home() / "Downloads"
        new = replace(cfg, added=() if p == default else (str(p),), removed=() if p == default else (str(default),))
        say = f"Inbox 只扫描 {tilde(p)}（原目录不动）"
    elif a.action == "add":
        new = cfg if p in listed else replace(cfg, removed=tuple(x for x in cfg.removed if x != str(p)))
        if p not in [x for x, _ in config.sources(new)]:
            new = replace(new, added=(*new.added, str(p)))
        say = f"扫描来源加上 {tilde(p)}"
    else:
        if p not in listed:
            raise Stop(f"{tilde(p)} 不在扫描来源里")
        new = replace(cfg, added=tuple(x for x in cfg.added if Path(x) != p))
        if p in [x for x, _ in config.sources(new)]:
            new = replace(new, removed=(*new.removed, str(p)))
        say = f"不再扫描 {tilde(p)}（目录不动）"
    return save(a, cfg, new, say)


def recover(a: argparse.Namespace) -> int:
    """Put records.json back: from the newest backup or the one named, or from what the files alone can tell."""
    if a.from_files and a.dir:
        raise Stop("备份文件和 --from-files 只能选一个")
    about: list[str] = []

    def start(home: Path) -> dict:
        if store.records_path(home).exists():
            raise Stop(f"记录还在，不用恢复：{tilde(store.records_path(home))}\n要换成备份，先自己把它移开")
        if a.from_files:
            about[:] = ["按文件重建记录。票的用途、报销表和归档看得出来；这些看不出来，会丢：留给实报的票、交没交财务、冲正记录"]
            return copy.deepcopy(store.EMPTY)
        kept = store.backups(home)
        if not a.dir and not kept:
            raise Stop("没有记录备份。只能按文件重建：reimb folder recover --from-files")
        p = Path(a.dir).expanduser() if a.dir else kept[-1]
        rec, sure = store.load_backup(p), store.find(home)[1] == "backup" and p.resolve() == kept[-1].resolve()
        last = rec["log"][-1] if rec["log"] else {"at": "时间未知", "what": ""}
        about[:] = [f"恢复到 {last['at']}（{last['what']}）之后的记录：{tilde(p)}"]
        if not sure:
            about.append("! 不能确认这是最后一份；在它之后留的票、交财务和冲正不会在里面")
        return rec

    def plan(w: Work) -> None:
        st = w.st
        w.lines += about
        w.lines += [f"◇ {describe(i, v)}：留给实报" for i, v in st.invoices.items() if v.get("reserve")]
        w.lines += [f"  {k.replace('/', ' ')}：{STATE_NAME[p['state']]}" for k, p in sorted(st.packages.items()) if p["state"] != PAID_STATE]
        if a.from_files and (free := st.free()):
            w.lines += ["这些票会当成没有预留；要留的，恢复后先 reimb sort --reserve 票号：" if config.LEGACY else "恢复后请核对可分配目录：", *(f"  {describe(i, st.invoices[i])}" for i in free)]
        w.warn += [f"{p.path}：{p.text}" for p in st.problems if p.code in ("changed", "missing", "duplicate")]
        w.txn.notes += about

    return write(a, "恢复记录", plan, recover=start)


def save(a: argparse.Namespace, old: config.Config, new: config.Config, say: str) -> int:
    if new == old and config.path().exists():
        print("没有要改的")
        return 0
    print(say)
    if confirmed(a, "保存") != "y":
        return stopped(a)
    config.save(new)
    a.executed = True
    print("✓ 已保存")
    return 0


def cmd_config(a: argparse.Namespace) -> int:
    cfg = config.load()
    if a.action != "set":
        for k, name in config.KEYS.items():
            v = yuan(cfg.amount) if k == "amount" else getattr(cfg, k.replace("-", "_"))
            print(f"{k:<9} {v or '未设置'}｜{name}")
        print(f"定时任务  {'已启用' if daily.plist().exists() else '未启用'}" + (f"（{why}）" if not daily.plist().exists() and (why := daily.ready()) else ""))
        if cfg.origin:
            print(f"设置来自  {tilde(cfg.origin)}")
        return 0
    if not a.key or a.value is None:
        raise Stop(f"写成 reimb config set <{'|'.join(config.KEYS)}> <值>")
    new = config.change(cfg, a.key, a.value)
    show = lambda c: yuan(c.amount) if a.key == "amount" else getattr(c, a.key.replace("-", "_")) or "未设置"
    say = f"{config.KEYS[a.key]}：{show(cfg)} → {show(new)}"
    job = a.key == "reminder" and (new.reminder != "off" or daily.plist().exists())
    why = daily.ready() if job and new.reminder != "off" else ""
    if job:
        say += f"\n定时任务：{'停用' if new.reminder == 'off' else f'不启用，{why}' if why else f'每天 {new.reminder} 运行'}"
    if job and not why:
        print(say)
        if confirmed(a, "保存") != "y":
            return stopped(a)
        daily.install(new.reminder)
        config.save(new)
        a.executed = True
        print("✓ 已保存")
        return 0
    return save(a, cfg, new, say)


def cmd_collect(a: argparse.Namespace) -> int:
    accept: dict[str, int | None] = {}
    for x in a.accept or []:
        name, eq, cash = x.rpartition("=")
        if not eq or Path(x).expanduser().exists():
            name, cash = x, ""
        p = Path(name).expanduser().resolve()
        if not p.is_file():
            raise Stop(f"没有这个文件：{name}")
        try:
            accept[str(p)] = work.invoice.cents(cash) if cash else None
        except ValueError as e:
            raise Stop(str(e)) from None

    def plan(w: Work) -> None:
        for p, cash in accept.items():  # something put into 待分配 by hand
            for id_, v in w.st.invoices.items():
                if str(w.st.home / v["files"][0]["path"]) == p and v["issues"] and "抬头或税号不对" not in v["issues"]:
                    v["amount"] = cash or v["amount"]
                    v["issues"] = [] if v["amount"] else v["issues"]
                    w.lines.append(f"+ {describe(id_, v)}：按你确认的收下")
        found = work.scan(w.st, [Path(d) for d in a.dirs], accept)
        work.collect(w, found)
        for kind, mark in (("duplicate", "="), ("bad", "!")):
            for f in (f for f in found if f.kind == kind):
                print(f"{mark} 留在原处 {f.name}：{f.why}")
        if left := work.uncovered(found):
            w.warn.append(left)

    return write(a, "收票", plan)


def typed_into(ans: Answers, wishes: list[str]):
    def typed(s: str) -> None:
        if s.startswith("留"):
            wishes.append(s[1:].strip())
        else:
            k, v = parse_pick(s)
            ans.picks[k] = v
    return typed


def cmd_format(a: argparse.Namespace) -> int:
    if config.LEGACY:
        return legacy_format(a)
    cfg = config.load()
    src = Path(a.file).expanduser() if a.file else None
    sheet = book.read(src) if src else book.Sheet()
    m = a.month or (max(map(book.row_month, sheet.rows)) if src else month_of(today()))
    name = f"{m}报销.xlsx"
    if a.out:
        dst = Path(a.out).expanduser().absolute()
        if dst.is_dir():
            dst /= name
    else:
        root = cfg.home or Path.cwd()
        dst = root / config.OPEN / m / CLAIM / name if cfg.home else root / name
    if dst.exists() or dst.is_symlink() or dst.suffix.lower() != ".xlsx":
        raise Stop(f"请用 -o 指定新的 .xlsx 文件，不覆盖 {tilde(dst)}")
    template = inspectors.template(cfg)
    data = book.build(template, sheet.rows)
    a.data = {"文件": str(dst), "行数": len(sheet.rows), "模板": str(template or "内置")}
    print(f"格式化  {len(sheet.rows)} 行，支出 {yuan(sheet.spent)} 元" if src else "空表  保留公式和下拉选项")
    print(f"另存  {tilde(dst)}")
    if confirmed(a, "保存") != "y":
        return stopped(a)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("xb") as f:
        f.write(data)
    a.executed = True
    print("✓ 已保存")
    return 0


def legacy_format(a: argparse.Namespace) -> int:
    src = Path(a.file).expanduser().absolute()
    sheet = book.read(src)
    name = f"{src.stem}_格式化.xlsx"
    dst = Path(a.out).expanduser().absolute() if a.out else src.with_name(name)
    if dst.is_dir():
        dst /= name
    if dst.exists() or dst.is_symlink() or dst.suffix.lower() != ".xlsx":
        raise Stop("用 -o 指定新的 .xlsx 文件，原件不覆盖")
    template = inspectors.template(config.load())
    data = book.build(template, sheet.rows)
    a.data = {"文件": str(dst), "行数": len(sheet.rows), "模板": str(template or "内置")}
    print(f"格式化  {len(sheet.rows)} 行，支出 {yuan(sheet.spent)} 元")
    print(f"另存    {tilde(dst)}")
    if confirmed(a, "保存") != "y":
        return stopped(a)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("xb") as f:
        f.write(data)
    a.executed = True
    print("✓ 已保存")
    return 0


def cmd_import(a: argparse.Namespace) -> int:
    ans, wishes = answers(a), []
    src = Path(a.file).expanduser()

    def plan(w: Work) -> None:
        for s in wishes:
            work.reserve(w, s)
        m = work.bring(w, src, a.month, a.repeat_ok, preview=a.dry_run, from_date=a.from_date)
        claims.refill(w)
        review.sync(w, m)
        a.import_month = m
        a.import_blocked = w.import_blocked
        rows = w.st.claims[m]["rows"]
        pending = sum(r["state"] == "wait" for r in rows)
        if w.txn.steps or pending:
            if a.details or a.json or len(rows) <= 8:
                w.lines += work.rows_report(w, m)
            elif not a.import_blocked:
                matched = sum(r["state"] == "done" for r in rows)
                skip = len(rows) - matched - pending
                w.lines.append(f"配票  已配 {matched} 行，待配 {pending} 行，无需配票 {skip} 行")
                w.lines.append("明细  加 --details 逐行查看")
        if pending and not a.import_blocked and (len(rows) <= 8 or a.details or a.json):
            w.warn.append(f"{pending} 行待配票，可以先导入")

    return write(a, "导入", plan, ans, "，或 行号=票号 改配", typed_into(ans, wishes))


def cmd_sort(a: argparse.Namespace) -> int:
    if not config.LEGACY:
        return write(a, "分配定额", lambda w: manual.sort(w, a))
    ans, wishes = answers(a), list(a.reserve or [])
    if a.month and (a.start or a.until):
        raise Stop("写了月份就不用 --from、--until")
    if a.start and a.until and a.start > a.until:
        raise Stop("--from 不能晚于 --until")

    def plan(w: Work) -> None:
        st = w.st
        first, until = a.month or a.start, a.month or a.until or work.sort_until(st)
        for s in wishes:
            work.reserve(w, s)
        for s in a.unreserve or []:
            work.unreserve(w, s)
        w.ans = replace(ans, picks=dict(ans.picks))
        review.read_answers(w)
        waiting = claims.pending(st)
        for (m, line) in w.ans.picks:
            row = next((r for r in st.claims.get(m, {"rows": []})["rows"] if r["line"] == line), None)
            if not row:
                raise Stop(f"写成 --pick YYYYMM:行号=票号；{m or '没写月份，'}没有第 {line} 行")
            if row["state"] == "done":
                work.release(w, m, row)
                waiting.append((m, row))
        claims.match_waiting(w)
        for m, r in waiting:
            if r["state"] == "done":
                w.lines.append(f"✓ {claims.label(m, r)} → {'、'.join(map(ref, r['inv']))}（{r['basis']}）")
        for m, c in st.claims.items():
            if c["book"] and key(m, CLAIM) not in st.packages:
                work.write_book(w, m)
        claims.refill(w)
        for m, c in st.claims.items():
            if not c.get("legacy"):
                review.sync(w, m)
        if pending := claims.pending(st):
            held = claims.held(st)
            w.lines.append(f"实报还有 {len(pending)} 行待配，保留 {len(held)} 张同额票，暂不分配定额")
            if a.details or a.json:
                w.warn += [f"{claims.label(m, r)}：{r['basis']}" for m, r in pending]
            return
        months = work.target_months(st, first, until)
        asked = ask_claims(w, a, months)
        work.fill(w, months, details=a.details or a.json)
        if not a.no_claims and (bare := [m for m in sorted({*months, until}) if work.sheet_due(st, m) and m not in asked]):
            w.warn.append(f"{'、'.join(bare)} 还没导入报销表：先 reimb import <报销单>，再 reimb sort")
        w.warn += work.gaps(st, months)

    return write(a, "整理", plan, ans, "，或 留 票号 给实报，或 YYYYMM:行号=票号 配票", typed_into(ans, wishes))


def ask_claims(w: Work, a: argparse.Namespace, months: list[str]) -> list[str]:
    """Before invoices go into the 定额报销 of a month whose 报销表 is not in yet: is any of them to be kept back?
    The months it spoke of."""
    st = w.st
    while True:
        free = claims.pool(st)
        chosen = cover.plan(free, [st.cfg.amount - st.total(QUOTA, m) for m in months])
        open_ = [m for m, c in zip(months, chosen) if c and work.sheet_due(st, m) and m not in w.ans.no_claims]
        if not open_:
            return []
        names = "、".join(open_)
        if a.no_claims:
            break
        if not ui.tty():
            if a.dry_run:
                w.warn.append(f"{names} 还没导入报销表：先 reimb import，或用 --reserve 票号 留票；确认没有要留的，执行时加 --no-claims")
                return open_
            raise Stop(f"{names} 还没导入报销表，可能有票要留给实报。先 reimb import；或 --reserve 票号 留票；确认没有就加 --no-claims")
        print(f"{names} 还没导入报销表。这些票里有要留给实报的吗？")
        for i, _ in free:
            print(f"  {describe(i, st.invoices[i])}")
        said = ui.ask("要留的票号（多张用空格隔开），没有就写 没有，先去导入就回车：")
        if not said:
            raise Stop("没执行；先 reimb import <报销单>")
        if said in ("没有", "无", "n", "no"):
            break
        for s in re.split(r"[\s,，、]+", said):
            try:
                work.reserve(w, s)
            except Stop as e:
                print(e)
    w.ans.no_claims.update(open_)
    for m in open_:
        st.rec["no_claims"][m] = now()
    return open_


def cmd_pack(a: argparse.Namespace) -> int:
    kinds = ONLY.get(a.only, KINDS)
    state = HANDED if a.submitted else NOT_YET if a.not_submitted or a.returned else ""
    if state:
        if not a.month:
            raise Stop("写上月份，如 reimb pack 202611 --submitted")
        ans = Answers(returned={a.month} if a.returned else set())
        return write(a, "记下", lambda w: work.mark(w, a.month, kinds, state), ans)
    return write(a, "打包", lambda w: work.pack(w, a.month, kinds), strict=True)


def cmd_archive(a: argparse.Namespace) -> int:
    return write(a, "财务已经付清，归档并锁定", lambda w: work.archive(w, a.month, ONLY.get(a.only, KINDS)))


def cmd_check(a: argparse.Namespace) -> int:
    if not config.LEGACY and not (a.duplicate or a.missing):
        return write(a, "保存核对结果", lambda w: manual.check(w, a.month), strict=True)
    st = load(config.load())
    found = work.check(st, a.month, a.duplicate, a.missing)
    a.data = {"异常": found}
    print("\n".join(found) if found else "没有问题")
    return 1 if found else 0


# ── the parser, and what it tells can, cf and Tab ──

COMMANDS = {
    # name: (group, summary, description, effect, examples)
    "help": ("使用说明", "按任务查操作步骤", "用业务关键词或命令名查用法，不读取票据。", "read", ["配票", "凑定额"]),
    "capabilities": ("使用说明", "列出命令和参数", "查看本机可用的操作和示例。", "read", ["--json"]),
    "list": ("核对检查", "列出各月实报、定额和交付状态", "仅查看已入库月份，不扫描下载目录。", "read", [""]),
    "show": ("核对检查", "查看当月明细、配票依据和同额候选", "指定月份，实际选票仍需核实票号。", "read", ["202611"]),
    "history": ("核对检查", "查看最近 20 次业务操作", "只读，已交财务和归档记录不直接撤销。", "read", [""]),
    "doctor": ("系统设置", "检查设置、模板和记录", "只读检查报销目录、配置和报销模板。", "read", [""]),
    "template": ("系统设置", "另存当前报销模板（不覆盖）", "没有公司模板时另存内置版式。", "new", ["-n", "-o 样板.xlsx"]),
    "collect": ("发票收集", "收集发票并验票、查重", "从下载等目录收集抬头和税号正确、没有重复的发票，移到 待分配。其余留在原处并说明原因；压缩包里的发票会取出，压缩包本身不动。",
                "move,new", ["", "~/Desktop/票", "--dry-run"]),
    "format": ("报销处理", "格式化报销单", "按当前模板另存整张报销单，不收票、不配票、不修改原件。", "new", ["报销单.xlsx", "报销单.xlsx -o 正式.xlsx"]),
    "import": ("报销处理", "导入 Ledger X 的报销单并配票", "跨月明细合成一张表，保留实际日期，默认归到最后一个月。指定范围只选区间内的行，归到截止月。票号一致或只有一张对得上时才自动配；已用于定额报销的发票只按票号或你的指定调出，并补齐原月份。",
               "move,new,rewrite", ["报销单-202611.xlsx", "报销单.xlsx --month 202608-12 -n", "累计表.xlsx --from-date 2026-10-27 -n", "报销单.xlsx --month 202611 --pick 3=12345678"]),
    "sort": ("报销处理", "凑定额报销", "读取核对表并补配实报。全部核实后，才用剩余发票按月凑定额。", "move", ["", "202611", "--until 202611 --dry-run", "--reserve 12345678"]),
    "pack": ("报销处理", "打包报销资料", "定额和费用各打包为一个 ZIP，仅打包检查通过的部分；也用来标记是否已交财务。", "new", ["", "202611", "202611 --submitted"]),
    "archive": ("报销处理", "归档已报销的月份", "财务付清后，将当月资料移到 已报销/年份/月份 并锁定，以后仍参与查重。", "move", ["202611"]),
    "check": ("核对检查", "检查重复、缺票和异常", "逐项核对原件、配票、定额和已打的包，不修改文件。", "read", ["", "202611", "--duplicate", "--missing"]),
    "folder": ("系统设置", "管理主目录和扫描来源", "主目录存放报销资料，扫描来源是收集发票时查找的目录。", "rewrite", ["", "add ~/Desktop/票", "recover --dry-run"]),
    "config": ("系统设置", "查看或修改报销设置", "设置报销人、公司、税号、定额和每天的检查。", "rewrite", ["", "set amount 1200", "set reminder 10:00", "set mode auto"]),
}
TASKS = {
    "help": ["报销流程"], "capabilities": ["报销命令"], "list": ["月份", "按月汇总"], "show": ["配票依据", "同额候选"], "doctor": ["报销自检"], "history": ["报销记录"], "template": ["报销模板"],
    "": ["发票", "报销单", "报销进度", "费用"], "format": ["格式化报销单"], "collect": ["收发票", "发票查重", "整理发票", "下载的发票"], "import": ["报销表", "建报销表", "导入报销单", "配票", "跨月"],
    "sort": ["定额报销", "凑定额", "整理报销", "补贴"], "pack": ["发票打包", "打包发票", "压缩", "zip", "报销资料"], "archive": ["报销归档", "已报销"],
    "check": ["重复报销", "缺票", "发票检查"], "folder": ["报销目录", "发票来源"], "config": ["发票抬头", "税号", "报销人", "报销额度", "报销提醒"],
}


if not config.LEGACY:
    del COMMANDS["import"], TASKS["import"]
    COMMANDS["format"] = ("报销处理", "按模板生成空表或格式化报销单", "省略文件时生成空表。提供文件时保留全部明细，不核对历史、不配票。默认放到待提交的费用报销目录。", "new", ["", "--month 202611", "报销单.xlsx"])
    COMMANDS["sort"] = ("报销处理", "只用可分配里的发票凑定额", "从最早未凑足的月份分配到本月，不动待分配和费用报销。", "move", ["", "202611", "-n"])
    COMMANDS["check"] = ("核对检查", "核对手动挑选的费用发票", "只核对费用报销目录，差异写进配票核对表，填好后再次运行本命令。", "new,rewrite", ["202611", "202611 -n"])
    TASKS["format"] += ["建报销表", "空表", "报销表", "导入报销单", "跨月"]
    TASKS["check"] += ["配票", "核对报销单"]
    TASKS["show"] = ["月度明细"]

# what each fixed word means, for -h and for Tab
ACTIONS = {"set": "更改主目录（不移动文件）", "inbox": "替换全部扫描来源（默认 ~/Downloads）", "add": "添加扫描来源", "remove": "移除扫描来源（不删除目录）", "open": "在访达中打开主目录", "recover": "从备份恢复报销记录"}
ACTION_GROUPS = {"主目录": ["set", "open"], "扫描来源": ["inbox", "add", "remove"], "记录恢复": ["recover"]}
SETTINGS = {"person": "报销人姓名", "company": "公司全称（用于核对发票抬头）", "tax-id": "公司税号", "amount": "每月定额（元）",
            "reminder": "每天检查时间（如 10:00，off 停用）", "mode": "每天检查的处理方式"}
VALUES = {  # offered after `config set <项目>`; mode takes nothing else, reminder any time of day
    "mode": {"remind": "有新发票时提醒，不移动文件（默认）", "auto": "自动收集检查合格的发票", "manual": "不自动检查"},
    "reminder": {"10:00": "每天 10:00 检查（默认，可填其他时间）", "off": "停用每天的检查"},
}
PARTS = {"定额": "仅处理定额报销", "费用": "仅处理费用报销"}


def words(arg: argparse.Action, about: dict[str, str]) -> None:
    """Limit an argument to these words, each shown with its meaning."""
    esc = lambda s: re.sub(r"([\\\s:()\[\]'\"`$])", r"\\\1", s)
    arg.choices, arg.about = list(about), about
    arg.complete = {"zsh": "((" + " ".join(f"{k}\\:{esc(v)}" for k, v in about.items()) + "))"}


def quoted(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def grouped_tab(name: str, groups: dict[str, dict[str, str]]) -> str:
    """A zsh function that offers words under the title of their group. We lay the lines out ourselves: _describe would
    align each group on its own. The local-ordered context is the one the dotfiles tell fzf-tab not to sort."""
    width = max(len(k) for about in groups.values() for k in about)
    body = "".join(f"  found=({' '.join(map(quoted, about))})\n  labels=({' '.join(quoted(f'{k:<{width}}  -- {v}') for k, v in about.items())})\n"
                   f"  compadd -V {quoted(title)} -X {quoted(title)} -l -d labels -a found && ret=0\n" for title, about in groups.items())
    return f'{name}() {{\n  local curcontext="${{curcontext%:*}}:local-ordered" ret=1\n  local -a found labels\n{body}  return ret\n}}\n'


def command_groups() -> dict[str, dict[str, str]]:
    """Commands and their summaries under the headings -h and Tab both use."""
    groups: dict[str, dict[str, str]] = {}
    for name, (group, summary, *_rest) in COMMANDS.items():
        groups.setdefault(group, {})[name] = summary
    return groups


def cmd_capabilities(a):
    a.data = {"version": 1, "commands": tree(), "外部模型": False}
    if not a.json:
        print(parser().format_help())
    return 0


cmd_show = cmd_list = cmd_history = inspectors.show
cmd_doctor = inspectors.doctor


def cmd_template(a):
    return inspectors.blank(a, confirmed)


def cmd_help(a):
    if not config.LEGACY and not a.query:
        lines = ["收票  reimb collect          下载 → 待分配",
                 "制表  reimb format [文件]    有文件套模板，省略生成空表",
                 "分票  访达拖到对应月份的费用报销或可分配，未确定的留在待分配",
                 "核对  reimb check 202612     核对手选的实报发票",
                 "定额  reimb sort             只用可分配里的票"]
    elif not a.query:
        lines = ["收票  reimb collect             发票放进待分配",
                 "格式  reimb format 报销单.xlsx  仅按模板另存（可选）",
                 "配票  reimb import 报销单.xlsx  报销表和匹配的发票放在一起",
                 "分配  reimb sort                读回核对表，实报配齐后凑定额"]
    else:
        q = a.query
        target = {"实报": "import", "同额": "show", "收票": "collect", "退回": "pack", "提交": "pack", "预留": "sort"}
        if not config.LEGACY:
            target.update(实报="check", 同额="check", 预留="sort", 制表="format")
        matches = [k for k, v in COMMANDS.items() if q in (k, *TASKS[k]) or k == target.get(q)]
        matches = matches or [k for k, v in COMMANDS.items() if q in v[1]]
        if not matches:
            raise Stop("没有找到，运行 reimb help 查看流程")
        lines = [c["help"] for c in tree() if c["path"].split()[-1] in matches]
        if config.LEGACY and ("import" in matches or "show" in matches):
            lines += ["核对  在月份目录的配票核对表填黄色列，保存后运行 reimb sort", "同额  reimb show 202611 查候选，核实后 reimb sort 202611 --pick 202611:2=票号 -n"]
    a.data = {"说明": lines}
    print("\n".join(lines))
    return 0


def completion() -> str:
    """shtab's script, with its one flat list of commands replaced by ours in groups."""
    import shtab

    actions = {title: {k: ACTIONS[k] for k in names} for title, names in ACTION_GROUPS.items()}
    script = shtab.complete(parser(), "zsh", preamble={"zsh": value_tab() + """
_reimb_month() { local -a vals; vals=("${(@f)$(command reimb _tab month 2>/dev/null)}"); compadd -a vals }
_reimb_invoice() { local -a vals; vals=("${(@f)$(command reimb _tab invoice 2>/dev/null)}"); compadd -a vals }
_reimb_pick() { local -a vals; vals=("${(@f)$(command reimb _tab pick 2>/dev/null)}"); compadd -a vals }
""" + grouped_tab("_reimb_folder_action", actions)})
    ours = grouped_tab("_shtab_reimb_commands", command_groups())
    script, n = re.subn(r"^_shtab_reimb_commands\(\) \{\n.*?^\}\n", lambda _: ours, script, flags=re.M | re.S)
    if n != 1:
        raise RuntimeError("shtab no longer writes _shtab_reimb_commands")
    # zsh uses unescaped colons to separate the label from the completer.
    return script.replace(":月份:行号=票号:", r":月份\:行号=票号:")


def value_tab() -> str:
    """The zsh function that completes a setting's value by the setting before it; others are typed freely."""
    cases = "".join(f"    {key}) choices=({' '.join(quoted(k.replace(':', chr(92) + ':') + ':' + v) for k, v in about.items())}) ;;\n"
                    for key, about in VALUES.items())
    return ("_reimb_value() {\n  local -a before=( ${words[1,CURRENT-1]:#-*} ) choices\n  case $before[-1] in\n" + cases
            + "    *) _message '设置的值'; return ;;\n  esac\n  _describe -t values '设置的值' choices\n}\n")


class Parser(argparse.ArgumentParser):
    def error(self, message: str):
        for a, b in (("the following arguments are required:", "还缺："), ("unrecognized arguments:", "不认识："), ("invalid choice:", "没有这个选项："),
                     ("not allowed with argument", "不能同时用"), ("expected one argument", "后面要写值"), ("argument ", "")):
            message = message.replace(a, b)
        self.exit(2, f"{message}\n用法：{self.prog} -h\n")

    def format_help(self) -> str:
        return next(n for n in tree() if n["path"] == self.prog)["help"] + "\n"


def parser() -> Parser:
    import shtab

    p = Parser(prog="reimb", description="报销：收票、配报销表、凑定额、打包、归档", add_help=False)
    p.add_argument("-h", "--help", action="help", help="显示用法")
    sub = p.add_subparsers(dest="cmd", parser_class=Parser, metavar="命令")
    s: dict[str, Parser] = {}
    for name, (_, summary, *_rest) in COMMANDS.items():
        s[name] = sub.add_parser(name, help=summary, description=summary, add_help=False)
        s[name].add_argument("-h", "--help", action="help", help="显示用法")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    s["help"].add_argument("query", nargs="?", metavar="关键词", help="命令或任务（如配票）").complete = {"zsh": "(收票 配票 跨月 同额 凑定额 预留 打包 提交 退回 归档)"}
    s["show"].add_argument("month", type=month, metavar="月份", help="YYYYMM")
    s["template"].add_argument("-o", "--out", metavar="文件", help="指定输出文件或目录（默认当前目录）").complete = shtab.FILE
    mon = dict(nargs="?", type=month, metavar="月份", help="YYYYMM（默认全部）")

    s["collect"].add_argument("dirs", nargs="*", metavar="目录", help="指定目录或压缩包（默认全部扫描来源）").complete = shtab.FILE
    s["collect"].add_argument("--accept", action="append", metavar="文件[=金额]", help="人工确认后收下无法识别的发票（抬头不符的除外）").complete = shtab.FILE
    if not config.LEGACY:
        s["format"].add_argument("file", nargs="?", metavar="报销单", help="Ledger X 导出的 xlsx 或 csv（省略时生成空表）").complete = {"zsh": "_files -g '*.(xlsx|csv)'"}
        s["format"].add_argument("--month", type=month, metavar="月份", help="指定存放月份（默认账单最后一个月，空表默认当月）")
        s["format"].add_argument("-o", "--out", metavar="文件", help="指定新文件或目录（不覆盖已有文件）").complete = shtab.FILE
        s["sort"].add_argument("month", **{**mon, "help": "仅凑指定月份，YYYYMM"})
        s["sort"].add_argument("--from", dest="start", type=month, metavar="月份", help="指定起始月份（默认最早未凑足的月份）")
        s["sort"].add_argument("--until", type=month, metavar="月份", help="指定截止月份（默认当月）")
        s["sort"].add_argument("--details", action="store_true", help="列出定额发票")
    else:
        s["format"].add_argument("file", metavar="报销单", help="Ledger X 导出的 xlsx 或 csv").complete = {"zsh": "_files -g '*.(xlsx|csv)'"}
        s["format"].add_argument("-o", "--out", metavar="文件", help="指定新文件或目录（默认与原件同目录）").complete = shtab.FILE
        s["import"].add_argument("file", metavar="报销单", help="Ledger X 导出的 xlsx 或 csv").complete = {"zsh": "_files -g '*.(xlsx|csv)'"}
        s["import"].add_argument("--month", type=import_month, metavar="月份", help="指定整表归属月（YYYYMM）或筛选月份范围（如 202608-12、202612-202701）")
        s["import"].add_argument("--details", action="store_true", help="逐行显示配票结果、候选票号和原因")
        s["import"].add_argument("--from-date", type=import_date, metavar="日期", help="只导入指定日期起的明细（含当天，如 2026-10-27）")
        s["import"].add_argument("--repeat-ok", action="store_true", help="确认与其他月份相同的行是另一笔支出")
        s["sort"].add_argument("month", **{**mon, "help": "仅凑指定月份，YYYYMM（已导入当月报销表时默认到当月，否则到上月）"})
        s["sort"].add_argument("--from", dest="start", type=month, metavar="月份", help="指定起始月份（默认最早未凑足的月份）")
        s["sort"].add_argument("--until", type=month, metavar="月份", help="指定截止月份（已导入当月报销表时默认当月，否则上月）")
        s["sort"].add_argument("--details", action="store_true", help="逐行显示待配原因和定额发票")
        s["sort"].add_argument("--reserve", action="append", metavar="票号[=月份]", help="预留发票给实报（已用于定额的会调出）")
        s["sort"].add_argument("--unreserve", action="append", metavar="票号", help="取消预留发票")
        s["sort"].add_argument("--no-claims", action="store_true", help="确认未导入报销表的月份没有需要预留的发票")
        for name, what in (("import", "行号=票号"), ("sort", "月份:行号=票号")):
            s[name].add_argument("--pick", action="append", metavar=what, help="指定报销行使用的发票（也可写 无、收据）")
            s[name].add_argument("--not-submitted", action="append", type=month, metavar="月份", help="确认该月的包未交财务（会撤下旧包）")
            s[name].add_argument("--returned", action="append", type=month, metavar="月份", help="确认财务已退回该月的包（会撤下旧包）")
            s[name].add_argument("--correct", action="append", metavar="月份=依据", help="更正已报销的月份（需财务授权，并写明依据）")
    s["pack"].add_argument("month", **{**mon, "help": "YYYYMM（打包时默认全部，标记状态时需指定）"})
    g = s["pack"].add_mutually_exclusive_group()
    g.add_argument("--submitted", action="store_true", help="标记为已交财务（需指定月份）")
    g.add_argument("--not-submitted", action="store_true", help="标记为未交财务（需指定月份）")
    g.add_argument("--returned", action="store_true", help="标记为财务已退回（需指定月份）")
    s["archive"].add_argument("month", type=month, metavar="月份", help="YYYYMM")
    for name in ("pack", "archive"):
        words(s[name].add_argument("--only", metavar="种类", help="指定处理的种类（默认两种都处理）"), PARTS)
    s["check"].add_argument("month", **mon)
    s["check"].add_argument("--duplicate", action="store_true", help="仅检查重复")
    s["check"].add_argument("--missing", action="store_true", help="仅检查缺少的原件、配票和定额")
    words(s["folder"].add_argument("action", nargs="?", metavar="动作", help="要执行的操作（省略时列出当前设置）"), ACTIONS)
    s["folder"]._actions[-1].complete = {"zsh": "_reimb_folder_action"}
    s["folder"].add_argument("dir", nargs="?", metavar="目录", help="目标目录（recover 时为备份文件，默认最新一份）").complete = shtab.FILE
    s["folder"].add_argument("--from-files", action="store_true", help="按现有文件重建记录（仅用于 recover，会丢失预留、提交状态和冲正记录）")
    words(s["config"].add_argument("action", nargs="?", metavar="动作", help="要执行的操作（省略时列出当前设置）"), {"set": "修改设置"})
    words(s["config"].add_argument("key", nargs="?", metavar="项目", help="设置项"), SETTINGS)
    v = s["config"].add_argument("value", nargs="?", metavar="值", help="设置的值")
    v.complete, v.about = {"zsh": "_reimb_value"}, {f"{key} {k}": about for key, words_ in VALUES.items() for k, about in words_.items()}
    for name in COMMANDS:
        s[name].add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON")
        for op in s[name]._actions:
            if op.metavar == "月份":
                op.complete = {"zsh": "_reimb_month"}
            elif op.dest in ("reserve", "unreserve"):
                op.complete = {"zsh": "_reimb_invoice"}
            elif op.dest == "pick" and name == "sort":
                op.complete = {"zsh": "_reimb_pick"}
        if COMMANDS[name][3] != "read":
            s[name].add_argument("-y", "--yes", action="store_true", help="跳过确认，直接执行")
            s[name].add_argument("-n", "--dry-run", action="store_true", help="仅预览改动，不执行")
        s[name].set_defaults(func=globals()[f"cmd_{name}"])
    return p


def meanings(x: argparse.Action) -> str:
    about = getattr(x, "about", {})
    width = max([9, *map(len, about)])
    return "".join(f"\n        {k:<{width}} {v}" for k, v in about.items())


def tree() -> list[dict]:
    """Every command as `can` reads it: path, usage, summary, help text, options."""
    p = parser()
    subs = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction)).choices
    top = p.description + "\n\n  reimb           现状和下一步\n  reimb help      查看办理顺序\n  --json          输出 JSON\n\n" + "\n\n".join(f"{g}\n" + "\n".join(f"  reimb {k:<9} {v}" for k, v in x.items()) for g, x in command_groups().items()) \
        + "\n\n会修改文件的命令先列出改动，确认后执行；-n 仅预览，-y 跳过确认。\n\n  --describe  --describe-commands  --print-completion zsh  给 can、cf 和 Tab 用"
    out = [dict(path="reimb", parent="", usage="reimb", desc="收发票、配报销表、凑定额、打包、归档", help=top, options=[], examples=["reimb"], effect="read", undo=False)]
    for name, (_, summary, text, effect, examples) in COMMANDS.items():
        pos, opts, told = [], [], {}
        for x in subs[name]._actions:
            if x.dest == "help":
                continue
            if not x.option_strings:
                many = {"?": f"[{x.metavar}]", "*": f"[{x.metavar}…]"}.get(x.nargs, f"<{x.metavar}>")
                pos.append((many, x.help + meanings(x)))
                continue
            flag = x.nargs == 0
            value = "" if flag else x.metavar or "|".join(x.choices or [])
            opts.append(dict(flag=x.option_strings[-1], value=value, required=False, type="bool" if flag else "str", default=False if flag else None,
                             choices=list(x.choices or []), desc=x.help))
            told[x.option_strings[-1]] = meanings(x)
        usage = " ".join([f"reimb {name}", *(u for u, _ in pos)])
        shown = [(u, h) for u, h in pos] + [(" ".join(filter(None, (o["flag"], o["value"] and f"<{o['value']}>"))), o["desc"] + told[o["flag"]]) for o in opts]
        body = f"reimb {name}：{summary}\n\n  {usage}\n\n{text}\n\n" + "\n".join(f"  {u}\n      {h}" for u, h in shown)
        ex = [f"reimb {name} {e}".strip() for e in examples]
        body += "\n\n示例\n" + "\n".join(f"  {e}" for e in ex)
        out.append(dict(path=f"reimb {name}", parent="reimb", usage=usage, desc=summary, help=body, options=opts, examples=ex, effect=effect, undo=False))
    return out


def tasks() -> list[dict]:
    here = tilde(Path(__file__).resolve())
    desc = {n["path"]: n["desc"] for n in tree()}
    out = [dict(group="报销", how="run", run=f"reimb {n}".strip(), task=desc[f"reimb {n}".strip()], keywords=k, source=f"{here}:1") for n, k in TASKS.items()]
    out.append(dict(group="自动运行", how="auto", job=daily.LABEL, task="每天检查有没有新发票",
                    note="只看扫描来源，有新票才提醒一次；mode 设为 auto 时自动收下合格的票；每月 25 日起提醒一次还缺什么。时间用 reimb config set reminder 改，off 停用",
                    source=f"{here}:1"))
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ["--describe"]:
            print("\n".join(json.dumps(t, ensure_ascii=False) for t in tasks()))
            return 0
        if argv[:1] == ["--describe-commands"]:
            print(json.dumps({"version": 1, "commands": tree()}, ensure_ascii=False))
            return 0
        if argv == ["--print-completion", "zsh"]:
            print(completion())
            return 0
        if argv == ["_daily"]:  # launchd
            return daily.run()
        if len(argv) == 2 and argv[0] == "_tab":
            inspectors.tab(argv[1])
            return 0
        if not config.LEGACY and argv[:1] == ["import"]:
            raise Stop("制表请用 reimb format 报销单.xlsx，核对请用 reimb check YYYYMM")
        a = parser().parse_args(argv)
        fn = a.func if a.cmd else cmd_status
        if not a.json:
            token = ui.batch.set(getattr(a, "dry_run", False) or getattr(a, "yes", False))
            try:
                return fn(a)
            finally:
                ui.batch.reset(token)
        # Captured stdout is non-terminal, so neither matching nor writes prompt.
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = fn(a)
        print(json.dumps({"退出码": code, "已执行": getattr(a, "executed", False),
                          "输出": buf.getvalue().splitlines(), **getattr(a, "data", {})}, ensure_ascii=False))
        return code
    except (Stop, OSError, ValueError) as e:
        if "--json" in argv:
            print(json.dumps({"退出码": 1, "错误": str(e)}, ensure_ascii=False))
            return 1
        print(e, file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\n已取消", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
