"""读出文件里的文字，每段带位置（第几页、哪张表第几行、第几段）。在单独的进程里跑，坏文件只影响它自己。"""
from __future__ import annotations

import csv
import io
import multiprocessing
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import KbError, notes, ocr

Chunk = tuple[str, str]  # (位置, 文字)
TEXT = (".md", ".markdown", ".txt", ".text", ".csv", ".tsv", ".log", ".conf", ".cfg", ".ini", ".json", ".yaml", ".yml", ".xml", ".html", ".htm")
OFFICE = (".docx", ".docm", ".dotx", ".xlsx", ".xlsm", ".xltx", ".pptx", ".pptm")
LEGACY = (".doc", ".rtf", ".wps")
READABLE = (*TEXT, *OFFICE, *LEGACY, ".xls", ".pdf", *ocr.IMAGES)
MEDIA = (".mp4", ".mov", ".avi", ".mkv", ".m4v", ".mp3", ".wav", ".m4a")
MAX_BYTES, MAX_ROWS, MAX_INFLATED, MAX_IMAGES = 200 << 20, 20000, 1 << 30, 60
TIMEOUT = 900


@dataclass
class Text:
    chunks: list[Chunk] = field(default_factory=list)
    partial: list[str] = field(default_factory=list)  # 哪些部分没读到；有就不能证明整份文件没有凭据
    hidden: str = ""  # 页面上看不见的文字：只用来查凭据和级别，不收录

    @property
    def everything(self) -> str:
        return "\n".join([*(t for _, t in self.chunks), self.hidden])


def read(path: Path) -> Text:
    """由工作进程调用。"""
    kind = path.suffix.lower()
    data = path.read_bytes()
    if not data:
        return Text(partial=["空文件"])
    if kind in TEXT:
        return _plain(data, kind)
    if kind == ".pdf":
        return _pdf(data)
    if kind in OFFICE:
        return _office(data, kind)
    if kind == ".xls":
        return _xls(data)
    if kind in LEGACY:
        return _legacy(data)
    if kind in ocr.IMAGES:
        if not ocr.available():
            return Text(partial=["没有识别文字"])
        return Text([("图片文字", t) for t in ocr.read(data).values() if t.strip()])
    return Text(partial=["只收录文件信息"])


def _decode(data: bytes) -> str:
    for code in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "gb18030"):
        try:
            return data.decode(code)
        except UnicodeDecodeError:
            continue
    raise KbError("文字编码认不出")


def _plain(data: bytes, kind: str) -> Text:
    text = _decode(data)
    if "\x00" in text:
        raise KbError("不是文字文件")
    if kind in (".html", ".htm"):
        seen = re.sub(r"<(script|style)\b.*?</\1>|<!--.*?-->", " ", text, flags=re.S | re.I)
        seen = re.sub(r"</?(?:p|div|br|tr|li|h\d|table)\b[^>]*>", "\n", seen, flags=re.I)
        import html

        return Text([("网页", html.unescape(re.sub(r"<[^>]+>", " ", seen)))], hidden=text)
    if kind in (".csv", ".tsv"):
        rows = list(csv.reader(io.StringIO(text), delimiter="\t" if kind == ".tsv" else ","))
        return Text([(f"第 {n} 行", " | ".join(r)) for n, r in enumerate(rows[:MAX_ROWS], 1) if any(r)], [f"只收录前 {MAX_ROWS} 行"] if len(rows) > MAX_ROWS else [], text)
    if kind in (".md", ".markdown"):
        note = notes.parse(text)
        return Text(markdown(note.body, text.count("\n", 0, len(text) - len(note.body)) + 1), hidden=text)
    return Text(markdown(text, 1))


def markdown(body: str, first: int) -> list[Chunk]:
    """按空行和标题分段；位置是行号加所在的标题。"""
    out, head, now, start, fenced = [], "", [], first, False

    def flush():
        if any(x.strip() for x in now):
            out.append((f"第 {start} 行" + (f" · {head}" if head else ""), "\n".join(now).strip()))
        now.clear()

    for n, line in enumerate(body.splitlines(), first):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        m = None if fenced else re.match(r"#{1,6}\s+(.+?)\s*#*\s*$", line)
        alone = bool(now) and not any(x.strip() for x in now if not re.match(r"#{1,6}\s", x))  # 只有标题：和下一段放在一起
        if m or (not line.strip() and not fenced and not alone) or sum(map(len, now)) > 1500:
            flush()
        if m:
            head = m[1]
        if not now:
            start = n
        if line.strip() or now:
            now.append(line)
    flush()
    return out


