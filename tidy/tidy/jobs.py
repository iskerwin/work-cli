"""LaunchAgents 入口。隔离每一步，日志写任务名和结果；某步失败时再附上它最后几行报错，停用时写明原因。"""
import os
import subprocess
import sys
from pathlib import Path

from . import config, external


TAIL = 5  # 失败时日志里留几行报错
WIDTH = 300


def tail(text: str) -> list[str]:
    """报错的最后几行，主目录写成 ~，太长的截断。"""
    home = str(Path.home())
    lines = [line.rstrip().replace(home, "~") for line in (text or "").splitlines() if line.strip()]
    return [line if len(line) <= WIDTH else line[:WIDTH] + "…" for line in lines[-TAIL:]]


def run(job, yes):
    cfg = config.load()
    if cfg.owner != "tidy":
        print(f"tidy {job} 没有运行：配置 [jobs] owner = \"{cfg.owner}\"，启用请改成 \"tidy\"（{tail(str(config.config_file()))[0]}）")
        return 0
    daily = job == "daily"
    if daily and not yes:
        print("tidy daily 没有运行：定时改名要加 -y")
        return 2
    commands = [("tidy", job, *(["-y"] if daily else []))]
    if daily:
        commands.extend([("device", "daily"), ("kb", "daily")])
    else:
        commands.extend((name, "check") for name in ("tidy", "project", "device", "kb", "vault", "reimb"))
    failures = []
    base = Path.home() / ".local/bin"
    env = os.environ | {"TIDY_SCHEDULED": "1"}
    env["PATH"] = str(base) + os.pathsep + env.get("PATH", os.defpath)
    work = cfg.scopes.get("work")
    for tool, action, *args in commands:
        label = f"{tool} {action}"
        if tool == "tidy":
            cmd = [sys.executable, "-m", "tidy.cli"]
        else:
            exe = base / tool
            if not exe.is_file():
                print(f"{label} 未安装，跳过")
                continue
            cmd = [str(exe)]
        if tool == "vault":
            args += [str(s.path) for name, s in cfg.scopes.items()
                     if name in ("work", "documents", "downloads", "desktop") and s.path.is_dir()]
            if not args:
                continue
        if tool in ("project", "device") and action == "check":
            if work is None:
                continue
            args += ["--root", str(work.path)]
        why = []
        try:
            done = subprocess.run([*cmd, action, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  errors="replace", env=env, timeout=1800)
            code = done.returncode
            if code:
                why = tail(done.stderr) or tail(done.stdout)
        except subprocess.TimeoutExpired:
            code, why = 2, ["超过 30 分钟没有结束，已停止"]
        except OSError as e:
            code, why = 2, tail(f"{e.strerror or type(e).__name__}：{e.filename or ''}")
        print(f"{label} 退出码 {code}")
        for line in why:
            print(f"  {line}")
        if code:
            failures.append(label)
    if not daily:
        from . import health
        from .cli import open_asks

        h = health.measure(len(open_asks(config.load())))
        line, _ = health.report(h, health.load_last())
        health.save(h)
        if health.worrying(h):
            external.notify(line)
    if failures:
        external.notify("请检查 " + "、".join(failures))
    return int(bool(failures))
