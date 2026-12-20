"""报价的唯一模型：成本项（内部）和报价项（对外）分开存，用「归入」对应。算价、议价、合并、展开都在这里做，
表格只是它的输入和输出。对外文件只从 public() 的白名单字段生成，成本字段进不去。

成本项  {编号 C1, 名称, 品牌, 规格型号, 单位, 数量, 进价, 进项税率, 系数, 供应商, 备注, 归入: [{报价, 份额}], 分摊, 停用}
报价项  {编号 L1, 分项, 名称, 品牌, 规格型号, 单位, 数量, 税率, 单价（锁价才有）, 锁价, 备注, 自动}
归入是空的且没有分摊，就是仅内部的成本；没有成本项归入的报价项，就是仅对外的。"""
from __future__ import annotations

import copy
import re
from decimal import Decimal

from . import DocError, money
from .money import cents, fine, num, rate, split, yuan

MODE = {"含税": "单价和金额都含税（默认）", "未税": "单价和金额不含税，税金另列", "并列": "含税、未税金额和税额并列"}
ROUNDING = {"分": "单价不取整，行金额四舍五入到分（默认）", "元": "单价先取整到元"}
STRUCTURE = {"简单": "一张表，不分项", "分项": "按设备、安装、服务等分项小计（默认）", "多级": "分项用 / 分级，逐级小计（如 弱电/监控）", "多表": "每个一级分项一张表，另有汇总表"}
INSTALL = {"不计": "不算安装费（默认）", "含价": "单价已含安装，只写明不另收", "比例": "按材料报价的百分比（如 比例=15%）",
           "按台": "按每个单位多少元（如 按台=50/台，几种单位用分号隔开）", "固定": "整单一笔（如 固定=3000）"}
SHARE = {"金额": "按报价金额分摊到各项单价", "数量": "按数量分摊到各项单价"}
COST_FIELDS = {"名称": "产品或费用名称", "品牌": "品牌", "规格型号": "规格或型号", "单位": "计量单位", "数量": "数量", "进价": "含税进价，最多 4 位小数", "进项税率": "进项税率，没有专票写 0",
               "系数": "报价系数，0 为只算成本", "供应商": "供应商名称", "备注": "内部备注，不对外"}
SALE_FIELDS = {"分项": "所属分项（多级用 / 分开）", "名称": "对外名称", "品牌": "品牌", "规格型号": "规格或型号", "单位": "计量单位", "数量": "数量", "税率": "销项税率", "单价": "含税单价，写了就锁价", "备注": "对外备注"}
PUBLIC = ("编号", "分项", "名称", "品牌", "规格型号", "单位", "数量", "税率", "备注")
HEAD = ("标题", "客户", "项目", "报价单位", "联系人", "报价日期", "有效期", "说明")
TEXT = ("分项", "名称", "品牌", "规格型号", "单位", "备注", "供应商")
CATEGORY = {"设备、材料": "货物税率", "安装、调试": "安装税率", "软件、技术服务": "服务税率"}
TAXES = {"货物税率": "0.13", "安装税率": "0.09", "服务税率": "0.06"}  # 设置里没写时用
AUTO_INSTALL, AUTO_ADJUST = "安装费", "尾差"


def empty(**head) -> dict:
    return {"标题": "报价单", "客户": "", "项目": "", "报价单位": "", "联系人": "", "报价日期": "", "有效期": "", "说明": [],
            "计税": "含税", "取整": "分", "结构": "分项", "系数": "1.15", "最低毛利率": "0.1", "安装": "不计", "折扣": "", "目标总价": "",
            "成本项": [], "报价项": [], "待核对": [], "方案": {}, "采用方案": "", **head}


def next_id(rows: list[dict], letter: str) -> str:
    return f"{letter}{max((int(r['编号'][1:]) for r in rows), default=0) + 1}"


