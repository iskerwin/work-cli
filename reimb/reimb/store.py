"""The records and the one way files change.

`<主目录>/.reimb/records.json` is the authority on what each invoice is used for; it stays with the files it describes.
A write is one transaction: every new file is prepared in a staging folder first, so all that is left is renames, which
are listed in journal.json before the first one. Replacing records.json is the commit: a run cut off before it is taken
back by the next write, one cut off after it only has its journal cleared. Nothing is overwritten or deleted; what a
change replaces goes to .reimb/撤下/<run>/.

After each commit the same text goes to .reimb/记录备份/, and its fingerprint to this Mac's state folder. Should
records.json be lost, a newest backup with that fingerprint is known to be the last word; any other is only a guess,
and what files can't tell (reserved, handed in, corrected) is then for the user to settle: see find()."""

from __future__ import annotations

import copy
import fcntl
import json
import os
import shutil
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .base import Stop, file_sha, now, sha, state_dir, tilde

META = ".reimb"
ASIDE = "撤下"
KEPT = "记录备份"
EMPTY = {"version": 1, "invoices": {}, "claims": {}, "packages": {}, "no_claims": {}, "log": []}
BACKUPS = 20


def records_path(home: Path) -> Path:
    return home / META / "records.json"


def journal_path(home: Path) -> Path:
    return home / META / "journal.json"


def read(home: Path) -> dict:
    p = records_path(home)
    if not p.exists():
        return copy.deepcopy(EMPTY)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if data["version"] != 1:
            raise Stop(f"{tilde(p)} 是更新的版本写的，这个 reimb 读不了")
        return {**copy.deepcopy(EMPTY), **data}
    except (ValueError, KeyError, TypeError) as e:
        raise Stop(f"记录读不了（{e}）：{tilde(p)}\n把它移开后运行 reimb folder recover，从 {META}/{KEPT}/ 恢复") from None


def backups(home: Path) -> list[Path]:
    return sorted((home / META / KEPT).glob("*.json"))


def _mark(home: Path) -> Path:
    """Where this Mac remembers the fingerprint of the home folder's last records."""
    return state_dir() / f"{sha(str(home.resolve()).encode())[:16]}.last"


def find(home: Path) -> tuple[dict, str]:
    """The records, and where they are from: "" records.json; "new" there never were any, as far as this shows;
    "backup" records.json is gone and this is surely its last content; "lost" gone, and nothing says what it held."""
    if records_path(home).exists():
        return read(home), ""
    kept, mark = backups(home), _mark(home)
    last = mark.read_text(encoding="utf-8").strip() if mark.exists() else ""
    if kept and last and file_sha(kept[-1]) == last:
        return load_backup(kept[-1]), "backup"
    return copy.deepcopy(EMPTY), "lost" if kept or last else "new"


def load_backup(p: Path) -> dict:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if data["version"] == 1 and isinstance(data["invoices"], dict):
            return {**copy.deepcopy(EMPTY), **data}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise Stop(f"这份备份读不了：{tilde(p)}")


def _remember(home: Path) -> None:
    """Keep what records.json holds now as the newest backup. Failing is not the run's failure: without the fingerprint
    the backup only counts as a guess."""
    p = records_path(home)
    try:
        if not p.exists():
            return
        text = p.read_text(encoding="utf-8")
        _write(home / META / KEPT / f"{json.loads(text)['log'][-1]['run']}.json", text)
        for extra in backups(home)[:-BACKUPS]:
            extra.unlink()
        _write(_mark(home), sha(text.encode()))
    except (OSError, ValueError, LookupError):
        pass


def forget(home: Path) -> None:
    """The records are put away on purpose (tools/unwind.py): the backups with them."""
    _mark(home).unlink(missing_ok=True)
    run = datetime.now().strftime("%Y%m%d-%H%M%S")
    for p in (records_path(home), home / META / KEPT):
        if p.exists():
            p.rename(home / META / f"{p.stem}.unwound-{run}{p.suffix}")


def _dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True)


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


