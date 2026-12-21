"""The home folder: what is in it, which invoice each file is, and what each one is used for.

    待分配/                         collected, not used yet
    YYYYMM/定额报销/  YYYYMM/费用报销/    a month's invoices; 费用报销 also holds YYYYMM报销.xlsx
    打包/                           the ZIPs to hand in
    已报销/YYYY/YYYYMM/…             paid, locked

Folders made by the earlier tool (<报销人>_YYYYMM_定额报销（…元）, 报销发票, 补贴替票, with a ZIP beside them) are read
where they are. Whatever is on disk but not in the records is added to them from its place, which is also how lost
records are rebuilt."""

from __future__ import annotations

import copy
import json
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from . import config, invoice, store
from .base import CLAIM, KINDS, QUOTA, Stop, file_sha, sha, state_dir, yuan
from .config import Config

POOL, PACKS, SUBMITTED, PAID = "待分配", "打包", "已提交", "已报销"
LEGACY = re.compile(r"^.+?_(20\d{4})_(定额报销|补贴替票|报销发票|费用报销)(?:（.*）)?$")
MONTH = re.compile(r"20\d\d(?:0[1-9]|1[0-2])")
INVOICE_EXT = (*invoice.TEXTUAL, *invoice.IMAGES)
# a package's state
UNKNOWN, NOT_YET, HANDED, PAID_STATE = "unknown", "not-submitted", "submitted", "paid"
STATE_NAME = {UNKNOWN: "没记录交没交", NOT_YET: "未交财务", HANDED: "已交财务", PAID_STATE: "已报销"}


@dataclass(frozen=True)
class Place:
    use: str  # POOL or one of KINDS
    month: str = ""
    paid: bool = False
    legacy: str = ""  # the earlier tool's folder, relative to home


@dataclass
class Problem:
    code: str  # duplicate, missing, changed, issue, package, unread, unseen, records
    path: str
    text: str
    months: set[str] = field(default_factory=set)


def place(rel: str) -> Place | None:
    """What a file's place in the home folder says it is used for."""
    parts = Path(rel.split("!")[0]).parts
    if parts[0] in (POOL, config.READY):
        return Place(parts[0])
    paid = parts[0] == PAID
    filed = parts[0] in (PAID, SUBMITTED, config.OPEN)
    rest = parts[1:] if filed else parts
    if filed and rest and re.fullmatch(r"20\d\d", rest[0]):
        rest = rest[1:]
    head = list(parts[:len(parts) - len(rest)])
    if not rest:
        return None
    if MONTH.fullmatch(rest[0]) and len(rest) > 1:
        if rest[1] in KINDS:
            return Place(rest[1], rest[0], paid)
        head, rest = [*head, rest[0]], rest[1:]
    if rest and (m := LEGACY.match(rest[0].removesuffix(".zip"))):
        return Place(QUOTA if m.group(2) in (QUOTA, "补贴替票") else CLAIM, m.group(1), paid,
                     "/".join([*head, rest[0].removesuffix(".zip")]))
    return None


def key(month: str, kind: str) -> str:
    return f"{month}/{kind}"


def folder_for(use: str, month: str = "") -> str:
    if use in (POOL, config.READY):
        return use
    return f"{month}/{use}" if config.LEGACY else f"{config.OPEN}/{month}/{use}"


def stem(day, seller, category, amount):
    cash = f"{yuan(amount)}元"
    if config.LEGACY:
        return "发票金额" + cash
    fields = [day.replace("-", ""), seller, category, cash]
    return "_".join(re.sub(r"[/\\:\x00-\x1f]", "-", t.strip())[:30] for t in fields if t).lstrip(".")


