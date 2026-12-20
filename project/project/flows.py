"""选择界面里的每个动作：问清缺的参数，再走 cli 的同一条命令，预览和确认都在那边。

每次都把当前根目录用 --root 写明，子操作不会落回配置里的根目录；只调用本包，不找 PATH 上的 project。"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from . import ProjectError, cli, config, docs, external, index, journal, model, progress
from .config import Config

Flow = Callable[[Config, str], int]
choose, ask = cli.choose, cli.ask


def go(cfg: Config, command: str, *args: str) -> int:
    return cli.main([command, "--root", str(cfg.need_root()), *args])


def pick(question: str, options: list[str]) -> list[int]:
    """多选：1,3-5 或 all；回车取消。返回下标。"""
    for n, o in enumerate(options, 1):
        print(f"{n:>3}) {o}")
    while True:
        got = ask(f"{question}（如 1,3-5，all 为全部，回车取消）")
        if got in ("", "all"):
            return list(range(len(options))) if got else []
        found: list[int] = []
        for part in re.split(r"[,，\s]+", got):
            m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
            if not m or not 1 <= int(m[1]) <= int(m[2] or m[1]) <= len(options):
                print(f"「{part}」不对")
                break
            found += range(int(m[1]) - 1, int(m[2] or m[1]))
        else:
            return list(dict.fromkeys(found))


def one(question: str, options: list[str]) -> int | None:
    """长列表单选，一行一个；回车取消。"""
    for n, o in enumerate(options, 1):
        print(f"{n:>3}) {o}")
    while options:
        got = ask(f"{question}，回车取消")
        if not got:
            return None
        if got.isdigit() and 1 <= int(got) <= len(options):
            return int(got) - 1
    return None


def files(question: str) -> list[str]:
    try:
        return [str(Path(f).expanduser().absolute()) for f in shlex.split(ask(f"{question}（可以拖进来，回车取消）"))]
    except ValueError as e:
        raise ProjectError(f"路径的引号不成对：{e}") from e


def load(cfg: Config, folder: str) -> model.Project:
    return model.load(Path(folder), cfg)


# ── 一个项目 ──────────────────────────────────────────

def status(cfg: Config, folder: str) -> int:
    got = choose("状态", list(model.STATUSES))
    return go(cfg, "edit", folder, "--status", got) if got else 0


def mode(cfg: Config, folder: str) -> int:
    got = choose("管理模式", list(model.MODES))
    return go(cfg, "edit", folder, "--mode", got) if got else 0


def fields(cfg: Config, folder: str) -> int:
    key = choose("字段", list(model.FIELDS))
    if not key:
        return 0
    if key in cli.VALUES and key != "子系统":
        value = choose(key, cfg.categories if key == "项目类别" else [x for x in model.CHOICES[key] if x != model.UNSET])
        return go(cfg, "edit", folder, "--set", f"{key}={value}") if value else 0
    print(f"现在是：{load(cfg, folder).get(key, '空')}")
    return go(cfg, "edit", folder, "--set", f"{key}={ask(f'{key}，留空清除')}")


def materials(cfg: Config, folder: str) -> int:
    p = load(cfg, folder)
    rows = p.materials()
    if not rows:
        print("还没有资料清单；切换到标准模式后按模板生成")
        return 0
    what = choose("资料", ["设置状态", "添加要求", "移除要求"])
    if not what:
        return 0
    if what == "添加要求":
        name = ask("资料名称，回车取消")
        phase = choose("阶段", list(cli.PHASE)) if name else ""
        need = choose("要求", list(cli.NEED)) if phase else ""
        return go(cfg, "edit", folder, "--add-material", f"{name}:{phase}:{need}") if need else 0
    got = pick(what, [f"{cli.pad(m.state + ('（手工）' if m.manual else ''), 18)}{cli.pad(m.phase, 10)}{m.name}" for m in rows])
    if not got:
        return 0
    if what == "移除要求":
        return go(cfg, "edit", folder, *(x for n in got for x in ("--remove-material", rows[n].name)))
    state = choose("设置成", list(cli.SETTING))
    return go(cfg, "edit", folder, *(x for n in got for x in ("--material", f"{rows[n].name}={state}"))) if state else 0


def add(cfg: Config, folder: str) -> int:
    got = files("文件")
    if not got:
        return 0
    names = [m.name for m in load(cfg, folder).materials()]
    if names:
        print(f"资料：{'、'.join(names)}")
    name, kind = ask("归档成什么资料，留空用原名"), choose("命名", list(cli.NAMING), "内部")
    category = choose("分类目录", list(cfg["分类目录"]))
    return go(cfg, "add", folder, *(["--as", name] if name else []), *(["--category", category] if category else []), "--kind", kind, "--", *got)


def make(cfg: Config, folder: str) -> int:
    """选模板 → 选带入哪些项目字段 → 补其他空 → 预览归档。"""
    names = docs.templates(cfg)
    at = one("选模板", names)
    if at is None:
        return 0
    name = names[at]
    how = choose("怎么做", ["带入项目资料", "只填我写的", "复制空白模板", "交给模型"])
    if not how:
        return 0
    if how == "复制空白模板":
        return blank(cfg, folder, name)
    if how == "交给模型":
        return agent(cfg, folder, name)
    form, p = docs.form(cfg, name), load(cfg, folder)
    args, values = ["--no-fields"], {}
    if how == "带入项目资料":
        side = choose("我方是", list(cli.SIDES), "乙方")
        values = docs.carry(p, form, side)
        if values:
            kept = pick("带入哪些", [f"{k}：{f'{len(v)} 行' if isinstance(v, list) else v}" for k, v in values.items()])
            dropped = [k for n, k in enumerate(values) if n not in kept]
            args = ["--side", side, *(f"--fill={k}=" for k in dropped)]
            values = {k: v for k, v in values.items() if k not in dropped}
        else:
            print("没有对得上的项目资料")
    left = [f for f in form.fields if f not in values]
    while left:
        print(f"还空着：{'、'.join(left)}")
        got = ask("补一个（空=值），回车继续")
        if not got:
            break
        key, sep, _ = got.partition("=")
        if sep and key in left:
            args.append(f"--fill={got}")
            left.remove(key)
        else:
            print("写成 空=值，空的名字照上面的写")
    kind = choose("命名", ["内部", "对外"], "对外")
    return go(cfg, "add", folder, "--doc", name, "--kind", kind, *args)


def blank(cfg: Config, folder: str, name: str) -> int:
    """doc use 按文件夹名找项目，重名时它会认错，所以先确认唯一。"""
    here = Path(folder)
    if [p.name for p in model.folders(cfg)].count(here.name) != 1:
        raise ProjectError(f"有不止一个公司的项目叫 {here.name}，doc use 分不清；改用「只填我写的」")
    return go(cfg, "open", folder, "--tool", "doc", "--", "use", name, here.name)


def agent(cfg: Config, folder: str, name: str) -> int:
    """模型在自己的目录里写，做完由人归档。"""
    p = load(cfg, folder)
    brief = "；".join(f"{k}：{p.get(k)}" for k in ("项目名称", "所属公司", "客户", "联系人", "电话", "地址", "合同金额", "签约日期") if p.get(k))
    words = [name] + ([brief] if choose("把项目资料写进要求", ["是", "否"], "是") == "是" else []) + ([more] if (more := ask("还要说明什么")) else [])
    code = go(cfg, "open", folder, "--tool", "doc", "--", "new", *words)
    print("做好的文件归档到项目：")
    return add(cfg, folder) or code


def devices(cfg: Config, folder: str) -> int:
    p = load(cfg, folder)
    current = p.get("设备管理", "不管理")
    print(f"设备管理：{current}，{len(p.items('设备清单'))} 项")
    what = choose("设备", ["登记设备", "登记材料", "切换方式", "查看清单", "识别照片", "生成入库表", "生成验收单", "登记变更"])
    if what == "查看清单":
        rows = [[str(i.get(k) or "-") for k in ("名称", "类别", "型号", "数量", "单位", "序列号", "安装位置")] for i in p.items("设备清单")]
        print(cli.table([["名称", "类别", "型号", "数量", "单位", "序列号", "位置"], *rows]) if rows else "还没有登记")
        return go(cfg, "open", folder, "--tool", "device", "--", "list", folder) if shutil.which("device") else 0
    if what == "切换方式" or (what in ("登记设备", "登记材料") and current == "不管理"):
        got = choose("设备管理", list(model.DEVICE_MODES))
        if not got or go(cfg, "edit", folder, "--set", f"设备管理={got}") or what == "切换方式" or got == "不管理":
            return 0
        current = got
    if what in ("登记设备", "登记材料"):
        name = ask("名称，回车取消")
        if not name:
            return 0
        single = what == "登记设备" and current == "详细"
        keys = [("--model", "型号"), *([] if single else [("--qty", "数量"), ("--unit", "单位")]), *([("--sn", "序列号")] if single else []), ("--location", "安装位置")]
        rest = [f"{flag}={v}" for flag, label in keys if (v := ask(f"{label}，回车跳过"))]
        return go(cfg, "add", folder, f"--device={name}", *(["--material-item"] if what == "登记材料" else []), *rest)

    def device(*args: str) -> int:
        return go(cfg, "open", folder, "--tool", "device", "--", *args)

    if what in ("识别照片", "生成入库表"):
        default = Path(folder) / cfg["分类目录"].get("照片", "现场照片")
        got = ask("照片目录", str(default))
        place = str(Path(shlex.split(got)[0] if got != str(default) else got).expanduser().absolute())
        return device("scan", place, "--project", folder) if what == "识别照片" else device("platform", "export", place, "--from", "photos", "--project", folder)
    if what == "生成验收单":
        return device("accept", folder)
    if what == "登记变更":
        ident, kind = ask("设备编号（IMEI，或 序列号 xxx），回车取消"), ""
        if ident:
            kind = choose("操作", ["移机", "维修", "恢复", "拆除", "更换"])
        if not kind:
            return 0
        extra = {"移机": ("--location", "新位置"), "更换": ("--replacement", "新设备编号")}.get(kind)
        value = ask(extra[1]) if extra else ""
        if extra and not value:
            return 0
        note = ask("原因，回车跳过")
        return device("install" if kind in ("移机", "拆除") else "service", folder, ident, kind, *([extra[0], value] if extra else []), *(["--note", note] if note else []))
    return 0


# pm-export 和常见进度表的列名，选列时当默认值
GUESS = {"WBS 编号": "编号", "任务名称": "名称", "工作内容": "名称", "任务": "名称", "节点": "名称", "责任人": "负责人", "前置任务": "依赖",
         "计划完成": "计划结束", "实际完成": "实际结束", "完成时间": "实际结束"}


def schedule(cfg: Config, folder: str) -> int:
    p = load(cfg, folder)
    now = p.get("进度模式", "无")
    print(f"进度模式：{now}")
    what = choose("进度", ["查看", "切换模式", *(["更新", "删除", "导出", "回填"] if now != "无" else []), "关联笔记"])
    if what == "查看":
        return go(cfg, "progress", folder)
    if what == "切换模式":
        got = choose("进度模式", list(model.PROGRESS_MODES))
        return go(cfg, "progress", folder, "mode", got) if got else 0
    if what == "关联笔记":
        got = ask("笔记路径或 obsidian:// 链接（- 为取消关联），回车跳过")
        return go(cfg, "progress", folder, "link", "--", got) if got else 0
    if what == "导出":
        got = files("存到哪个文件，回车用默认位置")
        return go(cfg, "progress", folder, "export", *(["--output", got[0]] if got else []))
    if what == "回填":
        got = files("填好的 Excel")
        return backfill(cfg, folder, got[0]) if got else 0
    if what in ("更新", "删除"):
        go(cfg, "progress", folder)
        name = ask("编号或名称（没有的会新增），回车取消" if what == "更新" else "编号或名称，回车取消")
        if not name:
            return 0
        if what == "删除":
            return go(cfg, "progress", folder, "remove", "--", name)
        keys = [k for k in progress.fields_of("节点" if now == "简单" else "任务") if k != "名称"]
        values = [f"{k}={'' if v == '-' else v}" for k in keys if (v := ask(f"{k}，回车跳过，- 清除"))]
        return go(cfg, "progress", folder, "set", "--", name, *values) if values else 0
    return 0


def backfill(cfg: Config, folder: str, path: str) -> int:
    sheets, heads = progress.headers(Path(path))
    sheet = progress.default_sheet(sheets)
    if len(sheets) > 1 and progress.BASE not in sheets:
        sheet = choose("工作表", sheets, sheet)
    args = ["--sheet", sheet]
    known = [*progress.fields_of("节点" if load(cfg, folder).get("进度模式") == "简单" else "任务")]
    known = known if "计划" in known else ["编号", *known]
    if progress.BASE not in sheets:
        taken = {h for h in heads[sheet] if h in known}
        for h in heads[sheet]:
            if h in known:
                continue
            free = [k for k in known if k not in taken]
            if not free:
                break
            guess = GUESS.get(h, "")
            got = choose(f"「{h}」对应", [*free, "不导入"], guess if guess in free else "不导入")
            if got != "不导入":
                taken.add(got)
                args += ["--map", f"{h}={got}"]
    return go(cfg, "progress", folder, "import", *args, "--", path)


def todo(cfg: Config, folder: str) -> int:
    items = load(cfg, folder).words("待办")
    if not items:
        print("没有待办")
        return 0
    got = pick("勾掉哪些", items)
    return go(cfg, "edit", folder, *(x for n in got for x in ("--done", items[n]))) if got else 0


def confirm(cfg: Config, folder: str) -> int:
    pending = load(cfg, folder).pending()
    if not pending:
        print("没有待确认的内容")
        return 0
    for text in pending:
        print(f"  {text}")
    return go(cfg, "edit", folder, "--apply", "--confirm", "all")


def note(cfg: Config, folder: str) -> int:
    text = ask("备注，回车取消")
    return go(cfg, "add", folder, f"--note={text}") if text else 0


def tool(cfg: Config, folder: str) -> int:
    name = choose("命令", list(external.TOOLS))
    if not name:
        return 0
    subprocess.run([external.probe(cfg, name, ["list"] if name == "doc" else ["list"] if name == "device" else ["find"]), "--help"], check=False)
    try:
        args = shlex.split(ask(f"{name} 后面的内容，回车取消"))
    except ValueError as e:
        raise ProjectError(f"引号不成对：{e}") from e
    return go(cfg, "open", folder, "--tool", name, "--", *args) if args else 0


def upgrade(cfg: Config, folder: str) -> int:
    changes = [c for c in model.upgrade(load(cfg, folder)) if c.kind != "保留"]
    if not changes:
        print("已是最新")
        return 0
    got = pick("升级哪些", [f"{c.kind} {c.name}：{c.text}" for c in changes])
    if not got:
        return 0
    items = [] if len(got) == len(changes) else [x for n in got for x in ("--item", changes[n].name)]
    return go(cfg, "config", "--upgrade", *items, "--", folder)


def adopt(cfg: Config, folder: str) -> int:
    return go(cfg, "adopt", folder)


def undo(cfg: Config, folder: str) -> int:
    """列出能撤销的操作，选一个；能不能撤由 undo 再核对。"""
    ops = [o for o in journal.operations(folder) if journal.undoable(o) and journal.here(o)][:20]
    if not ops:
        print("没有可以撤销的操作")
        return 0
    at = one("撤销哪一个", [f"{o['id']}  {o['title']}" for o in ops])
    return go(cfg, "undo", ops[at]["id"]) if at is not None else 0


def plain(command: str, *args: str) -> Flow:
    return lambda cfg, folder: go(cfg, command, *([folder] if folder else []), *args)


# ── 不针对一个项目 ─────────────────────────────────────

def adopt_many(cfg: Config, _: str) -> int:
    waiting = [r.folder for r in index.scan(cfg)[0] if not r.managed]
    if not waiting:
        print("没有未接管的项目")
        return 0
    got = pick("接管哪些", [f"{p.parent.parent.name}/{p.name}" for p in waiting])
    chosen = choose("管理模式", list(cli.MODE_OR_SKIP)) if got else ""
    if not chosen:
        return 0
    category = choose("项目类别（回车按各项目推测）", cfg.categories) if chosen == "标准" else ""
    return go(cfg, "adopt", "--mode", chosen, *(["--category", category] if category else []), "--", *(str(waiting[n]) for n in got))


def summary(cfg: Config, _: str) -> int:
    got = files("存到哪个文件，回车用默认位置")
    return go(cfg, "list", f"--export={got[0] if got else ''}")


def ledger(cfg: Config, _: str) -> int:
    found = [f for c in model.companies(cfg) for f in sorted((c / cfg["客户项目目录"]).glob("*台账*.xls[xm]")) if not f.name.startswith("~$")]
    at = one("选台账（回车后可另外指定）", [f"{f.parent.parent.name}/{f.name}" for f in found]) if found else None
    path = str(found[at]) if at is not None else next(iter(files("台账文件")), "")
    if not path:
        return 0
    over = choose("台账里已有的不同内容", ["保留台账的", "改成项目里的"], "保留台账的")
    inside = any(c in Path(path).resolve().parents for c in model.companies(cfg))
    company = "" if inside else choose("是哪个公司的", [c.name for c in model.companies(cfg)])
    if not inside and not company:
        return 0
    return go(cfg, "list", "--ledger", path, *(["--company", company] if company else []), *(["--overwrite"] if over == "改成项目里的" else []))


def templates(cfg: Config, _: str) -> int:
    rows = [model.load(r.folder, cfg) for r in index.scan(cfg)[0] if r.managed and r.fields.get("管理模式") == "标准"]
    changed = [(p, [c for c in model.upgrade(p) if c.kind != "保留"]) for p in rows]
    changed = [(p, cs) for p, cs in changed if cs]
    if not changed:
        print("标准项目的资料清单都已是最新")
        return 0
    got = pick("升级哪些项目", [f"{p.name}：{'、'.join(f'{c.kind} {c.name}' for c in cs)}" for p, cs in changed])
    return go(cfg, "config", "--upgrade", "--", *(str(changed[n][0].folder) for n in got)) if got else 0


def settings(cfg: Config, _: str) -> int:
    path = config.user_file()
    what = choose("配置", ["查看", "修改一项", *([] if path.exists() else ["生成配置文件"]), "编辑模板"])
    if what == "查看":
        return go(cfg, "config")
    if what == "生成配置文件":
        return go(cfg, "config", "--init")
    if what == "修改一项":
        key = choose("配置项", list(cli.SETTING_KEY))
        if not key:
            return 0
        print(f"{cli.SETTING_KEY[key]}；现在是：{cfg[key]}")
        value = ask("改成，回车取消")
        return go(cfg, "config", "--set", f"{key}={value}") if value else 0
    if what == "编辑模板":
        if not path.exists() and (code := go(cfg, "config", "--init")):
            return code
        if not path.exists():
            return 0
        old = path.read_bytes()
        subprocess.run([*shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"), str(path)], check=False)
        try:
            config.load(cfg.root)
        except ProjectError as e:
            if choose(f"{e}\n改回编辑前的内容", ["是", "否"], "是") == "是":
                journal.atomic(path, old)
            return 2
        print("改了模板的话，用「升级资料模板」更新已有项目")
    return 0


# 动作 → (菜单文字, 流程)
PROJECT: dict[str, tuple[str, Flow]] = {
    "show": ("查看详情", plain("show")), "status": ("改状态", status), "set": ("改字段", fields), "edit": ("编辑概览", plain("edit")),
    "material": ("管理资料", materials), "add": ("归档文件", add), "doc": ("制作文档", make), "device": ("管理设备", devices),
    "progress": ("管理进度", schedule), "note": ("记备注", note), "todo": ("处理待办", todo), "confirm": ("处理待确认", confirm),
    "mode": ("切换管理模式", mode), "upgrade": ("升级资料模板", upgrade), "organize": ("整理旧目录", plain("adopt", "--organize")),
    "open": ("打开文件夹", plain("open")), "tool": ("运行外部命令", tool), "history": ("操作历史", plain("history")), "undo": ("撤销指定操作", undo)}
LOOSE: dict[str, tuple[str, Flow]] = {"adopt": ("接管", adopt), "open": PROJECT["open"]}
GLOBAL: dict[str, tuple[str, Flow]] = {
    "new": ("新建项目", plain("new")), "adopt_many": ("批量接管", adopt_many), "check": ("检查全部项目", plain("check")),
    "summary": ("导出项目汇总", summary), "ledger": ("更新公司台账", ledger), "templates": ("批量升级资料模板", templates),
    "config": ("修改配置和模板", settings), "history": ("操作历史", plain("history")), "undo": ("撤销指定操作", undo)}


def actions(folder: str) -> dict[str, tuple[str, Flow]]:
    return GLOBAL if not folder else PROJECT if cli._managed(Path(folder)) else LOOSE
