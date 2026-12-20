"""会改文件的操作：各自返回 Plan，预览和执行用同一份。写进哪个库、能不能写都在这里核对。"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from . import KbError, extract, guard, notes, versions
from .config import LEVELS, Config, Library, stricter
from .journal import Plan, file_hash
from .notes import Note
from .store import Item, View, digest, guess_type, inside, restricted

ORIGINALS = "原件"


def free(path: Path) -> Path:
    """不和已有文件重名。"""
    at, n = path, 2
    while at.exists() or at.is_symlink():
        at, n = path.with_name(f"{path.stem}_{n}{path.suffix}"), n + 1
    return at


def put(plan: Plan, library: Library, note: Note, seen: str | None | bool = False) -> None:
    """写一篇笔记或资料卡。共享库不收限公司的内容。"""
    if library.company:
        note.put("公司", library.company)
    text = note.text()
    if not library.company and (why := guard.company_only(f"{note.path.name}\n{text}")):
        raise KbError(f"{why}，不能写进共享库「{library.name}」")
    level, reasons = guard.floor(text)
    given = note.get("级别") or library.level
    if stricter(level, given) != given:
        plan.notes.append(f"{'、'.join(reasons)}，按{level}管理")
    plan.level = stricter(plan.level, level, given)
    plan.write(note.path, text, seen=seen)


def editable(view: View, item: Item) -> tuple[Note, str | None]:
    """条目对应的 Markdown 和它现在的指纹；原件还没有资料卡时新起一张（未写入）。"""
    if item.file:
        seen = file_hash(item.file)
        n = notes.load(item.file)
        if n.bad:
            raise KbError(f"YAML 头读不出，先在编辑器里改好：{item.file}")
        if not n.id:
            n.meta = {"标识": notes.new_id(), **n.meta} if not n.meta else n.meta
            n.put("标识", n.id or notes.new_id())
        return n, seen
    return card(item.library, item.path, item.sha, item.title, {"类型": item.type, "级别": item.level}), None


def card(library: Library, original: Path, sha: str, title: str, fields: dict) -> Note:
    n = Note({"标识": notes.new_id(), "标题": title, **fields, "原件": str(original), "指纹": sha}, f"# {title}\n")
    n.path = free(library.path / notes.CARDS / f"{notes.file_name(original.stem)}-{n.id[3:9]}.md")
    return n


def new(library: Library, kind: str, title: str, pairs: list[tuple[str, str]], body: str = "", inbox: bool = False) -> tuple[Plan, Note]:
    guard.refuse_secret(title, "标题")
    n = Note({"标识": notes.new_id(), "标题": title, "类型": kind, "日期": date.today()}, body or notes.template(kind, title))
    if inbox:
        n.put("状态", "待整理")
    notes.change(n, pairs)
    plan = Plan(f"新建{n.get('类型')}", library, n.get("级别") or library.level)
    n.path = free(library.path / (notes.INBOX if inbox else n.get("类型")) / f"{notes.file_name(title)}.md")
    put(plan, library, n)
    return plan, n


def quick(library: Library, text: str, pairs: list[tuple[str, str]]) -> tuple[Plan, Note]:
    """速记：第一行作标题。"""
    guard.refuse_secret(text, "这段文字")
    first = next((x for x in text.splitlines() if x.strip()), "").strip(" #*-")
    title = dict(pairs).get("标题") or (first[:30].rstrip() if first else "")
    if not title:
        raise KbError("没有内容可以记")
    return new(library, dict(pairs).get("类型") or "自由笔记", title, [p for p in pairs if p[0] not in ("标题", "类型")], text.strip() + "\n", True)


def collect(cfg: Config, library: Library, path: Path, pairs: list[tuple[str, str]], view: View) -> tuple[Plan, Note]:
    """收录文件：已经在来源里的原地不动，只建资料卡；别处的复制一份进库，原件保留。"""
    if path.is_symlink() or not path.is_file():
        raise KbError("要收录的是文件，不能是目录或软链接；整个目录用 kb config source 登记成来源")
    path = path.resolve()
    if guard.path_secret(path):
        raise KbError("文件名或上级目录疑似含凭据，没有收录；先改名，凭据用 vault 存放")
    owner = next((x for x in cfg.libraries if x.owns(path)), None)
    if owner and owner.key != library.key:
        raise KbError("这个文件在另一个库的目录里，不能收进这个库；要共享内容请用 kb export 脱敏后再收录")
    sha = digest(path)
    if same := next((i for i in view.items("sha = ?", (sha,)) if i.library.key == library.key and (i.card or not owner)), None):
        raise KbError(f"已经收录过：{same.title}（{same.id}），用 kb edit 修改")
    if any(sha in restricted(x) for x in cfg.libraries if x.company != library.company):
        raise KbError("内容受限，不能收进这个库")
    with extract.Reader() as reader:
        try:
            text = reader.read(path) if path.suffix.lower() in extract.READABLE and path.stat().st_size <= extract.MAX_BYTES else extract.Text(partial=["不能读出内容"])
        except KbError as e:
            text = extract.Text(partial=[str(e)])
    whole = f"{path.name}\n{text.everything}"
    guard.refuse_secret(whole, path.name)
    if not library.company and (why := guard.company_only(whole)):
        raise KbError(f"{why}，不能收进共享库「{library.name}」")
    level = stricter(guard.floor(whole)[0], dict(pairs).get("级别") or (library.owns(path).level if owner else library.level))
    plan = Plan("收录文件", library, level)
    at = path
    if not owner:
        if text.partial:
            raise KbError(f"不能确认 {path.name} 里没有凭据（{'、'.join(text.partial)}），没有复制。核对后把它所在的目录登记成来源：kb config source {library.name} --dir <目录>")
        at = free(library.path / ORIGINALS / path.name)
        plan.copy(path, at, "原件保留")
    n = card(library, at, sha, path.stem, {"类型": guess_type(path), "级别": level, "状态": "待整理"})
    notes.change(n, pairs)
    n.put("级别", stricter(level, n.get("级别")))
    put(plan, library, n, None)
    return plan, n


def edit(view: View, item: Item, pairs: list[tuple[str, str]], add_tags: list[str], drop_tags: list[str], body: str | None) -> Plan:
    n, seen = editable(view, item)
    plan = Plan("修改笔记" if item.kind == "note" else "修改资料卡", item.library, item.level)
    if body is not None:
        if versions.unsaved(item.library, n):
            versions.save(plan, item.library, n, "替换正文前自动保存", item.level)
        n.body = body
    was = n.get("级别") or item.level
    notes.change(n, pairs)
    if add_tags or drop_tags:
        n.put("标签", [t for t in dict.fromkeys([*n.many("标签"), *add_tags]) if t not in drop_tags])
    now = n.get("级别") or item.library.level
    if LEVELS.index(stricter(now)) < LEVELS.index(stricter(was)):
        plan.notes.append(f"级别从{was}降到{now}：搜索、导出和关联都会放宽")
    put(plan, item.library, n, seen)
    return plan


def link(view: View, a: Item, kind: str, b: Item, pin: int | None, remove: bool) -> list[Plan]:
    """关联只记对方的标识，不记名称；对方在哪个库、什么级别由看的人的范围决定。"""
    if a.id == b.id:
        raise KbError("不能关联自己")
    if b.library.key != a.library.key and b.library.company:
        raise KbError("只能关联同一个库或共享库里的内容：共享库里的笔记不能指向公司资料，公司之间也不能互相指向")
    n, seen = editable(view, a)
    plans = []
    target = b.id
    if not b.id.startswith("kb-"):
        if remove:
            raise KbError("它们没有关联")
        m, other = editable(view, b)
        target = m.id
        extra = Plan("新建资料卡" if other is None else "补上标识", b.library, b.level)
        put(extra, b.library, m, other)
        plans.append(extra)
    old = n.relations
    rest = [r for r in old if not (r["目标"] == target and r["类型"] == kind)]
    plan = Plan("移除关联" if remove else "添加关联", a.library, a.level)
    if remove:
        if len(rest) == len(old):
            raise KbError("它们没有这种关联")
    else:
        number = pin if pin is not None else b.get("版本") or 0
        if number:
            versions.get(b.library, b.id, number)
        rest.append({"类型": kind, "目标": target, **({"版本": number} if number else {})})
        if kind == "停产替代" and n.get("状态") != "停产":
            n.put("状态", "停产")
            plan.notes.append(f"{a.title} 标记为停产")
    n.put("关联", [{k: v for k, v in r.items() if v} for r in rest])
    if plans and b.library.key == a.library.key:  # 同一个库合成一次操作，撤销也是一次
        plan.steps, plans = plans[0].steps, []
    put(plan, a.library, n, seen)
    return [*plans, plan]


def upgrade(view: View, item: Item, why: str, file: Path | None) -> tuple[Plan, int]:
    """把现在的内容存成新版本；给了 file 时，资料卡改指新原件。原来的文件都不动。"""
    n, seen = editable(view, item)
    plan = Plan("升版", item.library, item.level)
    if file:
        if item.kind == "note":
            raise KbError("笔记没有原件；直接改正文后再升版")
        file = file.expanduser().resolve()
        source = item.library.owns(file)
        if not source or not inside(file, source.path) or guard.path_secret(file):
            raise KbError("新原件要放在这个库的来源目录里")
        if not n.version:
            versions.save(plan, item.library, n, "升版前自动保存", item.level)
        n.put("原件", str(file))
        n.put("指纹", digest(file))
    elif not versions.unsaved(item.library, n):
        raise KbError(f"内容和版本 {n.version} 一样，不用升版")
    number = versions.save(plan, item.library, n, why, item.level)
    put(plan, item.library, n, seen)
    return plan, number


def switch(view: View, item: Item, number: int) -> Plan:
    """指定当前版本或回退：没存过的改动先自动存成版本。"""
    n, seen = editable(view, item)
    old = versions.get(item.library, n.id, number)
    if not view.scope.sees(old.level):
        raise KbError(f"没有版本 {number}")
    plan = Plan(f"当前版本改为 {number}", item.library, stricter(item.level, old.level))
    if versions.unsaved(item.library, n):
        versions.save(plan, item.library, n, f"改用版本 {number} 前自动保存", item.level)
    elif n.version == number:
        raise KbError(f"当前已经是版本 {number}")
    versions.restore(n, old)
    put(plan, item.library, n, seen)
    return plan


def adopt(view: View, item: Item, got: dict, how: str) -> Plan:
    """采纳整理结果。换正文前把原文存成版本。"""
    n, seen = editable(view, item)
    plan = Plan(f"采纳{how}结果", item.library, item.level)
    if "正文" in got:
        if versions.unsaved(item.library, n):
            versions.save(plan, item.library, n, "整理前的原文", item.level)
        n.body = got["正文"]
    for k in ("类型", "标签", "摘要"):
        if k in got:
            n.put(k, got[k])
    if n.get("状态") == "待整理":
        n.put("状态", "在用")
    put(plan, item.library, n, seen)
    return plan


def repair(view: View) -> list[Plan]:
    """资料卡跟上移动过或改过的原件；复制出来的笔记换新标识。"""
    plans: dict[str, Plan] = {}
    for i in view.items():
        if not i.file or not i.sig:
            continue
        n = notes.load(i.file)
        if n.bad:
            continue
        why = []
        if i.kind == "file" and i.sha and (n.get("原件") != str(i.path) or n.get("指纹") != i.sha):
            why.append("原件位置" if n.get("原件") != str(i.path) else "原件指纹")
            n.put("原件", str(i.path))
            n.put("指纹", i.sha)
        if i.kind == "note" and n.id and n.id != i.id:
            why.append("重复的标识")
            for k in ("版本",):
                n.put(k, None)
            n.put("标识", notes.new_id())
        if why:
            plan = plans.setdefault(i.library.key, Plan("修正资料卡和标识", i.library, i.level))
            plan.notes.append(f"{i.title}：更新{'、'.join(why)}")
            put(plan, i.library, n, file_hash(i.file))
    return list(plans.values())
