"""--set 和 --line 的每个字段：帮助里写了的，从命令行真的能用；TUI 走同一条命令。"""
import argparse

import pytest

from stock import cli, describe, master, tui

LEAVES = [(path.split()[1:], p) for path, _, p in describe.walk(cli.build()) if not describe.subs(p)]
WITH = [(path, x) for path, p in LEAVES for x in p._actions if getattr(x, "fields", None)]
SAMPLE = {"名称": "新名称", "分类": "线缆", "规格": "六类", "品牌": "某牌", "型号": "X-1", "单位": "米", "管理": "批次", "成本": "批次", "最低库存": "5", "质保": "24", "供应商": "供应商一", "参考价": "1.5", "备注": "说明，带逗号",
          "状态": "停用", "联系人": "李四", "电话": "010-1", "结算": "月结", "账期": "30", "收款账户": "尾号 1234", "供货": "线缆", "类型": None, "公司": "试验公司", "保管人": "王五", "来源": "/x/y"}
SHOWN = {"参考价": "1.50"}


@pytest.fixture(autouse=True)
def _base(sh):
    sh("config", "company", "试验公司", "-y")
    sh("supplier", "add", "供应商一", "-y")


def make(table, n):
    return {"item": ["item", "add", n, "--set", "单位=个"], "supplier": ["supplier", "add", n]}.get(table, ["config", table, n])


def test_reported_command(sh, js):
    sh("config", "project", "测试现场", "--set", "公司=试验公司", "-y")
    assert js("show", "测试现场")["公司"] == "试验公司"


def test_parser_carries_the_same_fields_as_help():
    """运行时用的字段表就是 -h 和 Tab 用的那一张，每个命令各自核对。"""
    top = cli.build()
    assert len(WITH) > 20
    for path, x in WITH:
        _, p = next(y for y in LEAVES if y[0] == path)
        need = [a for a in p._actions if a.required or (not a.option_strings and a.nargs not in ("?", "*"))]
        argv = path + [v for a in need for v in ([a.option_strings[-1]] if a.option_strings else []) + [next(iter(a.choices)) if a.choices else "1"]]
        a = top.parse_args(argv)
        assert (a.set_table if x.dest == "set" else a.table) == x.fields, path


@pytest.mark.parametrize("path, x", WITH, ids=lambda v: " ".join(v) if isinstance(v, list) else v.dest)
def test_every_field_is_known_at_run_time(path, x, sh, capsys):
    """逐个字段真的运行一次：可以因为业务原因失败，但不能说没有这个字段。"""
    p = next(p for q, p in LEAVES if q == path)
    need = [a for a in p._actions if a.required or (not a.option_strings and a.nargs not in ("?", "*"))]
    argv = path + [v for a in need for v in ([a.option_strings[-1]] if a.option_strings else []) + [next(iter(a.choices)) if a.choices else "1"]]
    preview = ["-n"] if any("-n" in a.option_strings for a in p._actions) else []
    for field in x.fields:
        cli.main([*argv, f"--{x.dest}", f"{field}=1", *preview])
        assert "没有字段" not in "".join(capsys.readouterr()), (path, field)
    cli.main([*argv, f"--{x.dest}", "不存在的=1", *preview])
    out = "".join(capsys.readouterr())
    if path != ["scan", "confirm"]:  # 先查识别单，再解析字段
        assert "没有字段「不存在的」" in out and all(f in out for f in x.fields), path


@pytest.mark.parametrize("table", list(master.FIELDS))
def test_every_master_field_is_saved(table, sh, js):
    """新增和修改都逐字段写入，再读出来核对。"""
    for new in (True, False):
        for n, field in enumerate(master.FIELDS[table]):
            value = SAMPLE[field] or {"company": "客户", "location": "个人"}[table]
            name = f"{table}{n}{'新' if new else '改'}"
            text = f"{field}={value.replace('，', chr(92) + '，')}"
            if new and field == "名称":
                continue
            if new:
                extra = ["--set", "单位=个"] if table == "item" and field not in ("单位",) else []
                head = [x for x in make(table, name) if not x.startswith("单位") and x != "--set"]
                sh(*head, *extra, "--set", text, "-y")
            else:
                sh(*make(table, name), "-y")
                sh(*(["item", "edit", name] if table == "item" else ["supplier", "edit", name] if table == "supplier" else ["config", table, name]), "--set", text, "-y")
            found = js("show", value if field == "名称" else name)
            assert found[field] == SHOWN.get(field, value), (table, field, new)
            if field == "名称":
                break


def test_giveback_honours_batch(sh, js):
    sh("config", "location", "主仓", "-y")
    sh("item", "add", "工具", "--set", "单位=把,管理=批次", "-y")
    for _ in range(2):
        sh("inventory", "add", "工具", "1", "--price", "9", "-y")
    codes = [x["批次"] for x in js("list", "库存")]
    loan = js("inventory", "lend", "工具", "2", "--person", "张三", "-y")["单据"][0]["单号"]
    sh("inventory", "giveback", "--from", loan, "--line", f"物品=工具,数量=1,批次={codes[1]}", "-y")
    assert {x["批次"]: x["位置"] for x in js("list", "库存")} == {codes[0]: "（借出）", codes[1]: "主仓"}


# ── TUI 用的是同一条命令 ──

@pytest.fixture
def play(monkeypatch, capsys):
    monkeypatch.delenv("STOCK_FZF", raising=False)
    monkeypatch.setattr(cli, "tty", lambda: True)

    def go(key, *answers, code=0):
        left = [str(a) for a in answers]
        monkeypatch.setattr("builtins.input", lambda q="": (print(q), left.pop(0))[1])
        got = tui.act(key)
        out = "".join(capsys.readouterr())
        assert got == code and not left, f"{key} 退出码 {got}，没用到 {left}\n{out}"
        return out
    return go


def test_tui_adds_every_kind_of_master(play, js):
    play("new-company", "客户甲", 2, "y")
    play("new-location", "现场一", 4, 3, "y")  # 现场；公司列表：跳过、新增、试验公司…
    play("new-project", "测试现场", 2, "y")
    play("new-supplier", "供应商二", "李四", "010", 2, "尾号 1", "45", "y")
    play("new-item", "六类网线", "米", 3, "线缆", "某牌", "A,B", "", "100", "箱=305", "6901", "y")
    assert js("show", "测试现场")["公司"] == "试验公司" and js("show", "现场一")["类型"] == "现场"
    assert js("show", "供应商二")["账期"] == "45"
    got = js("show", "6901")
    assert (got["型号"], got["管理"], got["最低库存"], got["包装"]) == ("A,B", "分段", "100", "1 箱 = 305 米")


def test_tui_edits_items_and_suppliers(play, js, sh):
    sh("item", "add", "水晶头", "--set", "单位=个", "-y")
    fields = list(master.FIELDS["item"])
    play("edit-item", 2, fields.index("备注") + 1, "红色，盒装", "y")
    play("edit-item", 2, fields.index("供应商") + 1, 2, "y")
    play("edit-supplier", 2, list(master.FIELDS["supplier"]).index("结算") + 1, 3, "y")
    got = js("show", "水晶头")
    assert (got["备注"], got["供应商"], js("show", "供应商一")["结算"]) == ("红色，盒装", "供应商一", "月结")
