"""本地识别：照片不出本机。优先用 macOS 自带 Vision 框架（首次运行用本机 swiftc 编译 ocr.swift，放在临时目录），
其次用本机已有的 zbarimg、tesseract；都没有时明确降级为只做元数据预检。不下载、不安装任何工具。

读出的编号只是「疑似」：IMEI 校验位对、SN、ICCID、MAC 的样子对，都要人工确认后才算数。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import xl

SOURCE = Path(__file__).with_name('ocr.swift')
IMEI = re.compile(r'(?<!\d)(\d{15})(?!\d)')
ICCID = re.compile(r'(?<![0-9A-Z])(89\d{2}[0-9A-Z]{15,16})(?![0-9A-Z])')
MAC = re.compile(r'(?<![0-9A-F])([0-9A-F]{2}(?:[:-][0-9A-F]{2}){5}|[0-9A-F]{4}\.[0-9A-F]{4}\.[0-9A-F]{4})(?![0-9A-F])', re.I)
SN = re.compile(r'(?:S/?N|序列号|串号|SERIAL(?:\s*NO\.?)?)\s*[:：]?\s*([0-9A-Z][0-9A-Z-]{5,30})', re.I)


@dataclass
class Reading:
    file: str
    engine: str
    text: list[str] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    error: str = ''

    def candidates(self) -> dict[str, list[str]]:
        """疑似编号（待人工确认）：条码和文字里校验位对的 IMEI、SN、ICCID、MAC。"""
        blob = '\n'.join([*self.codes, *self.text])
        flat = re.sub(r'(?<=\d) (?=\d)', '', blob)  # 「8600 0000 …」这种分组写法
        out: dict[str, list[str]] = {}

        def add(k, v):
            if v and v not in out.setdefault(k, []):
                out[k].append(v)

        for m in IMEI.finditer(flat):
            if xl.imei_ok(m[1]):
                add('IMEI码', m[1])
        for m in ICCID.finditer(flat.upper()):
            add('ICCID', m[1])
        for m in MAC.finditer(blob):
            add('MAC地址', m[1].upper())
        for m in SN.finditer(blob):
            if not xl.imei_ok(m[1]):
                add('设备序列号', m[1].upper())
        return {k: v for k, v in out.items() if v}


def cache_dir() -> Path:
    """编译结果和识别缓存都在临时目录，可随时删除。"""
    folder = Path(os.environ.get('DEVICE_OCR_CACHE') or Path(tempfile.gettempdir()) / 'device-ocr')
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _vision_binary() -> Path | None:
    """编译过的 Vision 小程序；本机没有 swiftc 或编译失败时返回 None（不下载任何东西）。"""
    if os.environ.get('DEVICE_OCR_DISABLE_VISION') or not Path('/System/Library/Frameworks/Vision.framework').exists():
        return None
    swiftc = shutil.which('swiftc')
    tag = hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:12]
    binary = cache_dir() / f'ocr-{tag}'
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    if not swiftc:
        return None
    tmp = binary.with_suffix('.building')
    done = subprocess.run([swiftc, '-O', str(SOURCE), '-o', str(tmp)], capture_output=True, text=True, check=False, timeout=300)
    if done.returncode != 0 or not tmp.is_file():
        return None
    tmp.replace(binary)
    return binary


def engines() -> dict[str, str]:
    """本机可用的本地识别方式 → 说明。"""
    found = {}
    if b := _vision_binary():
        found['vision'] = f'macOS Vision（{b}）'
    for name in ('zbarimg', 'tesseract'):
        if path := shutil.which(name):
            found[name] = path
    return found


def describe() -> str:
    found = engines()
    if not found:
        return '本机没有可用的本地识别（macOS Vision、zbarimg、tesseract 都不可用），只做元数据预检；编号请人工核对或用读图渠道'
    return '本地识别：' + '、'.join(found)


def _cached(digest: str) -> Path:
    return cache_dir() / 'readings' / f'{digest}.json'


def read(paths: list[Path], digests: dict[str, str] | None = None) -> list[Reading]:
    """逐张本地识别；按照片内容哈希缓存在临时目录。某张读不了时记下原因，不中断其他照片。"""
    digests = digests or {}
    out: dict[str, Reading] = {}
    todo = []
    for p in paths:
        d = digests.get(p.name)
        hit = _cached(d) if d else None
        if hit and hit.is_file():
            data = json.loads(hit.read_text(encoding='utf-8'))
            out[p.name] = Reading(p.name, data['engine'], data['text'], data['codes'], data.get('error', ''))
        else:
            todo.append(p)
    if todo:
        for r in _run(todo):
            out[r.file] = r
            if (d := digests.get(r.file)) and not r.error:
                _cached(d).parent.mkdir(parents=True, exist_ok=True)
                _cached(d).write_text(json.dumps(r.__dict__, ensure_ascii=False), encoding='utf-8')
    return [out[p.name] for p in paths]


def _run(paths: list[Path]) -> list[Reading]:
    binary = _vision_binary()
    if binary:
        done = subprocess.run([str(binary), *map(str, paths)], capture_output=True, text=True, check=False, timeout=60 + 20 * len(paths))
        got = {}
        for line in done.stdout.splitlines():
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            got[Path(data['file']).name] = Reading(Path(data['file']).name, 'vision', [t['s'] for t in data['text'] if t['c'] >= 0.3],
                                                   [c['s'] for c in data['codes']], data.get('error', ''))
        return [got.get(p.name) or Reading(p.name, 'vision', error=f'Vision 没有返回结果（退出码 {done.returncode}）') for p in paths]
    out = []
    zbar, tess = shutil.which('zbarimg'), shutil.which('tesseract')
    for p in paths:
        if not (zbar or tess):
            out.append(Reading(p.name, '无', error='本机没有本地识别工具'))
            continue
        codes = subprocess.run([zbar, '--quiet', '--raw', str(p)], capture_output=True, text=True, check=False, timeout=60).stdout.split() if zbar else []
        text = subprocess.run([tess, str(p), '-', '-l', 'eng'], capture_output=True, text=True, check=False, timeout=120).stdout.splitlines() if tess else []
        out.append(Reading(p.name, '+'.join(n for n, t in (('zbarimg', zbar), ('tesseract', tess)) if t), [t for t in text if t.strip()], codes))
    return out
