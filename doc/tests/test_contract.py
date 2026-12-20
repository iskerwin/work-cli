"""十二种合同、角色、可选条款、从报价生成、比较和检查。"""
from decimal import Decimal as D

import pytest
from docx import Document

from doc import DocError, checks, clauses, contracts, quote
from doc.engine import fill_docx

A = {"名称": "示例物业有限公司", "统一社会信用代码": "91000000MA00000001", "地址": "示例路 1 号", "联系人": "李四 13800000000"}
B = {"名称": "样例科技有限公司", "统一社会信用代码": "91000000MA00000002", "地址": "样例路 2 号", "开户银行": "样例银行", "银行账号": "0000 1111"}


@pytest.fixture
def q():
    q = quote.empty(标题="监控项目")
    quote.add(q, "摄像机", 品牌="甲牌", 规格型号="C1", 单位="台", 数量=10, 进价=500, 进项税率="13%", 供应商="秘密供应商")
    quote.add(q, "网线", 规格型号="六类", 单位="米", 数量=380, 进价=2, 进项税率="13%")
    quote.add(q, "安装", 单位="点", 数量=10, 进价=80, 进项税率="3%")
    return q


def save(raw, path):
    path.write_bytes(raw)
    return path


@pytest.mark.parametrize("kind", clauses.TYPES)
def test_every_kind_builds_and_fills(kind, tmp_path):
    d = contracts.empty(kind, 甲方=A, 乙方=B)
    raw, left, _ = contracts.render(d, "HT-1", f"示例{kind}")
    f = save(raw, tmp_path / "a.docx")
    text = "\n".join(contracts.text(f))
    assert A["名称"] in text and B["统一社会信用代码"] in text and ("民法典" in text or kind == "补充协议")
    assert left and not [t for t in checks.blocking(checks.run(f, "contract")) if "没填" not in t and "没选" not in t]
    # 全部填上以后没有空，也没有阻断
    d["填写"] = {k: k.split("／")[0] if "／" in k else "100" if "总价" in k else "1" for k in left if k != "合同总价（大写）"}
    raw, left, _ = contracts.render(d, "HT-1", f"示例{kind}")
    assert left == [] and checks.blocking(checks.run(save(raw, f), "contract")) == []


def test_twelve_kinds():
    assert len(clauses.TYPES) == 12 and contracts.kind_of("维保") == "维保服务"
    with pytest.raises(DocError, match="不止一种"):
        contracts.kind_of("服务")


def test_from_quote_keeps_totals_and_hides_costs(q, tmp_path):
    total = quote.compute(q)["总价"]
    for kind in ("设备购销", "弱电工程施工"):
        for mode in quote.MODE:
            raw, _, amount = contracts.render(contracts.empty(kind, 甲方=A, 乙方=B), "HT-1", "x", q | {"计税": mode})
            text = "\n".join(contracts.text(save(raw, tmp_path / f"{kind}{mode}.docx")))
            assert D(amount) == quote.compute(q | {"计税": mode})["总价"] and "秘密供应商" not in text and "500.00" not in text
            table = Document(tmp_path / f"{kind}{mode}.docx").tables[1]
            cents = [D(fill_docx.text(fill_docx.cells(r._tr)[-1]).replace(",", "")) for r in table.rows[1:]]
            assert sum(cents[:-1]) == cents[-1] == D(amount), (kind, mode)
    assert total == D("7544.00")


def test_roles_flip(q, tmp_path):
    d = contracts.empty("设备购销", 甲方=A, 乙方=B)
    contracts.flip(d)
    assert d["我方"] == "甲方" and d["甲方"] == B
    raw, _, _ = contracts.render(d, "1", "x", q)
    assert f"甲方：{B['名称']}" in contracts.text(save(raw, tmp_path / "a.docx"))


def test_optional_and_removed_clauses(tmp_path):
    d = contracts.empty("设备购销", 可选条款=["廉洁"], 去掉条款=["包装和交付"])
    with pytest.raises(DocError, match="违约责任"):
        contracts.render(d, "1", "x")
    d["去掉条款"] = ["所有权"]
    text = "\n".join(contracts.text(save(contracts.render(d, "1", "x")[0], tmp_path / "a.docx")))
    assert "廉洁约定" in text and "产品所有权自" not in text
    assert "按第六条处理" in text  # 质量保证原来是第七条，编号和引用一起变
    for name in clauses.OPTIONAL:
        contracts.render(contracts.empty("技术服务", 可选条款=[name]), "1", "x")


def test_unknown_blank_and_amount_from_quote_are_refused(q):
    with pytest.raises(DocError, match="没有「不存在的空」"):
        contracts.render(contracts.empty("设备购销", 填写={"不存在的空": "1"}), "1", "x")
    with pytest.raises(DocError, match="由报价带入"):
        contracts.render(contracts.empty("设备购销", 填写={"税率": "9%"}), "1", "x", q)


def test_compare_puts_money_and_dates_first(q, tmp_path):
    d = contracts.empty("设备购销", 甲方=A, 乙方=B, 填写={"质保期": "24 个月", "包装方式": "原厂包装"})
    a = save(contracts.render(d, "1", "x", q)[0], tmp_path / "a.docx")
    d["填写"] = {"质保期": "12 个月", "包装方式": "纸箱包装"}
    b = save(contracts.render(d, "1", "x", q)[0], tmp_path / "b.docx")
    rows = contracts.compare(a, b)
    assert len(rows) == 2 and rows[0]["重要"] and "12 个月" in rows[0]["新"] and "包装" in rows[1]["新"]
    assert contracts.compare(a, a) == []
    assert "修订摘要" in "\n".join(contracts.text(save(contracts.summary(rows, "a", "b"), tmp_path / "s.docx")))
