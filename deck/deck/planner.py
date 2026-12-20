from __future__ import annotations

import filecmp
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import common, names, rules
from .core import models
from .core.ops import Op
HOME = Path.home()
DEFAULT_MODEL = "codex"
MODELS = {k: b.title for k, b in models.BACKENDS.items()}
USAGE = Path(os.environ.get("XDG_STATE_HOME", HOME / ".local/state")) / "deck/model-usage.tsv"
_COPY_N = re.compile(r"(?:\s*[(（]\d+[)）])+$")
MOVED_LOG = "log.moved"
def codex_command(schema: Path, answer: Path, images: tuple[Path, ...] = ()) -> list[str]:
    """A headless Codex run in a read-only sandbox that must answer in the schema at `schema`, into `answer`.

    Hooks are off: a Stop hook (such as impact-check) would otherwise talk to the model after it answered.
    Nothing of the run is kept (--ephemeral); the prompt comes on stdin; --json prints events, the token usage among them.
    """
    codex = shutil.which("codex") or "/opt/homebrew/bin/codex"
    return [
        codex, "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral",
        "--disable", "hooks", "--color", "never", "--json",
        *[arg for image in images for arg in ("--image", str(image))],
        "--output-schema", str(schema), "--output-last-message", str(answer), "-",
    ]


def claude_command(schema: dict, stream: bool = False) -> list[str]:
    """A headless Claude run with the same isolation: no tools, no settings (so no hooks, no CLAUDE.md), no MCP,
    no skills, nothing saved; the prompt comes on stdin and the answer must match `schema`.
    With `stream` the prompt is one stream-json user message, so it can carry images; the schema's property
    names must then be ASCII (the API refuses others)."""
    claude = shutil.which("claude") or str(HOME / ".local/bin/claude")
    io = ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose"] if stream else ["--output-format", "json"]
    return [
        claude, "-p", *io, "--json-schema", json.dumps(schema),
        "--tools", "", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
        "--no-session-persistence",
    ]


@dataclass
class Usage:
    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


def _codex(prompt: str, tmp: Path, shape: dict, images: tuple[Path, ...] = ()) -> tuple[dict, Usage]:
    schema, answer = tmp / "schema.json", tmp / "answer.json"
    schema.write_text(json.dumps(shape), encoding="utf-8")
    res = subprocess.run(codex_command(schema, answer, images), input=prompt, capture_output=True, text=True, timeout=1800, cwd=tmp, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"codex 退出码 {res.returncode}：{res.stderr.strip()[-500:]}")
    usage = Usage()
    for line in res.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "turn.completed":
            u = event.get("usage") or {}
            usage.tokens_in += u.get("input_tokens", 0)
            usage.tokens_out += u.get("output_tokens", 0)
    return _object(answer.read_text(encoding="utf-8") if answer.exists() else "", "codex"), usage


def _claude(prompt: str, tmp: Path, shape: dict) -> tuple[dict, Usage]:
    res = subprocess.run(claude_command(shape), input=prompt, capture_output=True, text=True, timeout=1800, cwd=tmp, check=False)
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        data = None
    return _claude_result(res, data)


def _claude_result(res: subprocess.CompletedProcess, data) -> tuple[dict, Usage]:
    if res.returncode != 0 or not isinstance(data, dict) or data.get("is_error"):
        why = (data or {}).get("result") if isinstance(data, dict) else res.stderr.strip()[-500:]
        raise RuntimeError(f"claude 退出码 {res.returncode}：{str(why)[:500]}")
    models = data.get("modelUsage") or {}
    usage = Usage(
        ",".join(models),
        sum(m.get("inputTokens", 0) + m.get("cacheReadInputTokens", 0) + m.get("cacheCreationInputTokens", 0) for m in models.values()),
        sum(m.get("outputTokens", 0) for m in models.values()),
        float(data.get("total_cost_usd") or 0),
    )
    return _object(json.dumps(data.get("structured_output")), "claude"), usage


def _ollama(prompt: str, tmp: Path, shape: dict) -> tuple[dict, Usage]:
    answer, tin, tout, model = models.ollama_chat([{"type": "text", "text": prompt}], shape)
    return answer, Usage(model, tin, tout, 0.0)


BACKENDS = {"codex": _codex, "claude": _claude, "ollama": _ollama}

def structured(prompt: str, schema: dict, model: str = DEFAULT_MODEL) -> dict:
    """The backend `model`'s answer to `prompt` as a JSON object bound by `schema`; every call, failed or not,
    goes into USAGE."""
    started = time.time()
    usage, result = Usage(), "成功"
    try:
        with tempfile.TemporaryDirectory(prefix="tidy-model-") as tmp:
            answer, usage = BACKENDS[model](prompt, Path(tmp), schema)
        return answer
    except Exception as e:
        result = f"失败：{str(e).splitlines()[0][:120] if str(e) else type(e).__name__}"
        raise
    finally:
        record_usage(model, usage, time.time() - started, result)


