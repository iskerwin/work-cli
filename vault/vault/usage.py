"""共用的只读用法查询。修改后从仓库根目录用 uv run --no-project tools/sync_usage.py 同步到独立安装包。"""
# @internal
import json
import shutil


from .recipes import FLOWS, OPTIONAL, TOOL, inspect


COMMANDS = {"help": "按任务或命令查步骤", "capabilities": "列出可用命令和流程", "doctor": "检查命令和配套程序"}
EXAMPLES = {"help": [f"{TOOL} help {next(iter(FLOWS))}"], "capabilities": [f"{TOOL} capabilities --json"], "doctor": [f"{TOOL} doctor"]}
TOPICS = {name: row[0] for name, row in FLOWS.items()}


def overview():
    return "\n".join([*(f"{name}  {TOOL} help {name}    {desc}" for name, desc in TOPICS.items()),
                      f"命令  {TOOL} -h    参数  {TOOL} <命令> -h"])


def register(sub, parents):
    for key, desc in COMMANDS.items():
        p = sub.add_parser(key, add_help=False, parents=parents, help=desc, description=desc)
        if TOOL in ("project", "device"):
            p.epilog = "示例\n  " + EXAMPLES[key][0]
        if key == "help":
            p.add_argument("topic", nargs="*", metavar="任务", help="任务、关键词或命令（" + "、".join(TOPICS) + "）")


def render(a, catalog):
    cmd = getattr(a, "command", None) or a.cmd
    query = " ".join(getattr(a, "topic", [])).strip()
    commands = catalog["commands"]
    if cmd == "doctor":
        optional = {k: bool(shutil.which(k)) for k in OPTIONAL}
        facts = inspect(a)
        data = {"工具": TOOL, "命令": len(commands) - 1, "可选": optional, "本机": facts}
        text = [f"命令  {len(commands)-1} 项，参数解析正常",
                *(f"{k}  {v}" for k, v in facts.items()),
                *(f"可选  {k}  {'已安装' if found else '未安装'}（{OPTIONAL[k]}）" for k, found in optional.items())]
    elif cmd == "capabilities":
        data = {**catalog, "流程": FLOWS}
        text = [*(f"{c['path']}  {c['desc']}" for c in commands[1:]), "", overview()]
    elif not query:
        data, text = {"流程": TOPICS}, [overview()]
    else:
        match = next((c for c in commands if c["path"] == f"{TOOL} {query}"), None)
        topic = next((k for k, (title, _, _) in FLOWS.items() if query == k or query in title), None)
        if match:
            data, text = match, [match["help"].rstrip()]
        elif topic:
            title, steps, result = FLOWS[topic]
            data = {"任务": title, "步骤": steps, "结果": result}
            text = [title, "", *(f"{label}  {TOOL} {line}" for label, line in steps), "", f"结果  {result}"]
            if any(" -n" in line for _, line in steps):
                text.append("执行  先看预览，核对后把 -n 换成 -y。示例名称和编号请换成实际值。")
        else:
            hits = [c for c in commands[1:] if query.lower() in (c["path"] + " " + c["desc"]).lower()]
            data = {"匹配": hits} if hits else {"错误": f"没有找到「{query}」，用 {TOOL} help 查看任务"}
            text = [f"{c['path']}  {c['desc']}" for c in hits] or [data["错误"]]
    print(json.dumps(data, ensure_ascii=False) if getattr(a, "json", False) else "\n".join(text))
    return 2 if "错误" in data else 0
