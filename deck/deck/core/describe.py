"""`deck --describe`: what this tool can do, one JSON object a line, for `can` (and through it cf) to read. Each
task is declared with @task on the function that does it, so the list cannot drift from the code:

    @task(group="演示与培训", how="run", run="deck new", keywords=["PPT"])
    def main(argv=None): ...

Fields: group (required), task (derived from the parser for run, otherwise required); how: guide (a guided tool), run (a command to fill in), agent (hand it to an
agent: run starts it, skill is the skill it uses), auto (a launchd job, named by job); run (required but for
auto); keywords (other words that find it); where (a folder under Work/); then (the next step); note. Each line
also carries source, the function's file and line."""

from __future__ import annotations

import importlib
import inspect
import json
import re
from collections.abc import Callable
from pathlib import Path

HOW = {"guide": ("run",), "run": ("run",), "agent": ("run", "skill"), "auto": ("job",)}  # what each kind must have
FIELDS = ("group", "task", "how", "run", "skill", "job", "keywords", "where", "then", "note")
TASKS: list[dict] = []


def modules():
    return ["deck.cli"]

def task(**fields) -> Callable:
    unknown = set(fields) - set(FIELDS)
    how = fields.get("how")
    required = ["group", *HOW.get(how, ())]
    if how != "run":
        required.append("task")
    missing = [k for k in required if not fields.get(k)]
    if unknown or how not in HOW or missing:
        raise ValueError(f"@task {fields.get('task')!r}: unknown {sorted(unknown)}, how {how!r}, missing {missing}")

    if how == "run" and "task" in fields:
        raise ValueError("run tasks use the command summary")

    def mark(fn: Callable) -> Callable:
        src = Path(inspect.getsourcefile(fn) or "")
        line = inspect.getsourcelines(fn)[1]
        TASKS.append({**fields, "source": f"{_tilde(src)}:{line}", "module": fn.__module__, "line": line})
        return fn

    return mark


def _tilde(p: Path) -> str:
    try:
        return "~/" + str(p.relative_to(Path.home()))
    except ValueError:
        return str(p)


def describe() -> list[dict]:
    names = modules()
    for m in names:
        importlib.import_module(m)
    rank = {m: i for i, m in enumerate(names)}
    done = sorted(TASKS, key=lambda t: (rank.get(t["module"], len(rank)), t["line"]))
    from ..commands import trees

    summaries = {node["path"]: node["desc"] for node in trees()}
    result = []
    for entry in done:
        record = {k: v for k, v in entry.items() if k not in ("module", "line")}
        if entry["how"] == "run":
            command = re.split(r" [<\[-]", entry["run"])[0]
            if command not in summaries:
                raise ValueError(f"{entry['source']}: unknown command {command!r}")
            record["task"] = summaries[command]
        result.append(record)
    return result


def emit() -> int:
    for t in describe():
        print(json.dumps(t, ensure_ascii=False))
    return 0
