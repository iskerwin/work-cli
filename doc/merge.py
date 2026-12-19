"""内部底价单和对外报价单各自改过以后，和上次的版本三方合并。两边改了同一处且不一样就是冲突，逐项选一边才写。
成本只来自内部；对外删掉的项，成本停用但保留。"""
from __future__ import annotations

import copy
from pathlib import Path

from . import DocError, importer, money, quote

SIDE = {"内部": "采用底价单里的值", "对外": "采用报价单里的值"}
FIELDS = ("名称", "品牌", "规格型号", "单位", "数量", "单价", "税率", "备注")
REMOVED = "删除"


def _rows(q: dict) -> dict[str, dict]:
    return {r["编号"]: r for r in quote.compute(q)["行"] if not r["自动"]}


def _norm(k: str, v) -> str:
    if k in ("数量", "单价", "税率"):
        got = money.rate(v) if k == "税率" else money.num(v)
        return "" if got is None else money.plain(got)
    return " ".join(str(v or "").split())


def changes(base: dict[str, dict], now: dict[str, dict]) -> dict[str, str]:
    """{「L1.数量」: 新值}；删掉的是 {「L1」: 删除}。"""
    out = {}
    for key, old in base.items():
        if key not in now:
            out[key] = REMOVED
            continue
        out |= {f"{key}.{k}": _norm(k, now[key].get(k)) for k in FIELDS if k in now[key] and _norm(k, now[key][k]) != _norm(k, old[k])}
    return out


def read_public(path: Path, base: dict) -> tuple[dict[str, dict], list[dict], dict]:
    """改过的报价单 → (对上编号的项, 新增的项, 自动行的新单价)。先按名称、规格和顺序对，再按名称，最后按原来的位置。"""
    got = importer.read(path)
    if got.check:
        raise DocError("合并要用 Excel 或 Word 的报价单；PDF 和图片是识别出来的，先用 doc quote compare 看差异，再手工改")
    every = {r["编号"]: r for r in quote.compute(base)["行"]}
    found, left, rows = {}, dict(every), list(got.rows)
    for same in (lambda a, b: quote.identity(a) == quote.identity(b), lambda a, b: quote.identity(a)[0] == quote.identity(b)[0]):
        for r in list(rows):
            hits = [k for k, b in left.items() if same(r, b)]
            peers = [x for x in rows if same(x, r)]
            if hits and (len(hits) == 1 and len(peers) == 1 or len(hits) == len(peers)):
                found[hits[0]] = r
                left.pop(hits[0])
                rows.remove(r)
    order = list(every)
    for r in list(rows):  # 只改了名称的：前后两项都对上，中间正好空一项
        i = got.rows.index(r)
        before = next((k for k, x in found.items() if i and x is got.rows[i - 1]), None)
        after = next((k for k, x in found.items() if i + 1 < len(got.rows) and x is got.rows[i + 1]), None)
        want = order[order.index(before) + 1] if before and order.index(before) + 1 < len(order) else order[0] if i == 0 else None
        if want in left and (after is None or order.index(after) == order.index(want) + 1) and _norm("数量", r.get("数量")) == _norm("数量", every[want]["数量"]):
            found[want] = r
            left.pop(want)
            rows.remove(r)
    auto = {k: found.pop(k) for k in list(found) if every[k]["自动"]}
    return found, rows, {every[k]["自动"]: r.get("单价", "") for k, r in auto.items()} | {every[k]["自动"]: REMOVED for k in left if every[k]["自动"]}


