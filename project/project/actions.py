"""会改项目的操作：每个函数只算出 Plan（预览），由命令行确认后交给 journal 执行。"""
from __future__ import annotations

import os
import re
import urllib.parse
import uuid
from collections.abc import Callable, Iterable
from datetime import date
from pathlib import Path

from ruamel.yaml.comments import CommentedMap

from . import ProjectError, model, naming, overview
from .config import NEEDS, PHASES, Config
from .journal import Plan, file_hash
from .model import Project

# 这些后续事项填了对应字段就算处理好；其余的用 edit --done 勾掉
SATISFIED: dict[str, Callable[[Project], bool]] = {
    "商务信息": lambda p: p.get("合同金额") is not None and p.get("签约日期") is not None,
    "进度计划": lambda p: p.get("进度模式", "无") != "无",
    "设备清单": lambda p: p.get("设备管理", "不管理") != "不管理",
    "实际竣工日期": lambda p: p.get("实际竣工") is not None,
    **{k: (lambda p, k=k: bool(p.get(k))) for k in ("未成交原因", "暂停原因", "终止原因")},
}


# ── 写概览 ──────────────────────────────────────────

def _cell(v: object) -> str:
    return str("" if v is None else v).replace("|", "\\|").replace("\n", " ")


def _table(head: Iterable[str], rows: Iterable[Iterable[object]]) -> str:
    head = list(head)
    return "\n".join([f"| {' | '.join(head)} |", "|" + "---|" * len(head),
                      *(f"| {' | '.join(map(_cell, r))} |" for r in rows)]) + "\n"


def sections(p: Project) -> dict[str, str]:
    """概览正文里由程序写的小节。关掉的功能保留数据，小节只留一句话。"""
    out, body = {}, p.ov.body
    if p.get("管理模式") == "标准":
        rows = [(m.phase, m.name, m.need, m.state + ("（手工）" if m.manual else ""),
                 "、".join(f"[{f.rpartition('/')[2]}](<{f}>)" for f in m.files[:5]) + (f" 等 {len(m.files)} 个" if len(m.files) > 5 else ""))
                for m in sorted(p.materials(), key=lambda m: PHASES.index(m.phase))]
        out["资料清单"] = _table(("阶段", "资料", "要求", "状态", "文件"), rows)
    elif "<!-- project:资料清单 " in body:
        out["资料清单"] = "当前不核对资料，原有设置已保留。\n"
    if p.get("设备管理", "不管理") != "不管理":
        detailed = p.get("设备管理") == "详细"
        keys = ("名称", "类别", "型号", "数量", "单位", *(("序列号", "安装位置") if detailed else ()), "备注")
        out["设备"] = _table(keys, [[i.get(k) for k in keys] for i in p.items("设备清单")])
    elif "<!-- project:设备 " in body:
        out["设备"] = "当前不管理设备，原有清单已保留。\n"
    mode = p.get("进度模式", "无")
    if mode == "简单":
        out["进度"] = _table(("节点", "计划", "实际", "偏差（天）"), [[r[k] for k in ("名称", "计划", "完成", "偏差")] for r in p.schedule()])
    elif mode == "完整":
        out["进度"] = _table(("编号", "任务", "负责人", "计划", "实际", "依赖", "偏差（天）"), [
            (t.get("编号"), t.get("名称"), t.get("负责人"), _span(t.get("计划开始"), t.get("计划结束")),
             _span(t.get("实际开始"), t.get("实际结束")), "、".join(map(str, t.get("依赖") or [])), r["偏差"])
            for t, r in zip(p.items("任务"), p.schedule())])
    elif "<!-- project:进度 " in body:
        out["进度"] = "当前不管理进度，原有计划已保留。\n"
    return out


def _span(a, b) -> str:
    return f"{a or '…'} 至 {b or '…'}" if a or b else ""


def save(plan: Plan, p: Project, note: str = "") -> Plan:
    for key in model.DATES:
        overview.day(p.meta.get(key), key)
    plan.write(p.folder / overview.NAME, p.ov.render(sections(p)), note, seen=p.seen)
    return plan


def touch(p: Project) -> None:
    p.meta["最近跟进"] = date.today()


def _put_list(p: Project, key: str, values: list) -> None:
    if values:
        p.meta[key] = values
    else:
        p.meta.pop(key, None)


