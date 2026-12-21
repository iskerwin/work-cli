"""deck：做 PPT 和课件。

  deck new [需求]                       在 PPT 工作区启动 agent（ppt-master），产物在 ~/Outputs/ppt
  deck harvest <任务文件夹> --to <目录>  把做好的 PPT 和素材收进 Work
  deck build <课程>                     构建交互培训课件"""

from __future__ import annotations

import argparse
import json
import io
from contextlib import redirect_stderr, redirect_stdout
import zipfile
from . import usage
import subprocess
import sys
import time
from pathlib import Path

from . import commands, common
from .core import confirm, hint
from .core.completion import DIR, TEXT, arg, files
from .core.describe import task
from .guide import RUNS, undo_line
from . import planner
from . import harvest

SUMMARY = "做 PPT、收进 Work、构建课件"
COURSES = Path.home() / "Developer/immersive-decks"


@task(group="演示与培训", how="run", run="deck new", keywords=["做PPT", "PPT", "演示", "幻灯片", "汇报", "方案 PPT", "ppt-master"],
      note="和 ai-ppt 相同；第一个词写 claude、codex 或 grok 就直接用它，后面的参数原样传入")
def cmd_new(a: argparse.Namespace) -> int:
    """Hand over to ai-ppt (~/.config/shell/functions/ai.zsh), which knows the PPT workspace and the agents."""
    if a.source:
        src = a.source.expanduser()
        out = (a.out or Path(f"{src.stem}_副本.pptx")).expanduser()
        if out.is_dir():
            out /= f"{src.stem}_副本.pptx"
        if a.words or src.suffix.lower() != ".pptx" or out.suffix.lower() != ".pptx":
            print("用 deck new --from 模板.pptx -o 成品.pptx 复制可编辑文稿", file=sys.stderr)
            return 2
        try:
            with zipfile.ZipFile(src) as z:
                if "ppt/presentation.xml" not in z.namelist() or z.testzip():
                    raise ValueError("文稿结构不完整")
            if out.exists() or out.is_symlink():
                raise ValueError(f"已存在 {out}，请更换名称")
            a.details = {"来源": str(src), "目标": str(out)}
            print(f"新建  {src} → {out}（保留全部内容和备注）")
            if confirm.go(a):
                content = src.read_bytes()
                out.parent.mkdir(parents=True, exist_ok=True)
                with out.open("xb") as dest:
                    dest.write(content)
                a.executed = True
            return 0
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            print(f"无法复制文稿：{e}", file=sys.stderr)
            return 2
    if a.out or a.yes or a.dry_run or a.json:
        print("复制文稿请用 --from 指定 pptx", file=sys.stderr)
        return 2
    if not a.words:
        print("本机  deck new --from 模板.pptx -o 汇报.pptx -n")
        print("起草  deck new codex 制作汇报")
        return 0
    functions = Path.home() / ".config/shell/functions.zsh"
    if not functions.is_file():
        print(f"deck new：找不到 {functions}", file=sys.stderr)
        return 1
    return subprocess.call(["zsh", "-c", 'source "$0" && ai-ppt "$@"', str(functions), *a.words])


@task(group="文件整理",
      how="run",
      run="deck harvest <Outputs 任务文件夹> --to <成品文件夹>",
      keywords=["收PPT", "ppt-master", "归档", "素材", "彩页", "项目库", "harvest"],
      note="先列出要放进 Work 的文件和要你决定的事，并起草项目库改动（不改页面）；问一句再复制进 Work，deck undo <编号> 撤销")
