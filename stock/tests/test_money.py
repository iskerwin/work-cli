"""付款、退款、发票、垫付：交付、付款、发票状态各算各的。"""
import pytest

from stock import buying, ledger, money, undo
from stock import db as D
from stock.base import Conflict, Duplicate, StockError


@pytest.fixture
def po(go, base_data):
    def make(total, sup="供应商一", **kw):
        return go(buying.create, sup, [{"物品": "水晶头", "数量": "10", "单价": str(total / 10)}], **kw)
    return make


@pytest.fixture
def state(ask):
    return lambda no: ask(lambda db: buying.state(db, buying.po(db, no)["id"]))


def test_three_orders_two_payments_one_invoice(go, po, state):
    a, b, c = po(3000), po(5000), po(2000)
    go(money.pay, "6000", [a, b])
    assert [(state(x)["已付"], state(x)["付款"]) for x in (a, b, c)] == [(300000, "已付清"), (300000, "部分付款"), (0, "未付")]
    go(money.pay, "4000", [b, c])
    assert all(state(x)["付款"] == "已付清" and state(x)["发票"] == "未开" and state(x)["交付"] == "未收货" for x in (a, b, c))
    with pytest.raises(StockError, match="没有可分配|超额"):
        go(money.pay, "1", [c])
    go(money.invoice, "12345678", "10000", [a, b, c])
    assert [state(x)["已开票"] for x in (a, b, c)] == [300000, 500000, 200000]
    with pytest.raises(Duplicate):
        go(money.invoice, "12345678", "10000", [a, b, c])
    with pytest.raises(StockError):
        go(money.invoice, "2", "1", [a])


def test_deposit_and_instalments(go, po, state):
    with pytest.raises(StockError, match="分期合计"):
        po(1000, dues=["定金=30%@2026-12-20"])
    x = po(1000, dues=["定金=30%@2026-12-20", "尾款=700@2027-01-20"])
    go(money.pay, "300", [x], kind="定金")
    go(money.pay, "700", [x], kind="尾款")
    assert state(x)["付款"] == "已付清"


def test_prepaid_balance(go, po, state, ask):
    p = go(money.pay, "1000", [], supplier="供应商一")
    a = po(600)
    go(money.apply, p, [a])
    assert state(a)["付款"] == "已付清"
    with pytest.raises(StockError, match="超退"):
        go(money.refund, p, "401")
    go(money.refund, p, "400")
    with pytest.raises(StockError, match="没有余额"):
        go(money.apply, p, [po(5)])


def test_return_credit_offsets_next_order(go, po, state):
    a, b = po(1000), po(500)
    go(buying.receive, a, [])
    p = go(money.pay, "1000", [a])
    with pytest.raises(StockError, match="超退"):
        go(money.refund, p, "1", a)
    go(buying.send_back, a, [{"数量": "3"}], "退款")
    assert state(a)["付款"] == "多付待退"
    go(money.refund, p, "100", a)
    go(money.apply, p, [b])
    assert state(a)["付款"] == "已付清" and state(b)["已付"] == 20000


def test_duplicate_payment(go, po):
    a = po(1000)
    go(money.pay, "100", [a], ref="R1")
    with pytest.raises(Duplicate, match="R1"):
        go(money.pay, "200", [a], ref="R1")
    with pytest.raises(Duplicate, match="同一天"):
        go(money.pay, "100", [a])
    go(money.pay, "100", [a], repeat=True)


def test_advance_and_reimbursement_add_no_cost(go, po, ask):
    a = po(1000)
    p = go(money.pay, "1000", [a], person="张三")
    count = lambda: ask(lambda db: (db.val("SELECT count(*) FROM pay"), db.val("SELECT count(*) FROM move")))
    before = count()
    go(money.reimburse, [p], "BX-1")
    assert count() == before
    with pytest.raises(Duplicate):
        go(money.reimburse, [p], "BX-2")


def test_paying_for_another_company_warns(go, po):
    a = po(100)
    got = D.execute(lambda db: money.pay(db, "100", [a], company="乙公司"), True)
    assert any("代付" in w for w in got.warnings)


def test_supplier_mix_and_red_invoice(go, po, state):
    a, b = po(100), po(100, "供应商二")
    with pytest.raises(StockError, match="供应商"):
        go(money.pay, "200", [a, b])
    go(money.invoice, "1", "100", [a], tax="11.5")
    go(money.invoice, "2", "-40", [a])
    assert state(a)["发票"] == "部分开票"
    late = go(money.invoice, "3", "60", [], supplier="供应商二")
    go(money.match, "3", [b])
    assert state(b)["已开票"] == 6000
    with pytest.raises(Conflict):
        go(undo.reverse, late)


def test_undo_order_after_payment_is_blocked(go, po, state):
    a = po(100)
    p = go(money.pay, "100", [a])
    with pytest.raises(Conflict, match=p):
        go(undo.reverse, a)
    go(undo.reverse, p)
    assert state(a)["付款"] == "未付"
    go(undo.reverse, a)


def test_unknown_price_is_unknown_payable(go, base_data, state):
    x = go(buying.create, "供应商一", [{"物品": "水晶头", "数量": "10"}])
    assert state(x)["应付"] is None
    zero = go(buying.create, "供应商一", [{"物品": "水晶头", "数量": "10", "单价": "0"}])
    assert state(zero)["应付"] == 0


def test_short_delivery_reduces_payable(go, po, state):
    a = po(1000)
    go(buying.receive, a, [{"数量": "8"}])
    go(buying.send_back, a, [{"数量": "2"}], short=True)
    assert state(a)["应付"] == 80000 and state(a)["交付"] == "已收齐"