# ── 新建 ──────────────────────────────────────────

def new(cfg: Config, company: str, city: str, name: str, mode: str, values: dict[str, object], now: date | None = None) -> Plan:
    place = cfg.need_root() / naming.part(company, "所属公司")
    if not place.is_dir():
        known = "、".join(c.name for c in model.companies(cfg)) or "无"
        raise ProjectError(f"没有公司文件夹「{company}」；已有：{known}")
    base = place / cfg["客户项目目录"]
    folder = naming.inside(base / naming.folder(city, name), cfg.need_root())
    if folder.exists():
        raise ProjectError(f"已经有 {folder}；要纳入管理用 project adopt")
    meta = blank({"项目名称": naming.part(name, "项目名称"), "城市": naming.part(city, "城市"), "所属公司": company,
                  "管理模式": mode, "状态": None if mode == "简单" else "跟进中", "创建日期": now or date.today(), "最近跟进": now or date.today()})
    for k, v in values.items():
        if k in ("项目名称", "城市", "所属公司", "管理模式"):
            raise ProjectError(f"{k}已经由命令参数给出，不用再 --set")
        meta[k] = model.value_of(k, v, cfg)
    meta["已确认状态"] = meta["状态"]
    p = Project(folder, company, overview.Overview(meta, f"\n# {folder.name}\n\n## 项目说明\n\n## 备注\n"), cfg, [])
    _fill_materials(p)
    if meta["状态"] != "跟进中":
        _follow_up(p)
    plan = Plan(f"新建项目 {folder.name}", folder)
    plan.mkdir(base)
    plan.mkdir(folder)
    return save(plan, p)


def blank(values: dict) -> CommentedMap:
    meta = CommentedMap({"类型": overview.KIND, "标识": uuid.uuid4().hex[:12]})
    for k in model.FIELDS:
        meta[k] = values.get(k)
    meta["设备管理"], meta["进度模式"] = meta["设备管理"] or "不管理", meta["进度模式"] or "无"
    return meta


def _fill_materials(p: Project) -> None:
    """标准项目第一次需要资料清单时按模板写入；已经有的不动。"""
    if p.get("管理模式") != "标准":
        return
    category = p.get("项目类别")
    if not category:
        raise ProjectError(f"标准项目要有项目类别：{'、'.join(p.cfg.categories)}")
    if p.words("子系统") or not p.items("资料"):
        p.cfg.template(category, p.words("子系统"))  # 先校验类别和子系统
    if not p.items("资料"):
        p.meta["模板版本"] = p.cfg.version(category)
        p.meta["资料"] = [model.from_template(i) for i in p.cfg.template(category, p.words("子系统"))]


def _follow_up(p: Project) -> None:
    if p.simple:
        return
    todo = p.words("待办")
    todo += [t for t in p.cfg["状态引导"].get(p.status) or [] if t not in todo]
    _put_list(p, "待办", todo)


def settle(p: Project) -> None:
    _put_list(p, "待办", [t for t in p.words("待办") if not (t in SATISFIED and SATISFIED[t](p))])


# ── 编辑 ──────────────────────────────────────────

