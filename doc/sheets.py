"""报价的表格：对外报价单只拿 quote.public() 的内容从空白工作簿画起；内部底价单带编号和成本，可以改完读回来。"""
from __future__ import annotations

from decimal import Decimal
from itertools import groupby
from pathlib import Path

import openpyxl
from openpyxl.styles import Border
from openpyxl.utils import get_column_letter as L

from . import DocError, money, quote
from .engine.make_xlsx import FINE_MONEY, MONEY, THICK, THIN, Sheet, to_bytes, words

CN = "一二三四五六七八九十"
BASE = [("序号", 6), ("名称", 24), ("品牌", 11), ("规格型号", 34), ("单位", 7), ("数量", 8)]
COLUMNS = {
    "含税": [*BASE, ("单价（元，含税）", 17), ("合价（元，含税）", 17), ("备注", 18)],
    "未税": [*BASE, ("单价（元，不含税）", 18), ("合价（元，不含税）", 18), ("税率", 8), ("备注", 18)],
    "并列": [*BASE, ("单价（元，含税）", 16), ("合价（元，含税）", 16), ("税率", 8), ("合价（元，不含税）", 18), ("税额（元）", 13), ("备注", 14)],
}


def _num(v):
    """写进单元格的数：Decimal 照原样写，不经过浮点。"""
    return None if v in (None, "") else Decimal(str(v))


def _ordinal(n: int) -> str:
    return CN[n] if n < 10 else str(n + 1)


def _runs(rows: list[int], col: str) -> str:
    """H5:H8,H12 这样的区域写法。"""
    out = []
    for _, g in groupby(enumerate(rows), key=lambda x: x[1] - x[0]):
        g = [r for _, r in g]
        out.append(f"{col}{g[0]}" if len(g) == 1 else f"{col}{g[0]}:{col}{g[-1]}")
    return ",".join(out)


