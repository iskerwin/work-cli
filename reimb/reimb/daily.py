"""The scheduled look at the sources, and the launchd job that runs it."""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
from pathlib import Path

from . import claims, config, store, work
from .base import CLAIM, month_of, sha, state_dir, today
from .claims import Answers, Work
from .home import load

LABEL = "com.iskerwin.reimb"
REMIND_DAY = 25


def notify(title: str, text: str) -> None:
    """A macOS notification; REIMB_NOTIFY names a file to write to instead."""
    if to := os.environ.get("REIMB_NOTIFY"):
        with open(to, "a", encoding="utf-8") as f:
            f.write(f"{title}｜{text}\n")
        return
    script = "on run a\ndisplay notification (item 2 of a) with title (item 1 of a)\nend run"
    subprocess.run(["osascript", "-e", script, title, text], capture_output=True, timeout=30, check=False)


def _told() -> dict:
    try:
        return json.loads((state_dir() / "told.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"files": [], "month": ""}


def _tell(told: dict) -> None:
    p = state_dir() / "told.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(told, ensure_ascii=False), encoding="utf-8")


def run() -> int:
    """remind: look only, and speak up once about each new invoice. auto: collect the sound ones. manual: nothing.
    From the 25th, once a month, what the month still lacks."""
    cfg = config.load()
    if cfg.mode == "manual" or cfg.reminder == "off":
        return 0
    home = cfg.need()
    told = _told()
    if cfg.mode == "auto":
        with store.lock(home):
            store.recover(home)
            st = load(cfg)
            found = work.scan(st, [])
            w = Work(st, store.Txn(home, "每天自动收票"), Answers())
            if not st.blocked:
                work.collect(w, found)
            if w.txn.steps:
                w.txn.commit(st.rec)
                print(f"收下 {len(w.lines)} 张")
                notify("报销", f"已收下 {len(w.lines)} 张发票，放在 待分配")
            st.reader.save()
        found = [f for f in found if f.kind in ("bad", "unseen") or st.blocked and f.kind in ("new", "format")]
    else:
        st = load(cfg)
        found = [f for f in work.scan(st, []) if f.kind in ("new", "format", "bad", "unseen")]
        st.reader.save()  # a cache of what was read, so tomorrow's look is quick
    ids = {sha(f"{f.id}|{f.kind}|{f.files[0][2]}".encode())[:16]: f for f in found}
    if fresh := [f for i, f in ids.items() if i not in told["files"]]:
        n = {k: sum(f.kind in kinds for f in fresh) for k, kinds in {"new": ("new", "format"), "bad": ("bad",), "unseen": ("unseen",)}.items()}
        parts = [say.format(n[k]) for k, say in (("new", "{} 张新发票，运行 reimb collect"), ("bad", "{} 张要你看，运行 reimb collect -n"),
                                                  ("unseen", "{} 张图片没识别成功，可能有漏掉的票，运行 reimb collect -n")) if n[k]]
        print("；".join(parts))
        notify("报销", "；".join(parts))
    if st.blocked and told.get("blocked") != st.blocked:
        print(st.blocked)
        notify("报销", st.blocked.splitlines()[0])
    told["blocked"] = st.blocked
    told["files"] = sorted(ids)
    if not st.blocked and (now := today()).day >= REMIND_DAY and told["month"] != (m := month_of(now)):
        lacks = ([] if m in st.claims else [f"{m} 报销表还没导入"]) + (work.gaps(st, st.quota_months(m)) if cfg.amount else [])
        lacks += [f"{claims.label(x, r)} 缺票" for x, c in sorted(st.claims.items()) for r in c["rows"] if r["state"] == "wait"]
        if lacks:
            print("\n".join(lacks))
            notify("报销", "；".join(lacks[:3]) + (f"；等 {len(lacks)} 项" if len(lacks) > 3 else ""))
        told["month"] = m
    _tell(told)
    return 0


# ── the job ──


def plist() -> Path:
    return Path.home() / f"Library/LaunchAgents/{LABEL}.plist"


def program() -> Path:
    return Path.home() / ".local/bin/reimb"


def ready() -> str:
    """Why the job can't be turned on yet; empty when it can. The earlier tool's daily run renames the same invoices,
    so while its reimb is the installed one, this job stays off."""
    p = program()
    if not p.exists():
        return "reimb 还没正式安装"
    if "/uv/tools/reimb/" not in str(p.resolve()):
        return "已安装的 reimb 还是旧工具，tidy daily 也还在处理发票"
    return ""


def content(at: str) -> bytes:
    log = str(Path.home() / "Library/Logs/reimb.log")
    h, m = map(int, at.split(":"))
    return plistlib.dumps({"Label": LABEL, "ProgramArguments": [str(program()), "_daily"], "ProcessType": "Background",
                           "StartCalendarInterval": {"Hour": h, "Minute": m}, "StandardOutPath": log, "StandardErrorPath": log})


def _launchctl(*args: str) -> int:
    return subprocess.run([os.environ.get("REIMB_LAUNCHCTL", "launchctl"), *args], capture_output=True, check=False).returncode


def install(at: str) -> None:
    """Load the job for `at`, replacing an earlier one; `off` removes it."""
    p, domain = plist(), f"gui/{os.getuid()}"
    if p.exists():
        _launchctl("bootout", f"{domain}/{LABEL}")
        p.unlink()
    if at == "off":
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content(at))
    if _launchctl("bootstrap", domain, str(p)):
        p.unlink()
        raise RuntimeError("launchctl 没有接受定时任务")
