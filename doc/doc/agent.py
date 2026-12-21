"""交给 Claude 或 Codex 的事：先用本地规则排出步骤，再列清楚会交出哪些文件和什么要求，确认后才打开。非终端里只给步骤和规则，从不启动模型。"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from . import DocError, archive, config, guide, library
from .config import Config

AGENT = {"claude": "Claude Code", "codex": "Codex"}
RULES = ("缺的信息一次问清，不编造单位、金额、日期、型号和条款。", "原文件不改，结果另存；数字和条款的改动逐条列出来给我确认。", "报价、底价、合同用 doc quote 和 doc contract 做，不自己另写公式。",
         "内部底价、进价、供应商和毛利不写进对外的文件。", "不发送、不上传任何文件；定稿用 doc finalize，它会先检查。")
STEPS = [
    (r"报价|工程量清单", "报价", ["doc quote new <标题> --from <清单> --project <项目>    按清单建内外两份", "doc quote show <编号>    看成本、毛利和提醒", "doc quote edit <编号> …    议价、改系数和安装费", "doc finalize <编号>    检查并出 Excel 和 PDF"]),
    (r"合同|协议", "合同", ["doc contract new <类型> --project <项目> --quote <报价编号>    按类型出草稿", "doc contract edit <编号> --fill 空=值    填条款里的空", "doc check <文件> --profile contract    分级检查", "doc finalize <编号>    检查并出 Word 和 PDF"]),
    (r"检查|审|核对|比较|对比", "检查", ["doc check <文件>    列出严重、重要和一般问题", "doc contract compare <原稿> <修订稿>    列出两稿差异"]),
    (r"排版|格式|字体|统一", "排版", ["doc check <文件>    先看有哪些问题", "doc check <文件> --fix    只修排版，另存副本"]),
    (r"验收", "验收", ["doc form <清单> --acceptance 设备    清单转验收单", "doc fill 竣工验收单    列出要填的空"]),
    (r"PDF|扫描|水印|合并|拆分", "PDF", ["doc convert <文件> --pdf <处理方式>    本地处理"]),
]


def steps(request: str, t: library.Template | None, files: list[Path]) -> list[str]:
    """规则排出来的本地步骤；多件事就分几段。"""
    out = []
    text = f"{t.name if t else ''} {request}"
    if "验收" in text and ("合同" in text or files):
        return [f"{k}：{v}" for k, v in guide.FLOWS["验收"][1][:3]]
    if "报价" in text and re.search("格式|规范|排版", text):
        return [f"{k}：{v}" for k, v in guide.FLOWS["规范"][1]]
    for rx, name, rows in STEPS:
        if re.search(rx, text, re.I):
            out += [f"{name}：{r}" for r in rows]
    if t and t.path and not out:
        out = [f"模板：doc show {t.name}    要填什么、依据是什么", f"模板：doc fill {t.name}    列出要填的空" if t.example else f"模板：doc use {t.name} <项目>    复制空白模板", "模板：doc finalize <文件> --kind <种类>    检查并定稿"]
    for f in files:
        if f.suffix.lower() in (".doc", ".xls"):
            out.insert(0, f"转换：doc convert {f.name} {f.stem}{f.suffix}x    旧格式先转换")
    return out or ["没有对应的本地步骤，需要模型处理"]


def brief(cfg: Config, request: str, t: library.Template | None, project: archive.Project | None, files: list[Path]) -> str:
    out = [f"做一份「{t.name}」：{request}" if t else request, "", "建议步骤", *[f"{n}. {s}" for n, s in enumerate(steps(request, t, files), 1)]]
    if project:
        out += ["", f"项目文件夹：{project.folder}（只读；{archive.INSIDE}/ 里的不要看，也不要引用）"]
    if files:
        out += ["", *[f"文件：{f}" for f in files]]
    if t:
        out += ["", f"模板「{t.name}」要填：{'；'.join(t.fill)}", f"依据：{t.basis}"]
    return "\n".join([*out, "", "规则", *[f"- {r}" for r in RULES]])


def guard(files: list[Path], allow: bool) -> list[Path]:
    """内部资料默认不交给外部模型。"""
    files = [f.expanduser().resolve() for f in files]
    if missing := [str(f) for f in files if not f.exists()]:
        raise DocError(f"找不到 {'、'.join(missing)}")
    inner = [f.name for f in files if archive.INSIDE in f.parts or re.search(r"底价|成本|进价", f.name)]
    if inner and not allow:
        raise DocError(f"{'、'.join(inner)} 是内部资料，会发给外部模型；确实要用就加 --allow-internal")
    return files


def launch(cfg: Config, agent: str, text: str) -> int:
    exe = shutil.which(agent)
    if not exe:
        raise DocError(f"找不到 {agent}，用 --agent 换一个")
    at = cfg.outputs() / f"{config.today()}-{agent}"
    at.mkdir(parents=True, exist_ok=True)
    print(f"{AGENT[agent]} · {at}")
    return subprocess.run([exe, text], cwd=at, check=False).returncode