def record_usage(model: str, usage: Usage, seconds: float, result: str) -> None:
    USAGE.parent.mkdir(parents=True, exist_ok=True)
    when = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with USAGE.open("a", encoding="utf-8") as f:
        f.write("\t".join([when, model, usage.model, f"{seconds:.0f}", str(usage.tokens_in), str(usage.tokens_out),
                           f"{usage.cost_usd:.4f}", result.replace("\t", " ")]) + "\n")


def _object(text: str, model: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        raise ValueError(f"{model} 没有给出结构化回答：{text.strip()[:300]}")
    return data


def same_bytes(a: Path, b: Path) -> bool:
    """Two different, downloaded (not iCloud-only), non-empty files with the same bytes."""
    try:
        if a.is_symlink() or b.is_symlink() or not (a.is_file() and b.is_file()) or a.samefile(b):
            return False
        size = a.stat().st_size
        if size == 0 or b.stat().st_size != size or rules.is_dataless(a) or rules.is_dataless(b):
            return False
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _keeper_rank(p: Path) -> tuple:
    """Which of identical files to keep: one without a copy suffix, then the shorter name."""
    stem, _ = names.split_ext(p.name)
    return (names._strip_copy(_COPY_N.sub("", stem)) != stem, len(p.name), p.name)


def duplicates(inbox_files: list[Path], keep_in: list[Path], skip=lambda d: False) -> dict[Path, Path]:
    """Files of `inbox_files` whose bytes equal a file that stays: each such copy → the one kept.

    Other files under `keep_in` (but not in folders `skip` says to leave out) always stay; among
    identical given files the one with the plainest name stays. Only files of a size some given file
    has are compared, so the walk costs one stat per file.
    """
    inbox = {p for p in inbox_files if p.is_file() and not p.is_symlink()}
    by_size: dict[int, list[Path]] = {}
    for p in inbox:
        by_size.setdefault(p.stat().st_size, []).append(p)
    by_size.pop(0, None)
    if not by_size:
        return {}
    for root in keep_in:
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".") and not rules.is_package(Path(d) / x) and not skip(Path(d) / x)]
            for f in files:
                p = Path(d) / f
                try:
                    size = p.lstat().st_size
                except OSError:
                    continue
                if size in by_size and p not in inbox:
                    by_size[size].append(p)
    out: dict[Path, Path] = {}
    for group in by_size.values():
        kept: list[Path] = []
        for p in sorted(group, key=lambda p: (p in inbox, _keeper_rank(p))):
            twin = next((k for k in kept if same_bytes(p, k)), None) if p in inbox else None
            if twin:
                out[p] = twin
            else:
                kept.append(p)
    return out


def as_new_version(src: Path, existing: Path) -> list[Op] | None:
    """`src` replaces `existing` as its next version, the old one going into 旧版本/.

    `x.docx` → 旧版本/x_v1.0.docx and the new one x_v2.0.docx; `x_v1.5.xlsx` → 旧版本/x_v1.5.xlsx and x_v1.6.xlsx.
    None when one of those names is taken.
    """
    key = names.version_key(existing.name)
    if key:
        base, v = key
        old_name, new_v = existing.name, v[:-1] + (v[-1] + 1,)
    else:
        stem, ext = names.split_ext(existing.name)
        base, old_name, new_v = existing.name, f"{stem}_v1.0{ext}", (2, 0)
    stem, ext = names.split_ext(base)
    old = existing.parent / rules.OLD_VERSIONS / old_name
    new = existing.parent / f"{stem}_v{'.'.join(map(str, new_v))}{ext}"
    if old.exists() or new.exists():
        return None
    return [Op("move", existing, old), Op("move", src, new)]


def new_log(out: Path) -> Path:
    """A log of its own for each apply, so undoing one leaves the others. A plan older versions left in ~/Outputs
    gets its log in a new run folder: ~/Outputs may be emptied."""
    if not out.is_relative_to(common.runs_base()):
        log = common.run_dir(re.sub(r"^\d{4}-\d{2}-\d{2}-", "", out.name)) / "log.tsv"
        if out.is_dir():
            (out / MOVED_LOG).write_text(f"{log}\n", encoding="utf-8")
        return log
    n = 1
    while (log := out / ("log.tsv" if n == 1 else f"log-{n}.tsv")).exists():
        n += 1
    return log
