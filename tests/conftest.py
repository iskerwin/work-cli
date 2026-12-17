import json
import os

import pytest

from project import cli, config, model


@pytest.fixture(autouse=True)
def work(tmp_path, monkeypatch):
    """每个测试一份临时根目录、状态目录和配置，碰不到真实资料。"""
    root = tmp_path / "Work"
    for c in ("甲公司", "乙公司"):
        (root / c / "01_客户项目").mkdir(parents=True)
    for k in [k for k in os.environ if k.startswith("PROJECT_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PROJECT_ROOT", str(root))
    monkeypatch.setenv("PROJECT_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("PROJECT_CONFIG", str(tmp_path / "config.yaml"))
    return root


@pytest.fixture
def run(capsys):
    """运行命令，返回 (退出码, 标准输出, 标准错误)。"""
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
def made(work, run):
    """一个标准智慧消防项目。"""
    run("new", "广州_滨江大楼", "--company", "甲公司", "--mode", "标准", "--category", "智慧消防", "--yes")
    return work / "甲公司/01_客户项目/广州_滨江大楼"


@pytest.fixture
def load():
    return lambda folder: model.load(folder, config.load())


def snapshot(folder):
    return {str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None for p in sorted(folder.rglob("*"))}
