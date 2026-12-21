"""What each command does, as a plan over a State: the plan changes the state in memory and lists file moves; cli.py
shows it, asks, and commits it."""

from __future__ import annotations

import io
import os
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import book, claims, config, cover, invoice, ui
from .base import CLAIM, KINDS, QUOTA, Stop, file_sha, last_month, month_of, now, sha, tilde, today, yuan
from .claims import Work
from .home import stem as invoice_stem
from .home import (HANDED, INVOICE_EXT, MONTH, NOT_YET, PACKS, PAID, PAID_STATE, SUBMITTED, POOL, STATE_NAME, UNKNOWN, State, describe,
                   find, key, new_invoice, place, ref, same_as_zip, zip_members)

BIG = 50000  # an invoice this large going into 定额报销 is pointed out

# ── collect ──


@dataclass
class Found:
    """One invoice seen in a source, with all its files."""

    doc: invoice.Doc
    files: list[tuple[Path, str, str, bytes | None]] = field(default_factory=list)  # (file or ZIP, name, sha, bytes when in a ZIP)
    why: str = ""  # why it stays where it is
    kind: str = ""  # new, format (of a collected one), duplicate, bad, unseen (an image that could not be looked at)

    @property
    def id(self) -> str:
        return self.doc.id or f"file:{self.files[0][2][:16]}"

    @property
    def name(self) -> str:
        p, name, _, data = self.files[0]
        return f"{p.name}/{name}" if data is not None else tilde(p)


SKIP_DIRS = re.compile(r"^(?:归档.*|.*archive|已报销|已提交|node_modules|打包|发票库|.*\.(?:app|photoslibrary|bundle|xcodeproj))$", re.I)
PROJECT = {".git", "AGENTS.md", "package.json", "pyproject.toml", "Package.swift"}


def walk(root: Path, deep: bool, home: Path | None, given: bool, depth: int = 0):
    """Files under a source. The home folder's own subfolders, archives and formal projects are not sources."""
    try:
        here = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError as e:
        raise Stop(f"读不了 {tilde(root)}：{e.strerror}（系统设置 › 隐私与安全性 › 文件和文件夹）") from None
    if depth and not given and PROJECT & {e.name for e in here}:
        return
    for e in here:
        p = Path(e.path)
        if e.name.startswith(".") or e.is_symlink():
            continue
        if e.is_file():
            yield p
        elif deep and e.is_dir() and p != home and not (home and home in p.parents) and (given or depth < 3 and not SKIP_DIRS.match(e.name)):
            yield from walk(p, deep, home, given, depth + 1)