@contextmanager
def lock(home: Path):
    """One writer at a time, from reading the records to the commit, the questions in between included."""
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    with (d / f"{sha(str(home.resolve()).encode())[:16]}.lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop("另一个 reimb 正在修改，等它结束再运行") from None
        yield


def rename(src: Path, dst: Path) -> None:
    """Move without overwriting; across volumes, copy and compare before the original goes."""
    if dst.exists():
        raise FileExistsError(f"目标已存在：{dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, dst)
    except OSError as e:
        if e.errno != 18:  # EXDEV
            raise
        part = dst.with_name(f".{dst.name}.part")
        shutil.copy2(src, part)
        if file_sha(part) != file_sha(src):
            part.unlink()
            raise OSError(f"复制后内容不一致：{src}") from None
        os.rename(part, dst)
        os.unlink(src)


def _back(moves: list[list[str]]) -> list[str]:
    """Undo the moves that happened, last first; what could not be put back."""
    stuck = []
    for a, b in reversed(moves):
        src, dst = Path(a), Path(b)
        part = dst.with_name(f".{dst.name}.part")
        part.unlink(missing_ok=True)
        if not dst.exists():
            continue
        if src.exists():  # copied across volumes, the original not yet gone
            if file_sha(src) == file_sha(dst):
                dst.unlink()
            else:
                stuck.append(b)
            continue
        try:
            src.parent.mkdir(parents=True, exist_ok=True)
            os.rename(dst, src)
        except OSError:
            stuck.append(b)
    return stuck


def _tidy_up(home: Path, moves: list[list[str]]) -> None:
    """Staging, and the folders a move emptied (only ones inside the home folder)."""
    shutil.rmtree(home / META / "staging", ignore_errors=True)
    for p in {Path(x).parent for m in moves for x in m}:
        while p != home and home in p.parents:
            if p.parent == home and p.name.lower() in ("inbox", "收件箱", "待分配", "可分配", "待提交", "模板"):
                break
            try:
                (p / ".DS_Store").unlink(missing_ok=True) if [c.name for c in p.iterdir()] == [".DS_Store"] else None
                p.rmdir()
            except OSError:
                break
            p = p.parent


def interrupted(home: Path) -> bool:
    return journal_path(home).exists()


def recover(home: Path) -> str:
    """Settle a run that was cut off; what was done, or empty. Call with the lock held."""
    j = journal_path(home)
    if not j.exists():
        return ""
    data = json.loads(j.read_text(encoding="utf-8"))
    p = records_path(home)
    done = p.exists() and sha(p.read_bytes()) == data["after"]
    if not done and (stuck := _back(data["moves"])):
        raise Stop("上次中断的操作没能全部还原，先处理这些文件：\n" + "\n".join(f"  {s}" for s in stuck))
    _tidy_up(home, data["moves"])
    _remember(home)
    j.unlink()
    return "" if done else f"上次的操作（{data['what']}）中途断了，已还原"


class Txn:
    """Changes being planned: renames and new files. Nothing is touched until commit()."""

    def __init__(self, home: Path, what: str):
        self.home, self.what = home, what
        self.run = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        self.steps: list[tuple[Path | Callable[[], bytes], Path]] = []
        self._coming: set[Path] = set()
        self.notes: list[str] = []  # for the log: why things moved

    def move(self, src: Path, dst: Path) -> Path:
        self.steps.append((src, dst))
        self._coming.add(dst)
        return dst

    def put(self, make: Callable[[], bytes], dst: Path) -> Path:
        self.steps.append((make, dst))
        self._coming.add(dst)
        return dst

    def aside(self, src: Path) -> Path:
        """Out of the way but kept."""
        return self.move(src, self.home / META / ASIDE / self.run / src.name)

    def stem(self, folder: Path, base: str, exts: list[str]) -> str:
        """`base`, or base_01, _02 …: the first that no file in `folder` has, whatever its extension."""
        have = {p.stem for p in self._coming if p.parent == folder}
        if folder.is_dir():
            have |= {p.stem for p in folder.iterdir()}
        n, s = 0, base
        while s in have:
            n += 1
            s = f"{base}_{n:02d}"
        return s

    def commit(self, rec: dict) -> None:
        home, staging = self.home, self.home / META / "staging"
        before = {src: (st.st_size, st.st_mtime_ns) for src, _ in self.steps if isinstance(src, Path) and src.exists() for st in [src.stat()]}
        moves: list[list[str]] = []
        shutil.rmtree(staging, ignore_errors=True)
        try:
            for i, (src, dst) in enumerate(self.steps):
                if not isinstance(src, Path):
                    staging.mkdir(parents=True, exist_ok=True)
                    made = staging / f"{i:04d}{dst.suffix}"
                    made.write_bytes(src())
                    src = made
                moves.append([str(src), str(dst)])
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        home_rel = lambda p: os.path.relpath(p, home) if home in Path(p).parents else p
        rec["log"].append({"run": self.run, "at": now(), "what": self.what, "notes": self.notes,
                           "moves": [[home_rel(a), home_rel(b)] for a, b in moves if f"/{META}/staging/" not in a]})
        text = _dump(rec)
        old = records_path(home)
        _write(journal_path(home), _dump({"run": self.run, "what": self.what, "after": sha(text.encode()), "moves": moves}))
        _mark(home).unlink(missing_ok=True)  # until the new backup is there, the old one is not the last word
        try:
            for a, b in moves:
                if (src := Path(a)) in before and before[src] != ((st := src.stat()).st_size, st.st_mtime_ns):
                    raise OSError(f"预览之后文件变了：{src}")
                rename(src, Path(b))
            _write(old, text)
        except Exception as e:
            rec["log"].pop()
            if stuck := _back(moves):
                raise Stop(f"{e}\n有文件没能还原，下次运行会再试：\n" + "\n".join(f"  {s}" for s in stuck)) from e
            _tidy_up(home, moves)
            _remember(home)
            journal_path(home).unlink(missing_ok=True)
            raise Stop(f"没有完成，已全部还原：{e}") from e
        _remember(home)
        journal_path(home).unlink()
        _tidy_up(home, moves)
