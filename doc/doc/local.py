"""目录内的本地文档操作。输出和模板版本共用 journal 的写入、确认和撤销。"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import asdict
from pathlib import Path

from . import DocError, checks, config, convert, forms, intake, journal, library
from .engine import fill_docx, restyle_docx
from .journal import Plan

DEFAULT = ("公司", "个人默认")
ALIAS = {"设备安装验收单": "设备验收单", "综合验收单": "验收单", "施工方案": "施工实施方案",
         "技术方案": "施工实施方案"}
SPECIAL = {"验收单", "设备验收单", "软件验收单", "工程验收单", "资料移交单"}


def context(a, cfg):
    company = getattr(a, "company", "") or ""
    project = getattr(a, "project", "") or ""
    for p in (Path.cwd(), *Path.cwd().parents):
        if p.parent.name == cfg.get("客户项目目录") and p.parent.parent.name:
            if not cfg.root or p.parent.parent.parent.resolve() == cfg.root.resolve():
                company = company or p.parent.parent.name
                project = project or p.name
            break
    return company or cfg.get("所属公司"), project


def canonical(name):
    name = ALIAS.get(name, name)
    return name if name in SPECIAL else library.get(name).name


def template(name, a, cfg):
    name = canonical(name)
    company, project = context(a, cfg)
    if override := getattr(a, "template_file", None):
        f = Path(override).expanduser()
        if not f.is_file():
            raise DocError(f"找不到样板 {f}")
        data, suffix = f.read_bytes(), f.suffix.lower()
        if suffix not in (".xlsx", ".docx"):
            raise DocError("样板请用 xlsx 或 docx")
        forms.check_template(name, data, suffix)
        return data, suffix, str(f.absolute())
    if getattr(a, "scope", None) or getattr(a, "owner", None):
        owners = [owner_of(a)]
    else:
        owners = [("项目", project), ("客户", getattr(a, "customer", "")), ("公司", company)]
    for scope, owner in [*owners, DEFAULT]:
        if owner and (n := library.meta(scope, owner, name)["当前"]):
            f = library.file_of(scope, owner, name)
            return f.read_bytes(), f.suffix, f"{scope} {owner} v{n}"
    if name in SPECIAL:
        return forms.blank(name), ".docx", "通用"
    t = library.get(name)
    if not t.path:
        raise DocError(f"{name} 没有空白模板，请先导入样板或 doc show {name}")
    if t.path.suffix == ".dotx":
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "copy.docx"
            fill_docx.Template(t.path).save(dest)
            return dest.read_bytes(), ".docx", "通用"
    return t.path.read_bytes(), t.path.suffix, "通用"


def owner_of(a):
    if bool(a.scope) != bool(a.owner):
        raise DocError("--scope 与 --owner 要同时指定")
    return (a.scope, a.owner) if a.scope else DEFAULT


def target(out, stem, suffix):
    if out:
        p = Path(out).expanduser().absolute()
        if p.is_dir() or out.endswith("/"):
            p /= stem + suffix
        elif p.suffix.lower() != suffix:
            raise DocError(f"请写 {suffix} 文件或目录（新目录末尾加 /）")
    else:
        p = Path.cwd() / (stem + suffix)
    if p.exists() or p.is_symlink():
        raise DocError(f"已存在 {p}，换个名称或用 -o 指定其他位置")
    return p


def add_output(plan, out, data, note):
    if any(s.path == str(out) for s in plan.steps):
        raise DocError(f"多份输出同名：{out}")
    plan.folder(out.parent)
    plan.write(out, data, note, seen=None)


def output(a, plan, paths, details=None, code=0):
    from .cli import finish
    res = finish(a, plan, code, {"文件": list(map(str, paths)), **(details or {})})
    if res in (0, 1) and not a.dry_run and getattr(a, "open", False) and len(paths) == 1:
        subprocess.run(["open", str(paths[0])], check=False)
    return res


def new(a, cfg):
    data, suffix, origin = template(a.template, a, cfg)
    _, project = context(a, cfg)
    name = canonical(a.template)
    stem = "_".join(filter(None, [project.split("_", 1)[-1], name]))
    if "/" in stem:
        raise DocError("项目请写名称，输出路径用 -o 指定")
    dest = target(a.out, stem, suffix)
    plan = Plan(f"新建 {name}", project)
    add_output(plan, dest, data, f"模板 {origin}")
    return output(a, plan, [dest], {"模板": origin})


def readout(a, values, lines, code=0):
    from .cli import dump
    if a.json:
        dump(values)
    else:
        for line in lines:
            print(line)
    return code


def schema(name):
    name = canonical(name)
    if name in SPECIAL:
        return {"模板": name, "格式": "docx", "明细": forms.ITEMS if name in ("验收单", "设备验收单", "软件验收单") else [],
                "条款": forms.TERMS, "留空": ["实收数量", "验收结果", "验收结论", "签字", "日期"]}
    t = library.get(name)
    sample = json.loads(t.sample.read_text()) if t.sample else {}
    return {"模板": name, "格式": t.path.suffix.lstrip(".").replace("dotx", "docx") if t.path else "",
            "填写": t.fill, "字段": list(sample), "样例": sample, "生成": t.made_by}


def inspect(a, cfg):
    from . import cli, describe
    if a.command == "capabilities":
        data = describe.commands(cli.parser()) | {"模板": [t.name for t in library.load() if t.path] + sorted(SPECIAL),
                    "规范": forms.TYPES, "提取": intake.TARGETS, "样式": library.STYLE, "模型入口": ["ask"]}
        return readout(a, data, [f"{k}  {'、'.join(data[k])}" for k in ("模板", "规范", "提取", "样式")])
    if a.command == "style":
        return readout(a, library.STYLE, [f"{k}  {v}" for k, v in library.STYLE.items()])
    if a.command == "info":
        f = Path(a.file).expanduser().absolute()
        for op in journal.operations():
            if op["status"] != "完成":
                continue
            for s in op["steps"]:
                if s["path"] == str(f) and s["kind"] == "write":
                    d = {"文件": str(f), "操作": op["title"], "历史": op["id"], "来源": s["note"],
                         "状态": "未变" if journal.file_hash(f) == s["after"] else "已改动或移走"}
                    return readout(a, d, [f"{k}  {v}" for k, v in d.items()])
        raise DocError("本机历史里没有这个输出文件")
    problems = []
    templates = [t for t in library.load() if t.path]
    for t in templates:
        if not t.path.is_file() or (t.sample and not t.sample.is_file()):
            problems.append(f"{t.name} 缺少资源")
    for row in library.private():
        if not Path(row["文件"]).is_file():
            problems.append(f"{row['模板']} 版本文件缺失")
    if cfg.root and not cfg.root.is_dir():
        problems.append("配置的项目根目录不存在")
    d = {"模板": len(templates) + len(SPECIAL), "目录": str(cfg.root or "未配置，仍可在当前目录操作"),
         **{app: "已安装" if Path(f"/Applications/Microsoft {app}.app").is_dir() else "未检测到" for app in ("Word", "Excel")},
         "OCR": "可检测到 Swift" if shutil.which("swiftc") else "未检测到 Swift",
         "联动": "、".join(x for x in ("project", "stock", "device") if shutil.which(x)) or "未安装（可选）",
         "异常": problems}
    return readout(a, d, [f"{k}  {v}" for k, v in d.items() if k != "异常"] + [f"! {m}" for m in problems], int(bool(problems)))


def maintenance(a, cfg):
    from . import cli
    name = canonical(a.name)
    scope, owner = owner_of(a)
    meta = library.meta(scope, owner, name)
    draft = library._home(scope, owner, name) / "编辑"
    if a.action == "history":
        return readout(a, meta, [f"v{i}  {v['日期']}  {v['说明']}" + ("  当前" if i == meta["当前"] else "")
                                 for i, v in enumerate(meta["版本"], 1)] or ["暂无自定义版本"])
    if a.action == "reset":
        if not meta["当前"]:
            raise DocError("当前未启用自定义版本")
        plan = Plan(f"停用 {name} 自定义模板（历史版本保留）")
        meta["当前"] = 0
        plan.write(draft.parent / "模板.json", json.dumps(meta, ensure_ascii=False, indent=1))
        return cli.finish(a, plan)
    raw, suffix, origin = template(name, a, cfg)
    file = draft / (name + suffix)
    if a.action == "edit":
        plan = Plan(f"编辑 {name} 样板副本")
        if not file.exists():
            add_output(plan, file, raw, origin)
        else:
            plan.notes.append(f"继续编辑 {file}")
        if not a.json and not a.dry_run:
            print(f"副本  {file}")
        return output(a, plan, [file])
    src = Path(a.file).expanduser() if a.file else file
    if src.is_file():
        if src.suffix.lower() != suffix:
            raise DocError(f"模板格式应为 {suffix}")
        raw = src.read_bytes()
    elif a.action == "save" or a.file:
        raise DocError(f"没有 {src}，先运行 doc template edit {name}")
    forms.check_template(name, raw, suffix)
    if a.action == "check":
        return readout(a, {"模板": name, "结构": "通过"}, [f"✓ {name} 结构通过，打印效果请用 Office 核对"])
    n = len(meta["版本"]) + 1
    at = draft.parent / f"v{n}{suffix}"
    plan = Plan(f"保存 {owner} {name} 第 {n} 版")
    note = "按原样保存，请确认没有客户数据、签字或印章"
    if src == file:
        plan.move(file, at, note)
    else:
        add_output(plan, at, raw, note)
    meta["版本"].append({"文件": at.name, "日期": config.today().isoformat(), "说明": a.note or "",
                          "变量": library.variables(raw, suffix)})
    meta["当前"] = n
    plan.write(at.parent / "模板.json", json.dumps(meta, ensure_ascii=False, indent=1))
    return cli.finish(a, plan)


def rows_text(rows):
    def display(v):
        return "、".join(v) if isinstance(v, list) else str(v)
    return ["  ".join(f"{k} {display(v)}" for k, v in r.items() if v != "") for r in rows]


def extract(a, cfg):
    from .cli import pairs
    src = intake.read([Path(x).expanduser() for x in [a.file, *a.attach]], a.sheet, pairs(a.map, "--map"))
    rows = src.select(a.kind)
    warnings = src.冲突 + src.异常
    data = {"类型": a.kind, "结果": rows, "异常": warnings}
    if not rows:
        raise DocError(f"没有提取到{a.kind}，请核对正文和附件" + "、".join(warnings))
    if not a.out:
        return readout(a, data, rows_text(rows) + [f"! {x}" for x in warnings], int(bool(warnings)))
    dest = target(a.out, f"{Path(a.file).stem}_{a.kind}", ".xlsx")
    plan = Plan(f"提取{a.kind} {len(rows)} 项")
    plan.notes.extend(warnings)
    add_output(plan, dest, forms.simple(rows, a.kind), a.file)
    return output(a, plan, [dest], data, int(bool(warnings)))


def compare(a, cfg):
    left, right = [intake.read([Path(f).expanduser()]) for f in (a.before, a.after)]
    rows = intake.compare(left, right)
    issues = left.冲突 + left.异常 + right.冲突 + right.异常
    diff = [r for r in rows if r["状态"] != "一致"]
    data = {"明细": rows, "差异": len(diff), "异常": issues}
    return readout(a, data, [f"核对  {len(rows)} 项，差异 {len(diff)} 项", *rows_text(diff),
                             *(f"! {x}" for x in issues)], int(bool(diff or issues)))


def export(a, cfg):
    from .cli import save_new
    source = Path(a.file).expanduser().absolute()
    out = target(a.out, source.stem, ".pdf")
    convert.check(source, out)
    found = checks.run(source, outgoing=True)
    if errors := checks.blocking(found):
        raise DocError("暂不导出：" + "、".join(errors))
    return save_new(a, "导出 PDF", out, lambda dest: convert.office(source, dest), [str(x) for x in found])


def format_one(a, cfg, f, plan):
    from .cli import pairs
    paths = []
    if not f.is_file():
        raise DocError(f"没有 {f}")
    origin = str(f.absolute())
    if a.kind in ("施工方案", "技术方案") or a.keep_layout:
        suffix = f.suffix.lower()
        if a.keep_layout:
            data, _, notes = checks.fix(f)
            plan.notes.extend(notes)
        else:
            if suffix != ".docx":
                raise DocError("方案排版请使用 docx")
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / "版式.docx"
                restyle_docx.restyle(f, dest)
                data = dest.read_bytes()
        if a.style:
            if suffix != ".docx":
                raise DocError("--style 仅支持 Word 文档")
            data = library.restyle(data, a.style)
        dest = target(a.out, f.stem + "_规范版", suffix)
        add_output(plan, dest, data, origin)
        return [dest], {}
    src = intake.read([f, *(Path(p).expanduser() for p in a.attach)], a.sheet, pairs(a.map, "--map"), a.kind == "报价单")
    if a.kind == "报价单":
        src.冲突.extend(m for m in src.异常 if "数量 × 单价" in m)
    if src.冲突:
        raise DocError("；".join(src.冲突))
    company, project = context(a, cfg)
    project = project.split("_", 1)[-1] or src.信息.get("项目名称", {}).get("值", "")
    if a.kind == "验收资料":
        kinds = ["验收单"]
        if src.明细:
            kinds.append("设备验收单")
        if src.select("交付"):
            kinds.append("资料移交单")
        if src.select("培训"):
            kinds.append("培训验收单")
    else:
        kinds = [a.kind]
    for kind in kinds:
        if kind in ("培训验收单", "竣工验收单") and not a.template_file:
            raw, suffix, version = None, ".docx", "合同核对表"
        else:
            raw, suffix, version = template(kind, a, cfg)
        if kind in forms.ACCEPT:
            if suffix != ".docx":
                raise DocError("验收模板要用 docx")
            data = forms.acceptance(kind, src, raw)
            if a.style:
                data = library.restyle(data, a.style)
            src.异常.append("请核对合同原文、实际数量与签收结果，候选条款不代表已验收")
        else:
            if suffix != ".xlsx":
                raise DocError("请指定 xlsx 样板")
            if a.style:
                raise DocError("Excel 格式用 --template 指定样板")
            data = forms.workbook(kind, src, company, project, a.tax, raw if version != "通用" else None)
        dest = target(a.out, f"{f.stem}_{kind}", suffix)
        add_output(plan, dest, data, f"{origin} · {version} · 明细 {len(src.明细)} 项 · 条款 {len(src.条款)} 条")
        paths.append(dest)
    src.异常 = list(dict.fromkeys(src.异常))
    plan.notes += [*src.映射, *src.异常]
    return paths, asdict(src)


def format_files(a, cfg):
    from .cli import agree, declined, finish, idle
    if a.pdf and not a.yes and not idle(a):
        if not agree(a, "用 Office 转换并写入所选文件和 PDF（不覆盖）"):
            return declined(a)
        a.yes = True
    if (len(a.files) > 1 or a.kind == "验收资料") and a.out and not (a.out.endswith("/") or Path(a.out).expanduser().is_dir()):
        raise DocError("批量输出请用 -o 指定目录")
    if len(a.files) > 1 and a.attach:
        raise DocError("带附件时只指定一份合同")
    plans, data, errors = [], [], []
    for value in a.files:
        f = Path(value).expanduser()
        if f.name.startswith("~$"):
            continue
        plan = Plan(f"规范 {a.kind} · {f.name}")
        try:
            paths, report = format_one(a, cfg, f, plan)
            if a.pdf:
                for dest in paths:
                    pdf = dest.with_suffix(".pdf")
                    if pdf.exists():
                        raise DocError(f"已存在 {pdf}")
                    raw = next(s.data for s in plan.steps if s.path == str(dest))
                    if not idle(a):
                        with tempfile.TemporaryDirectory() as temp:
                            test = Path(temp) / dest.name
                            test.write_bytes(raw)
                            if bad := checks.blocking(checks.run(test, outgoing=True)):
                                raise DocError("暂不导出：" + "、".join(bad))
                        add_output(plan, pdf, convert.office_bytes(raw, dest.suffix, ".pdf"), str(dest))
                    else:
                        plan.notes.append(f"另存 PDF {pdf}")
            if a.pdf:
                paths += [p.with_suffix(".pdf") for p in paths]
            plans.append(plan)
            data.append({"来源": value, "文件": list(map(str, paths)), **report})
        except (DocError, OSError, ValueError, zipfile.BadZipFile) as exc:
            errors.append(f"{value}：{exc}")
    if not plans:
        raise DocError("；".join(errors) or "没有可用文件")
    if errors:
        plans[0].notes.extend(f"跳过 {e}" for e in errors)
    return finish(a, plans, int(bool(errors)), {"结果": data, "失败": errors})