class Reader:
    """Reads files as invoices, remembering them by path, size, time, company and reader version."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.path = state_dir() / "parsed.json"
        self.tag = sha(f"{invoice.VERSION}|{cfg.company}|{cfg.tax_id}".encode())[:12]
        try:
            self.cache = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.cache = {}
        self.used: dict[str, dict] = {}

    def bytes(self, name: str, data: bytes) -> invoice.Doc | None:
        return invoice.read(name, data, self.cfg.company, self.cfg.tax_id)

    def file(self, p: Path) -> tuple[invoice.Doc | None, str]:
        """(what it says, its sha256)"""
        st = p.stat()
        k = f"{self.tag}|{p}|{st.st_size}|{st.st_mtime_ns}"
        hit = self.used.get(k) or self.cache.get(k)
        if not hit:  # one that was not seen is kept for this run only
            data = p.read_bytes()
            d = self.bytes(p.name, data)
            hit = {"doc": d.json() if d else None, "sha": sha(data)}
        self.used[k] = hit
        return (invoice.Doc(**copy.deepcopy(hit["doc"])) if hit["doc"] else None), hit["sha"]

    def save(self) -> None:
        """Only commands that write call this: looking leaves nothing behind."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        seen = {k: v for k, v in self.used.items() if not (v["doc"] or {}).get("unseen")}
        tmp.write_text(json.dumps(seen, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)


@dataclass
class State:
    cfg: Config
    home: Path
    rec: dict
    reader: Reader
    problems: list[Problem] = field(default_factory=list)
    blocked: str = ""  # why nothing may be written yet: what is known of the invoices is not enough to assign them
    restored: bool = False  # records.json was gone; these are from the backup known to be its last content

    # ── reading the records ──

    @property
    def invoices(self) -> dict[str, dict]:
        return self.rec["invoices"]

    @property
    def claims(self) -> dict[str, dict]:
        return self.rec["claims"]

    @property
    def packages(self) -> dict[str, dict]:
        return self.rec["packages"]

    def used_for(self, kind: str, month: str) -> list[str]:
        return [i for i, v in self.invoices.items() if v["use"] == kind and v["month"] == month]

    def total(self, kind: str, month: str) -> int:
        return sum(self.invoices[i]["amount"] or 0 for i in self.used_for(kind, month))

    def free(self) -> list[str]:
        """Collected, sound, neither used nor kept back."""
        return [i for i, v in self.invoices.items() if v["use"] == (POOL if config.LEGACY else config.READY) and not v.get("reserve") and sound(v)]

    def expenses(self, month: str) -> int:
        return sum(r["amount"] for r in self.claims[month]["rows"] if not r["income"])

    def quota_months(self, until: str, first: str | None = None) -> list[str]:
        """Months from the first with 定额报销 (or `first`) to `until`, in order."""
        from .base import months

        known = [v["month"] for v in self.invoices.values() if v["use"] == QUOTA]
        known += [k.split("/")[0] for k in self.packages if k.endswith(QUOTA)]
        return months(first or min(known, default=until), until)

    def quota_open(self, month: str) -> bool:
        """Whether invoices may still be added to the month's 定额报销 without undoing anything."""
        return key(month, QUOTA) not in self.packages and self.total(QUOTA, month) < self.cfg.amount

    # ── changing them ──

    def settle(self, txn: store.Txn) -> None:
        """Move every invoice whose files are not where its use says they belong."""
        for id_, inv in self.invoices.items():
            at = place(inv["files"][0]["path"])
            if at and at.use == inv["use"] and at.month == inv["month"]:
                continue
            self.move(txn, id_, folder_for(inv["use"], inv["month"]))

    def move(self, txn: store.Txn, id_: str, folder: str) -> None:
        inv = self.invoices[id_]
        target = self.home / folder
        s = txn.stem(target, stem(inv["day"], inv.get("seller", ""), inv["category"], inv["amount"]), [])
        for n, f in enumerate(inv["files"]):
            ext = Path(f["path"]).suffix.lower().replace(".jpeg", ".jpg")
            dst = target / (s + ext)
            if dst in txn._coming:  # two files of one format (an invoice and its itinerary)
                dst = target / f"{s}-{n}{ext}"
            txn.move(self.home / f["path"], dst)
            f["path"] = dst.relative_to(self.home).as_posix()


def sound(inv: dict) -> bool:
    return not inv["issues"] and bool(inv["amount"]) and not any("!" in f["path"] for f in inv["files"])


def ref(id_: str) -> str:
    """How an invoice is named to the user: its number's last eight digits, or 图- and the start of its fingerprint."""
    return f"图-{id_[5:11]}" if id_.startswith("file:") else id_[-8:]


def find(st: State, text: str) -> str:
    """The invoice the user means by a number or the end of one; Stop when none or several."""
    from .base import Stop

    t = text.strip().removeprefix("图-")
    hits = [i for i in st.invoices if i == t] or [i for i in st.invoices if len(t) >= 4 and (i.endswith(t) or i.startswith("file:" + t))]
    if len(hits) != 1:
        raise Stop(f"没有收到票号为 {text} 的发票" if not hits else f"票号 {text} 对上 {len(hits)} 张，多写几位")
    return hits[0]


def describe(id_: str, inv: dict) -> str:
    return f"{ref(id_)}｜{inv['day'] or '日期未知'}｜{inv['category'] or '其他'}｜{yuan(inv['amount'] or 0)} 元"


def new_invoice(doc: invoice.Doc, files: list[dict], use: str = POOL, month: str = "", origin: list[str] | None = None) -> dict:
    return {"number": doc.number, "code": doc.code, "amount": doc.amount, "day": doc.day, "category": doc.category, "seller": doc.seller,
            "issues": doc.issues, "use": use, "month": month, "files": files, "origin": origin or []}


def entry(home: Path, p: Path, digest: str) -> dict:
    st = p.stat()
    return {"path": p.relative_to(home).as_posix(), "sha": digest, "size": st.st_size, "mtime": st.st_mtime_ns}


def zip_members(p: Path, limit: int = 300_000_000) -> list[tuple[str, bytes]]:
    """The invoice-like files in a ZIP, by name; names are only labels, nothing is written by them."""
    out, size = [], 0
    with zipfile.ZipFile(p) as z:
        for i in z.infolist():
            name = i.filename if i.flag_bits & 0x800 else _gbk(i.filename)
            base = name.rsplit("/", 1)[-1]
            if i.is_dir() or base.startswith(".") or "__MACOSX" in name or not base.lower().endswith((*INVOICE_EXT, ".xlsx")):
                continue
            size += i.file_size
            if size > limit:
                raise ValueError("解压后超过 300 MB")
            out.append((name, z.read(i)))
    return out


def _gbk(name: str) -> str:
    try:
        return name.encode("cp437").decode("gbk")
    except UnicodeError:
        return name


def same_as_zip(folder: Path, packed: Path) -> bool:
    """Whether a ZIP the earlier tool made still holds exactly what its folder holds."""
    try:
        with zipfile.ZipFile(packed) as z:
            inside = sorted(i.CRC for i in z.infolist() if not i.is_dir() and not i.filename.rsplit("/", 1)[-1].startswith("."))
    except (OSError, zipfile.BadZipFile):
        return False
    return inside == sorted(zlib.crc32(f.read_bytes()) for f in folder.rglob("*") if f.is_file() and not f.name.startswith("."))


# ── loading: the records, brought in line with what is on disk ──


def load(cfg: Config, chosen: dict | None = None) -> State:
    """`chosen`: records the user picked for a lost records.json (a backup, or empty ones to start from the files)."""
    from . import book

    home = cfg.need()
    rec, origin = (chosen, "") if chosen is not None else store.find(home)
    st = State(cfg, home, rec, Reader(cfg))
    if config.LEGACY and (home / config.OPEN).exists():
        raise Stop("当前目录已使用人工分票，请关闭 REIMB_LEGACY")
    known = {f["path"]: (i, f) for i, v in st.invoices.items() for f in v["files"]}
    on_disk, zips, fresh = [], [], []
    for p in sorted(home.rglob("*")):
        rel = p.relative_to(home)
        if any(x.startswith(".") for x in rel.parts) or p.is_symlink() or not p.is_file():
            continue
        if p.suffix.lower() == ".zip":
            zips.append(p)
        elif p.suffix.lower() in INVOICE_EXT and place(rel.as_posix()):
            on_disk.append(p)

    present = {p.relative_to(home).as_posix() for p in on_disk}
    for p in on_disk:
        rel = p.relative_to(home).as_posix()
        if rel not in known:
            fresh.append((p, rel))
            continue
        id_, f = known[rel]
        s = p.stat()
        if (s.st_size, s.st_mtime_ns) != (f["size"], f["mtime"]):
            if file_sha(p) == f["sha"]:
                f.update(size=s.st_size, mtime=s.st_mtime_ns)
            else:
                st.problems.append(Problem("changed", rel, "原件内容被改过", {st.invoices[id_]["month"]}))
    gone = {f["sha"]: (i, f) for path, (i, f) in known.items() if path not in present and "!" not in path}

    moved = set()
    for p, rel in fresh:
        doc, digest = st.reader.file(p)
        if doc and doc.unseen and digest not in gone:
            st.problems.append(Problem("unseen", rel, f"图片没有识别成功（{doc.unseen}）", {place(rel).month}))
            continue
        if digest in gone:  # moved by hand: the records follow the file, its use stays
            id_, f = gone.pop(digest)
            if not config.LEGACY:
                moved.add(id_)
                f["_old"] = f["path"]
            f.update(entry(home, p, digest))
            at, inv = place(rel), st.invoices[id_]
            if config.LEGACY and (at.use, at.month) != (inv["use"], inv["month"]):
                st.problems.append(Problem("changed", rel, f"被手工移过，记录里它用于 {inv['month']} {inv['use']}", {inv["month"], at.month}))
            continue
        if doc is None:
            doc = invoice.Doc(amount=invoice.amount_in_name(p.name), manual=True, issues=["认不出是发票"])
            sibling = next((i for i, v in st.invoices.items() for f in v["files"]
                            if Path(f["path"]).with_suffix("") == Path(rel).with_suffix("")), None)
            if sibling or doc.amount is None:
                if sibling:
                    st.invoices[sibling]["files"].append(entry(home, p, digest))
                else:
                    st.problems.append(Problem("unread", rel, "认不出是发票", {place(rel).month}))
                continue
        _adopt(st, doc, rel, entry(home, p, digest), digest)

    for id_ in moved:
        v = st.invoices[id_]
        destinations = {(place(f["path"]).use, place(f["path"]).month) for f in v["files"]}
        old_paths = [f.pop("_old", f["path"]) for f in v["files"]]
        old_use = v["use"]
        locked = key(v["month"], old_use) in st.packages or old_use == QUOTA
        if len(destinations) != 1:
            st.blocked = f"{ref(id_)} 同一张票的文件分散在不同目录，请放在一起"
            continue
        use, m = destinations.pop()
        if (use, m) == (old_use, v["month"]) and not locked and all(
                Path(f["path"]).parent == Path(old).parent for f, old in zip(v["files"], old_paths)):
            continue
        if locked or key(m, use) in st.packages or any(
            Path(f["path"]).parent.as_posix() != folder_for(use, m) or Path(old).parts[0] in (PAID, SUBMITTED)
            for f, old in zip(v["files"], old_paths)
        ) or use not in (POOL, config.READY, CLAIM):
            st.blocked = f"{ref(id_)} 不允许直接移到此目录，请放回 {old_paths[0]}"
            continue
        v.update(use=use, month=m)
        v.pop("reserve", None)
        for c in st.claims.values():
            for r in c["rows"]:
                if id_ in r["inv"]:
                    r.update(inv=[], state="wait", basis="发票已移出")
    if st.blocked:
        st.problems.append(Problem("changed", "", st.blocked, set()))

    for id_, f in gone.values():
        v = st.invoices[id_]
        what = "还在 iCloud，没下载到本机" if (home / f["path"]).with_name(f".{Path(f['path']).name}.icloud").exists() else "原件不见了"
        st.problems.append(Problem("missing", f["path"], what, {v["month"]}))

    for p in zips:  # the earlier tool's, and this one's
        _adopt_zip(st, p)
    if not config.LEGACY:
        from .manual import refresh
        refresh(st)
    for v in st.invoices.values():  # A filed invoice stays locked even without the ZIP.
        at = place(v["files"][0]["path"])
        submitted = v["files"][0]["path"].startswith(SUBMITTED + "/")
        if (at.paid or submitted) and key(v["month"], v["use"]) not in st.packages:
            where = Path(v["files"][0]["path"]).parent.as_posix()
            st.packages[key(v["month"], v["use"])] = {"file": at.legacy or where, "sha": "", "total": None, "manifest": None, "state": HANDED if submitted else PAID_STATE, "at": ""}
    for k, pkg in st.packages.items():
        if not (home / pkg["file"]).exists():
            st.problems.append(Problem("package", pkg["file"], "打好的包不见了", {k.split("/")[0]}))
    sheets = sorted(home.glob(f"{MONTH_GLOB}/{CLAIM}/*报销.xlsx"))
    for folder in (PAID, SUBMITTED):
        sheets.extend(sorted(home.glob(f"{folder}/20*/{MONTH_GLOB}/{CLAIM}/*报销.xlsx")))
    for p in sheets:
        month = p.parent.parent.name
        if month not in st.claims:  # records lost: the sheet is the import, its rows are matched again
            rows = book.read(p).rows
            st.claims[month] = {"rows": rows, "book": p.relative_to(home).as_posix(), "sha": file_sha(p), "source": p.name, "at": "", "made": book.rows_hash(rows)}
            for r in rows:
                r["state"] = "wait" if book.wants_invoice(r) else "none"
            mine = st.used_for(CLAIM, month)
            for r in (r for r in rows if r["state"] == "wait"):  # the folder's invoices belong to these rows
                if hit := next((i for i in mine if st.invoices[i]["amount"] == r["amount"]), None):
                    mine.remove(hit)
                    r.update(inv=[hit], basis="记录丢失后按文件重建", state="done")
    for v in st.invoices.values():
        if v["use"] == CLAIM and (at := place(v["files"][0]["path"])) and at.legacy and v["month"] not in st.claims:
            st.claims[v["month"]] = {"legacy": True, "rows": [], "book": "", "sha": "", "source": at.legacy, "at": ""}

    # files in this tool's own layout were put there by a run (or a person) whose decisions records.json held
    ours = any(not place(rel).legacy for _, rel in fresh) or any(PACKS in p.relative_to(home).parts for p in zips)
    if origin == "backup" and (fresh or any(p.code in ("changed", "missing") for p in st.problems)):
        origin = "lost"  # the files moved on after that backup, or were touched since
    if origin == "lost" or origin == "new" and ours:
        st.blocked = LOST
        st.problems.append(Problem("records", f"{store.META}/records.json", "记录不见了"))
    elif origin == "backup":
        st.restored = True
    if not st.blocked and (n := sum(p.code == "unseen" for p in st.problems)):
        st.blocked = f"主目录里有 {n} 张图片没识别成功，合计和查重都不完整，先不改文件。等图片识别恢复后再运行"
    return st


LOST = ("记录（.reimb/records.json）不见了：哪些票留给实报、哪些包已交财务、哪些冲正过，光看文件看不出来，所以先不改任何文件。"
        "\n先恢复：reimb folder recover（-n 只看）")


MONTH_GLOB = "20[0-9][0-9][01][0-9]"


def _adopt(st: State, doc: invoice.Doc, rel: str, file: dict, digest: str) -> None:
    """A file found in the home folder that the records don't have."""
    at = place(rel)
    id_ = doc.id or f"file:{digest[:16]}"
    if doc.amount is None:
        doc.amount = invoice.amount_in_name(Path(rel).name)
    old = st.invoices.get(id_)
    if not old:
        issues = [] if doc.manual and doc.amount and at.use not in (POOL, config.READY) else doc.issues  # someone filed it by its name
        if at.paid or at.legacy:  # used under the rules of its day: counted as it was
            if doc.issues and not doc.manual and not at.paid:
                st.problems.append(Problem("issue", rel, "；".join(doc.issues), {at.month}))
            issues = [] if doc.amount else ["读不到金额"]
        st.invoices[id_] = {**new_invoice(doc, [file], at.use, at.month), "issues": issues}
        if issues:
            st.problems.append(Problem("issue", rel, "；".join(issues), {at.month}))
        return
    first = place(old["files"][0]["path"])
    ext = Path(rel).suffix.lower()
    if digest not in {f["sha"] for f in old["files"]} and (first.use, first.month, first.legacy) == (at.use, at.month, at.legacy) \
            and ext not in {Path(f["path"]).suffix.lower() for f in old["files"]}:
        old["files"].append(file)
        if old["amount"] is None:
            old["amount"] = doc.amount
        elif doc.amount is not None and doc.amount != old["amount"]:
            st.problems.append(Problem("issue", rel, f"和同一张票的另一种格式金额不同（{yuan(doc.amount)} / {yuan(old['amount'])}）", {at.month}))
        return
    other = old["files"][0]["path"]
    st.problems.append(Problem("duplicate", rel, f"和 {other} 是同一张发票", {at.month, old["month"]}))


def _adopt_zip(st: State, p: Path) -> None:
    rel = p.relative_to(st.home).as_posix()
    if any(pkg["file"] == rel for pkg in st.packages.values()):
        return
    m = LEGACY.match(p.stem)
    in_packs = PACKS in p.relative_to(st.home).parts
    at = place(rel)
    if not m or not (in_packs or at):
        return
    kind = QUOTA if m.group(2) in (QUOTA, "补贴替票") else CLAIM
    state = {PAID: PAID_STATE, SUBMITTED: HANDED}.get(Path(rel).parts[0], UNKNOWN)
    k = key(m.group(1), kind)
    if k in st.packages:
        st.problems.append(Problem("package", rel, "同一个月有两个包，这个不在记录里，别交错", {m.group(1)}))
        return
    folder = p.with_suffix("") if p.with_suffix("").is_dir() else p.parent / p.stem
    st.packages[k] = {"file": rel, "sha": file_sha(p), "total": None, "manifest": None, "state": state, "at": ""}
    if in_packs or folder.is_dir() or Path(rel).parts[0] in (config.OPEN, SUBMITTED, PAID) and p.parent.name == m.group(1):
        return
    try:  # only the ZIP is left: its invoices still count against duplicates
        for name, data in zip_members(p):
            if name.endswith(".xlsx"):
                continue
            digest = sha(data)
            doc = st.reader.bytes(name.rsplit("/", 1)[-1], data) or invoice.Doc(amount=invoice.amount_in_name(name), manual=True)
            if doc.unseen:
                st.problems.append(Problem("unseen", f"{rel}!{name}", f"图片没有识别成功（{doc.unseen}）", {m.group(1)}))
            elif doc.id or doc.amount:
                _adopt(st, doc, f"{rel}!{name}", {"path": f"{rel}!{name}", "sha": digest, "size": len(data), "mtime": 0}, digest)
    except Exception as e:
        st.problems.append(Problem("unread", rel, f"压缩包读不了：{e}", {m.group(1)}))
