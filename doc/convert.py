"""格式转换和 PDF 处理。Word、Excel 的转换交给本机的 Office；PDF 处理都在本机，不联网，另存新文件不改原件。"""
from __future__ import annotations

import io
import logging
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from . import DocError, ocr

logging.getLogger("pypdf").setLevel(logging.ERROR)  # 能照常读的小毛病不用告诉用户，读不了的会报错
SCRIPT = Path(__file__).with_name("engine") / "office_convert.sh"
PDF = {"合并": "按顺序合并成一份（可混入图片）", "拆分": "每页或按 --pages 分段各存一份", "提取": "取出 --pages 指定的页", "识别": "识别扫描件文字，存成 txt", "水印": "每页加 --text 的文字",
       "压缩": "压缩图片和内容", "图片转 PDF": "图片按 A4 排成一份 PDF", "取图": "取出 PDF 里嵌入的图片"}
FONTS = ("/Library/Fonts/Arial Unicode.ttf", "/System/Library/Fonts/Supplemental/Arial Unicode.ttf")


# 和 office_convert.sh 里认的一致
OFFICE = {".doc": (".pdf", ".docx"), ".docx": (".pdf",), ".dotx": (".pdf", ".docx"), ".xls": (".pdf", ".xlsx"), ".xlsx": (".pdf", ".xlsx"), ".xlsm": (".pdf", ".xlsm")}


def check(source: Path, out: Path) -> None:
    """能不能转换；不打开 Office，预览也用它。"""
    if not source.is_file():
        raise DocError(f"没有 {source}")
    if sys.platform != "darwin":
        raise DocError("转换要用 macOS 上的 Word 或 Excel")
    if out.exists():
        raise DocError(f"已经有 {out}，没有覆盖")
    a, b = source.suffix.lower(), out.suffix.lower()
    if a not in OFFICE:
        raise DocError(f"不会转换 {source.suffix or '没有后缀的'} 文件")
    if b not in OFFICE[a]:
        raise DocError(f"{a} 只能转成 {'、'.join(OFFICE[a])}，不能转成 {b or '没有后缀的文件'}")


def office(source: Path, out: Path) -> Path:
    """用 Word 或 Excel 打开副本另存；源文件不动。"""
    check(source, out)
    got = subprocess.run(["zsh", str(SCRIPT), str(source), str(out)], capture_output=True, text=True, check=False)
    if got.returncode or not out.is_file():
        raise DocError(f"{source.name} 转换失败：{(got.stderr or got.stdout).strip()[-400:]}")
    return out


def office_bytes(data: bytes, suffix: str, to: str) -> bytes:
    """内存里的文档 → 另一种格式；xlsx → xlsx 是重算公式。"""
    with tempfile.TemporaryDirectory(prefix="doc-convert-") as tmp:
        a, b = Path(tmp) / f"in{suffix}", Path(tmp) / f"out{to}"
        a.write_bytes(data)
        return office(a, b).read_bytes()


def ranges(text: str, total: int) -> list[list[int]]:
    """「1-3,5,8-」→ [[0,1,2],[4],[7…]]。"""
    out = []
    for part in re.split(r"[,，、\s]+", text.strip()):
        m = re.fullmatch(r"(\d+)(?:(-)(\d*))?", part)
        a = int(m[1]) if m else 0
        b = (int(m[3]) if m[3] else total) if m and m[2] else a
        if not m or not 1 <= a <= b <= total:
            raise DocError(f"页码「{part}」不对，这份共 {total} 页；写成 1-3,5")
        out.append(list(range(a - 1, b)))
    return out


def reader(path: Path, password: str = ""):
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        r = PdfReader(path)
        if r.is_encrypted and not r.decrypt(password):
            raise DocError(f"{path.name} 有密码：先 doc config secret set <名称>，再加 --password <名称>")
        len(r.pages)
        return r
    except (PyPdfError, OSError, ValueError, KeyError) as e:
        raise DocError(f"{path.name} 读不了：{e}") from None


def _bytes(w) -> bytes:
    out = io.BytesIO()
    w.add_metadata({"/Producer": "doc"})
    w.write(out)
    return out.getvalue()


def merge(paths: list[Path], password: str = "") -> bytes:
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter()
    for p in paths:
        for page in (PdfReader(io.BytesIO(images([p]))) if p.suffix.lower() in ocr.IMAGES else reader(p, password)).pages:
            w.add_page(page)
    return _bytes(w)


def take(path: Path, pages: list[int], password: str = "") -> bytes:
    from pypdf import PdfWriter

    r, w = reader(path, password), PdfWriter()
    for n in pages:
        w.add_page(r.pages[n])
    return _bytes(w)


def watermark(path: Path, text: str, password: str = "") -> bytes:
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    font = next((f for f in FONTS if Path(f).is_file()), None)
    if font:
        pdfmetrics.registerFont(TTFont("Mark", font))
    elif not text.isascii():
        raise DocError("没有找到能写中文的字体（Arial Unicode），加不了中文水印")
    r, w = reader(path, password), PdfWriter()
    for page in r.pages:
        w.add_page(page)
    for page in w.pages:
        page.transfer_rotation_to_content()
        box, buf = page.mediabox, io.BytesIO()
        wide, high = float(box.width), float(box.height)
        c = canvas.Canvas(buf, pagesize=(wide, high))
        size = min(60.0, 0.9 * wide / max(1, sum(1 if ord(x) > 255 else 0.55 for x in text)))
        c.setFont("Mark" if font else "Helvetica", size)
        c.setFillGray(0.5, 0.25)
        c.translate(wide / 2, high / 2)
        c.rotate(45)
        c.drawCentredString(0, -size / 3, text)
        c.save()
        from pypdf import Transformation
        page.merge_transformed_page(PdfReader(io.BytesIO(buf.getvalue())).pages[0], Transformation().translate(float(box.left), float(box.bottom)))
    return _bytes(w)