def category(name: str) -> str:
    """明细没有写分项时按名称归类。"""
    if re.search(r"软件|平台|授权|许可|培训|技术服务|运维|维保|流量", name):
        return "软件、技术服务"
    if re.search(r"安装|调试|施工|布线|敷设|开槽|人工|辅材费|措施", name):
        return "安装、调试"
    return "设备、材料"


def clean(row: dict, fields: dict, what: str) -> dict:
    """核对一项的字段；数字存成十进制文字。"""
    out = {}
    for k, v in row.items():
        if k in ("编号", "归入", "分摊", "停用", "锁价", "自动", "每套", "来源"):
            out[k] = v
            continue
        if k not in fields:
            raise DocError(f"{what}没有字段「{k}」，可用：{'、'.join(fields)}")
        if k in TEXT:
            out[k] = "" if v is None else str(v).strip()
        elif k in ("税率", "进项税率"):
            out[k] = "" if (r := rate(v, k)) is None else money.plain(r)
        else:
            places = {"进价": 4, "系数": 4, "数量": 4, "单价": 8}[k]
            got = num(v, f"{what}「{row.get('名称', '')}」的{k}", places)
            if got is not None and got < 0 and k != "单价":
                raise DocError(f"{what}「{row.get('名称', '')}」的{k}不能是负数")
            out[k] = "" if got is None else money.plain(got)
    return out


def add(q: dict, name: str, *, part: str = "", taxes: dict[str, str] | None = None, cost: bool = True, sale: bool = True, **kw) -> tuple[str, str]:
    """加一条明细：默认内外各一项并对应；cost、sale 关掉一边就是仅对外或仅内部。返回 (成本编号, 报价编号)。"""
    part = part or category(name)
    c = l = ""
    common = {k: kw.get(k, "") for k in ("品牌", "规格型号", "单位")} | {"名称": name, "数量": kw.get("数量", "")}
    if sale:
        l = next_id(q["报价项"], "L")
        tax = kw.get("税率", "")
        if money.blank(tax):
            tax = (TAXES | (taxes or {}))[CATEGORY.get(part.split("/")[0], CATEGORY[category(name)])]
        row = clean({**common, "分项": part, "税率": tax, "备注": kw.get("备注", ""), "单价": kw.get("单价", "")}, SALE_FIELDS, "报价项")
        q["报价项"].append({"编号": l, **row, "锁价": bool(row["单价"])})
    if cost:
        c = next_id(q["成本项"], "C")
        row = clean({**common, "进价": kw.get("进价", ""), "进项税率": kw.get("进项税率", ""), "系数": kw.get("系数", ""), "供应商": kw.get("供应商", ""), "备注": kw.get("内部备注", "")},
                    COST_FIELDS, "成本项")
        q["成本项"].append({"编号": c, **row, "归入": [{"报价": l, "份额": "1"}] if l else [], "分摊": kw.get("分摊", "")})
    return c, l


def find(q: dict, key: str) -> dict:
    """按编号，或只对应一项的名称。"""
    rows = q["成本项"] + q["报价项"]
    got = [r for r in rows if r["编号"] == key.upper()] or [r for r in q["报价项"] if r["名称"] == key] or [r for r in q["成本项"] if r["名称"] == key]
    if len(got) != 1:
        raise DocError(f"{'没有' if not got else '不止一项叫'}「{key}」；用编号：L1 是报价项，C1 是成本项")
    return got[0]


def linked(q: dict, l: str) -> list[dict]:
    return [c for c in q["成本项"] if not c.get("停用") and any(x["报价"] == l for x in c["归入"])]


def one_to_one(q: dict, l: str) -> dict | None:
    """报价项只有一条成本、那条成本也只归它时，数量和规格两边一起改。"""
    got = linked(q, l)
    return got[0] if len(got) == 1 and len(got[0]["归入"]) == 1 else None