def scan(st: State, extra: list[Path], accept: dict[str, int | None] | None = None) -> list[Found]:
    """Every invoice in the sources (or only in `extra`, when given), and what can be done with each."""
    cfg, accept = st.cfg, accept or {}
    roots = [(p, True, True) for p in extra] or [(p, deep, False) for p, deep in config.sources(cfg) if p.is_dir()]
    files: dict[Path, None] = {}
    for root, deep, given in roots:
        root = root.expanduser().resolve()
        if root.is_file():
            files[root.resolve()] = None
            continue
        if not root.is_dir():
            raise Stop(f"没有这个目录：{root}")
        files.update(dict.fromkeys(p.resolve() for p in walk(root, deep, st.home, given)))
    for a in accept:
        files[Path(a)] = None
    inside = [p for p in files if st.home in p.parents and place(p.relative_to(st.home).as_posix())]
    for p in inside:  # already in its place; only the records speak for it
        del files[p]
    by_id: dict[str, Found] = {}
    have = {f["sha"]: i for i, v in st.invoices.items() for f in v["files"]}
    loose: list[Found] = []

    def add(p: Path, name: str, digest: str, data: bytes | None, doc: invoice.Doc | None) -> None:
        if digest in have:
            if data is None and p.name != config.TEMPLATE:
                loose.append(Found(doc or invoice.Doc(), [(p, name, digest, data)], f"和 {st.invoices[have[digest]]['files'][0]['path']} 内容相同", "duplicate"))
            return  # taken out of a ZIP before: nothing to say
        if doc is None:
            if str(p) not in accept:
                return
            doc = invoice.Doc(amount=invoice.amount_in_name(name), manual=True, issues=["认不出是发票"])
        one = Found(doc, [(p, name, digest, data)])
        if str(p) in accept and data is None:
            if doc.wrong_buyer:
                one.why = "抬头或税号不对，不能收"
            else:
                doc.amount = accept[str(p)] or doc.amount
                doc.issues = [] if doc.amount and doc.amount > 0 else ["没有金额：写成 --accept 文件=金额"]
                doc.unseen = ""
        first = by_id.get(one.id)
        if not first:
            by_id[one.id] = one
        elif digest in {f[2] for f in first.files}:
            loose.append(Found(doc, one.files, f"和 {first.name} 内容相同", "duplicate"))
        elif Path(name).suffix.lower() in {Path(f[1]).suffix.lower() for f in first.files}:
            loose.append(Found(doc, one.files, f"和 {first.name} 是同一张发票", "duplicate"))
        else:
            first.files.append(one.files[0])
            first.files.sort(key=lambda f: (".pdf", ".ofd", ".xml").index(s) if (s := Path(f[1]).suffix.lower()) in (".pdf", ".ofd", ".xml") else 9)
            if doc.amount is not None and first.doc.amount is not None and doc.amount != first.doc.amount:
                first.doc.issues.append(f"同一张票两种格式金额不同（{yuan(first.doc.amount)} / {yuan(doc.amount)}）")
            elif first.doc.issues and not doc.issues:
                first.doc = doc

    for p in files:
        ext = p.suffix.lower()
        if ext in INVOICE_EXT:
            doc, digest = st.reader.file(p)
            add(p, p.name, digest, None, doc)
        elif ext == ".zip" and not (st.home in p.parents and (PACKS in p.relative_to(st.home).parts or place(p.relative_to(st.home).as_posix()))):
            try:
                members = zip_members(p)
            except Exception as e:
                if invoice.looks_named(p.name):
                    loose.append(Found(invoice.Doc(), [(p, p.name, "", None)], f"压缩包读不了：{e}", "bad"))
                continue
            for name, data in members:
                if not name.endswith(".xlsx"):
                    add(p, name, sha(data), data, st.reader.bytes(name.rsplit("/", 1)[-1], data))
    out = []
    like = Counter((f.doc.amount, f.doc.day) for f in by_id.values() if not f.doc.number and f.doc.day)
    for id_, f in by_id.items():
        old = st.invoices.get(id_)
        if old:
            exts = {Path(x["path"]).suffix.lower() for x in old["files"]}
            where = old["files"][0]["path"]
            if any(Path(x[1]).suffix.lower() in exts for x in f.files):
                f.kind, f.why = "duplicate", f"重复：同一张票已在 {where}"
            elif f.doc.amount is not None and f.doc.amount != old["amount"]:
                f.kind, f.why = "bad", f"和已收的 {where} 票号相同、金额不同"
            elif old["use"] != POOL and key(old["month"], old["use"]) in st.packages:
                f.kind, f.why = "duplicate", f"重复：同一张票已打包或已报销（{where}），另一种格式留在原处"
            else:
                f.kind = "format"
        elif f.doc.unseen:
            f.kind, f.why = "unseen", f.doc.unseen
        elif f.why or f.doc.issues:
            f.kind, f.why = "bad", f.why or "；".join(f.doc.issues)
            if f.doc.manual and not f.doc.wrong_buyer:
                f.why += "；看过没问题就 --accept" + ("" if f.doc.amount else " 文件=金额")
        elif like[(f.doc.amount, f.doc.day)] > 1:
            f.kind, f.why = "bad", "疑似重复：没有票号，日期和金额都相同"
        else:
            f.kind = "new"
        out.append(f)
    return out + loose


def uncovered(found: list[Found]) -> str:
    """One line for all the images that could not be looked at; empty when every one was."""
    left = [f for f in found if f.kind == "unseen"]
    if not left:
        return ""
    names = "、".join(f.name for f in left[:3]) + ("…" if len(left) > 3 else "")
    return f"{len(left)} 张图片没有识别成功（{left[-1].why}），这次没看到里面有没有发票：{names}。之后再运行一次 reimb collect"


def collect(w: Work, found: list[Found]) -> None:
    st = w.st
    for f in found:
        if f.kind not in ("new", "format"):
            continue
        id_, cash = f.id, f.doc.amount or 0
        folder = st.home / POOL
        if f.kind == "format":
            first = st.home / st.invoices[id_]["files"][0]["path"]
            folder, stem = first.parent, first.stem
        else:
            stem = w.txn.stem(folder, invoice_stem(f.doc.day, f.doc.seller, f.doc.category, cash), [])
        entries = []
        for p, name, digest, data in f.files:
            dst = folder / (stem + Path(name).suffix.lower().replace(".jpeg", ".jpg"))
            if data is None:
                w.txn.move(p, dst)
                s = p.stat()
                size, mtime = s.st_size, s.st_mtime_ns
            else:
                w.txn.put(lambda data=data: data, dst)
                size, mtime = len(data), 0
            entries.append({"path": dst.relative_to(st.home).as_posix(), "sha": digest, "size": size, "mtime": mtime})
        if f.kind == "format":
            st.invoices[id_]["files"] += entries
        else:
            st.invoices[id_] = new_invoice(f.doc, entries, origin=[Path(n).name for _, n, _, _ in f.files])
        w.lines.append(f"+ {describe(id_, st.invoices[id_])}｜{f.name}" + (f"（同票 {len(f.files)} 种格式）" if len(f.files) > 1 else "")
                       + ("（补一种格式）" if f.kind == "format" else ""))


# ── import ──


