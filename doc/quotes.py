"""报价的落地：生成内外两份文件、登记版本、三方合并、进价历史。文件改过而没合并时从不覆盖。"""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import DocError, archive, books, config, db, importer, merge, money, quote, sheets
from .config import Config
from .journal import Plan, file_hash

ACTION = {"new": "新建报价，可从客户清单、底价单或 stock 测算导入", "show": "查看明细、成本、毛利和提醒", "edit": "修改明细、系数、安装、折扣、目标总价等", "sync": "合并底价单和报价单里的手工改动",
          "compare": "比较两个版本或两份报价", "price": "查询进价历史，或导入供应商报价", "expand": "按份数展开成物料清单，给 stock 用"}
HEAD = {"标题": "报价标题", "客户": "客户名称", "项目": "项目名称", "报价单位": "我方公司全称", "联系人": "我方联系人和电话", "报价日期": "报价日期", "有效期": "报价有效期", "系数": "默认报价系数",
        "最低毛利率": "低于它时提醒", "计税": "含税、未税 或 并列", "取整": "分 或 元", "结构": "简单、分项、多级 或 多表", "安装": "安装费算法（如 按台=50/台）", "安装税率": "安装费的税率", "折扣": "对未锁价的项打折（如 0.95）",
        "目标总价": "含税总价调到多少（未锁价的按比例调）", "采用方案": "采用哪个备选方案"}
PRICES = {"参考": "清单里的价格不采用（默认）", "进价": "清单里的价格是我方进价", "报价": "清单里的价格是对外报价"}


def taxes(cfg: Config, company: str, project: str) -> dict[str, str]:
    return {k: money.plain(money.rate(cfg.get(k, company, project))) for k in quote.TAXES}


def start(cfg: Config, title: str, company: str, project: archive.Project | None, customer: str) -> dict:
    """按公司和项目的设置起一份空报价。"""
    name = project.name if project else ""
    get = lambda k: cfg.get(k, company, name)
    unit = books.find(cfg, company, "公司") if company and cfg.root else None
    who = books.find(cfg, customer) if customer and cfg.root else None
    q = quote.empty(标题=title, 客户=(who or {}).get("名称", customer), 项目=project.subject if project else "", 报价单位=(unit or {}).get("名称", company),
                    联系人=books.snapshot(cfg, unit).get("联系人", ""), 报价日期=config.today().isoformat(), 有效期=get("报价有效期"),
                    系数=money.plain(money.num(get("报价系数"))), 最低毛利率=money.plain(money.rate(get("最低毛利率"))), 计税=get("计税"), 取整=get("取整"))
    q["安装税率"] = money.plain(money.rate(get("安装税率")))
    return q


def head(q: dict, values: dict[str, str]) -> None:
    """改报价的整体设置。"""
    fixed = {"计税": quote.MODE, "取整": quote.ROUNDING, "结构": quote.STRUCTURE}
    for k, v in values.items():
        if k not in HEAD:
            raise DocError(f"没有设置「{k}」，可用：{'、'.join(HEAD)}")
        if k in fixed and v not in fixed[k]:
            raise DocError(f"{k}可选：{'、'.join(fixed[k])}")
        if k in ("最低毛利率", "安装税率") and v:
            v = "" if (r := money.rate(v, k)) is None else money.plain(r)
        if k in ("系数", "折扣", "目标总价") and v:
            n = money.num(v, k, 2 if k == "目标总价" else 4)
            if n is None or n <= 0:
                raise DocError(f"{k}要大于 0")
            v = money.plain(n)
        if k == "采用方案" and v and v not in q["方案"]:
            raise DocError(f"没有方案「{v}」，有：{'、'.join(q['方案']) or '（还没有）'}")
        q[k] = v
    if "安装" in values or "系数" in values or "折扣" in values:
        quote.compute(q)  # 写得不对当场报错


def model(a: dict, n: int = 0) -> dict:
    got = db.load(archive.version(a, n)["data"])
    if not got.get("报价项") and not got.get("成本项"):
        raise DocError(f"{archive.label(a)} 是接管的历史文件，没有可以计算的明细；用 doc quote new --from <文件> 另建一份")
    return got


def current(a: dict, role: str) -> dict | None:
    return next((f for f in archive.files(a["id"]) if f["role"] == role), None)


def unsynced(a: dict) -> list[str]:
    """生成之后又手工改过的文件。"""
    return [Path(f["path"]).name for role in ("草稿", "内部") if (f := current(a, role)) and Path(f["path"]).is_file() and file_hash(Path(f["path"])) != f["sha256"]]


