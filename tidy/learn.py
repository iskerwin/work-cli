"""从归位决定里学规则：同一个目录收过几次、别处都没有的名字片段。只提问，确认后才生效。只看名字。"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from pathlib import Path

from . import protect, store
from .config import OLD_VERSIONS, Config, key
from .names import split_ext

MIN_SUPPORT = 3
SPLIT = re.compile(r"[_\s（）()【】\[\]、，,.·]+")
CJK = re.compile(r"[㐀-鿿]{2,}")
LATIN = re.compile(r"^([A-Za-z]{2,})-")
NOISE = re.compile(r"^(v?\d[\d.]*|\d+[年月日]?|副本|最终版|copy)$", re.I)


def features(name: str) -> set[str]:
    """名字里能当规则的片段：整段的词、型号前缀（DH-）、2–6 个连着的汉字。"""
    stem = split_ext(protect.nfc(name))[0]
    out = {t for t in SPLIT.split(stem) if len(t) >= 2 and not NOISE.match(t)}
    if m := LATIN.match(stem):
        out.add(m[1] + "-")
    for run in CJK.findall(stem):
        out |= {run[i:j] for i in range(len(run)) for j in range(i + 2, min(len(run), i + 6) + 1)}
    return out


def mine(decisions: list[tuple[str, Path]], known: set[str] = frozenset()) -> list[tuple[str, Path, int, list[str]]]:
    """每个目录最多一条：(片段, 目录, 次数, 例子)。别的目录也出现过的片段不算。"""
    feats = [(features(n), folder, n) for n, folder in decisions]
    out = []
    for folder in sorted({f for _, f in decisions}):
        here = [(fs, n) for fs, f, n in feats if f == folder]
        if len(here) < MIN_SUPPORT:
            continue
        count = Counter(x for fs, _ in here for x in fs)
        other = {x for fs, f, _ in feats if f != folder for x in fs}
        stems = [SPLIT.split(split_ext(protect.nfc(n))[0]) for _, n in here]

        def shape(x: str) -> int:  # 整个词最好，其次是词尾
            return sum(x in t for t in stems) * 2 + sum(any(w.endswith(x) for w in t) for t in stems)

        cands = [(n, shape(x), len(x), x) for x, n in count.items() if n >= MIN_SUPPORT and x not in other and x not in known]
        if cands:
            n, _, _, best = max(cands)
            out.append((best, folder, n, [name for fs, name in here if best in fs][:3]))
    return out


def allowed(cfg: Config, folder: Path) -> bool:
    """规则能不能指到这个目录：在归档范围里、不是受保护的地方、不是某个客户项目（项目各不相同）。"""
    s = cfg.of(folder)
    return bool(s and s.kind != "inbox" and folder.is_dir() and OLD_VERSIONS not in folder.parts and not protect.project(cfg, folder / "x")
                and not (protect.zone(cfg, folder) if folder == s.path else protect.guard(cfg, folder)))


def suggest(cfg: Config, con: sqlite3.Connection) -> int:
    """把学到的规则放进待定问题，返回新增几条。"""
    got = [(n, Path(d)) for n, d in con.execute("SELECT name, dst FROM decision WHERE source != 'rule' ORDER BY id").fetchall()]
    known = {r[0] for r in con.execute("SELECT word FROM rule").fetchall()}
    new = 0
    for word, folder, support, names_ in mine([(n, d) for n, d in got if allowed(cfg, d)], known):
        new += store.ask(con, "rule", f"rule:{word}:{folder}", f"名字含「{word}」的文件你放到 {folder.name} 有 {support} 次，以后收件箱里的这类文件都建议放那里？",
                         {"word": word, "dst": str(folder), "support": support, "examples": names_})
    return new


def match(cfg: Config, name: str) -> tuple[str, Path] | list[Path] | None:
    """确认过的规则给出的目录；几条规则说法不一时给出全部目录，让用户定。"""
    hits = [(w, f) for _, w, f, _ in store.rules() if key(w) in key(name) and allowed(cfg, f)]
    if len({f for _, f in hits}) > 1:
        return sorted({f for _, f in hits})
    return hits[0] if hits else None
