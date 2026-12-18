import pytest

from stock import base
from stock.base import StockError


def test_split_is_exact():
    assert base.split(1000, [1, 1, 1]) == [334, 333, 333]
    assert sum(base.split(-101, [3, 7, 11])) == -101
    with pytest.raises(StockError):
        base.split(1, [0, 0])


def test_numbers():
    assert base.money("1,234.50 元") == 123450 and base.money("") is None and base.price("未知") is None and base.price("0") == 0
    assert (base.rate("13%"), base.rate("0.13"), base.rate("13"), base.rate("")) == (1300, 1300, 1300, None)
    assert base.amount(3000, base.price("33.3333")) == 10000
    for bad in ("1.234", "nan", "1e99", "x"):
        with pytest.raises(StockError):
            base.money(bad)
    assert base.day("2026/1/5") == "2026-01-05" and base.day("20260105") == "2026-01-05"
