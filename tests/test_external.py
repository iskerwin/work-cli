"""只读查询其他工具：替身核对隔离和降级；有本机仓库时用它们真实的命令行和临时数据。"""
import json
import os
import subprocess
import sys
from pathlib import Path

import docx
import pytest

from kb import external

REPOS = Path(__file__).parents[2]


def rows(got, tool, what=""):
    return next(r for r in got if r["工具"] == tool and what in r["内容"])


@pytest.fixture
def tool(libs, run, tmp_path):
    """装一个替身：tree 是公开的命令，answers 是 {子命令: 输出}。"""
    def go(name, tree, answers):
        f = tmp_path / f"{name}.py"
        f.write_text(f"import sys,json\na=sys.argv[1:]\nopen({str(tmp_path / 'calls')!r},'a').write(json.dumps(a)+'\\n')\n"
                     f"if a==['--describe-commands']: print(json.dumps({{'commands':[{{'path':p,'options':[{{'flag':x}} for x in o]}} for p,o in {tree!r}.items()]}}))\n"
                     f"else: print({answers!r}.get(a[0]+(' '+a[1] if a[0]+' '+a[1] in {answers!r} else ''),'x'))\n")
        run("config", "set", f"外部命令.{name}={sys.executable} {f}", "--yes")
    return go


def test_missing_or_old_tools_degrade(libs, run, js, tool):
    run("config", "set", *(f"外部命令.{t}=没有这个命令" for t in external.CALLS), "--yes")
    got = js("lookup", "JTY-1")
    assert [r["说明"] for r in got] == [f"本机没有 {t} 命令" for t in ("stock", "device", "project", "doc")]
    tool("device", {"device status": []}, {})
    assert "没有公开 device list" in rows(js("lookup", "x"), "device")["说明"]
    tool("project", {"project list": ["--json", "--company"]}, {"list": "不是 JSON"})
    assert "没有返回结果" in rows(js("lookup", "x"), "project")["说明"]


def test_rows_of_another_company_or_unknown_owner_are_dropped(libs, js, tool, tmp_path):
    tool("project", {"project list": ["--json", "--company"]}, {"list": json.dumps([{"公司": "甲公司", "名称": "a"}, {"公司": "乙公司", "名称": "b"}, {"名称": "c"}])})
    tool("device", {"device list": ["--json"]}, {"list": json.dumps([{"项目": "/w/甲公司/01_客户项目/x", "型号": "JTY-1"}, {"项目": "/w/乙公司/01_客户项目/x", "型号": "JTY-1"}, {"项目": "/w/甲公司/01_客户项目/y", "型号": "其他"}])})
    got = js("lookup", "JTY-1")
    assert [r["名称"] for r in rows(got, "project")["结果"]] == ["a"] and "没有显示" in rows(got, "project")["说明"]
    assert len(rows(got, "device")["结果"]) == 1


def test_prices_need_level_and_one_company(libs, run, js, tool, tmp_path):
    tool("stock", {"stock list": ["--json", "--owner"], "stock show": ["--json"]}, {
        "list 库存": json.dumps([{"所有者": "甲公司", "数量": "5"}]), "list 采购": json.dumps([{"单号": "CG-1", "采购公司": "甲公司"}, {"单号": "CG-2", "采购公司": "乙公司"}]),
        "show": json.dumps({"价格": [{"来源": "CG-1", "含税单价": "100"}, {"来源": "CG-2", "含税单价": "90"}, {"来源": "BJ-9", "含税单价": "80"}]})})
    assert "加 --level 机密" in rows(js("lookup", "JTY-1", "--tool", "stock"), "stock")["说明"]
    got = js("lookup", "JTY-1", "--tool", "stock", "--level", "机密")
    assert [r["含税单价"] for r in rows(got, "stock", "价格")["结果"]] == ["100"]
    both = js("lookup", "JTY-1", "--tool", "stock", "--level", "机密", "--company", "甲公司", "--company", "乙公司")
    assert "指定一家公司" in both[0]["说明"]
    calls = [json.loads(x) for x in (tmp_path / "calls").read_text().splitlines()]
    assert {c[0] for c in calls} == {"--describe-commands", "list", "show"}
    assert not any(b"100" in p.read_bytes() and b"CG-1" in p.read_bytes() for p in (tmp_path / "state").rglob("*") if p.is_file())


def test_doc_records_need_level_and_are_filtered_again(libs, js, tool):
    """doc 万一多给了别家的，这里还会再筛一遍。"""
    tool("doc", {"doc list": ["--json", "--company", "--archive"]}, {"list": json.dumps([{"编号": "HT-1", "公司": "甲公司"}, {"编号": "HT-2", "公司": "乙公司"}, {"编号": "HT-3"}])})
    assert "加 --level 机密" in rows(js("lookup", "x", "--tool", "doc"), "doc")["说明"]
    got = rows(js("lookup", "x", "--tool", "doc", "--level", "机密"), "doc")
    assert [r["编号"] for r in got["结果"]] == ["HT-1"] and "没有显示" in got["说明"]