def edit(p: Project, values: dict[str, object] | None = None, *, materials: dict[str, str] | None = None,
         add: list[dict] = (), remove: list[str] = (), done: list[str] = (), confirm: list[str] = (),
         relocate: bool = False) -> Plan:
    """改字段、资料设置、待办。values 里改了名称、城市或公司时，连同文件夹、文件名前缀和链接一起改；
    概览里手工改的名称要 relocate 才执行。"""
    values = dict(values or {})
    relocate = relocate or bool(values.keys() & {"项目名称", "城市", "所属公司"})
    plan = Plan(f"编辑 {p.name}", p.folder)
    before = p.meta.get("已确认状态", p.status)
    systems = p.words("子系统")
    for k, v in values.items():
        if k in ("类型", "标识", "资料", "节点", "任务", "设备清单", "待办", "待确认", "已确认状态", "模板版本"):
            raise ProjectError(f"「{k}」不能用 --set 改")
        p.meta[k] = model.value_of(k, v, p.cfg)
    if p.get("状态") is None and not p.simple:  # 简单切到标准：原来没有状态才从跟进中开始
        p.meta["状态"] = p.meta["已确认状态"] = before = "跟进中"
    if p.status not in (*model.STATUSES, *(("",) if p.simple else ())):
        raise ProjectError(f"状态「{p.status}」不对；可选：{'、'.join(model.STATUSES)}")
    if ("状态" in values or "状态" in confirm or "all" in confirm) and p.status != before:
        if p.status == "已暂停":
            p.meta["暂停前状态"] = before
        else:
            p.meta.pop("暂停前状态", None)
        _follow_up(p)
        p.meta["已确认状态"] = p.status
        plan.notes.append(f"状态 {before} → {p.status}")
    _fill_materials(p)
    if p.items("资料") and (values.keys() & {"项目类别", "子系统"}) and (p.words("子系统") != systems or "项目类别" in values):
        _apply_upgrade(p, [c for c in model.upgrade(p) if c.kind in ("新增", "移除")])
    rows = {str(r.get("名称")): r for r in p.items("资料")}

    def row(name: str) -> dict:
        if name not in rows:
            raise ProjectError(f"{p.name} 没有资料「{name}」；已有：{'、'.join(rows) or '无'}")
        return rows[name]

    for item in add:
        naming.part(item["名称"], "资料名称")
        if item["名称"] in rows:
            raise ProjectError(f"已经有资料「{item['名称']}」")
        if item["阶段"] not in PHASES or item["要求"] not in NEEDS:
            raise ProjectError(f"资料写成 名称:阶段:要求；阶段 {'、'.join(PHASES)}；要求 {'、'.join(NEEDS)}")
        p.meta.setdefault("资料", []).append(item)
        rows[item["名称"]] = item
    for name, state in (materials or {}).items():
        if state == "自动":
            row(name).pop("设置", None)
        elif state in model.SETTINGS:
            row(name)["设置"] = state
        else:
            raise ProjectError(f"资料设置「{state}」不对；可选：{'、'.join(model.SETTINGS)}、自动")
    for name in remove:
        p.meta["资料"].remove(row(name))
        _put_list(p, "已移除资料", [*p.words("已移除资料"), name])
    if unknown := [t for t in done if t not in p.words("待办")]:
        raise ProjectError(f"待办里没有：{'、'.join(unknown)}；现有：{'、'.join(p.words('待办')) or '无'}")
    _put_list(p, "待办", [t for t in p.words("待办") if t not in done])
    waiting = p.words("待确认")
    if unknown := [t for t in confirm if t not in (*waiting, "all", "状态")]:
        raise ProjectError(f"待确认里没有：{'、'.join(unknown)}；现有：{'、'.join(waiting) or '无'}")
    _put_list(p, "待确认", [] if "all" in confirm else [t for t in waiting if t not in confirm and t not in values])
    settle(p)
    if values or materials or add or remove or done or confirm:
        touch(p)
    if relocate and p.wanted != p.folder:
        return move_project(plan, p)
    return save(plan, p)


def _apply_upgrade(p: Project, changes: list[model.Change]) -> None:
    rows = p.items("资料")
    for c in changes:
        at = next((i for i, r in enumerate(rows) if r.get("名称") == c.name), None)
        if c.kind == "新增":
            rows.append(model.from_template(c.item))
        elif c.kind == "更新":
            keep = {k: v for k, v in rows[at].items() if k in ("设置", "文件")}
            rows[at] = {**model.from_template(c.item), **keep}
        elif c.kind == "移除":
            del rows[at]
    p.meta["资料"] = rows


def upgrade(p: Project, names: list[str] = ()) -> Plan:
    """按现在的模板升级资料清单；names 给出时只升级这几项。"""
    changes = [c for c in model.upgrade(p) if c.kind != "保留"]
    if unknown := set(names) - {c.name for c in changes}:
        raise ProjectError(f"{p.name} 没有这些可升级的项：{'、'.join(sorted(unknown))}")
    picked = [c for c in changes if not names or c.name in names]
    plan = Plan(f"升级模板 {p.name}", p.folder)
    plan.notes += [f"{c.kind} {c.name}：{c.text}" for c in picked]
    _apply_upgrade(p, picked)
    if len(picked) == len(changes):
        p.meta["模板版本"] = p.cfg.version(p.get("项目类别"))
    return save(plan, p)


# ── 改名和搬移 ──────────────────────────────────────