def _legacy_overlap(st: State, month: str, claim: dict, rows: list[dict]) -> tuple[str, str]:
    """Old exports often have different notes. Compare amounts, directions and dates, not just folder names."""
    folder = st.home / claim["source"]
    paths = [folder / f"{month}报销.xlsx"]
    if folder.is_relative_to(st.home / PAID):
        paths.append(st.home / SUBMITTED / folder.relative_to(st.home / PAID) / f"{month}报销.xlsx")
    path = next((p for p in paths if p.is_file()), None)
    if not path:
        if any(book.row_month(r) == month for r in rows):
            return f"{month} 已有旧报销记录，找不到原表核对", ""
        return "", ""
    old = book.read(path).rows

    def keys(items):
        return Counter((r["day"], r["income"], r["amount"]) for r in items)

    common = keys(rows) & keys(old)
    if not common:
        return "", ""
    exact = (Counter(map(book.identity, rows)) & Counter(map(book.identity, old))).total()
    issue = f"与 {month} 旧表有 {common.total()} 行日期、收支方向和金额相同，含 {exact} 行备注也相同"
    # Suggest a cutoff only at a unique day boundary. A matching subtotal is not proof of payment.
    ordered = sorted(rows, key=lambda r: r["day"])
    previous = book.Sheet(old)
    target = (previous.received, previous.spent)
    received = spent = 0
    cuts = []
    for i, r in enumerate(ordered[:-1], 1):
        if r["income"]:
            received += r["amount"]
        else:
            spent += r["amount"]
        if (received, spent) == target and r["day"] != ordered[i]["day"]:
            cuts.append(i)
    if len(cuts) == 1:
        i = cuts[0]
        rest = book.Sheet(ordered[i:])
        if not keys(rest.rows) & keys(old):
            issue += (f"\n旧表  前 {i} 行收支合计相同，需核对"
                      f"\n余下  {len(rest.rows)} 行，支出 {yuan(rest.spent)} 元"
                      f"\n只补交余下明细时，在原命令加 --from-date {rest.rows[0]['day']} -n 预览"
                      "\n整表重交请先确认财务如何处理上次提交，暂未替换旧表")
            if common.total() >= 2 and common.total() * 2 >= i:
                return issue, rest.rows[0]["day"]
    return issue, ""