def cmd_harvest(a: argparse.Namespace) -> int:
    """What a finished ppt-master deck leaves for Work (files, questions, a 项目库 draft); once confirmed, put it there."""
    target = Path(a.target).expanduser().resolve()
    if not target.is_dir():
        print(f"deck harvest：{target} 不是 Outputs 里的任务文件夹", file=sys.stderr)
        return 2
    found = harvest.editions(target)
    if a.project:
        found = [e for e in found if a.project == e.project.name] or [e for e in found if a.project in e.project.name]
    if not found:
        print("deck harvest：没有找到导出过 PPT 的 ppt-master 项目" + (f"（名字含 {a.project}）" if a.project else ""), file=sys.stderr)
        return 1
    if len(found) > 1:
        labels = [f"{e.project.name}　{e.title}　{time.strftime('%m-%d %H:%M', time.localtime(e.export.stat().st_mtime))}" for e in found]
        print("deck harvest：用 --project 指定版别：\n  " + "\n  ".join(labels), file=sys.stderr)
        return 2
    edition = found[0]
    if not a.to:
        print("deck harvest：用 --to 指定成品放的文件夹，例如 …/05_宣传推广/安防", file=sys.stderr)
        return 2
    dest = Path(a.to).expanduser().resolve()
    company = harvest.company_of(dest)
    if company is None:
        print(f"deck harvest：{dest} 不在某家公司（名称｜Code）的文件夹里", file=sys.stderr)
        return 2
    h = harvest.build(edition, target, dest, a.topic or dest.name)
    print(f"《{edition.title}》（{edition.project.name}）：放进 Work {len(h.items)} 个，已在 Work {len(h.present)} 个，要你决定 {len(h.asks)} 个")
    for i in h.items:
        print(f"  {i.reason}：{i.src.name} → {i.dst}")
    for src, q in h.asks:
        print(f"  ? {src.name}：{q}")
    a.details = {"版本": edition.project.name, "成品": [{"来源": str(i.src), "目标": str(i.dst)} for i in h.items],
                 "待核": [{"来源": str(src), "原因": q} for src, q in h.asks], "模型": a.model}
    if not h.items or not confirm.go(a, f"放进 Work（{len(h.items)} 个，起草模型 {a.model}）"):
        return 0
    out = common.output_dir(common.output_base(), "tidy-harvest")
    plan = harvest.write(out, h)
    (out / "task").write_text(f"{target}\t{edition.project}", encoding="utf-8")
    if a.model != "none":
        try:
            draft = harvest.write_draft(out, edition, harvest.draft(edition, target, company, a.model))
            print(f"项目库改动草稿：{draft}")
        except Exception as e:  # the file plan stands without the draft
            print(f"项目库草稿没生成（{planner.MODELS.get(a.model, a.model)}）：{e}", file=sys.stderr)
    log = planner.new_log(out)
    items = harvest.read(plan)
    RUNS.remember(log, "演示文稿")
    skipped = harvest.apply(items, log)
    a.executed = True
    latest = RUNS.latest()
    a.details["记录"] = latest.id if latest and latest.log == log else ""
    for p, why in skipped:
        print(f"  {why}：{p}", file=sys.stderr)
    for problem in refresh_kb([i.dst for i in items]):
        print(f"  项目库：{problem}", file=sys.stderr)
    harvest.record(target, edition.project, log)
    print(f"✓ 放进 Work {len(items) - len(skipped)} 个" + (f"，跳过 {len(skipped)}" if skipped else "") + f"。{undo_line()}")
    return 1 if skipped else 0


def refresh_kb(paths):
    if any(any(c.glob("00_*项目库")) for c in {harvest.company_of(p) for p in paths} if c):
        return ["运行 kb refresh 核对索引和链接"]
    return []


@task(group="演示与培训", how="run", run="deck history")
def history(a):
    if a.json:
        print(json.dumps([{"编号": r.id, "时间": r.when.isoformat(), "范围": r.region} for r in RUNS.recent()], ensure_ascii=False))
        return 0
    for run in RUNS.recent():
        print(run.label())
    return 0


@task(group="演示与培训", how="run", run="deck undo <编号>")
def undo(a):
    run = RUNS.find(a.id)
    if not run:
        print("没有唯一匹配的归档记录，请用 deck history 查看", file=sys.stderr)
        return 1
    a.details = {"编号": run.id}
    print(f"撤销  {run.label()}")
    if not confirm.go(a, f"撤销 {run.label()}"):
        return 0
    skipped = common.undo(run.log)
    a.executed = True
    for path, why in skipped:
        print(f"{path}：{why}")
    return int(bool(skipped))


def courses() -> list[str]:
    return sorted(p.parent.name for p in COURSES.glob("decks/*/deck.json"))


@task(group="演示与培训", how="run", run="deck build <课程>", keywords=["课件", "培训课件", "消防物联网", "学习手册"],
      note="在线版 decks.iskerwin.com，推送 immersive-decks 的 main 自动部署")
def cmd_build(a: argparse.Namespace) -> int:
    if a.course not in courses():
        print(f"deck build：没有课程「{a.course}」，可选：{'、'.join(courses())}", file=sys.stderr)
        return 2
    print(f"课程  {a.course}    输出  {a.out or '默认成品目录'}")
    if not confirm.go(a, "构建课件"):
        return 0
    out = a.out.expanduser().resolve() if a.out else common.output_dir(common.output_base().parent / "immersive-decks", a.course)
    a.details = {"课程": a.course, "目录": str(out)}
    a.executed = True
    result = subprocess.run(["uv", "run", "--directory", str(COURSES), "tools/build.py", a.course, "--out", str(out)], capture_output=a.json, text=True)
    if a.json:
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
    return result.returncode


@task(group="演示与培训", how="run", run="deck help")
@task(group="演示与培训", how="run", run="deck capabilities")
@task(group="演示与培训", how="run", run="deck doctor")
def cmd_help(a):
    return usage.render(a, {"version": 1, "commands": commands.trees()})