LINK = re.compile(r"(\]\()(<[^>\n]+>|[^)\s]+)(\))")
WIKI = re.compile(r"(\[\[)([^\]|#\n]+)([^\]\n]*\]\])")


def _relink(text: str, at: Path, where: Callable[[Path], Path], names: dict[str, str]) -> str:
    """at 这份 Markdown 里的链接，按 where（旧绝对路径 → 新绝对路径）重写；指向没变的链接原样保留。"""
    def link(m: re.Match) -> str:
        raw = m.group(2)
        target, sep, anchor = raw.strip("<>").partition("#")
        path = urllib.parse.unquote(target)
        if not path or re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", path):
            return m.group(0)
        old = Path(os.path.normpath(at.parent / path))
        new = where(old)
        if path.startswith("/"):
            fresh = str(new)
        elif new == old and where(at).parent == at.parent:
            return m.group(0)
        else:
            fresh = os.path.relpath(new, where(at).parent)
        if fresh == os.path.normpath(path):
            return m.group(0)
        if target != path:
            fresh = urllib.parse.quote(fresh)
        fresh += sep + anchor
        return f"{m.group(1)}{f'<{fresh}>' if raw.startswith('<') or re.search(r'[\s()]', fresh) else fresh}{m.group(3)}"

    def wiki(m: re.Match) -> str:
        parts = [names.get(naming.nfc(s), s) for s in m.group(2).split("/")]
        return f"{m.group(1)}{'/'.join(parts)}{m.group(3)}"

    return WIKI.sub(wiki, LINK.sub(link, text))


def _markdown(cfg: Config, bases: Iterable[Path]) -> list[Path]:
    found = set()
    for base in bases:
        for at, dirs, names in os.walk(base):
            dirs[:] = [d for d in dirs if not d.startswith(".") and naming.nfc(d) != cfg["历史目录"]]
            found |= {Path(at, n) for n in names if n.endswith(".md") and not n.startswith(".")}
    return sorted(p for p in found if not p.is_symlink() and p.stat().st_size < 2_000_000)


def move_project(plan: Plan, p: Project) -> Plan:
    """把文件夹、带项目名前缀的文件和指向它们的链接改到概览里写的公司、城市和名称。"""
    cfg, old, new = p.cfg, p.folder, p.wanted
    naming.inside(new, cfg.need_root())
    if not new.parents[1].is_dir():
        raise ProjectError(f"没有公司文件夹「{new.parents[1].name}」")
    if new.exists() and not new.samefile(old):
        raise ProjectError(f"已经有 {new}，不能改成这个名字")
    prefixes = [(naming.nfc(old.name), new.name), (naming.split(old.name)[1], naming.split(new.name)[1])]
    originals, renamed = {naming.nfc(f) for f in p.words("客户原件")}, {}
    for f in p.files:
        base = naming.nfc(Path(f).name)
        for a, b in prefixes:
            if a != b and base.startswith(a) and re.match(r"[_\-. （(]", base[len(a):]) and naming.nfc(f) not in originals:
                renamed[f] = str(Path(f).with_name(b + base[len(a):]))
                break
    for f, g in renamed.items():
        if (old / g).exists() and not (old / g).samefile(old / f):
            raise ProjectError(f"改名后 {g} 会和已有文件重名，先处理这个文件")
    if len(set(renamed.values())) != len(renamed):
        raise ProjectError("改名后有文件会重名，先处理这些文件")

    def where(path: Path) -> Path:
        if path != old and old not in path.parents:
            return path
        rel = str(path.relative_to(old))
        return new if rel == "." else new / renamed.get(rel, rel)

    names = {naming.nfc(old.name): new.name}
    for f, g in renamed.items():
        names |= {naming.nfc(Path(f).name): Path(g).name, naming.nfc(Path(f).stem): Path(g).stem}
    mine = old / overview.NAME
    for md in _markdown(cfg, {old.parent, *cfg.linked()}):
        if md == mine:
            continue
        seen = file_hash(md)
        try:
            text = md.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue
        if (fresh := _relink(text, md, where, names)) != text:
            plan.write(md, fresh, "更新链接", seen=seen)
    p.ov.body = re.sub(rf"^# {re.escape(old.name)}[ \t]*$", f"# {new.name}", _relink(p.ov.body, mine, where, names), count=1, flags=re.M)
    p.files = [renamed.get(f, f) for f in p.files]
    for r in p.items("资料"):
        if r.get("文件"):
            r["文件"] = [renamed.get(f, f) for f in r["文件"]]
    if "登记台账" not in p.words("待办") and p.status not in ("", "跟进中", "未成交"):
        _put_list(p, "待办", [*p.words("待办"), "登记台账"])
    save(plan, p)
    for f, g in renamed.items():
        plan.move(old / f, old / g, "文件名前缀")
    plan.mkdir(new.parent)
    plan.move(old, new, "项目文件夹")
    return plan


