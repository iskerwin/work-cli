import os

import pytest

from stock import db as D
from stock import ledger, master


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """每个测试一份临时库和状态目录，碰不到真实数据。"""
    for k in [k for k in os.environ if k.startswith("STOCK_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("STOCK_HOME", str(tmp_path / "lib"))
    monkeypatch.setenv("STOCK_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("STOCK_TODAY", "2026-12-18")
    monkeypatch.setenv("STOCK_OPERATOR", "测试员")
    return tmp_path / "lib"


@pytest.fixture
def go():
    """执行一次写入并做账实自检，返回最后一张单号。"""
    def run(work, *args, **kw):
        got = D.execute(lambda db: work(db, *args, **kw), True)
        with_audit()
        return got.docs[-1]["单号"]
    return run


def with_audit():
    db = D.read()
    try:
        assert ledger.audit(db) == []
    finally:
        db.con.close()


@pytest.fixture
def ask():
    """读一次库：ask(函数, 参数…)。"""
    def run(work, *args, **kw):
        db = D.read()
        try:
            return work(db, *args, **kw)
        finally:
            db.con.close()
    return run


@pytest.fixture
def base_data(go):
    for c in ("甲公司", "乙公司"):
        go(master.add, "company", {"名称": c})
    go(master.add, "company", {"名称": "某客户", "类型": "客户"})
    go(master.add, "location", {"名称": "主仓"})
    for s in ("供应商一", "供应商二"):
        go(master.add, "supplier", {"名称": s})
    for p in ("滨江", "城东"):
        go(master.add, "project", {"名称": p, "公司": "甲公司"})
    go(lambda db: db.con.execute("INSERT INTO setting(key,value) VALUES('默认公司','甲公司'),('默认位置','主仓')") and db.doc("资料"))
    go(master.add, "item", {"名称": "网线", "单位": "米", "管理": "分段"}, packs=["箱=305"])
    go(master.add, "item", {"名称": "水晶头", "单位": "个"})
    go(master.add, "item", {"名称": "摄像机", "单位": "台", "管理": "批次"})
    go(master.add, "item", {"名称": "录像机", "单位": "台", "管理": "序列号"})


@pytest.fixture
def sh(capsys):
    """运行一条命令，返回输出；退出码不对就失败。"""
    from stock import cli

    def run(*args, code=0):
        got = cli.main([str(a) for a in args])
        out = "".join(capsys.readouterr())
        assert got == code, f"{args} 退出码 {got}\n{out}"
        return out
    return run


@pytest.fixture
def js(sh):
    import json
    return lambda *args, code=0: json.loads(sh(*args, "--json", code=code))