class Public:
    def __init__(self, data: dict, look: str):
        self.d, self.look, self.mode = data, look, data["计税"]
        self.columns = COLUMNS[self.mode]
        self.names = [c for c, _ in self.columns]
        self.amount = 8
        self.wb = None

    def sheet(self, title: str) -> Sheet:
        s = Sheet(title, [w for _, w in self.columns], look=self.look, wb=self.wb)
        self.wb = s.wb
        return s

    def top(self, s: Sheet, title: str) -> None:
        s.title(title)
        d = self.d
        s.info([(k, d.get(k) or "") for k in ("客户", "报价单位", "项目", "联系人", "报价日期", "有效期")], 5)
        s.head(self.names)

    def line(self, s: Sheet, r: dict, n: int, restart: bool) -> None:
        w = [x for _, x in self.columns]
        s.next(s.fit([r["名称"], r["品牌"], r["规格型号"], r["备注"]], [w[1], w[2], w[3], w[-1]]))
        at = s.row
        s.put(1, f"=N(A{at - 1})+1" if restart else f"=MAX($A${s.head_row}:A{at - 1})+1", h="center", v=n)
        s.put(2, r["名称"]), s.put(3, r["品牌"], h="center"), s.put(4, r["规格型号"]), s.put(5, r["单位"], h="center")
        s.put(6, _num(r["数量"]), h="right"), s.put(7, r["单价"], h="right", fmt=FINE_MONEY)
        s.put(8, f"=ROUND(F{at}*G{at},2)", h="right", fmt=MONEY, v=r["金额"])
        if self.mode != "含税":
            s.put(9, _num(r["税率"]), h="right", fmt="0%")
        if self.mode == "并列":
            s.put(10, f"=ROUND(H{at}/(1+I{at}),2)", h="right", fmt=MONEY, v=r["未税金额"])
            s.put(11, f"=H{at}-J{at}", h="right", fmt=MONEY, v=r["税额"])
        s.put(s.n, r["备注"])
        self.rows.append((s, at, r))

    def total(self, s: Sheet, label: str, start: int, rows: list[dict], strong=False) -> None:
        """小计或合计：SUBTOTAL 会跳过里面的小计。"""
        s.next(26 if strong else 20)
        s.put(1, label, bold=True, h="right", to=7)
        last = s.row - 1
        for c, key in [(8, "金额")] + ([(10, "未税金额"), (11, "税额")] if self.mode == "并列" else []):
            s.put(c, f"=SUBTOTAL(9,{L(c)}{start}:{L(c)}{last})", bold=True, h="right", fmt=MONEY, v=sum((r[key] for r in rows), Decimal(0)))
        for c in range(9, s.n + 1):
            if not (self.mode == "并列" and c in (10, 11)):
                s.put(c, "")
        if strong:
            for c in range(1, s.n + 1):
                s.ws.cell(s.row, c).border = Border(left=THIN, right=THIN, bottom=THIN, top=THICK)

    def tree(self, s: Sheet, rows: list[dict], depth: int = 0, path: tuple = ()) -> None:
        """按分项逐级写：标题、明细、小计。"""
        order = list(dict.fromkeys((r["分项"].split("/") + [""] * 9)[depth] for r in rows))
        for k, name in enumerate(order):
            mine = [r for r in rows if (r["分项"].split("/") + [""] * 9)[depth] == name]
            if not name:  # 直接挂在上一级下面的明细
                for n, r in enumerate(mine, 1):
                    self.line(s, r, n, True)
                continue
            s.next()
            s.put(1, _ordinal(k) if depth == 0 else f"（{_ordinal(k)}）" if depth == 1 else f"{k + 1}）", bold=True, h="center")
            s.put(2, name, bold=True, to=s.n)
            start = s.row + 1
            deeper = any(len(r["分项"].split("/")) > depth + 1 for r in mine) and self.d["结构"] in ("多级", "多表")
            if deeper:
                self.tree(s, mine, depth + 1, (*path, name))
            else:
                for n, r in enumerate(mine, 1):
                    self.line(s, r, n, True)
            self.total(s, "小计" if depth == 0 else f"{name} 小计", start, mine)

    def foot(self, s: Sheet, at: str, total_row: int) -> None:
        """大写、税金和说明。"""
        d, n = self.d, s.n

        def row(label: str, formula, value, rate=None) -> str:
            s.next()
            s.put(1, label, h="right", to=6)
            cell = s.put(7, rate, h="right", fmt="0%") if rate is not None else s.put(7, "")
            got = s.put(8, formula.replace("RATE", cell), h="right", fmt=MONEY, v=value, bold=rate is None)
            if n > 8:
                s.put(9, "", to=n)
            return got

        one = len({id(x[0]) for x in self.rows}) == 1 and self.rows[0][0] is s
        parts = []
        for t in d["税"]:
            mine = [(sh, r) for sh, r, x in self.rows if (money.rate(x["税率"]) or 0) == t["税率"]]
            what = "、".join(dict.fromkeys(x["分项"].split("/")[0] for sh, r, x in self.rows if (money.rate(x["税率"]) or 0) == t["税率"]))
            if one:
                area = _runs([r for _, r in mine], "H" if self.mode != "并列" else "K")
            else:
                by: dict[str, list[int]] = {}
                for sh, r in mine:
                    by.setdefault(sh.ws.title, []).append(r)
                area = ",".join(f"'{name}'!{x}" for name, rs in by.items() for x in _runs(rs, "H" if self.mode != "并列" else "K").split(","))
            if self.mode == "含税":
                row(f"其中增值税：{what}", f"=ROUND(SUM({area})/(1+RATE)*RATE,2)", t["税额"], t["税率"])
            elif self.mode == "未税":
                parts.append(row(f"税金：{what}", f"=ROUND(SUM({area})*RATE,2)", t["税额"], t["税率"]))
            else:
                row(f"其中增值税：{what}", f"=SUM({area})", t["税额"], t["税率"])
        if self.mode == "未税":
            at = row("价税合计", f"={at}+{'+'.join(parts)}" if parts else f"={at}", d["总价"])
        s.next()
        s.put(1, "人民币大写", bold=True, h="right", to=3)
        s.put(4, words(at), bold=True, to=n, v=money.words(d["总价"]))
        if d["说明"]:
            lines = ["说明", *(f"{i}. {t}" for i, t in enumerate(d["说明"], 1))]
            width = sum(w for _, w in self.columns)
            s.next(min(409.0, sum(s.fit([x], [width]) - 4 for x in lines) + 6))
            s.put(1, "\n".join(lines), box=False, to=n)

    def build(self):
        d, self.rows = self.d, []
        label = "合计（不含税）" if self.mode == "未税" else "价税合计"
        if d["结构"] != "多表":
            s = self.sheet("报价单")
            self.top(s, d["标题"])
            s.head_row = s.row
            first = s.row + 1
            if d["结构"] == "简单":
                for n, r in enumerate(d["行"], 1):
                    self.line(s, r, n, False)
            else:
                rows = d["行"] if d["结构"] == "多级" else [r | {"分项": r["分项"].replace("/", " ")} for r in d["行"]]
                self.tree(s, rows)
            self.total(s, label, first, d["行"], strong=True)
            self.foot(s, f"H{s.row}", s.row)
            return self.wb
        groups = list(dict.fromkeys(r["分项"].split("/")[0] for r in d["行"]))
        front = self.sheet("汇总")
        self.top(front, d["标题"])
        front.head_row = front.row
        links, used = [], {"汇总"}
        for name in groups:
            title = "".join(c for c in name if c not in "[]:*?/\\'")[:28] or "分项"
            base, k = title, 2
            while title in used:
                title, k = f"{base}{k}", k + 1
            used.add(title)
            s = self.sheet(title)
            self.top(s, f"{d['标题']}：{name}")
            s.head_row = s.row
            mine = [r | {"分项": "/".join(r["分项"].split("/")[1:])} for r in d["行"] if r["分项"].split("/")[0] == name]
            start = s.row + 1
            if any(r["分项"] for r in mine):
                self.tree(s, mine)
            else:
                for n, r in enumerate(mine, 1):
                    self.line(s, r, n, False)
            self.total(s, "合计", start, mine, strong=True)
            links.append((name, title, s.row, mine))
        first = front.row + 1
        for n, (name, title, at, mine) in enumerate(links, 1):
            front.next()
            front.put(1, f"=MAX($A${front.head_row}:A{front.row - 1})+1", h="center", v=n)
            front.put(2, name, to=4), front.put(5, "项", h="center"), front.put(6, 1, h="right"), front.put(7, "")
            for c, key in [(8, "金额")] + ([(10, "未税金额"), (11, "税额")] if self.mode == "并列" else []):
                front.put(c, f"='{title}'!{L(c)}{at}", h="right", fmt=MONEY, v=sum((r[key] for r in mine), Decimal(0)))
            for c in range(9, front.n + 1):
                if not (self.mode == "并列" and c in (10, 11)):
                    front.put(c, "")
        for sh, r, x in self.rows:  # 汇总页的税金按原来的一级分项说明
            x["分项"] = next(name for name, title, *_ in links if title == sh.ws.title)
        self.total(front, label, first, d["行"], strong=True)
        self.foot(front, f"H{front.row}", front.row)
        return self.wb