# ── 归档资料、设备、备注 ─────────────────────────────

def version_name(history: Path, name: str, day: date, taken: set[str] = frozenset()) -> str:
    """旧版在历史版本里的名字：合同.docx → 合同_v2_20261106.docx。"""
    stem, ext = Path(name).stem, Path(name).suffix
    used = {p.name for p in history.iterdir()} if history.is_dir() else set()
    pattern = re.compile(rf"^{re.escape(naming.nfc(stem))}_v(\d+)_\d{{8}}{re.escape(ext)}$")
    last = max((int(m.group(1)) for n in used | set(taken) if (m := pattern.match(naming.nfc(n)))), default=0)
    return f"{stem}_v{last + 1}_{day:%Y%m%d}{ext}"


def archive(p: Project, sources: list[Path], name: str = "", kind: str = "内部", category: str = "", keep: bool = True) -> Plan:
    """把文件收进项目：同名最新版名字固定，旧版入历史版本。kind：内部用短名，对外带项目名，客户原件保留原名。"""
    plan = Plan(f"归档资料到 {p.name}", p.folder)
    files: list[Path] = []
    for s in sources:
        if s.is_dir():
            files += sorted(f for f in s.rglob("*") if f.is_file() and not any(x.startswith(".") for x in f.relative_to(s).parts))
        elif s.is_file():
            files.append(s)
        else:
            raise ProjectError(f"找不到文件：{s}")
    if not files:
        raise ProjectError("没有可归档的文件")
    material = next((r for r in p.items("资料") if r.get("名称") == name), None)
    category = category or (material or {}).get("分类") or ""
    if category and category not in p.cfg["分类目录"]:
        raise ProjectError(f"分类「{category}」不对；可选：{'、'.join(p.cfg['分类目录'])}")
    place = p.folder / p.cfg["分类目录"][category] if category else p.folder
    naming.inside(place, p.folder)
    title, history = naming.split(p.name)[1], p.folder / p.cfg["历史目录"]
    naming.inside(history, p.folder)
    targets: dict[Path, Path] = {}
    taken: set[str] = set()
    for f in files:
        if kind == "客户原件":
            base = naming.part(f.name, "文件名")
        else:
            stem = f.stem if not name else name if len(files) == 1 else f"{name}_{f.stem}"
            if kind == "对外" and not stem.startswith((title, p.name)):
                stem = f"{title}_{stem}"
            base = naming.part(stem + f.suffix, "文件名")
        if base == overview.NAME:
            raise ProjectError(f"{overview.NAME} 由 project 管理，不能归档成这个名字")
        target = place / base
        if target in targets:
            raise ProjectError(f"{targets[target]} 和 {f} 归档后同名（{base}）")
        targets[target] = f
        inside = p.folder.resolve() in f.resolve().parents
        if target.exists():
            if target.samefile(f):
                continue
            if file_hash(target) == file_hash(f):
                plan.notes.append(f"{base} 和已有的内容相同，不重复归档")
                continue
            old = version_name(history, base, date.fromtimestamp(target.stat().st_mtime), taken)
            taken.add(old)
            plan.mkdir(history)
            plan.move(target, history / old, "旧版")
        plan.mkdir(place)
        (plan.copy if keep and not inside else plan.move)(f, target)
        rel = str(target.relative_to(p.folder))
        if inside:
            p.files = [x for x in p.files if p.folder / x != f]
        if rel not in p.files:
            p.files.append(rel)
        if kind == "客户原件" and rel not in p.words("客户原件"):
            p.meta["客户原件"] = [*p.words("客户原件"), rel]
        if material is not None and name not in base and rel not in (material.get("文件") or []):
            material["文件"] = [*(material.get("文件") or []), rel]
    if not plan.steps:
        return plan
    touch(p)
    return save(plan, p)


