"""The weekly health check: loose files, pending questions, each region's problems (secrets in plain files are the 密钥 region's), the last
Time Machine backup, and how the main folders grew. Names, sizes and dates only: no file is opened, and an
iCloud file that is not downloaded stays that way (its logical size comes from stat)."""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import layout, config, store

HOME = Path.home()
STATE = Path(os.environ.get("XDG_STATE_HOME", HOME / ".local/state")) / "tidy/health.json"
TIME_MACHINE = Path("/Library/Preferences/com.apple.TimeMachine.plist")
# The folders whose growth is tracked
SIZES = {"Work": Path(os.environ.get("TIDY_WORK") or config.icloud() / "Work"), "Documents": HOME / "Documents", "Pictures": config.icloud() / "Pictures",
         "Music": config.icloud() / "Music", "Downloads": HOME / "Downloads"}
BACKUP_OLD_DAYS = 7


@dataclass
class Health:
    strays: list[str] = field(default_factory=list)  # entries tidy.toml doesn't register, where it registers children
    inbox: int = 0  # entries in Downloads / Desktop
    pending: int = 0  # filing suggestions and questions not handled yet
    backup: str = ""  # ISO time of the last Time Machine backup, "" when unknown
    sizes: dict[str, int] = field(default_factory=dict)  # logical bytes per folder
    backup_problem: str = ""  # why `backup` is unknown: it could not be read, or there is none
    free: int = 0  # free bytes on the start-up disk
    when: str = ""
    regions: dict[str, int] = field(default_factory=dict)  # problems each region manager's check found


def logical_size(root: Path) -> int:
    total = 0
    for d, _, files in os.walk(root):
        for f in files:
            try:
                total += os.lstat(os.path.join(d, f)).st_size
            except OSError:
                pass
    return total


UNREADABLE = "读不到备份记录，运行它的程序可能没有「完全磁盘访问权限」"


def last_backup(plist: Path | None = None) -> datetime | None:
    """The newest snapshot Time Machine recorded for any destination; readable with the disk unplugged. None when
    there is none; OSError when the record can't be read (a job launchd runs needs Full Disk Access for it)."""
    try:
        data = plistlib.loads((plist or TIME_MACHINE).read_bytes())
    except FileNotFoundError:
        return None
    except (plistlib.InvalidFileException, ValueError) as e:
        raise OSError(f"备份记录的格式不认识：{e}") from e
    dates = [d for dest in data.get("Destinations", []) for d in dest.get("SnapshotDates", []) if isinstance(d, datetime)]
    if not dates:
        return None
    newest = max(dates)
    return newest if newest.tzinfo else newest.replace(tzinfo=UTC)


def measure(pending: int) -> Health:
    lay = layout.load()
    tree = layout.check_tree(lay)
    strays = [f"{f.where}：{f.text.removeprefix('没有登记：')}" for f in tree if f.text.startswith("没有登记")]
    inbox = sum(int(m.group(1)) for f in tree if f.level == "info" and (m := re.search(r"(\d+) 项", f.text)))
    try:
        backup, problem = last_backup(), ""
    except OSError:
        backup, problem = None, UNREADABLE
    if not backup and not problem:
        problem = "还没有 Time Machine 备份"
    return Health(
        strays=strays, inbox=inbox, pending=pending,
        backup=backup.astimezone().isoformat(timespec="minutes") if backup else "", backup_problem=problem,
        sizes={name: logical_size(p) for name, p in SIZES.items() if p.is_dir()},
        free=shutil.disk_usage("/").free,
        when=datetime.now().isoformat(timespec="minutes"),
        regions={"目录": sum(f.level == "error" for f in tree)},
    )


def load_last(state: Path | None = None) -> Health | None:
    try:
        return Health(**json.loads(store.get("health") or (state or STATE).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def save(h: Health) -> None:
    with store.write() as con:
        store.put(con, "health", json.dumps(asdict(h), ensure_ascii=False))


def gb(n: int) -> str:
    return f"{n / 1e9:.1f}G"


def signed(n: int) -> str:
    return ("+" if n >= 0 else "−") + gb(abs(n))


def backup_age(h: Health, now: datetime | None = None) -> str:
    if not h.backup:
        return "读不到" if h.backup_problem == UNREADABLE else "没有" if h.backup_problem else "不知道"
    days = ((now or datetime.now().astimezone()) - datetime.fromisoformat(h.backup)).days
    return "今天" if days <= 0 else f"{days} 天前"


def report(h: Health, before: Health | None, now: datetime | None = None) -> tuple[str, list[str]]:
    """The notification line, and the details for the terminal (paths only there, never in the notification)."""
    growth = ""
    if before and before.sizes:
        changed = {k: h.sizes[k] - before.sizes.get(k, 0) for k in h.sizes}
        big = max(changed, key=lambda k: abs(changed[k]), default="")
        if big and abs(changed[big]) >= 100e6:
            growth = f"，{big} {signed(changed[big])}"
    regions = "".join(f"，{k} {n}" for k, n in h.regions.items() if n)
    line = (f"散落 {len(h.strays)}，收件箱 {h.inbox}，待处理 {h.pending}{regions}，"
            f"备份 {backup_age(h, now)}{growth}，剩余 {gb(h.free)}")
    details = [f"散落：{s}" for s in h.strays]
    details += [f"{k}：{n} 个问题，运行 tidy check 查看" for k, n in h.regions.items() if n]
    details.append(f"最近一次 Time Machine 备份：{h.backup or h.backup_problem or '读不到'}")
    for k, v in h.sizes.items():
        delta = f"（{signed(v - before.sizes[k])}，自 {before.when[:10]}）" if before and k in before.sizes else ""
        details.append(f"{k}：{gb(v)}{delta}")
    details.append(f"启动盘剩余：{gb(h.free)}" + (f"（{signed(h.free - before.free)}）" if before else ""))
    return line, details


def worrying(h: Health, now: datetime | None = None) -> bool:
    """Something to act on: a stray, a region's problem (a secret in a plain file among them), or no backup for a week."""
    if h.strays or any(h.regions.values()):
        return True
    if not h.backup:
        return True
    return ((now or datetime.now().astimezone()) - datetime.fromisoformat(h.backup)).days >= BACKUP_OLD_DAYS
