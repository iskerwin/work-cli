"""命令行。会写文件的命令先列预览，再由 agree 统一确认：-y 直接执行，-n 只看，--json 给脚本和 AI；退出码 1 是有要处理的内容，2 是没做成，3 是没有确认、没有执行。"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from . import DocError, agent, archive, books, bundle, checks, clauses, config, contracts, convert, db, finalize, journal, keychain, library, merge, money, quote, quotes
from .config import Config
from . import forms, guide, intake, local
from .journal import Plan

NOT_RUN = 3
YES = ("y", "yes", "是")  # 其他回答和回车都算不同意
COMMANDS = {
    "help": "按任务或关键词查命令和步骤",
    "list": "列出模板或档案", "show": "查看模板规则或档案详情", "new": "在当前目录新建空白文档",
    "format": "用标准样板整理报价、清单、验收单或方案", "extract": "提取合同信息、清单或条款（保留来源）",
    "compare": "按名称、品牌、型号和单位核对两份清单", "export": "检查并另存 PDF（不发送）",
    "info": "查本机生成记录和后续修改", "doctor": "检查模板、设置与可选工具",
    "capabilities": "查看本机功能和命令参数", "style": "查看可用的 Word 样式", "edit": "修改档案的标题、状态、到期等",
    "ask": "让模型处理手头的文件（如检查合同、整理表格）", "template": "管理通用和私有模板", "quote": "制作、议价和合并报价", "contract": "起草、比较和登记合同", "bundle": "按项目类型和阶段准备资料",
    "check": "分级检查 Word、Excel 和 PDF", "convert": "转换格式，处理 PDF 和图片", "finalize": "生成定稿文件（有严重问题不生成，不发送）", "adopt": "登记历史文件，找回移动过的文件",
    "config": "查看设置，管理基础资料、凭据和备份", "history": "查看操作历史", "undo": "撤销操作（后面又改过的不撤）",
    "use": "将空白模板复制到项目", "fill": "按数据填好一份模板", "restyle": "统一 Word 文档的样式", "form": "将 Excel 清单转为 Word 验收单",
}
GROUPS = {  # 顶层 -h 和 Tab 按做事的顺序分组
    "常用": ("list", "show", "new", "format", "extract", "compare", "check", "export"),
    "业务": ("quote", "contract", "bundle", "finalize"), "文件": ("use", "fill", "form", "restyle", "convert", "info"),
    "管理": ("template", "style", "config", "edit", "adopt", "history", "undo"),
    "帮助": ("help", "doctor", "capabilities"), "模型": ("ask",),
}
ACTION_GROUPS = {  # Tab 里二级动作的分组
    "quote": {"报价编制": ("new", "edit", "sync"), "查询比价": ("show", "compare", "price"), "物料清单": ("expand",)},
    "contract": {"合同起草": ("new", "edit"), "审阅比对": ("show", "compare", "review"), "签署履约": ("sign", "state", "link", "remind")},
    "template": {"模板查询": ("list", "show", "compare", "preview"), "版本维护": ("edit", "save", "check", "history", "reset", "add", "rollback")},
    "config": {"系统设置": ("show", "set"), "资料与凭据": ("base", "secret"), "备份恢复": ("backup", "restore")},
}
TEMPLATE = {"edit": "生成可编辑副本（--open 打开）", "save": "校验副本并保存为新版本", "history": "查看版本历史",
            "check": "检查模板结构", "reset": "停用自定义版本（保留历史）", "list": "列出通用和私有模板", "show": "查看模板的版本和变量", "add": "从代表文件存一份私有模板", "compare": "比较两个版本", "preview": "另存一份用来预览", "rollback": "改用旧版本"}
CONFIG = {"show": "查看全部设置和位置", "set": "修改设置", "base": "管理共享基础资料", "secret": "管理钥匙串里的凭据", "backup": "备份档案库", "restore": "从备份恢复档案库"}
BASE_ACTION = {"show": "查看资料和问题", "init": "新建四本空表和品牌素材目录", "add": "新增公司、客户、供应商或联系人", "number": "给没有编号的行补编号"}
SECRET_ACTION = {"set": "存入或更换（系统会询问内容）", "check": "查看是否存在（不显示内容）", "remove": "删除"}
ACCEPT = {"设备": "设备安装验收单", "软件": "软件验收单", "equipment": "同 设备", "software": "同 软件"}
ITEM = {"名称": "产品或费用名称（必填）", "数量": "数量", "单位": "计量单位", "进价": "含税进价，最多 4 位小数", "进项税率": "进项税率", "系数": "单独的报价系数", "单价": "含税报价，写了就锁价", "税率": "销项税率",
        "品牌": "品牌", "规格型号": "规格或型号", "供应商": "供应商名称", "分项": "所属分项", "备注": "对外备注", "内部备注": "内部备注", "范围": "仅内部 或 仅对外"}


# ── 输出 ──────────────────────────────────────────

def width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def pad(text: str, n: int) -> str:
    return text + " " * max(0, n - width(text))


def cut(text: str, n: int) -> str:
    while width(text) > n:
        text = text[:-2] + "…" if len(text) > 2 else text[:1]
    return text


def table(rows: list[list[str]]) -> str:
    size = [max(width(r[c]) for r in rows) for c in range(len(rows[0]))]
    return "\n".join("  ".join(pad(v, n) for v, n in zip(r, size)).rstrip() for r in rows)


def plain(v: object) -> str:
    return money.plain(v) if isinstance(v, Decimal) else str(v)


def dump(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=plain))


def tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask(question: str, default: str = "") -> str:
    return input(f"{question}{f'（{default}）' if default else ''}：").strip() or default


def choose(question: str, options: list[str], default: str = "") -> str:
    while True:
        for n, o in enumerate(options, 1):
            print(f"{n:>3}) {o}")
        got = ask(f"{question}，写编号" + ("，回车取消" if not default else ""), default)
        if not got or got in options:
            return got
        if got.isdigit() and 1 <= int(got) <= len(options):
            return options[int(got) - 1]


def idle(a: argparse.Namespace) -> bool:
    """这次肯定不会执行：只预览，或者没人能确认。"""
    return a.dry_run or not a.yes and (a.json or not tty())


def agree(a: argparse.Namespace, question: str = "执行以上改动") -> bool:
    """写入前唯一的确认。没同意时不动任何东西，退出码由 declined 给出。"""
    if a.dry_run or a.yes:
        return not a.dry_run
    if idle(a):
        if not a.json:
            print("没有执行；确认无误后加 -y", file=sys.stderr)
        return False
    if ask(f"{question}？[y/N]").lower() in YES:
        return True
    print("已取消，没有执行")
    return False


def declined(a: argparse.Namespace) -> int:
    return 0 if a.dry_run else NOT_RUN


def save_new(a: argparse.Namespace, title: str, out: Path, write: Callable[[Path], object], notes: list[str] | None = None, code: int = 0, replace: bool = False) -> int:
    """另存一个文件：预览 → 确认 → write(out)。默认不覆盖；不记入操作历史，不要了直接删。"""
    old = out.exists() or out.is_symlink()
    if old and (not replace or not out.is_file()):
        raise DocError(f"已经有 {out}，没有覆盖")
    steps = [f"{'替换已有文件' if old else '新建'} {out}", *(f"提示：{n}" for n in notes or [])]
    if not a.json:
        print("\n  ".join([title, *steps]))
    go = agree(a)
    if go:
        out.parent.mkdir(parents=True, exist_ok=True)
        write(out)
    if a.json:
        dump({"预览": [{"操作": title, "步骤": steps}], "已执行": go, "历史": [], "文件": str(out)})
    elif go:
        print(f"✓ 完成：{out}")
    return code if go else declined(a)


def put(raw: bytes, replace: bool = False) -> Callable[[Path], None]:
    def write(out: Path) -> None:
        if replace:
            return journal.atomic(out, raw)
        with out.open("xb") as f:  # 预览之后才出现的同名文件也不覆盖
            f.write(raw)
    return write


def finish(a: argparse.Namespace, plans: Plan | list[Plan], code: int = 0, extra: dict | None = None) -> int:
    """预览 → 确认 → 执行。"""
    plans = plans if isinstance(plans, list) else [plans]
    work = [p for p in plans if p.steps]
    result = {"预览": [{"操作": p.title, "步骤": p.lines()} for p in plans], "已执行": False, "历史": [], **(extra or {})}
    if not a.json:
        for p in plans:
            print(p.title)
            for line in p.lines() or ["没有需要改动的内容"]:
                print(f"  {line}")
    if not work:
        if a.json:
            dump(result)
        return 0 if a.dry_run else code
    go = agree(a)
    if go:
        for p in work:
            try:
                result["历史"].append(journal.apply(p))
            except DocError as e:
                done = "、".join(result["历史"])
                raise DocError(f"{p.title}：{e}" + (f"\n前面 {len(result['历史'])} 个已完成，历史编号：{done}" if done else "")) from e
        result["已执行"] = True
    if a.json:
        dump(result)
    elif go:
        print(f"✓ 完成；撤销：doc undo {result['历史'][-1]}")
    return code if go else declined(a)


def pairs(values: list[str] | None, what: str = "--set") -> dict[str, str]:
    out = {}
    for v in values or []:
        k, sep, x = v.partition("=")
        if not sep or not k.strip():
            raise DocError(f"{what} 写成 名称=值：{v}")
        if k.strip() in out:
            raise DocError(f"{what} 的「{k.strip()}」写了两次")
        out[k.strip()] = x.strip()
    return out


def item(text: str) -> dict[str, str]:
    """名称=摄像机,数量=2,进价=100：逗号后面是「字段=」才算新字段，值里可以有逗号。"""
    rx = rf"(?:^|[,，])\s*({'|'.join(sorted(ITEM, key=len, reverse=True))})="
    at = list(re.finditer(rx, text))
    if not at or at[0].start() != 0:
        raise DocError(f"明细写成 名称=摄像机,数量=2,进价=100；可用字段：{'、'.join(ITEM)}")
    out = {m[1]: text[m.end():(at[i + 1].start() if i + 1 < len(at) else len(text))].strip() for i, m in enumerate(at)}
    if not out.get("名称"):
        raise DocError(f"明细要写名称：{text}")
    return out


def line_of(text: str) -> dict:
    """命令行的明细 → quote.add 的参数。"""
    r = item(text)
    scope = r.pop("范围", "")
    if scope not in ("", "仅内部", "仅对外"):
        raise DocError("范围写 仅内部 或 仅对外")
    return {"name": r.pop("名称"), "part": r.pop("分项", ""), "cost": scope != "仅对外", "sale": scope != "仅内部", **r}


def path(text: str) -> Path:
    return Path(text).expanduser().absolute()


# ── 模板和档案 ──────────────────────────────────────────

def group_label(group: str) -> str:
    return "报价" if group == "报价采购" else group


def template_list(groups: dict[str, list[str]], columns: int) -> None:
    label = max((width(group_label(group)) for group in groups), default=0)
    count = max(map(len, groups.values()), default=1)
    while count:
        sizes = [0] * count
        for names in groups.values():
            for i, name in enumerate(names):
                sizes[i % count] = max(sizes[i % count], width(name))
        if count == 1 or label + sum(sizes) + 3 * count <= columns:
            break
        count -= 1
    for group, names in groups.items():
        for start in range(0, len(names), count):
            cells = names[start:start + count]
            print(pad(group_label(group) if not start else "", label) + " │ " +
                  "   ".join(pad(name, sizes[i]) for i, name in enumerate(cells)).rstrip())
    print()
    hints = ["详情  doc show <模板>", "档案  doc list --archive"]
    print(("     " if width("     ".join(hints)) <= columns else "\n").join(hints))


def template_info(t: library.Template, private: list[dict], columns: int) -> None:
    def line(prefix: str, text: str) -> None:
        # 按终端显示宽度折行，续行与正文对齐。
        indent = " " * width(prefix)
        part = prefix
        for word in re.findall(r"[（《「]?(?:[A-Za-z0-9_./%-]+|[一-鿿]{1,8}(?=[、，：；。]|$)|.)[，、。：；）》」]*", text):
            if width(part + word) > columns and width(part) > len(indent):
                print(part.rstrip())
                part = indent
            if part == indent and word.isspace():
                continue
            part += word
        print(part.rstrip())

    title = [t.name, group_label(t.group)]
    if t.path:
        title.append(t.path.suffix[1:].upper())
    line("模板  ", "  ·  ".join(title))
    if t.aliases:
        line("别名  ", "、".join(t.aliases))
    if t.docs and t.docs != (t.name,):
        line("产出  ", "、".join(t.docs))
    if not t.docs:
        line("产出  ", "不属于项目的资料")
    if t.fill:
        for i, item in enumerate(t.fill):
            line("填写  " if not i else "      ", item)
    if t.signed:
        line("签章  ", "签字或盖章的才算数")
    if t.check:
        line("检查  ", f"doc check <文件> --profile {t.check}")
    if not t.path:
        if t.made_by:
            line("生成  ", t.made_by)
        else:
            line("导入  ", "没有通用模板，先存一份私有的：doc template add")
    if t.path:
        line("新建  ", f"doc new {t.name}")
        if t.sample:
            line("字段  ", f"doc fill {t.name}")
            line("样例  ", f"doc fill {t.name} --example")
            suffix = ".xlsx" if t.path.suffix == ".xlsx" else ".docx"
            line("生成  ", f"doc fill {t.name} 草稿{suffix} --values 数据.json -n")
            if suffix == ".docx":
                line("直填  ", "也可用 --set 字段=值 代替 --values 数据.json")
        else:
            print("填法  复制后手填，不支持 doc fill")
    for m in private:
        line("私有  ", f"{m['范围']} {m['属于']}，第 {m['当前']} 版，共 {m['版本数']} 版")
    line("依据  ", t.basis)


def cmd_help(a, cfg: Config) -> int:
    result = guide.lookup(" ".join(a.query))
    if a.json:
        dump(result)
    elif "概览" in result:
        print(result["概览"])
    elif "步骤" in result:
        for label, command in result["步骤"].items():
            print(f"{label}  {command}")
        print("\n结果  " + result["结果"])
        print("示例中的文件、项目和编号请换成实际值。-n 只预览，去掉后确认执行。")
    elif "模板" in result:
        a.name = result["模板"]
        return cmd_show(a, cfg)
    elif result["匹配"]:
        for row in result["匹配"]:
            print(f"{row['命令']}  {row['用途']}\n  {row['示例']}")
        print("\n在命令后加 -h 查看参数和更多示例")
    else:
        raise DocError("没找到对应操作，试试更短的词，或用 doc -h 查看全部命令")
    return 0


def cmd_list(a, cfg: Config) -> int:
    if not (a.archive or a.export is not None or a.due or any((a.kind, a.company, a.project, a.state, a.since, a.until, a.query))):
        groups: dict[str, list[str]] = {}
        for t in library.load():
            if t.builtin:
                groups.setdefault(t.group, []).append(t.name)
        if a.json:
            groups["验收"].extend(sorted(local.SPECIAL))
            dump(groups)
            return 0
        if sys.stdout.isatty():
            groups["验收"].extend(sorted(local.SPECIAL))
            template_list(groups, shutil.get_terminal_size().columns)
        else:
            # project 和旧脚本仍按双空格解析分类与模板，管道中保持每类一行。
            for group, names in groups.items():
                print(pad(group, 10) + "  ".join(names))
            print("\n看详情  doc show <模板>\n看档案  doc list --archive")
        return 0
    if a.due:
        got = archive.reminders(cfg)
        if a.json:
            dump([row(x) | {"提醒": why} for x, why in got])
        else:
            print(table([[archive.label(x), x["title"], x["state"], why] for x, why in got]) if got else "没有到期或久未签署的档案")
        return 0
    rows = archive.search(a.query or "", kind=a.kind or "", company=a.company or "", project=a.project or "", state=a.state or "", since=a.since or "", until=a.until or "")
    if a.export is not None:
        plan = Plan("导出档案")
        at = path(a.export) if a.export else cfg.outputs() / f"{config.today()}-档案" / "文档档案.xlsx"
        if at.exists():
            raise DocError(f"已经有 {at}，没有覆盖")
        plan.folder(at.parent)
        plan.write(at, archive.excel(rows), f"{len(rows)} 份")
        return finish(a, plan)
    if a.json:
        dump([row(x) for x in rows])
        return 0
    if not rows:
        print("没有符合条件的档案")
        return 0
    print(table([["编号", "种类", "标题", "对方", "状态", "含税金额", "日期"]] + [[archive.label(x), x["kind"], cut(x["title"], 40), cut(x["party_name"], 28) or "-", x["state"], money.show(Decimal(x["amount"])) if x["amount"] else "-", x["date"]] for x in rows]))
    print(f"\n{len(rows)} 份")
    return 0


def row(a: dict) -> dict:
    return {"编号": a["no"], "ID": a["id"][:8], "种类": a["kind"], "标题": a["title"], "公司": a["company"], "对方": a["party_name"], "项目": a["project"], "状态": a["state"], "金额": a["amount"], "日期": a["date"], "到期": a["due"], "备注": a["note"]}


def cmd_show(a, cfg: Config) -> int:
    if getattr(a, "schema", False) or a.name in local.SPECIAL:
        d = local.schema(a.name)
        if a.json or getattr(a, "schema", False):
            dump(d)
        else:
            print(f"模板  {a.name}\n新建  doc new {a.name}\n生成  doc format {a.name} 合同.docx -n")
            for k, v in d.items():
                if isinstance(v, list) and v:
                    print(f"{k}  {'、'.join(v)}")
        return 0
    try:
        t = library.get(a.name)
    except DocError as no_template:
        try:
            return show_archive(a, cfg, archive.find(a.name))
        except DocError as e:
            if str(e).startswith("没有"):
                raise DocError(f"没有模板或档案「{a.name}」；doc list 列出模板，doc list --archive 列出档案") from no_template
            raise
    got = [m for m in library.private() if m["模板"] == t.name]
    if a.json:
        dump({"模板": t.name, "分类": t.group, "别名": t.aliases, "要填": t.fill, "检查": t.check, "依据": t.basis, "文件": str(t.path or ""), "示例": str(t.sample or ""), "私有": got})
        return 0
    template_info(t, got, min(shutil.get_terminal_size().columns, 80))
    return 0


def show_archive(a, cfg: Config, x: dict) -> int:
    files, vs, ls = archive.files(x["id"]), archive.versions(x["id"]), archive.links(x["id"])
    if a.json:
        dump(row(x) | {"版本": [{"版本": v["n"], "说明": v["note"], "时间": v["created"]} for v in vs], "文件": [{"种类": f["role"], "版本": f["n"], "位置": f["path"], "在": Path(f["path"]).is_file()} for f in files],
                       "关联": [{"关系": y["kind"], "编号": archive.label(y), "标题": y["title"]} for y in ls]})
        return 0
    print(f"{archive.label(x)}  {x['kind']}  {x['title']}")
    for k, v in row(x).items():
        if v and k not in ("编号", "ID", "种类", "标题"):
            print(f"  {pad(k, 8)}{money.show(Decimal(v)) if k == '金额' else v}")
    for v in vs:
        print(f"  第 {v['n']} 版  {v['created'][:16].replace('T', ' ')}  {v['note']}")
    for f in files:
        print(f"  {pad(f['role'], 8)}{f['path']}" + ("" if Path(f["path"]).is_file() else "（不在了，doc adopt --relocate 找回）"))
    for y in ls:
        print(f"  {'' if y['mine'] else '被'}{y['kind']}  {archive.label(y)} {y['title']}")
    return 0


def cmd_edit(a, cfg: Config) -> int:
    x = archive.find(a.archive)
    values = pairs(a.set)
    if not values and not a.state and not a.link:
        f = next(iter(archive.files(x["id"])), None)
        at = archive.locate(cfg, f) if f else None
        if not at:
            raise DocError("没有可以打开的文件；改资料用 --set、--state 或 --link")
        subprocess.run(["open", str(at)], check=False)
        print(f"打开 {at}")
        return 0
    plan = Plan(f"修改 {archive.label(x)} {x['title']}", x["project"])
    if x["kind"] == "报价" and (bad := [k for k in values if k in ("金额", "标题", "对方")]):
        raise DocError(f"报价的{'、'.join(bad)}由明细和设置得出，用 doc quote edit")
    archive.edit(plan, x, values, a.state or "")
    for text in a.link or []:
        other, _, kind = text.partition(":")
        archive.link(plan, x, archive.find(other), kind or "相关")
    return finish(a, plan)


def cmd_template(a, cfg: Config) -> int:
    if a.action in ("edit", "save", "history", "check", "reset"):
        return local.maintenance(a, cfg)
    if a.action == "rollback":
        scope, owner = local.owner_of(a)
        return finish(a, library.rollback(local.canonical(a.name), scope, owner, a.version))
    if a.action == "list":
        rows = library.private()
        if a.json:
            dump({"通用": [t.name for t in library.load() if t.path] + sorted(local.SPECIAL), "私有": rows})
            return 0
        print("通用  " + "、".join([t.name for t in library.load() if t.path] + sorted(local.SPECIAL)))
        for m in rows:
            print(f"{m['范围']}  {m['属于']}  {m['模板']}  第 {m['当前']} 版（共 {m['版本数']} 版）")
        return 0
    name = local.canonical(a.name)
    if a.action == "add":
        f = path(a.file)
        if not f.is_file():
            raise DocError(f"没有 {f}")
        plan, found = library.add(f, name, a.scope, a.owner, a.note or "", a.keep)
        if a.keep:
            plan.notes.append("原样保存，文件里的单位、金额等没有去掉")
        plan.notes.append(f"变量：{'、'.join(found) or '没有认出，请检查'}")
        plan.notes.append("匿名是按规则认的，存好后用 doc template preview 通读一遍再用")
        return finish(a, plan)
    if a.action == "show":
        m = library.meta(a.scope, a.owner, name)
        if a.json:
            dump(m)
            return 0
        if not m["版本"]:
            raise DocError(f"{a.owner} 没有「{name}」的私有模板")
        for n, v in enumerate(m["版本"], 1):
            print(f"{'*' if n == m['当前'] else ' '} 第 {n} 版  {v['日期']}  {v['说明']}\n    变量：{'、'.join(v['变量'])}")
        return 0
    if a.action == "compare":
        m = library.meta(a.scope, a.owner, name)
        one = library.file_of(a.scope, a.owner, name, a.version or max(1, m["当前"] - 1))
        two = library.file_of(a.scope, a.owner, name, a.to or m["当前"])
        got = library.diff(one, two)
        dump(got) if a.json else print("\n".join(got) or "两个版本的文字相同")
        return 0
    if a.version or a.owner or a.scope:
        scope, owner = local.owner_of(a)
        src = library.file_of(scope, owner, name, a.version or 0)
        raw, suffix = src.read_bytes(), src.suffix
    else:
        raw, suffix, _ = local.template(name, a, cfg)
    if suffix in (".docx", ".dotx"):
        raw = finalize.clean(library.restyle(raw, a.style) if a.style else raw)
    elif a.style:
        raise DocError("Excel 模板的风格在生成时用 --look 选")
    at = path(a.out) if a.out else cfg.outputs() / f"{config.today()}-模板预览" / f"{name}{'_' + a.style if a.style else ''}{'.xlsx' if suffix == '.xlsx' else '.docx'}"
    if at.suffix == ".pdf" and not idle(a):  # 只预览时不打开 Office
        raw = convert.office_bytes(raw, ".xlsx" if suffix == ".xlsx" else ".docx", ".pdf")
    if at.exists():
        raise DocError(f"已经有 {at}，没有覆盖")
    plan = Plan(f"预览模板 {name}")
    plan.folder(at.parent)
    plan.write(at, raw)
    return finish(a, plan)


# ── 报价 ──────────────────────────────────────────

def place(a, cfg: Config) -> tuple[archive.Project | None, str]:
    p = archive.project(cfg, a.project, a.company or "") if a.project else None
    return p, p.company if p else a.company or cfg.get("所属公司")


def lines(got: dict, q: dict) -> str:
    out = [table([["编号", "分项", "名称", "规格型号", "数量", "单价", "金额", "成本", "毛利", ""]] + [
        [r["编号"], cut(r["分项"], 16), cut(r["名称"], 22), cut(r["规格型号"], 18) or "-", f"{r['数量']} {r['单位']}", money.plain(r["单价"], 2), money.show(r["金额"]), money.show(r["成本"]) if r["成本"] is not None else "-",
         money.show(r["毛利"]) if r["毛利"] is not None else "-", "锁价" if r["锁价"] and not r["自动"] else r["自动"]] for r in got["行"]])] if got["行"] else []
    inner = [c for c in q["成本项"] if not c.get("停用")]
    out += ["", "成本", *[f"  {pad(c['编号'], 5)}{pad(cut(c['名称'], 22), 24)}{pad(c['数量'] + ' ' + c['单位'], 12)}进价 {pad(c['进价'] or '未知', 10)}税 {pad(money.percent(money.rate(c['进项税率'])), 6)}{c['供应商'] or '-'}  → {sheets_owner(c)}" for c in inner]] if inner else []
    out += ["", f"计税 {q['计税']}  取整 {q['取整']}  系数 {q['系数']}  安装 {q['安装']}" + (f"  折扣 {q['折扣']}" if q["折扣"] else "") + (f"  目标总价 {q['目标总价']}" if q["目标总价"] else "")]
    out += [f"总价（含税） {money.show(got['总价'])}  不含税 {money.show(got['未税合计'])}  成本 {money.show(got['成本'])}  毛利 {money.show(got['毛利'])}（{money.percent(None if got['毛利率'] is None else money.fine(got['毛利率']))}）  底价 {money.show(got['底价'])}"]
    out += [f"{g}：{t}" for g, t in got["提醒"]]
    return "\n".join(out)


def sheets_owner(c: dict) -> str:
    from .sheets import owner

    return owner(c)


def cmd_quote(a, cfg: Config) -> int:
    if a.action == "price":
        if a.file:
            if not a.supplier:
                raise DocError("导入供应商报价要加 --supplier <名称>")
            return finish(a, quotes.supplier_prices(cfg, path(a.file), a.supplier, a.sheet or ""))
        rows = quotes.common() if a.common else quotes.history(a.query or "", a.supplier or "")
        if a.json:
            dump(rows)
        elif not rows:
            print("没有进价记录")
        elif a.common:
            print(table([["名称", "品牌", "规格型号", "单位", "次数", "最近"]] + [[r["name"], r["brand"] or "-", r["spec"] or "-", r["unit"] or "-", str(r["n"]), r["date"]] for r in rows]))
        else:
            print(table([["日期", "名称", "品牌", "规格型号", "进价", "税率", "供应商", "来源"]] + [[r["date"], r["name"], r["brand"] or "-", r["spec"] or "-", r["price"], money.percent(money.rate(r["tax"])), r["supplier"] or "-", r["source"]] for r in rows]))
        return 0
    if a.action == "new":
        p, company = place(a, cfg)
        plan, x, got = quotes.new(cfg, a.title, company=company, project=p, customer=a.customer or "", no=a.no, sources=[path(f) for f in a.source or []], sheet=a.sheet or "", prices=a.prices,
                                  settings=pairs(a.set), items=[line_of(t) for t in a.item or []], match=a.match, look=a.look or "")
        return finish(a, plan, extra={"编号": x["no"], "ID": x["id"][:8], "总价": got["总价"], "毛利率": got["毛利率"]})
    x = archive.find(a.archive, "报价")
    if a.action == "compare":
        other = archive.find(a.other, "报价") if a.other else x
        n = a.to or archive.version(other)["n"]
        m = a.version or (archive.version(x)["n"] if a.other else max(1, n - 1))
        got = quote.compare(quotes.model(x, m), quotes.model(other, n))
        if a.json:
            dump(got)
            return 0
        print(f"{archive.label(x)} 第 {m} 版 → {archive.label(other)} 第 {n} 版")
        if got["明细"]:
            print(table([["项", "原", "新", "差额", "变化"]] + [[cut(r["项"], 24), r["原"] or "-", r["新"] or "-", money.show(r["差额"]), r["变化"]] for r in got["明细"]]))
        else:
            print("明细没有变化")
        print(f"总价 {money.show(got['总价'][0])} → {money.show(got['总价'][1])}  毛利率 {' → '.join(money.percent(None if v is None else money.fine(v)) for v in got['毛利率'])}")
        return 0
    q = quotes.model(x, getattr(a, "version", None) or 0)
    if a.action == "show":
        got = quote.compute(q, a.plan or "")
        if a.json:
            dump({k: v for k, v in got.items() if k != "模型"} | {"模型": q, "编号": x["no"], "未合并": quotes.unsynced(x)})
            return 0
        print(f"{archive.label(x)}  {q['标题']}  {q['客户'] or '-'}")
        print(lines(got, got["模型"]))
        if q["方案"]:
            print("备选方案  " + "；".join(f"{n} {money.show(quote.compute(q, n)['总价'])}" for n in q["方案"]))
        if dirty := quotes.unsynced(x):
            print(f"手工改过还没合并：{'、'.join(dirty)}；doc quote sync {archive.label(x)}")
        return 0
    if a.action == "expand":
        rows = quote.expand(q, a.copies, a.plan or "")
        if a.out:
            plan, at = Plan(f"展开 {archive.label(x)}"), path(a.out)
            plan.folder(at.parent)
            if at.exists():
                raise DocError(f"已经有 {at}，没有覆盖")
            plan.write(at, json.dumps({"来源": archive.label(x), "份数": a.copies, "明细": rows}, ensure_ascii=False, indent=2))
            return finish(a, plan)
        dump(rows) if a.json else print(table([["物品", "品牌", "规格型号", "单位", "数量"]] + [[r["物品"], r["品牌"] or "-", r["规格型号"] or "-", r["单位"], r["数量"]] for r in rows]) if rows else "没有要采购的物料")
        return 0
    if a.action == "sync":
        plan, conflicts, got = quotes.sync(cfg, x, path(a.file) if a.file else None, pairs(a.resolve, "--resolve"), a.prefer or "")
        if conflicts:
            if a.json:
                dump({"冲突": conflicts, "已执行": False})
            else:
                print(f"{len(conflicts)} 处两边都改了，没有合并")
                print(table([["项", "名称", "原来", "内部", "对外"]] + [[c["项"], cut(c["名称"], 24), c["原"] or "-", c["内部"], c["对外"]] for c in conflicts]))
                print(f"逐项选：--resolve {conflicts[0]['项']}=内部（或 对外）；全部用一边：--prefer 内部")
            return 1
        return finish(a, plan, extra={"总价": got["总价"], "毛利率": got["毛利率"]} if got else None)
    return quote_edit(a, cfg, x, q)


def quote_edit(a, cfg: Config, x: dict, q: dict) -> int:
    before = json.dumps(q, ensure_ascii=False, sort_keys=True)
    why = []
    tax = quotes.taxes(cfg, x["company"], x["project"])
    for text in a.item or []:
        c, l = quote.add(q, **line_of(text), taxes=tax)
        why.append(f"新增 {l or c}")
    for text in a.change or []:
        key, _, rest = text.partition(":")
        r = item("名称=x," + rest)
        if not re.search(r"(?:^|[,，])\s*名称=", rest):
            r.pop("名称")
        quote.edit(q, key.strip(), **r)
        why.append(f"修改 {key.strip()}")
    for key in a.remove or []:
        quote.remove(q, key)
        why.append(f"删除 {key}")
    for text in a.relate or []:
        key, sep, rest = text.partition("=")
        if not sep:
            raise DocError("--relate 写成 C1=L1、C1=L1:2、C1=分摊:金额 或 C1=仅内部")
        from .sheets import assign
        assign(q, quote.find(q, key.strip())["编号"], rest.replace("；", "、").replace(";", "、"))
        why.append(f"调整 {key} 的归入")
    for text in a.option or []:
        name, _, rest = text.partition(":")
        key, _, values = rest.partition(":")
        r = item("名称=x," + values)
        if not re.search(r"(?:^|[,，])\s*名称=", values):
            r.pop("名称")
        quote.option(q, name.strip(), key.strip(), **r)
        why.append(f"方案 {name} 换 {key}")
    if a.confirm:
        done = q["待核对"][:] if "all" in a.confirm else [quote.find(q, k)["编号"] for k in a.confirm]
        q["待核对"] = [k for k in q["待核对"] if k not in done]
        why.append(f"核对 {len(done)} 项")
    values = pairs(a.set)
    quotes.head(q, values)
    why += [f"{k} {v or '清除'}" for k, v in values.items()]
    notes = quotes.fill_prices(q) if a.match else []
    if not why and not notes:
        raise DocError("没有写要改什么；看 doc quote edit -h")
    if json.dumps(q, ensure_ascii=False, sort_keys=True) == before:
        print("没有变化")
        return 0
    plan = Plan(f"修改报价 {archive.label(x)}", x["project"])
    old = quote.compute(quotes.model(x))
    got = quotes.save(plan, cfg, x, q, "；".join(why)[:200] or "匹配历史进价", look=a.look or "")
    plan.notes = notes + [f"总价 {money.show(old['总价'])} → {money.show(got['总价'])}，毛利率 {money.percent(None if got['毛利率'] is None else money.fine(got['毛利率']))}"] + plan.notes
    return finish(a, plan, extra={"总价": got["总价"], "毛利率": got["毛利率"]})


# ── 合同 ──────────────────────────────────────────

def cmd_contract(a, cfg: Config) -> int:
    if a.action == "remind":
        got = [(x, why) for x, why in archive.reminders(cfg) if x["kind"] in ("合同", "协议")]
        dump([row(x) | {"提醒": why} for x, why in got]) if a.json else print(table([[archive.label(x), x["title"], x["state"], why] for x, why in got]) if got else "没有到期或久未签署的合同")
        return 0
    if a.action == "compare":
        one, two = contract_file(cfg, a.first), contract_file(cfg, a.second)
        rows = contracts.compare(one, two)
        if a.out:
            plan, at = Plan("导出修订摘要"), path(a.out)
            if at.exists():
                raise DocError(f"已经有 {at}，没有覆盖")
            plan.folder(at.parent)
            plan.write(at, contracts.summary(rows, one.name, two.name), f"{len(rows)} 处差异")
            return finish(a, plan)
        if a.json:
            dump(rows)
        else:
            for r in rows:
                print(f"{'重要' if r['重要'] else '一般'}  {r['变化']}  " + ("；".join(r["差别"]) if r["差别"] else r["新"] or r["原"]))
                if r["差别"]:
                    print(f"        {cut(r['新'], 100)}")
            print(f"{len(rows)} 处差异，{sum(r['重要'] for r in rows)} 处涉及金额、日期、责任或期限" if rows else "两份文字相同")
        return 1 if rows else 0
    if a.action == "review":
        a.profile, a.fix, a.out, a.outgoing = "contract", False, None, False
        a.file = str(contract_file(cfg, a.archive))
        code = cmd_check(a, cfg)
        if not a.json:
            print("只检查写法和是否齐全，不是法律意见")
        return code
    if a.action == "new":
        return contract_new(a, cfg)
    x = archive.find(a.archive)
    if x["kind"] not in ("合同", "协议"):
        raise DocError(f"{archive.label(x)} 是{x['kind']}，不是合同")
    plan = Plan(f"{contracts.ACTION[a.action]} {archive.label(x)}", x["project"])
    if a.action == "show":
        d = db.load(archive.version(x)["data"])
        show_archive(a, cfg, x)
        if not a.json and d.get("类型"):
            print(f"  类型    {d['类型']}，我方是{d['我方']}" + (f"，加了 {'、'.join(d['可选条款'])}" if d["可选条款"] else "") + (f"，去掉 {'、'.join(d['去掉条款'])}" if d["去掉条款"] else ""))
        return 0
    if a.action == "state":
        archive.edit(plan, x, {}, a.state)
        return finish(a, plan)
    if a.action == "link":
        archive.link(plan, x, archive.find(a.other), a.kind)
        return finish(a, plan)
    if a.action == "sign":
        return contract_sign(a, cfg, x, plan)
    return contract_edit(a, cfg, x)


def contract_file(cfg: Config, text: str) -> Path:
    """文件路径，或档案编号（取最新的草稿或定稿）。"""
    if (f := path(text)).is_file():
        return f
    x = archive.find(text)
    for f in archive.files(x["id"]):
        if Path(f["path"]).suffix.lower() in (".docx", ".doc", ".pdf") and (at := archive.locate(cfg, f)):
            return at
    raise DocError(f"{archive.label(x)} 没有可以读的文件")


def contract_new(a, cfg: Config) -> int:
    kind = contracts.kind_of(a.kind)
    source = archive.find(a.quote, "报价") if a.quote else None
    if source and not a.project and source["project"]:
        a.project, a.company = source["project"], a.company or source["company"]
    p, company = place(a, cfg)
    company = company or (source or {}).get("company", "")
    q = quotes.model(source) if source else None
    other = a.party or (q or {}).get("客户") or ""
    ours, theirs = (books.find(cfg, text, role) if text and cfg.root else None for text, role in ((company, "公司"), (other, "")))
    d = contracts.empty(kind, a.side or "")
    if q and d["我方"] == "甲方" and kind not in ("补充协议", "保密协议", "其他合作协议"):
        raise DocError(f"「{kind}」里我方默认是付款的甲方，不能用对客户的报价；要用就加 --side 乙方")
    them = "甲方" if d["我方"] == "乙方" else "乙方"
    d[d["我方"]] = books.snapshot(cfg, ours) or {"名称": company}
    d[them] = books.snapshot(cfg, theirs) or {"名称": other}
    d |= {"可选条款": a.add_clause or [], "去掉条款": a.without or [], "填写": pairs(a.fill, "--fill")}
    if source:
        d["报价"] = {"档案": source["id"], "编号": source["no"], "版本": archive.version(source)["n"]}
    title = a.title or f"{p.subject if p else other or ''}{clauses.TYPES[kind][0]['title']}"
    plan = Plan(f"起草 {title}", p.name if p else "")
    group = "协议" if kind.endswith("协议") else "合同"
    no = archive.issue(plan, cfg, company, group, a.no, p.name if p else "")
    look = a.look or "正式规范"
    raw, left, amount = contracts.render(d, no, title, q, look)
    if p and "项目名称" in left:
        d["填写"]["项目名称"] = p.subject
        raw, left, amount = contracts.render(d, no, title, q, look)
    key = archive.register(plan, group, title, company=company, no=no, project=p, party=theirs, party_name=other, amount=amount, due=archive.day(a.due) if a.due else "")
    n = archive.add_version(plan, key, d, f"起草 {kind}")
    at = archive.home(cfg, p, title) / f"{archive.safe(title)}_草稿.docx"
    if at.exists():
        at = at.with_name(f"{archive.safe(title)}_{archive.safe(no or key[:8])}_草稿.docx")
    plan.folder(at.parent)
    plan.write(at, raw, seen=None)
    archive.add_file(plan, key, n, "草稿", at, raw)
    if source:
        plan.row("link", db.new_id(), {"a": key, "b": source["id"], "kind": "依据"}, f"依据报价 {archive.label(source)}")
    if a.base:
        main = archive.find(a.base)
        plan.row("link", db.new_id(), {"a": key, "b": main["id"], "kind": "补充"}, f"补充 {archive.label(main)}")
    plan.notes += [f"还有 {len(left)} 处要填：{'、'.join(left)}"] if left else []
    if not theirs and other:
        plan.notes.append(f"客户、供应商资料里没有「{other}」，只填了名称")
    plan.notes.append(contracts.NOTICE)
    return finish(a, plan, extra={"编号": no, "ID": key[:8], "要填": left, "金额": amount})


def contract_edit(a, cfg: Config, x: dict) -> int:
    d = db.load(archive.version(x)["data"])
    if not d.get("类型"):
        raise DocError("这是接管的历史合同，直接改文件；换版本时 doc adopt 登记")
    if x["state"] not in ("草稿", "待确认"):
        raise DocError(f"合同{x['state']}，不能再改；要变更就起草补充协议：doc contract new 补充协议 --base {archive.label(x)}")
    f = quotes.current(x, "草稿")
    at = Path(f["path"])
    if at.is_file() and journal.file_hash(at) != f["sha256"]:
        raise DocError(f"{at.name} 手工改过，重新生成会丢掉这些改动，没有动；继续在 Word 里改，或把它改名后再运行")
    if a.flip:
        contracts.flip(d)
    for name, values in (("可选条款", a.add_clause), ("去掉条款", a.without)):
        d[name] = list(dict.fromkeys([*d[name], *(values or [])]))
    for k, v in pairs(a.fill, "--fill").items():
        d["填写"].pop(k, None)
        if v:
            d["填写"][k] = v
    if a.quote:
        src = archive.find(a.quote, "报价")
        d["报价"] = {"档案": src["id"], "编号": src["no"], "版本": archive.version(src)["n"]}
    q = quotes.model(db.get("archive", d["报价"]["档案"]), d["报价"]["版本"]) if d["报价"] else None
    raw, left, amount = contracts.render(d, x["no"], x["title"], q, a.look or "正式规范")
    if d == db.load(archive.version(x)["data"]):
        print("没有变化")
        return 0
    plan = Plan(f"修改合同 {archive.label(x)}", x["project"])
    n = archive.add_version(plan, x["id"], d, "修改")
    plan.write(at, raw, seen=f["sha256"] if at.is_file() else None)
    archive.add_file(plan, x["id"], n, "草稿", at, raw)
    if a.quote:
        archive.link(plan, x, archive.find(a.quote, "报价"), "依据")
    archive.update(plan, x, amount=amount)
    plan.notes += [f"还有 {len(left)} 处要填：{'、'.join(left)}"] if left else []
    return finish(a, plan, extra={"要填": left, "金额": amount})


def contract_sign(a, cfg: Config, x: dict, plan: Plan) -> int:
    """登记签署件：复制进项目，不生成也不加盖任何印章。"""
    f = path(a.file)
    if not f.is_file():
        raise DocError(f"没有 {f}")
    if x["state"] in ("已作废", "已终止"):
        raise DocError(f"合同{x['state']}，不能登记签署件")
    sha = journal.file_hash(f)
    folder = Path(x["folder"]) if x["folder"] else None
    at = f
    if folder and folder.is_dir() and folder not in f.parents:
        at = folder / f"{archive.safe(x['title'])}_已签{f.suffix.lower()}"
        if at.exists():
            raise DocError(f"已经有 {at.name}，没有覆盖；先把它改名")
        plan.copy(f, at, "签署件")
    archive.add_file(plan, x["id"], archive.version(x)["n"], "签署件", at, sha)
    archive.update(plan, x, f"{archive.label(x)} 已签署", state="已签署", date=archive.day(a.date) if a.date else config.today().isoformat(), **({"due": archive.day(a.due)} if a.due else {}))
    plan.notes.append("请人工核对签署件的金额、当事人和印章；履约进度和付款在 project、stock 里管")
    return finish(a, plan)


# ── 组合、检查、转换、定稿 ──────────────────────────────

def cmd_bundle(a, cfg: Config) -> int:
    systems = [s for s in re.split(r"[,，、]", a.system or "") if s]
    rows = bundle.adjust(bundle.items(a.type or "", systems, a.stage or [], a.name or ""), a.add or [], a.remove or [])
    if a.action == "save":
        return finish(a, bundle.save(a.save_as, rows))
    if a.action == "show":
        if a.json:
            dump(rows)
            return 0
        print(table([["阶段", "文件", "要求"]] + [[r["阶段"], r["文件"], r["要求"]] for r in rows]))
        if got := bundle.saved():
            print("\n自己的组合  " + "、".join(r["name"] for r in got))
        return 0
    p = archive.project(cfg, a.project, a.company or "")
    if a.action == "make":
        return finish(a, bundle.make(cfg, p, rows, a.optional))
    got = bundle.status(p, rows)
    lack = [r for r in got if r["状态"] == "缺少" and r["要求"] == "必备"]
    if a.json:
        dump(got)
    else:
        print(table([["阶段", "文件", "要求", "状态", "位置"]] + [[r["阶段"], r["文件"], r["要求"], r["状态"], "、".join(r["位置"]) or bundle.how(r["文件"], p) if r["状态"] != "缺少" or bundle.ITEM.get(r["文件"], ("",))[0] in ("", "报价", "合同", "清单转验收单") else "doc bundle make 可以生成草稿"] for r in got]))
        print(f"\n缺 {len(lack)} 项必备资料" if lack else "\n必备资料齐了")
    return 1 if lack else 0


def cmd_check(a, cfg: Config) -> int:
    f = path(a.file)
    if not f.is_file():
        raise DocError(f"没有 {f}")
    if a.fix:
        raw, suffix, done = checks.fix(f)
        at = path(a.out) if a.out else f.with_name(f"{f.stem}_修复{suffix}")
        if at.exists():
            raise DocError(f"已经有 {at}，没有覆盖")
        plan = Plan(f"修复排版 {f.name}（原件不动）")
        plan.folder(at.parent)
        plan.write(at, raw)
        plan.notes += done
        return finish(a, plan)
    found = checks.run(f, a.profile or checks.recognise(f), a.outgoing)
    count = {g: sum(x == g for x, _ in found) for g in checks.GRADE}
    if a.json:
        dump({"文件": str(f), "规则": a.profile or checks.recognise(f), "数量": count, "问题": [{"级别": g, "说明": t} for g, t in found]})
    else:
        print(f"{f.name}：" + "，".join(f"{g} {n}" for g, n in count.items()))
        for g, t in found:
            print(f"[{g}] {t}")
    return 1 if count["严重"] else 0


def cmd_convert(a, cfg: Config) -> int:
    files = [path(f) for f in a.files]
    if not a.pdf:  # 旧写法：doc convert 输入 [输出]
        if len(files) > 2:
            raise DocError("转换一次一个文件：doc convert 输入 [输出]；处理 PDF 加 --pdf")
        out = path(a.out) if a.out else files[1] if len(files) == 2 else files[0].with_suffix(".pdf")
        convert.check(files[0], out)
        return save_new(a, f"转换 {files[0]}（原件不动）", out, lambda at: convert.office(files[0], at))
    made = convert.run(a.pdf, files, out=path(a.out) if a.out else None, pages=a.pages or "", text=a.text or "", password=keychain.fetch(a.password) if a.password else "", quality=a.quality)
    plan = Plan(f"PDF {a.pdf}")
    for at, raw in made:
        if at.exists():
            raise DocError(f"已经有 {at}，没有覆盖")
        plan.folder(at.parent)
        plan.write(at, raw)
    if a.pdf == "识别":
        plan.notes.append("识别结果要人工核对，尤其是数字和型号")
    return finish(a, plan)


def cmd_finalize(a, cfg: Config) -> int:
    f, x = path(a.source), None
    if f.is_file():
        rec = db.one("SELECT archive FROM file WHERE path=? AND role IN ('草稿','内部')", str(f))
        x = db.get("archive", rec["archive"]) if rec else None
        kind = a.kind or ("底价" if x and archive.INSIDE in f.parts else x["kind"] if x else archive.guess(f)["kind"])
    else:
        x = archive.find(a.source)
        kind = a.kind or x["kind"]
        role = "内部" if kind == "底价" else "草稿"
        rec = quotes.current(x, role) or next((r for r in archive.files(x["id"]) if r["role"] in ("原件",)), None)
        f = archive.locate(cfg, rec) if rec else None
        if not f and kind == "报价" and (left := quotes.model(x)["待核对"]):  # 没核对完就没有对外文件
            raise DocError(f"识别来的明细还没核对：{'、'.join(left)}；对照原件后 doc quote edit {archive.label(x)} --confirm all")
        if not f:
            raise DocError(f"{archive.label(x)} 没有可以定稿的{role}文件")
    if kind == "报价" and (archive.INSIDE in f.parts or "底价" in f.stem):
        raise DocError(f"{f.name} 是内部底价，不能按报价定稿；底价加 --kind 底价")
    plan = finalize.run(cfg, f, kind, a=x if x and x["kind"] == kind or kind == "底价" else None, pdf=not a.no_pdf, preview=idle(a), sample=path(a.sample) if a.sample else None, out=path(a.out) if a.out else None)
    return finish(a, plan)


# ── 档案、设置、历史 ──────────────────────────────────────

def cmd_adopt(a, cfg: Config) -> int:
    if a.relocate:
        plan, lost = archive.relocate(cfg, archive.search(project=a.project or ""))
        plan.notes += [f"没有找到：{t}" for t in lost]
        return finish(a, plan, 1 if lost else 0)
    paths = []
    for text in a.files:
        f = path(text)
        paths += archive.candidates(f) if f.is_dir() else [f]
    if a.project:
        paths += archive.candidates(archive.project(cfg, a.project).folder)
    if not paths:
        raise DocError("写要登记的文件或文件夹，或 --project <项目>")
    plans, notes = archive.adopt(cfg, paths, a.register)
    if not a.json:
        for n in notes:
            print(f"  {n}")
    return finish(a, plans or Plan("登记历史文件"), extra={"跳过": notes})


def cmd_config(a, cfg: Config) -> int:
    if a.action == "show":
        found = {"配置文件": str(config.path()), "档案库": str(db.path()) + ("" if db.path().is_file() else "（还没有，第一次登记时创建）"), "私有模板": str(config.home() / "templates"), "历史": str(config.state_dir() / "history"),
                 "根目录": str(cfg.root or "（没有设置）")}
        values = {k: cfg.get(k) for k in config.KEYS}
        scoped = {f"{kind} {name}": t for kind in ("公司", "项目") for name, t in cfg.data.get(kind, {}).items()}
        if a.json:
            dump({"位置": found, "设置": values, "分别设置": scoped})
            return 0
        for k, v in found.items():
            print(f"{pad(k, 12)}{v}")
        print()
        for k, v in values.items():
            print(f"{pad(k, 16)}{pad(v or '-', 26)}{config.KEYS[k][1]}")
        for k, t in scoped.items():
            print(f"{k}：" + "，".join(f"{x}={y}" for x, y in t.items()))
        return 0
    if a.action == "set":
        data = json.loads(json.dumps(cfg.data))
        at = data
        if a.company and a.project:
            raise DocError("--company 和 --project 选一个")
        if scope := ("公司", a.company) if a.company else ("项目", a.project) if a.project else None:
            at = data.setdefault(scope[0], {}).setdefault(scope[1], {})
        for k, v in pairs(a.values, "设置").items():
            v = config.check(k, v)
            if scope and k not in config.SCOPED:
                raise DocError(f"{k} 不能按公司或项目设置")
            if v:
                at[k] = v
            else:
                at.pop(k, None)
        plan = Plan("修改设置")
        plan.shared = True
        plan.folder(config.path().parent)
        plan.write(config.path(), config.dumps(data))
        return finish(a, plan)
    if a.action == "base":
        return config_base(a, cfg)
    if a.action == "secret":
        if a.do == "check":
            ok = keychain.exists(a.name)
            print("钥匙串里有" if ok else "钥匙串里没有")
            return 0 if ok else 1
        what = f"{'存入' if a.do == 'set' else '删除'}钥匙串凭据 {a.name}（不能撤销）"
        if not a.json:
            print(what)
        go = agree(a, f"{'存入' if a.do == 'set' else '删除'}凭据 {a.name}")
        if go and a.do == "set":
            if not tty():
                raise DocError("存凭据要在终端里运行，由系统询问内容")
            keychain.store(a.name)
        elif go:
            keychain.remove(a.name)
        if a.json:
            dump({"操作": what, "已执行": go})
        elif go:
            print("✓ 完成")
        return 0 if go else declined(a)
    if a.action == "backup":
        at = path(a.file) if a.file else config.home() / "backup" / f"{config.today()}.db"
        if not db.path().is_file():
            raise DocError("还没有档案库，没有可以备份的")
        return save_new(a, "备份档案库", at, db.backup, ["含内部成本，不要外发；原件和私有模板另外备份"])
    f = path(a.file)
    count = dict(zip(("档案", "版本", "文件", "关联", "计数", "进价", "组合"), db.verify(f).values()))
    if not a.json:
        print(f"{f.name}：" + "，".join(f"{n} {c}" for n, c in count.items()))
        print("  用它替换现在的档案库（会先备份现在的）")
    go, kept = agree(a, "用这份备份替换现在的档案库"), None
    if go:
        with journal.lock():
            kept = db.restore(f)
    if a.json:
        dump({"备份": str(f), "内容": count, "已执行": go, "原来的库": str(kept or "")})
    elif go:
        print(f"✓ 已恢复{f'；原来的库在 {kept}' if kept else ''}；恢复前的操作不能再撤销")
    return 0 if go else declined(a)


def config_base(a, cfg: Config) -> int:
    if a.do == "init":
        return finish(a, books.init(cfg))
    if a.do == "add":
        if not a.role:
            raise DocError(f"写要加什么：{'、'.join(books.ROLE)}")
        return finish(a, books.add(cfg, a.role, pairs(a.values, "字段"))[0])
    if a.do == "number":
        return finish(a, books.number(cfg))
    rows, bad = {role: books.read(cfg, role) for role in books.FILES if not a.role or role == a.role}, books.problems(cfg)
    if a.json:
        dump({"资料": rows, "问题": bad, "品牌素材": [{"文件": n, "印章或签名": s} for n, s in books.brand(cfg)]})
        return 1 if bad else 0
    for role, got in rows.items():
        print(f"{role}  {len(got)} 条" + ("" if books.path(cfg, role).is_file() else "（还没有这本表，doc config base init）"))
        for r in got:
            print(f"  {pad(r.get('编号') or '-', 9)}{r.get('姓名') or r.get('名称')}  {r.get('单位', '') or r.get('简称', '')}".rstrip())
    for n, seal in books.brand(cfg):
        print(f"素材  {n}" + ("  （印章或签名，doc 不会放进文件）" if seal else ""))
    for t in bad:
        print(f"! {t}")
    return 1 if bad else 0


def cmd_history(a, cfg: Config) -> int:
    ops = [o for o in journal.operations(a.word or "") if journal.here(o)][:a.limit]
    if a.json:
        dump(ops)
        return 0
    for o in ops:
        print(f"{o['id']}  {pad(o['status'], 8)}{o['title']}")
        if a.steps:
            for s in o["steps"]:
                if s["kind"] != "row" or s["note"]:
                    print(f"    {journal.Step(**{k: s[k] for k in ('kind', 'path', 'source', 'note', 'before')}).line()}")
    if not ops:
        print("还没有操作记录")
    return 0


def cmd_undo(a, cfg: Config) -> int:
    op = journal.find(a.id or "")
    why = journal.conflicts(op)
    if a.json:
        go = not why and agree(a)
        if go:
            journal.undo(op)
        dump({"编号": op["id"], "操作": op["title"], "冲突": why, "已撤销": go})
        return 2 if why else 0 if go else declined(a)
    print(f"撤销 {op['id']}  {op['title']}")
    for s in reversed(op["steps"]):
        if s["kind"] != "row" or s["note"]:
            print(f"  退回 {journal.Step(**{k: s[k] for k in ('kind', 'path', 'source', 'note', 'before')}).line()}")
    if why:
        raise DocError("不能撤销：\n  " + "\n  ".join(why))
    if not agree(a):
        return declined(a)
    journal.undo(op)
    print("✓ 已撤销")
    return 0


# ── 交给模型 ──────────────────────────────────────────

cmd_doctor = cmd_capabilities = cmd_style = cmd_info = local.inspect
cmd_format = local.format_files
cmd_extract = local.extract
cmd_compare = local.compare
cmd_export = local.export


def cmd_new(a, cfg: Config) -> int:
    if not (a.agent or a.plan or a.words):
        return local.new(a, cfg)
    if a.dry_run or a.yes or a.open or a.out or a.template_file:
        raise DocError("本地新建只写模板名。额外的文字需求请用 doc ask")
    # 旧的文字需求只给步骤，明确指定 --agent 仍逐次确认。
    if not a.agent:
        a.plan = True
    try:
        t, words = library.get(a.template), " ".join(a.words)
    except DocError:  # 不是模板名：整句都是需求
        t, words = None, " ".join([a.template, *a.words])
    return hand_over(a, cfg, words, t, archive.project(cfg, a.project) if a.project else None, [])


def cmd_ask(a, cfg: Config) -> int:
    return hand_over(a, cfg, a.request, None, None, agent.guard([Path(f) for f in a.files], a.allow_internal))


def hand_over(a, cfg: Config, words: str, t, project, files: list[Path]) -> int:
    text = agent.brief(cfg, words, t, project, files)
    if a.plan or not tty():  # 脚本或模型在运行：只说照什么做，从不再开一个模型
        print("没有生成文件，也没有启动模型。下面是要求和步骤，照着做：\n")
        print(text)
        return 0
    name = a.agent or cfg.get("AI")
    print(text)
    print(f"\n以上内容会交给 {agent.AGENT[name]}（外部模型）" + (f"，它会读取 {len(files)} 个文件：{'、'.join(f.name for f in files)}" if files else ""))
    if ask("确认打开？只认 y [y/N]").lower() != "y":  # 会把内容发给外部模型，-y 不代替
        print("已取消，没有打开")
        return NOT_RUN
    return agent.launch(cfg, name, text)


# ── 旧命令 ──────────────────────────────────────────

def cmd_use(a, cfg: Config) -> int:
    t = library.get(a.template)
    if t.made_by:
        raise DocError(f"「{t.name}」不是复制文件做的：{t.made_by}")
    p = archive.project(cfg, a.project)
    rows = archive.search(project=p.name, company=p.company)
    pick, n = a.pick if a.pick in library.SCOPE else "", 0
    if a.pick and not pick:  # 旧写法：按关键词选版本，现在按版本说明找
        hits = [(s, o, i) for s, o in (("项目", p.name), ("公司", p.company)) for i, v in enumerate(library.meta(s, o, t.name)["版本"], 1) if a.pick in v["说明"]]
        if len(hits) != 1:
            raise DocError(f"{'没有' if not hits else '不止一个'}版本的说明里有「{a.pick}」；也可以写 {'、'.join(library.SCOPE)}")
        src, source = library.file_of(*hits[0][:2], t.name, hits[0][2]), f"{hits[0][0]} 第 {hits[0][2]} 版"
    else:
        src, source = library.choose(t, next((x["party_name"] for x in rows if x["party_name"]), ""), p.name, p.company, pick)
    suffix = {".dotx": ".docx", ".xltx": ".xlsx"}.get(src.suffix, src.suffix)
    at = p.folder / ("_".join(x for x in (p.subject, t.word or t.name, a.qualifier or t.qualifier, "草稿") if x) + suffix)
    if at.exists():
        raise DocError(f"项目里已经有 {at.name}，没有覆盖；换个限定词：--as")
    raw = src.read_bytes()
    if src.suffix == ".dotx":
        with tempfile.TemporaryDirectory(prefix="doc-use-") as tmp:
            from .engine.fill_docx import Template
            Template(src).save(Path(tmp) / "a.docx")
            raw = (Path(tmp) / "a.docx").read_bytes()
    plan = Plan(f"复制模板 {t.name} 到 {p.name}", p.name)
    plan.write(at, raw, f"模板：{source}", seen=None)
    plan.notes.append("填好后把文件名里的 _草稿 去掉" + ("；签字盖章后另存一份，文件名带 _已签 或 _盖章" if t.signed else ""))
    if t.fill:
        plan.notes.append("要填：" + "；".join(t.fill))
    if t.check:
        plan.notes.append(f"填好后检查：doc check {at.name} --profile {t.check}")
    return finish(a, plan)


LATER = "旧格式要先用 Office 转换，执行时才打开"


def cmd_fill(a, cfg: Config) -> int:
    from .engine import fill_docx, make_xlsx

    t = library.get(a.template)
    if not t.path or not t.example:
        tip = t.made_by or f"用 doc use 复制后再填：doc use {t.name} 项目名 -n"
        raise DocError(f"「{t.name}」不能按数据填，{tip}")
    sheet = t.path.suffix == ".xlsx"
    if a.example:
        if a.out or a.values or a.set or a.yes:
            raise DocError("--example 只输出示例数据，请单独使用")
        print(t.sample.read_text(encoding="utf-8").strip())
        return 0
    if a.set and (sheet or a.values):
        raise DocError("--set 仅用于直接填 Word 字段，Excel 或结构化数据请单独用 --values")
    if not a.out or not (a.values or a.set):
        if a.set:
            raise DocError(f"请指定输出文件，如 doc fill {t.name} 草稿.docx --set 字段=值")
        if a.yes:
            raise DocError("要生成文件，输出和 --values 都要写；只查要填的内容时不用加 -y")
        if sheet:  # project 直接解析这里的输出，不能多印别的
            print(t.sample.read_text(encoding="utf-8"))
            return 0
        return fill_docx.main([str(t.path), "--list"])
    out, left = path(a.out), []
    if out.exists():
        raise DocError(f"已经有 {out}，没有覆盖")
    if a.values and not path(a.values).is_file():
        raise DocError(f"没有 {path(a.values)}")
    try:
        values = pairs(a.set) if a.set else json.loads(path(a.values).read_text(encoding="utf-8"))
        if not isinstance(values, dict):
            raise DocError("数据文件需要一个 JSON 对象，用 --example 查看样例")
        if sheet:
            raw = make_xlsx.to_bytes(make_xlsx.make(t.name, values))
        else:
            form = fill_docx.Template(t.path)
            form.fill(values)
            with tempfile.TemporaryDirectory(prefix="doc-fill-") as tmp:
                at = Path(tmp) / f"a{out.suffix}"
                form.save(at)
                raw = at.read_bytes()
            left = form.blanks()
            if t.name == "会议纪要":
                left.extend(k for k in fill_docx.labels(form.body) if not str(values.get(k) or "").strip())
    except (ValueError, KeyError) as e:
        raise DocError(f"没写：{e}") from None
    return save_new(a, f"按数据填 {t.name}", out, put(raw), [f"还有 {len(left)} 处没填：{'、'.join(left)}"] if left else [], 1 if left else 0)


def cmd_restyle(a, cfg: Config) -> int:
    from lxml.etree import XMLSyntaxError

    from .engine import restyle_docx
    from .engine.legacy import modern

    f = path(a.file)
    out = path(a.out) if a.out else f.with_name(f"{f.stem}_排版.docx")
    if not f.is_file():
        raise DocError(f"没有 {f}")
    if out.exists():
        raise DocError(f"已经有 {out}，没有覆盖")
    title = f"统一样式 {f.name}（原件不动）"
    if f.suffix.lower() == ".doc" and idle(a):
        return save_new(a, title, out, put(b""), [LATER])
    with tempfile.TemporaryDirectory(prefix="doc-restyle-") as tmp:
        at = Path(tmp) / "a.docx"
        try:
            got = restyle_docx.restyle(modern(f), at)
        except (KeyError, zipfile.BadZipFile, XMLSyntaxError) as e:
            raise DocError(f"{f.name} 读不了：{e}") from None
        raw = at.read_bytes()
    notes = ["样式：" + "，".join(f"{k} {v}" for k, v in sorted(got["roles"].items()))]
    if typed := got["typed_numbers"]:
        notes.append(f"{len(typed)} 个标题保留手写的编号")
    if not got["theme"]:
        notes.append("文件没有主题，字体按软件的默认值显示")
    return save_new(a, title, out, put(raw), notes)


def cmd_form(a, cfg: Config) -> int:
    from .engine import xlsx_form_to_docx

    f = path(a.file)
    card = path(a.template) if a.template else None
    if (a.parties or a.title) and not (a.acceptance or card):
        raise DocError("--parties 和 --title 要和 --acceptance 或 --template 一起用")
    if card and (a.columns or a.parties):
        raise DocError("--template 按样板的列和签字单位填，不用写 --columns 和 --parties")
    for x in (f, card):
        if x and not x.is_file():
            raise DocError(f"没有 {x}")
    out = path(a.out) if a.out else xlsx_form_to_docx.default_output(f, a.acceptance or card)
    if out.exists() and (not a.out or any(x and out.samefile(x) for x in (f, card))):
        raise DocError(f"已经有 {out}，没有覆盖；换一个输出文件名")
    title, replace = f"将 {f.name} 转为 Word（原件不动）", bool(a.out)  # 指明的输出可以重做，一直如此
    if idle(a) and any(x and x.suffix.lower() in (".xls", ".doc") for x in (f, card)):
        return save_new(a, title, out, put(b""), [LATER], replace=replace)
    with tempfile.TemporaryDirectory(prefix="doc-form-") as tmp:
        at = Path(tmp) / "a.docx"
        try:
            got = xlsx_form_to_docx.make(f, at, sheet=a.sheet, acceptance=a.acceptance, parties=a.parties, title=a.title, columns=a.columns, template=card)
        except (ValueError, KeyError, zipfile.BadZipFile) as e:
            raise DocError(f"{f.name} 转不了：{e}") from None
        raw = at.read_bytes()
    notes = ["清单没有验收栏和签字栏，照原样转换；要做验收单加 --acceptance 设备 或 --acceptance 软件"] if got["plain"] else []
    notes += [f"{k}：{v}" for k, v in got["info"].items() if v not in (None, "", [], {})]
    return save_new(a, title, out, put(raw, replace), notes, replace=replace)


# ── 解析器 ──────────────────────────────────────────

# argparse 的英文报错 → 中文
ARG_ERRORS = [(r"^argument ([^:]+): ", r"\1："), (r"invalid choice: (.+?) \(choose from (.*)\)", r"没有 \1；可选：\2"), (r"expected one argument", "后面要写一个值"), (r"expected at least one argument", "后面至少写一个值"),
              (r"invalid int value: (.+)", r"\1 不是整数"), (r"unrecognized arguments: ", "不认识的参数："), (r"the following arguments are required: ", "缺少："), (r"ambiguous option: (\S+) could match (.*)", r"\1 不明确，可能是 \2")]


class Parser(argparse.ArgumentParser):
    """-h 的末尾逐个说明固定取值。"""

    def __init__(self, *args, **kw):
        super().__init__(*args, **{**kw, "add_help": False, "formatter_class": argparse.RawDescriptionHelpFormatter})
        self._optionals.title, self._positionals.title = "选项", "参数"

    def top(self) -> str:
        """doc -h：命令按做事的顺序分组。"""
        from .describe import EXAMPLES

        out = ["用法：doc [命令] [选项]", "", self.description, "", "  doc help 验收    看验收资料办理步骤", "  doc help 改价    查报价调整和复核方法"]
        for name, names in GROUPS.items():
            out += ["", name, *(f"  {pad(n, 12)}{COMMANDS[n]}" for n in names)]
        out += ["", "选项", *(f"  {pad(', '.join(x.option_strings), 12)}{x.help}" for x in self._actions if x.option_strings)]
        out += ["", "示例", *(f"  {x}" for x in EXAMPLES["doc"]), "", self.epilog]
        return "\n".join(out) + "\n"

    def words(self, *names: str, words: dict[str, str], **kw) -> argparse.Action:
        x = self.add_argument(*names, choices=list(words), **kw)
        x.words = words
        return x

    def error(self, message: str):
        for pattern, text in ARG_ERRORS:
            message = re.sub(pattern, text, message)
        raise DocError(f"{message}\n用法见 {self.prog} -h")

    def format_help(self) -> str:
        from .describe import EXAMPLES

        if self.prog == "doc":
            return self.top()
        text = super().format_help().replace("usage: ", "用法：", 1)
        text = re.sub(r"^(参数|选项|命令|动作):$", r"\1", text, flags=re.M)
        for x in self._actions:
            flag = x.option_strings[0] if x.option_strings else f"<{x.metavar or x.dest}>"
            groups = {"": x.words} if hasattr(x, "words") else getattr(x, "notes", {})
            for what, words in groups.items():
                size = max(16, *(width(k) + 2 for k in words))
                rows = "\n".join(f"  {pad(k, size)}{v}" for k, v in words.items())
                text += f"\n{flag}{f' 的{what}' if what else ''} 可选\n{rows}\n"
        text += "\n示例\n" + "\n".join(f"  {x}" for x in EXAMPLES[self.prog]) + "\n"
        if any("--yes" in x.option_strings for x in self._actions):
            text += "\n写文件前先列预览再确认；-n 不执行，返回 0；非交互时没有 -y 不执行，返回 3\n"
        return text


def parser() -> Parser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-h", "--help", action="help", help="显示用法")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON")
    write = argparse.ArgumentParser(add_help=False)
    write.add_argument("-y", "--yes", action="store_true", help="跳过确认，直接执行")
    write.add_argument("-n", "--dry-run", action="store_true", help="仅预览改动，不执行")
    top = Parser(prog="doc", parents=[common], description="doc：工作文档的模板、报价、合同、检查、定稿和档案",
                 epilog="会写文件的命令先列出预览再确认：-n 仅预览，-y 跳过确认（照样检查）；非交互时没有 -y 不执行。\n"
                        "退出码：0 完成或仅预览，1 有要处理的内容，2 没有做成，3 没有确认、没有执行，130 取消。\n"
                        "--describe、--describe-commands 供 can 读取，--print-completion [zsh] 输出 zsh 补全。")
    sub = top.add_subparsers(dest="command", metavar="<命令>", title="命令", parser_class=Parser)

    def cmd(name: str, *parents) -> Parser:
        c = sub.add_parser(name, help=COMMANDS[name], description=f"doc {name}：{COMMANDS[name]}", parents=[common, *parents])
        c.set_defaults(run=globals()[f"cmd_{name}"])
        return c

    def group(name: str, table_: dict[str, str]):
        c = cmd(name)
        s = c.add_subparsers(dest="action", metavar="<动作>", title="动作", parser_class=Parser, required=True)
        return lambda act, *parents: s.add_parser(act, help=table_[act], description=f"doc {name} {act}：{table_[act]}", parents=[common, *parents])

    def arg(c: Parser, *names: str, notes: dict | None = None, **kw) -> None:
        x = c.add_argument(*names, **kw)
        if notes:
            x.notes = notes

    def where(c: Parser) -> None:
        arg(c, "--project", metavar="项目", help="项目文件夹名或关键词（省略则放导出目录）")
        arg(c, "--company", metavar="公司", help="所属公司（默认取项目的公司或设置）")

    def number(c: Parser) -> None:
        arg(c, "--no", metavar="编号", default="自动", help="编号方式，或直接写编号（可用 stock 的单号；默认自动）", notes={"": archive.NUMBERING})

    def scope(c: Parser, need: bool = True) -> None:
        c.words("--scope", words={k: v for k, v in library.SCOPE.items() if k != "通用"}, metavar="范围", required=need, help="模板给谁用")
        arg(c, "--owner", metavar="名称", required=need, help="公司、项目或客户的名称")

    def look(c: Parser) -> None:
        c.words("--look", words=library.STYLE, metavar="风格", help="文档风格（默认取设置）")

    c = cmd("help")
    arg(c, "query", nargs="*", metavar="关键词", help="任务、模板名或命令（如验收、会议纪要、quote edit）",
        notes={"常用流程": {name: steps[0][1] for name, (_, steps, _) in guide.FLOWS.items()}})
    c = cmd("list", write)
    arg(c, "query", metavar="关键词", nargs="?", help="搜索档案的编号、标题、对方、明细等（空格分隔多个词）")
    arg(c, "--archive", action="store_true", help="列出档案（默认列出模板）")
    c.words("--kind", words=archive.KIND, metavar="种类", help="仅列出该种类的档案")
    c.words("--state", words=archive.STATE, metavar="状态", help="仅列出该状态的档案")
    arg(c, "--company", metavar="公司", help="仅列出该公司的档案")
    arg(c, "--project", metavar="项目", help="仅列出该项目的档案")
    arg(c, "--since", metavar="日期", help="指定起始日期（如 2026-01-01）")
    arg(c, "--until", metavar="日期", help="指定截止日期")
    arg(c, "--due", action="store_true", help="列出快到期和久未签署的档案")
    arg(c, "--export", nargs="?", const="", metavar="文件", help="导出档案 Excel（默认存到导出目录，不覆盖已有文件）")
    c = cmd("show")
    arg(c, "name", metavar="模板或档案", help="模板名，或档案的编号、标题关键词")
    arg(c, "--schema", action="store_true", help="输出模板结构和字段样例 JSON")
    def dest(c):
        arg(c, "-o", "--out", metavar="输出", help="指定文件或目录（默认当前目录，新目录末尾加 /）")

    def profile(c):
        arg(c, "--company", metavar="公司", help="选择公司样板")
        arg(c, "--customer", metavar="客户", help="选择客户样板")
        arg(c, "--template", dest="template_file", metavar="样板", help="指定样板文件（优先使用）")

    def intake_args(c):
        arg(c, "--attach", action="append", default=[], metavar="附件", help="加入独立的合同附件（可重复）")
        arg(c, "--sheet", default="", metavar="工作表", help="指定来源工作表")
        arg(c, "--map", action="append", metavar="字段=列名", help="指定 Excel 表头映射（如 单价=含税价）")
        dest(c)

    for name in ("doctor", "capabilities", "style"):
        cmd(name)
    arg(cmd("info"), "file", metavar="文件", help="本机生成的文件")
    c = cmd("format", write)
    c.words("kind", words=forms.TYPES, metavar="类型", help="目标文档类型")
    arg(c, "files", nargs="+", metavar="文件", help="来源文件（可批量）")
    arg(c, "--project", metavar="项目", help="指定项目名称")
    arg(c, "--tax", default="", metavar="税率", help="填写缺失的税率（如 0.13）")
    arg(c, "--pdf", action="store_true", help="同时输出 PDF（需要 Office）")
    arg(c, "--keep-layout", action="store_true", help="保留原文件结构，仅修复样式")
    c.words("--style", words=library.STYLE, metavar="样式", help="指定 Word 样式")
    profile(c)
    intake_args(c)
    c = cmd("extract", write)
    c.words("kind", words=intake.TARGETS, metavar="内容", help="提取内容")
    arg(c, "file", metavar="文件", help="合同或清单（不写 -o 时只显示）")
    intake_args(c)
    c = cmd("compare")
    arg(c, "before", metavar="原稿", help="原始合同或清单")
    arg(c, "after", metavar="修订稿", help="实际清单")
    c = cmd("export", write)
    arg(c, "file", metavar="文件", help="Word 或 Excel 文件")
    dest(c)
    c = cmd("new", write)
    profile(c)
    dest(c)
    arg(c, "--open", action="store_true", help="创建后用默认应用打开")
    arg(c, "template", metavar="模板或需求", help="空白模板名（额外文字需求仅显示步骤）")
    arg(c, "words", nargs="*", metavar="需求", help="说清楚给谁、做什么、数量和金额")
    arg(c, "--project", metavar="项目", help="指定项目名称（默认从当前目录识别）")
    c.words("--agent", words={"claude": "用 Claude Code", "codex": "用 Codex"}, metavar="模型", help="打开哪个模型（默认取设置，打开前会确认）")
    arg(c, "--plan", action="store_true", help="仅列出建议步骤，不打开模型")
    c = cmd("ask")
    arg(c, "request", metavar="要求", help="要做什么，有空格时加引号")
    arg(c, "files", nargs="*", metavar="文件", help="要处理的文件（不修改原件）")
    c.words("--agent", words={"claude": "用 Claude Code", "codex": "用 Codex"}, metavar="模型", help="打开哪个模型（默认取设置，打开前会确认）")
    arg(c, "--plan", action="store_true", help="仅列出建议步骤，不打开模型")
    arg(c, "--allow-internal", action="store_true", help="允许把内部资料交给模型（默认拒绝）")
    c = cmd("edit", write)
    arg(c, "archive", metavar="档案", help="编号或标题关键词（不加选项时打开文件）")
    arg(c, "--set", action="append", metavar="字段=值", help="修改字段（可重复，值留空为清除）", notes={"字段": archive.FIELD})
    c.words("--state", words=archive.STATE, metavar="状态", help="修改状态（不同种类可用的不同）")
    arg(c, "--link", action="append", metavar="档案:关系", help="关联另一份档案（可重复，关系默认 相关）", notes={"关系": archive.LINK})

    act = group("template", TEMPLATE)
    act("list")
    for subname in ("edit", "save", "history", "check", "reset"):
        c = act(subname, *([write] if subname in ("edit", "save", "reset") else []))
        arg(c, "name", metavar="模板", help="模板名")
        scope(c, False)
        if subname in ("save", "check"):
            arg(c, "file", nargs="?", metavar="文件", help="修改后的文件（默认编辑副本）")
        if subname == "edit":
            arg(c, "--open", action="store_true", help="用默认应用打开副本")
        if subname == "save":
            arg(c, "--note", metavar="说明", help="记录这次修改")
    c = act("show")
    arg(c, "name", metavar="模板", help="模板名")
    scope(c)
    c = act("add", write)
    arg(c, "file", metavar="文件", help="填好的代表文件（docx 或 xlsx，原件不动）")
    arg(c, "--as", dest="name", metavar="模板", required=True, help="存成哪种模板（如 购销合同）")
    scope(c)
    arg(c, "--note", metavar="说明", help="这一版的说明")
    arg(c, "--keep", action="store_true", help="原样保存，不换成变量（文件里的真实信息会留着）")
    c = act("compare")
    arg(c, "name", metavar="模板", help="模板名")
    scope(c)
    arg(c, "--version", type=int, metavar="版本", help="原来的版本（默认上一版）")
    arg(c, "--to", type=int, metavar="版本", help="比较到哪一版（默认当前版）")
    c = act("preview", write)
    arg(c, "name", metavar="模板", help="模板名（默认预览当前生效的模板）")
    scope(c, False)
    arg(c, "--version", type=int, metavar="版本", help="预览哪一版（默认当前版）")
    c.words("--style", words=library.STYLE, metavar="风格", help="换成哪种风格（仅 Word）")
    arg(c, "-o", "--out", metavar="文件", help="输出文件（写 .pdf 时用 Office 转换）")
    c = act("rollback", write)
    arg(c, "name", metavar="模板", help="模板名")
    scope(c, False)
    arg(c, "--version", type=int, metavar="版本", required=True, help="改用哪一版（不删除其他版本）")

    act = group("quote", quotes.ACTION)
    c = act("new", write)
    arg(c, "title", metavar="标题", help="报价标题（如 滨江大楼监控报价）")
    where(c)
    arg(c, "--customer", metavar="客户", help="客户名称、简称或编号")
    number(c)
    arg(c, "--from", dest="source", action="append", metavar="文件", help="导入明细（可重复；xlsx、xls、csv、docx、pdf、图片，或 stock price calc --json 的结果）")
    arg(c, "--sheet", metavar="工作表", help="指定读哪张工作表（默认全部可见的）")
    c.words("--prices", words=quotes.PRICES, metavar="价格", default="参考", help="清单里的单价怎么用")
    arg(c, "--item", action="append", metavar="字段=值,…", help="添加明细（可重复，如 名称=网线,数量=380,单位=米,进价=2）", notes={"字段": ITEM})
    arg(c, "--set", action="append", metavar="设置=值", help="修改报价设置（可重复）", notes={"设置": quotes.HEAD})
    arg(c, "--match", action="store_true", help="没有进价的按历史最近一次补上（逐项列出来源）")
    look(c)
    c = act("show")
    arg(c, "archive", metavar="报价", help="编号或标题关键词")
    arg(c, "--version", type=int, metavar="版本", help="查看哪一版（默认最新）")
    arg(c, "--plan", metavar="方案", help="按备选方案计算")
    c = act("edit", write)
    arg(c, "archive", metavar="报价", help="编号或标题关键词")
    arg(c, "--item", action="append", metavar="字段=值,…", help="添加明细（可重复）", notes={"字段": ITEM})
    arg(c, "--change", action="append", metavar="编号:字段=值,…", help="修改明细（可重复，如 L1:单价=560 或 C1:进价=480；单价留空为解锁）")
    arg(c, "--remove", action="append", metavar="编号", help="删除明细（成本停用但保留）")
    arg(c, "--relate", action="append", metavar="成本=归入", help="调整成本归入哪些报价项（如 C2=L1、C2=L1:2;L3:1、C5=分摊:金额、C6=仅内部）", notes={"分摊方式": quote.SHARE})
    arg(c, "--option", action="append", metavar="方案:编号:字段=值,…", help="添加备选方案（如 乙牌:C1:品牌=乙牌,进价=400）")
    arg(c, "--confirm", action="append", metavar="编号", help="确认识别来的明细已核对（all 为全部）", notes={"": {"all": "确认全部"}})
    arg(c, "--set", action="append", metavar="设置=值", help="修改报价设置（可重复，值留空为清除）",
        notes={"设置": quotes.HEAD, "计税（计税=）": quote.MODE, "取整（取整=）": quote.ROUNDING, "结构（结构=）": quote.STRUCTURE, "安装（安装=）": quote.INSTALL})
    arg(c, "--match", action="store_true", help="没有进价的按历史最近一次补上（逐项列出来源）")
    look(c)
    c = act("sync", write)
    arg(c, "archive", metavar="报价", help="编号或标题关键词")
    arg(c, "file", metavar="文件", nargs="?", help="客户发回的报价单（默认合并登记的两份文件）")
    arg(c, "--resolve", action="append", metavar="项.字段=一边", help="逐项解决冲突（可重复，如 L1.数量=对外）", notes={"一边": merge.SIDE})
    c.words("--prefer", words=merge.SIDE, metavar="一边", help="全部冲突采用同一边")
    c = act("compare")
    arg(c, "archive", metavar="报价", help="编号或标题关键词")
    arg(c, "other", metavar="另一份", nargs="?", help="和另一份报价比较（默认比较自己的两个版本）")
    arg(c, "--version", type=int, metavar="版本", help="原来的版本（默认上一版）")
    arg(c, "--to", type=int, metavar="版本", help="比较到哪一版（默认最新）")
    c = act("price", write)
    arg(c, "query", metavar="关键词", nargs="?", help="搜索名称、品牌、规格或供应商")
    arg(c, "--from", dest="file", metavar="文件", help="导入供应商的报价（单价作为进价）")
    arg(c, "--supplier", metavar="供应商", help="供应商名称")
    arg(c, "--sheet", metavar="工作表", help="指定读哪张工作表")
    arg(c, "--common", action="store_true", help="列出常用明细")
    c = act("expand", write)
    arg(c, "archive", metavar="报价", help="编号或标题关键词")
    arg(c, "--copies", metavar="份数", default="1", help="组合的份数（默认 1）")
    arg(c, "--plan", metavar="方案", help="按备选方案展开")
    arg(c, "--version", type=int, metavar="版本", help="展开哪一版（默认最新）")
    arg(c, "-o", "--out", metavar="文件", help="存成 JSON（不含价格）")

    kinds = {k: v[2] for k, v in clauses.TYPES.items()}
    optional = {k: v[1] for k, v in clauses.OPTIONAL.items()}
    act = group("contract", contracts.ACTION)
    c = act("new", write)
    arg(c, "kind", metavar="类型", help="合同类型", notes={"": kinds})
    arg(c, "--title", metavar="标题", help="合同名称（默认按项目和类型）")
    where(c)
    arg(c, "--party", metavar="对方", help="对方名称、简称或编号（默认取报价的客户）")
    c.words("--side", words=clauses.SIDE, metavar="一方", help="我方是哪一方（默认按类型）")
    number(c)
    arg(c, "--quote", metavar="报价", help="从这份报价带入明细、金额和税率")
    arg(c, "--base", metavar="合同", help="补充哪份合同")
    arg(c, "--with", dest="add_clause", action="append", metavar="条款", help="加可选条款（可重复）", notes={"": optional})
    arg(c, "--without", action="append", metavar="条款", help="去掉条款（可重复，被引用的不能去掉）")
    arg(c, "--fill", action="append", metavar="空=值", help="填写条款里的空（可重复）")
    arg(c, "--due", metavar="日期", help="到期日期，用于提醒")
    look(c)
    c = act("show")
    arg(c, "archive", metavar="合同", help="编号或标题关键词")
    c = act("edit", write)
    arg(c, "archive", metavar="合同", help="编号或标题关键词（手工改过的文件不会覆盖）")
    arg(c, "--flip", action="store_true", help="双方角色对调")
    arg(c, "--with", dest="add_clause", action="append", metavar="条款", help="加可选条款（可重复）", notes={"": optional})
    arg(c, "--without", action="append", metavar="条款", help="去掉条款（可重复，被引用的不能去掉）")
    arg(c, "--fill", action="append", metavar="空=值", help="填写条款里的空（可重复，值留空为清除）")
    arg(c, "--quote", metavar="报价", help="换成这份报价的最新版")
    look(c)
    c = act("compare", write)
    arg(c, "first", metavar="原稿", help="文件或合同编号")
    arg(c, "second", metavar="修订稿", help="文件或合同编号")
    arg(c, "-o", "--out", metavar="文件", help="把修订摘要存成 Word")
    c = act("review")
    arg(c, "archive", metavar="合同", help="文件或合同编号")
    c = act("sign", write)
    arg(c, "archive", metavar="合同", help="编号或标题关键词")
    arg(c, "file", metavar="签署件", help="双方签署的扫描件（复制进项目，原件不动）")
    arg(c, "--date", metavar="日期", help="签订日期（默认今天）")
    arg(c, "--due", metavar="日期", help="到期日期，用于提醒")
    c = act("state", write)
    arg(c, "archive", metavar="合同", help="编号或标题关键词")
    c.words("state", words=archive.CONTRACT_STATE, metavar="状态", help="改成什么状态")
    c = act("link", write)
    arg(c, "archive", metavar="合同", help="编号或标题关键词")
    arg(c, "other", metavar="档案", help="关联的报价、合同或协议")
    c.words("--kind", words=archive.LINK, metavar="关系", default="相关", help="关系（默认 相关）")
    act("remind")

    def combo(c: Parser) -> None:
        arg(c, "--name", metavar="组合", help="用自己存的组合")
        c.words("--type", words=bundle.TYPE, metavar="类型", help="项目类型")
        arg(c, "--system", metavar="系统", help="包含的系统（逗号分隔）", notes={"": bundle.SYSTEM})
        c.words("--stage", words=bundle.STAGE, metavar="阶段", action="append", help="仅这个阶段（可重复，默认全部）")
        arg(c, "--add", action="append", metavar="阶段:文件:要求", help="加一项（可重复，要求默认 必备）", notes={"要求": bundle.NEED})
        arg(c, "--remove", action="append", metavar="文件", help="去掉一项（可重复）")

    act = group("bundle", bundle.ACTION)
    combo(act("show"))
    for name in ("check", "make"):
        c = act(name, *([write] if name == "make" else []))
        arg(c, "project", metavar="项目", help="项目文件夹名或关键词")
        arg(c, "--company", metavar="公司", help="重名时指定公司")
        combo(c)
        if name == "make":
            arg(c, "--optional", action="store_true", help="按需的也生成")
    c = act("save", write)
    arg(c, "save_as", metavar="名称", help="组合名称（同名的更新）")
    combo(c)

    c = cmd("check", write)
    arg(c, "file", metavar="文件", help="要检查的文件（不修改）")
    c.words("--profile", words=checks.PROFILE, metavar="规则", help="Word 检查规则（默认按文件名判断）")
    arg(c, "--outgoing", action="store_true", help="按外发检查隐藏内容、元数据和内部信息")
    arg(c, "--fix", action="store_true", help="修复排版并另存副本（不改文字、数字和公式）")
    arg(c, "-o", "--out", metavar="文件", help="修复后的文件（默认在原名后加 _修复）")
    c = cmd("convert", write)
    arg(c, "files", nargs="+", metavar="文件", help="要转换的文件（第二个是输出；合并时按顺序写多个）")
    c.words("--pdf", words=convert.PDF, metavar="处理", help="处理 PDF 或图片（默认用 Office 转换格式）")
    arg(c, "-o", "--out", metavar="输出", help="输出文件（拆分和取图时是文件夹）")
    arg(c, "--pages", metavar="页码", help="指定页码（如 1-3,5）")
    arg(c, "--text", metavar="文字", help="水印文字")
    arg(c, "--quality", type=int, metavar="质量", default=70, help="压缩后的图片质量（1 到 95，默认 70）")
    arg(c, "--password", metavar="凭据", help="PDF 密码在钥匙串里的名称")
    c = cmd("finalize", write)
    arg(c, "source", metavar="档案或文件", help="档案编号，或填好的文件")
    c.words("--kind", words=finalize.DESC, metavar="种类", help="按哪种定稿（默认按档案或文件名）")
    arg(c, "--sample", metavar="样表", help="填进客户指定的 Excel 样表（保留格式和公式，保不住就不做）")
    arg(c, "--no-pdf", action="store_true", help="不生成 PDF（没有 Office 时用）")
    arg(c, "-o", "--out", metavar="文件夹", help="输出文件夹（默认和草稿放在一起）")
    c = cmd("adopt", write)
    arg(c, "files", nargs="*", metavar="文件", help="要登记的文件或文件夹（不移动、不改名）")
    arg(c, "--project", metavar="项目", help="登记项目里的全部文件")
    arg(c, "--register", action="store_true", help="其他种类也登记（默认仅合同、协议、报价和底价）")
    arg(c, "--relocate", action="store_true", help="按指纹找回移动或改名的文件")

    act = group("config", CONFIG)
    act("show")
    c = act("set", write)
    arg(c, "values", nargs="+", metavar="设置=值", help="修改设置（值留空恢复默认）", notes={"设置": {k: v[1] for k, v in config.KEYS.items()}})
    arg(c, "--company", metavar="公司", help="仅对该公司生效")
    arg(c, "--project", metavar="项目", help="仅对该项目生效")
    c = act("base", write)
    c.words("do", words=BASE_ACTION, nargs="?", default="show", metavar="做什么", help="要做的事（默认 show）")
    c.words("role", words=books.ROLE, nargs="?", metavar="种类", help="哪本资料")
    arg(c, "values", nargs="*", metavar="字段=值", help="新增的内容（如 名称=示例公司 电话=020-12345678）", notes={"字段（单位）": {k: v for k, v in books.UNIT.items() if k != "编号"}, "字段（联系人）": {k: v for k, v in books.PERSON.items() if k != "编号"}})
    c = act("secret", write)
    c.words("do", words=SECRET_ACTION, metavar="做什么", help="要做的事")
    arg(c, "name", metavar="名称", help="凭据名称（如 PDF密码）")
    c = act("backup", write)
    arg(c, "file", nargs="?", metavar="文件", help="备份文件（默认在数据目录的 backup）")
    c = act("restore", write)
    arg(c, "file", metavar="文件", help="备份文件（恢复前会先备份现在的）")

    c = cmd("history")
    arg(c, "word", metavar="关键词", nargs="?", help="仅列出有关的操作")
    arg(c, "--limit", type=int, default=20, metavar="条数", help="指定最多显示的条数（默认 20）")
    arg(c, "--steps", action="store_true", help="列出每一步改动")
    c = cmd("undo", write)
    arg(c, "id", metavar="编号", nargs="?", help="历史编号（默认最近一次）")

    c = cmd("use", write)
    arg(c, "template", metavar="模板", help="模板名")
    arg(c, "project", metavar="项目", help="项目文件夹名或关键词")
    arg(c, "--as", metavar="限定词", dest="qualifier", default="", help="指定文件名中的限定词（默认按模板规则）")
    arg(c, "--from", metavar="来源", dest="pick", default="", help="手选模板来源，或版本说明里的关键词", notes={"": library.SCOPE})
    c = cmd("fill", write)
    arg(c, "template", metavar="模板", help="模板名（不写输出时列出要填的内容）")
    arg(c, "out", nargs="?", metavar="输出", help="输出文件（.docx 或 .xlsx，不覆盖已有文件）")
    arg(c, "--values", metavar="值.json", help="要填的数据")
    arg(c, "--set", action="append", metavar="字段=值", help="直接填写 Word 字段（可重复，不能与 --values 同用）")
    arg(c, "--example", action="store_true", help="输出通用模板的 JSON 数据样例（不生成文档）")
    c = cmd("restyle", write)
    arg(c, "file", metavar="文件", help="Word 文件（不修改原件）")
    arg(c, "out", nargs="?", metavar="输出", help="输出文件（默认在原名后加 _排版）")
    c = cmd("form", write)
    arg(c, "file", metavar="清单", help="Excel 清单或验收单")
    arg(c, "out", nargs="?", metavar="输出", help="输出文件（默认放在清单旁边，指明的文件已有时替换）")
    c.words("--acceptance", words=ACCEPT, metavar="种类", help="将普通清单做成哪种验收单")
    arg(c, "--template", metavar="样板", help="照现成的 Word 验收单填写")
    arg(c, "--columns", metavar="列", help="仅取这些列（如 序号,名称,规格,数量）")
    arg(c, "--title", metavar="标题", help="指定验收单标题")
    arg(c, "--parties", metavar="单位", help="指定签字单位（逗号分隔）")
    arg(c, "--sheet", metavar="工作表", help="指定工作表")
    return top


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ["_sheets"]:
            from openpyxl import load_workbook
            for value in argv[1:]:
                p = Path(value)
                if p.suffix.lower() in (".xlsx", ".xlsm") and p.is_file():
                    book = load_workbook(p, read_only=True, keep_links=False)
                    try:
                        for sheet in book:
                            if sheet.sheet_state == "visible":
                                print(sheet.title)
                    finally:
                        book.close()
                    break
            return 0
        if argv[:1] == ["_tui"]:
            from . import tui

            return tui.helper(argv[1:])
        if argv in (["--describe"], ["--describe-commands"], ["--print-completion"], ["--print-completion", "zsh"]):
            from . import describe

            describe.emit(argv[0], parser())
            return 0
        a = parser().parse_args(argv)
        for key, value in (("json", False), ("yes", False), ("dry_run", False)):
            if not hasattr(a, key):
                setattr(a, key, value)
        cfg = config.load()
        journal.scope(cfg.root)
        if a.command is None:
            from . import tui

            got = tui.status(cfg)
            if a.json:
                dump(got)
            else:
                if tty():
                    print(guide.overview(), end="\n\n")
                print(table([[k, v] for k, v in got.items()]))
            return 0
        return a.run(a, cfg)
    except SystemExit as e:  # 引擎用 sys.exit 报错
        if isinstance(e.code, str) and "--json" in argv:
            dump({"错误": e.code})
            return 2
        if isinstance(e.code, str):
            print(f"✗ {e.code}", file=sys.stderr)
            return 2
        return int(e.code or 0)
    except (DocError, OSError, ValueError, zipfile.BadZipFile) as e:
        if "--json" in argv:
            dump({"错误": str(e)})
        else:
            print(f"✗ {e}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\n已取消", file=sys.stderr)
        return 130