def edit(q: dict, key: str, **values) -> None:
    """改一项。报价项写单价就锁价，写空解锁；一对一的两边数量、品牌、规格、单位和名称一起改。"""
    row = find(q, key)
    sale = row["编号"].startswith("L")
    if row.get("自动"):
        raise DocError(f"{key} 是自动算出的{row['自动']}，改安装方式或目标总价")
    new = clean(values, SALE_FIELDS if sale else COST_FIELDS, row["编号"])
    old = row.get("数量", "")
    row.update(new)
    if sale and "单价" in new:
        row["锁价"] = bool(new["单价"])
    same = {k: v for k, v in new.items() if k in ("名称", "品牌", "规格型号", "单位", "数量")}
    if not same:
        return
    if sale and (c := one_to_one(q, row["编号"])):
        c.update({k: v for k, v in same.items() if k != "数量"} | ({"数量": v} if (v := same.get("数量")) is not None and c["数量"] == old else {}))
        if "数量" in same and c["数量"] != same["数量"]:
            scale(q, row["编号"], old, same["数量"])
    elif sale and "数量" in same:
        scale(q, row["编号"], old, same["数量"])
    elif not sale and len(row["归入"]) == 1 and (o := one_to_one(q, row["归入"][0]["报价"])) is row:
        target = find(q, row["归入"][0]["报价"])
        target.update({k: v for k, v in same.items() if k != "数量"} | ({"数量": same["数量"]} if "数量" in same and target["数量"] == old else {}))


def scale(q: dict, l: str, old: str, new: str) -> None:
    """组合项的数量变了，归入它的成本数量按比例变。也归别的报价项的不动。"""
    before, after = num(old), num(new)
    for c in linked(q, l):
        if len(c["归入"]) == 1 and before and after is not None and (n := num(c["数量"])) is not None:
            c["数量"] = money.plain(fine(n * after / before))


def remove(q: dict, key: str) -> None:
    """删报价项时成本停用但保留；删成本项也只停用，历史里还在。"""
    row = find(q, key)
    if row["编号"].startswith("C"):
        row["停用"] = True
        return
    q["报价项"].remove(row)
    for c in q["成本项"]:
        if any(x["报价"] == row["编号"] for x in c["归入"]):
            c["归入"] = [x for x in c["归入"] if x["报价"] != row["编号"]]
            if not c["归入"]:
                c["停用"] = True


def relate(q: dict, cost: str, targets: list[tuple[str, str]], share: str = "") -> None:
    """成本归入哪些报价项：一条归多项写份额；多条归同一项就是多对一；不归任何项是仅内部或分摊。"""
    c = find(q, cost)
    if not c["编号"].startswith("C"):
        raise DocError(f"「{cost}」不是成本项")
    if share and share not in SHARE:
        raise DocError(f"分摊可选：{'、'.join(SHARE)}")
    got = []
    for l, part in targets:
        row = find(q, l)
        if not row["编号"].startswith("L"):
            raise DocError(f"「{l}」不是报价项")
        weight = num(part or "1", "份额", 4)
        if not weight or weight <= 0:
            raise DocError("份额要大于 0")
        got.append({"报价": row["编号"], "份额": money.plain(weight)})
    if len({x["报价"] for x in got}) != len(got):
        raise DocError("同一个报价项写了两次")
    c["归入"], c["分摊"] = got, share
    c.pop("停用", None)


# ── 方案（备选品牌） ─────────────────────────────

def option(q: dict, plan: str, cost: str, **values) -> None:
    c = find(q, cost)
    if not c["编号"].startswith("C"):
        raise DocError("备选方案换的是成本项，写 C 开头的编号")
    q["方案"].setdefault(plan, {}).setdefault(c["编号"], {}).update(clean(values, COST_FIELDS, plan))


