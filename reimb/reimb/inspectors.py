"""Read-only views of the same records and eligibility rules used for writing."""
from __future__ import annotations

import io
import shutil
import unicodedata
from pathlib import Path

from . import book, claims, config, confirm, store, work
from .base import CLAIM, QUOTA, Stop, last_month, yuan
from .home import HANDED, STATE_NAME, UNKNOWN, load


def months(rec):
    return sorted({*rec["claims"], *(k[:6] for k in rec["packages"]),
                   *(v["month"] for v in rec["invoices"].values() if v.get("month"))}, reverse=True)


def choices(st, m):
    out = []
    for row in st.claims.get(m, {}).get("rows", []):
        if row["state"] != "wait":
            continue
        if not config.LEGACY:
            out.append({"行号": row["line"], "日期": row["day"], "金额": yuan(row["amount"]), "事由": row["note"],
                        "原因": row["basis"], "候选": []})
            continue
        mine, quota = claims.candidates(st, m, row)
        entries = []
        for i in mine + quota:
            v = st.invoices[i]
            entries.append({"票号": i, "日期": v["day"], "类别": v["category"], "用途": v["use"],
                            "原月": v.get("month"), "金额": yuan(v["amount"])})
        out.append({"行号": row["line"], "日期": row["day"], "金额": yuan(row["amount"]), "事由": row["note"],
                    "原因": row["basis"], "候选": entries})
    return out


def summary(st, m):
    def package(kind):
        pkg = st.packages.get(work.key(m, kind))
        return STATE_NAME[pkg["state"]] if pkg else "未打包"
    c = st.claims.get(m)
    have = st.total(QUOTA, m)
    return {"月份": m, "实报": yuan(work.worth(st, m, CLAIM)) if c else "未导入",
            "待配": len(choices(st, m)), "费用包": package(CLAIM),
            "定额": yuan(have), "差额": yuan(max(0, st.cfg.amount - have)), "定额包": package(QUOTA)}


def month_table(rows, columns):
    """Keep the original values for JSON and align the terminal view by display cells."""
    def width(text):
        return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)

    def status(value):
        return {STATE_NAME[UNKNOWN]: "待确认", STATE_NAME[HANDED]: "已提交"}.get(value, value)

    grid = [("月份", "实报", "状态", "待配", "定额", "状态", "差额")]
    for r in rows:
        missing = r["实报"] == "未导入"
        claim = "未导入" if missing and r["费用包"] == "未打包" else status(r["费用包"])
        grid.append((r["月份"], "-" if missing else r["实报"], claim, "-" if missing else str(r["待配"]),
                     r["定额"], status(r["定额包"]), r["差额"]))
    sizes = [max(map(width, cells)) for cells in zip(*grid)]

    def line(row, gap):
        parts = []
        for i, cell in enumerate(row):
            if i:
                parts.append(" │ " if i in (1, 4) else gap)
            padding = " " * (sizes[i] - width(cell))
            parts.append(cell + padding if i in (0, 2, 5) else padding + cell)
        return "".join(parts)

    for gap in ("   ", "  ", " "):
        header = line(grid[0], gap)
        if width(header) <= columns:
            lines = [header, "─" * width(header), *(line(row, gap) for row in grid[1:])]
            break
    else:
        lines = []
        for month, claim, state, count, quota, packed, diff in grid[1:]:
            if lines:
                lines.append("")
            lines.extend([month, f"实报  {claim}  {state}", f"待配  {count}",
                          f"定额  {quota}  {packed}", f"差额  {diff}"])
    if any("待确认" in row for row in grid):
        lines.extend(["", "待确认  已打包，交付情况未记录"])
    return "\n".join(lines)


