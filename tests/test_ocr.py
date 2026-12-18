"""本地识别：macOS Vision 离线读合成铭牌的文字和条码（不发图、不下载），疑似编号待人工确认后才导出；工具缺失、坏图、
一图多号等失败路径明确降级。"""
import platform as _platform
import shutil
import sys

import pytest
from PIL import Image, ImageDraw, ImageFont

from device import ocr, records as rec
from conftest import DEVICES, NEW_IMEI, run

FONT = '/System/Library/Fonts/Supplemental/Arial.ttf'
needs_vision = pytest.mark.skipif(sys.platform != 'darwin' or not shutil.which('swiftc') or not __import__('os').path.exists(FONT),
                                  reason='需要 macOS 自带 Vision 和 swiftc')

# Code 128-B：值 0–106 的条宽（bar/space 交替），用来画一张真的条码
PATTERNS = ('212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 113222 '
            '123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 212123 212321 '
            '232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 '
            '313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 '
            '111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 '
            '111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 '
            '114311 411113 411311 113141 114131 311141 411131 211412 211214 211232 2331112').split()


def code128(text: str, unit=4, height=160) -> Image.Image:
    values = [104] + [ord(c) - 32 for c in text]
    check = (values[0] + sum(i * v for i, v in enumerate(values[1:], 1))) % 103
    widths = ''.join(PATTERNS[v] for v in [*values, check, 106])
    im = Image.new('RGB', ((sum(map(int, widths)) + 20) * unit, height + 20 * unit // 2), 'white')
    d, x = ImageDraw.Draw(im), 10 * unit
    for i, w in enumerate(widths):
        if i % 2 == 0:
            d.rectangle([x, 20, x + int(w) * unit - 1, 20 + height], fill='black')
        x += int(w) * unit
    return im


def nameplate(path, lines, barcode=None):
    font = ImageFont.truetype(FONT, 48)
    im = Image.new('RGB', (1400, 140 + 90 * len(lines) + (220 if barcode else 0)), 'white')
    d = ImageDraw.Draw(im)
    for i, line in enumerate(lines):
        d.text((40, 40 + 90 * i), line, fill='black', font=font)
    if barcode:
        im.paste(code128(barcode), (40, 60 + 90 * len(lines)))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return path


@pytest.fixture(scope='session')
def shared_cache(tmp_path_factory):
    return tmp_path_factory.mktemp('ocr-cache')  # 编译一次，整轮测试共用（仍在临时目录）


@pytest.fixture
def vision_ocr(monkeypatch, shared_cache):
    monkeypatch.delenv('DEVICE_OCR_DISABLE_VISION')
    monkeypatch.setenv('DEVICE_OCR_CACHE', str(shared_cache))
    return shared_cache


@needs_vision
def test_vision_reads_text_and_barcode_offline(tmp_path, vision_ocr):
    p = nameplate(tmp_path / 'plate.png', [f'IMEI: {DEVICES[0]["IMEI码"]}', 'S/N: SNTEST0001', 'MAC 00:1A:2B:3C:4D:5E',
                                           'ICCID 89860000000000T00008'], barcode=NEW_IMEI)
    r, = ocr.read([p])
    assert r.engine == 'vision' and not r.error
    assert NEW_IMEI in r.codes
    found = r.candidates()
    assert set(found['IMEI码']) == {DEVICES[0]['IMEI码'], NEW_IMEI}
    assert found['设备序列号'] == ['SNTEST0001'] and found['MAC地址'] == ['00:1A:2B:3C:4D:5E']
    assert found['ICCID'] == ['89860000000000T00008']
    assert str(ocr._vision_binary()).startswith(str(vision_ocr))  # 编译结果在临时目录


@needs_vision
def test_wrong_check_digit_is_not_a_candidate(tmp_path, vision_ocr):
    r, = ocr.read([nameplate(tmp_path / 'bad.png', ['IMEI 860000000000067'])])
    assert 'IMEI码' not in r.candidates()


@needs_vision
def test_precheck_shows_suspects_without_sending(project, vision, vision_ocr, capsys):
    folder = project / '安装照片' / '本地'
    nameplate(folder / 'a.png', [f'IMEI {DEVICES[0]["IMEI码"]}'])
    code, out = run('scan', folder, '-n', capsys=capsys)
    assert code == 0 and f'疑似 IMEI码 {DEVICES[0]["IMEI码"]}' in out and '待人工确认' in out
    assert vision.calls() == [] and not (folder / rec.NAME).exists()


@needs_vision
def test_local_channel_rows_wait_for_a_person_before_export(project, vision_ocr, capsys):
    folder = project / '安装照片' / '本地'
    nameplate(folder / 'a.png', [f'IMEI {DEVICES[0]["IMEI码"]}', 'S/N: SNTEST0001'])
    nameplate(folder / 'b.png', [f'IMEI {DEVICES[0]["IMEI码"]}', f'IMEI {NEW_IMEI}'])  # 一张两个号：不猜
    code, out = run('scan', folder, '--model', 'local', '-y', capsys=capsys)
    assert code == 0, out
    rows, state, _ = rec.load(folder)
    assert len(rows) == 1 and rows[0]['IMEI码'] == DEVICES[0]['IMEI码'] and rows[0]['设备序列号'] == 'SNTEST0001'
    assert rec.blocked(rows[0])
    assert '多个疑似编号' in state['photos']['b.png']['备注']
    code, out = run('platform', 'export', folder, '--project-name', '测试项目', '-y', capsys=capsys)
    assert code == 2 and '核对后' in out
    assert run('edit', folder, '--device', DEVICES[0]['IMEI码'], '--set', '待核对=', '-y') == 0
    code, out = run('platform', 'export', folder, '--project-name', '测试项目', '-y', capsys=capsys)
    assert code == 0, out


@needs_vision
def test_model_reading_that_disagrees_with_local_is_flagged(project, vision, vision_ocr):
    folder = project / '安装照片' / '对照'
    nameplate(folder / 'a.png', [f'IMEI {NEW_IMEI}'])
    vision.set({'a': {'类型': '铭牌', 'devices': [{'IMEI码': DEVICES[0]['IMEI码'], '安装位置': '水池'}]}})
    assert run('scan', folder, '-y') == 0
    rows, _, _ = rec.load(folder)
    assert rec.blocked(rows[0]) and NEW_IMEI in rows[0]['待核对']


@needs_vision
def test_readings_are_cached_by_content(tmp_path, vision_ocr, monkeypatch):
    p = nameplate(tmp_path / 'c.png', [f'IMEI {NEW_IMEI}'])
    digest = {'c.png': __import__('hashlib').sha256(p.read_bytes()).hexdigest()}
    ocr.read([p], digest)
    monkeypatch.setattr(ocr, '_run', lambda paths: pytest.fail('应当读缓存'))
    assert ocr.read([p], digest)[0].candidates()['IMEI码'] == [NEW_IMEI]


@needs_vision
def test_broken_image_reports_an_error_and_others_continue(tmp_path, vision_ocr):
    bad = tmp_path / 'broken.jpg'
    bad.write_bytes(b'not an image')
    good = nameplate(tmp_path / 'ok.png', [f'IMEI {NEW_IMEI}'])
    r_bad, r_good = ocr.read([bad, good])
    assert r_bad.error and r_good.candidates()['IMEI码'] == [NEW_IMEI]


def test_without_any_local_engine_it_degrades_clearly(project, monkeypatch, capsys):
    monkeypatch.setattr(ocr.shutil, 'which', lambda name: None)
    monkeypatch.delenv('DEVICE_OCR_DISABLE_VISION')  # Vision 本身在，但没有 swiftc 也没有编译好的程序
    assert ocr.engines() == {}
    assert '只做元数据预检' in ocr.describe()
    folder = project / '安装照片' / '无工具'
    nameplate_plain = folder / 'a.jpg'
    folder.mkdir(parents=True)
    Image.new('RGB', (1600, 1200), 'white').save(nameplate_plain)
    code, out = run('scan', folder, '--model', 'local', '-y', capsys=capsys)
    assert '只做元数据预检' in out
    assert code == 2 and '没有读到设备' in out  # 不编造设备


def test_compile_failure_degrades(monkeypatch, tmp_path):
    monkeypatch.delenv('DEVICE_OCR_DISABLE_VISION')
    monkeypatch.setattr(ocr, 'SOURCE', tmp_path / 'broken.swift')
    (tmp_path / 'broken.swift').write_text('this is not swift')
    assert ocr._vision_binary() is None


def test_candidate_patterns():
    r = ocr.Reading('x', 'test', ['IMEI: 8600 0000 0000 066', 'SN:ab-1234567', 'mac 001a.2b3c.4d5e', '电话 13800000000'])
    found = r.candidates()
    assert found == {'IMEI码': [DEVICES[0]['IMEI码']], 'MAC地址': ['001A.2B3C.4D5E'], '设备序列号': ['AB-1234567']}