def apply_plan(q: dict, plan: str = "") -> dict:
    """套用备选方案后的模型（不改原模型）。一对一的报价项品牌和规格跟着换，锁价的单价不再适用。"""
    out = copy.deepcopy(q)
    plan = plan or q.get("采用方案", "")
    if not plan:
        return out
    if plan not in q["方案"]:
        raise DocError(f"没有方案「{plan}」，有：{'、'.join(q['方案']) or '（还没有）'}")
    for cid, values in q["方案"][plan].items():
        if not any(c["编号"] == cid and not c.get("停用") for c in out["成本项"]):
            continue
        sale = next((l for l in out["报价项"] if one_to_one(out, l["编号"]) is find(out, cid)), None)
        edit(out, cid, **values)
        if sale:
            sale["单价"], sale["锁价"] = "", False
    out["采用方案"] = ""
    return out


# ── 算价 ─────────────────────────────

def install_fee(how: str, rows: list[tuple[str, Decimal]], sale: Decimal | None) -> tuple[Decimal | None, str]:
    """安装费 → (金额, 算法)。按台时只累加同一种单位；有几种单位就要写明算哪种。"""
    way, _, v = (how or "不计").partition("=")
    if way == "单位":  # stock 的叫法
        way = "按台"
    if way not in INSTALL or (way not in ("不计", "含价")) != bool(v.strip()):
        raise DocError(f"安装费「{how}」不对，写成 不计、含价、比例=15%、按台=50/台 或 固定=3000")
    if way in ("不计", "含价"):
        return Decimal(0), INSTALL[way] if way == "含价" else "不计"
    if way == "固定":
        fee = num(v, "安装费", 2)
        if fee is None or fee < 0:
            raise DocError("安装费要写不小于 0 的金额")
        return fee, "整单一笔"
    if way == "比例":
        r = rate(v, "安装费比例")
        if r is None:
            raise DocError("安装费比例写成 15%")
        return None if sale is None else cents(sale * r), f"材料报价 × {money.percent(r)}"
    sums: dict[str, Decimal] = {}
    for unit, n in rows:
        sums[unit] = sums.get(unit, Decimal(0)) + n
    total, why, seen = Decimal(0), [], set()
    for part in v.replace("；", ";").split(";"):
        text, slash, unit = (x.strip() for x in part.partition("/"))
        if not slash:
            if len(sums) != 1:
                raise DocError(f"明细有几种单位（{'、'.join(sums)}），不能加在一起算安装费；写明算哪种，如 按台={text or 50}/{next(iter(sums), '台')}，几种用分号隔开")
            unit = next(iter(sums))
        if unit not in sums:
            raise DocError(f"明细里没有单位「{unit}」，有：{'、'.join(sums)}")
        if unit in seen:
            raise DocError(f"安装费的「{unit}」写了两次")
        per = num(text, "安装费", 4)
        if per is None or per < 0:
            raise DocError(f"安装费「{part}」要写成 金额/单位，如 50/台")
        seen.add(unit)
        total += cents(sums[unit] * per)
        why.append(f"{money.plain(sums[unit])} {unit} × {money.plain(per, 2)}")
    if left := [u for u in sums if u not in seen]:
        why.append(f"{'、'.join(left)} 不计")
    return total, "；".join(why)


def _factor(q: dict, c: dict) -> Decimal:
    k = num(c.get("系数"))
    return num(q["系数"], "系数", 4) if k is None else k


def _cost(c: dict) -> Decimal | None:
    n, p = num(c["数量"]), num(c["进价"])
    return None if n is None or p is None else n * p


