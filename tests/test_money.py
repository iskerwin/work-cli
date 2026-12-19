from decimal import Decimal as D

import pytest

from doc import DocError, money, quote


@pytest.mark.parametrize("v", [None, "", " ", "未知", "?", "？", "-", "—", "/", "／", " - ", "?%", "-%", "%"])
def test_unknown_rate_is_none(v):
    assert money.rate(v) is None


@pytest.mark.parametrize("v", [None, "", "未知", "?", "？", "-", "—", "/", "／"])
def test_unknown_number_is_none(v):
    assert money.num(v) is None


@pytest.mark.parametrize("v, want", [("13", "0.13"), ("13%", "0.13"), ("13％", "0.13"), (0.13, "0.13"), (13, "0.13"), ("0", "0"), (0, "0"), ("0%", "0"), ("0.5%", "0.005")])
def test_rate(v, want):
    assert money.rate(v) == D(want)


@pytest.mark.parametrize("v", ["100", "-1", "-3%", "abc", "1e999"])
def test_bad_rate_is_refused(v):
    with pytest.raises(DocError):
        money.rate(v)


@pytest.mark.parametrize("v", ["-", "?", "/"])
def test_unknown_tax_goes_through_the_quote(v):
    """进项税率未知：能算，按不能抵扣并提醒；销项税率未知：报严重，不当成 0% 悄悄过去。"""
    q = quote.empty()
    quote.add(q, "摄像机", 单位="台", 数量=1, 进价=100, 进项税率=v)
    got = quote.compute(q)
    assert q["成本项"][0]["进项税率"] == "" and got["成本"] == 100 and any("进项税率未知" in t for _, t in got["提醒"])
    quote.edit(q, "L1", 税率=v)
    assert q["报价项"][0]["税率"] == "" and any(g == "严重" and "没有税率" in t for g, t in quote.compute(q)["提醒"])
    with pytest.raises(DocError, match="没有税率"):
        quote.public(q)


@pytest.mark.parametrize("v, want", [("0.05", "伍分"), ("0.5", "伍角整"), ("10", "壹拾元整"), ("105", "壹佰零伍元整"), ("10010.5", "壹万零壹拾元伍角整"), ("100000003", "壹亿零叁元整"),
                                     ("1.05", "壹元零伍分"), ("0", "零元整"), ("-3", "负叁元整")])
def test_amount_in_words(v, want):
    assert money.words(D(v)) == want


def test_split_never_loses_a_cent():
    got = money.split(D("100"), [D(1)] * 3)
    assert sum(got) == 100 and max(got) - min(got) <= D("0.01")
