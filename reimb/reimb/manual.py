"""Finder is the authority for unsubmitted expense invoices. Never allocate from 待分配."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from . import book, claims, config, review, work
from .base import CLAIM, Stop, file_sha, month_of, today, yuan
from .home import HANDED, MONTH, SUBMITTED, Problem, key, sound, find


def refresh(st):
    """Read edited statements independently of collection and quota allocation."""
    for folder in sorted((st.home / config.OPEN).glob("*/" + CLAIM)):
        m = folder.parent.name
        if not MONTH.fullmatch(m) or key(m, CLAIM) in st.packages:
            continue
        paths = [p for p in folder.glob("*.xlsx") if not p.name.startswith(("~", "."))]
        if not paths:
            continue
        old = st.claims.get(m, {})
        if old and not old.get("manual") and not old.get("legacy"):
            if any(r["inv"] for r in old["rows"]):
                st.problems.append(Problem("statement", str(folder), "旧表已有配票，先核对旧表及对应原件", {m}))
                continue
            st.rec.setdefault("previous_claims", {}).setdefault(m, old)
            old = {}
        if len(paths) != 1 or old.get("legacy"):
            st.problems.append(Problem("statement", str(folder), "请只保留一份待核报销表", {m}))
            continue
        src = paths[0]
        try:
            rows = book.read(src).rows
        except Stop as e:
            st.problems.append(Problem("statement", src.name, str(e), {m}))
            continue
        digest = file_sha(src)
        prior = {r["line"]: r for r in old.get("rows", [])} if old.get("sha") == digest else {}
        mine = {i for i in st.used_for(CLAIM, m) if sound(st.invoices[i])}
        for r in rows:
            if not book.wants_invoice(r):
                continue
            r.update(state="wait", basis="请核实")
            saved = prior.get(r["line"], {})
            ids = saved.get("inv", [])
            if saved.get("basis") == "人工核实" and set(ids) <= mine:
                r.update(state=saved["state"], basis="人工核实", inv=ids, voucher=saved["voucher"])
                mine.difference_update(ids)
        # Direct references take priority. Equal totals alone never prove a split.
        for r in rows:
            if r["state"] != "wait" or not (numbers := claims.numbers_in(r)):
                continue
            try:
                ids = list(dict.fromkeys(find(st, n) for n in numbers))
            except Stop:
                continue
            if set(ids) <= mine and sum(st.invoices[i]["amount"] for i in ids) == r["amount"]:
                r.update(state="done", basis="票号一致", inv=ids)
                mine.difference_update(ids)
        counts = Counter(r["amount"] for r in rows if r["state"] == "wait")
        for r in rows:
            if r["state"] != "wait" or claims.numbers_in(r):
                continue
            ids = [i for i in mine if st.invoices[i]["amount"] == r["amount"]]
            if len(ids) == counts[r["amount"]] == 1:
                r.update(state="done", basis="已选发票中金额唯一", inv=ids)
                mine.remove(ids[0])
        st.claims[m] = {**old, "rows": rows, "book": src.relative_to(st.home).as_posix(),
                        "sha": digest, "source": src.name, "manual": True}


def sort(w, a):
    st = w.st
    if a.month and (a.start or a.until):
        raise Stop("写了月份就不用 --from、--until")
    first, until = a.month or a.start, a.month or a.until or month_of(today())
    if first and first > until:
        raise Stop("起始月份不能晚于截止月份")
    for p in st.problems:
        if p.code in ("changed", "duplicate", "missing", "package", "unread"):
            raise Stop(f"{p.text}，请先检查 {p.path}")
    months = work.target_months(st, first, until)
    if not st.free():
        w.lines.append("可分配里没有可用发票，请在访达把定额票移入可分配")
        return
    if not months:
        w.lines.append("指定范围没有需要补足的定额")
        return
    work.fill(w, months, details=a.details or a.json)
    w.warn.extend(work.gaps(st, months))


def check(w, month):
    st = w.st
    issues = [p for p in st.problems if not month or month in p.months or not any(p.months)]
    w.warn.extend(f"{p.path}  {p.text}" for p in issues)
    months = {m for m, c in st.claims.items() if c.get("manual")}
    months.update(v["month"] for v in st.invoices.values() if v["use"] == CLAIM and
                  v["files"][0]["path"].startswith(config.OPEN + "/"))
    for m in sorted({month} if month else months):
        if any(p.code == "statement" and m in p.months for p in issues):
            continue
        c = st.claims.get(m)
        if key(m, CLAIM) in st.packages:
            w.lines.append(f"{m} 费用报销已封包，保留原件")
            continue
        if not c or not c.get("manual") or not (st.home / c["book"]).is_file():
            w.warn.append(f"{m} 未找到报销表，运行 reimb format --month {m}")
            continue
        review.read_answers(w, m)
        for r in c["rows"]:
            if (m, r["line"]) in w.ans.picks:
                ids = w.ans.picks[m, r["line"]]
                if ids[0] in ("收据", "无"):
                    r.update(state="none", voucher=ids[0], basis="人工核实")
                else:
                    r.update(state="done", inv=ids, basis="人工核实")
        rows = [r for r in c["rows"] if not r["income"]]
        cost = sum(r["amount"] for r in rows)
        needed = sum(r["amount"] for r in rows if book.wants_invoice(r))
        actual = st.total(CLAIM, m)
        w.lines += [f"{m} 费用报销  支出 {yuan(cost)} 元",
                    f"需票  {yuan(needed)} 元    实票  {yuan(actual)} 元    差额  {yuan(needed-actual)} 元"]
        for label in ("收据", "无"):
            amount = sum(r["amount"] for r in rows if r["voucher"] == label)
            if amount:
                w.lines.append(f"{label if label == '收据' else '无票'}  {yuan(amount)} 元")
        review.sync(w, m)
        missing = sum(r["state"] == "wait" for r in rows)
        extra = set(st.used_for(CLAIM, m)) - claims.bound(st)
        if missing:
            w.warn.append(f"{missing} 行待核，填好黄色列后再运行 reimb check {m}")
        if extra:
            w.warn.append(f"{len(extra)} 张未对应  " + "、".join(Path(st.invoices[i]["files"][0]["path"]).name for i in sorted(extra)))
        if not missing and not extra and not issues and actual == needed:
            w.lines.append("核对通过")
    if not month and not months and not issues:
        w.lines.append("暂无待核报销表")


def relocate(w, m, kind, pkg, state):
    """Move one new package and its originals, independently of the month's other kind."""
    st = w.st
    src = Path(pkg["file"])
    if src.parts[0] not in (config.OPEN, SUBMITTED) or src.parent.name != m:
        return
    root = Path(SUBMITTED if state == HANDED else config.OPEN) / m
    if root == src.parent:
        return

    def move(rel):
        p = Path(rel)
        if p.is_relative_to(src.parent):
            dst = root / p.relative_to(src.parent)
        else:
            dst = root / kind / p.name
        if not (st.home / p).is_file() or (st.home / dst).exists():
            raise Stop(f"请检查原件或同名文件 {p}")
        w.txn.move(st.home / p, st.home / dst)
        return dst.as_posix()

    pkg["file"] = move(pkg["file"])
    for i in st.used_for(kind, m):
        for f in st.invoices[i]["files"]:
            f["path"] = move(f["path"])
    if kind == CLAIM:
        c = st.claims[m]
        c["book"] = move(c["book"])