def compute(q: dict, plan: str = "") -> dict:
    """算出每行单价、金额、税、成本和毛利。金额只在行合计四舍五入到分；有未知进价时成本和毛利就是未知。"""
    q = apply_plan(q, plan)
    if q["计税"] not in MODE or q["取整"] not in ROUNDING:
        raise DocError("计税或取整写得不对")
    live = [c for c in q["成本项"] if not c.get("停用")]
    lines, notes = [], []
    for s in q["报价项"]:
        if s.get("自动"):
            continue
        n = num(s["数量"], f"{s['编号']} 的数量")
        if n is None:
            notes.append(("严重", f"{s['编号']} {s['名称']} 没有数量"))
        lines.append({"src": s, "n": n, "tax": rate(s["税率"]), "raw": None, "unit": None, "parts": []})
    by_id = {x["src"]["编号"]: x for x in lines}
    # 1 归入：一条成本的报价按份额分到各报价项
    for c in live:
        weights = [num(x["份额"]) for x in c["归入"]]
        for x, w in zip(c["归入"], weights):
            if x["报价"] in by_id:
                by_id[x["报价"]]["parts"].append((c, w / sum(weights)))
    for x in lines:
        s = x["src"]
        if s["锁价"]:
            x["unit"] = num(s["单价"])
        elif x["parts"] and x["n"]:
            c, share = x["parts"][0]
            if len(x["parts"]) == 1 and share == 1 and num(c["数量"]) == x["n"]:
                p = num(c["进价"])
                x["unit"] = None if p is None else p * _factor(q, c)
            else:
                sums = [None if (v := _cost(c)) is None else v * _factor(q, c) * share for c, share in x["parts"]]
                x["unit"] = None if None in sums else fine(sum(sums) / x["n"])
    # 2 分摊的费用加进未锁价的单价
    for c in (c for c in live if c.get("分摊") and not c["归入"]):
        if (v := _cost(c)) is None:
            notes.append(("严重", f"{c['编号']} {c['名称']} 没有进价，分摊不了"))
            continue
        open_ = [x for x in lines if not x["src"]["锁价"] and x["unit"] is not None and x["n"]]
        weights = [x["n"] * (x["unit"] if c["分摊"] == "金额" else 1) for x in open_]
        if not sum(weights):
            notes.append(("严重", f"{c['编号']} {c['名称']} 没有可以分摊的报价项（都锁价了或没有价格）"))
            continue
        fee = v * _factor(q, c)
        for x, w in zip(open_, weights):
            x["unit"] = fine(x["unit"] + fee * w / sum(weights) / x["n"])
    # 3 折扣和取整
    off = num(q.get("折扣"), "折扣", 4) if q.get("折扣") else Decimal(1)
    if not 0 < off <= 1:
        raise DocError("折扣写 0 到 1 之间的数，如 0.95")

    def settle(x: dict, unit: Decimal) -> None:
        if q["取整"] == "元" and not x["src"]["锁价"]:
            whole = yuan(unit)
            if not whole and unit:
                notes.append(("严重", f"{x['src']['编号']} {x['src']['名称']} 的单价 {money.plain(unit)} 取整到元会变成 0；换更大的单位，或不取整"))
            unit = whole
        x["unit"] = unit

    for x in lines:
        if x["unit"] is not None:
            settle(x, x["unit"] if x["src"]["锁价"] or off == 1 else fine(x["unit"] * off))
    # 4 安装费
    goods = [x for x in lines if x["src"]["分项"].split("/")[0] not in ("安装、调试", "软件、技术服务")]
    known = all(x["unit"] is not None and x["n"] is not None for x in goods)
    base = sum((cents(x["unit"] * x["n"]) for x in goods), Decimal(0)) if known else None
    fee, how = install_fee(q["安装"], [(x["src"]["单位"], x["n"]) for x in goods if x["n"] is not None], base)
    if q["安装"].partition("=")[0] not in ("", "不计", "含价"):
        auto = next((s for s in q["报价项"] if s.get("自动") == AUTO_INSTALL), None) or {}
        lines.append({"src": {"编号": "安装", "分项": "安装、调试", "名称": "安装调试", "品牌": "", "规格型号": "", "单位": "项", "数量": "1", "备注": "", "锁价": False, "自动": AUTO_INSTALL, **auto,
                              "税率": q.get("安装税率") or "0.09"}, "n": Decimal(1), "tax": rate(q.get("安装税率") or "0.09"), "unit": fee, "parts": [], "how": how})
        if fee is not None and q["取整"] == "元":
            settle(lines[-1], fee)
    # 5 目标总价：未锁价的按比例调，余下的几分给能整除的一行，没有就列一行尾差
    if q.get("目标总价"):
        _aim(q, lines, num(q["目标总价"], "目标总价", 2), notes)
    return _totals(q, lines, live, notes)