def bring(w: Work, src: Path, month: str | None, again_ok: bool, *, preview: bool = False, from_date: str | None = None) -> str:
    """Import a sheet; the month. Rows already imported keep their invoices, whatever file they come from."""
    st = w.st
    sheet = book.read(src)
    span = month and "-" in month
    count = len(sheet.rows)
    if span:
        first, month = month.split("-")
        sheet.rows = [r for r in sheet.rows if first <= book.row_month(r) <= month]
        if not sheet.rows:
            raise Stop(f"{first} 至 {month} 没有报销明细，未导入")
    if from_date:
        sheet.rows = [r for r in sheet.rows if r["day"] >= from_date]
        if not sheet.rows:
            raise Stop(f"所选范围内从 {from_date} 起没有明细，未导入")
    # A plain terminal import may propose a single cutoff. An unattended write
    # must never infer consent to drop rows from a matching subtotal.
    overlaps = [] if again_ok else [
        _legacy_overlap(st, m, c, sheet.rows) for m, c in st.claims.items() if c.get("legacy")
    ]
    overlaps = [(issue, day) for issue, day in overlaps if issue]
    if not month and not from_date and len(overlaps) == 1 and overlaps[0][1] and (preview or ui.tty()):
        w.cutoff = from_date = overlaps[0][1]
        sheet.rows = [r for r in sheet.rows if r["day"] >= from_date]
        w.lines.append(f"请核对  前 {count - len(sheet.rows)} 行收支合计与旧表相同，拟从 {from_date} 起导入，旧表不动")
        overlaps.clear()
    month = month or (max(map(book.row_month, sheet.rows)) if from_date else book.guess_month(src, sheet.rows))
    dates = [r["day"] for r in sheet.rows]
    cross = min(dates)[:7] != max(dates)[:7]
    if not w.cutoff and (cross or span or from_date):
        w.lines.append(f"日期 {min(dates)} 至 {max(dates)}，合并到 {month}，选中 {len(dates)}/{count} 行")

    old = st.claims.get(month)
    k = key(month, CLAIM)
    if old and old.get("legacy"):
        raise Stop(f"{month} 的{CLAIM}是旧工具整理的（{old['source']}），已经在册，不再导入")
    if not again_ok:
        for issue, _ in overlaps:
            msg = f"未导入  可能重复报销\n{issue}"
            if not preview:
                raise Stop(msg)
            w.import_blocked = True
            w.warn.append(msg)
        for m, c in st.claims.items():
            if m != month and (same := Counter(map(book.identity, c["rows"])) & Counter(map(book.identity, sheet.rows))):
                r = next(iter(same))
                raise Stop(f"有 {same.total()} 行和 {m} 的报销表完全相同（如 {r[0]} {r[3]} {yuan(r[1])} 元），可能重复报销。"
                           f"\n月份写错就改 --month；确实是两笔就加 --repeat-ok")
    before = old["rows"] if old else []
    # A range selects rows from the source, not permission to erase another period.
    if before:
        if from_date and any(r["day"] < from_date for r in before):
            raise Stop(f"{month} 的原表包含起始日期之前的明细，未覆盖原表")
        prior = {book.row_month(r) for r in before}
        current = {book.row_month(r) for r in sheet.rows}
        if (span or cross or len(prior) > 1) and prior - current:
            missing = "、".join(sorted(prior - current))
            raise Stop(f"{month} 的原表还包含 {missing} 的明细，请核对导入范围，未覆盖原表")
    was: dict[tuple, list[dict]] = {}
    for r in before:
        was.setdefault(book.identity(r), []).append(r)
    rows, fresh = [], []
    for r in sheet.rows:
        if (like := was.get(book.identity(r))):
            o = like.pop(0)
            r["type"], r["docs"] = r["type"] or o["type"], r["docs"] or o["docs"]
            if r["voucher"] in ("", o.get("said")):  # nothing new said: what was decided here stands
                r["voucher"], r["said"] = o["voucher"], o.get("said", "")
            if book.wants_invoice(r) or o["inv"] and r["voucher"] == o["voucher"]:
                r.update(inv=o["inv"], basis=o["basis"], state="done" if o["inv"] else "wait")
        else:
            fresh.append(r)
            r["state"] = "wait" if book.wants_invoice(r) else "none"
        rows.append(r)
    dropped = [r for left in was.values() for r in left]
    if sheet.csv and (kept := [r for r in dropped if r["income"]]):
        rows += kept
        dropped = [r for r in dropped if not r["income"]]
        rows.sort(key=lambda r: r["day"])
        w.lines.append("· CSV 不含收入，原来的收入行保留")
    for r in fresh:  # an edited row (note or amount fixed) keeps its invoice when it is plain which one it was
        close = [o for o in dropped if o["inv"] and o["day"] == r["day"] and o["amount"] == r["amount"]]
        if r["state"] == "wait" and len(close) == 1 and sum(x["day"] == r["day"] and x["amount"] == r["amount"] for x in fresh) == 1:
            r.update(inv=close[0]["inv"], basis=close[0]["basis"], state="done")
            close[0]["inv"] = []
    changed = not old or book.rows_hash(rows) != book.rows_hash(before)
    waiting = any(r["state"] == "wait" for r in rows)
    edited = old and not ((b := st.home / old["book"]).exists() and file_sha(b) == old["sha"])
    template = st.home / config.TEMPLATE
    refresh = old and template.is_file() and old.get("template_sha") != file_sha(template)
    if refresh and not changed and not edited:
        if k in st.packages:
            w.lines.append(f"{month} 已打包，保留原报销表和配票")
            return month
        w.lines.append(f"{month} 按当前报销模板重新生成，保留已配票据")
        if not waiting and not w.ans.picks:
            write_book(w, month, refresh=True)
            return month
    elif not changed and not waiting and not edited:
        w.lines.append(f"{month} 已经导入过，内容没有变化")
        return month
    if k in st.packages and (changed or edited):
        if no := claims.gate(w, month, CLAIM):
            raise Stop(no)
        claims.unpack(w, month, CLAIM)
    kept_ids = {i for r in rows for i in r["inv"]}
    for r in before:
        for i in r["inv"]:
            if i not in kept_ids:
                st.invoices[i].update(use=POOL, month="")
                w.lines.append(f"↩ {describe(i, st.invoices[i])}：原来的行没有了，退回{POOL}")
    target = f"{month}/{CLAIM}/{month}报销.xlsx"
    st.claims[month] = {**({"review": old["review"]} if old and "review" in old else {}), "rows": rows, "book": old["book"] if old else target, "sha": old["sha"] if old else "", "source": src.name, "at": now()}
    for (m, line), v in list(w.ans.picks.items()):
        if not m:
            w.ans.picks[month, line] = w.ans.picks.pop((m, line))
    if bad := [line for m, line in w.ans.picks if m == month and not any(r["line"] == line and not r["income"] for r in rows)]:
        raise Stop(f"{month} 报销表没有第 {bad[0]} 行支出")
    for r in rows:  # a row settled wrongly is settled again by naming another invoice
        if r["state"] == "done" and (month, r["line"]) in w.ans.picks:
            release(w, month, r)
    claims.match_waiting(w, [month])
    if changed:
        head = f"{len(fresh)} 行新的，{len(dropped)} 行去掉，其余不变" if old else f"{len(rows)} 行"
        w.lines.insert(0, f"{month} 报销表：{head}；支出 {yuan(sheet.spent)} 元" + (f"，收入 {yuan(sheet.received)} 元" if sheet.received else ""))
        w.txn.notes.append(f"导入 {src}（sha256 {file_sha(src)[:16]}）：{head}")
    write_book(w, month)
    return month


def release(w: Work, month: str, r: dict) -> None:
    """Take the row's invoices off it, so it can be paired again."""
    if key(month, CLAIM) in w.st.packages:
        if no := claims.gate(w, month, CLAIM):
            raise Stop(no)
        claims.unpack(w, month, CLAIM)
    for i in r["inv"]:
        w.st.invoices[i].update(use=POOL, month="")
    r.update(inv=[], basis="", state="wait")


def write_book(w: Work, month: str, *, refresh: bool = False) -> None:
    """The month's sheet in its folder, unless the file there is the one made from these rows."""
    st, c = w.st, w.st.claims[month]
    want = book.rows_hash(c["rows"])
    dst = st.home / c["book"]
    if not refresh and c.get("made") == want and dst.exists() and file_sha(dst) == c["sha"]:
        return
    template = st.home / config.TEMPLATE
    digest = file_sha(template) if template.is_file() else ""
    data = book.build(template if digest else None, c["rows"])
    if digest and file_sha(template) != digest:
        raise Stop("生成时模板发生变化，请重新导入")
    if dst.exists():
        w.txn.aside(dst)
    w.txn.put(lambda: data, dst)
    c.update(sha=sha(data), made=want, template_sha=digest)