def _paths(cfg: Config, a: dict, title: str) -> dict[str, Path]:
    at = {role: Path(f["path"]) for role in ("草稿", "内部") if (f := current(a, role))}
    folder = Path(a["folder"]) if a["folder"] else cfg.outputs() / f"{config.today()}-{archive.safe(title)}"
    name = archive.safe(title)
    want = {"草稿": folder / f"{name}_报价单_草稿.xlsx", "内部": folder / archive.INSIDE / f"{name}_底价单.xlsx"}
    if any(want[r].exists() and r not in at for r in want):
        name = f"{name}_{archive.safe(archive.label(a))}"
        want = {"草稿": folder / f"{name}_报价单_草稿.xlsx", "内部": folder / archive.INSIDE / f"{name}_底价单.xlsx"}
    return want | at


def save(plan: Plan, cfg: Config, a: dict, q: dict, why: str, seen: dict[str, str] | None = None, look: str = "") -> dict:
    """登记新版本，重写内外两份文件。seen：刚读过的手改文件的指纹，只有它们可以覆盖。"""
    if seen is None and (dirty := unsynced(a)):
        raise DocError(f"{'、'.join(dirty)} 手工改过，还没合并；先运行 doc quote sync {archive.label(a)}")
    got = quote.compute(q)
    n = archive.add_version(plan, a["id"], q, why)
    paths, old = _paths(cfg, a, q["标题"]), {r: current(a, r) for r in ("草稿", "内部")}
    look = look or cfg.get("文档风格", a["company"], a["project"])
    made = {"内部": sheets.internal(q)}
    try:
        made["草稿"] = sheets.public(q, look=look)
    except DocError as e:
        plan.notes.append(f"还没有生成报价单：{str(e).removeprefix('还不能出报价单：')}" + ("；原来的报价单没有更新" if old["草稿"] else ""))
    for role, raw in made.items():
        at = paths[role]
        plan.folder(at.parent)
        was = (seen or {}).get(role) or (old[role] or {}).get("sha256") if at.exists() else None
        plan.write(at, raw, "内部，不外发" if role == "内部" else "对外", seen=was)
        archive.add_file(plan, a["id"], n, role, at, raw)
    archive.update(plan, a, title=q["标题"], party_name=q["客户"], amount="" if got["总价"] is None else str(got["总价"]), **({"state": "草稿"} if a["state"] == "已定稿" else {}))
    _history(plan, q, archive.label(a))
    plan.notes += [f"{g}：{t}" for g, t in got["提醒"]]
    return got


def _history(plan: Plan, q: dict, source: str) -> None:
    for c in q["成本项"]:
        if not c.get("停用") and (p := money.num(c["进价"])):
            remember(plan, c, money.plain(p), c["进项税率"], c["供应商"], source)


def remember(plan: Plan, r: dict, price: str, tax: str, supplier: str, source: str) -> bool:
    """同一来源、同样的价格只记一次。"""
    row = {"name": r["名称"], "brand": r.get("品牌", ""), "spec": r.get("规格型号", ""), "unit": r.get("单位", ""), "price": price, "tax": tax, "supplier": supplier, "source": source}
    key = hashlib.sha256("|".join(row.values()).encode()).hexdigest()[:32]
    if db.get("price", key):
        return False
    plan.row("price", key, row | {"date": config.today().isoformat()})
    return True


def new(cfg: Config, title: str, *, company: str = "", project: archive.Project | None = None, customer: str = "", no: str = "自动", sources: list[Path] = (), sheet: str = "", prices: str = "参考",
        settings: dict[str, str] | None = None, items: list[dict] = (), match: bool = False, look: str = "") -> tuple[Plan, dict, dict]:
    company = company or (project.company if project else cfg.get("所属公司"))
    plan = Plan(f"新建报价 {title}", project.name if project else "")
    q = start(cfg, title, company, project, customer)
    keep = {k: v for k, v in q.items() if k in ("标题", "客户", "项目", "报价单位", "联系人") and v}
    for f in sources:
        got = importer.read(f, sheet)
        importer.into(q, got, taxes(cfg, company, project.name if project else ""), prices)
        plan.notes += got.notes
    q.update(keep)
    for r in items:
        quote.add(q, **r, taxes=taxes(cfg, company, project.name if project else ""))
    head(q, settings or {})
    if match:
        plan.notes += fill_prices(q)
    if not q["报价项"] and not q["成本项"]:
        raise DocError("还没有明细：加 --from <清单> 或 --item 名称=…,数量=…,进价=…")
    party = books.find(cfg, q["客户"]) if q["客户"] and cfg.root else None
    number = archive.issue(plan, cfg, company, "报价", no, project.name if project else "")
    key = archive.register(plan, "报价", title, company=company, no=number, project=project, party=party, party_name=q["客户"], data={"客户快照": books.snapshot(cfg, party), "公司快照": books.snapshot(cfg, books.find(cfg, company, "公司") if company and cfg.root else None)})
    a = next(s.new for s in plan.steps if s.path == f"archive/{key}")
    return plan, a, save(plan, cfg, a, q, "新建", look=look)