def public(q: dict, plan: str = "", look: str = "商务简约") -> bytes:
    data = quote.public(q, plan)
    wb = Public(data, look).build()
    wb.properties.creator, wb.properties.title = "", data["标题"]
    wb.calculation.fullCalcOnLoad = True
    return to_bytes(wb)


# ── 内部底价单 ─────────────────────────────

COST = [("编号", 7), ("归入", 16), ("名称", 22), ("品牌", 10), ("规格型号", 26), ("单位", 7), ("数量", 9), ("进价", 12), ("进项税率", 9), ("系数", 8), ("成本合计", 14),
        ("供应商", 18), ("状态", 8), ("备注", 18)]
SALE = [("编号", 7), ("分项", 18), ("名称", 22), ("品牌", 10), ("规格型号", 26), ("单位", 7), ("数量", 9), ("税率", 8), ("含税单价", 13), ("锁价", 7), ("含税金额", 14),
        ("成本", 13), ("毛利", 13), ("备注", 18)]
HINT = "内部资料，不外发"


def owner(c: dict) -> str:
    if c["归入"]:
        plain = len(c["归入"]) == 1
        return "、".join(x["报价"] if plain else f"{x['报价']}:{x['份额']}" for x in c["归入"])
    return f"分摊:{c['分摊']}" if c.get("分摊") else "仅内部"


