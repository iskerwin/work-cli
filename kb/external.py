"""只读查询其他工具：先看它的 --describe-commands 里有没有要用的命令和选项，没有就说明原因，不猜接口。

结果只显示，不写进索引和笔记。要有公司才查，返回的内容再按公司核对一遍。"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from . import KbError
from .config import Config, Scope, stricter
from .store import norm

TIMEOUT = 60
# 工具 → [(看什么, 命令, 要有的选项, 参数, 至少的级别)]；{q} 内容、{c} 公司。参数里没有 {q} 的由 kb 在结果里筛
CALLS = {
    "stock": [("库存", "stock list", ("--json", "--owner"), ["list", "库存", "{q}", "--owner", "{c}", "--json"], "机密"),
              ("价格和供应商", "stock show", ("--json",), ["show", "{q}", "--json"], "机密")],
    "device": [("设备和安装位置", "device list", ("--json",), ["list", "--json"], "内部")],
    "project": [("项目", "project list", ("--json", "--company"), ["list", "{q}", "--company", "{c}", "--json"], "内部")],
    "doc": [("文档档案", "doc list", ("--json", "--company", "--archive"), ["list", "{q}", "--archive", "--company", "{c}", "--json"], "机密")],
}


def _run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT, check=False, stdin=subprocess.DEVNULL,
                          env={k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"} | {"NO_COLOR": "1"})


def probe(cfg: Config, tool: str) -> tuple[list[str], dict]:
    """→ (命令, {命令路径: 选项})；用不了时抛 KbError 说明原因。"""
    command = [os.path.expanduser(x) for x in shlex.split(str(cfg["外部命令"].get(tool) or ""))]
    if not command or not shutil.which(command[0]):
        raise KbError(f"本机没有 {tool} 命令")
    try:
        done = _run([*command, "--describe-commands"])
        tree = json.loads(done.stdout)["commands"]
        return command, {c["path"]: {o["flag"] for o in c["options"]} for c in tree}
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        raise KbError(f"{tool} 没有给出命令说明（--describe-commands），不能确认接口") from None


def query(cfg: Config, scope: Scope, tool: str, text: str) -> list[dict]:
    """每个查询一条 {工具, 内容, 结果 | 说明}。"""
    if text.startswith("-"):
        raise KbError("要查的内容不能以 - 开头")
    out = []
    if len(scope.companies) != 1:
        return [{"工具": tool, "内容": "", "说明": "要先用 --company 指定一家公司，免得混进别家的资料"}]
    company = scope.companies[0]
    try:
        command, tree = probe(cfg, tool)
    except KbError as e:
        return [{"工具": tool, "内容": "", "说明": str(e)}]
    for what, path, need, args, level in CALLS[tool]:
        row = {"工具": tool, "内容": what}
        out.append(row)
        if stricter(level, scope.level) != scope.level:
            row["说明"] = f"属于{level}内容，加 --level {level} 再查"
            continue
        if lack := [f for f in need if f not in tree.get(path, set())]:
            row["说明"] = f"本机的 {tool} 没有公开 {path} {' '.join(lack)}，可能是旧版"
            continue
        try:
            data = _json(command, [a.format(q=text, c=company) for a in args])
            if path == "stock show":
                data = _prices(command, data, company)
        except KbError as e:
            row["说明"] = f"{tool}：{e}"
            continue
        rows = [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
        good = [r for r in rows if _mine(r, scope, company)]
        row["结果"] = good if "{q}" in args else [r for r in good if all(norm(w) in norm(" ".join(map(str, r.values()))) for w in text.split())]
        if len(good) < len(rows):
            row["说明"] = "有的结果不能确认属于这家公司，没有显示"
    return out


def _json(command: list[str], args: list[str]):
    try:
        done = _run([*command, *args])
        data = json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired):
        raise KbError("没有响应") from None
    except ValueError:
        raise KbError(f"没有查到，或没有返回结果（退出码 {done.returncode}）") from None
    if done.returncode or (isinstance(data, dict) and "错误" in data):
        raise KbError(f"没有查到（退出码 {done.returncode}）")  # 原话里可能带着别家的名称，不转述
    return data


def _prices(command: list[str], item: dict, company: str) -> list[dict]:
    """stock 的价格记录不带公司：按来源单号对到采购单，取采购公司。对不上的（如供应商报价）交给 _mine 去掉。"""
    owner = {r.get("单号"): r.get("采购公司") for r in _json(command, ["list", "采购", "--json"]) if isinstance(r, dict)}
    return [r | {"公司": owner.get(r.get("来源"), "")} for r in (item.get("价格") if isinstance(item, dict) else None) or []]


def _mine(row: dict, scope: Scope, company: str) -> bool:
    """能证明属于这家公司才显示：有公司字段就比对，否则看项目路径。"""
    for k in ("公司", "所有者", "所属公司", "采购公司"):
        if row.get(k):
            return str(row[k]) == company
    folders = [x.folder for x in scope.libraries if x.company == company and x.folder]
    for k in ("文件夹", "项目"):
        if str(row.get(k) or "").startswith("/"):
            at = Path(row[k])
            return any(at.is_relative_to(f) for f in folders) if folders else company in at.parts
    return False