def sync(cfg: Config, a: dict, outside: Path | None = None, choose: dict[str, str] | None = None, prefer: str = "") -> tuple[Plan, list[dict], dict | None]:
    """合并两边的手工改动。outside：客户发回的报价单，不写就用登记的那份。有冲突时返回冲突，不写任何东西。"""
    base = model(a)
    files = {r: current(a, r) for r in ("草稿", "内部")}
    seen, inside = {}, None
    for role, f in files.items():
        if f and Path(f["path"]).is_file():
            seen[role] = file_hash(Path(f["path"]))
    if files["内部"] and seen.get("内部") and seen["内部"] != files["内部"]["sha256"]:
        inside = sheets.read_internal(Path(files["内部"]["path"]), base)
    draft = files["草稿"] if files["草稿"] and seen.get("草稿") else None
    if outside and draft and seen["草稿"] != draft["sha256"] and file_hash(outside) != seen["草稿"]:
        raise DocError(f"{Path(draft['path']).name} 也手工改过；先合并它（不加文件名再运行一次），再合并 {outside.name}")
    if not outside and draft and seen["草稿"] != draft["sha256"]:
        outside = Path(draft["path"])
    plan = Plan(f"合并报价 {archive.label(a)}", a["project"])
    if not inside and not outside:
        return plan, [], None
    out, conflicts, notes = merge.merge(base, inside, outside, choose, prefer)
    plan.notes += notes
    if conflicts:
        return plan, conflicts, None
    if out == base:  # 只改了格式或重新保存过：认下现在的文件，不出新版本
        for role, f in files.items():
            if f and role in seen and seen[role] != f["sha256"]:
                plan.row("file", f["id"], {"sha256": seen[role]}, f"{role}文件内容没有变化，更新指纹")
        return plan, [], None
    return plan, [], save(plan, cfg, a, out, "合并手工改动", seen=seen)


# ── 进价历史 ─────────────────────────────

def history(words: str = "", supplier: str = "") -> list[dict]:
    sql, args = "SELECT * FROM price WHERE 1", []
    for w in words.split():
        sql += " AND (name LIKE ? ESCAPE '\\' OR brand LIKE ? ESCAPE '\\' OR spec LIKE ? ESCAPE '\\' OR supplier LIKE ? ESCAPE '\\')"
        args += [f"%{archive._like(w)}%"] * 4
    if supplier:
        sql, args = sql + " AND supplier=?", [*args, supplier]
    return db.rows(sql + " ORDER BY date DESC, name", *args)


def common(limit: int = 30) -> list[dict]:
    """常用明细：出现次数多的在前。"""
    return db.rows("SELECT name, brand, spec, unit, count(*) n, max(date) date FROM price GROUP BY name, brand, spec, unit ORDER BY n DESC, date DESC LIMIT ?", limit)


def candidates(r: dict) -> list[dict]:
    """名称、规格、单位都相同的历史进价，写了品牌的品牌也要相同；从新到旧。"""
    same = lambda p: quote.identity({"名称": p["name"], "规格型号": p["spec"]}) == quote.identity(r) and (not r.get("单位") or not p["unit"] or p["unit"] == r["单位"]) and (not r.get("品牌") or p["brand"] == r["品牌"])
    return [p for p in history() if same(p)]


def fill_prices(q: dict) -> list[str]:
    """没有进价的按历史最近一次补，逐项说明来源；对不上的不猜。"""
    notes = []
    for c in q["成本项"]:
        if c.get("停用") or c["进价"] or not (got := candidates(c)):
            continue
        p = got[0]
        c["进价"], c["进项税率"], c["供应商"] = p["price"], p["tax"], c["供应商"] or p["supplier"]
        notes.append(f"{c['编号']} {c['名称']} 用了 {p['date']} 的历史进价 {p['price']}（{p['supplier'] or p['source']}），请确认")
    return notes


def supplier_prices(cfg: Config, f: Path, supplier: str, sheet: str = "") -> Plan:
    got = importer.read(f, sheet)
    who = books.find(cfg, supplier, "供应商") if cfg.root else None
    plan = Plan(f"导入供应商报价 {f.name}")
    plan.notes += got.notes
    if got.check:
        plan.notes.insert(0, "价格是识别出来的，入库前请逐项核对")
    n = 0
    for r in got.rows:
        price = money.num(r.get("单价") or r.get("成本单价"))
        if price is None:
            plan.notes.append(f"{r['来源']}「{r['名称']}」没有单价，没有导入")
            continue
        n += remember(plan, r, money.plain(price), r.get("进项税率") or r.get("税率") or "", (who or {}).get("名称", supplier), f.name)
    plan.notes.append(f"新增 {n} 条进价")
    return plan
