"""定稿：先检查，有严重问题就停；再生成清理过的定稿副本。只生成文件，从不发送。"""
from __future__ import annotations

import io
import re
import tempfile
import zipfile
from pathlib import Path

from . import DocError, archive, checks, convert, db, library, privacy, quote, quotes
from .config import Config
from .journal import Plan, file_hash

FORMAT = {"报价": (".xlsx", ".pdf"), "合同": (".docx", ".pdf"), "协议": (".docx", ".pdf"), "方案": (".pdf",), "采购": (".pdf",), "通知": (".pdf",), "清单": (".xlsx",), "验收": (".docx", ".pdf"), "底价": (".xlsx",), "其他": (".pdf",)}
DESC = {"报价": "Excel 和 PDF", "合同": "Word 和 PDF", "协议": "Word 和 PDF", "方案": "PDF", "采购": "PDF", "通知": "PDF", "清单": "Excel", "验收": "Word 和 PDF", "底价": "Excel，只放内部资料", "其他": "PDF"}
PROFILE = {"合同": "contract", "协议": "contract", "通知": "notice", "方案": "report"}


def clean(raw: bytes) -> bytes:
    """去掉作者、单位等属性；Word 和 Excel 都一样处理。"""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return library.clean_package({n: z.read(n) for n in z.namelist()})


def run(cfg: Config, source: Path, kind: str, *, a: dict | None = None, pdf: bool = True, preview: bool = False, sample: Path | None = None, out: Path | None = None) -> Plan:
    """返回计划：生成哪些文件、有哪些要确认的地方。preview：不会执行，不为 PDF 打开 Office。"""
    if kind not in FORMAT:
        raise DocError(f"种类可选：{'、'.join(FORMAT)}")
    title = archive.label(a) if a else source.name
    plan = Plan(f"定稿 {title}", a["project"] if a else "")
    inside = None
    raw = source.read_bytes()
    seen = file_hash(source)
    suffix = source.suffix.lower()
    if kind == "报价" and a:
        if dirty := quotes.unsynced(a):
            raise DocError(f"{'、'.join(dirty)} 手工改过，还没合并；先运行 doc quote sync {archive.label(a)}")
        q = quotes.model(a)
        got = quote.compute(q)
        if bad := [t for g, t in got["提醒"] if g == "严重"]:
            raise DocError("有严重问题，没有定稿：\n  " + "\n  ".join(bad))
        plan.notes += [f"{g}：{t}" for g, t in got["提醒"]]
        inside = privacy.secrets(q)
        if sample:
            from . import sheets
            raw, notes = sheets.sample(sample.read_bytes(), sample.name, quote.public(q)["行"])
            plan.notes += notes
            raw, suffix = convert.office_bytes(raw, ".xlsx", ".xlsx"), ".xlsx"
            _same_total(raw, got["总价"])
    elif sample:
        raise DocError("--sample 只用于报价")
    if suffix in (".doc", ".xls"):
        raw = convert.office_bytes(raw, suffix, suffix + "x")
        suffix += "x"
    elif suffix == ".dotx":
        raise DocError(f"{source.name} 是模板，先填好另存为 docx")
    if suffix not in (".docx", ".xlsx"):
        raise DocError(f"定稿要用 Word 或 Excel 文件，{source.name} 不是")
    editable = next((s for s in FORMAT[kind] if s != ".pdf"), None)
    if editable and editable != suffix:
        raise DocError(f"{kind}定稿要用 {editable} 文件")
    raw = clean(raw)
    with tempfile.TemporaryDirectory(prefix="doc-final-") as tmp:
        at = Path(tmp) / f"{source.stem}{suffix}"
        at.write_bytes(raw)
        found = checks.run(at, PROFILE.get(kind, "general"), outgoing=kind != "底价", inside=inside)
    if kind == "底价":
        found = [x for x in found if "成本内容" not in x[1]]
    if bad := checks.blocking(found):
        raise DocError("有严重问题，没有定稿：\n  " + "\n  ".join(bad))
    plan.notes += [f"{g}：{t}" for g, t in found if g == "重要"]
    if a and kind in ("合同", "协议"):
        plan.notes += _drift(a, source)
    n = archive.version(a)["n"] if a else 0
    stem = re.sub(r"_草稿$", "", source.stem) + (f"_v{n}" if n else "")
    folder = out or source.parent
    if kind == "底价" and folder.name != archive.INSIDE:
        folder = folder / archive.INSIDE
    plan.folder(folder)
    made: list[tuple[Path, bytes]] = []
    for want in FORMAT[kind]:
        if want == ".pdf":
            if not pdf:
                plan.notes.append("没有生成 PDF（加了 --no-pdf）")
                continue
            if preview:
                plan.notes.append(f"还会生成 {folder / f'{stem}_定稿.pdf'}，执行时才用 Office 转换和检查")
                continue
            data = convert.office_bytes(raw, suffix, ".pdf")
            data = _plain_pdf(data)
            if bad := checks.blocking(privacy.scan(data, ".pdf", inside)):
                raise DocError("PDF 里有严重问题，没有定稿：\n  " + "\n  ".join(bad))
        else:
            data = raw
        made.append((folder / f"{stem}_定稿{want}", data))
    for path, data in made:
        if path.exists() and path.read_bytes() != data:
            raise DocError(f"已经有 {path.name}，没有覆盖；改过内容就先存新版本，或用 -o 换一个目录")
        plan.write(path, data, "内部，不外发" if kind == "底价" else "可以外发，doc 不会发送")
        if a:
            archive.add_file(plan, a["id"], n, "内部" if kind == "底价" else "定稿", path, data)
    if a and kind == "报价" and a["state"] == "草稿":
        archive.update(plan, a, state="已定稿")
    if file_hash(source) != seen:
        raise DocError(f"{source.name} 在定稿时被改过，重新运行一次")
    return plan


def _plain_pdf(raw: bytes) -> bytes:
    """去掉 Office 写进 PDF 的作者等属性。"""
    from pypdf import PdfWriter

    w = PdfWriter(clone_from=io.BytesIO(raw))
    w.metadata = None
    w.xmp_metadata = None
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def _same_total(raw: bytes, total) -> None:
    """样表重算后，合计要等于报价总价。"""
    import openpyxl

    from . import money

    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    if not any(isinstance(c.value, (int, float)) and money.cents(money.num(c.value)) == total for ws in wb.worksheets for r in ws.iter_rows() for c in r):
        raise DocError(f"样表重算后没有等于报价总价 {money.show(total)} 的数，没有定稿；核对样表的公式、税率和取整")


def _drift(a: dict, source: Path) -> list[str]:
    """手工改过的合同和当初生成的比，重要差异列出来确认。"""
    from . import contracts

    d = db.load(archive.version(a)["data"])
    if not d.get("类型"):
        return []
    try:
        q = quotes.model(db.get("archive", d["报价"]["档案"]), d["报价"]["版本"]) if d.get("报价") else None
        with tempfile.TemporaryDirectory(prefix="doc-drift-") as tmp:
            old = Path(tmp) / "a.docx"
            old.write_bytes(contracts.render(d, a["no"], a["title"], q)[0])
            rows = [r for r in contracts.compare(old, source) if r["重要"]]
    except DocError:
        return []
    return [f"重要：和生成时不同：{'；'.join(r['差别']) or r['新'] or '删除：' + r['原']}"[:160] for r in rows[:20]]
