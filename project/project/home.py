"""不带参数时的现状和下一步。只读上次检查留下的索引，不扫描项目文件夹，也不建任何文件；只给个数，不列项目名。"""
from __future__ import annotations

from datetime import datetime

from . import config, index
from .config import Config

SETUP = "project config --set 根目录=<放各公司文件夹的目录>"
NEW = "project new <城市_项目名> --company <公司> --mode 标准"


def counts(rows: list[index.Row]) -> dict[str, int]:
    return {"项目": len(rows), "进行中": len(index.view(rows, "进行中")), "待处理": len(index.view(rows, "待处理")), "未接管": sum(not r.managed for r in rows)}


def following(n: dict[str, int]) -> tuple[str, str]:
    """下一步 → (命令, 选择界面里的按键)。"""
    if not n["项目"]:
        return NEW, "^N 新建项目"
    if n["待处理"]:
        return "project list --view 待处理", "⇥ 切到「待处理」，↵ 选项目处理"
    if n["未接管"]:
        return "project adopt", "^G 更多 → 批量接管"
    return "project list --view 进行中", "↵ 选项目操作"


def summary(n: dict[str, int]) -> str:
    return f"{n['项目']} 个项目，进行中 {n['进行中']}，待处理 {n['待处理']}，未接管 {n['未接管']}"


def status(cfg: Config) -> dict:
    out: dict = {"根目录": str(cfg.root or ""), "已配置": bool(cfg.root and cfg.root.is_dir()), "项目": None, "上次检查": "", "下一步": SETUP}
    if not out["已配置"]:
        return out
    rows = index.saved(cfg)
    if rows is None:
        return out | {"下一步": "project check"}
    n = counts(rows)
    at = datetime.fromtimestamp((config.state_dir() / "index.sqlite").stat().st_mtime)
    return out | {"项目": n, "上次检查": f"{at:%Y-%m-%d %H:%M}", "下一步": following(n)[0]}


def text(s: dict) -> str:
    if not s["已配置"]:
        why = f"根目录不存在：{s['根目录']}" if s["根目录"] else "还没有设置根目录（放各公司文件夹的目录）"
        return f"现状    {why}\n下一步  {s['下一步']}\n        设好后运行 project check，再运行 project 进入选择界面"
    now = f"{summary(s['项目'])}（{s['上次检查']} 检查）" if s["项目"] else "还没有检查过，或还没有项目"
    more = "" if s["项目"] else f"\n        新建项目：{NEW}"
    return f"现状    {now}\n根目录  {s['根目录']}\n下一步  {s['下一步']}{more}"
