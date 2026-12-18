"""读图：所有发给模型的照片都经过这里。只用公开命令行（claude -p、codex exec），或 DEVICE_VISION_CMD 指定的命令。

发送前由调用方列出照片张数和渠道并得到确认；测试里没注入假服务时一律拒绝，防止照片被真的发出去。
真实 claude、codex 的调用方式按各自 --help 写成，尚未用真实照片验证。"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import DeviceError, photos, xl

BATCH = 8
FIELDS = [*(f for _, f in xl.FIELDS if f != '所属项目（设备侧）'), '资产编号', 'MAC地址', '安装位置', '安装日期']
_s = {'type': 'string'}


def _object(**props) -> dict:
    return {'type': 'object', 'properties': props, 'required': list(props), 'additionalProperties': False}


SCHEMA = _object(photos={'type': 'array', 'items': _object(
    index={'type': 'integer'}, 类型={'type': 'string', 'enum': ['铭牌', '近景', '全景', '其他']},
    水印原文=_s, 拍摄时间=_s, 项目名称=_s, 备注=_s,
    devices={'type': 'array', 'items': _object(**{f: _s for f in FIELDS})})})
PROMPT = """逐张读取安装照片，按照片编号返回。类型：铭牌（能读出编号的标签特写）、近景（设备安装处）、全景（含多台设备或整个区域）、其他。
一张照片里有几台设备就写几台；保留无 IMEI 的设备。照抄水印原文、项目名称、安装位置和拍摄时间，日期 YYYY-MM-DD，不用 GPS 代替安装位置。
逐字抄录编码，保留前导零，SN 填设备序列号，SIM 卡号填 ICCID。看不清的字符写 ?，没有依据的字段留空，不猜测，推断写进备注。
只在铭牌明确匹配时使用下列平台选项：
"""


def channel_ready(name: str) -> str:
    """渠道的命令路径；没有时说明怎么办。"""
    if os.environ.get('DEVICE_VISION_CMD'):
        return os.environ['DEVICE_VISION_CMD']
    if name == 'local':
        raise DeviceError('读图渠道是 local：只做本地预检，不发送照片；要识别铭牌请加 --model claude 或 --model codex')
    path = shutil.which(name)
    if not path:
        raise DeviceError(f'本机没有 {name} 命令；改用 --model 另一个渠道，或在 Excel 里手工填写')
    return path


def _fuse() -> None:
    if 'PYTEST_CURRENT_TEST' in os.environ and not os.environ.get('DEVICE_VISION_CMD'):
        raise DeviceError('测试中禁止调用真实读图渠道：请设置 DEVICE_VISION_CMD 指向模拟服务')


def _call(channel: str, prompt: str, images: list[Path], tmp: Path, names: list[str]) -> dict:
    _fuse()
    schema = tmp / 'schema.json'
    schema.write_text(json.dumps(SCHEMA, ensure_ascii=False), encoding='utf-8')
    custom = os.environ.get('DEVICE_VISION_CMD')
    if custom:
        payload = json.dumps({'channel': channel, 'prompt': prompt, 'schema': SCHEMA, 'images': [str(p) for p in images], 'names': names},
                             ensure_ascii=False)
        done = subprocess.run(shlex.split(custom), input=payload, capture_output=True, text=True, check=False, timeout=600)
        out = done.stdout
    elif channel == 'claude':
        listing = '\n'.join(f'照片 {i}：{p}' for i, p in enumerate(images))
        done = subprocess.run([channel_ready('claude'), '-p', f'{prompt}\n用 Read 工具逐张查看：\n{listing}',
                               '--output-format', 'json', '--json-schema', json.dumps(SCHEMA, ensure_ascii=False),
                               '--allowedTools', 'Read', '--add-dir', str(tmp)],
                              capture_output=True, text=True, check=False, timeout=1800, stdin=subprocess.DEVNULL)
        data = json.loads(done.stdout or '{}') if done.returncode == 0 else {}
        out = json.dumps(data.get('structured_output') or json.loads(data.get('result') or '{}'), ensure_ascii=False) if data else ''
    elif channel == 'codex':
        last = tmp / 'last.json'
        args = [channel_ready('codex'), 'exec', '--skip-git-repo-check', '--sandbox', 'read-only',
                '--output-schema', str(schema), '-o', str(last)]
        for p in images:
            args += ['-i', str(p)]
        done = subprocess.run([*args, prompt], capture_output=True, text=True, check=False, timeout=1800, stdin=subprocess.DEVNULL)
        out = last.read_text(encoding='utf-8') if last.is_file() else ''
    else:
        raise DeviceError(f'没有读图渠道 {channel}')
    if done.returncode != 0 or not out.strip():
        raise DeviceError(f'{channel} 读图失败（退出码 {done.returncode}）：{(done.stderr or done.stdout).strip()[:300]}')
    try:
        return json.loads(out)
    except ValueError as e:
        raise DeviceError(f'{channel} 返回的不是 JSON：{out[:200]}') from e


def read(files: list[Path], channel: str, options: dict, progress=print) -> list[dict]:
    """逐批读照片，返回每张的读数（含 file）。漏读的照片报错，不悄悄跳过。"""
    channel_ready(channel)
    prompt = PROMPT + json.dumps(options, ensure_ascii=False)
    facts: dict[int, dict] = {}
    with tempfile.TemporaryDirectory(prefix='device-vision-') as tmp:
        folder = Path(tmp)
        for start in range(0, len(files), BATCH):
            batch = files[start:start + BATCH]
            progress(f'读照片 {start + 1}–{start + len(batch)} / {len(files)}（{channel}）')
            shrunk = []
            for i, p in enumerate(batch):
                target = folder / f'{start + i:04d}.jpg'
                target.write_bytes(photos.jpeg(p))
                shrunk.append(target)
            answer = _call(channel, prompt, shrunk, folder, [p.name for p in batch])
            for fact in answer.get('photos', []):
                index = start + int(fact.get('index', -1))  # 每批照片从 0 编号
                if start <= index < start + len(batch):
                    facts[index] = fact
    missing = [files[i].name for i in range(len(files)) if i not in facts]
    if missing:
        raise DeviceError(f'{channel} 漏读了 {len(missing)} 张照片：{"、".join(missing[:5])}；没有写入，重新运行一次')
    return [{**facts[i], 'file': files[i].name} for i in range(len(files))]