def add_device(p: Project, item: dict) -> Plan:
    mode = p.get("设备管理", "不管理")
    if mode == "不管理":
        raise ProjectError(f"{p.name} 现在不管理设备；先 project edit {p.name} --set 设备管理=简单（或 详细）")
    item = {k: v for k, v in item.items() if v not in (None, "")}
    item["名称"] = str(item["名称"]).strip()
    item.setdefault("类别", "设备")
    item["数量"] = model.money(item.get("数量", 1), "数量")
    rows = p.items("设备清单")
    if mode == "详细" and item["类别"] == "设备":
        if item["数量"] != 1:
            raise ProjectError("详细管理时一台设备一行，数量只能是 1；材料加 --material-item")
        if not item.get("序列号"):
            raise ProjectError("详细管理时每台设备要有序列号（--sn）")
    if item.get("序列号") and any(str(r.get("序列号")) == str(item["序列号"]) for r in rows):
        raise ProjectError(f"序列号 {item['序列号']} 已经在清单里")
    p.meta["设备清单"] = [*rows, item]
    touch(p)
    return save(Plan(f"登记设备到 {p.name}", p.folder), p, item["名称"])


def add_note(p: Project, text: str) -> Plan:
    line = f"- {date.today()} {' '.join(text.split())}\n"
    m = re.search(r"^## 备注[ \t]*\n\n?", p.ov.body, re.M)
    if m:
        p.ov.body = p.ov.body[:m.end()].rstrip("\n") + "\n\n" + line + p.ov.body[m.end():]
    else:
        p.ov.body = p.ov.body.rstrip() + f"\n\n## 备注\n\n{line}"
    touch(p)
    return save(Plan(f"记备注到 {p.name}", p.folder), p)


# ── 接管 ──────────────────────────────────────────

# 旧概览里的写法 → 现在的字段
ALIASES = {"名称": "项目名称", "项目名": "项目名称", "公司": "所属公司", "类别": "项目类别", "客户名称": "客户", "客户单位": "客户",
           "联系电话": "电话", "项目地址": "地址", "经理": "项目经理", "负责人": "项目经理", "编号": "项目编号", "合同额": "合同金额",
           "报价": "报价金额", "竣工日期": "实际竣工", "签订日期": "签约日期", "created": "创建日期", "manager": "项目经理",
           "project_code": "项目编号"}


def guess(folder: Path, cfg: Config) -> tuple[dict[str, object], list[str]]:
    """从文件夹名、旧归档清单和文件名推测字段；返回 (字段, 哪些是推测的)。"""
    files, _ = model.files_in(folder, cfg)
    city, name = naming.split(folder.name)
    out: dict[str, object] = {"项目名称": name, "城市": city or None, "所属公司": folder.parent.parent.name}
    unsure = [] if city else ["城市"]
    category = None
    try:
        head = (folder / "归档清单.md").read_text(encoding="utf-8")
        if m := re.search(r"^type: *(.+)$", head, re.M):
            category = m.group(1).strip()
        if m := re.search(r"^created: *(\d{4}-\d\d-\d\d)", head, re.M):
            out["创建日期"] = overview.day(m.group(1))
    except (OSError, UnicodeDecodeError):
        pass
    if category not in cfg.categories:
        text = naming.nfc(folder.name + " " + " ".join(files))
        category = next((c for c, words in (("智慧消防", ("消防", "烟感", "火灾")), ("弱电智能化", ("弱电", "智能化", "监控", "布线", "门禁")))
                         if c in cfg.categories and any(w in text for w in words)), None)
        unsure.append("项目类别")
    out["项目类别"] = category
    joined = " ".join(naming.nfc(f) for f in files if "草稿" not in naming.nfc(f))
    out["状态"] = ("已竣工" if re.search("竣工验收", joined) else "待验收" if re.search(r"(?<!到货)验收单", joined) else
                 "实施中" if re.search("照片|调试|到货|施工日志", joined) else
                 "待实施" if re.search(r"(?<!采购)合同(?!清单|设备清单)", joined) else "跟进中")
    unsure.append("状态")
    return out, unsure


