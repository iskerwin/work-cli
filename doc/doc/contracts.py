"""合同：按类型出草稿、换角色、增减条款、从报价带入明细和金额，比较、审查、签署登记。条款是起草底稿，未经法律审核，这里不下法律结论。"""
from __future__ import annotations

import difflib
import re
import tempfile
from decimal import Decimal
from pathlib import Path

from . import DocError, archive, clauses, library, money, quote
from .engine import build_contract_template as build
from .engine import fill_docx

NOTICE = "条款是起草用的底稿，未经法律审核；签订前请核对，重要合同请律师看"
ACTION = {"new": "起草合同", "show": "查看合同内容和状态", "edit": "修改条款、角色和要填的内容", "compare": "比较两份合同并列出重要差异", "review": "核对一份合同有没有填全、写法对不对",
          "sign": "登记双方签署件", "state": "修改合同状态", "link": "关联报价、补充协议等", "remind": "列出到期和久未签署的合同"}
RISKY = re.compile(r"[¥￥\d]|[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{2,}|甲方|乙方|税|违约|解除|赔偿|免除|不承担|质保|验收|付款|管辖|保密|期限")


def kind_of(name: str) -> str:
    """合同类型：全名，或只对应一种的关键词。"""
    got = [k for k in clauses.TYPES if name == k] or [k for k in clauses.TYPES if name and (name in k or name in clauses.TYPES[k][0]["title"])]
    if len(got) != 1:
        raise DocError(f"{'没有' if not got else '不止一种'}合同类型「{name}」，可选：{'、'.join(clauses.TYPES)}")
    return got[0]


def spec(kind: str, extra: list[str], without: list[str]) -> dict:
    """这份合同用的条款：默认的，加可选的，去掉不要的；别处还引用着的条不能去掉。"""
    base = clauses.TYPES[kind][0]
    items = list(base["clauses"])
    for name in extra:
        if name not in clauses.OPTIONAL:
            raise DocError(f"没有可选条款「{name}」，有：{'、'.join(clauses.OPTIONAL)}")
        items.insert(max(1, len(items) - 2), clauses.OPTIONAL[name][0])
    for name in without:
        hit = [c for c in items if name in (c[0], c[1])]
        if not hit:
            raise DocError(f"没有条款「{name}」，有：{'、'.join(c[0] for c in items)}")
        if hit[0][1] in ("subject", "other"):
            raise DocError(f"「{hit[0][0]}」不能去掉")
        keys = {hit[0][1], *(s[1] for s in hit[0][2] if s != "TABLE" and s[1])}
        rest = [c for c in items if c is not hit[0]]
        if users := [c[0] for c in rest if any(f"<<{k}>>" in str(c[2]) for k in keys)]:
            raise DocError(f"「{hit[0][0]}」还被「{'、'.join(users)}」引用，先去掉那些条，或保留它")
        items = rest
    return base | {"clauses": items}


def _tables(kind: str, q: dict) -> tuple[list[list[str]], dict, Decimal]:
    """(合同里的价格表, 附件一的明细, 总价)。合同都写含税价；未税报价折成含税，总价不变。"""
    got = quote.compute(q)
    if got["总价"] is None or any(g == "严重" for g, _ in got["提醒"]):
        raise DocError("这份报价还不能做合同：" + "；".join(t for g, t in got["提醒"] if g == "严重"))
    total = got["总价"]
    if q["计税"] == "未税":
        got = quote.compute(got["模型"] | {"计税": "含税", "目标总价": str(total)})
    rows = got["行"]
    items = [[str(n), r["名称"], r["品牌"], r["规格型号"], r["单位"], money.plain(Decimal(r["数量"])), money.show_unit(r["含税单价"]), money.show(r["金额"])] for n, r in enumerate(rows, 1)]
    if clauses.TYPES[kind][0]["table"] and clauses.TYPES[kind][0]["table"][0] is clauses.GOODS:
        table = items
    else:
        groups: dict[tuple, list] = {}
        for r in rows:
            g = groups.setdefault((r["分项"].split("/")[0], Decimal(r["税率"])), [Decimal(0), Decimal(0)])
            g[0] += r["未税金额"]
            g[1] += r["金额"]
        table = [[str(n), name, money.show(ex), money.percent(r), money.show(gross - ex), money.show(gross)] for n, ((name, r), (ex, gross)) in enumerate(groups.items(), 1)]
    rates: dict[Decimal, list[str]] = {}
    for r in rows:
        names = rates.setdefault(Decimal(r["税率"]), [])
        if (part := r["分项"].split("/")[0]) not in names:
            names.append(part)
    tax = money.percent(next(iter(rates))) if len(rates) == 1 else "、".join(f"{money.percent(k)}（{'、'.join(v)}）" for k, v in rates.items())
    return table, {"明细": items, "税率": tax}, total


def _attach(items: list[list[str]]):
    """附件一的明细表，和正文的价格表同一种画法。"""
    def make(doc) -> str:
        widths = [w for _, w in clauses.GOODS]
        head = '<w:tr><w:trPr><w:cantSplit/></w:trPr>' + "".join(build.cell(w, doc.p("TableHead", doc.run(h))) for h, w in clauses.GOODS) + "</w:tr>"
        body = "".join("<w:tr><w:trPr><w:cantSplit/></w:trPr>" + "".join(
            build.cell(w, doc.p("TableText" if i in (1, 3) else "TableNumber" if i > 5 else "TableCenter", doc.run(v))) for i, (w, v) in enumerate(zip(widths, r))) + "</w:tr>" for r in items)
        return build.fixed_table("ContractTable", widths, [head, body]) + doc.p("BodyText", doc.run("技术参数以产品资料为准。"))
    return make


