"""Pairing a month's 报销表 rows with invoices, and taking an invoice out of 定额报销 when a row needs it.

An invoice is bound without asking only on proof: its number in the row's note or attachment name, or being the one
possibility by amount (and date). An amount alone never takes an invoice out of 定额报销. Whether it may be taken out at
all depends on its package: not packed, or packed and the user says finance doesn't have it, or finance gave it back, or
finance authorised a correction of a paid month."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from . import book, cover, ui
from .base import CLAIM, QUOTA, Stop, now, yuan
from .home import HANDED, NOT_YET, PAID_STATE, POOL, STATE_NAME, UNKNOWN, State, describe, find, key, ref, sound
from .store import Txn

ANY = "以后"  # kept back for a claim of whatever month
FAR = 90  # days between a row and its invoice before the same amount stops being enough


@dataclass
class Answers:
    """What the user said, by option or when asked; kept while a preview is worked out again."""

    not_submitted: set[str] = field(default_factory=set)
    returned: set[str] = field(default_factory=set)
    correct: dict[str, str] = field(default_factory=dict)  # paid month → finance's authority for correcting it
    picks: dict[tuple[str, int], list[str]] = field(default_factory=dict)  # (month, line) → numbers, 无, 收据 or 留
    asked: dict[str, int] = field(default_factory=dict)
    no_claims: set[str] = field(default_factory=set)


@dataclass
class Taken:
    """One invoice that changed from 定额报销 to a claim or a reserve."""

    id: str
    month: str
    to: str
    why: str


@dataclass
class Work:
    """A plan in the making: the state being changed and what to tell the user."""

    st: State
    txn: Txn
    ans: Answers
    lines: list[str] = field(default_factory=list)
    warn: list[str] = field(default_factory=list)
    taken: list[Taken] = field(default_factory=list)
    before: dict[str, int] = field(default_factory=dict)  # 定额 total of each month touched


# ── may a packed month be changed ──


def gate(w: Work, month: str, kind: str) -> str:
    """Empty when the month's package doesn't stand in the way (any more), else why it does. Never unpacks by itself."""
    k = key(month, kind)
    pkg = w.st.packages.get(k)
    if not pkg:
        return ""
    a, name = w.ans, f"{month} {kind}"
    if pkg["state"] == PAID_STATE:
        if kind == QUOTA and a.correct.get(month):
            return ""
        return f"{name}已报销归档，不能再动" + ("；财务书面同意冲正的话加 --correct " + month + "=<依据>" if kind == QUOTA else "")
    if pkg["state"] == UNKNOWN and month not in a.not_submitted:
        if k not in a.asked and ui.tty():
            a.asked[k] = ui.choose(f"{name}已打包，但没记录交没交给财务。现在是：", ["还没交", "已经交了", "不确定"])
        said = a.asked.get(k, 0)
        if said == 2:
            pkg["state"] = HANDED
        elif said != 1:
            return f"{name}已打包，没记录交没交财务，先锁住；确认没交就加 --not-submitted {month}"
    if pkg["state"] == HANDED and month not in a.returned:
        if k + "/back" not in a.asked and ui.tty():
            a.asked[k + "/back"] = ui.choose(f"{name}已交财务。要改得先撤回：", ["财务已经退回", "还没退回"])
        if a.asked.get(k + "/back") != 1:
            return f"{name}已交财务，先撤回；财务退回后加 --returned {month}"
    return ""


def unpack(w: Work, month: str, kind: str) -> None:
    """After gate() let it through: the ZIP leaves the place things are handed in from, and the month has to be packed
    again. A paid month's package stays as the record it is."""
    k = key(month, kind)
    pkg = w.st.packages.get(k)
    if not pkg or pkg["state"] == PAID_STATE:
        return
    src = w.st.home / pkg["file"]
    if src.is_file():
        kept = w.txn.aside(src)
        w.lines.append(f"· 旧包 {src.name} 撤下，保留在 {kept.relative_to(w.st.home)}，改完要重新打包")
    w.txn.notes.append(f"撤下 {src.name}（{'财务已退回' if pkg['state'] == HANDED else '用户确认未交财务'}）")
    del w.st.packages[k]


def take(w: Work, id_: str, to: str, why: str, use: str, month: str) -> str:
    """Give the invoice a new use. Out of 定额报销 only through gate(); why not, or empty."""
    inv = w.st.invoices[id_]
    if inv["use"] == QUOTA:
        old = inv["month"]
        if any("!" in f["path"] for f in inv["files"]):
            return f"{old} 的原件只在压缩包里，先解压到同名文件夹"
        if no := gate(w, old, QUOTA):
            return no
        w.before.setdefault(old, w.st.total(QUOTA, old))
        pkg = w.st.packages.get(key(old, QUOTA))
        if pkg and pkg["state"] == PAID_STATE:
            pkg.setdefault("corrections", []).append({"invoice": id_, "to": to, "authority": w.ans.correct[old], "at": now()})
        unpack(w, old, QUOTA)
        w.taken.append(Taken(id_, old, to, why))
        w.txn.notes.append(f"{id_}：{old} {QUOTA} → {to}（{why}）")
    inv["use"], inv["month"] = use, month
    inv.pop("reserve", None)
    return ""


