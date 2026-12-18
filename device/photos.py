"""安装照片：找照片、本地预检（哈希、尺寸、EXIF 时间和 GPS、重复）、缩图，以及旧流程存下的识别结果。

原照片只读：不改名、不移动、不删除。GPS 只作参考，不代替安装位置。"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import DeviceError

PHOTO_DIR = '设备安装照片'
EXTS = {'.jpg', '.jpeg', '.png', '.heic', '.heif'}
SIDE = 1400  # 发给模型前缩到的长边像素：700 看不清铭牌


def photos(folder: Path) -> list[Path]:
    """本层照片（不进子目录），按文件名排。"""
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in EXTS and not p.name.startswith('.') and p.is_file())


def digest(path: Path) -> str:
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


@dataclass
class Local:
    """一张照片不调模型能知道的。"""
    name: str
    sha: str
    size: tuple[int, int] | None = None
    taken: str = ''
    gps: str = ''
    issues: list[str] = field(default_factory=list)


def _gps(info) -> str:
    try:
        gps = info.get_ifd(34853)
        if not gps:
            return ''

        def deg(v):
            d, m, s = (float(x) for x in v)
            return d + m / 60 + s / 3600
        lat, lon = deg(gps[2]), deg(gps[4])
        if gps.get(1) == 'S':
            lat = -lat
        if gps.get(3) == 'W':
            lon = -lon
        return f'{lat:.6f},{lon:.6f}'
    except (KeyError, TypeError, ValueError, ZeroDivisionError, AttributeError):
        return ''


def local(path: Path) -> Local:
    """哈希、尺寸、EXIF 拍摄时间和 GPS（只作参考）。读不出的照片记下原因，不报错。"""
    from PIL import Image

    item = Local(path.name, digest(path))
    try:
        with Image.open(path) as im:
            item.size = im.size
            exif = im.getexif()
            taken = exif.get_ifd(34665).get(36867) or exif.get(306)
            if taken:
                item.taken = str(taken).replace(':', '-', 2)
            item.gps = _gps(exif)
        if item.size and min(item.size) < 600:
            item.issues.append(f'分辨率低（{item.size[0]}×{item.size[1]}），铭牌可能看不清')
    except (OSError, ValueError, SyntaxError) as e:
        item.issues.append(f'打不开（{e.__class__.__name__}），HEIC 需本机 sips 转换' if path.suffix.lower() in ('.heic', '.heif') else f'打不开：{e}')
    return item


def precheck(folder: Path) -> tuple[list[Local], list[list[str]]]:
    """本层每张照片的本地信息，以及内容完全相同的照片组。"""
    items = [local(p) for p in photos(folder)]
    groups: dict[str, list[str]] = {}
    for i in items:
        groups.setdefault(i.sha, []).append(i.name)
    return items, [names for names in groups.values() if len(names) > 1]


def ocr_tools() -> dict[str, str]:
    """本机可用的条码和文字识别工具（只检测，不安装）。"""
    return {name: path for name in ('zbarimg', 'tesseract') if (path := shutil.which(name))}


def barcodes(path: Path) -> list[str]:
    """用本机 zbarimg 读条码；没有这个工具时返回空。"""
    tool = shutil.which('zbarimg')
    if not tool:
        return []
    done = subprocess.run([tool, '--quiet', '--raw', str(path)], capture_output=True, text=True, check=False, timeout=60)
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]


def jpeg(path: Path) -> bytes:
    """长边缩到 SIDE 的 JPEG；HEIC 先用 sips 转。"""
    from PIL import Image, ImageOps

    with tempfile.TemporaryDirectory() as tmp:
        src = path
        if path.suffix.lower() in ('.heic', '.heif'):
            src = Path(tmp) / 'p.jpg'
            subprocess.run(['sips', '-s', 'format', 'jpeg', str(path), '--out', str(src)], capture_output=True, check=True)
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im).convert('RGB')
            im.thumbnail((SIDE, SIDE))
            out = io.BytesIO()
            im.save(out, 'JPEG', quality=85)
            return out.getvalue()


# ── 旧流程存下的识别结果（--from-read）：不再调模型 ─────────────

SAVED = '读照片.json'


def _devices(files: list[str], answer: dict) -> list[dict]:
    used: set[int] = set()
    devices = []
    for device in answer['devices']:
        photo: dict[str, list[str]] = {}
        for key, label in (('nameplate', '铭牌'), ('install', '现场')):
            index = device.get(key, -1)
            if 0 <= index < len(files) and index not in used:
                used.add(index)
                photo[label] = [files[index]]
        item = {'安装位置': device.get('location'), '设备类型': device.get('type'), 'IMEI码': device.get('imei'),
                '安装日期': device.get('date'), '合同项': device.get('contract_item'),
                '待核对': list(device.get('doubts') or []), '照片': photo}
        if item['IMEI码'] or item['合同项']:
            devices.append({k: v for k, v in item.items() if v not in (None, '')})
    return devices


def saved_facts(out: Path, folder: Path) -> list[dict]:
    """旧版 read 的运行文件夹 → 每张照片的读数（与 scan 的格式相同）。照片在那之后变过就拒绝。"""
    load = lambda name: json.loads((out / name).read_text(encoding='utf-8'))  # noqa: E731
    try:
        saved, facts, answer = load(SAVED), load('照片读数.json'), load('归组.json')
    except (OSError, ValueError) as e:
        raise DeviceError(f'{out} 不是旧版识别结果的文件夹：{e}') from e
    where = Path(saved['照片目录']) if '照片目录' in saved else Path(saved['项目']) / PHOTO_DIR
    files = photos(folder)
    if where.resolve() != folder.resolve():
        raise DeviceError('识别结果与当前照片目录不一致')
    if [p.name for p in files] != saved['照片']:
        raise DeviceError(f'{folder} 里的照片和读的时候不一样了（加、删或改过名），重新运行 device scan')
    if any(p.stat().st_mtime_ns > (out / SAVED).stat().st_mtime_ns for p in files):
        raise DeviceError('有照片在识别后被修改，请重新读图')
    linked = {}
    for item in _devices(saved['照片'], answer):
        for names in item.get('照片', {}).values():
            for name in names:
                linked[name] = item
    result = []
    for f in facts:
        item = linked.get(f['file'], {})
        values = {k: item[k] for k in ('设备类型', '安装位置', '安装日期', '合同项') if item.get(k)}
        values.update({'IMEI码': f.get('imei') or item.get('IMEI码', ''), '设备序列号': f.get('sn', ''), 'ICCID': f.get('iccid', '')})
        result.append({'file': f['file'], '水印原文': f.get('watermark', ''), '拍摄时间': f.get('taken', ''),
                       '类型': '近景' if f.get('kind') == 'install' else '铭牌', '备注': '；'.join(item.get('待核对', [])),
                       'devices': [values] if item or f.get('imei') or f.get('sn') else []})
    return result