def empty(kind: str, side: str = "", **more) -> dict:
    return {"类型": kind, "我方": side or clauses.TYPES[kind][1], "甲方": {}, "乙方": {}, "可选条款": [], "去掉条款": [], "填写": {}, "报价": None, **more}


def flip(d: dict) -> None:
    """我方换到另一边：双方资料对调，条款按甲方、乙方写，不变。"""
    d["我方"] = "甲方" if d["我方"] == "乙方" else "乙方"
    d["甲方"], d["乙方"] = d["乙方"], d["甲方"]


def render(d: dict, no: str, title: str, q: dict | None = None, style: str = "正式规范") -> tuple[bytes, list[str], str]:
    """(docx, 还没填的空, 金额)。"""
    kind = spec(d["类型"], d["可选条款"], d["去掉条款"])
    values: dict = {"合同名称": title, "合同编号": no or "（无编号）"}
    for s in ("甲方", "乙方"):
        u = d[s]
        values |= {k: v for k, v in ((f"{s}名称", u.get("名称")), (f"{s}统一社会信用代码", u.get("统一社会信用代码")), (f"{s}地址", u.get("地址")), (f"{s}联系人及电话", u.get("联系人") or u.get("电话"))) if v}
    values |= {k: v for k, v in (("开户银行", d["乙方"].get("开户银行")), ("银行账号", d["乙方"].get("银行账号"))) if v}
    amount, table = "", None
    if q:
        table, more, total = _tables(d["类型"], q)
        amount = str(total)
        values |= {"合同总价（小写）": money.show(total), "合同总价（大写）": money.words(total), "税率": more["税率"]}
        if d["类型"] not in ("补充协议", "保密协议", "其他合作协议"):
            kind = kind | {"filled": {"att1": _attach(more["明细"])}}
    elif (typed := d["填写"].get("合同总价（小写）")) and (v := money.num(typed, "合同总价")) is not None:
        amount = str(money.cents(v))
        values |= {"合同总价（小写）": money.show(v), "合同总价（大写）": money.words(v)}
    typed = {k: v for k, v in d["填写"].items() if k not in ("合同总价（小写）", "合同总价（大写）")}
    if q and (bad := [k for k in d["填写"] if k in ("合同总价（小写）", "合同总价（大写）", "税率")]):
        raise DocError(f"{'、'.join(bad)}由报价带入，不能另填；要改就改报价")
    with tempfile.TemporaryDirectory(prefix="doc-contract-") as tmp:
        src, out = Path(tmp) / "a.dotx", Path(tmp) / "b.docx"
        build.build(src, contract=kind)
        t = fill_docx.Template(src)
        keys = t.keys()
        if unknown := [k for k in typed if k not in keys]:
            raise DocError(f"这种合同里没有「{'、'.join(unknown)}」；要填的空：{'、'.join(t.blanks())}")
        if table and kind["table"] and t.columns():
            values["表格"] = table
        t.fill({k: v for k, v in (values | typed).items() if k in keys})
        left = t.blanks()
        t.save(out)
        raw = out.read_bytes()
    if style != "正式规范":
        raw = library.restyle(raw, style)
    return raw, left, amount


# ── 比较和审查 ─────────────────────────────

def compare(a: Path, b: Path) -> list[dict]:
    """逐段比较：重要的（金额、日期、责任、期限等）排在前面。只列差异，不判断谁对。"""
    from .engine.legacy import modern

    try:
        x, y = (text(modern(p)) for p in (a, b))
    except SystemExit as e:
        raise DocError(str(e)) from None
    out = []
    for tag, i, j, k, m in difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        old, new = x[i:j], y[k:m]
        pairs = list(zip(old, new)) if len(old) == len(new) else [("\n".join(old), "\n".join(new))]
        for o, n in pairs:
            inside = _inline(o, n)
            out.append({"变化": "修改" if o and n else "新增" if n else "删除", "原": o, "新": n, "差别": inside, "重要": bool(RISKY.search("".join(inside) if inside else o + n)) or bool(o and n and _numbers(o) != _numbers(n))})
    return sorted(out, key=lambda r: not r["重要"])


def _numbers(t: str) -> list[str]:
    return re.findall(r"\d[\d,.]*%?", t)


def _inline(o: str, n: str) -> list[str]:
    if not o or not n:
        return []
    return [f"{o[i:j] or '（无）'} → {n[k:m] or '（无）'}" for tag, i, j, k, m in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes() if tag != "equal"]


def text(path: Path) -> list[str]:
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        got = [line.strip() for p in PdfReader(path).pages for line in (p.extract_text() or "").splitlines() if line.strip()]
        if not got:
            raise DocError(f"{path.name} 是扫描件，先识别：doc convert {path.name} --pdf 识别，识别结果要人工核对")
        return got
    return library.plain(path)


def summary(rows: list[dict], a: str, b: str) -> bytes:
    """修订摘要（docx）：给人核对用。"""
    import io

    from docx import Document

    d = Document()
    d.core_properties.author = ""
    d.add_heading("修订摘要", 1)
    d.add_paragraph(f"原稿：{a}\n修订稿：{b}\n共 {len(rows)} 处差异，其中 {sum(r['重要'] for r in rows)} 处涉及金额、日期、责任或期限。本摘要只列差异，不是法律意见。")
    t = d.add_table(1, 4)
    t.style = "Table Grid"
    for c, v in zip(t.rows[0].cells, ("级别", "变化", "原稿", "修订稿")):
        c.text = v
    for r in rows:
        for c, v in zip(t.add_row().cells, ("重要" if r["重要"] else "一般", r["变化"], r["原"], r["新"])):
            c.text = v
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def states() -> dict[str, str]:
    return archive.CONTRACT_STATE
