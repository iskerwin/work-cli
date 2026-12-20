"""档案：编号、登记、检索、接管历史文件、按指纹找回移走的文件、导出。原件始终平铺在项目文件夹里，档案只记位置和指纹。"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from . import DocError, config, db, money
from .config import Config
from .journal import Plan, file_hash

KIND = {"报价": "报价单和它的内部底价", "合同": "购销、工程、服务等合同", "协议": "补充、保密和合作协议", "底价": "单独的底价单或成本测算", "方案": "方案书和施工方案", "清单": "设备、移交等清单",
        "验收": "各类验收单和记录", "通知": "通知、函和纪要", "采购": "采购单和供应商报价", "其他": "其他文件"}
REGISTERED = ("报价", "合同", "协议", "底价")  # 默认登记，其他种类加 --register
CODE = {"报价": "BJ", "合同": "HT", "协议": "XY", "底价": "DJ", "方案": "FA", "清单": "QD", "验收": "YS", "通知": "TZ", "采购": "CG", "其他": "QT"}
CONTRACT_STATE = {"草稿": "正在起草", "待确认": "等对方回复，或历史文件等人工核对", "待签署": "内容已定，等双方签署", "已签署": "已收到双方签署件", "履行中": "正在履行（进度和付款由 project、stock 管）", "已完成": "双方义务履行完毕",
                  "已终止": "提前解除或终止", "已作废": "没有生效，不再使用"}
QUOTE_STATE = {"草稿": "正在报价", "已定稿": "已生成定稿文件", "已报出": "已发给客户", "已成交": "客户接受，可转合同", "未成交": "没有成交", "已作废": "不再使用"}
OTHER_STATE = {"草稿": "正在编写", "已定稿": "已生成定稿文件", "已作废": "不再使用"}
STATE = CONTRACT_STATE | QUOTE_STATE
FIELD = {"标题": "档案标题", "对方": "客户或供应商名称", "项目": "所属项目", "金额": "含税金额", "日期": "签订或编制日期", "到期": "到期日期，用于提醒", "备注": "补充说明", "编号": "档案编号（留空为无号）"}
COLUMN = {"标题": "title", "对方": "party_name", "项目": "project", "金额": "amount", "日期": "date", "到期": "due", "备注": "note", "编号": "no"}
ROLE = {"草稿": "对外的草稿", "内部": "内部底价，不外发", "定稿": "可以发出的定稿", "签署件": "双方签署的扫描件", "附件": "随文件一起的附件", "原件": "接管的历史文件，doc 从不改写"}
LINK = {"依据": "本份依据对方编制（如合同依据报价）", "补充": "本份补充对方（如补充协议）", "替代": "本份替代对方", "相关": "其他关联"}
NUMBERING = {"自动": "按公司、类型和月份自动编号（默认）", "无": "不编号"}
INSIDE = "内部资料"
DOCS = (".docx", ".doc", ".xlsx", ".xls", ".pdf", ".jpg", ".jpeg", ".png")


def states(kind: str) -> dict[str, str]:
    return CONTRACT_STATE if kind in ("合同", "协议") else QUOTE_STATE if kind == "报价" else OTHER_STATE


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


@dataclass(frozen=True)
class Project:
    company: str
    name: str
    folder: Path

    @property
    def subject(self) -> str:
        """广州_滨江大楼 → 滨江大楼，用作文件名的开头。"""
        return self.name.split("_", 1)[-1] if "_" in self.name else self.name


def projects(cfg: Config) -> list[Project]:
    if not cfg.root or not cfg.root.is_dir():
        return []
    return [Project(nfc(c.name), nfc(p.name), p) for c in sorted(cfg.root.iterdir()) if c.is_dir() and not c.name.startswith(".")
            for at in [c / cfg.get("客户项目目录")] if at.is_dir() for p in sorted(at.iterdir()) if p.is_dir() and not p.name.startswith(".")]


def project(cfg: Config, text: str, company: str = "") -> Project:
    """文件夹全名、路径，或只对应一个项目的关键词。"""
    cfg.need_root()
    every = [p for p in projects(cfg) if not company or p.company == company]
    word = nfc(text.rstrip("/"))
    got = [p for p in every if word in (p.name, f"{p.company}/{p.name}", nfc(str(p.folder)))]
    if not got and (at := Path(text).expanduser()).is_dir():
        got = [p for p in every if p.folder.samefile(at)]
    got = got or [p for p in every if word and word.lower() in p.name.lower()]
    if len(got) != 1:
        raise DocError(f"没有项目「{text}」" if not got else f"「{text}」对应多个项目：{'、'.join(f'{p.company}/{p.name}' for p in got[:8])}")
    return got[0]


def owner(cfg: Config, path: Path) -> Project | None:
    """文件在哪个项目里。"""
    real = path.resolve()
    return next((p for p in projects(cfg) if p.folder.resolve() in real.parents), None)


def safe(text: str) -> str:
    """能当文件名的写法。"""
    got = re.sub(r'[/\\:*?"<>|\x00-\x1f]+', " ", nfc(text)).strip(" .")
    return re.sub(r"\s+", " ", got)[:80] or "未命名"


def home(cfg: Config, p: Project | None, task: str = "文档") -> Path:
    """文件放哪里：项目文件夹（平铺），不属于项目的放导出目录。"""
    return p.folder if p else cfg.outputs() / f"{config.today()}-{safe(task)}"


# ── 编号 ─────────────────────────────

def issue(plan: Plan, cfg: Config, company: str, kind: str, how: str = "自动", project: str = "") -> str:
    """how：自动、无，或直接写编号（手工，或 stock、客户给的编号）。"""
    if how == "无":
        return ""
    if how not in ("", "自动"):
        no = how.strip()
        if not no or len(no) > 60 or re.search(r"[\s/\\]", no):
            raise DocError("编号不能有空格和斜杠，最长 60 个字")
        if old := by_no(no, company, kind):
            raise DocError(f"{company or '（无公司）'}的{kind}已经有编号 {no}：{old['title']}；修订用原来那份，不另建")
        return no
    today, get = config.today(), lambda k: cfg.get(k, company, project)
    period = {"年月": f"{today:%Y%m}", "年": f"{today:%Y}", "连续": ""}[get("编号重置")]
    key = "|".join((company, kind, get("编号重置"), period))
    made = next((s.new for s in plan.steps if s.kind == "row" and s.path == f"counter/{key}"), None) or db.get("counter", key)
    n = made["n"] if made else 0
    words = {"公司": get("公司代号"), "类型": CODE[kind], "年": f"{today:%Y}", "年月": f"{today:%Y%m}"}
    while True:
        n += 1
        no = re.sub(r"\{序号(?::(\d))?\}", lambda m: str(n).zfill(int(m[1] or 0)), get("编号格式"))
        no = re.sub(r"\{(公司|类型|年月|年)\}", lambda m: words[m[1]], no).strip("-_")
        if not by_no(no, company, kind):
            break
    plan.row("counter", key, {"n": n})
    return no


def by_no(no: str, company: str, kind: str) -> dict | None:
    return db.one("SELECT * FROM archive WHERE no=? AND company=? AND kind=?", no, company, kind)


def find(text: str, kind: str = "") -> dict:
    """按编号、内部 ID 开头，或只对应一份的标题关键词。"""
    if not text:
        raise DocError("写档案编号或标题")
    where, args = (" AND kind=?", [kind]) if kind else ("", [])
    for sql, v in (("no=?", text), ("id LIKE ?", f"{text}%") if re.fullmatch(r"[0-9a-f]{6,32}", text) else ("title=?", text), ("title LIKE ? ESCAPE '\\'", f"%{_like(text)}%")):
        got = db.rows(f"SELECT * FROM archive WHERE {sql}{where} ORDER BY date DESC", v, *args)
        if len(got) == 1:
            return got[0]
        if got:
            raise DocError(f"「{text}」对应多份：{'、'.join(f'{label(g)}（{g['kind']} {g['title']}）' for g in got[:6])}；用编号或短 ID")
    raise DocError(f"没有{kind or '档案'}「{text}」；doc list --archive 查看全部")


def label(a: dict) -> str:
    return a["no"] or a["id"][:8]


def _like(text: str) -> str:
    return re.sub(r"([%_\\])", r"\\\1", text)


# ── 登记 ─────────────────────────────

def register(plan: Plan, kind: str, title: str, *, company: str = "", no: str = "", project: Project | None = None, party: dict | None = None, party_name: str = "", state: str = "草稿",
             amount: Decimal | str | None = None, date: str = "", due: str = "", note: str = "", data: dict | None = None) -> str:
    key, now = db.new_id(), db.now()
    plan.row("archive", key, {"no": no, "kind": kind, "company": company, "title": title, "project": project.name if project else "", "folder": str(project.folder) if project else "",
                              "party": (party or {}).get("编号", ""), "party_name": (party or {}).get("名称", "") or party_name, "state": state, "amount": "" if amount in (None, "") else str(amount),
                              "date": date or config.today().isoformat(), "due": due, "note": note, "data": db.dump(data or {}), "created": now, "updated": now}, f"登记{kind} {no or title}")
    return key


def add_version(plan: Plan, key: str, data: dict, note: str = "") -> int:
    n = (db.one("SELECT max(n) n FROM version WHERE archive=?", key) or {}).get("n") or 0
    n += 1 + sum(1 for s in plan.steps if s.kind == "row" and s.path.startswith("version/") and s.new["archive"] == key)
    plan.row("version", db.new_id(), {"archive": key, "n": n, "note": note, "data": db.dump(data), "created": db.now()}, f"第 {n} 版{f'：{note}' if note else ''}")
    return n


def add_file(plan: Plan, key: str, n: int, role: str, path: Path, data: bytes | str) -> None:
    """data：内容，或已经算好的指纹。同一位置的同一种文件更新原来那条。"""
    sha = data if isinstance(data, str) else hashlib.sha256(data).hexdigest()
    old = db.one("SELECT id FROM file WHERE archive=? AND role=? AND path=?", key, role, str(path))
    plan.row("file", old["id"] if old else db.new_id(), {"archive": key, "n": n, "role": role, "path": str(path), "sha256": sha, "created": db.now()})


def update(plan: Plan, a: dict, why: str = "", **values) -> None:
    plan.row("archive", a["id"], {**values, "updated": db.now()}, why)


def files(key: str) -> list[dict]:
    return db.rows("SELECT * FROM file WHERE archive=? ORDER BY n DESC, role", key)


def versions(key: str) -> list[dict]:
    return db.rows("SELECT * FROM version WHERE archive=? ORDER BY n", key)


def version(a: dict, n: str | int = 0) -> dict:
    rows = versions(a["id"])
    got = next((v for v in rows if v["n"] == int(n)), None) if n else (rows[-1] if rows else None)
    if got is None:
        raise DocError(f"{label(a)} 没有第 {n} 版" if n else f"{label(a)} 还没有版本")
    return got


def links(key: str) -> list[dict]:
    return db.rows("SELECT l.kind, l.a=? AS mine, x.* FROM link l JOIN archive x ON x.id=CASE WHEN l.a=? THEN l.b ELSE l.a END WHERE l.a=? OR l.b=?", key, key, key, key)


def link(plan: Plan, a: dict, b: dict, kind: str) -> None:
    if kind not in LINK:
        raise DocError(f"关联可选：{'、'.join(LINK)}")
    if a["id"] == b["id"]:
        raise DocError("不能和自己关联")
    if not db.one("SELECT id FROM link WHERE a=? AND b=? AND kind=?", a["id"], b["id"], kind):
        plan.row("link", db.new_id(), {"a": a["id"], "b": b["id"], "kind": kind}, f"{label(a)} {kind} {label(b)}")


def edit(plan: Plan, a: dict, values: dict[str, str], state: str = "") -> None:
    new = {}
    for k, v in values.items():
        if k not in FIELD:
            raise DocError(f"没有字段「{k}」，可用：{'、'.join(FIELD)}")
        if k == "金额" and v:
            v = str(money.cents(money.num(v, "金额") or Decimal(0)))
        if k in ("日期", "到期") and v:
            v = day(v)
        if k == "编号" and v and v != a["no"]:
            v = issue(plan, config.load(), a["company"], a["kind"], v)
        new[COLUMN[k]] = v
    if state:
        if state not in states(a["kind"]):
            raise DocError(f"{a['kind']}的状态可选：{'、'.join(states(a['kind']))}")
        if state in ("已签署", "履行中", "已完成") and a["kind"] in ("合同", "协议") and not any(f["role"] == "签署件" for f in files(a["id"])):
            raise DocError(f"还没有登记签署件，不能改为{state}；先 doc contract sign {label(a)} <签署件>")
        new["state"] = state
    if new := {k: v for k, v in new.items() if a[k] != v}:
        update(plan, a, f"修改{a['kind']} {label(a)}", **new)


def day(text: str) -> str:
    m = re.fullmatch(r"\s*(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?\s*", text)
    try:
        return datetime(int(m[1]), int(m[2]), int(m[3])).date().isoformat() if m else datetime.fromisoformat(text).date().isoformat()
    except ValueError:
        raise DocError(f"日期「{text}」不对，写成 2026-12-31") from None


# ── 检索 ─────────────────────────────

def search(words: str = "", *, kind: str = "", company: str = "", project: str = "", state: str = "", since: str = "", until: str = "") -> list[dict]:
    """空格分隔的词都要出现：编号、标题、对方、项目、备注，或明细和内容里。"""
    sql, args = "SELECT * FROM archive WHERE 1", []
    for col, v in (("kind", kind), ("company", company), ("state", state)):
        if v:
            sql, args = sql + f" AND {col}=?", [*args, v]
    if project:
        sql, args = sql + " AND project LIKE ? ESCAPE '\\'", [*args, f"%{_like(project)}%"]
    if since:
        sql, args = sql + " AND date>=?", [*args, day(since)]
    if until:
        sql, args = sql + " AND date<=?", [*args, day(until)]
    for w in words.split():
        sql += " AND (" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in ("no", "title", "party_name", "project", "note", "data")) + ")"
        args += [f"%{_like(w)}%"] * 6
    return db.rows(sql + " ORDER BY date DESC, created DESC", *args)


def reminders(cfg: Config) -> list[tuple[dict, str]]:
    """到期、待签署太久。履约进度和付款归 project、stock 管。"""
    out, today = [], config.today()
    for a in db.rows("SELECT * FROM archive WHERE state NOT IN ('已完成','已终止','已作废','未成交')"):
        if a["due"]:
            left = (datetime.fromisoformat(a["due"]).date() - today).days
            if left <= int(cfg.get("提醒天数")):
                out.append((a, f"已到期 {-left} 天" if left < 0 else "今天到期" if not left else f"{left} 天后到期"))
        if a["state"] in ("待签署", "待确认") and (n := (today - datetime.fromisoformat(a["updated"]).date()).days) >= 14:
            out.append((a, f"{a['state']}已经 {n} 天"))
    return out


# ── 文件在不在 ─────────────────────────────

def locate(cfg: Config, f: dict) -> Path | None:
    """登记的位置没有了，就按指纹在项目、公司文件夹里找。"""
    at = Path(f["path"])
    if at.is_file():
        return at
    a = db.get("archive", f["archive"])
    seen: set[Path] = set()
    for base in (Path(a["folder"]) if a["folder"] else None, at.parent, cfg.root / a["company"] if cfg.root and a["company"] else None):
        if not base or not base.is_dir() or base == Path.home():
            continue
        for p in base.rglob(f"*{at.suffix}"):
            if p not in seen and p.is_file():
                seen.add(p)
                if file_hash(p) == f["sha256"]:
                    return p
    return None


def relocate(cfg: Config, rows: list[dict]) -> tuple[Plan, list[str]]:
    plan, lost = Plan("找回移动过的文件"), []
    for a in rows:
        for f in files(a["id"]):
            at = locate(cfg, f)
            if at is None:
                lost.append(f"{label(a)} {f['role']} {f['path']}")
            elif str(at) != f["path"]:
                plan.row("file", f["id"], {"path": str(at)}, f"{label(a)} {f['role']}：{f['path']} → {at}")
    return plan, lost


def changed(cfg: Config, key: str) -> list[str]:
    """登记之后又被改过的文件。"""
    return [f"{f['role']} {f['path']}" for f in files(key) if Path(f["path"]).is_file() and file_hash(Path(f["path"])) != f["sha256"]]


# ── 接管历史文件 ─────────────────────────────

def guess(path: Path) -> dict:
    """从文件名和正文认种类、编号、金额、对方和日期；认不出的留空，不猜。"""
    from . import library

    name = nfc(path.stem)
    text = ""
    try:
        if path.suffix.lower() in (".docx", ".xlsx"):
            text = "\n".join(library.plain(path)[:300])
        elif path.suffix.lower() == ".pdf":
            from pypdf import PdfReader
            text = "\n".join(p.extract_text() or "" for p in PdfReader(path).pages[:5])
    except Exception:  # 坏文件照样能登记，只是认不出内容
        text = ""
    kind = next((k for k, rx in (("底价", r"底价|成本测算|成本表"), ("报价", r"报价|工程量清单"), ("协议", r"协议"), ("合同", r"合同"), ("采购", r"采购单|询价"), ("方案", r"方案"), ("验收", r"验收"),
                                 ("清单", r"清单"), ("通知", r"通知|纪要|函$")) if re.search(rx, name)), "")
    kind = kind or next((k for k, rx in (("合同", r"合\s*同\s*编号|甲方.{0,80}乙方"), ("报价", r"报价")) if re.search(rx, text[:800], re.S)), "其他")
    no = m[1] if (m := re.search(r"(?:合同|报价|协议)?编\s*号\s*[：:]\s*([A-Za-z0-9][\w\-（）()]{2,40})", text)) else ""
    amounts = [money.num(x) for x in re.findall(r"(?:总价|总额|合计|总计)[^\d¥￥\n]{0,40}[¥￥]?\s*([\d,]{1,15}\.\d{2})(?!\d)", text)]
    dates = re.findall(r"(\d{4})[-年./](\d{1,2})[-月./](\d{1,2})", name) or re.findall(r"(?:签订日期|报价日期|日期)\s*[：:]?\s*(\d{4})\s*[-年./]\s*(\d{1,2})\s*[-月./]\s*(\d{1,2})", text)
    if not dates and (m := re.search(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])([0-2]\d|3[01])(?!\d)", name)):
        dates = [m.groups()]
    try:
        when = day("-".join(dates[0])) if dates else datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
    except DocError:
        when = datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
    party = m[1].strip() if (m := re.search(r"(?:客户|甲方|买方)(?:（[^）]*）)?\s*[：:]\s*([^\s，,。；;|【】]{4,40})", text)) else ""
    return {"kind": kind, "no": no, "amount": amounts[-1] if amounts and len(set(amounts)) == 1 else None, "date": when, "party": party}


def adopt(cfg: Config, paths: list[Path], every: bool = False) -> tuple[list[Plan], list[str]]:
    """登记已有的文件，不移动、不改名。同一内容只登记一次；编号已有的算那一份的新版本。"""
    plans, notes, seen = [], [], set()
    for path in paths:
        sha = file_hash(path)
        if sha is None:
            raise DocError(f"没有 {path}")
        if sha in seen:
            notes.append(f"{path.name} 和前面的一份内容相同，跳过")
            continue
        seen.add(sha)
        if old := db.one("SELECT a.*, f.id fid, f.path FROM file f JOIN archive a ON a.id=f.archive WHERE f.sha256=?", sha):
            if old["path"] != str(path) and not Path(old["path"]).exists():
                plan = Plan(f"更新 {label(old)} 的位置", old["project"])
                plan.row("file", old["fid"], {"path": str(path)}, f"{old['path']} → {path}")
                plans.append(plan)
            else:
                notes.append(f"{path.name} 已经登记在 {label(old)} {old['title']}，跳过")
            continue
        g, p = guess(path), owner(cfg, path)
        if g["kind"] not in REGISTERED and not every:
            notes.append(f"{path.name} 看起来是{g['kind']}，默认不登记；要登记加 --register")
            continue
        company = p.company if p else cfg.get("所属公司")
        kind = g["kind"]
        plan = Plan(f"接管 {path.name}", p.name if p else "")
        same = by_no(g["no"], company, kind) if g["no"] else None
        if not same and g["no"]:
            same = next(({"id": s.path.split("/")[1], **s.new} for q in plans for s in q.steps if s.kind == "row" and s.path.startswith("archive/") and (s.new["no"], s.new["company"], s.new["kind"]) == (g["no"], company, kind)), None)
        # 文件名里的 已签、盖章、扫描 说明不了真的签过：一律按原件登记，签署只能由人用 contract sign 确认
        role = "内部" if kind == "底价" else "原件"
        if same:
            here = versions(same["id"])
            if any(db.load(v["data"]) for v in here):  # doc 生成的档案：只多登记一份文件，不动现有版本的内容
                add_file(plan, same["id"], here[-1]["n"], role, path, sha)
                plan.notes.append(f"编号和 {label(same)} {same['title']} 相同，登记为它的原件，版本和状态不变")
            else:
                n = add_version(plan, same["id"], {}, f"接管 {path.name}") + sum(1 for q in plans for s in q.steps if s.kind == "row" and s.path.startswith("version/") and s.new["archive"] == same["id"])
                next(s for s in plan.steps if s.path.startswith("version/")).new["n"] = n
                add_file(plan, same["id"], n, role, path, sha)
        else:
            state = "待确认" if kind in ("合同", "协议") else "已定稿"
            key = register(plan, kind, path.stem, company=company, no=g["no"], project=p, party_name=g["party"], state=state, amount=g["amount"], date=g["date"], note="接管的历史文件，信息按文件推测")
            add_version(plan, key, {}, f"接管 {path.name}")
            add_file(plan, key, 1, role, path, sha)
        if kind in ("合同", "协议"):
            plan.notes.append("没有认定是否签署；核对双方签字盖章后，用 doc contract sign <编号> <文件> 确认")
        if kind == "底价" and p and INSIDE not in path.parts:
            plan.notes.append(f"{path.name} 是内部成本，建议放进 {INSIDE}/（这里不移动）")
        plans.append(plan)
    return plans, notes


def candidates(folder: Path) -> list[Path]:
    """文件夹里能登记的文件，含「内部资料」。"""
    return [p for p in sorted(folder.rglob("*")) if p.is_file() and p.suffix.lower() in DOCS and not p.name.startswith((".", "~$"))
            and not any(d.startswith(".") for d in p.relative_to(folder).parts[:-1])]


# ── 导出 ─────────────────────────────

def excel(rows: list[dict]) -> bytes:
    from .engine.make_xlsx import MONEY, Sheet, to_bytes

    head = [("编号", 18), ("种类", 8), ("标题", 34), ("公司", 18), ("对方", 26), ("项目", 24), ("状态", 9), ("含税金额（元）", 15), ("日期", 12), ("到期", 12), ("版本", 6), ("备注", 24)]
    s = Sheet("档案", [w for _, w in head])
    s.title("文档档案")
    s.head([h for h, _ in head])
    for a in rows:
        s.next(s.fit([a["title"], a["party_name"], a["note"]], [34, 26, 24]))
        n = len(versions(a["id"]))
        for i, v in enumerate([a["no"], a["kind"], a["title"], a["company"], a["party_name"], a["project"], a["state"], Decimal(a["amount"]) if a["amount"] else None, a["date"], a["due"], n, a["note"]], 1):
            s.put(i, v, h="right" if i in (8, 11) else "left", fmt=MONEY if i == 8 else "@" if i == 1 else None)
    s.ws.auto_filter.ref = f"A2:L{max(2, s.row)}"
    s.wb.properties.creator = ""
    return to_bytes(s.wb)
