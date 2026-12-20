"""项目进度：简单的节点或完整的任务，都存在 项目概览.md；导出 Excel 给同事填，回填时三方比较。"""
from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import ProjectError, actions, model
from .journal import Plan
from .model import Project
from .overview import day

NODE_FIELDS = ("名称", "计划", "实际", "备注")
COLUMNS = ("编号", *model.TASK_FIELDS)
BASE = "_基准"  # 隐藏工作表：导出时的值，回填时用来分清是谁改的
DAYS = ("计划", "实际", "计划开始", "计划结束", "实际开始", "实际结束")


def _key(p: Project) -> str:
    mode = p.get("进度模式", "无")
    if mode == "无":
        raise ProjectError(f"{p.name} 还没有启用进度：project progress {p.name} mode 简单（或 完整）")
    return "节点" if mode == "简单" else "任务"


def fields_of(key: str) -> tuple[str, ...]:
    return NODE_FIELDS if key == "节点" else model.TASK_FIELDS


def clean(name: str, raw: object) -> object:
    if isinstance(raw, str):
        raw = raw.strip()
    if raw in (None, ""):
        return None
    if name in DAYS:
        return day(raw, name)
    if name == "依赖":
        return [x for x in re.split(r"[,，、;；\s]+", str(raw)) if x] if not isinstance(raw, list) else [str(x) for x in raw]
    return str(raw)


def _norm(row: dict, names: tuple[str, ...]) -> dict:
    return {n: clean(n, row.get(n)) or None for n in names}


def next_id(rows: list[dict]) -> str:
    return f"T{max((int(m.group(1)) for r in rows if (m := re.fullmatch(r'T(\d+)', str(r.get('编号'))))), default=0) + 1}"


def validate(rows: list[dict], key: str) -> list[str]:
    """硬错误直接报；返回提醒（依赖顺序）。"""
    seen: dict[str, dict] = {}
    for r in rows:
        if not r.get("名称"):
            raise ProjectError("每一项都要有名称")
        ident = str(r["编号"] if key == "任务" else r["名称"])
        if ident in seen:
            raise ProjectError(f"{key}「{ident}」重复")
        seen[ident] = r
        for a, b in (("计划开始", "计划结束"), ("实际开始", "实际结束")):
            if (x := clean(a, r.get(a))) and (y := clean(b, r.get(b))) and x > y:
                raise ProjectError(f"{r['名称']} 的{b}早于{a}")
    if key == "节点":
        return []
    for r in rows:
        if unknown := [d for d in r.get("依赖") or [] if d not in seen]:
            raise ProjectError(f"{r['名称']} 依赖的任务不存在：{'、'.join(unknown)}")
    state: dict[str, int] = {}

    def visit(i: str, path: tuple[str, ...]) -> None:
        if state.get(i) == 1:
            raise ProjectError(f"任务依赖成环：{' → '.join([*path[path.index(i):], i])}")
        if state.get(i) == 2:
            return
        state[i] = 1
        for d in seen[i].get("依赖") or []:
            visit(d, (*path, i))
        state[i] = 2

    for i in seen:
        visit(i, ())
    out = []
    for r in rows:
        for d in r.get("依赖") or []:
            a, b = clean("计划结束", seen[d].get("计划结束")), clean("计划开始", r.get("计划开始"))
            if a and b and b < a:
                out.append(f"{r['名称']} 计划 {b} 开始，早于前置任务 {seen[d]['名称']} 的完成 {a}")
    return out


def _write(p: Project, key: str, rows: list[dict], title: str) -> Plan:
    plan = Plan(f"{title} {p.name}", p.folder)
    plan.notes += validate(rows, key)
    p.meta[key] = rows
    actions.touch(p)
    return actions.save(plan, p)


def put(p: Project, ident: str, values: dict[str, object]) -> Plan:
    """改一项；没有就新增。ident 是编号或名称。"""
    key = _key(p)
    if unknown := set(values) - set(fields_of(key)):
        raise ProjectError(f"{key}没有这些字段：{'、'.join(sorted(unknown))}；可用：{'、'.join(fields_of(key))}")
    rows = list(p.items(key))
    row = next((r for r in rows if ident in (str(r.get("编号")), str(r.get("名称")))), None)
    if row is None:
        row = {"编号": next_id(rows), "名称": ident} if key == "任务" else {"名称": ident}
        rows.append(row)
    for k, v in values.items():
        v = clean(k, v)
        if k == "依赖":
            by_name = {str(r.get("名称")): str(r.get("编号")) for r in rows}
            v = [by_name.get(d, d) for d in v or []]
        if v in (None, []):
            row.pop(k, None)
        else:
            row[k] = v
    return _write(p, key, rows, "更新进度")


