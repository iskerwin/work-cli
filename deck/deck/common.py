"""Helpers shared by the tools: name comparison, renames, undo logs, output folders and notifications."""
from __future__ import annotations

import os
import unicodedata
from datetime import date
from pathlib import Path


def name_key(name: str) -> str:
    """Names compare the way APFS does: Unicode-normalised and case-insensitive."""
    return unicodedata.normalize("NFC", name).casefold()


def width(text: str) -> int:
    """Columns the text takes in a terminal: wide (CJK) characters count two."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def rename(src: Path, dst: Path) -> None:
    """Rename, going through a temporary name when only case or normalisation changes. Every rename a tool makes
    goes through here and is journaled (core.state), so one that is not was made by hand. It never replaces a
    file: a taken `dst` (os.rename would overwrite it silently) raises FileExistsError."""
    if dst.exists() and not os.path.samefile(src, dst):
        raise FileExistsError(f"已有同名文件，不覆盖：{dst}")
    if name_key(src.name) == name_key(dst.name) and src.parent == dst.parent:
        tmp = src.with_name(src.name + ".deck-tmp")
        os.rename(src, tmp)
        os.rename(tmp, dst)
    else:
        os.rename(src, dst)


def undo(log: Path) -> list[tuple[Path, str]]:
    """Reverse an apply from its `log.tsv` (kind, src, dst per line), newest first; return what was skipped."""
    skipped: list[tuple[Path, str]] = []
    lines = [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines() if line]
    lines += interrupted(log, lines)
    for kind, src, dst in reversed(lines):
        s, t = Path(src), Path(dst)
        if kind == "create":  # a file a tool wrote (src holds its size:mtime then); one edited since is kept
            if not t.exists():
                skipped.append((t, "已不在"))
            elif t.is_symlink() or stamp(t) != src:
                skipped.append((t, "生成后改过，保留"))
            else:
                t.unlink()
        elif kind == "mkdir":
            try:
                t.rmdir()
            except OSError:
                skipped.append((t, "文件夹不为空，保留"))
        elif kind == "rmdir":  # a folder a tool took away once empty: back first, so what was in it can return
            t.mkdir(exist_ok=True)
        elif not t.exists():
            skipped.append((t, "已不在"))
        elif s.exists() and not os.path.samefile(s, t):
            skipped.append((s, "原位置已有文件"))
        else:
            rename(t, s)
    undone(log).touch()
    in_flight(log).unlink(missing_ok=True)
    return skipped


def in_flight(log: Path) -> Path:
    """Beside a log while it is being written: the op being done right now (core.ops), left behind by a crash."""
    return log.with_name(log.stem + ".doing")


def interrupted(log: Path, done: list[list[str]]) -> list[list[str]]:
    """The op a crash cut off, when it did happen but was not logged; nothing otherwise."""
    try:
        op = in_flight(log).read_text(encoding="utf-8").rstrip("\n").split("\t")
    except OSError:
        return []
    if len(op) != 3 or (done and done[-1] == op):
        return []
    kind, src, dst = op[0], Path(op[1]), Path(op[2])
    if kind in ("move", "rename"):
        half = src.with_name(src.name + ".deck-tmp")  # a rename that only changes case goes through this name
        if not os.path.lexists(src) and half.exists():
            os.rename(half, src)
            return []
        return [op] if not os.path.lexists(src) and dst.exists() else []
    return [op] if dst.exists() else []


def stamp(p: Path) -> str:
    """Size and modification time: whether a file is still as a tool wrote it."""
    st = p.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def created(path: Path, log: Path) -> None:
    """Note in `log` that a tool wrote the new file `path`, so undo can delete it while it is unchanged."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(f"create\t{stamp(path)}\t{path}\n")


def output_base() -> Path:
    """Where the reports and other results for you go (`TIDY_OUTPUT` in tests). Nothing here is needed to undo a
    run: ~/Outputs may be emptied at any time."""
    return Path(os.environ.get("TIDY_OUTPUT", Path.home() / "Outputs/_general"))


def runs_base() -> Path:
    """Where each run keeps what undoing it or carrying it out later needs: its log, the files it replaced, its plan."""
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "deck/runs"


def run_dir(task: str) -> Path:
    """A new folder for one run, under `runs_base`."""
    return output_dir(runs_base(), task)


def run_folders(task: str) -> list[Path]:
    """The folders of runs of `task`, in no order; also those that older versions kept in ~/Outputs."""
    return [d for base in (runs_base(), output_base()) for d in base.glob(f"*-{task}*") if d.is_dir()]


def undone(log: Path) -> Path:
    """The mark `undo` leaves beside a log, so records that point at the run (project deliver's) can drop it."""
    return log.with_name(log.stem + ".undone")


def output_dir(base: Path, task: str) -> Path:
    """A new `<base>/<YYYY-MM-DD>-<task>[-N]/` folder."""
    stem = f"{date.today():%Y-%m-%d}-{task}"
    out, n = base / stem, 2
    while out.exists():
        out, n = base / f"{stem}-{n}", n + 1
    out.mkdir(parents=True)
    return out