def rows_report(w: Work, month: str) -> list[str]:
    mark = {"done": "✓", "wait": "?", "none": "–"}
    out = []
    for r in w.st.claims[month]["rows"]:
        if r["income"]:
            continue
        what = "、".join(f"{ref(i)}（{w.st.invoices[i]['day'] or '日期未知'}）" for i in r["inv"])
        say = f"{what}：{r['basis']}" if r["state"] == "done" else r["basis"] if r["state"] == "wait" else r["voucher"] if r["voucher"] in ("收据", "无") else "不配票"
        out.append(f"  {mark[r['state']]} 第 {r['line']} 行 {r['day'][5:]} {r['note'] or r['type'] or '（没写备注）'} {yuan(r['amount'])} 元 → {say}")
    return out


# ── sort ──


def reserve(w: Work, wish: str) -> None:
    """Keep an invoice for a claim still to come: `票号` or `票号=YYYYMM`."""
    number, _, month = wish.partition("=")
    if month and not MONTH.fullmatch(month):
        raise Stop(f"月份写成 YYYYMM：{wish}")
    id_ = find(w.st, number)
    inv = w.st.invoices[id_]
    if inv["use"] == CLAIM:
        raise Stop(f"{ref(id_)} 已用于 {inv['month']} {CLAIM}")
    if inv["use"] == POOL and inv.get("reserve") == (month or claims.ANY):
        return
    if no := claims.take(w, id_, f"留给{f' {month}' if month else '以后'}的实报", "你指定", POOL, ""):
        raise Stop(no)
    inv["reserve"] = month or claims.ANY
    w.lines.append(f"◇ {describe(id_, inv)}：留给{f' {month}' if month else '以后'}的实报，不用于{QUOTA}")


def unreserve(w: Work, number: str) -> None:
    id_ = find(w.st, number)
    if w.st.invoices[id_].pop("reserve", None):
        w.lines.append(f"◇ {describe(id_, w.st.invoices[id_])}：取消预留")


def sort_until(st: State) -> str:
    current = month_of(today())
    return current if current in st.claims and not st.claims[current].get("legacy") else last_month()


def target_months(st: State, first: str | None, until: str) -> list[str]:
    return [m for m in st.quota_months(until, first) if st.quota_open(m)] if st.cfg.amount else []


def sheet_due(st: State, month: str) -> bool:
    """Its 报销表 is not in yet, and the user has not said that no invoice is to be kept for it."""
    return month not in st.claims and month not in st.rec["no_claims"]


def fill(w: Work, months: list[str], *, details: bool = True) -> None:
    st = w.st
    items = claims.pool(st)
    needs = [st.cfg.amount - st.total(QUOTA, m) for m in months]
    for m, chosen in zip(months, cover.plan(items, needs)):
        if not chosen:
            continue
        had = st.total(QUOTA, m)
        for i, _ in chosen:
            st.invoices[i].update(use=QUOTA, month=m)
        total = st.total(QUOTA, m)
        w.lines.append(f"{m} {QUOTA}：" + (f"原有 {yuan(had)} 元，" if had else "") + f"加 {len(chosen)} 张，合计 {yuan(total)} 元"
                       + (f"（超 {yuan(total - st.cfg.amount)}）" if total > st.cfg.amount else ""))
        for i, c in chosen:
            if not details and c < BIG:
                continue
            w.lines.append(f"  + {describe(i, st.invoices[i])}" + ("  ← 大额，确认不是要实报的" if c >= BIG else ""))


def gaps(st: State, months: list[str]) -> list[str]:
    """What the months still lack, the free invoices counted once, toward the earliest."""
    spare = sum(c for _, c in claims.pool(st))
    out = []
    for m in months:
        if not st.quota_open(m):
            continue
        have = st.total(QUOTA, m)
        lack = st.cfg.amount - have
        use = min(spare, lack)
        spare -= use
        out.append(f"{m} {QUOTA}已有 {yuan(have)} 元" + (f"，{POOL if config.LEGACY else config.READY}可用 {yuan(use)} 元" if use else "")
                   + (f"，还差 {yuan(lack - use)} 元的票" if lack > use else "，可以凑够：reimb sort"))
    return out


# ── pack ──