def remove(p: Project, ident: str) -> Plan:
    key = _key(p)
    rows = list(p.items(key))
    row = next((r for r in rows if ident in (str(r.get("编号")), str(r.get("名称")))), None)
    if row is None:
        raise ProjectError(f"没有{key}「{ident}」")
    if users := [str(r.get("名称")) for r in rows if str(row.get("编号")) in (r.get("依赖") or [])]:
        raise ProjectError(f"{'、'.join(users)} 依赖它，先改这些任务的依赖")
    rows.remove(row)
    return _write(p, key, rows, "删除进度项")


# ── Excel ──────────────────────────────────────────

def safe(v: object) -> object:
    return "、".join(map(str, v)) if isinstance(v, (list, tuple)) else v


def put_rows(ws, head: tuple[str, ...], rows: list[list], widths: dict[str, int] | None = None) -> None:
    for c, name in enumerate(head, 1):
        cell = ws.cell(1, c, name)
        cell.font, cell.fill = Font(bold=True), PatternFill("solid", fgColor="D9E2F3")
        cell.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(c)].width = (widths or {}).get(name, 14)
    for r, row in enumerate(rows, 2):
        for c, v in enumerate(row, 1):
            cell = ws.cell(r, c, safe(v))
            if isinstance(v, str):
                cell.data_type = "s"  # 以 = 开头的文字不当公式
            if hasattr(v, "year"):
                cell.number_format = "yyyy-mm-dd"
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def export(p: Project) -> bytes:
    key = _key(p)
    head = COLUMNS if key == "任务" else NODE_FIELDS
    rows = p.items(key)
    book = Workbook()
    ws = book.active
    ws.title = "进度"
    late = {r["名称"]: r["偏差"] for r in p.schedule()}
    put_rows(ws, (*head, "偏差（天）"), [[*(clean(h, r.get(h)) for h in head), late.get(str(r.get("名称")))] for r in rows],
             {"名称": 30, "备注": 30, "编号": 8})
    base = book.create_sheet(BASE)
    base.sheet_state = "hidden"
    base["A1"], base["A2"] = p.get("标识"), key
    for n, r in enumerate(rows, 3):
        base.cell(n, 1).value = json.dumps(_norm(r, head), ensure_ascii=False, default=str)
        base.cell(n, 1).data_type = "s"
    return to_bytes(book)


def to_bytes(book) -> bytes:
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@dataclass
class Merge:
    key: str
    rows: list[dict]
    changes: list[str] = field(default_factory=list)
    conflicts: dict[str, tuple[object, object]] = field(default_factory=dict)  # 项.字段 → (本地, 表格)
    notes: list[str] = field(default_factory=list)


def read_table(path: Path, sheet: str = "", mapping: dict[str, str] | None = None) -> tuple[list[dict], list[dict] | None, str, str]:
    """Excel → (行, 导出时的基准或 None, 项目标识, 节点|任务)。mapping：列名 → 字段。"""
    try:
        book = load_workbook(path, data_only=True)
    except Exception as e:  # 打不开的原因五花八门，都原样告诉用户
        raise ProjectError(f"{path} 打不开：{e}") from e
    if sheet and sheet not in book.sheetnames:
        raise ProjectError(f"没有工作表「{sheet}」；有：{'、'.join(book.sheetnames)}")
    ws = book[sheet or default_sheet(book.sheetnames)]
    base, ident, key = None, "", ""
    if BASE in book.sheetnames:
        b = book[BASE]
        ident, key = str(b["A1"].value or ""), str(b["A2"].value or "")
        base = [json.loads(b.cell(n, 1).value) for n in range(3, b.max_row + 1) if b.cell(n, 1).value]
    mapping = mapping or {}
    known = {*COLUMNS, *NODE_FIELDS}
    if bad := set(mapping.values()) - known:
        raise ProjectError(f"--map 的字段不对：{'、'.join(sorted(bad))}；可用：{'、'.join(COLUMNS)}（节点用 {'、'.join(NODE_FIELDS)}）")
    head_row, head = 0, {}
    for n, row in enumerate(ws.iter_rows(min_row=1, max_row=min(20, ws.max_row), values_only=True), 1):
        names = {c: mapping.get(str(v).strip(), str(v).strip()) for c, v in enumerate(row) if v is not None}
        if "名称" in names.values():
            head_row, head = n, {c: f for c, f in names.items() if f in known}
            break
    if not head_row:
        raise ProjectError("前 20 行里找不到「名称」列；历史表格用 --map 原列名=名称 指定")
    if len(set(head.values())) != len(head):
        raise ProjectError("有两列对应同一个字段，检查 --map")
    out = []
    for row in ws.iter_rows(min_row=head_row + 1, values_only=True):
        r = {f: clean(f, row[c]) for c, f in head.items()}
        if r.get("名称"):
            out.append(r)
        elif any(v is not None for v in r.values()):
            raise ProjectError("表格里有一行没有名称，补上再导入")
    return out, base, ident, key


