"""命令行：12 个一级命令。会改文件的命令先列预览；-y 直接执行，-n 只预览，--json 给脚本和 AI。"""
from __future__ import annotations

import argparse
from . import usage
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path

from ruamel.yaml import YAML, YAMLError

from . import ProjectError, actions, config, describe, docs, excel, external, home, index, journal, model, naming, overview, progress
from .config import Config
from .journal import Plan
from .model import Project

NOT_RUN = 3  # 没有执行：没有确认，或非交互时缺 -y（-n 是要求只看，退出码 0）
COMMANDS = {
    "list": "列出和筛选项目，导出汇总或更新台账", "show": "查看项目资料、进度和待处理事项", "new": "新建项目",
    "adopt": "接管已有的项目文件夹", "edit": "修改字段、状态、资料要求和待办", "check": "检查缺失、逾期和待确认",
    "add": "归档文件，制作文档，登记设备，记备注", "progress": "管理进度，导出和回填 Excel", "open": "打开项目，或在项目里运行 doc、device、tidy",
    "config": "查看、修改配置，升级资料模板", "history": "查看操作历史", "undo": "撤销指定操作（先检查后续改动）",
}


GROUPS = [("项目管理", ["list", "show", "new", "edit", "check"]), ("资料与进度", ["add", "progress", "open"]),
          ("接管与设置", ["adopt", "config"]), ("操作记录", ["history", "undo"])]


# ── 输出 ──────────────────────────────────────────

def width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def pad(text: str, n: int) -> str:
    return text + " " * max(0, n - width(text))


def table(rows: list[list[str]]) -> str:
    size = [max(width(r[c]) for r in rows) for c in range(len(rows[0]))]
    return "\n".join("  ".join(pad(v, n) for v, n in zip(r, size)).rstrip() for r in rows)


