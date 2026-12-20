"""Shared run history, status and undo."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import common
STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "deck"
@dataclass(frozen=True)
class Run:
    when: datetime
    region: str
    log: Path

    @property
    def id(self) -> str:
        return run_id(self.log)

    def label(self) -> str:
        return f"{self.region} {self.when:%m-%d %H:%M}（{self.id}）"


def run_id(log: Path) -> str:
    """A short name for a run, for `deck undo <编号>`."""
    import hashlib

    return hashlib.sha1(str(log).encode()).hexdigest()[:6]


def has_work(log: Path) -> bool:
    """The run changed something (a log is empty when every op was skipped)."""
    return log.exists() and (log.stat().st_size > 0 or common.in_flight(log).exists())


class Runs:
    """Deck archives, newest last. Missing logs are never treated as undoable."""

    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> list[Run]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                out.append(Run(datetime.fromisoformat(parts[0]), parts[1], Path(parts[2])))
        return out

    def _write(self, runs: list[Run]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text("".join(f"{r.when.isoformat(timespec='seconds')}\t{r.region}\t{r.log}\n" for r in runs), encoding="utf-8")
        os.replace(tmp, self.path)


    def remember(self, log: Path, region: str):
        log.parent.mkdir(parents=True, exist_ok=True)
        log.touch()
        self._write([*self._read(), Run(datetime.now(), region, log)])
        self.just = log


    def recent(self) -> list[Run]:
        """The runs that can still be undone, newest first."""
        return [r for r in reversed(self._read()) if has_work(r.log) and not common.undone(r.log).exists()]

    def lost(self) -> list[Run]:
        """The runs that can't be undone because their log was deleted, newest first."""
        return [r for r in reversed(self._read()) if not r.log.exists()]

    def find(self, key: str) -> Run | None:
        """The run numbered `key` (the start of a number will do); None when there is none, or it fits several."""
        hits = [r for r in self.recent() if len(key) >= 4 and r.id.startswith(key)]
        return hits[0] if len(hits) == 1 else None

    def latest(self) -> Run | None:
        """The newest run that can still be undone."""
        return next(iter(self.recent()), None)


RUNS = Runs(STATE / "runs.tsv")

def undo_line(note: str = "") -> str:
    """「撤销：deck undo <编号>」 for the run this process just recorded; nothing when it wrote nothing to undo
    (never the number of an earlier run)."""
    log = getattr(RUNS, "just", None)
    if not log or not has_work(log) or common.undone(log).exists():
        return ""
    return f"撤销：deck undo {run_id(log)}{note}"