def default_sheet(names: list[str]) -> str:
    return "进度" if "进度" in names else names[0]


def headers(path: Path) -> tuple[list[str], dict[str, list[str]]]:
    """每个工作表的表头：前 20 行里有「名称」的那行，没有就取文字最多的。"""
    try:
        book = load_workbook(path, data_only=True, read_only=True)
    except Exception as e:  # 打不开的原因五花八门，都原样告诉用户
        raise ProjectError(f"{path} 打不开：{e}") from e
    found = {}
    for ws in book.worksheets:
        rows = [[str(v).strip() for v in r if isinstance(v, str) and v.strip()] for r in ws.iter_rows(min_row=1, max_row=20, values_only=True)]
        found[ws.title] = next((r for r in rows if "名称" in r), max(rows, key=len, default=[]))
    names = book.sheetnames
    book.close()
    return names, found


def merge(p: Project, path: Path, sheet: str = "", mapping: dict[str, str] | None = None,
          resolve: dict[str, str] | None = None, prefer: str = "") -> Merge:
    """比较导出时、现在和表格三份。只有一边改的取改的那边；两边都改且不同的是冲突，要用 resolve 或 prefer 选。"""
    key = _key(p)
    theirs, base, ident, kind = read_table(path, sheet, mapping)
    if ident and ident != str(p.get("标识")):
        raise ProjectError(f"{path.name} 是从别的项目导出的（标识 {ident}）")
    if kind and kind != key:
        raise ProjectError(f"{path.name} 导出时是「{kind}」，项目现在用「{key}」")
    ident_of = "编号" if key == "任务" else "名称"
    if key == "任务" and any("计划" in r for r in theirs):
        raise ProjectError("完整任务要用 计划开始/计划结束，用 --map 对应")
    names = fields_of(key)
    rows = [dict(r) for r in p.items(key)]
    m, left = Merge(key, rows), dict(resolve or {})
    by_id = {str(r.get(ident_of)): r for r in rows}
    by_name = {str(r.get("名称")): r for r in rows}
    old = {str(b.get(ident_of)): b for b in base or []}
    met: set[str] = set()
    if ident_of == "编号":  # 同事加的行没有编号，依赖可能写名称
        for t in theirs:
            if not t.get("编号") and base is None and t["名称"] in by_name:
                t["编号"] = str(by_name[t["名称"]]["编号"])
        taken = [*rows, *theirs]
        for t in theirs:
            if not t.get("编号"):
                t["编号"] = next_id(taken)
        ids = {t["名称"]: t["编号"] for t in theirs}
        for t in theirs:
            if t.get("依赖"):
                t["依赖"] = [ids.get(d, d) for d in t["依赖"]]
    for t in theirs:
        i = str(t[ident_of])
        if i in met:
            raise ProjectError(f"表格里「{i}」出现了两次")
        met.add(i)
        mine, was = by_id.get(i), old.get(i)
        if mine is None:
            if was is not None:
                tag = f"{i}.整项"
                choice = left.pop(tag, prefer)
                if choice != "表格":
                    if choice != "本地" and _norm(t, names) != _norm(was, names):
                        m.conflicts[tag] = ("已删除", "有修改")
                    else:
                        m.notes.append(f"{t['名称']} 在项目里已删除，表格里的不恢复")
                    continue
            rows.append({k: v for k, v in t.items() if v not in (None, []) and k in (ident_of, *names)})
            m.changes.append(f"新增 {t['名称']}")
            continue
        for f in names:
            if f not in t:
                continue
            a, b, o = clean(f, mine.get(f)) or None, t[f] or None, clean(f, (was or {}).get(f)) or None
            if a == b or (base is not None and b == o):
                continue
            tag = f"{i}.{f}"
            if base is None and b is None:
                continue  # 历史表格里的空格不清掉已有内容
            if a != o if base is not None else a is not None:
                choice = left.pop(tag, prefer)
                if choice == "本地":
                    continue
                if choice != "表格":
                    m.conflicts[tag] = (a, b)
                    continue
            m.changes.append(f"{mine.get('名称')} 的{f}：{_text(a)} → {_text(b)}")
            if b is None:
                mine.pop(f, None)
            else:
                mine[f] = b
    if left:
        raise ProjectError(f"--resolve 里这些不是冲突：{'、'.join(left)}")
    if base is not None:
        m.notes += [f"表格里没有「{by_id[i].get('名称')}」，项目里保留（要删除用 progress remove）" for i in old if i not in met and i in by_id]
    return m


def _text(v: object) -> str:
    return "空" if v in (None, []) else str(safe(v))


def apply_merge(p: Project, m: Merge) -> Plan:
    plan = _write(p, m.key, m.rows, "回填进度")
    plan.notes = [*m.changes, *m.notes, *plan.notes]
    return plan