def internal(q: dict, plan: str = "") -> bytes:
    """底价单：成本、对外两张表都能改，改完用 doc quote sync 合并回来。"""
    got = quote.compute(q, plan)
    m = got["模型"]
    s = Sheet("成本", [w for _, w in COST])
    s.ws.oddHeader.right.text = HINT
    s.title(f"{q['标题']}（内部底价）")
    s.info([("客户", q["客户"]), ("项目", q["项目"]), ("默认系数", q["系数"]), ("安装", q["安装"])], 8)
    s.head([c for c, _ in COST])
    first = s.row + 1
    total = Decimal(0)
    for c in m["成本项"]:
        s.next(s.fit([c["名称"], c["规格型号"], c["供应商"], c["备注"]], [22, 26, 18, 18]))
        r = s.row
        n, p, t = money.num(c["数量"]), money.num(c["进价"]), money.rate(c["进项税率"])
        ex = money.cents((n or 0) * (p or 0) / (1 + (t or 0)))
        off = bool(c.get("停用"))
        total += 0 if off else ex
        for i, v in enumerate([c["编号"], owner(c), c["名称"], c["品牌"], c["规格型号"], c["单位"]], 1):
            s.put(i, v, h="center" if i in (1, 4, 6) else "left")
        s.put(7, n, h="right"), s.put(8, p, h="right", fmt="#,##0.00##"), s.put(9, t, h="right", fmt="0%"), s.put(10, _num(c["系数"]), h="right", fmt="0.00##")
        s.put(11, 0 if off else f"=ROUND(G{r}*H{r}/(1+I{r}),2)", h="right", fmt=MONEY, v=None if off else ex)
        s.put(12, c["供应商"]), s.put(13, "停用" if off else "", h="center"), s.put(14, c["备注"])
    s.next(26)
    s.put(1, "合计（不含税，未知进价的没有算）", bold=True, h="right", to=10)
    s.put(11, f"=SUM(K{first}:K{max(first, s.row - 1)})", bold=True, h="right", fmt=MONEY, v=total)
    s.put(12, "", to=14)
    s.ws.auto_filter.ref = None

    b = Sheet("对外", [w for _, w in SALE], wb=s.wb)
    b.ws.oddHeader.right.text = HINT
    b.title(f"{q['标题']}（对外明细和毛利）")
    b.info([("计税", q["计税"]), ("取整", q["取整"]), ("折扣", q["折扣"] or "无"), ("目标总价", q["目标总价"] or "无")], 8)
    b.head([c for c, _ in SALE])
    for x in got["行"]:
        b.next(b.fit([x["分项"], x["名称"], x["规格型号"], x["备注"]], [18, 22, 26, 18]))
        for i, v in enumerate([x["编号"], x["分项"], x["名称"], x["品牌"], x["规格型号"], x["单位"]], 1):
            b.put(i, v, h="center" if i in (1, 4, 6) else "left")
        gross = None if x["含税单价"] is None or x["数量"] == "" else money.cents(x["含税单价"] * Decimal(x["数量"]))
        b.put(7, _num(x["数量"]), h="right"), b.put(8, _num(x["税率"]), h="right", fmt="0%"), b.put(9, x["含税单价"], h="right", fmt=FINE_MONEY)
        b.put(10, "自动" if x["自动"] else "是" if x["锁价"] else "", h="center")
        b.put(11, f"=ROUND(G{b.row}*I{b.row},2)", h="right", fmt=MONEY, v=gross if gross is not None else Decimal(0))
        b.put(12, x["成本"], h="right", fmt=MONEY), b.put(13, x["毛利"], h="right", fmt=MONEY), b.put(14, x["备注"])
    for label, v, fmt in (("总价（含税）", got["总价"], MONEY), ("总价（不含税）", got["未税合计"], MONEY), ("成本（不含税）", got["成本"], MONEY), ("毛利（不含税）", got["毛利"], MONEY), ("毛利率", got["毛利率"], "0.0%"),
                          ("底价：按最低毛利率算的含税总价", got["底价"], MONEY)):
        b.next()
        b.put(1, label, bold=True, h="right", to=10)
        b.put(11, "未知" if v is None else v, bold=True, h="right", fmt=fmt)
        b.put(12, "", to=14)
    lines = [f"{g}：{t}" for g, t in got["提醒"]]
    if lines:
        b.next(min(409.0, 16.0 * len(lines) + 8))
        b.put(1, "\n".join(lines), box=False, to=14)
    s.wb.properties.creator = ""
    s.wb.calculation.fullCalcOnLoad = True
    return to_bytes(s.wb)


