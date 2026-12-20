"""真实的本地识别：内容是当场画出来的合成文字。"""
import shutil
import sys
from pathlib import Path

import docx
import pytest

from kb import ocr

FONT = next((f for f in ("/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc", "/System/Library/Fonts/PingFang.ttc") if Path(f).exists()), "")
pytestmark = pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swiftc") or not FONT, reason="没有 Vision、swiftc 或中文字体")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """编译一次，各测试共用。"""
    with pytest.MonkeyPatch.context() as m:
        m.delenv("KB_OCR_OFF", raising=False)
        m.setenv("KB_STATE", str(tmp_path_factory.mktemp("ocr")))
        ocr.binary.cache_clear()
        assert ocr.binary()
        return ocr.binary()


@pytest.fixture(autouse=True)
def on(built, home, monkeypatch):
    monkeypatch.delenv("KB_OCR_OFF")
    at = home / "state/bin"
    at.mkdir(parents=True)
    shutil.copy2(built, at / built.name)
    ocr.binary.cache_clear()


def draw(path, *lines):
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1400, 160 * len(lines) + 80), "white")
    for n, text in enumerate(lines):
        ImageDraw.Draw(img).text((60, 40 + 160 * n), text, fill="black", font=ImageFont.truetype(FONT, 72))
    img.save(path)


def test_pictures_scans_and_embedded_images(libs, run, js):
    src = libs / "来源/甲库"
    draw(src / "铭牌.png", "智慧消防网关", "型号 ZJZK-XF-2")
    draw(libs / "a.png", "扫描件第一页甲")
    draw(libs / "b.png", "巡检记录第二页")
    from PIL import Image

    Image.open(libs / "a.png").save(src / "扫描.pdf", save_all=True, append_images=[Image.open(libs / "b.png")])
    d = docx.Document()
    d.add_paragraph("接线图如下")
    d.add_picture(str(libs / "b.png"))
    d.save(src / "带图.docx")
    run("refresh")
    hit = js("find", "消防网关")["结果"][0]
    assert (hit["标题"], hit["命中位置"]) == ("铭牌", "图片文字")
    assert {(h["标题"], h["命中位置"]) for h in js("find", "巡检记录")["结果"]} == {("扫描", "第 2 页"), ("带图", "内嵌图片 image1.png")}


def test_secret_in_a_picture(libs, run, js):
    src = libs / "来源/甲库"
    draw(src / "贴纸.png", "平台登录密码：", "SIMULATION2026")
    run("refresh")
    assert "疑似含凭据" in js("find", "贴纸")["结果"][0]["说明"]
    assert not any(b"SIMULATION" in p.read_bytes().upper() for p in (libs / "state").rglob("*") if p.is_file())
    assert "疑似有密码" in run("add", src / "贴纸.png", "--library", "甲库", "--yes", code=2)


def test_skipped_pictures_are_read_next_time(libs, run, js):
    draw(libs / "来源/甲库/铭牌.png", "智慧消防网关")
    run("refresh", "--no-ocr")
    assert js("find", "消防网关")["共"] == 0
    run("refresh")
    assert js("find", "消防网关")["共"] == 1
    run("edit", "铭牌", "--set", "品牌=海湾", "--yes")  # 改资料卡不丢识别出的文字
    assert js("find", "消防网关")["结果"][0]["品牌"] == "海湾"
