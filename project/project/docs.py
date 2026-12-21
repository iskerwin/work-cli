"""把项目资料带进 doc 的模板：问 doc 有哪些空，对得上的填好，其余留给人。只用 doc 的公开命令 list 和 fill。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import ProjectError, external
from .config import Config
from .model import Project
from .overview import day


@dataclass
class Form:
    name: str
    fields: list[str]
    columns: list[str]  # Word 清单的列名
    sheet: bool  # Excel 模板


def templates(cfg: Config) -> list[str]:
    """doc list 里的模板名（第一栏是分类）。"""
    root = cfg.need_root()
    code, out = external.capture(cfg, root, "doc", ["list"])
    if code:
        raise ProjectError(f"doc list 出错：{out.strip()[:300]}")
    names = []
    for line in out.strip().split("\n\n")[0].splitlines():
        names += re.split(r"\s{2,}", line.strip())[1:]
    return names


def form(cfg: Config, name: str) -> Form:
    root = cfg.need_root()
    if name.startswith("-"):
        raise ProjectError(f"模板名「{name}」不对")
    code, out = external.capture(cfg, root, "doc", ["fill", name])
    if out.lstrip().startswith("{"):
        try:
            return Form(name, list(json.loads(out)), [], True)
        except ValueError:
            pass
    rows = [re.split(r"\s{2,}", line.strip(), maxsplit=1) for line in out.splitlines() if line.strip()]
    fields = [r[1] for r in rows if len(r) == 2 and r[0] in ("填", "选一项", "表单")]
    if code or not fields:
        raise ProjectError(f"「{name}」不能按数据填：{out.strip()[:300]}\n"
                           "改为复制空白模板：project open <项目> --tool doc -- use <模板> <项目文件夹>")
    columns = next((r[1].split("、") for r in rows if len(r) == 2 and r[0] == "表格列"), [])
    return Form(name, fields, columns, False)


def _cn(v: object) -> str:
    d = day(v)
    return f"{d.year}年{d.month}月{d.day}日" if d else ""


def carry(p: Project, f: Form, side: str) -> dict[str, object]:
    """项目字段 → 模板里对得上的空。side：我方是合同的甲方还是乙方。"""
    def get(k: str) -> str:
        return str(p.get(k) or "")

    ours, theirs = get("所属公司"), get("客户")
    other = "甲方" if side == "乙方" else "乙方"
    amount, start, end = p.get("合同金额"), _cn(p.get("计划开始")), _cn(p.get("计划结束"))
    today = date.today()
    known = {
        "标题": f"{get('项目名称')}{f.name}", "合同名称": f"{get('项目名称')}{f.name}",
        **dict.fromkeys(("项目", "项目名称", "工程名称"), get("项目名称")),
        **dict.fromkeys(("客户", "建设单位", "接收单位", f"{other}名称"), theirs),
        **dict.fromkeys(("报价单位", "编制单位", "施工单位", "培训单位", f"{side}名称"), ours),
        f"{other}联系人及电话": " ".join(x for x in (get("联系人"), get("电话")) if x),
        **dict.fromkeys(("项目地点", "工程地点"), get("地址")),
        **dict.fromkeys(("项目经理", "项目负责人"), get("项目经理")),
        "合同总价（小写）": f"{amount:,.2f}" if isinstance(amount, (int, float)) else "",
        "签订日期": _cn(p.get("签约日期")), "开工日期": start, "竣工日期": _cn(p.get("实际竣工")),
        "计划工期": f"{start}至{end}" if start and end else "",
        **dict.fromkeys(("报价日期", "编制日期"), str(today) if f.sheet else _cn(today)),
    }
    out: dict[str, object] = {k: v for k in f.fields if (v := known.get(k))}
    devices = p.items("设备清单")
    if devices and {"名称", "数量"} <= set(f.columns):
        source = {"名称": "名称", "规格型号": "型号", "型号": "型号", "单位": "单位", "数量": "数量", "安装位置": "安装位置", "备注": "备注"}
        out["表格"] = [[str(n) if c == "序号" else str(i.get(source.get(c, "")) or "") for c in f.columns] for n, i in enumerate(devices, 1)]
    elif devices and f.name == "设备清单" and "明细" in f.fields:  # 名称 品牌 型号 技术参数 单位 数量 安装位置 备注
        out["明细"] = [[str(i.get("名称") or ""), "", str(i.get("型号") or ""), "", str(i.get("单位") or ""), i.get("数量"),
                      str(i.get("安装位置") or ""), str(i.get("备注") or "")] for i in devices]
    return out


def given(f: Form, values: dict[str, str]) -> dict[str, str]:
    if unknown := [k for k in values if k not in f.fields]:
        raise ProjectError(f"「{f.name}」里没有这些空：{'、'.join(unknown)}；可填：{'、'.join(f.fields)}")
    return values


def target(f: Form, folder: Path) -> Path:
    return folder / f"{f.name}{'.xlsx' if f.sheet else '.docx'}"


def fill(cfg: Config, f: Form, values: dict[str, object], tmp: Path) -> tuple[Path, list[str], int, str]:
    """在 tmp 里生成；返回 (文件, 命令, 退出码, 输出)。还有空没填时 doc 的退出码是 1，文件照样生成。"""
    data, out = tmp / "值.json", target(f, tmp)
    data.write_text(json.dumps(values, ensure_ascii=False, default=str), encoding="utf-8")
    args = ["fill", f.name, str(out), "--values", str(data)]
    if external.offers(cfg, "doc", "fill", "--yes"):  # 到这里用户已经确认过；旧版 doc fill 没有 -y，写了会报错
        args.append("-y")
    code, text = external.capture(cfg, tmp, "doc", args)
    if code == 3 and not out.is_file():
        raise ProjectError(f"doc 没有执行「{f.name}」（它要确认）：{text.strip()[:500]}")
    if not out.is_file():
        raise ProjectError(f"doc 没有生成「{f.name}」：{text.strip()[:500]}")
    return out, ["doc", *args], code, text