def dump(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask(question: str, default: str = "") -> str:
    return input(f"{question}{f'（{default}）' if default else ''}：").strip() or default


def choose(question: str, options: list[str], default: str = "") -> str:
    while True:
        print(f"{question}：" + "  ".join(f"{n}) {o}" for n, o in enumerate(options, 1)))
        got = ask("选编号" + ("，回车跳过" if not default else ""), default)
        if not got or got in options:
            return got
        if got.isdigit() and 1 <= int(got) <= len(options):
            return options[int(got) - 1]


def confirmed(a: argparse.Namespace, question: str) -> bool:
    """-n 不执行；-y 直接执行；终端里问一句；非交互或 --json 缺 -y 时不执行。"""
    if a.dry_run or a.yes:
        return not a.dry_run
    if a.json or not tty():
        if not a.json:  # JSON 里有「已执行」
            print("没有执行；确认无误后加 -y", file=sys.stderr)
        return False
    if ask(f"{question}[y/N]").lower() in ("y", "yes", "是"):
        return True
    print("已取消，没有执行", file=sys.stderr)
    return False


def stopped(a: argparse.Namespace) -> int:
    """没有执行时的退出码。"""
    if a.dry_run and not a.json:
        print("（仅预览，没有执行）")
    return 0 if a.dry_run else NOT_RUN


def finish(a: argparse.Namespace, plans: Plan | list[Plan], make: Callable[[], Plan] | None = None) -> int:
    """预览 → 确认 → 执行，执行后更新索引。make：确认后才能得出真正的步骤时，用它换掉预览里的计划。"""
    plans = [p for p in (plans if isinstance(plans, list) else [plans])]
    work = [p for p in plans if p.steps]
    result = {"预览": [{"操作": p.title, "步骤": p.lines()} for p in plans], "已执行": False, "历史": []}
    if not a.json:
        for p in plans:
            print(p.title)
            for line in p.lines() or ["没有需要改动的内容"]:
                print(f"  {line}")
    if not work:
        if a.json:
            dump(result)
        return 0
    if go := confirmed(a, "执行以上改动？"):
        for p in [make()] if make else work:
            try:
                result["历史"].append(journal.apply(p))
            except ProjectError as e:
                done = "、".join(result["历史"])
                raise ProjectError(f"{p.title}：{e}" + (f"\n前面 {len(result['历史'])} 个已完成，历史编号：{done}" if done else "")) from e
        result["已执行"] = True
        if a.cfg.root:
            index.scan(a.cfg)
    if a.json:
        dump(result)
    elif go:
        print(f"✓ 完成；撤销：project undo {result['历史'][-1]}")
    return 0 if go else stopped(a)


# ── 取项目 ──────────────────────────────────────────

def locate(cfg: Config, text: str) -> Path:
    """文件夹全名、公司/文件夹、路径，或只对应一个项目的关键词。"""
    every = model.folders(cfg)
    word = naming.nfc(text.rstrip("/"))
    names = [p for p in every if word in (naming.nfc(p.name), naming.nfc(f"{p.parent.parent.name}/{p.name}"), naming.nfc(str(p)))]
    if not names and (at := Path(text).expanduser()).is_dir():
        names = [p for p in every if p.samefile(at)]
    names = names or [p for p in every if word and word.lower() in naming.nfc(p.name).lower()]
    if len(names) == 1:
        return names[0]
    if not names:
        raise ProjectError(f"没有项目「{text}」")
    raise ProjectError(f"「{text}」对应多个项目：" + "、".join(f"{p.parent.parent.name}/{p.name}" for p in names[:10]))


def get(cfg: Config, text: str) -> Project:
    folder = locate(cfg, text)
    if not (folder / overview.NAME).is_file():
        raise ProjectError(f"{folder.name} 还没有接管：project adopt {shlex.quote(folder.name)}")
    p = model.load(folder, cfg)
    if not p.ov.managed:
        raise ProjectError(f"{folder.name} 的概览是旧格式，还没有接管：project adopt {shlex.quote(folder.name)}")
    index.used(folder)
    return p


def pairs(values: list[str] | None, what: str = "--set") -> dict[str, str]:
    out = {}
    for v in values or []:
        k, sep, x = v.partition("=")
        if not sep or not k.strip():
            raise ProjectError(f"{what} 写成 名称=值：{v}")
        out[k.strip()] = x.strip()
    return out


def output(cfg: Config, given: str | None, task: str, name: str) -> tuple[Plan, Path]:
    if given:
        path = Path(given).expanduser().absolute()
    else:
        base = Path(cfg["导出目录"]).expanduser() if cfg["导出目录"] else Path.home() / "Outputs/project"
        path = base / f"{date.today()}-{task}" / name
        for n in range(2, 100):
            if not path.exists():
                break
            path = path.with_name(f"{Path(name).stem}_{n}{Path(name).suffix}")
    if path.exists():
        raise ProjectError(f"已经有 {path}，没有覆盖")
    plan = Plan(f"导出{task}", path.parent)
    for d in reversed([d for d in path.parents if not d.exists()]):
        plan.mkdir(d)
    return plan, path


# ── 命令 ──────────────────────────────────────────

def cmd_list(a, cfg: Config) -> int:
    rows, _ = index.scan(cfg)
    rows = index.view(rows, a.view, a.query or "", company=a.company, city=a.city, status=a.status, category=a.category)
    if a.ledger:
        return _ledger(a, cfg, rows)
    if a.export is not None:
        chosen = [model.load(r.folder, cfg) for r in rows if r.managed]
        plan, path = output(cfg, a.export or None, "项目汇总", "项目汇总.xlsx")
        plan.write(path, excel.summary(chosen, {r.folder: len(r.issues) for r in rows}), f"{len(chosen)} 个项目")
        return finish(a, plan)
    if a.json:
        dump([r.json() for r in rows])
        return 0
    if not rows:
        print("没有符合条件的项目")
        return 0
    print(table([["公司", "项目", "类别", "状态", "待处理"],
                 *([r.company, r.name, str(r.fields.get("项目类别") or "-"), r.status, str(len(r.issues) or "-")] for r in rows)]))
    print(f"\n{len(rows)} 个项目，{sum(bool(r.issues) for r in rows)} 个有待处理事项")
    return 0


def _ledger(a, cfg: Config, rows: list[index.Row]) -> int:
    path = Path(a.ledger).expanduser().resolve()
    if not a.company:
        a.company = next((c.name for c in model.companies(cfg) if c.resolve() in path.parents), "")
        if not a.company:
            raise ProjectError("认不出这份台账是哪个公司的，加 --company")
    chosen = [model.load(r.folder, cfg) for r in rows if r.managed and r.company == a.company and r.business not in ("", "跟进中", "未成交")]
    diff, book = excel.compare(path, chosen, a.overwrite)
    plan = Plan(f"更新台账 {path.name}", path.parent)
    plan.notes += diff.lines()
    if diff.adds or diff.updates:
        plan.write(excel.next_version(path, date.today()), excel.write(diff, book), "台账新版，原文件不动")
    for p in chosen:
        if "登记台账" in p.words("待办"):
            actions._put_list(p, "待办", [t for t in p.words("待办") if t != "登记台账"])
            actions.save(plan, p, "勾掉 登记台账")
    return finish(a, plan)


def candidates(cfg: Config, command: str) -> list[tuple[str, str]]:
    """仅列目录和概览入口。重名判断覆盖全部公司，保证选中的值能由 locate 唯一定位。"""
    folders = model.folders(cfg)
    counts = Counter(naming.nfc(p.name) for p in folders)
    rows = []
    for p in folders:
        company = p.parent.parent.name
        if not (p.name + company).isprintable():
            continue
        if command in ("edit", "add", "progress", "config"):
            try:
                if not overview.load(p)[0].managed:
                    continue
            except (OSError, ProjectError):
                continue
        value = f"{company}/{p.name}" if counts[naming.nfc(p.name)] > 1 or p.name.startswith("-") else p.name
        rows.append((value, f"{p.name}  ·  {company}"))
    return rows


def complete(kind: str, command: str, root: str = "") -> int:
    cfg = config.load(root or None)
    if kind == "company":
        for p in model.companies(cfg):
            if p.name.isprintable():
                print(p.name)
    else:
        for value, label in candidates(cfg, command):
            print(value, label, sep="\t")
    return 0


def cmd_show(a, cfg: Config) -> int:
    if not a.project:
        raise ProjectError("缺少：项目，请在 project show 后按 Tab 选择，或用 project list 查找")
    if not a.json:
        print(show_folder(cfg, locate(cfg, a.project)))
        return 0
    p = get(cfg, a.project)
    issues = p.issues()
    dump({"文件夹": str(p.folder), "数据": json.loads(json.dumps(p.meta, ensure_ascii=False, default=str)),
          "资料": [vars(m) for m in p.materials()], "进度": p.schedule(), "待处理": [vars(i) for i in issues]})
    return 0


def show_folder(cfg: Config, path: Path, *, preview: bool = False) -> str:
    has_overview = (path / overview.NAME).is_file()
    p = model.load(path, cfg) if has_overview else None
    if p is not None and p.ov.managed:
        if not preview:
            index.used(path)
        return details(p, p.issues(), preview=preview)
    files = p.files if p else model.files_in(path, cfg)[0]
    reason = "旧版概览" if has_overview else "没有项目概览"
    lines = [f"{path.name}  未接管（{reason}）", path.parent.parent.name,
             "", f"文件清单  {len(files)} 个文件", *("  " + f for f in (files[:40] if preview else files))]
    if preview and len(files) > 40:
        lines.append(f"  还有 {len(files) - 40} 个文件")
    lines.extend(["", "尚未核对资料是否齐全。查看接管选项请用 project adopt -h"])
    if not preview:
        lines.extend(["", str(path)])
    return "\n".join(lines)


def details(p: Project, issues: list[model.Issue], *, preview: bool = False) -> str:
    """命令行和 fzf 共用一份详情。缺件只列一次，按需资料不计入必备缺口。"""
    color = "NO_COLOR" not in os.environ and (sys.stdout.isatty() or os.getenv("UI_COLOR") == "always")

    def ink(text: str, style: str) -> str:
        return f"\033[{style}m{text}\033[0m" if color else text

    def section(title: str, style: str = "1;36") -> None:
        out.extend(["", ink(title, style)])

    title = p.get("项目名称") or p.name
    status = p.status or p.get("管理模式") or model.UNSET
    if any(i.kind == "待确认" and i.text.startswith("状态是推测的") for i in issues):
        status += "（推测）"
    out = [ink(str(title), "1") + "  " + ink(status, "1;36")]
    out.append(" · ".join(str(v) for v in (p.get("城市"), p.get("所属公司") or p.company, p.get("项目类别")) if v))
    if last := p.get("最近跟进"):
        out.append(f"最近跟进  {last}")

    ms = p.materials() if p.get("管理模式") == "标准" else []
    missing = {i.text for i in issues if i.kind == "缺失"}
    if issues:
        required = sum(m.need == "必备" and f"{m.phase}：{m.name}" in missing for m in ms)
        section(f"待处理 {len(issues)}" + (f"  ·  缺 {required} 份必备资料" if required else ""), "1;33")
        for issue in issues:
            if issue.kind != "缺失":
                out.append(f"  {ink(issue.kind, '33')}  {issue.text}")
        for phase in config.PHASES:
            names = [m.name for m in ms if m.phase == phase and f"{phase}：{m.name}" in missing]
            if names:
                out.append(f"  {ink('缺失', '31')}  {phase} · {'、'.join(names)}")
    else:
        section("暂无待处理事项", "32")

    if ms:
        due = [m for m in ms if m.need == "必备" and m.state in ("已具备", "待补充")]
        ready = sum(m.state == "已具备" for m in due)
        total = sum(m.state != "不适用" for m in ms)
        have = sum(m.state == "已具备" for m in ms)
        section(f"资料  {have}/{total} 已具备" + (f"  ·  当前必备 {ready}/{len(due)}" if due else ""))
        groups = {}
        for m in ms:
            if m.lacking and f"{m.phase}：{m.name}" in missing:
                continue
            group = m.need if m.state == "待补充" and not m.lacking else m.state
            suffix = f"（{m.need}）" if m.state == "已具备" and m.need != "必备" else ""
            groups.setdefault(group, []).append(m.name + suffix)
        for label in ("已具备", "待补充", "按需", "可选", "未到阶段", "不适用"):
            if label in groups:
                out.append("  " + ink(pad(label, 10), "32" if label == "已具备" else "90") + "、".join(groups[label]))
        if not groups:
            out.append("  缺少的资料见上方待处理")
    if rows := p.schedule():
        section(f"进度  {sum(bool(r['完成']) for r in rows)}/{len(rows)} 已完成")
        for r in rows:
            when = f"完成 {r['完成']}" if r["完成"] else "未完成"
            out.append(f"  {'✓' if r['完成'] else '·'} {r['名称']}  计划 {r['计划'] or '-'}  {when}")
    shown = {"项目名称", "城市", "所属公司", "项目类别", "状态", "最近跟进"}
    fields = [[k, "、".join(map(str, v)) if isinstance(v, list) else str(v)] for k in model.FIELDS
              if k not in shown and (v := p.get(k)) not in (None, "", [])]
    if fields:
        section("基本信息")
        out.extend("  " + line for line in table(fields).splitlines())
    if not preview:
        cloud = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs"
        where = f"iCloud/{p.folder.relative_to(cloud)}" if p.folder.is_relative_to(cloud) else str(p.folder)
        out.extend(["", ink(where, "90")])
    return "\n".join(out)


def cmd_new(a, cfg: Config) -> int:
    values, live = pairs(a.set), tty() and not a.json
    if not a.name and live:
        a.name = f"{ask('城市')}_{ask('项目名称')}"
    if not a.name or "_" not in a.name:
        raise ProjectError("写项目名：project new 城市_项目名 --company <公司> --mode 简单|标准|跳过")
    if not a.company and live:
        a.company = choose("所属公司", [c.name for c in model.companies(cfg)])
    if not a.company:
        raise ProjectError("加 --company <公司>")
    if not a.mode and live:
        a.mode = choose("管理模式", ["简单", "标准", "跳过"])
    if not a.mode:
        raise ProjectError("每次新建都要选管理模式：--mode 简单|标准|跳过（以后可以随时切换）")
    if not a.category and live and a.mode == "标准":
        a.category = choose("项目类别", cfg.categories)
        if a.category and (subs := cfg.systems(a.category)) and not a.systems:
            a.systems = ask(f"子系统，逗号分隔（{'、'.join(subs)}；可留空）")
    if a.category:
        values["项目类别"] = a.category
    if a.systems:
        values["子系统"] = a.systems
    city, _, name = a.name.partition("_")
    return finish(a, actions.new(cfg, a.company, city, name, model.UNSET if a.mode == "跳过" else a.mode, values))


def cmd_adopt(a, cfg: Config) -> int:
    waiting = [p for p in model.folders(cfg) if not _managed(p)]
    if not a.projects and not a.all:
        found = [(p, *actions.guess(p, cfg)) for p in waiting]
        if a.json:
            dump([{"文件夹": str(p), "推测": g, "待确认": u} for p, g, u in found])
        elif not found:
            print("没有未接管的项目")
        else:
            print(table([["公司", "文件夹", "类别（推测）", "状态（推测）"],
                         *([p.parent.parent.name, p.name, str(g["项目类别"] or "-"), str(g["状态"])] for p, g, _ in found)]))
            print("\n接管：project adopt <文件夹…> --mode 简单|标准；全部接管加 --all")
        return 0
    if a.organize:
        return finish(a, [actions.organize(get(cfg, n)) for n in a.projects])
    chosen = waiting if a.all else [locate(cfg, n) for n in a.projects]
    if not a.mode and tty() and not a.json:
        a.mode = choose("管理模式", ["简单", "标准", "跳过"])
    if not a.mode:
        raise ProjectError("接管时选管理模式：--mode 简单|标准|跳过")
    values = pairs(a.set)
    if a.category:
        values["项目类别"] = a.category
    plans = [actions.adopt(p, cfg, model.UNSET if a.mode == "跳过" else a.mode, values) for p in chosen]
    return finish(a, plans)


def _managed(folder: Path) -> bool:
    try:
        return overview.load(folder)[0].managed
    except FileNotFoundError:
        return False
    except ProjectError:  # 读不出的概览归 check 报告，不当成可接管的
        return True


GUIDE = {"商务信息": ["合同金额", "签约日期"], "实际竣工日期": ["实际竣工"], "进度计划": ["进度模式"], "设备清单": ["设备管理"],
         "未成交原因": ["未成交原因"], "暂停原因": ["暂停原因"], "终止原因": ["终止原因"]}


def guide(p: Project, cfg: Config, status: str, values: dict[str, object]) -> None:
    """状态变更时逐项问要不要现在补；留空就进待办。"""
    for item in cfg["状态引导"].get(status) or []:
        for key in GUIDE.get(item, []):
            if key not in values and p.get(key) in (None, "", "无", "不管理"):
                got = choose(key, list(model.CHOICES[key])) if key in model.CHOICES else ask(f"{key}，回车跳过")
                if got:
                    values[key] = got


def cmd_edit(a, cfg: Config) -> int:
    p = get(cfg, a.project)
    values = pairs(a.set)
    for key, v in (("状态", a.status), ("管理模式", a.mode)):
        if v:
            values[key] = v
    live = tty() and not a.json and not a.yes
    if a.status and live and not p.simple and a.status != p.status:
        guide(p, cfg, a.status, values)
    if values.get("管理模式") == "标准" and not p.get("项目类别") and "项目类别" not in values and live:
        values["项目类别"] = choose("项目类别", cfg.categories)
    added = []
    for text in a.add_material or []:
        parts = text.split(":")
        if len(parts) != 3:
            raise ProjectError(f"--add-material 写成 名称:阶段:要求：{text}")
        added.append(dict(zip(("名称", "阶段", "要求"), parts)))
    if not (values or a.material or added or a.remove_material or a.done or a.confirm or a.apply or a.refresh):
        if not tty() or a.json:
            raise ProjectError("写要改什么，例如 --set 客户=某某 或 --status 待实施")
        if a.dry_run:
            print(f"会用编辑器打开 {p.folder / overview.NAME}")
            return stopped(a)
        subprocess.run([*shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"), str(p.folder / overview.NAME)], check=False)
        p = model.load(p.folder, cfg)
        for line in p.pending():
            print(f"待确认  {line}")
        if p.pending():
            print(f"确认：project edit {p.name} --apply --confirm all")
        a.refresh = True
    return finish(a, actions.edit(p, values, materials=pairs(a.material, "--material"), add=added, remove=a.remove_material or [],
                                  done=a.done or [], confirm=a.confirm or [], relocate=a.apply))


def cmd_check(a, cfg: Config) -> int:
    only = {locate(cfg, n) for n in a.projects}
    rows, fresh = index.scan(cfg)
    rows = [r for r in rows if (not only or r.folder in only) and (not a.company or r.company == a.company)]
    hits = [(r, [i for i in r.issues if not a.kind or i["kind"] in a.kind]) for r in rows]
    hits = [(r, i) for r, i in hits if i]
    loose = [r for r in rows if not r.managed]
    if a.json:
        dump({"检查": len(rows), "重新读取": fresh, "未接管": [str(r.folder) for r in loose],
              "项目": [{"文件夹": str(r.folder), "事项": i} for r, i in hits]})
    else:
        for r, issues in hits:
            print(f"{r.company}/{r.name}")
            for i in issues:
                print(f"  {pad(i['kind'], 12)}{i['text']}")
        print(f"{'' if not hits else chr(10)}检查了 {len(rows)} 个项目（{fresh} 个有变动），{len(hits)} 个有待处理事项"
              + (f"，{len(loose)} 个还没接管" if loose else ""))
    return 1 if hits else 0


def cmd_add(a, cfg: Config) -> int:
    p = get(cfg, a.project)
    given = [bool(a.files), bool(a.device), bool(a.note), bool(a.doc)]
    if sum(given) != 1:
        raise ProjectError("一次做一件事：给文件、--doc <模板>、--device <名称> 或 --note <文字>")
    if a.doc:
        return _make(a, cfg, p)
    if a.note:
        return finish(a, actions.add_note(p, a.note))
    if a.device:
        return finish(a, actions.add_device(p, {"名称": a.device, "类别": "材料" if a.material_item else "设备", "型号": a.model,
                                                "数量": a.qty, "单位": a.unit, "序列号": a.sn, "安装位置": a.location}))
    return finish(a, actions.archive(p, [Path(f).expanduser().absolute() for f in a.files], a.name or "", a.kind, a.category or "", not a.move))


def _make(a, cfg: Config, p: Project) -> int:
    """让 doc 在临时目录里填好模板，再走同一套归档；项目里只多一份草稿，撤销也在这边。"""
    form = docs.form(cfg, a.doc)
    values = {} if a.no_fields else docs.carry(p, form, a.side or "乙方")
    values |= docs.given(form, pairs(a.fill, "--fill"))
    values = {k: v for k, v in values.items() if v not in ("", None)}
    with tempfile.TemporaryDirectory(prefix="project-doc-") as tmp:
        ran: list[tuple[list[str], int, str]] = []

        def draft(project: Project, source: Path) -> Plan:
            plan = actions.archive(project, [source], f"{a.name or a.doc}_草稿", a.kind, a.category or "")
            plan.title = f"制作文档 {a.doc} 到 {p.name}"
            return plan

        def make() -> Plan:
            out, *result = docs.fill(cfg, form, values, Path(tmp))
            ran.append(tuple(result))
            return draft(model.load(p.folder, cfg), out)

        # 预览时不运行 doc，用占位文件排出归档步骤；确认后才真的生成
        holder = docs.target(form, Path(tmp) / "预览")
        holder.parent.mkdir()
        holder.write_bytes(b"project preview")
        plan = draft(p, holder)
        plan.notes += [f"填入 {k}：{len(v)} 行" if isinstance(v, list) else f"填入 {k}：{v}" for k, v in values.items()]
        if left := [k for k in form.fields if k not in values]:
            plan.notes.append(f"没填：{'、'.join(left)}")
        plan.notes.append(f"填好后归档成正式文件：project add {p.name} <草稿> --as {a.name or a.doc}")
        done = finish(a, plan, make)
        for command, code, text in ran:
            # 还有空没填时 doc 的退出码是 1，文件已经生成，不算失败
            journal.external(f"外部命令 doc fill {a.doc}", p.folder, command, code, text, done=True)
    return done


def cmd_progress(a, cfg: Config) -> int:
    p = get(cfg, a.project)
    rest = a.args

    def need(n: int, usage: str) -> None:
        if len(rest) < n:
            raise ProjectError(f"写法：project progress <项目> {usage}")

    if a.action == "show":
        rows = p.schedule()
        if a.json:
            dump({"模式": p.get("进度模式", "无"), "进度": rows})
        elif not rows:
            print(f"{p.name}：进度模式 {p.get('进度模式', '无')}，还没有内容")
        else:
            print(table([["名称", "计划", "完成", "偏差（天）"], *([str(r["名称"]), *("-" if r[k] is None else str(r[k]) for k in ("计划", "完成", "偏差"))] for r in rows)]))
        return 0
    if a.action == "mode":
        need(1, "mode 无|简单|完整")
        return finish(a, actions.edit(p, {"进度模式": rest[0]}))
    if a.action == "set":
        need(2, "set <编号或名称> 字段=值…")
        return finish(a, progress.put(p, rest[0], pairs(rest[1:], "字段")))
    if a.action == "remove":
        need(1, "remove <编号或名称>")
        return finish(a, progress.remove(p, rest[0]))
    if a.action == "link":
        need(1, "link <Obsidian 笔记路径或 obsidian:// 链接>（写 - 取消）")
        return finish(a, actions.edit(p, {"Obsidian": "" if rest[0] == "-" else rest[0]}))
    if a.action == "export":
        data = progress.export(p)
        plan, path = output(cfg, a.output, f"{p.name}-进度", f"{p.name}_进度.xlsx")
        plan.write(path, data)
        return finish(a, plan)
    need(1, "import <表.xlsx>")
    m = progress.merge(p, Path(rest[0]).expanduser(), a.sheet or "", pairs(a.map, "--map"), pairs(a.resolve, "--resolve"), a.prefer or "")
    if m.conflicts and tty() and not a.json and not a.yes and not a.dry_run:
        picks = pairs(a.resolve, "--resolve")
        for tag, (x, y) in m.conflicts.items():
            got = choose(f"{tag}：项目里是 {progress._text(x)}，表格里是 {progress._text(y)}", ["本地", "表格"])
            if got:
                picks[tag] = got
        m = progress.merge(p, Path(rest[0]).expanduser(), a.sheet or "", pairs(a.map, "--map"), picks, a.prefer or "")
    if m.conflicts:
        if a.json:
            dump({"冲突": {k: {"本地": x, "表格": y} for k, (x, y) in m.conflicts.items()}, "改动": m.changes, "已执行": False})
        else:
            print("项目和表格都改过，先选用哪边，没有写入：")
            for tag, (x, y) in m.conflicts.items():
                print(f"  {tag}：本地 {progress._text(x)}，表格 {progress._text(y)}")
            print("用 --resolve <项.字段>=本地|表格 逐项选，或 --prefer 本地|表格 全选")
        return 1
    if not m.changes:
        print("表格和项目一致，没有要回填的") if not a.json else dump({"预览": [], "已执行": False, "历史": []})
        return 0
    return finish(a, progress.apply_merge(p, m))


def _tool(a, cfg: Config, folder: Path) -> int:
    """运行外部命令；它改了项目里的文件就更新索引，并预览、刷新概览里的清单。"""
    args = a.args[1:] if a.args[:1] == ["--"] else a.args
    if a.dry_run:
        external.probe(cfg, a.tool, args)
        dump({"命令": [a.tool, *args], "已执行": False}) if a.json else print(f"会在 {folder} 运行 {shlex.join([a.tool, *args])}")
        return 0
    before = model.files_in(folder, cfg)[1]
    code, out, op = external.run(cfg, folder, a.tool, args)
    changed = folder.is_dir() and model.files_in(folder, cfg)[1] != before
    index.used(folder)
    index.scan(cfg)
    if not a.json:
        print(out, end="")
        if code == NOT_RUN:
            print(f"· {a.tool} 没有执行（缺确认），已记入历史 {op}；要直接执行，把 -y 写在 -- 后面它自己的参数里")
        else:
            print(f"{'✓' if code == 0 else '✗'} {a.tool} 退出码 {code}，已记入历史 {op}；它的改动由它自己撤销")
        if not cfg.main:
            print(f"  演练目录：{a.tool} 的撤销记录和产物在 {external.rehearsal()}")
    refreshed = ""
    if changed and _managed(folder) and (folder / overview.NAME).is_file():
        plan = actions.edit(model.load(folder, cfg))
        plan.title = f"刷新概览 {folder.name}"
        if plan.steps and a.json:
            refreshed = journal.apply(plan) if a.yes else ""
            index.scan(cfg)
        elif plan.steps and finish(a, plan) == NOT_RUN:
            print(f"没有执行的只是刷新概览，{a.tool} 的改动已经完成；要一起刷新，把 -y 也写在 --tool 前面")
    if a.json:
        dump({"退出码": code, "输出": out, "历史": op, "文件有变动": changed, "刷新概览": refreshed})
    return code


def cmd_open(a, cfg: Config) -> int:
    folder = locate(cfg, a.project)
    if a.tool:
        return _tool(a, cfg, folder)
    target = folder / overview.NAME if a.overview else naming.inside(folder / a.args[0], folder) if a.args else folder
    if not target.exists():
        raise ProjectError(f"没有 {target}")
    index.used(folder)
    if a.print or a.json or a.dry_run:
        dump({"路径": str(target)}) if a.json else print(target if a.print else f"会打开 {target}")
        return 0
    return subprocess.run(["open", str(target)], check=False).returncode


def cmd_config(a, cfg: Config) -> int:
    path = config.user_file()
    if a.upgrade:
        rows, _ = index.scan(cfg)
        chosen = [get(cfg, n) for n in a.projects] or [model.load(r.folder, cfg) for r in rows if r.managed and r.fields.get("管理模式") == "标准"]
        chosen = [p for p in chosen if p.get("管理模式") == "标准"]
        changes = {p.name: model.upgrade(p) for p in chosen}
        if not (a.projects or a.all):  # 只看差异
            if a.json:
                dump({n: [{"类型": c.kind, "资料": c.name, "说明": c.text} for c in cs] for n, cs in changes.items()})
                return 0
            for n, cs in changes.items():
                print(f"{n}：{'已是最新' if not cs else ''}")
                for c in cs:
                    print(f"  {c.kind} {c.name}：{c.text}")
            print("升级：project config --upgrade <项目…> [--item 资料名]，全部加 --all")
            return 0
        plans = []
        for p in chosen:
            live = {c.name for c in changes[p.name] if c.kind != "保留"}
            if a.item and a.all:  # 批量时只对有这几项的项目动手
                if picked := [i for i in a.item if i in live]:
                    plans.append(actions.upgrade(p, picked))
            elif live or a.item or p.get("模板版本") != cfg.version(str(p.get("项目类别"))):
                plans.append(actions.upgrade(p, a.item or []))
        if not plans and not a.json:
            print("都已是最新")
        return finish(a, plans) if plans or a.json else 0
    if a.init or a.set:
        seen = journal.file_hash(path)
        if a.init and seen:
            raise ProjectError(f"已经有 {path}，没有覆盖")
        text = config.DEFAULT.read_text(encoding="utf-8") if a.init else path.read_text(encoding="utf-8") if seen else ""
        yaml = YAML()
        yaml.width, yaml.preserve_quotes = 4096, True
        data = yaml.load(text) or {}
        for k, v in pairs(a.set).items():
            if k not in cfg.data or isinstance(cfg[k], dict):
                raise ProjectError(f"--set 能改：{'、'.join(k for k, x in cfg.data.items() if not isinstance(x, dict))}；模板和映射请直接编辑 {path}")
            data[k] = YAML(typ="safe").load(v) if not isinstance(cfg[k], str) else str(Path(v).expanduser().absolute()) if k in ("根目录", "导出目录") else v
            if isinstance(cfg[k], list) and not isinstance(data[k], list):
                data[k] = [x for x in re.split(r"[,，、]", v) if x]
        buf = io.StringIO()
        yaml.dump(data, buf)
        config.parse(buf.getvalue())
        plan = Plan("修改配置", path)
        plan.shared = True
        for d in reversed([d for d in path.parents if not d.exists()]):
            plan.mkdir(d)
        plan.write(path, buf.getvalue(), seen=seen)
        return finish(a, plan)
    if a.json:
        dump({"用户配置": str(path), "存在": path.is_file(), "根目录": cfg.root, "状态目录": str(config.state_dir()), "配置": cfg.data})
        return 0
    print(f"用户配置  {path}{'' if path.is_file() else '（还没有，用的是默认值；--init 生成）'}")
    print(f"根目录    {cfg.root or '没有设置'}")
    print(f"状态目录  {config.state_dir()}")
    for name in cfg.categories:
        print(f"模板      {name} v{cfg.version(name)}，通用 {len(cfg.template(name))} 项" + (f"，子系统：{'、'.join(s)}" if (s := cfg.systems(name)) else ""))
    return 0


def cmd_history(a, cfg: Config) -> int:
    ops = [o for o in journal.operations(a.project or "") if journal.here(o)][: a.limit]
    if a.json:
        dump(ops)
        return 0
    for o in ops:
        print(f"{o['id']}  {pad(o['status'], 8)}{o['title']}")
        if a.project or a.steps:
            for s in o["steps"]:
                print(f"    {journal.Step(**{k: s[k] for k in ('kind', 'path', 'source', 'note', 'before')}).line()}")
    if not ops:
        print("还没有操作记录")
    return 0


def cmd_undo(a, cfg: Config) -> int:
    op = journal.find(a.id or "")
    why = journal.conflicts(op)
    if a.json:
        go = a.yes and not a.dry_run and not why
        if go:
            journal.undo(op)
        dump({"编号": op["id"], "操作": op["title"], "冲突": why, "已撤销": go})
        return 2 if why else 0 if go or a.dry_run else NOT_RUN
    print(f"撤销 {op['id']}  {op['title']}")
    for s in reversed(op["steps"]):
        if s["kind"] != "external":
            print(f"  退回 {journal.Step(**{k: s[k] for k in ('kind', 'path', 'source', 'note', 'before')}).line()}")
    if why:
        raise ProjectError("不能撤销：\n  " + "\n  ".join(why))
    if not confirmed(a, "撤销？"):
        return stopped(a)
    journal.undo(op)
    print("✓ 已撤销")
    return 0


# ── 解析器 ──────────────────────────────────────────

# 固定取值的说明：-h 和 Tab 补全都用它
MODE = {"简单": "仅记录项目资料", "标准": "按模板核对阶段资料"}
MODE_OR_SKIP = MODE | {"跳过": "暂不选择，以后再定"}
VIEW = {"全部": "全部项目，含简单、已暂停和未接管的", "最近使用": "按最近查看和修改的时间排列，不含已暂停", "待处理": "有缺失、逾期、待确认等事项的，不含已暂停",
        "进行中": "跟进中、待实施、实施中和待验收的标准项目", "已归档": "已竣工、未成交和已终止的标准项目"}
STATUS = {"跟进中": "前期跟进，还没成交", "待实施": "已成交，正式立项", "实施中": "正在采购、安装或调试", "待验收": "安装完成，等待验收",
          "已竣工": "验收通过", "未成交": "没有成交，不再跟进", "已暂停": "暂时停工，保留所处阶段", "已终止": "中途终止，不再实施"}
ISSUE = {"读取错误": "概览读不出或取值不对", "缺失": "当前阶段缺少的资料", "逾期": "已过计划日期", "临近": "即将到期", "偏差": "实际与计划日期相差过大",
         "待登记": "状态变更后还没处理的事项", "待确认": "推测的字段和概览里手工改的内容", "失效链接": "概览里指向的文件不在", "长期未跟进": "很久没有更新"}
NAMING = {"内部": "使用短名，如 合同.docx", "对外": "文件名前加项目名", "客户原件": "保留原文件名"}
PROGRESS = {"show": "查看进度", "mode": "切换进度模式（无、简单、完整）", "set": "添加或更新一项（名称 字段=值…）", "remove": "删除一项",
            "export": "导出 Excel", "import": "回填 Excel（先比较差异）", "link": "关联 Obsidian 笔记（- 为取消）"}
SIDES = {"甲方": "我方采购，客户填在乙方", "乙方": "我方销售或施工，客户填在甲方"}
SIDE = {"本地": "采用项目里的值", "表格": "采用表格里的值"}
SETTING = {"已具备": "已有这份资料，不再提醒", "待补充": "需要补充，提醒缺失", "不适用": "本项目不需要", "未到阶段": "暂不核对", "自动": "按文件和阶段判断"}
PROGRESS_MODE = {"无": "不管理进度", "简单": "只记关键节点", "完整": "任务含负责人、计划、实际和依赖"}
PHASE = {"前期": "报价、方案，还没成交", "实施准备": "合同、清单和计划", "实施": "采购、安装和调试", "验收": "自检、培训和验收", "竣工": "竣工验收和移交"}
NEED = {"必备": "缺少时提醒", "按需": "需要时准备，不提醒", "可选": "有则归档，不提醒"}
DEVICE = {"不管理": "不记录设备", "简单": "记录名称和数量", "详细": "逐台记录序列号和位置"}
CATEGORY = {"智慧消防": "火灾报警、物联网消防等", "弱电智能化": "网络、安防、广播等，可多选子系统"}
SYSTEM = {"网络工程": "交换、无线和 IP 规划", "综合布线": "线缆、配线和链路测试", "机房建设": "机柜、供电和环境", "视频监控": "摄像机、存储和平台",
          "门禁管理": "门禁点位和权限", "入侵报警": "探测器和防区", "楼宇对讲": "门口机和室内机", "停车场管理": "车道、识别和收费",
          "公共广播": "背景音乐和应急广播", "视频会议": "会议终端和扩声", "信息发布": "发布屏和内容管理"}
FOLDER = {"图纸": "放入图纸目录", "照片": "放入现场照片目录"}
FIELD = {"项目名称": "正式名称，修改时重命名文件夹", "城市": "所在城市，修改时重命名文件夹", "所属公司": "所属公司，修改时移动文件夹", "项目类别": "使用的资料模板",
         "子系统": "弱电子系统，逗号分隔", "管理模式": "资料管理方式", "状态": "项目所处状态", "客户": "客户单位名称", "联系人": "客户联系人",
         "电话": "联系电话", "地址": "项目地址", "项目经理": "负责人姓名", "项目编号": "内部编号", "创建日期": "建档日期", "计划开始": "计划开工日期",
         "计划结束": "计划完工日期", "实际竣工": "实际竣工日期", "报价金额": "报价，单位元", "合同金额": "合同价，单位元", "签约日期": "合同签订日期",
         "最近跟进": "上次跟进日期", "设备管理": "设备管理方式", "进度模式": "进度管理方式", "Obsidian": "关联的笔记"}
ITEM = {"名称": "任务或节点名称", "负责人": "任务负责人", "计划开始": "任务计划开始日期", "计划结束": "任务计划完成日期", "实际开始": "任务实际开始日期",
        "实际结束": "任务实际完成日期", "依赖": "前置任务的编号或名称", "计划": "节点计划日期", "实际": "节点实际日期", "备注": "补充说明"}
SETTING_KEY = {"根目录": "公司文件夹所在的目录", "客户项目目录": "公司下存放项目的文件夹名", "历史目录": "存放旧版文件的文件夹名", "临近天数": "提前几天提醒到期",
               "偏差天数": "偏差超过几天时提醒", "未跟进天数": "多少天没有跟进时提醒", "旧概览文件": "接管时识别的旧说明文件", "关联目录": "重命名时一起更新链接的目录",
               "导出目录": "默认保存 Excel 的目录", "不列出": "文件名带这些词时不列出", "旧阶段目录": "整理时拆除的旧子目录"}
VALUES = {"项目类别": CATEGORY, "子系统": SYSTEM, "管理模式": MODE, "状态": STATUS, "设备管理": DEVICE, "进度模式": PROGRESS_MODE}
FIELDS = {"字段": FIELD, **{f"{k}（{k}=）": v for k, v in VALUES.items()}}
CONFIRM = {"all": "确认全部", "状态": "确认在概览里手工改的状态"}
TOOL = {"doc": "合同、报价单等文档", "device": "设备入库、台账和验收", "tidy": "整理和查找文件"}


# argparse 的英文报错 → 中文
ARG_ERRORS = [(r"^argument ([^:]+): ", r"\1："), (r"invalid choice: (.+?) \(choose from (.*)\)", r"没有 \1；可选：\2"),
              (r"expected one argument", "后面要写一个值"), (r"expected at least one argument", "后面至少写一个值"),
              (r"invalid int value: (.+)", r"\1 不是整数"), (r"unrecognized arguments: ", "不认识的参数："),
              (r"the following arguments are required: ", "缺少："), (r"ambiguous option: (\S+) could match (.*)", r"\1 不明确，可能是 \2")]


COMMANDS.update(usage.COMMANDS)
GROUPS.append(("使用说明", list(usage.COMMANDS)))


class Parser(argparse.ArgumentParser):
    """-h 的末尾逐个说明固定取值。"""

    def __init__(self, *args, **kw):
        super().__init__(*args, **{**kw, "add_help": False, "formatter_class": argparse.RawDescriptionHelpFormatter})
        self._optionals.title, self._positionals.title = "选项", "参数"

    def words(self, *names: str, words: dict[str, str], **kw) -> None:
        self.add_argument(*names, choices=list(words), **kw).words = words

    def error(self, message: str):
        for pattern, text in ARG_ERRORS:
            message = re.sub(pattern, text, message)
        raise ProjectError(f"{message}\n用法见 {self.prog} -h")

    def format_help(self) -> str:
        text = super().format_help().replace("usage: ", "用法：", 1)
        text = re.sub(r"^(参数|选项|命令):$", r"\1", text, flags=re.M)
        for x in self._actions:
            flag = x.option_strings[0] if x.option_strings else f"<{x.metavar or x.dest}>"
            groups = {"": x.words} if hasattr(x, "words") else getattr(x, "notes", {})
            for what, words in groups.items():
                rows = "\n".join(f"  {pad(k, 14)}{v}" for k, v in words.items())
                text += f"\n{flag}{f' 的{what}' if what else ''} 可选\n{rows}\n"
        return text


def parser() -> Parser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-h", "--help", action="help", help="显示用法")
    common.add_argument("--root", metavar="目录", default=argparse.SUPPRESS, help="指定公司文件夹所在的根目录（默认取配置）")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON")
    write = argparse.ArgumentParser(add_help=False)
    write.add_argument("-y", "--yes", action="store_true", help="跳过确认，直接执行")
    write.add_argument("-n", "--dry-run", action="store_true", help="仅预览改动，不执行")
    groups = "\n\n".join(f"{g}\n" + "\n".join(f"  project {pad(n, 14)}{COMMANDS[n]}" for n in names) for g, names in GROUPS)
    top = Parser(prog="project", parents=[common], usage="project [<命令>] [-h] [--root 目录] [--json]",
                 description=f"project：管理客户项目的资料、进度和状态\n\n  project           显示现状、下一步和常用任务\n\n{groups}",
                 epilog=describe.shown("") + "\n\n会改文件的命令先列出预览，确认后执行；-n 仅预览，-y 跳过确认（检查照做）。\n"
                        "退出码：0 完成或仅预览，1 有待处理事项或冲突，2 出错，3 没有执行（没有确认，或非交互时缺 -y），130 中断。\n"
                        "open --tool 返回外部命令自己的退出码，它的 -n、-y 写在 -- 后面。\n\n"
                        "project <命令> -h 查看每个命令的用法。\n"
                        "--describe、--describe-commands 供 can 读取，--print-completion zsh 输出 zsh 补全（zsh 可省略）。")
    sub = top.add_subparsers(dest="command", metavar="<命令>", help=argparse.SUPPRESS, parser_class=Parser)

    def cmd(name: str, *parents) -> Parser:
        c = sub.add_parser(name, help=COMMANDS[name], description=f"project {name}：{COMMANDS[name]}", parents=[common, *parents],
                           epilog=describe.shown(name))
        c.set_defaults(run=globals()[f"cmd_{name}"])
        return c

    def project(c: Parser, text: str = "项目名或关键词") -> None:
        c.add_argument("project", metavar="项目", help=text)

    c = cmd("list", write)
    c.add_argument("query", metavar="关键词", nargs="?", help="搜索名称、公司、客户等（空格分隔多个词）")
    c.words("--view", words=VIEW, metavar="视图", default="全部", help="指定视图（默认全部）")
    c.add_argument("--company", metavar="公司", help="仅列出该公司的项目")
    c.add_argument("--city", metavar="城市", help="仅列出该城市的项目")
    c.words("--status", words=STATUS | {"简单": "仅记录资料的项目", "未接管": "还没有纳入管理的文件夹"}, metavar="状态", help="仅列出该状态的项目")
    c.add_argument("--category", metavar="类别", help="仅列出该类别的项目（如 智慧消防）").notes = {"类别": CATEGORY}
    c.add_argument("--export", nargs="?", const="", metavar="文件", help="导出汇总 Excel（默认存到导出目录，不覆盖已有文件）")
    c.add_argument("--ledger", metavar="台账", help="比较公司台账的项目表并写成新版（不改原文件）")
    c.add_argument("--overwrite", action="store_true", help="用项目里的值替换台账中已有的不同内容（默认保留台账的）")
    cmd("show").add_argument("project", nargs="?", metavar="项目", help="项目名或关键词（按 Tab 选择）")
    c = cmd("new", write)
    c.add_argument("name", nargs="?", metavar="城市_项目名", help="项目文件夹名（如 广州_滨江大楼）")
    c.add_argument("--company", metavar="公司", help="指定所属公司（根目录下已有的文件夹名）")
    c.words("--mode", words=MODE_OR_SKIP, metavar="模式", help="指定管理模式（每次新建都要选）")
    c.add_argument("--category", metavar="类别", help="指定项目类别（标准模式必填）").notes = {"类别": CATEGORY}
    c.add_argument("--systems", metavar="子系统", help="指定弱电子系统（逗号分隔，如 视频监控,门禁管理）").notes = {"子系统": SYSTEM}
    c.add_argument("--set", action="append", metavar="字段=值", help="填写其他字段（可重复）").notes = FIELDS
    c = cmd("adopt", write)
    c.add_argument("projects", metavar="项目", nargs="*", help="要接管的文件夹（省略时仅列出未接管的）")
    c.add_argument("--all", action="store_true", help="接管全部未接管的文件夹")
    c.words("--mode", words=MODE_OR_SKIP, metavar="模式", help="指定管理模式")
    c.add_argument("--category", metavar="类别", help="指定项目类别（默认推测）").notes = {"类别": CATEGORY}
    c.add_argument("--set", action="append", metavar="字段=值", help="填写其他字段（可重复）").notes = FIELDS
    c.add_argument("--organize", action="store_true", help="将旧阶段子目录里的文件移回项目目录（需已接管，同名的留在原处）")
    c = cmd("edit", write)
    project(c, "项目名或关键词（不加选项时用编辑器打开概览）")
    c.add_argument("--set", action="append", metavar="字段=值", help="修改字段（可重复，值留空为清除）").notes = FIELDS
    c.words("--status", words=STATUS, metavar="状态", help="修改状态并引导后续事项（不移动文件夹）")
    c.words("--mode", words=MODE, metavar="模式", help="切换管理模式（保留已有数据）")
    c.add_argument("--material", action="append", metavar="资料=设置", help="手工设置资料状态（可重复，如 合同=已具备）").notes = {"设置": SETTING}
    c.add_argument("--add-material", action="append", metavar="名称:阶段:要求", help="添加资料要求（如 消防备案:验收:必备）").notes = {"阶段": PHASE, "要求": NEED}
    c.add_argument("--remove-material", action="append", metavar="资料", help="移除资料要求（不删除文件）")
    c.add_argument("--done", action="append", metavar="待办", help="勾掉待办事项（可重复）")
    c.add_argument("--confirm", action="append", metavar="字段", help="确认推测的字段或手工改的状态（可重复，如 项目类别）").notes = {"": CONFIRM}
    c.add_argument("--apply", action="store_true", help="按概览里的公司、城市和名称重命名文件夹、文件和链接")
    c.add_argument("--refresh", action="store_true", help="重写概览里的资料、设备和进度表（不改其他文字）")
    c = cmd("check")
    c.add_argument("projects", metavar="项目", nargs="*", help="要检查的项目（默认全部）")
    c.add_argument("--company", metavar="公司", help="仅检查该公司的项目")
    c.words("--kind", words=ISSUE, metavar="事项", action="append", help="仅列出该类事项（可重复）")
    c = cmd("add", write)
    project(c)
    c.add_argument("files", metavar="文件", nargs="*", help="要归档的文件或文件夹")
    c.add_argument("--as", dest="name", metavar="资料名", help="指定归档后的名称（如 合同）")
    c.words("--kind", words=NAMING, metavar="命名", default="内部", help="指定命名方式（默认内部）")
    c.add_argument("--category", metavar="分类", help="放入分类目录（配置里可增加）").notes = {"分类": FOLDER}
    c.add_argument("--move", action="store_true", help="移动文件（默认复制；已在项目里的总是移动）")
    c.add_argument("--doc", metavar="模板", help="按 doc 的模板制作文档草稿并归档（如 购销合同）")
    c.add_argument("--fill", action="append", metavar="空=值", help="填写模板里的空（可重复，值留空为不填）")
    c.add_argument("--no-fields", action="store_true", help="不带入项目资料（默认带入客户、名称、日期、金额和设备）")
    c.words("--side", words=SIDES, metavar="一方", help="指定我方在合同里是哪一方（默认乙方）")
    c.add_argument("--device", metavar="名称", help="登记设备或材料")
    c.add_argument("--material-item", action="store_true", help="标记为材料（默认设备）")
    c.add_argument("--model", metavar="型号", help="设备型号")
    c.add_argument("--qty", default="1", metavar="数量", help="设备数量（默认 1）")
    c.add_argument("--unit", metavar="单位", help="计量单位")
    c.add_argument("--sn", metavar="序列号", help="设备序列号（详细管理时必填）")
    c.add_argument("--location", metavar="位置", help="安装位置")
    c.add_argument("--note", metavar="文字", help="添加一条备注")
    c = cmd("progress", write)
    project(c)
    c.words("action", words=PROGRESS, metavar="动作", nargs="?", default="show", help="要做的动作（默认 show）")
    c.add_argument("args", metavar="内容", nargs="*", help="动作的内容（如 set 安装 负责人=张工 计划结束=2026-12-31）").notes = {"模式（mode 后）": PROGRESS_MODE, "字段（set 后）": ITEM}
    c.add_argument("-o", "--output", metavar="文件", help="指定导出位置（不覆盖已有文件）")
    c.add_argument("--sheet", metavar="工作表", help="指定回填的工作表（默认 进度 或第一张）")
    c.add_argument("--map", action="append", metavar="列名=字段", help="对应历史表格的列（可重复，如 责任人=负责人）").notes = {"字段": {"编号": "任务编号", **ITEM}}
    c.add_argument("--resolve", action="append", metavar="项.字段=本地|表格", help="逐项解决冲突（可重复，如 T1.负责人=表格）").notes = {"一边": SIDE}
    c.words("--prefer", words=SIDE, metavar="一边", help="全部冲突采用同一边")
    c = cmd("open", write)
    project(c)
    c.add_argument("--overview", action="store_true", help="打开 项目概览.md")
    c.add_argument("--print", action="store_true", help="仅显示路径，不打开")
    c.words("--tool", words=TOOL, metavar="命令", help="在项目目录里运行外部命令（如 --tool doc -- list）")
    c.add_argument("args", metavar="文件", nargs="*", help="项目里的文件（有 --tool 时为它的参数，前面加 --）")
    c = cmd("config", write)
    c.add_argument("projects", metavar="项目", nargs="*", help="要升级模板的项目（配合 --upgrade）")
    c.add_argument("--init", action="store_true", help="生成用户配置（不覆盖已有配置）")
    c.add_argument("--set", action="append", metavar="键=值", help="修改配置项（可重复，如 根目录=~/Work）").notes = {"键": SETTING_KEY}
    c.add_argument("--upgrade", action="store_true", help="比较项目与现行模板的差异（指定项目或 --all 时升级，保留个性化内容）")
    c.add_argument("--item", action="append", metavar="资料", help="仅升级指定资料（可重复）")
    c.add_argument("--all", action="store_true", help="升级全部标准项目")
    c = cmd("history")
    c.add_argument("project", metavar="项目", nargs="?", help="仅列出与该项目有关的操作")
    c.add_argument("--limit", type=int, default=20, metavar="条数", help="指定最多显示的条数（默认 20）")
    c.add_argument("--steps", action="store_true", help="列出每一步改动")
    c = cmd("undo", write)
    c.add_argument("id", metavar="编号", nargs="?", help="历史编号（默认最近一次）")
    usage.register(sub, [common])
    return top


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ["_complete"] and len(argv) in (3, 4):
            return complete(*argv[1:])
        if argv[:1] == ["_tui"]:
            from . import tui

            return tui.helper(argv[1:])
        if argv in (["--describe"], ["--describe-commands"], ["--print-completion"], ["--print-completion", "zsh"]):
            describe.emit(argv[0], parser())
            return 0
        tool: list[str] = []
        if argv[:1] == ["open"] and "--" in argv:  # -- 后面原样交给外部命令
            at = argv.index("--")
            argv, tool = argv[:at], argv[at + 1:]
        a = parser().parse_args(argv)
        if tool:
            a.args = [*a.args, *tool]
        for key, value in (("root", None), ("json", False), ("yes", False), ("dry_run", False)):
            if not hasattr(a, key):
                setattr(a, key, value)
        if a.command in usage.COMMANDS:
            return usage.render(a, describe.commands(parser()))
        a.cfg = config.load(a.root)
        index.preview = a.dry_run
        if a.command is None:
            now = home.status(a.cfg)
            if not a.json and tty():
                print(usage.overview(), end="\n\n")
            dump(now) if a.json else print(home.text(now))
            return 0
        journal.scope(a.cfg.root)
        return a.run(a, a.cfg)
    except (ProjectError, YAMLError, OSError) as e:
        if "--json" in argv:
            dump({"错误": str(e)})
        else:
            print(f"✗ {e}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\n已取消", file=sys.stderr)
        return 130
    except BrokenPipeError:
        sys.stderr.close()
        return 141
