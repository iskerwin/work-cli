"""选择界面：有 zsh 和够新的 fzf 就用 tui.zsh（zsh-ui 外观），否则用编号菜单。动作都走 cli 的同一套命令。"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from . import ProjectError, cli, config, flows, home, index, journal
from .config import Config

SCRIPT = Path(__file__).with_name("tui.zsh")
FILTERS = {"公司": "company", "城市": "city", "状态": "status", "类别": "category"}


def fzf_ready() -> bool:
    if not shutil.which("zsh") or not shutil.which("fzf"):
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_DEFAULT")}
    out = subprocess.run(["fzf", "--version"], capture_output=True, text=True, env=env, check=False).stdout
    m = re.match(r"(\d+)\.(\d+)", out)
    return bool(m) and (int(m[1]), int(m[2])) >= (0, 58)


def run(cfg: Config) -> int:
    cfg.need_root()
    if not fzf_ready():
        return menu(cfg)
    with tempfile.TemporaryDirectory(prefix="project-tui-") as state:
        env = os.environ | {"PROJECT_PYTHON": sys.executable, "PROJECT_TUI_STATE": state, "PROJECT_ROOT": str(cfg.root)}
        # ^C 会同时发给整组进程：这里接住不管，界面和动作各自处理。不用 SIG_IGN，它会传给子进程
        old = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            return subprocess.run(["zsh", "-f", str(SCRIPT)], env=env, check=False).returncode
        finally:
            signal.signal(signal.SIGINT, old)


# ── 给 tui.zsh 调用的：python -m project _tui <动作> ──────────────

def _state(name: str, default: str = "") -> str:
    try:
        return (Path(os.environ["PROJECT_TUI_STATE"]) / name).read_text(encoding="utf-8").strip() or default
    except FileNotFoundError:
        return default


def _save(name: str, value: str) -> None:
    (Path(os.environ["PROJECT_TUI_STATE"]) / name).write_text(value, encoding="utf-8")


def _rows(cfg: Config) -> list[index.Row]:
    rows, _ = index.scan(cfg)
    _save("pending", str(len(index.view(rows, "待处理"))))
    _save("now", now(rows))
    return index.view(rows, _state("view", "全部"), **{v: _state(v) for v in FILTERS.values()})


def now(rows: list[index.Row]) -> str:
    """列表上方的两行：现状和按哪个键做下一步。"""
    n = home.counts(rows)
    return f"{home.summary(n)}\n下一步  {home.following(n)[1]}"


def line(r: index.Row) -> str:
    mark = f"\033[33m{len(r.issues):>3}\033[0m" if r.issues else "   "
    color = {"未接管": 90, "实施中": 32, "待验收": 36, "待实施": 34}.get(r.status, 39)
    return f"{r.folder}\t{mark}  {cli.pad(r.name, 40)} \033[{color}m{cli.pad(r.status, 8)}\033[0m \033[90m{r.company}  {r.fields.get('项目类别') or ''}\033[0m"


def preview(cfg: Config, folder: str) -> str:
    return cli.show_folder(cfg, Path(folder), preview=True)


def select_project(cfg: Config) -> str:
    """只选择要查看的项目，不进入操作菜单。"""
    rows = cli.candidates(cfg, "show")
    if not rows:
        raise ProjectError("没有可查看的项目，运行 project adopt 查看未接管的文件夹")
    if not fzf_ready():
        labels = {label: key for key, label in rows}
        return labels.get(cli.choose("选择项目", list(labels)), "")
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_DEFAULT")}
    env.update(PROJECT_ROOT=str(cfg.root), UI_COLOR="always")
    preview_cmd = shlex.join([sys.executable, "-P", "-m", "project", "_tui", "detail"]) + " {1}"
    result = subprocess.run(["fzf", "--delimiter=\t", "--with-nth=2..", "--prompt=选择项目 › ",
                             "--header=输入项目或公司筛选  Tab / ↑↓ 选择  回车查看  Esc 取消",
                             "--bind=tab:down,btab:up", "--cycle",
                             "--layout=reverse", "--height=85%", "--border", "--preview", preview_cmd,
                             "--preview-window=right,55%,wrap,<100(down,55%,wrap)"],
                            input="".join(f"{key}\t{label}\n" for key, label in rows),
                            text=True, stdout=subprocess.PIPE, env=env, check=False)
    if result.returncode not in (0, 1, 130):
        raise ProjectError("项目选择器启动失败，请用 project show 加项目名查看")
    return result.stdout.partition("\t")[0] if not result.returncode else ""


def helper(argv: list[str]) -> int:
    cfg, (what, *rest) = config.load(), argv
    if what == "rows":
        for r in _rows(cfg):
            print(line(r))
    elif what == "detail":
        print(preview(cfg, str(cli.locate(cfg, rest[0]))))
    elif what == "preview":
        print(preview(cfg, rest[0]) if rest and rest[0] else "没有符合条件的项目")
    elif what == "view":
        at = (index.VIEWS.index(_state("view", "全部")) + int(rest[0])) % len(index.VIEWS)
        _save("view", index.VIEWS[at])
    elif what == "filter":
        rows, _ = index.scan(cfg)
        if not rest:  # 供 fzf 选择：键\t值
            print("\t清除筛选")
            for name, key in FILTERS.items():
                got = {r.company if key == "company" else r.status if key == "status" else r.fields.get({"city": "城市", "category": "项目类别"}[key]) for r in rows}
                for v in sorted(str(x) for x in got if x):
                    print(f"{key}\t{name}：{v}\t{v}")
        elif not rest[0]:
            for key in FILTERS.values():
                _save(key, "")
        else:
            _save(rest[0], rest[1])
    elif what == "actions":
        for k, (label, _) in flows.actions(rest[0]).items():
            print(f"{k}\t{label}")
    elif what == "act":
        return act(cfg, rest[0], rest[1] if len(rest) > 1 else "")
    return 0


def act(cfg: Config, what: str, folder: str) -> int:
    """执行一个动作；^C 只取消这个动作。"""
    journal.scope(cfg.root)
    try:
        table = flows.actions(folder)
        if what not in table:
            raise ProjectError("这个文件夹还没有接管，先选「接管」" if table is flows.LOOSE else f"没有动作 {what}")
        return table[what][1](cfg, folder)
    except (KeyboardInterrupt, EOFError):
        print("\n已取消")
        return 130
    except ProjectError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2


# ── 没有 fzf 时的编号菜单 ─────────────────────────────

def menu(cfg: Config) -> int:
    view, query, want = "全部", "", {}
    while True:
        every, _ = index.scan(cfg)
        rows = index.view(every, view, query, **want)
        n = home.counts(every)
        print(f"\n{home.summary(n)}\n下一步  {home.following(n)[0]}")
        print(f"\n{view}{f'  搜索：{query}' if query else ''}{'  ' + '、'.join(want.values()) if any(want.values()) else ''}"
              f"  ·  待处理 {len(index.view(every, "待处理"))}")
        for n, r in enumerate(rows, 1):
            print(f"{n:>3}  {cli.pad(r.name, 40)} {cli.pad(r.status, 8)} {r.company}{f'  待处理 {len(r.issues)}' if r.issues else ''}")
        got = cli.ask("编号选项目，v 视图，/ 搜索，f 筛选，n 新建，g 更多，u 撤销，q 退出")
        if got in ("q", ""):
            return 0
        if got == "v":
            view = cli.choose("视图", list(index.VIEWS)) or view
        elif got.startswith("/"):
            query = got[1:].strip() or cli.ask("搜索，留空清除")
        elif got == "f":
            name = cli.choose("按什么筛选", list(FILTERS))
            want = {FILTERS[name]: cli.ask(f"{name}，留空清除")} if name else {}
        elif got in ("n", "u"):
            act(cfg, "new" if got == "n" else "undo", "")
        elif got.isdigit() and 1 <= int(got) <= len(rows):
            pick(cfg, str(rows[int(got) - 1].folder))
        elif got == "g":
            pick(cfg, "")


def pick(cfg: Config, folder: str) -> None:
    table = flows.actions(folder)
    what = cli.choose(Path(folder).name or "更多", [label for label, _ in table.values()])
    if what:
        act(cfg, next(k for k, (label, _) in table.items() if label == what), folder)
