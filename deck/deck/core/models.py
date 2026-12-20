"""Which model does which job. Each job that asks a model (filing suggestions, drafting 项目库 changes from a deck,
reading installation photos) has its own choice among the backends this Mac has: Codex and Claude (their CLIs,
isolated: no tools, no hooks, nothing saved) and a local model through Ollama, which keeps everything on this
Mac. The choices live in `~/.config/tidy/models.toml`; edit this file to change them. A job whose chosen
backend is missing falls back unless the job handles photos."""

from __future__ import annotations

import json
import os
import shutil
import tomllib
import urllib.request
from dataclasses import dataclass
from pathlib import Path


CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "tidy/models.toml"
OLLAMA_URL = "http://localhost:11434"


@dataclass(frozen=True)
class Backend:
    name: str
    title: str
    local: bool  # nothing leaves this Mac
    vision: bool  # can read images


BACKENDS = {
    "codex": Backend("codex", "Codex", False, True),
    "claude": Backend("claude", "Claude", False, True),
    "ollama": Backend("ollama", "Ollama（本地）", True, True),  # images only with a vision model
}


@dataclass(frozen=True)
class Job:
    name: str
    title: str
    default: str
    vision: bool = False


JOBS = {
    "filing": Job("filing", "归位建议（tidy sort，看文件名和目录树）", "codex"),
    "harvest": Job("harvest", "收 PPT 时起草项目库改动（deck harvest，读讲稿和资料文字）", "codex"),
    "docs": Job("docs", "做合同、报价单等文档（doc new，打开 Claude 或 Codex）", "claude"),
    "photos": Job("photos", "读安装照片（device scan，看照片）", "claude", vision=True),
}


def config(path: Path | None = None) -> dict:
    try:
        return tomllib.loads((path or CONFIG).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def ollama_settings(cfg: dict | None = None) -> tuple[str, str]:
    """(url, model) for Ollama from the config; model "" when none is set."""
    o = (cfg if cfg is not None else config()).get("ollama", {})
    return o.get("url", OLLAMA_URL), o.get("model", "")


def _ollama_up(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/api/tags", timeout=1) as r:
            return r.status == 200
    except OSError:
        return False


def available(name: str, cfg: dict | None = None) -> bool:
    if name == "codex":
        return bool(shutil.which("codex") or Path("/opt/homebrew/bin/codex").exists())
    if name == "claude":
        return bool(shutil.which("claude") or (Path.home() / ".local/bin/claude").exists())
    if name == "ollama":
        url, model = ollama_settings(cfg)
        return bool(model) and _ollama_up(url)
    return False


def chosen(job: str, cfg: dict | None = None) -> str:
    """The backend set for `job`, or its default; never reroute photos because a provider is unavailable."""
    cfg = cfg if cfg is not None else config()
    j = JOBS[job]
    name = cfg.get("jobs", {}).get(job, j.default)
    if name not in BACKENDS or (j.vision and not BACKENDS[name].vision) or (not j.vision and not available(name, cfg)):
        return j.default
    return name


def save(cfg: dict, path: Path | None = None) -> None:
    """Write the config back (only the two tables it has)."""
    path = path or CONFIG
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 设置：每件事用哪个模型。手改也行", "", "[jobs]"]
    lines += [f'{k} = "{v}"' for k, v in sorted(cfg.get("jobs", {}).items())]
    if cfg.get("ollama"):
        lines += ["", "[ollama]"] + [f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in cfg["ollama"].items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def ollama_chat(blocks: list[dict], schema: dict, cfg: dict | None = None, timeout: int = 1800) -> tuple[dict, int, int, str]:
    """Ollama's answer to content blocks (text, and base64 images in Claude's block shape), bound by `schema`:
    (answer, tokens in, tokens out, model)."""
    url, model = ollama_settings(cfg)
    if not model:
        raise RuntimeError("没设 Ollama 的模型：在 ~/.config/tidy/models.toml 设置 [ollama] model")
    text = "\n\n".join(b["text"] for b in blocks if b.get("type") == "text")
    images = [b["source"]["data"] for b in blocks if b.get("type") == "image"]
    body = {"model": model, "stream": False, "format": schema,
            "messages": [{"role": "user", "content": text, **({"images": images} if images else {})}]}
    req = urllib.request.Request(f"{url}/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    return json.loads(data["message"]["content"]), data.get("prompt_eval_count", 0), data.get("eval_count", 0), model