def _pdf(data: bytes) -> Text:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise KbError("文件加密，打不开")
    pages, scans, hidden = {}, [], [str(v) for v in (reader.metadata or {}).values()]
    for n, page in enumerate(reader.pages, 1):
        pages[n] = (page.extract_text() or "").strip()
        for a in page.get("/Annots") or []:
            hidden.append(str(a.get_object().get("/Contents") or ""))
        if len(pages[n]) < 20 or _pictured(page):
            scans.append(n)
    out = Text(hidden="\n".join(hidden))
    if reader.attachments:
        out.partial.append("有附件没读")
    if scans:
        if ocr.available():
            for n, text in ocr.read(data, scans).items():
                if len(pages[n]) < 20:
                    pages[n] = text
                elif text.strip():
                    out.chunks.append((f"第 {n} 页（图片文字）", text))
        else:
            out.partial.append(f"第 {'、'.join(map(str, scans[:10]))} 页有图片没识别")
    out.chunks = [(f"第 {n} 页", t) for n, t in pages.items() if t.strip()] + out.chunks
    return out


def _pictured(page) -> bool:
    found = (page.get("/Resources") or {}).get_object().get("/XObject") if page.get("/Resources") else None
    return any(x.get_object().get("/Subtype") in ("/Image", "/Form") for x in (found.get_object().values() if found else ()))


def _archive(data: bytes) -> zipfile.ZipFile:
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise KbError("文件加密，打不开")
    z = zipfile.ZipFile(io.BytesIO(data))
    if sum(i.file_size for i in z.infolist()) > MAX_INFLATED:
        raise KbError("解开后太大，没有读")
    return z


