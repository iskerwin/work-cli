"""搜索：把口语问题在本地拆成条件和关键词，再到范围内的索引里找。不联网，不用模型。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import notes
from .store import Item, View, guess_business, norm, phrase, tokens

FILTERS = {"类型": "type", "项目": "project", "业务": "business", "品牌": "brand", "型号": "model", "标签": "tag", "状态": "status", "级别": "level", "库": "library"}
FILLER = re.compile(
    r"请问|麻烦|帮我|给我|我想|我要|想要|看一?下|查一?下|找一?下|找找|查查|找|查|搜索|搜|一下|有没有|有哪些|有什么|是什么|什么样|什么时候|什么|为什么|为何|怎么回事|怎么办|怎么样|怎么|怎样|如何|"
    r"哪一?个|哪一?些|哪里|哪儿|哪|在哪|多少|能不能|可不可以|可以|能否|是否|是不是|应该|需要|关于|有关|相关的?|之前|以前|上次|那个|那份|那次|这个|这种|"
    r"我们|你们|他们|公司的|的时候|时候|要|吗|呢|吧|啊|呀|了|过|的|得|地|和|与|及|或者|或|在|里面|里|中|把|被|给|是|有|用")
# 同一件事的不同说法：搜其中一个，另外的也算
SAME = [("离线", "掉线", "不在线", "断线", "脱机"), ("故障", "坏了", "不工作", "失灵", "不能用", "异常"), ("误报", "误报警"), ("报警", "告警", "警报"), ("烟感", "感烟", "烟雾探测器", "烟感探测器"),
        ("温感", "感温", "温度探测器"), ("摄像头", "摄像机", "IPC"), ("交换机", "switch"), ("说明书", "手册", "使用说明", "规格书"), ("接线", "连线"), ("调试", "配置", "设置"),
        ("主机", "控制器"), ("断网", "没网", "网络不通", "连不上网"), ("替代", "替换", "代替", "平替"), ("停产", "停售", "退市"), ("参数", "规格"), ("安装", "装"), ("网关", "gateway"),
        ("无法启动", "开不了机", "不开机", "启动不了"), ("电池", "供电", "电量")]
TYPE_SAYS = [("报价", r"报价单?|多少钱"), ("合同", r"合同|协议"), ("方案", r"方案书?"), ("图纸", r"图纸|拓扑图|平面图|接线图|系统图"), ("照片", r"照片|图片|截图"), ("视频", r"视频|录像文件"),
             ("安装指南", r"安装(?:指南|步骤|方法)|(?:怎么|如何|怎样)安?装"), ("调试指南", r"调试(?:指南|步骤|方法)|(?:怎么|如何|怎样)(?:调试|配置|设置)"), ("手册", r"手册|说明书|规格书"), ("验收", r"验收单|验收资料"),
             ("故障案例", r"故障案例|(?:为什么|为何|怎么)(?:会|老是|总是)?[^,，。？?]{0,12}(?:离线|掉线|误报|坏|不亮|不工作|故障|报警)|怎么回事")]


@dataclass
class Query:
    text: str = ""
    terms: list[str] = field(default_factory=list)
    types: list[str] = field(default_factory=list)  # 从问句里听出来的，找不到时会放宽
    since: date | None = None
    until: date | None = None
    period: str = ""

    def explain(self) -> str:
        out = [f"关键词 {'、'.join(self.terms)}"] if self.terms else []
        out += [f"类型 {'、'.join(self.types)}"] if self.types else []
        out += [f"时间 {self.period}（{self.since} 到 {self.until}）"] if self.period else []
        return "；".join(out)


_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "半": 0.5}
_N = r"(\d{1,3}|[一两二三四五六七八九十半])"


def _month(y: int, m: int) -> tuple[date, date]:
    y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    return date(y, m, 1), date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)


def period(text: str, today: date) -> tuple[str, date, date] | None:
    """问句里的时间 → (原话, 起, 止)。"""
    y, m, week = today.year, today.month, today - timedelta(days=today.weekday())
    year = {"今年": y, "去年": y - 1, "前年": y - 2}
    if t := re.search(r"(今年|去年|前年|(?:19|20)\d\d\s*年?)\s*(1[0-2]|0?[1-9]|十[一二]?|[一二三四五六七八九])\s*月(?:份)?", text):
        months = {"十": 10, "十一": 11, "十二": 12, **{k: v for k, v in _NUM.items() if k not in ("半", "十")}}
        return t[0], *_month(year.get(t[1]) or int(t[1][:4]), int(t[2]) if t[2].isdigit() else months[t[2]])
    if t := re.search(r"(今年|去年|前年|(?<!\d)(?:19|20)\d\d\s*年)\s*(上半年|下半年|[一二三四1-4]\s*季度)?", text):
        n = year.get(t[1]) or int(t[1][:4])
        a, b = 1, 12
        if t[2]:
            q = _NUM.get(t[2][0]) or (int(t[2][0]) if t[2][0].isdigit() else 0)
            a, b = (1, 6) if t[2] == "上半年" else (7, 12) if t[2] == "下半年" else (q * 3 - 2, q * 3)
        return t[0], date(n, a, 1), _month(n, b)[1]
    fixed = {"今天": (today, today), "昨天": (today - timedelta(1), today - timedelta(1)), "前天": (today - timedelta(2), today - timedelta(2)),
             "上上周": (week - timedelta(14), week - timedelta(8)), "上周": (week - timedelta(7), week - timedelta(1)), "上星期": (week - timedelta(7), week - timedelta(1)),
             "这周": (week, today), "本周": (week, today), "上个月": _month(y, m - 1) if m > 1 else _month(y - 1, 12), "上月": _month(y, m - 1) if m > 1 else _month(y - 1, 12),
             "这个月": (today.replace(day=1), today), "本月": (today.replace(day=1), today)}
    for k, (a, b) in fixed.items():
        if k in text:
            return k, a, b
    if t := re.search(rf"(?:最近|近|过去|这)\s*{_N}\s*个?\s*(天|日|周|星期|月|年)(?:内|以来)?", text):
        n = _NUM.get(t[1]) or float(t[1])
        if t[2] in ("月", "年") and n == int(n):
            first, last = _month(y, m - int(n) * (12 if t[2] == "年" else 1))
            return t[0], first.replace(day=min(today.day, last.day)), today
        return t[0], today - timedelta(days=round(n * {"天": 1, "日": 1, "周": 7, "星期": 7, "月": 30.5, "年": 365}[t[2]])), today
    if t := re.search(r"最近|近期", text):
        return t[0], today - timedelta(days=90), today
    return None


def parse(text: str, vocabulary: set[str], today: date | None = None) -> Query:
    """vocabulary：范围内已有的项目、品牌、型号、标签，用来把连在一起的话切开。"""
    q, rest = Query(text), text.strip()
    if '"' in rest or "“" in rest:  # 引号里的原样找
        q.terms += [t for m in re.finditer(r'["“]([^"”]+)["”]', rest) if (t := m[1].strip())]
        rest = re.sub(r'["“][^"”]+["”]', " ", rest)
    if got := period(rest, today or date.today()):
        q.period, q.since, q.until = got
        rest = rest.replace(got[0], " ")
    spoken = bool(re.search(r"[？?]|怎么|如何|怎样|为什么|为何|哪|什么|吗|有没有|帮我|多少|找", text))
    if spoken or q.period:
        for name, rx in TYPE_SAYS:
            if m := re.search(rx, rest):
                q.types.append(name)
                if name in ("报价", "合同", "照片", "图纸", "视频", "手册", "验收", "方案"):
                    rest = rest.replace(m[0], " ")
                break
    words = {w for w in (norm(v) for v in vocabulary) if len(w) > 1} | {norm(x) for group in SAME for x in group}
    cut = re.compile("|".join(map(re.escape, sorted(words, key=len, reverse=True)))) if words else None
    for piece in re.split(r"[\s,，。；;、？?！!：:（）()《》]+", rest):
        at, low = 0, norm(piece)
        if len(low) != len(piece):
            piece = low
        for m in cut.finditer(low) if cut else ():
            if (m[0].isascii() and (low[m.start() - 1:m.start()].isalnum() and low[m.start() - 1].isascii() or low[m.end():m.end() + 1].isalnum() and low[m.end()].isascii())):
                continue
            q.terms += _plain(piece[at:m.start()], spoken)
            q.terms.append(piece[m.start():m.end()])
            at = m.end()
        q.terms += _plain(piece[at:], spoken)
    q.terms = [t for t in dict.fromkeys(q.terms) if phrase(t)]
    if not q.terms and not q.types and not q.period and phrase(text):
        q.terms = [text.strip()]
    return q


def _plain(text: str, spoken: bool) -> list[str]:
    if not spoken:
        return [text] if text else []
    return [w for w in FILLER.split(text) if w and (len(w) > 1 or w.isascii() and w.isalnum())]


@dataclass
class Hit:
    item: Item
    score: float
    loc: str
    snippet: str
    matched: list[str]
    same: int = 0  # 内容相同的其他副本

    def json(self) -> dict:
        return self.item.json() | {"命中位置": self.loc, "片段": self.snippet, "匹配": self.matched, "相同副本": self.same}


@dataclass
class Result:
    query: Query
    hits: list[Hit]
    total: int
    notes: list[str]


def keep(items: list[Item], want: dict[str, list[str]], since: date | None = None, until: date | None = None, old: bool = False) -> list[Item]:
    """明确写的条件：同一项写多个是「或」，不同项是「且」。"""
    def ok(i: Item) -> bool:
        have = {"type": [i.type], "project": i.get("项目") or [], "business": [i.get("业务")], "brand": [i.get("品牌")], "model": [i.get("型号")], "tag": i.get("标签") or [],
                "status": [i.status], "level": [i.level], "library": [i.library.name]}
        for k, values in want.items():
            if not values:
                continue
            got = [norm(x) for x in have[k] if x]
            loose = k in ("project", "model", "brand")
            if not any(norm(v) == g or (loose and norm(v) in g) for v in values for g in got):
                return False
        return (old or not i.get("旧版")) and (not since or i.date >= since.isoformat()) and (not until or i.date <= until.isoformat())

    return [i for i in items if ok(i)]


def vocabulary(items: list[Item]) -> set[str]:
    out: set[str] = set()
    for i in items:
        out |= {str(x) for x in (i.get("品牌"), i.get("型号"), *(i.get("标签") or [])) if x}
        for p in i.get("项目") or []:
            out |= {p, *(x for x in re.split(r"[_\s-]", p) if len(x) > 1)}
    return out


def _forms(term: str) -> list[str]:
    low = norm(term)
    return list(dict.fromkeys([term, *(x for group in SAME if low in map(norm, group) for x in group)]))


def find(view: View, text: str, want: dict[str, list[str]] | None = None, since: date | None = None, until: date | None = None, old: bool = False, limit: int = 20,
         today: date | None = None) -> Result:
    every = keep(view.items(), want or {}, since, until, old)
    q = parse(text, vocabulary(every), today)
    said = []
    pool = {(i.library.key, i.n): i for i in every}
    for label, test in (("时间", lambda i: not q.period or q.since.isoformat() <= i.date <= q.until.isoformat()), ("类型", lambda i: not q.types or i.type in q.types)):
        less = {k: i for k, i in pool.items() if test(i)}
        if len(less) == len(pool):
            continue
        if _rank(view, q.terms, less):
            pool = less
        else:
            said.append(f"没有符合{label}「{q.period if label == '时间' else '、'.join(q.types)}」的，已放宽")
    ranked = _rank(view, q.terms, pool)
    if q.terms and ranked and max(len(m) for _, _, _, m in ranked) < len(q.terms):
        said.append("没有一条同时含全部关键词，按相关程度列出")
    hits, by_sha = [], {}
    for score, item, chunk, matched in ranked:
        if item.sha and item.sha in by_sha:
            by_sha[item.sha].same += 1
            continue
        hit = Hit(item, score, "", "", matched)
        by_sha[item.sha or item.id] = hit
        hits.append((hit, chunk))
    for hit, chunk in hits[:limit]:
        hit.loc, hit.snippet = _snippet(view, hit.item, chunk, q.terms)
    if names := view.unscanned():
        said.append(f"{'、'.join(names)} 的来源还没扫描过：kb refresh")
    if view.stale:
        said.append(f"{view.stale} 条在收录后改过，先不显示：kb refresh")
    return Result(q, [h for h, _ in hits[:limit]], len(hits), said)


def _rank(view: View, terms: list[str], pool: dict) -> list[tuple[float, Item, int | None, list[str]]]:
    """每个词各找一遍，按条目合起来：配上的词越多越靠前，其次标题命中、相关度、是不是笔记、日期。"""
    if not terms:
        return sorted(((0.0, i, None, []) for i in pool.values()), key=lambda x: x[1].date, reverse=True)
    found: dict[tuple, dict] = {}
    for term in terms:
        got = _term(view, term, pool)
        for k, (score, chunk, whole) in got.items():
            e = found.setdefault(k, {"score": 0.0, "chunks": {}, "terms": []})
            e["score"] += score
            if whole:
                e["terms"].append(term)
            e["chunks"][chunk] = e["chunks"].get(chunk, 0) + score
    out = []
    for k, e in found.items():
        item = pool[k]
        if not e["terms"] and len(terms) > 1:
            continue
        score = 10 * len(e["terms"]) + e["score"] + (1 if item.kind == "note" else 0)
        out.append((score, item, max(e["chunks"], key=e["chunks"].get), e["terms"]))
    if len(terms) > 1 and (best := max((len(x[3]) for x in out), default=0)) > 1:
        out = [x for x in out if len(x[3]) >= max(1, (best + 1) // 2)]
    return sorted(out, key=lambda x: (x[0], x[1].date), reverse=True)


def _term(view: View, term: str, pool: dict) -> dict[tuple, tuple[float, int, bool]]:
    out: dict[tuple, tuple[float, int, bool]] = {}
    for n, form in enumerate(_forms(term)):
        if not (query := phrase(form)):
            continue
        for lib, item, chunk, bm, loc in view.match(query):
            if (k := (lib.key, item)) not in pool:
                continue
            score = min(4.0, -bm / 3) + (3 if loc == "标题" else 0) - (0.5 if n else 0)
            if k not in out or score > out[k][0]:
                out[k] = (score, chunk, True)
    if out or term.isascii():
        return out
    # 整个词没有：切成两字一组，多数配上的算部分匹配
    pairs = [w for w in dict.fromkeys(tokens(term).split()) if len(w) > 1]
    if len(pairs) < 3:
        return out
    seen: dict[tuple, dict] = {}
    for w in pairs:
        for lib, item, chunk, _, _ in view.match(f'"{w}"'):
            if (k := (lib.key, item)) in pool:
                seen.setdefault(k, {}).setdefault(chunk, set()).add(w)
    for k, chunks in seen.items():
        chunk = max(chunks, key=lambda c: len(chunks[c]))
        share = len(set().union(*chunks.values())) / len(pairs)
        if share >= 0.6:
            out[k] = (3 * share, chunk, share > 0.99)
    return out


def _snippet(view: View, item: Item, chunk: int | None, terms: list[str]) -> tuple[str, str]:
    rows = view.chunks(item)
    if chunk is None:
        return "", item.get("摘要") or ""
    best = next((r for r in rows if r[0] == chunk), None)
    if best and best[1] == "标题":  # 标题配上了：正文里也有就显示正文那一段
        for r in rows:
            if r[1] != "标题" and any(norm(f) in norm(r[2]) for t in terms for f in _forms(t)):
                best = r
                break
    if best is None or best[1] == "标题":
        return "标题", item.get("摘要") or item.path.name
    text = re.sub(r"\s+", " ", best[2])
    low, at = norm(text), 0
    for f in (f for t in terms for f in _forms(t)):
        if (pos := low.find(norm(f))) >= 0:
            at = pos
            break
    a, b = max(0, at - 40), min(len(text), at + 80)
    return best[1], ("…" if a else "") + text[a:b] + ("…" if b < len(text) else "")


def facets(items: list[Item], by: str) -> list[tuple[str, int]]:
    count: dict[str, int] = {}
    for i in items:
        values = {"type": [i.type], "project": i.get("项目") or [], "business": [i.get("业务")], "brand": [i.get("品牌")], "model": [i.get("型号")], "tag": i.get("标签") or [],
                  "status": [i.status], "level": [i.level], "library": [i.library.name]}[by]
        for v in values or ["未填"]:
            count[v or "未填"] = count.get(v or "未填", 0) + 1
    return sorted(count.items(), key=lambda x: (x[0] == "未填", -x[1], x[0]))


def suggest(item: Item, text: str, known_tags: set[str]) -> dict:
    """本地规则给的分类、标签和摘要。"""
    whole = f"{item.title}\n{text}"
    kind = item.type
    for name, rx in (("故障案例", r"现象.{0,200}(?:原因|处理)|故障|掉线|误报|离线"), ("网络配置", r"(?i)vlan|网段|路由|交换机配置"), ("安装指南", r"安装步骤|安装要求|接线"), ("调试指南", r"调试|参数设置"),
                     ("施工经验", r"施工|布线|桥架"), ("产品", r"(?:型号|规格)[^\n]{0,20}[:：]")):
        if item.type in ("自由笔记", "资料") and re.search(rx, whole, re.S):
            kind = name
            break
    tags = [t for t in known_tags if len(t) > 1 and norm(t) in norm(whole)]
    tags += [t for t in (guess_business(whole),) if t]
    tags += [g[0] for g in SAME if any(len(x) > 1 and norm(x) in norm(whole) for x in g[:3]) and g[0] in ("离线", "误报", "停产", "断网", "电池")]
    return {"类型": kind, "标签": list(dict.fromkeys([*item.get("标签"), *tags]))[:10] if item.get("标签") else list(dict.fromkeys(tags))[:8], "摘要": summary(text)}


def summary(text: str) -> str:
    """挑信息最多的两句：含结论词、数字和型号的优先，保持原来的顺序。"""
    found = [s.strip(" -*#>\t") for s in re.split(r"[。！？\n]+", text)]
    found = [s for s in dict.fromkeys(found) if 6 <= len(s) <= 120 and not s.startswith("|")]

    def weigh(n: int, s: str) -> float:
        return 2 * len(re.findall(r"原因|处理|解决|结论|必须|注意|更换|升级|恢复|适用|支持", s)) + 0.5 * len(re.findall(r"[A-Za-z]+[-\d]+|\d+", s)) + min(len(s), 60) / 60 - n * 0.05

    best = sorted(range(len(found)), key=lambda n: -weigh(n, found[n]))[:2]
    return "；".join(found[n] for n in sorted(best))[:160]


def organize(kind: str, title: str, body: str) -> str:
    """按模板的小节重排：认得出的句段归到对应小节，认不出的留在「记录」。一个字都不丢。"""
    sections = notes.SECTIONS.get(kind) or []
    marks = {"现象": r"现象|表现|报修|发现", "原因": r"原因|因为|由于|导致", "处理": r"处理|解决|更换|改为|重启|恢复", "验证": r"验证|测试|观察", "预防": r"预防|建议|以后|避免",
             "步骤": r"步骤|第[一二三四五六七八九十\d]+步|先.*再|^\d+[.、)]", "准备": r"准备|工具|材料", "注意事项": r"注意|禁止|不要|必须", "检查": r"检查|确认", "参数": r"参数|设置为|阈值",
             "地址规划": r"(?i)\bip\b|网段|vlan|网关", "设备配置": r"配置|命令", "拓扑": r"拓扑|上联|下联", "做法": r"做法|采用|使用", "要点": r"要点|关键", "教训": r"教训|返工", "场景": r"场景|现场",
             "适用范围": r"适用", "规格参数": r"规格|参数|电压|功率|尺寸", "概述": r"用于|是一[款种]", "用途": r"用于|用途"}
    home: dict[str, list[str]] = {s: [] for s in sections}
    other, now = [], None
    for block in re.split(r"\n\s*\n|\n(?=#{1,6}\s)", body.strip()):
        head = re.match(r"#{1,6}\s+(.+?)\s*(?:\n|$)", block)
        if head:
            rest = block[head.end():].strip()
            if head[1] == title:
                now = None
            elif head[1] in home:
                now = head[1]
            else:
                now = None
                rest = block.strip()
            block = rest
        if not block.strip():
            continue
        where = now or next((s for s in sections if s in marks and re.search(marks[s], block, re.M)), None)
        (home[where] if where else other).append(block.strip())
    out = [f"# {title}", ""]
    for s in sections:
        out += [f"## {s}", "", *(x for b in home[s] for x in (b, ""))]
    if other:
        out += (["## 记录", ""] if sections else []) + [x for b in other for x in (b, "")]
    return "\n".join(out).rstrip() + "\n"