def _line_total(q: dict, x: dict) -> Decimal | None:
    if x["unit"] is None or x["n"] is None:
        return None
    return cents(shown(q, x) * x["n"])


def shown(q: dict, x: dict) -> Decimal:
    """报价单上印的单价：未税报价时是不含税单价，保留 4 位。"""
    return fine(x["unit"] / (1 + (x["tax"] or 0))) if q["计税"] == "未税" else x["unit"]


def _grand(q: dict, lines: list[dict]) -> Decimal | None:
    sums: dict[Decimal, Decimal] = {}
    for x in lines:
        if (v := _line_total(q, x)) is None:
            return None
        sums[x["tax"] or Decimal(0)] = sums.get(x["tax"] or Decimal(0), Decimal(0)) + v
    return sum((v + cents(v * r) if q["计税"] == "未税" else v for r, v in sums.items()), Decimal(0))


def _aim(q: dict, lines: list[dict], goal: Decimal, notes: list) -> None:
    now = _grand(q, lines)
    if now is None:
        raise DocError("有的项还没有价格，不能按目标总价调；先补进价或锁价")
    open_ = [x for x in lines if not x["src"]["锁价"] and x["unit"] and x["n"]]
    free = sum((cents(x["unit"] * x["n"]) for x in open_), Decimal(0))
    fixed = now - free if q["计税"] != "未税" else sum((cents(x["unit"] * x["n"]) for x in lines if x not in open_ and x["unit"] is not None), Decimal(0))
    if not free:
        raise DocError("全部锁价了，没有可以调的项；先解锁几项")
    if goal <= fixed:
        raise DocError(f"目标总价 {money.show(goal)} 不高于锁价部分 {money.show(fixed)}")
    k = (goal - fixed) / free
    for x in open_:
        x["unit"] = yuan(x["unit"] * k) if q["取整"] == "元" else cents(x["unit"] * k) or fine(x["unit"] * k)
    left = goal - _grand(q, lines)
    if left and q["计税"] != "未税" and q["取整"] == "分":
        for x in sorted(open_, key=lambda x: -x["unit"] * x["n"]):
            step = fine(left / x["n"])
            if x["unit"] + step > 0 and cents((x["unit"] + step) * x["n"]) - cents(x["unit"] * x["n"]) == left and abs(step) <= x["unit"] / 10:
                x["unit"] += step
                left = Decimal(0)
                break
    if left:
        big = max(open_, key=lambda x: x["unit"] * x["n"])
        tax = big["tax"] or Decimal(0)
        src = {"编号": "尾差", "分项": big["src"]["分项"], "名称": "优惠调整", "品牌": "", "规格型号": "", "单位": "项", "数量": "1", "税率": money.plain(tax), "备注": "", "锁价": True, "自动": AUTO_ADJUST}
        lines.append({"src": src, "n": Decimal(1), "tax": tax, "unit": left, "parts": []})
        if (gap := goal - _grand(q, lines)):
            notes.append(("提醒", f"未税报价折算后的总价和目标差 {money.show(gap)} 元"))


