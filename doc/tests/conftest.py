import json
import os

import pytest


@pytest.fixture(autouse=True)
def work(tmp_path, monkeypatch):
    """每个测试一份临时根目录、档案库、历史和设置，碰不到真实资料。"""
    root = tmp_path / "Work"
    for c, name in (("甲公司", "广州_滨江大楼"), ("乙公司", "深圳_样例园区")):
        (root / c / "01_客户项目" / name).mkdir(parents=True)
    for k in [k for k in os.environ if k.startswith(("DOC_", "PROJECT_", "TIDY_"))]:
        if k != "DOC_OFFICE_TESTS":
            monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DOC_WORK", str(root))
    monkeypatch.setenv("DOC_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("DOC_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("DOC_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("DOC_TODAY", "2026-12-19")
    return root


def pytest_collection_modifyitems(items):
    if not os.environ.get("DOC_OFFICE_TESTS"):
        for x in items:
            if "office" in x.keywords:
                x.add_marker(pytest.mark.skip(reason="设 DOC_OFFICE_TESTS=1 才打开 Word、Excel 或编译 Swift"))


@pytest.fixture
def run(capsys):
    """运行命令，核对退出码，返回输出。"""
    from doc import cli

    def go(*args, code=0):
        got = cli.main([str(a) for a in args])
        out, err = capsys.readouterr()
        assert got == code, f"{args} 退出码 {got}\n{out}{err}"
        return out + err
    return go


@pytest.fixture
def js(run):
    return lambda *args, code=0: json.loads(run(*args, "--json", code=code))
