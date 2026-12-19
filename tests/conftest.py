"""每个测试一套临时配置、状态和两家合成公司，碰不到真实资料。"""
import json
import os

import pytest

from kb import cli, ocr


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in [k for k in os.environ if k.startswith(("KB_", "XDG_", "STOCK_", "DEVICE_", "PROJECT_", "DOC_", "TIDY_", "CLAUDE_OUTPUT"))]:
        monkeypatch.delenv(k)
    (tmp_path / "home").mkdir()
    for k, v in {"HOME": tmp_path / "home", "KB_CONFIG": tmp_path / "config.yaml", "KB_STATE": tmp_path / "state", "XDG_STATE_HOME": tmp_path / "xdg", "KB_OCR_OFF": "1", "KB_NOTIFY_OFF": "1"}.items():
        monkeypatch.setenv(k, str(v))
    ocr.binary.cache_clear()
    yield tmp_path
    ocr.binary.cache_clear()


@pytest.fixture
def run(capsys):
    """运行命令，核对退出码，返回输出。"""
    def go(*args, code=0):
        got = cli.main([str(a) for a in args])
        out, err = capsys.readouterr()
        assert got == code, f"{args} 退出码 {got}\n{out}{err}"
        return out + err
    return go


@pytest.fixture
def js(run):
    return lambda *args, code=0: json.loads(run(*args, "--json", code=code))


@pytest.fixture
def libs(tmp_path, run):
    """共享库和甲、乙两家公司，各带一个只读来源。"""
    for name, owner in (("共享", ""), ("甲库", "甲公司"), ("乙库", "乙公司")):
        src = tmp_path / "来源" / name
        src.mkdir(parents=True)
        run("config", "library", name, "--dir", tmp_path / "库" / name, *(["--owner", owner] if owner else []), "--yes")
        run("config", "source", name, "--dir", src, "--yes")
    run("config", "set", "默认公司=甲公司", "--yes")
    return tmp_path


@pytest.fixture
def new(js):
    """新建一条，返回标识。"""
    def go(kind, title, *args, body="", tmp=[0]):
        got = js("new", kind, title, *args, "--yes")
        return got["标识"]
    return go


def titles(rows):
    return [r["标题"] for r in rows]