def show(a):
    st = load(config.load())
    if st.blocked:
        raise Stop(st.blocked)
    if a.cmd == "history":
        a.data = {"历史": list(reversed(st.rec["log"][-20:]))}
        for entry in a.data["历史"]:
            print(entry["at"], entry["what"])
        if not a.data["历史"]:
            print("暂无记录")
        return 0
    if a.cmd == "list":
        rows = [summary(st, m) for m in months(st.rec)]
        a.data = {"月份": rows, "可用": len(st.free()), "异常": [p.text for p in st.problems]}
        if not config.LEGACY:
            a.data["待分配"] = len(st.used_for("待分配", ""))
            print(f"待分配  {a.data['待分配']} 张    可分配  {len(st.free())} 张    异常  {len(st.problems)} 处")
        else:
            print(f"可用  {len(st.free())} 张    异常  {len(st.problems)} 处")
        if rows:
            print()
            print(month_table(rows, shutil.get_terminal_size().columns))
        else:
            print("暂无月份，先 reimb collect 或 reimb format")
        return 0
    m = a.month
    r = summary(st, m)
    todo = choices(st, m)
    problems = work.check(st, m, False, False)
    lines = st.claims.get(m, {}).get("rows", [])
    a.data = {**r, "明细": [{"行号": v["line"], "金额": yuan(v["amount"]), "事由": v["note"],
                           "收入": v["income"], "票号": v["inv"], "依据": v["basis"]} for v in lines],
              "待选": todo, "异常": problems, "定额票": st.used_for(QUOTA, m)}
    print(f"{m}  ·  报销\n实报  {r['实报']}  {r['费用包']}\n定额  {r['定额']}  {r['定额包']}  差 {r['差额']} 元")
    for v in a.data["明细"]:
        print(f"第 {v['行号']} 行  {'收入' if v['收入'] else '支出'} {v['金额']}  {v['事由']}  {v['依据']}")
    for task in todo:
        print(f"\n待配  第 {task['行号']} 行  {task['日期']}  {task['金额']} 元")
        for v in task["候选"]:
            print(f"候选  {v['票号']}  {v['日期']}  {v['类别']}  {v['原月'] or ''}{v['用途']}")
        if task["候选"]:
            print(f"核实后  reimb sort {m} --pick {m}:{task['行号']}=票号 -n")
    for p in problems:
        print(f"! {p}")
    return 0


def template(cfg):
    path = config.template_path(cfg.home) if cfg.home else None
    return path if path and path.is_file() else None


def validate(path):
    try:
        book.build(path, [{"line": 2, "day": "2026-01-01", "amount": 100, "income": False,
                           "note": "样例", "type": "交通", "voucher": "发票", "docs": "", "inv": []}])
    except Exception as e:
        raise Stop(f"报销模板无法出表：{e}") from None


def doctor(a):
    cfg = config.load()
    t = template(cfg)
    issues = [f"缺少{config.KEYS[k]}，用 reimb config set {k} 设置" for k in cfg.missing]
    if not cfg.home or not cfg.home.is_dir():
        issues.append("主目录不可用，先 reimb folder set 目录")
    else:
        if store.interrupted(cfg.home):
            issues.append("有中断的操作，先核对记录")
        try:
            store.read(cfg.home)
        except Stop as exc:
            issues.append(str(exc))
    try:
        validate(t)
    except Stop as exc:
        issues.append(str(exc))
    a.data = {"目录": str(cfg.home or ""), "模板": str(t or "内置"), "来源": len(config.sources(cfg)), "异常": issues}
    print(f"目录  {cfg.home or '未设置'}\n模板  {t or '内置'}\n来源  {a.data['来源']} 处")
    print("\n".join(f"! {s}" for s in issues) or "✓ 设置、模板与记录读取正常")
    return int(bool(issues))


def blank(a, confirmed):
    cfg = config.load()
    t = template(cfg)
    validate(t)
    out = Path(a.out or config.TEMPLATE).expanduser().absolute()
    if out.is_dir():
        out /= config.TEMPLATE
    if out.exists() or out.is_symlink() or out.suffix.lower() != ".xlsx":
        raise Stop("用 -o 指定新的 .xlsx 文件，不覆盖已有模板")
    buf = io.BytesIO()
    if t:
        buf.write(t.read_bytes())
    else:
        book._blank().save(buf)
    a.data = {"文件": str(out), "来源": str(t or "内置")}
    print(f"另存  {out}（{a.data['来源']}）")
    if confirmed(a, "另存模板") != "y":
        return confirm.DONE if a.dry_run else confirm.NOT_RUN
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("xb") as f:
        f.write(buf.getvalue())
    a.executed = True
    print(f"✓ 已保存。修改后放入报销主目录的 模板/，命名为 {config.TEMPLATE}，用 reimb doctor 检查")
    return 0


def tab(kind):
    """Never scan or OCR during completion."""
    cfg = config.load()
    rec = store.read(cfg.home) if cfg.home and cfg.home.is_dir() else store.EMPTY
    if kind == "month":
        local = [p.name for p in (cfg.home / config.OPEN).glob("*") if p.is_dir() and p.name.isdigit() and len(p.name) == 6] if cfg.home else []
        from .base import month_of, today
        print("\n".join(sorted({month_of(today()), last_month(), *local, *months(rec)}, reverse=True)))
    elif kind == "invoice":
        for i in rec["invoices"]:
            print(i)
    elif kind == "pick":
        from types import SimpleNamespace
        st = SimpleNamespace(claims=rec["claims"], invoices=rec["invoices"], packages=rec["packages"])
        for m in rec["claims"]:
            for r in choices(st, m):
                for v in r["候选"]:
                    print(f"{m}:{r['行号']}={v['票号']}")