def test_product_is_looked_up_by_its_model(libs, js, new, tool, tmp_path):
    i = new("产品", "某烟感", "--library", "甲库", "--set", "型号=JTY-9")
    tool("project", {"project list": ["--json", "--company"]}, {"list": "[]"})
    js("lookup", i, "--tool", "project")
    assert json.loads((tmp_path / "calls").read_text().splitlines()[-1])[1] == "JTY-9"


@pytest.mark.skipif(not all((REPOS / t / ".venv/bin" / t).exists() for t in external.CALLS), reason="本机没有这几个仓库的环境")
def test_real_tools_with_synthetic_data(libs, run, js, tmp_path, monkeypatch):
    work = tmp_path / "Work"
    for k, v in {"STOCK_HOME": "s", "STOCK_STATE": "ss", "DEVICE_STATE": "d", "DEVICE_CONFIG": "d.toml", "DEVICE_OUTPUT": "do", "PROJECT_STATE": "p", "PROJECT_CONFIG": "p.yaml", "DOC_HOME": "dh", "DOC_STATE": "dst",
                 "DOC_CONFIG": "doc.toml", "XDG_CACHE_HOME": "c", "TIDY_OUTPUT": "o"}.items():
        monkeypatch.setenv(k, str(tmp_path / "工具" / v))
    for k, v in {"DEVICE_ROOT": work, "PROJECT_ROOT": work, "DOC_WORK": work, "TIDY_WORK": work, "STOCK_OPERATOR": "t", "PYTHONDONTWRITEBYTECODE": "1"}.items():
        monkeypatch.setenv(k, str(v))

    def call(name, *args):
        done = subprocess.run([str(REPOS / name / ".venv/bin" / name), *map(str, args)], capture_output=True, text=True, stdin=subprocess.DEVNULL, env=dict(os.environ), check=False)
        assert done.returncode == 0, (name, args, done.stdout, done.stderr)
        return done.stdout

    call("stock", "config", "location", "主仓", "-y")
    call("stock", "supplier", "add", "合成供应商", "-y")
    call("stock", "item", "add", "烟感", "--set", "单位=台,型号=JTY-1", "-y")
    for c, price in (("甲公司", 101), ("乙公司", 97)):
        (work / c / "01_客户项目").mkdir(parents=True)
        call("stock", "config", "company", c, "-y")
        call("stock", "purchase", "add", "烟感", "5台", "--price", price, "--supplier", "合成供应商", "--buyer", c, "-y")
        call("project", "new", f"广州_JTY-1{c}", "--company", c, "--mode", "简单", "-y")
        call("device", "add", work / c / "01_客户项目" / f"广州_JTY-1{c}", "--set", "设备类型=烟感", "--set", "型号=JTY-1", "--set", "安装位置=大厅", "-y")
        d = docx.Document()
        for text in ("购销合同", f"甲方：{c}", "乙方：合成供应商", "标的：烟感 JTY-1", "合同总价：1000 元"):
            d.add_paragraph(text)
        d.save(work / c / "01_客户项目" / f"广州_JTY-1{c}" / f"购销合同_JTY-1{c}.docx")
        call("doc", "adopt", work / c / "01_客户项目" / f"广州_JTY-1{c}" / f"购销合同_JTY-1{c}.docx", "-y")
    assert len(json.loads(call("doc", "list", "JTY-1", "--archive", "--json"))) == 2  # 两家都真的登记了
    for o in json.loads(call("stock", "list", "采购", "--json")):
        call("stock", "inventory", "receive", o["单号"], "--location", "主仓", "-y")
    run("config", "set", *(f"外部命令.{t}={REPOS / t}/.venv/bin/{t}" for t in external.CALLS), "--yes")
    got = js("lookup", "JTY-1", "--level", "机密")
    assert [r["数量"] for r in rows(got, "stock", "库存")["结果"]] == ["5"]
    prices = rows(got, "stock", "价格")["结果"]
    assert [(r["供应商"], r["含税单价"]) for r in prices] == [("合成供应商", "101.00")]
    assert [r["安装位置"] for r in rows(got, "device")["结果"]] == ["大厅"]
    assert [r["名称"] for r in rows(got, "project")["结果"]] == ["广州_JTY-1甲公司"]
    for c, mine in (("甲公司", got), ("乙公司", js("lookup", "JTY-1", "--level", "机密", "--company", "乙公司"))):
        record, = rows(mine, "doc")["结果"]
        assert record["公司"] == c and c in record["标题"]
        assert {"甲公司": "乙公司", "乙公司": "甲公司"}[c] not in json.dumps(mine, ensure_ascii=False)
    assert "加 --level 机密" in rows(js("lookup", "JTY-1"), "doc")["说明"]
