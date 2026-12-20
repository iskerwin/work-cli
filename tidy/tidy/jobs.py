"""LaunchAgents 入口。隔离每一步，日志只写任务名和结果。"""
import os
import subprocess
import sys
from pathlib import Path

from . import config, external


def run(job, yes):
    cfg = config.load()
    if cfg.owner != "tidy":
        return 0
    daily = job == "daily"
    if daily and not yes:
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
        try:
            code = subprocess.run([*cmd, action, *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, env=env, timeout=1800).returncode
        except (OSError, subprocess.TimeoutExpired):
            code = 2
        print(f"{label} 退出码 {code}")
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