# ── pairing ──


def numbers_in(r: dict) -> list[str]:
    """Invoice numbers written in the row: 20 digits, or code and number, or eight digits called 票号."""
    s = f"{r['note']} {r['docs']}"
    out = re.findall(r"(?<!\d)\d{20}(?!\d)", s)
    out += ["-".join(m) for m in re.findall(r"(?<!\d)(\d{10}|\d{12})[-_ ]+(\d{8})(?!\d)", s)]
    out += re.findall(r"(?:票号|发票号码?|No\.?)[:： ]*(\d{8})(?!\d)", s)
    return list(dict.fromkeys(out))


def _rows(st: State):
    for m, c in sorted(st.claims.items()):
        for r in c["rows"]:
            yield m, r


def rivals(st: State, month: str, row: dict) -> list[dict]:
    """Other rows of the same amount still without an invoice."""
    return [r for m, r in _rows(st) if r is not row and r["state"] == "wait" and r["amount"] == row["amount"] and book.wants_invoice(r)]


def bound(st: State) -> set[str]:
    return {i for _, r in _rows(st) for i in r["inv"]}


def candidates(st: State, month: str, row: dict) -> tuple[list[str], list[str]]:
    """Invoices of the row's amount: those that may be used, and those in an unpaid month's 定额报销 (shown, never taken)."""
    taken = bound(st)
    mine, quota = [], []
    for i, v in st.invoices.items():
        if v["amount"] != row["amount"] or i in taken:
            continue
        if v["use"] == POOL and sound(v) and v.get("reserve") in (None, ANY, month) or (v["use"], v["month"]) == (CLAIM, month):
            mine.append(i)
        elif v["use"] == QUOTA and st.packages.get(key(v["month"], QUOTA), {}).get("state") != PAID_STATE:
            quota.append(i)
    return mine, quota


def _apart(row: dict, inv: dict) -> int:
    return abs((date.fromisoformat(row["day"]) - date.fromisoformat(inv["day"])).days) if inv["day"] else 10**6


def bind(w: Work, month: str, row: dict, ids: list[str], basis: str) -> str:
    """Use the invoices for the row; why not, or empty. All of them or none."""
    st = w.st
    for i in ids:
        v = st.invoices[i]
        if i in bound(st) or v["use"] == CLAIM and v["month"] != month:
            where = next((f"{m} 报销表第 {r['line']} 行" for m, r in _rows(st) if i in r["inv"]), f"{v['month']} {CLAIM}")
            return f"{ref(i)} 已用于 {where}，不能再报"
        if v["use"] == POOL and not sound(v):
            return f"{ref(i)} 有问题：{'；'.join(v['issues'])}"
    for i in ids:
        if st.invoices[i]["use"] == QUOTA and (no := gate(w, st.invoices[i]["month"], QUOTA)):
            return f"票 {ref(i)} 在{no}"
    for i in ids:
        if no := take(w, i, f"{month} 报销表第 {row['line']} 行", basis, CLAIM, month):
            raise Stop(no)
    row.update(inv=ids, basis=basis, state="done")
    return ""