def _totals(q: dict, lines: list[dict], live: list[dict], notes: list) -> dict:
    rows, taxes = [], {}
    shares: dict[str, Decimal] = {}
    unknown = []
    costs_ex = Decimal(0)
    for c in live:
        v, r = _cost(c), rate(c["进项税率"])
        if v is None:
            unknown.append(f"{c['编号']} {c['名称']}")
            continue
        if r is None and v:
            notes.append(("提醒", f"{c['编号']} {c['名称']} 的进项税率未知，按不能抵扣算"))
        ex = cents(v / (1 + (r or 0)))  # 逐条到分再相加，和底价单的「成本合计」列一致
        costs_ex += ex
        if c["归入"]:
            for x, part in zip(c["归入"], split(ex, [num(x["份额"]) for x in c["归入"]])):
                shares[x["报价"]] = shares.get(x["报价"], Decimal(0)) + part
    missing = []
    for x in lines:
        s, amount = x["src"], _line_total(q, x)
        r = x["tax"] or Decimal(0)
        if x["tax"] is None:
            notes.append(("严重", f"{s['编号']} {s['名称']} 没有税率"))
        if amount is None:
            missing.append(f"{s['编号']} {s['名称']}")
            ex = tax = None
        elif q["计税"] == "未税":
            ex, tax = amount, cents(amount * r)
        else:
            ex = cents(amount / (1 + r))
            tax = amount - ex
        if ex is not None:
            t = taxes.setdefault(r, [Decimal(0), Decimal(0)])
            t[0] += ex
            t[1] += amount
        row = {k: s.get(k, "") for k in PUBLIC} | {"单价": None if x["unit"] is None else shown(q, x), "含税单价": x["unit"], "金额": amount, "未税金额": ex, "税额": tax, "锁价": bool(s["锁价"]), "自动": s.get("自动", "")}
        lacking = any(_cost(c) is None for c, _ in x["parts"])
        own = None if lacking or (not x["parts"]) else cents(shares.get(s["编号"], Decimal(0)))
        row |= {"成本": own, "毛利": None if own is None or ex is None else ex - own, "算法": x.get("how", "")}
        if row["毛利"] is not None and row["毛利"] < 0:
            notes.append(("严重", f"{s['编号']} {s['名称']} 低于成本，亏 {money.show(-row['毛利'])} 元（不含税）"))
        if not x["parts"] and s.get("自动") != AUTO_ADJUST and amount:
            notes.append(("提醒", f"{s['编号']} {s['名称']} 没有对应的成本，毛利按零成本算"))
        rows.append(row)
    by_tax = []
    for r, (ex, gross) in sorted(taxes.items(), reverse=True):
        if q["计税"] == "含税":  # 只印含税金额时，税额按这个税率的合计算一次，和表里的公式一致
            tax = cents(gross / (1 + r) * r)
            ex = gross - tax
        else:
            tax = cents(ex * r) if q["计税"] == "未税" else gross - ex
        by_tax.append({"税率": r, "未税": ex, "税额": tax, "含税": ex + tax})
    total = None if missing else sum((x["含税"] for x in by_tax), Decimal(0))
    ex = None if missing else sum((x["未税"] for x in by_tax), Decimal(0))
    cost = None if unknown else cents(costs_ex)
    profit = None if cost is None or ex is None else ex - cost
    margin = None if profit is None or not ex else profit / ex
    least = rate(q["最低毛利率"], "最低毛利率") or Decimal(0)
    if unknown:
        notes.append(("重要", f"没有进价，成本和毛利未知：{'、'.join(unknown)}"))
    if missing:
        notes.append(("严重", f"没有价格，总价不完整：{'、'.join(missing)}"))
    if margin is not None and margin < least:
        notes.append(("重要", f"毛利率 {money.percent(fine(margin))} 低于最低 {money.percent(least)}"))
    if q["待核对"]:
        notes.append(("严重", f"识别来的明细还没核对：{'、'.join(q['待核对'])}（核对后 doc quote edit <编号> --confirm）"))
    floor = None
    if cost is not None and ex:
        floor = cents(cost / (1 - least) * total / ex) if total is not None else None
    return {"行": rows, "税": by_tax, "未税合计": ex, "税额合计": None if missing else total - ex, "总价": total, "成本": cost, "毛利": profit, "毛利率": margin, "底价": floor, "提醒": list(dict.fromkeys(notes)), "模型": q}