def blockers(st: State, month: str, kind: str) -> list[str]:
    """Why the month's 定额报销 or 费用报销 may not be handed in yet."""
    skip = {"package", "statement"} if kind == QUOTA and not config.LEGACY else {"package"}
    out = [f"{p.text}：{p.path}" for p in st.problems if month in p.months and p.code not in skip]
    ids = st.used_for(kind, month)
    for i in ids:
        for f in st.invoices[i]["files"]:
            p = st.home / f["path"]
            if p.is_file() and file_sha(p) != f["sha"]:
                out.append(f"原件内容被改过：{f['path']}")
    if kind == QUOTA:
        if (total := st.total(kind, month)) < st.cfg.amount:
            out.append(f"合计 {yuan(total)} 元，差 {yuan(st.cfg.amount - total)} 元")
        return list(dict.fromkeys(out))
    c = st.claims.get(month)
    if not c or c.get("legacy"):
        return [*out, "没有导入报销表"] if not c else out
    out += [f"第 {r['line']} 行 {yuan(r['amount'])} 元没配上票（{r['basis']}）" for r in c["rows"] if r["state"] == "wait"]
    if extra := set(ids) - claims.bound(st):
        out.append(f"有 {len(extra)} 张票没对上报销表的行：{'、'.join(map(ref, sorted(extra)))}")
    p = st.home / c["book"]
    if not p.is_file():
        out.append(f"报销表不见了：{c['book']}")
    elif file_sha(p) != c["sha"]:
        out.append(f"报销表被手工改过：{c['book']}，以 Ledger X 为准重新导入，或改回原样")
    return list(dict.fromkeys(out))


def contents(st: State, month: str, kind: str) -> list[tuple[Path, str, str]]:
    """(file, its name in the package, sha), in order."""
    out, taken = [], set()
    for i in sorted(st.used_for(kind, month), key=lambda i: (st.invoices[i]["day"], i)):
        inv = st.invoices[i]
        base = f"发票金额{yuan(inv['amount'])}元"
        n, s = 0, base
        while s in taken:
            n += 1
            s = f"{base}_{n:02d}"
        taken.add(s)
        seen: set[str] = set()
        for k, f in enumerate(inv["files"]):
            ext = Path(f["path"]).suffix.lower()
            out.append((st.home / f["path"], s + (f"-{k}" if ext in seen else "") + ext, f["sha"]))
            seen.add(ext)
    if kind == CLAIM and (c := st.claims.get(month)) and c["book"]:
        out.append((st.home / c["book"], Path(c["book"]).name, c["sha"]))
    return out


def manifest(st: State, month: str, kind: str) -> str:
    return sha(repr(sorted((n, s) for _, n, s in contents(st, month, kind))).encode())


def stale(st: State, month: str, kind: str) -> str:
    """Why a package is not what the month holds now; empty when it is. A paid one is the record, whatever came after."""
    pkg = st.packages[key(month, kind)]
    p = st.home / pkg["file"]
    if pkg["state"] == PAID_STATE or not p.is_file():
        return ""
    if pkg["sha"] and file_sha(p) != pkg["sha"]:
        return "包的内容被改过"
    if pkg["manifest"]:
        return "" if pkg["manifest"] == manifest(st, month, kind) else "打包之后票有变动，包过期了"
    folder = p.with_suffix("") if p.with_suffix("").is_dir() else p.parent / p.stem
    return "" if not folder.is_dir() or same_as_zip(folder, p) else "旧工具打的包和文件夹里的内容不同"


def worth(st: State, month: str, kind: str) -> int:
    c = st.claims.get(month)
    return st.expenses(month) if kind == CLAIM and c and not c.get("legacy") else st.total(kind, month)


def pack_months(st: State, month: str | None, kinds: tuple[str, ...]) -> list[tuple[str, str]]:
    found = {(v["month"], v["use"]) for v in st.invoices.values() if v["use"] in kinds}
    found |= {(m, CLAIM) for m in st.claims if CLAIM in kinds}
    return sorted((m, k) for m, k in found if month in (None, m) and st.packages.get(key(m, k), {}).get("state") != PAID_STATE)


def pack(w: Work, month: str | None, kinds: tuple[str, ...]) -> None:
    st = w.st
    todo = pack_months(st, month, kinds)
    if not todo:
        w.lines.append(f"{month or '现在'}没有要打包的")
    for m, kind in todo:
        k = key(m, kind)
        if k in st.packages:
            if why := stale(st, m, kind):
                if no := claims.gate(w, m, kind):
                    w.warn.append(f"{m} {kind}{why}；{no}")
                    continue
                claims.unpack(w, m, kind)
            else:
                w.lines.append(f"{m} {kind}已打包（{STATE_NAME[st.packages[k]['state']]}）")
                continue
        if why := blockers(st, m, kind):
            w.warn.append(f"{m} {kind}不打包：" + "；".join(why[:5]) + (f"；等 {len(why)} 处" if len(why) > 5 else ""))
            continue
        name = f"{st.cfg.person}_{m}_{kind}（{yuan(worth(st, m, kind))}元）"
        items = contents(st, m, kind)
        data = make_zip(name, items)
        dst = (st.home / PACKS if config.LEGACY else st.home / config.OPEN / m) / f"{name}.zip"
        if dst.exists():
            w.warn.append(f"{m} {kind}：{PACKS}/ 里有一个不在记录里的同名包，先移开")
            continue
        w.txn.put(lambda data=data: data, dst)
        st.packages[k] = {"file": dst.relative_to(st.home).as_posix(), "sha": sha(data), "total": worth(st, m, kind),
                          "manifest": manifest(st, m, kind), "state": UNKNOWN, "at": now()}
        w.lines.append(f"▣ {dst.name}（{len(items)} 个文件）")