def compress(path: Path, quality: int = 70, password: str = "") -> bytes:
    from pypdf import PdfWriter

    w = PdfWriter(clone_from=reader(path, password))
    for page in w.pages:
        for img in page.images:
            if img.image and img.image.mode in ("RGB", "L") and "/SMask" not in img.indirect_reference.get_object():
                small = img.image
                small.thumbnail((2000, 2000))
                img.replace(small, quality=quality)
        page.compress_content_streams()
    w.compress_identical_objects()
    return _bytes(w)


def images(paths: list[Path]) -> bytes:
    """图片 → PDF，一张一页，A4 内等比缩放；按照片的方向信息转正。"""
    from PIL import Image, ImageOps, UnidentifiedImageError
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for p in paths:
        try:
            img = ImageOps.exif_transpose(Image.open(_jpeg(p))).convert("RGB")
        except (UnidentifiedImageError, OSError) as e:
            raise DocError(f"{p.name} 不是能打开的图片：{e}") from None
        page = A4 if img.height >= img.width else (A4[1], A4[0])
        c.setPageSize(page)
        k = min((page[0] - 40) / img.width, (page[1] - 40) / img.height)
        w, h = img.width * k, img.height * k
        c.drawImage(ImageReader(img), (page[0] - w) / 2, (page[1] - h) / 2, w, h)
        c.showPage()
    c.save()
    return buf.getvalue()


def _jpeg(path: Path):
    """HEIC 先用系统的 sips 转成 JPEG。"""
    if path.suffix.lower() != ".heic":
        return path
    with tempfile.TemporaryDirectory(prefix="doc-image-") as tmp:
        out = Path(tmp) / "a.jpg"
        got = subprocess.run(["sips", "-s", "format", "jpeg", str(path), "--out", str(out)], capture_output=True, text=True, check=False)
        if got.returncode:
            raise DocError(f"{path.name} 转换失败：{got.stderr.strip()[-200:]}")
        return io.BytesIO(out.read_bytes())


def pictures(path: Path, password: str = "") -> list[tuple[str, bytes]]:
    out = []
    for n, page in enumerate(reader(path, password).pages, 1):
        for k, img in enumerate(page.images, 1):
            out.append((f"{path.stem}_第{n}页_{k}{Path(img.name).suffix or '.png'}", img.data))
    return out


def run(how: str, paths: list[Path], *, out: Path | None = None, pages: str = "", text: str = "", password: str = "", quality: int = 70) -> list[tuple[Path, bytes]]:
    """返回 (要写的文件, 内容)；写入由调用方走历史。"""
    if how not in PDF:
        raise DocError(f"处理方式可选：{'、'.join(PDF)}")
    first = paths[0]
    many = how in ("合并", "图片转 PDF")
    if len(paths) > 1 and not many:
        raise DocError(f"「{how}」一次处理一个文件")
    for p in paths:
        if not p.is_file():
            raise DocError(f"没有 {p}")
        if how == "图片转 PDF" and p.suffix.lower() not in ocr.IMAGES or how not in ("图片转 PDF", "识别", "合并") and p.suffix.lower() != ".pdf":
            raise DocError(f"「{how}」不能处理 {p.name}")

    def at(tag: str, suffix: str = ".pdf") -> Path:
        return out or first.with_name(f"{first.stem}_{tag}{suffix}")

    if how == "合并":
        return [(at("合并"), merge(paths, password))]
    if how == "图片转 PDF":
        return [(at("图片"), images(paths))]
    if how == "识别":
        return [(at("文字", ".txt"), ocr.text(first).encode())]
    if how == "水印":
        if not text:
            raise DocError("加 --text <水印文字>")
        return [(at("水印"), watermark(first, text, password))]
    if how == "压缩":
        data = compress(first, quality, password)
        if len(data) >= first.stat().st_size:
            raise DocError(f"{first.name} 压缩后没有变小，没有另存")
        return [(at("压缩"), data)]
    if how == "取图":
        folder = out or first.with_name(f"{first.stem}_图片")
        got = pictures(first, password)
        if not got:
            raise DocError(f"{first.name} 里没有嵌入的图片")
        return [(folder / n, b) for n, b in got]
    total = len(reader(first, password).pages)
    if how == "提取":
        if not pages:
            raise DocError("加 --pages <页码>，如 1-3,5")
        return [(at("提取"), take(first, [n for r in ranges(pages, total) for n in r], password))]
    parts = ranges(pages, total) if pages else [[n] for n in range(total)]
    folder = out or first.with_name(f"{first.stem}_拆分")
    return [(folder / f"{first.stem}_{r[0] + 1}{f'-{r[-1] + 1}' if len(r) > 1 else ''}.pdf", take(first, r, password)) for r in parts]