def match(w: Work, month: str, row: dict) -> None:
    """Settle one waiting row, or say in row['basis'] what it waits for."""
    st = w.st
    pick = w.ans.picks.get((month, row["line"]))
    if pick:
        if pick[0] in ("无", "收据"):
            row.update(voucher=pick[0], state="none", basis="")
            return
        if pick[0] == "留":
            row["basis"] = "留待处理"
            return
        ids = list(dict.fromkeys(find(st, p) for p in pick))
        have = sum(st.invoices[i]["amount"] or 0 for i in ids)
        if have < row["amount"]:
            raise Stop(f"第 {row['line']} 行 {yuan(row['amount'])} 元，指定的发票只有 {yuan(have)} 元")
        basis = "你指定" + (f"，票面多 {yuan(have - row['amount'])} 元" if have > row["amount"] else "")
        row["basis"] = bind(w, month, row, ids, basis) or row["basis"]
        return

    if numbers := numbers_in(row):
        hits = {n: [i for i in st.invoices if i == n or len(n) == 8 and i.endswith("-" + n)] for n in numbers}
        ids = list(dict.fromkeys(h[0] for h in hits.values() if len(h) == 1))
        if lost := [n for n, h in hits.items() if len(h) != 1]:
            row["basis"] = f"表里写的票号 {'、'.join(lost)} 还没收到"
            return
        have = sum(st.invoices[i]["amount"] or 0 for i in ids)
        if have != row["amount"]:
            row["basis"] = f"票号对得上，但票面 {yuan(have)} 元、表里 {yuan(row['amount'])} 元"
            return
        row["basis"] = bind(w, month, row, ids, "票号一致") or row["basis"]
        return

    mine, quota = candidates(st, month, row)
    also = rivals(st, month, row)
    near = [i for i in mine if _apart(row, st.invoices[i]) <= FAR]
    if row["voucher"] == "发票" and near:
        same_day = [i for i in mine + quota if _apart(row, st.invoices[i]) == 0]
        if len(mine) == 1 and not quota and not also:
            row["basis"] = bind(w, month, row, mine, f"金额唯一相同，日期差 {_apart(row, st.invoices[mine[0]])} 天")
            row["basis"] = row["basis"] or f"金额唯一相同，日期差 {_apart(row, st.invoices[mine[0]])} 天"
            return
        if len(same_day) == 1 and same_day[0] in mine and not any(r["day"] == row["day"] for r in also):
            bind(w, month, row, same_day, "金额和日期都唯一相同")
            return
    if ui.tty() and (mine or quota) and (month, row["line"]) not in w.ans.picks:
        opts = sorted(mine, key=lambda i: _apart(row, st.invoices[i])) + quota
        labels = [describe(i, st.invoices[i]) + (f"｜现在 {st.invoices[i]['month']} {QUOTA}" if i in quota else "") for i in opts]
        n = ui.choose(f"{label(month, row)}，用哪张？", [*labels, "没有发票", "是收据"])
        w.ans.picks[(month, row["line"])] = ["留"] if not n else ["无"] if n == len(opts) + 1 else ["收据"] if n == len(opts) + 2 else [opts[n - 1]]
        match(w, month, row)
        return
    if not mine and not quota:
        row["basis"] = "没有同额的发票" if row["voucher"] == "发票" else "没写凭证类型"
    elif not mine:
        row["basis"] = "没有空闲的同额发票；" + "、".join(f"{ref(i)} 在 {st.invoices[i]['month']} {QUOTA}" for i in quota) + "，只有金额相同，没有自动调"
    else:
        row["basis"] = f"{len(mine)} 张同额：{'、'.join(ref(i) for i in mine)}" + (f"，另有 {len(also)} 行同额" if also else "") \
            + (f"；{'、'.join(ref(i) for i in quota)} 在{QUOTA}" if quota else "") + ("，没写凭证类型" if row["voucher"] != "发票" else "，要你定")


def match_waiting(w: Work, months: list[str] | None = None) -> None:
    """Every waiting row of the months that are not packed; numbers first, as they leave fewer to choose from."""
    waiting = [(m, r) for m, r in _rows(w.st) if r["state"] == "wait" and (months is None or m in months)
               and key(m, CLAIM) not in w.st.packages]
    for m, r in sorted(waiting, key=lambda x: (not w.ans.picks.get((x[0], x[1]["line"])), not numbers_in(x[1]))):
        match(w, m, r)


def label(month: str, r: dict) -> str:
    return f"{month} 第 {r['line']} 行 {r['day'][5:]} {r['note'] or r['type'] or '（没写备注）'} {yuan(r['amount'])} 元"


def held(st: State) -> set[str]:
    """Free invoices a waiting row may turn out to need: not for 定额报销 until it is settled."""
    out: set[str] = set()
    for m, r in _rows(st):
        if r["state"] == "wait":
            out |= set(candidates(st, m, r)[0])
    return out


# ── 定额报销 after an invoice left it ──


def pool(st: State) -> list[cover.Item]:
    keep = held(st)
    ids = sorted((i for i in st.free() if i not in keep), key=lambda i: (st.invoices[i]["day"], i))
    return [(i, st.invoices[i]["amount"]) for i in ids]


def refill(w: Work) -> None:
    """Make up each month an invoice was taken from with invoices nobody uses; other months are left as they are."""
    st = w.st
    for month, before in sorted(w.before.items()):
        mine = [t for t in w.taken if t.month == month]
        left = st.total(QUOTA, month)
        head = f"{month} {QUOTA}：{yuan(before)} → {yuan(left)} 元"
        w.lines += [f"⇄ {describe(t.id, st.invoices[t.id])}：{month} {QUOTA} → {t.to}（{t.why}）" for t in mine]
        if st.packages.get(key(month, QUOTA), {}).get("state") == PAID_STATE:
            w.lines.append(f"  {head}，按财务授权冲正（{w.ans.correct[month]}），已报销的月份不补票")
            continue
        need = st.cfg.amount - left
        add = []
        if need > 0:
            free = pool(st)
            add = cover.least(free, need) or free
            for i, _ in add:
                st.invoices[i].update(use=QUOTA, month=month)
        total = st.total(QUOTA, month)
        w.lines.append(f"  {head}" + (f"，补 {'、'.join(f'{ref(i)}（{yuan(c)}）' for i, c in add)} → {yuan(total)} 元" if add else ""))
        if total < st.cfg.amount:
            w.warn.append(f"{month} {QUOTA}还差 {yuan(st.cfg.amount - total)} 元，补够之前不能打包（不影响{CLAIM}）")