def make_zip(folder: str, items: list[tuple[Path, str, str]]) -> bytes:
    """The package, its folder at the top; every file checked against the records on its way in."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p, name, digest in items:
            data = p.read_bytes()
            if sha(data) != digest:
                raise Stop(f"原件内容被改过：{p}")
            info = zipfile.ZipInfo(f"{folder}/{name}", (2000, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return buf.getvalue()


def mark(w: Work, month: str, kinds: tuple[str, ...], state: str) -> None:
    """Record whether finance has the month's packages."""
    hit = False
    for kind in kinds:
        pkg = w.st.packages.get(key(month, kind))
        if not pkg or pkg["state"] == PAID_STATE:
            continue
        hit = True
        if state == HANDED and (why := stale(w.st, month, kind)):
            raise Stop(f"{month} {kind}{why}，别交这一个；先 reimb pack {month}")
        if pkg["state"] == HANDED and state == NOT_YET and month not in w.ans.returned:
            raise Stop(f"{month} {kind}记着已交财务；财务退回了就用 --returned")
        if pkg["state"] != state:
            w.lines.append(f"{month} {kind}：{STATE_NAME[pkg['state']]} → {STATE_NAME[state]}")
            w.txn.notes.append(f"{month} {kind} {STATE_NAME[state]}")
            if not config.LEGACY:
                from .manual import relocate
                relocate(w, month, kind, pkg, state)
            pkg["state"] = state
    if not hit:
        raise Stop(f"{month} 没有未归档的包")


# ── archive ──


def archive(w: Work, month: str, kinds: tuple[str, ...]) -> None:
    st = w.st
    here = [(m, k) for m, k in pack_months(st, month, kinds)]
    if not here:
        done = [k for k in kinds if st.packages.get(key(month, k), {}).get("state") == PAID_STATE]
        if not done:
            raise Stop(f"没有 {month} 的报销资料")
        w.lines.append(f"{month} 已经归档")
        return
    for _, kind in here:
        if key(month, kind) not in st.packages:
            raise Stop(f"{month} {kind}还没打包，先 reimb pack {month}；只归档另一种就加 --only")
        if why := stale(st, month, kind):
            raise Stop(f"{month} {kind}{why}，不能归档；先 reimb pack {month}")
    top = st.home / PAID / month[:4] / month
    moved: set[Path] = set()

    def go(src: Path, dst: Path) -> None:
        if src.exists() and src not in moved:
            moved.add(src)
            w.txn.move(src, dst)

    for _, kind in here:
        pkg = st.packages[key(month, kind)]
        zipped = st.home / pkg["file"]
        dst = top / (PACKS if zipped.parent == st.home / PACKS else "") / zipped.name
        if not zipped.is_dir():  # A legacy folder without a ZIP is filed one original at a time.
            go(zipped, dst)
        pkg.update(file=dst.relative_to(st.home).as_posix(), state=PAID_STATE, paid_at=now())
        for i in st.used_for(kind, month):
            for f in st.invoices[i]["files"]:
                if f["path"].startswith(zipped.relative_to(st.home).as_posix() + "!"):
                    f["path"] = pkg["file"] + "!" + f["path"].split("!", 1)[1]
                    continue
                src = Path(f["path"])
                legacy = place(f["path"]).legacy
                if src.parts[0] == SUBMITTED:
                    src = src.relative_to(SUBMITTED)
                    if src.parts[:2] == (month[:4], month):
                        src = src.relative_to(month[:4])
                to = top / (src if legacy else Path(kind) / src.name)
                go(st.home / f["path"], to)
                f["path"] = to.relative_to(st.home).as_posix()
        c = st.claims.get(month)
        if kind == CLAIM and c and c.get("legacy"):
            folder = Path(c["source"])
            old_sheet = st.home / folder / f"{month}报销.xlsx"
            dest = top / folder.name
            go(old_sheet, dest / old_sheet.name)
            c["source"] = dest.relative_to(st.home).as_posix()
        if kind == CLAIM and c and c["book"]:
            to = top / CLAIM / Path(c["book"]).name
            go(st.home / c["book"], to)
            c["book"] = to.relative_to(st.home).as_posix()
        w.lines.append(f"{month} {kind} {yuan(worth(st, month, kind))} 元 → {PAID}/{month[:4]}/{month}/（锁定，以后一直参与查重）")


# ── check and status ──


def check(st: State, month: str | None, duplicate: bool, missing: bool) -> list[str]:
    """Everything that needs a person; the originals are read in full."""
    ok = lambda months: month is None or month in months
    every = not duplicate and not missing
    out: list[str] = [st.blocked] if st.blocked else []
    if duplicate or every:
        out += [f"重复：{p.path} {p.text}" for p in st.problems if p.code == "duplicate" and ok(p.months)]
    if every:
        out += [f"{p.path}：{p.text}" for p in st.problems if p.code in ("issue", "unread", "unseen", "changed", "package") and ok(p.months)]
        for v in st.invoices.values():
            for f in v["files"]:
                p = st.home / f["path"]
                if "!" not in f["path"] and ok({v["month"]}) and p.is_file() and file_sha(p) != f["sha"]:
                    out.append(f"{f['path']}：原件内容被改过")
        for k in st.packages:
            m, kind = k.split("/")
            if ok({m}) and (why := stale(st, m, kind)):
                out.append(f"{m} {kind}：{why}，别交")
    if missing or every:
        out += [f"{p.path}：{p.text}" for p in st.problems if p.code == "missing" and ok(p.months)]
        for m, c in sorted(st.claims.items()):
            if not ok({m}) or c.get("legacy"):
                continue
            out += [f"{claims.label(m, r)}：没配上票（{r['basis']}）" for r in c["rows"] if r["state"] == "wait"]
            if st.packages.get(key(m, CLAIM), {}).get("state") != PAID_STATE:
                if not (st.home / c["book"]).is_file():
                    out.append(f"{c['book']}：报销表不见了")
                elif file_sha(st.home / c["book"]) != c["sha"]:
                    out.append(f"{c['book']}：报销表被手工改过")
        if st.cfg.amount:
            out += gaps(st, [month] if month else st.quota_months(last_month()))
    return list(dict.fromkeys(out))