def read_internal(path: Path, base: dict) -> dict:
    """把改过的底价单读回成模型：成本页改成本，对外页改报价项；自动算出的行不读。"""
    import copy

    try:
        live, cached = openpyxl.load_workbook(path), openpyxl.load_workbook(path, data_only=True)
        tables = {name: _table(live[name], cached[name], path) for name in ("成本", "对外")}
    except (KeyError, OSError, ValueError) as e:
        raise DocError(f"{path.name} 不是 doc 生成的底价单：{e}") from None
    q = copy.deepcopy(base)
    printed = {r["编号"]: r for r in quote.compute(base)["行"]}
    seen: set[str] = set()
    for r in tables["成本"]:
        key = str(r.pop("编号") or "").strip()
        to, off = str(r.pop("归入") or "").strip(), r.pop("状态") == "停用"
        r.pop("成本合计")
        if not key:
            if not r["名称"]:
                continue
            key = quote.next_id(q["成本项"], "C")
            q["成本项"].append({"编号": key, **quote.clean(dict.fromkeys(quote.COST_FIELDS, ""), quote.COST_FIELDS, key), "归入": [], "分摊": ""})
            old = None
        else:
            old = next((c for c in base["成本项"] if c["编号"] == key), None)
            if old is None:
                raise DocError(f"成本页的编号 {key} 原来没有；新增的行编号留空")
        seen.add(key)
        new = quote.clean(r, quote.COST_FIELDS, key)
        if diff := {k: v for k, v in new.items() if old is None or v != (old.get(k) or "")}:
            quote.edit(q, key, **diff)
        if old is None or to != owner(old):
            assign(q, key, to)
        if off != bool(old and old.get("停用")):
            row = quote.find(q, key)
            row.pop("停用", None)
            if off:
                row["停用"] = True
    for c in base["成本项"]:
        if c["编号"] not in seen:
            quote.remove(q, c["编号"])
    seen = set()
    for r in tables["对外"]:
        key, locked = str(r.pop("编号") or "").strip(), str(r.pop("锁价") or "").strip()
        unit = r.pop("含税单价")
        for k in ("含税金额", "成本", "毛利"):
            r.pop(k)
        if locked == "自动" or not (key or r["名称"]):
            continue
        new = quote.clean(r, quote.SALE_FIELDS, key or "新增的报价项")
        if not key:
            quote.add(q, new.pop("名称"), part=new.pop("分项"), cost=False, 单价=unit, **new)
            continue
        old = next((x for x in base["报价项"] if x["编号"] == key), None)
        if old is None:
            raise DocError(f"对外页的编号 {key} 原来没有；新增的行编号留空")
        seen.add(key)
        diff = {k: v for k, v in new.items() if v != (old.get(k) or "")}
        shown, unit = printed[key]["含税单价"], money.num(unit, f"{key} 的单价", 8)
        if locked == "是" or (unit != shown and unit is not None):
            if not old["锁价"] or unit != money.num(old["单价"]):
                diff["单价"] = unit
        elif old["锁价"]:
            diff["单价"] = ""
        if diff:
            quote.edit(q, key, **diff)
    for x in base["报价项"]:
        if not x.get("自动") and x["编号"] not in seen:
            quote.remove(q, x["编号"])
    return q


def assign(q: dict, key: str, text: str) -> None:
    """「L1」「L1:2、L3:1」「分摊:金额」「仅内部」→ 归入。"""
    text = text.replace("：", ":").strip()
    if text in ("", "仅内部"):
        quote.relate(q, key, [])
    elif text.startswith("分摊:"):
        quote.relate(q, key, [], text[3:])
    else:
        quote.relate(q, key, [(x.partition(":")[0].strip(), x.partition(":")[2]) for x in text.replace("，", "、").replace(",", "、").split("、")])


def _table(ws, cached, path: Path) -> list[dict]:
    head = next((r for r in range(1, 10) if ws.cell(r, 1).value == "编号"), None)
    if head is None:
        raise DocError(f"{path.name} 的「{ws.title}」页找不到表头")
    names = [c.value for c in ws[head] if c.value]
    out = []
    for r in range(head + 1, ws.max_row + 1):
        if ws.cell(r, 1).coordinate in ws.merged_cells:
            break
        row = {}
        for i, name in enumerate(names, 1):
            v = ws.cell(r, i).value
            if isinstance(v, str) and v.startswith("="):
                v = cached.cell(r, i).value
                if v is None and name not in ("成本合计", "含税金额"):
                    raise DocError(f"{path.name} 的 {ws.title}!{ws.cell(r, i).coordinate} 是公式，还没有结果；用 Excel 打开保存一次再合并")
            row[name] = v
        if any(v not in (None, "") for v in row.values()):
            out.append(row)
    return out


