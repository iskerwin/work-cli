"""每个测试一套临时主目录、映像和替身；碰不到真实映像、钥匙串、废纸篓和访达。"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import seam

from vault import cli, config, image, system

HDIUTIL = shutil.which("hdiutil")


def create(path, *more, size="16m", stdin=None):
    subprocess.run(["hdiutil", "create", "-size", size, "-fs", "APFS", "-volname", "VaultTest", "-type", "UDIF", *more, str(path)],
                   stdin=stdin, check=True, capture_output=True)
    return path


@pytest.fixture(scope="session")
def template(tmp_path_factory):
    """系统 hdiutil 建的 AES-256 映像，口令随机、只经匿名管道。"""
    if not HDIUTIL:
        pytest.skip("需要 macOS 的 hdiutil")
    with seam.piped(seam.TOKEN) as r:
        return create(tmp_path_factory.mktemp("template") / "t.dmg", "-encryption", "AES-256", "-stdinpass", stdin=r)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch, capfd):
    tmp_path = tmp_path.resolve()
    for k in [k for k in os.environ if k.startswith(("VAULT_", "XDG_"))]:
        monkeypatch.delenv(k)
    for d in ("home", "t", "bin", "trash"):
        (tmp_path / d).mkdir()
    for k, v in {"HOME": "home", "VAULT_IMAGE": "库.dmg", "VAULT_MOUNT": "opened", "VAULT_CONFIG": "config.toml", "VAULT_STATE": "state"}.items():
        monkeypatch.setenv(k, str(tmp_path / v))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "t"))
    info = seam.only_under(tmp_path)  # 单独留一份：测试会改写 image._info，收尾只认这一份
    monkeypatch.setattr(image, "_info", info)
    log = "with open(here / 'log', 'a') as f: f.write(json.dumps([Path(sys.argv[0]).name, sys.argv[1:]]) + '\\n')\n"
    monkeypatch.setattr(system, "TRASH", seam.double(tmp_path / "bin/trash", log + "shutil.move(sys.argv[1], here.parent / 'trash')"))
    monkeypatch.setattr(system, "OPEN", seam.double(tmp_path / "bin/open", log))
    monkeypatch.setattr(system, "BRCTL", seam.double(tmp_path / "bin/brctl", log))
    assert config.image() == tmp_path / "库.dmg" and str(config.mount()).startswith(str(tmp_path))
    yield tmp_path
    monkeypatch.setattr(image, "_info", info)
    left = info() or info()  # 偶尔漏报，空的再看一遍
    for i in left:
        for e in i["system-entities"]:
            if "mount-point" in e:
                subprocess.run(["hdiutil", "detach", e["dev-entry"]], capture_output=True, check=False)
    out, err = capfd.readouterr()
    assert seam.TOKEN not in out + err
    assert not left, "测试结束时还有没推出的映像"


@pytest.fixture
def calls(home):
    return lambda: [json.loads(x) for x in (home / "bin/log").read_text().splitlines()] if (home / "bin/log").exists() else []


@pytest.fixture
def run(capfd):
    """运行命令，核对退出码，返回全部输出；每次都查口令有没有露出来。"""
    def go(*args, code=0):
        capfd.readouterr()
        got = cli.main([str(a) for a in args])
        out, err = capfd.readouterr()
        assert seam.TOKEN not in out + err
        assert got == code, f"{args} 退出码 {got}\n{out}{err}"
        return out + err
    return go


@pytest.fixture
def js(run):
    return lambda *args, code=0: json.JSONDecoder().raw_decode(run(*args, "--json", code=code))[0]


@pytest.fixture
def vault(home, template, monkeypatch):
    """一份真的加密映像，口令经匿名管道。"""
    shutil.copyfile(template, home / "库.dmg")
    monkeypatch.setattr(system, "passphrase", lambda: seam.piped(seam.TOKEN))
    return home / "库.dmg"


@pytest.fixture
def opened(vault, home, run, monkeypatch):
    """用户已经打开的映像；测试完推出。"""
    info = image._info
    run("open")
    yield home / "opened"
    monkeypatch.setattr(image, "_info", info)
    if a := image.attached(image.locate(vault)):
        image.eject(image.locate(vault), a)


@pytest.fixture
def secret(home):
    """合成的资料：子文件夹、空文件夹、隐藏文件、空文件。"""
    d = home / "资料"
    (d / "子/空").mkdir(parents=True)
    (d / "a.txt").write_bytes(os.urandom(70_000))
    (d / "子/.隐藏").write_text("合成")
    (d / "子/空文件").touch()
    return d


def content(folder):
    folder = Path(folder)
    return {str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None for p in sorted(folder.rglob("*"))}


def in_vault(path):
    """映像里除系统自己的以外，所有的相对路径（含隐藏的）。"""
    with image.session(image.locate(path), readonly=True) as s:
        return {k: v for k, v in content(s.mount).items() if not k.startswith((".fseventsd", ".Spotlight", ".Trashes"))}