def next_step(st: State, found: list[Found]) -> str:
    """The one command that gets things furthest now."""
    if any(p.code == "records" for p in st.problems):
        return "reimb folder recover"
    if st.blocked:
        return "reimb check"
    if any(f.kind in ("new", "format") for f in found):
        return "reimb collect"
    if not config.LEGACY:
        if st.problems:
            return "reimb check"
        if st.free():
            return "reimb sort"
        return "在访达将待分配的票移到费用报销或可分配"
    if any(p.code in ("changed", "missing", "package") for p in st.problems):
        return "reimb check"
    if claims.pending(st):
        return "reimb sort（读取核对表并补配实报）"
    to_import = f"reimb import <{last_month()} 的报销单.xlsx>"
    until = sort_until(st)
    if sheet_due(st, until):  # before 凑定额, which would use up invoices its rows need
        return to_import
    months = target_months(st, None, until)
    if any(cover.plan(claims.pool(st), [st.cfg.amount - st.total(QUOTA, m) for m in months])):
        return "reimb sort"
    for m, kind in pack_months(st, None, KINDS):
        if key(m, kind) not in st.packages and not blockers(st, m, kind):
            return f"reimb pack {m}"
    handed = sorted(k for k, p in st.packages.items() if p["state"] == HANDED)
    if handed:
        return f"财务付款后 reimb archive {handed[0][:6]}"
    unknown = sorted(k for k, p in st.packages.items() if p["state"] == UNKNOWN)
    if unknown:
        return f"交给财务后 reimb pack {unknown[0][:6]} --submitted"
    if last_month() not in st.claims:
        return to_import
    return ""


def status(st: State, found: list[Found]) -> list[str]:
    new = [f for f in found if f.kind in ("new", "format")]
    bad = [f for f in found if f.kind == "bad"]
    dup = [f for f in found if f.kind == "duplicate"]
    free = st.free()
    kept = [i for i, v in st.invoices.items() if v.get("reserve")]
    cash = lambda ids: yuan(sum(st.invoices[i]["amount"] for i in ids))
    broken = [p for p in st.problems if p.code not in ("duplicate", "missing")]
    out = [f"公司      {st.cfg.company}", f"主目录    {tilde(st.home)}",
           f"待收      {len(new)} 张，{yuan(sum(f.doc.amount or 0 for f in new))} 元",
           f"可用      {len(free)} 张，{cash(free)} 元" + (f"；预留 {len(kept)} 张，{cash(kept)} 元" if kept else ""),
           f"异常      {len(bad) + len(broken)} 处" + (f"，原件缺 {n}" if (n := sum(p.code == 'missing' for p in st.problems)) else ""),
           f"重复      {len(dup) + sum(p.code == 'duplicate' for p in st.problems)} 处"]
    if n := sum(f.kind == "unseen" for f in found):
        out.append(f"没看成    {n} 张图片，识别没有成功，可能有漏掉的票")
    if st.restored:
        out.append("记录      原文件不见了，用的是最后一份备份，内容完整；reimb folder recover 放回去")
    if st.blocked:
        out.append(f"! {st.blocked}")
    months = [m for m in st.quota_months(last_month()) if st.packages.get(key(m, QUOTA), {}).get("state") != PAID_STATE]
    months = sorted({*months, *(v["month"] for v in st.invoices.values() if v["use"] == QUOTA and st.quota_open(v["month"]))}) if st.cfg.amount else []
    for m in months:
        have, pkg = st.total(QUOTA, m), st.packages.get(key(m, QUOTA))
        say = f"已打包，{STATE_NAME[pkg['state']]}" if pkg else "够了，还没打包" if have >= st.cfg.amount else f"差 {yuan(st.cfg.amount - have)} 元"
        out.append(f"定额 {m}  {yuan(have)} 元，{say}")
    for m, c in sorted(st.claims.items()):
        pkg = st.packages.get(key(m, CLAIM))
        if pkg and pkg["state"] == PAID_STATE:
            continue
        need = [r for r in c["rows"] if r["state"] != "none"]
        done = sum(r["state"] == "done" for r in need)
        out.append(f"实报 {m}  " + (f"{yuan(worth(st, m, CLAIM))} 元" if c.get("legacy") else f"{yuan(st.expenses(m))} 元，配票 {done}/{len(need)}")
                   + (f"，已打包，{STATE_NAME[pkg['state']]}" if pkg else ""))
    return out