def merge(base: dict, inside: dict | None = None, outside: Path | None = None, choose: dict[str, str] | None = None, prefer: str = "") -> tuple[dict, list[dict], list[str]]:
    """返回 (合并后的模型, 还没解决的冲突, 说明)。有冲突时不要写。"""
    choose, notes = dict(choose or {}), []
    if bad := [v for v in [*choose.values(), *([prefer] if prefer else [])] if v not in SIDE]:
        raise DocError(f"「{bad[0]}」不对，选 {'、'.join(SIDE)}")
    out = copy.deepcopy(inside or base)
    if outside is None:
        return out, [], notes
    old = _rows(base)
    found, added, auto = read_public(outside, base)
    mine = changes(old, _rows(out)) if inside else {}
    theirs = changes(old, found)
    if base["计税"] == "未税":  # 报价单上是不含税单价，折回含税存
        notes.append("报价单是未税单价，已折成含税单价保存")
    conflicts, take = [], {}
    used = set()
    for key, value in theirs.items():
        line, _, name = key.partition(".")
        rivals = {k: v for k, v in mine.items() if k == key or (k.partition(".")[0] == line and REMOVED in (v, value))}
        if rivals and rivals != {key: value}:
            side = choose.get(key) or choose.get(line) or prefer
            used |= {key, line}
            if not side:
                text = "；".join(REMOVED if v == REMOVED else f"{k.partition('.')[2]} {v or '空'}" for k, v in rivals.items())
                conflicts.append({"项": key, "名称": old[line]["名称"], "原": "" if value == REMOVED else _norm(name, old[line][name]), "内部": text, "对外": value or "空"})
                continue
            if side == "内部":
                continue
        take[key] = value
    if unknown := [k for k in choose if k not in used]:
        raise DocError(f"没有这处冲突：{'、'.join(unknown)}")
    live = {r["编号"] for r in out["报价项"]}
    for key, value in take.items():
        line, _, name = key.partition(".")
        if value == REMOVED:
            if line in live:
                quote.remove(out, line)
                notes.append(f"{line} {old[line]['名称']} 对外删掉了，成本停用但保留")
            continue
        if line not in live:  # 内部删了、选了对外：从原来的版本找回
            _revive(out, base, line)
            live.add(line)
        if name == "单价" and base["计税"] == "未税" and value:
            tax = money.rate(quote.find(out, line)["税率"]) or 0
            value = money.plain((money.num(value) * (1 + tax)).quantize(money.Decimal("1e-8")))
        quote.edit(out, line, **{name: value})
    new = [r for r in out["报价项"] if r["编号"] not in old]
    for r in added:
        if any(quote.identity(x) == quote.identity(r) for x in new):
            same = next(x for x in new if quote.identity(x) == quote.identity(r))
            if _norm("数量", same["数量"]) != _norm("数量", r.get("数量")):
                side = choose.get(r["名称"]) or prefer
                if not side:
                    conflicts.append({"项": r["名称"], "名称": r["名称"], "原": "", "内部": f"新增 {same['数量']}", "对外": f"新增 {r.get('数量')}"})
                elif side == "对外":
                    quote.edit(out, same["编号"], 数量=r.get("数量", ""))
            continue
        unit = r.get("单价", "")
        if unit and base["计税"] == "未税":
            unit = money.plain((money.num(unit) * (1 + (money.rate(r.get("税率")) or 0))).quantize(money.Decimal("1e-8")))
        c, l = quote.add(out, r["名称"], part=r.get("分项", ""), 品牌=r.get("品牌", ""), 规格型号=r.get("规格型号", ""), 单位=r.get("单位", ""), 数量=r.get("数量", ""), 税率=r.get("税率", ""), 单价=unit, 备注=r.get("备注", ""))
        notes.append(f"{l} {r['名称']} 是对外新增的，{c} 的进价还没有填")
    for what, value in auto.items():
        was = next((x for x in quote.compute(base)["行"] if x["自动"] == what), None)
        if what == quote.AUTO_INSTALL and value == REMOVED:
            out["安装"] = "不计"
            notes.append("对外删掉了安装费，安装改为不计")
        elif what == quote.AUTO_INSTALL and _norm("单价", value) != _norm("单价", was["单价"]):
            tax = money.rate(base.get("安装税率") or "0.09") if base["计税"] == "未税" else 0
            out["安装"] = f"固定={money.plain(money.cents(money.num(value) * (1 + tax)))}"
            notes.append(f"对外改了安装费，安装改为 {out['安装']}")
        elif what == quote.AUTO_ADJUST and value == REMOVED:
            out["目标总价"] = ""
            notes.append("对外删掉了尾差，目标总价取消")
    if take and out.get("目标总价"):
        notes.append(f"还按目标总价 {out['目标总价']} 调其余各项；不要就 doc quote edit <编号> --target -")
    return out, conflicts, notes


def _revive(out: dict, base: dict, line: str) -> None:
    out["报价项"].append(copy.deepcopy(quote.find(base, line)))
    for c in base["成本项"]:
        if any(x["报价"] == line for x in c["归入"]):
            mine = next((x for x in out["成本项"] if x["编号"] == c["编号"]), None)
            if mine is None:
                out["成本项"].append(copy.deepcopy(c))
            else:
                mine["归入"] = copy.deepcopy(c["归入"])
                mine.pop("停用", None)