def adopt(folder: Path, cfg: Config, mode: str, values: dict[str, object]) -> Plan:
    """接管已有文件夹：只写 项目概览.md，原来的文件、名字和目录都不动。旧概览的文字和自定义字段保留。"""
    naming.inside(folder, cfg.need_root())
    if folder.parent not in [c / cfg["客户项目目录"] for c in model.companies(cfg)]:
        raise ProjectError(f"{folder} 不在 <公司>/{cfg['客户项目目录']}/ 下面")
    path = folder / overview.NAME
    ov, seen = overview.load(folder) if path.is_file() else (overview.Overview(CommentedMap(), ""), None)
    if ov.managed:
        raise ProjectError(f"{folder.name} 已经接管")
    found, unsure = guess(folder, cfg)
    if mode == "简单":  # 只记录资料，不猜类别和状态；旧概览里写明的照样带过来
        found |= {"项目类别": None, "状态": None}
        unsure = [u for u in unsure if u not in ("项目类别", "状态")]
    meta = blank({**found, "管理模式": mode, "最近跟进": date.today()})
    for k, v in ov.meta.items():
        key = ALIASES.get(k, k)
        if key in ("类型", "标识", "管理模式") or v is None:
            continue
        try:
            meta[key] = model.value_of(key, v, cfg)
            unsure = [u for u in unsure if u != key]
        except ProjectError:
            meta[f"原{key}"] = v  # 旧值不合现在的写法，原样留下
            if key not in unsure:
                unsure.append(key)
    for k, v in values.items():
        meta[k] = model.value_of(k, v, cfg)
        unsure = [u for u in unsure if u != k]
    meta["创建日期"] = meta["创建日期"] or date.fromtimestamp(folder.stat().st_mtime)
    meta["已确认状态"] = meta["状态"]
    plan = Plan(f"接管项目 {folder.name}", folder)
    body = ov.body
    if overview.LEGACY_MARK in body:  # 生成的旧概览：原文进历史版本，新概览不带标记，desk 就不会再覆盖它
        history = folder / cfg["历史目录"]
        plan.mkdir(history)
        plan.write(history / version_name(history, overview.NAME, date.today()), path.read_bytes(), "旧概览原文")
        body = ""
    body = body if body.strip() else f"\n# {folder.name}\n\n## 项目说明\n\n## 备注\n"
    p = Project(folder, folder.parent.parent.name, overview.Overview(meta, body), cfg, model.files_in(folder, cfg)[0], seen)
    _put_list(p, "待确认", unsure)
    if mode == "标准" and not p.get("项目类别"):
        raise ProjectError(f"{folder.name} 推测不出项目类别，加 --category {'|'.join(cfg.categories)}")
    _fill_materials(p)
    old = [f for f in p.files if f in cfg["旧概览文件"]]
    if old:
        plan.notes.append(f"旧说明文件保留在原处：{'、'.join(old)}")
    return save(plan, p)


def organize(p: Project) -> Plan:
    """单独确认的整理：旧式阶段子目录里的文件移回项目目录；重名的留在原处。"""
    plan, taken = Plan(f"整理目录 {p.name}", p.folder), {naming.nfc(x.name) for x in p.folder.iterdir()}
    moved: dict[str, str] = {}
    for sub in p.cfg["旧阶段目录"]:
        base = p.folder / naming.part(sub, "旧阶段目录")
        if not base.is_dir() or base.is_symlink():
            continue
        for f in sorted(base.iterdir()):
            if f.name.startswith("."):
                continue
            if naming.nfc(f.name) in taken:
                plan.notes.append(f"{sub}/{f.name} 在项目目录里有同名的，留在原处")
                continue
            taken.add(naming.nfc(f.name))
            plan.move(f, p.folder / f.name)
            moved[f"{sub}/{f.name}"] = f.name
    if not plan.steps:
        return plan

    def where(path: Path) -> Path:
        for a, b in moved.items():
            if path == p.folder / a or p.folder / a in path.parents:
                return p.folder / b / path.relative_to(p.folder / a)
        return path

    p.ov.body = _relink(p.ov.body, p.folder / overview.NAME, where, {})
    p.files = [str(where(p.folder / f).relative_to(p.folder)) for f in p.files]
    for r in p.items("资料"):
        if r.get("文件"):
            r["文件"] = [str(where(p.folder / f).relative_to(p.folder)) for f in r["文件"]]
    _put_list(p, "客户原件", [str(where(p.folder / f).relative_to(p.folder)) for f in p.words("客户原件")])
    return save(plan, p)