def _office(data: bytes, kind: str) -> Text:
    """正文按位置收录；文件里其余的文字（批注、页眉、隐藏内容、属性）放进 hidden 一起查凭据。"""
    from defusedxml import ElementTree

    z = _archive(data)
    out, rest = Text(), []
    for name in z.namelist():
        if name.endswith((".xml", ".rels")):
            root = ElementTree.fromstring(z.read(name))
            runs, line = [], []
            for el in root.iter():
                tag = el.tag.rpartition("}")[2]
                if tag in ("p", "si", "comment", "row", "r") and line and tag != "r":
                    runs.append("".join(line))
                    line = []
                line.append(el.text or "")
                if tag == "Relationship":
                    runs.append(el.get("Target") or "")
                if tag == "docPr":
                    runs.append(el.get("descr") or "")
            rest += [*runs, "".join(line)]
        elif re.search(r"embeddings/|oleObject|vbaProject|activeX", name):
            out.partial.append("有嵌入的对象或宏没读")
    out.hidden = "\n".join(x for x in rest if x.strip())
    if kind.startswith(".x"):
        out.chunks = _xlsx(data, out)
    elif kind.startswith(".p"):
        slides = sorted((int(m[1]), n) for n in z.namelist() if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", n)))
        for n, name in slides:
            text = "\n".join("".join(t.text or "" for t in p.iter() if t.tag.endswith("}t")) for p in ElementTree.fromstring(z.read(name)).iter() if p.tag.endswith("}p"))
            if text.strip():
                out.chunks.append((f"第 {n} 张", text))
    else:
        out.chunks = _docx(data)
    media = [n for n in z.namelist() if "/media/" in n]
    known = [n for n in media if n.lower().endswith(ocr.IMAGES)]
    if media and not (known and ocr.available()):
        out.partial.append(f"{len(media)} 张内嵌图片没识别")
        return out
    if len(known) < len(media) or len(known) > MAX_IMAGES:
        out.partial.append("有内嵌图片没识别")
    for name in known[:MAX_IMAGES]:
        try:
            text = ocr.read(z.read(name))[1]
        except (KbError, KeyError):
            out.partial.append("有内嵌图片没识别")
            continue
        if text.strip():
            out.chunks.append((f"内嵌图片 {Path(name).name}", text))
    return out


def _docx(data: bytes) -> list[Chunk]:
    import docx
    from docx.table import Table

    out, n, t, head = [], 0, 0, ""
    for block in docx.Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(block, Table):
            t += 1
            for r, row in enumerate(block.rows, 1):
                cells = list(dict.fromkeys(c.text.strip() for c in row.cells))
                if any(cells):
                    out.append((f"表 {t} 第 {r} 行", " | ".join(cells)))
            continue
        n += 1
        if text := block.text.strip():
            if (block.style.name if block.style else "").startswith(("Heading", "标题")):
                head = text
            out.append((f"第 {n} 段" + (f" · {head}" if head and head != text else ""), text))
    return out


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s+", " ", str(v)).strip()


def _xlsx(data: bytes, out: Text) -> list[Chunk]:
    from openpyxl import load_workbook

    found, wb = [], load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    for ws in wb.worksheets:
        for n, row in enumerate(ws.iter_rows(values_only=True), 1):
            if n > MAX_ROWS:
                out.partial.append(f"{ws.title} 只收录前 {MAX_ROWS} 行")
                break
            cells = [_cell(v) for v in row]
            if any(cells):
                found.append((f"表 {ws.title} 第 {n} 行", " | ".join(cells)))
    wb.close()
    return found


def _xls(data: bytes) -> Text:
    import xlrd

    out = Text()
    for ws in xlrd.open_workbook(file_contents=data, logfile=io.StringIO()).sheets():
        if ws.nrows > MAX_ROWS:
            out.partial.append(f"{ws.name} 只收录前 {MAX_ROWS} 行")
        for n in range(min(ws.nrows, MAX_ROWS)):
            cells = [_cell(v) for v in ws.row_values(n)]
            if any(cells):
                out.chunks.append((f"表 {ws.name} 第 {n + 1} 行", " | ".join(cells)))
    out.partial.append("旧格式的批注和图片没读")
    return out


def _legacy(data: bytes) -> Text:
    """旧 Word 和 RTF：macOS 自带的 textutil。"""
    try:
        done = subprocess.run(["/usr/bin/textutil", "-convert", "txt", "-stdin", "-stdout", "-encoding", "UTF-8"], input=data, capture_output=True, check=False, timeout=120)
    except OSError:
        raise KbError("这台机器读不了旧 Word 格式") from None
    if done.returncode or not done.stdout.strip():
        raise KbError("旧 Word 格式读不出")
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    return Text([(f"第 {n} 段", x) for n, x in enumerate(lines, 1) if x.strip()], ["旧格式的批注和图片没读"])


# ── 工作进程 ──────────────────────────────────────

def _serve(pipe) -> None:
    sys.stderr = io.StringIO()  # 解析库的警告可能带着正文
    import logging

    logging.disable(logging.CRITICAL)
    while True:
        try:
            path, use_ocr = pipe.recv()
        except (EOFError, KeyboardInterrupt):
            return
        try:
            ocr.enabled = use_ocr
            got = read(Path(path))
        except KbError as e:
            got = str(e)
        except MemoryError:
            got = "文件太大，内存不够"
        except Exception as e:  # noqa: BLE001 -- 只报种类，异常的文字里可能有正文
            got = f"文件损坏或格式不对（{type(e).__name__}）"
        pipe.send(got)


class Reader:
    """一个可以随时杀掉重开的读取进程。"""

    def __init__(self, timeout: int = TIMEOUT):
        self.timeout, self._child, self._pipe = timeout, None, None

    def __enter__(self) -> Reader:
        return self

    def __exit__(self, *_) -> None:
        self._stop()

    def _stop(self) -> None:
        if self._child:
            self._pipe.close()
            self._child.kill()
            self._child.join()
        self._child = None

    def read(self, path: Path, use_ocr: bool = True) -> Text:
        """读不了时抛 KbError，说明原因。"""
        if self._child is None or not self._child.is_alive():
            ctx = multiprocessing.get_context("spawn")
            self._pipe, theirs = ctx.Pipe()
            self._child = ctx.Process(target=_serve, args=(theirs,), daemon=True)
            self._child.start()
            theirs.close()
        try:
            self._pipe.send((str(path), use_ocr))
            if not self._pipe.poll(self.timeout):
                raise KbError(f"{self.timeout} 秒没读完，跳过")
            got = self._pipe.recv()
        except (EOFError, BrokenPipeError, ConnectionResetError):
            self._stop()
            raise KbError("读取时程序崩溃，跳过") from None
        except KbError:
            self._stop()
            raise
        if isinstance(got, str):
            raise KbError(got)
        return got