# ── 对外、展开、比较 ─────────────────────────────

def public(q: dict, plan: str = "") -> dict:
    """给客户的内容：逐个字段抄白名单，其余一概不带。"""
    got = compute(q, plan)
    if got["总价"] is None or any("没有税率" in t for _, t in got["提醒"]):
        raise DocError("还不能出报价单：" + "；".join(t for g, t in got["提醒"] if g == "严重"))
    notes = list(q["说明"])
    if q["安装"] == "含价" and not any("安装" in t for t in notes):
        notes.append("以上单价已含安装调试。")
    return {**{k: copy.deepcopy(q.get(k, "")) for k in HEAD if k != "说明"}, "说明": notes, "计税": q["计税"], "结构": q["结构"],
            "行": [{k: r[k] for k in (*PUBLIC, "单价", "金额", "未税金额", "税额")} for r in got["行"]],
            "税": got["税"], "未税合计": got["未税合计"], "税额合计": got["税额合计"], "总价": got["总价"]}


def expand(q: dict, copies: str = "1", plan: str = "") -> list[dict]:
    """把组合拆成要采购的物料，同名同规格合并，给 stock 用。只带物料和数量，不带价格。"""
    times = num(copies, "份数", 4)
    if not times or times <= 0:
        raise DocError("份数要大于 0")
    out: dict[tuple, dict] = {}
    for c in apply_plan(q, plan)["成本项"]:
        if c.get("停用") or c.get("分摊") or not c["归入"]:
            continue
        if category(c["名称"]) != "设备、材料":
            continue
        n = num(c["数量"], f"{c['编号']} 的数量")
        if n is None:
            raise DocError(f"{c['编号']} {c['名称']} 没有数量，不能展开")
        key = tuple(c[k] for k in ("名称", "品牌", "规格型号", "单位"))
        row = out.setdefault(key, {"物品": c["名称"], "品牌": c["品牌"], "规格型号": c["规格型号"], "单位": c["单位"], "数量": Decimal(0)})
        row["数量"] += n * times
    return [r | {"数量": money.plain(r["数量"])} for r in out.values()]


def identity(r: dict) -> tuple:
    return tuple(re.sub(r"\s+", "", str(r.get(k, ""))).lower() for k in ("名称", "规格型号"))


def compare(a: dict, b: dict) -> dict:
    """两版报价逐项比较；先按编号对，编号对不上的按名称和规格。"""
    x, y = compute(a), compute(b)
    left, out = {r["编号"]: r for r in x["行"]}, []
    for r in y["行"]:
        old = left.get(r["编号"])
        if old is None or (identity(old) != identity(r) and old["名称"] != r["名称"]):
            old = next((o for o in left.values() if identity(o) == identity(r)), None)
        if old is None:
            out.append({"项": r["名称"], "变化": "新增", "原": "", "新": f"{r['数量']} {r['单位']} × {money.plain(r['单价'], 2)}", "差额": r["金额"]})
            continue
        left.pop(old["编号"])
        diff = [f"{k} {_text(old[k])} → {_text(r[k])}" for k in ("名称", "品牌", "规格型号", "单位", "数量", "单价", "税率", "备注") if old[k] != r[k]]
        if diff:
            gap = None if old["金额"] is None or r["金额"] is None else r["金额"] - old["金额"]
            out.append({"项": r["名称"], "变化": "；".join(diff), "原": money.show(old["金额"]), "新": money.show(r["金额"]), "差额": gap})
    out += [{"项": r["名称"], "变化": "删除", "原": money.show(r["金额"]), "新": "", "差额": None if r["金额"] is None else -r["金额"]} for r in left.values()]
    return {"明细": out, "总价": [x["总价"], y["总价"]], "成本": [x["成本"], y["成本"]], "毛利率": [x["毛利率"], y["毛利率"]]}


def _text(v) -> str:
    return money.plain(v) if isinstance(v, Decimal) else str(v or "空")