def archive_ids():
    return [r.id for r in RUNS.recent()]


def build(p: hint.Parser) -> None:
    """The arguments of `deck`, into `p`."""
    p.groups = [("PPT", ["new", "harvest"]), ("课件", ["build"]), ("记录", ["history", "undo"])]
    p.groups.append(("使用说明", list(usage.COMMANDS)))
    sub = p.add_subparsers(dest="cmd")
    for key, description in usage.COMMANDS.items():
        page = sub.add_parser(key, help=description)
        page.examples = tuple(line.split(" ", 2)[-1] if len(line.split()) > 2 else "" for line in usage.EXAMPLES[key])
        if key == "help":
            arg(page, "topic", nargs="*", metavar="任务", complete={"zsh": "((" + " ".join(f"{k}\\:{v}" for k, v in usage.TOPICS.items()) + "))"}, help="任务、关键词或命令")
        page.add_argument("--json", action="store_true", help="输出 JSON")
        hint.does(page, "read")
        page.set_defaults(func=cmd_help)

    n = sub.add_parser("new", help="复制 PPT 样板（不带 --from 时交给 AI）")
    n.examples = ("--from 模板.pptx -o 汇报.pptx -n", "codex 制作汇报")
    arg(n, "--from", dest="source", metavar="样板", type=Path, complete=files("pptx"), help="复制已有演示文稿（本机处理）")
    arg(n, "-o", "--out", metavar="文件", type=Path, complete=files("pptx"), help="指定副本位置（默认当前目录）")
    confirm.add_flags(n)
    arg(n, "words", nargs=argparse.REMAINDER, metavar="需求", complete=TEXT, help="指定交给 AI 的需求（省略时显示用法）")
    hint.does(n, "model", "new")
    n.set_defaults(func=cmd_new)
    hv = sub.add_parser("harvest", help="把做好的 PPT 和素材收进 Work")
    hv.description = "从 Outputs 复制成品和素材，保留原件。升版时将目标目录里的旧文件移入旧版本目录。"
    arg(hv, "target", metavar="任务文件夹", complete=DIR, help="Outputs 中的演示文稿任务目录")
    arg(hv, "--to", required=True, metavar="成品文件夹", complete=DIR, help="指定存放演示文稿的目录")
    arg(hv, "--topic", metavar="素材目录名", complete=TEXT, help="指定素材子目录名（默认使用成品目录名）")
    arg(hv, "--project", metavar="项目目录名", complete=TEXT, help="按项目目录名选择演示文稿版本")
    hv.add_argument("--model", metavar="模型", choices=[*planner.MODELS, "none"], default="none",
                    help="指定起草模型（codex 用 OpenAI，claude 用 Anthropic，ollama 用本机，none 跳过（默认））")
    confirm.add_flags(hv)
    hint.does(hv, "new", "move", "model", undo=True)
    hv.set_defaults(func=cmd_harvest)
    b = sub.add_parser("build", help="构建交互培训课件")
    b.description = "生成网页课件、手机阅读版和学习手册 PDF。"
    arg(b, "course", metavar="课程", complete=TEXT, pick=courses, help="课程目录名")
    arg(b, "--out", metavar="目录", type=Path, complete=DIR, help="输出目录（默认在 ~/Outputs/immersive-decks 下新建）")
    confirm.add_flags(b)
    hint.does(b, "new")
    b.set_defaults(func=cmd_build)
    h = sub.add_parser("history", help="查看归档记录")
    h.add_argument("--json", action="store_true", help="输出 JSON")
    hint.does(h, "read")
    h.set_defaults(func=history)
    u = sub.add_parser("undo", help="撤销归档，保留后来修改的文件")
    arg(u, "id", metavar="编号", complete=TEXT, pick=archive_ids, help="指定归档编号")
    confirm.add_flags(u)
    hint.does(u, "move")
    u.set_defaults(func=undo)
    for c in (n, b, hv, u):
        c.add_argument("--json", action="store_true", help="输出 JSON（本地命令）")


def main(argv: list[str]) -> int:
    if not argv:
        print(usage.overview())
        return 0
    p = commands.parser()
    a = p.parse_args(argv)
    if not getattr(a, "json", False) or a.cmd in usage.COMMANDS or a.cmd == "history":
        return a.func(a) if a.cmd else hint.show(p)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = a.func(a)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            code = 2
    print(json.dumps({"退出码": code, "已执行": getattr(a, "executed", False), "输出": out.getvalue().splitlines(),
                      "提示": err.getvalue().splitlines(), **getattr(a, "details", {})}, ensure_ascii=False))
    return code
