"""Put every file reimb moved back where it was, newest first: for going back to the earlier tool.

    uv run tools/unwind.py <主目录> [--go]

Only moves are undone. What reimb made itself (报销表, ZIPs, files taken out of a ZIP) stays where it is; the records
and their backups are kept aside as .reimb/*.unwound-<time>."""

import json
import sys
from pathlib import Path

from reimb import store


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--go"]
    if len(args) != 1:
        print(__doc__)
        return 2
    home, go = Path(args[0]).expanduser().resolve(), "--go" in sys.argv
    with store.lock(home):
        store.recover(home)
        rec, origin = store.find(home)
        if origin == "lost":
            print("记录不见了，不知道移动过什么；先 reimb folder recover")
            return 1
        at = lambda p: Path(p) if p.startswith("/") else home / p
        moves = [(at(b), at(a)) for run in reversed(rec["log"]) for a, b in reversed(run["moves"])]
        stuck = 0
        for now, before in moves:
            if not go:
                print(f"{now} → {before}")
            elif not now.exists() or before.exists():
                stuck += 1
                print(f"! 没放回：{now}（{'不在了' if not now.exists() else '原处已有文件'}）")
            else:
                store.rename(now, before)
        if go and moves:
            store.forget(home)
    print(f"{'放回' if go else '要放回'} {len(moves) - stuck} 个" + ("" if go else "；执行加 --go"))
    return 1 if stuck else 0


if __name__ == "__main__":
    raise SystemExit(main())