# ── 客户指定的样表 ─────────────────────────────

FILL = {"名称": "名称", "品牌": "品牌", "规格型号": "规格型号", "单位": "单位", "数量": "数量", "单价": "单价", "税率": "税率", "备注": "备注", "金额": "金额"}


def sample(raw: bytes, name: str, rows: list[dict]) -> tuple[bytes, list[str]]:
    """把对外明细填进客户的样表：只写明细区的空格，样式、公式、合并和其他内容都不动。
    样表里已经有明细的按名称和规格对上再填价；对不上、放不下、有保不住的内容就不做，说明原因。"""
    from io import BytesIO

    from . import books, library

    books.lossless(raw, name)
    wb = openpyxl.load_workbook(BytesIO(raw))
    found = [(ws, a) for ws in wb.worksheets if ws.sheet_state == "visible" and (a := library.items_of(ws))]
    if len(found) != 1:
        raise DocError(f"{name} 里{'没有找到明细表（表头要有名称和数量，下面要有画好的行）' if not found else '有几张明细表，分不清填哪张'}")
    ws, (head, first, last, cols) = found[0]
    where = {field: i + 1 for i, field in cols.items()}
    if "单价" not in where:
        raise DocError(f"{name} 的明细表没有单价列")
    before = {(s.title, c.coordinate): c.value for s in wb.worksheets for r in s.iter_rows() for c in r if c.value is not None}
    given = [r for r in range(first, last + 1) if ws.cell(r, where["名称"]).value not in (None, "")]
    left, target = list(rows), {}
    if given:
        for r in given:
            want = quote.identity({"名称": ws.cell(r, where["名称"]).value, "规格型号": ws.cell(r, where["规格型号"]).value if "规格型号" in where else ""})
            hit = [x for x in left if quote.identity(x) == want] or [x for x in left if quote.identity(x)[0] == want[0]]
            if any(ws.cell(r, where[k]).value not in (None, "") for k in ("数量", "单位") if k in where) or hit:
                if len(hit) != 1:
                    raise DocError(f"{name} 第 {r} 行「{ws.cell(r, where['名称']).value}」在报价里{'没有' if not hit else '不止一项'}，没有填")
                target[r] = hit[0]
                left.remove(hit[0])
        if left:
            raise DocError(f"{name} 里没有这些项：{'、'.join(x['名称'] for x in left)}；先在样表加行，或从报价里去掉")
    else:
        if len(rows) > last - first + 1:
            raise DocError(f"{name} 的明细区只有 {last - first + 1} 行，报价有 {len(rows)} 项；先在样表里加够行（连同公式），这样合计才不会错")
        target = dict(zip(range(first, last + 1), rows))
    written, notes = set(), []
    for r, x in target.items():
        for field, c in where.items():
            if field not in FILL or x.get(FILL[field]) in (None, ""):
                continue
            cell = ws.cell(r, c)
            if type(cell).__name__ == "MergedCell":
                raise DocError(f"{name} 的 {cell.coordinate} 是合并单元格，填不了")
            formula = isinstance(cell.value, str) and cell.value.startswith("=")
            if formula:
                if field in ("单价", "数量"):
                    raise DocError(f"{name} 的 {cell.coordinate} 是公式，{field}填不进去")
                continue  # 金额公式保留
            value = x[FILL[field]]
            value = _num(value) if field in ("数量", "单价", "税率", "金额") else value
            if given and field in ("名称", "品牌", "规格型号", "单位", "数量", "备注") and cell.value not in (None, ""):
                if field == "数量" and money.num(cell.value) != value:
                    raise DocError(f"{name} 第 {r} 行的数量是 {cell.value}，报价是 {money.plain(value)}；先改成一致")
                continue
            cell.value = value
            written.add((ws.title, cell.coordinate))
    for key, v in before.items():
        if key not in written and wb[key[0]][key[1]].value != v:
            raise DocError(f"{name} 的 {key[0]}!{key[1]} 会被改动，没有另存")
    if any(isinstance(v, str) and v.startswith("=") for v in before.values()):
        notes.append("样表里的公式要用 Excel 打开后才有结果（doc finalize 会重算）")
    wb.calculation.fullCalcOnLoad = True
    out = BytesIO()
    wb.save(out)
    return out.getvalue(), notes
