"""库存、成本和冲销：每次写入后 go 都会做账实自检。"""
import sqlite3

import pytest

from stock import buying, ledger, master, pricing, undo
from stock import db as D
from stock.base import Conflict, Duplicate, StockError


@pytest.fixture(autouse=True)
def _data(base_data):
    pass


def buy(go, item, qty, price, sup="供应商一", **kw):
    return go(buying.create, sup, [{"物品": item, "数量": qty, "单价": price}], **kw)


def stocked(go, item, qty, price, **line):
    return go(buying.receive, buy(go, item, qty, price), [line] if line else [])


def segments(ask):
    return ask(lambda db: sorted((x[0] // 1000 for x in db.all("SELECT qty FROM stock WHERE segment=1 AND qty>0")), reverse=True))


def total(ask, sql, *a):
    return ask(lambda db: db.val(sql, *a))


def cost(ask, project="滨江"):
    return ask(lambda db: pricing.project_cost(db, master.named(db, "project", project)["id"]))


def dump():
    con = sqlite3.connect(D.db_path())
    try:
        return list(con.iterdump())
    finally:
        con.close()


# ── 验收场景 ──

def test_five_boxes_issue_380_metres(go, ask):
    stocked(go, "网线", "5箱", "610")
    out = go(ledger.spend, "领用", [{"物品": "网线", "数量": "380米"}], project="滨江")
    assert segments(ask) == [305, 305, 305, 230]
    assert total(ask, "SELECT count(DISTINCT batch_id) FROM stock WHERE qty>0") == 1
    assert cost(ask) == (380000, 76000, 0)  # 2 元/米
    go(ledger.give_back, out, [{"物品": "网线", "数量": "50;20"}])
    assert segments(ask) == [305, 305, 305, 230, 50, 20]
    assert cost(ask) == (310000, 62000, 0)
    with pytest.raises(StockError, match="超过"):
        go(ledger.give_back, out, [{"物品": "网线", "数量": "306米"}])


def test_remnants_do_not_make_one_long_piece(go, ask):
    go(ledger.opening, [{"物品": "网线", "数量": "80", "分段": "30;50", "单价": "2"}])
    with pytest.raises(StockError, match="单段"):
        go(ledger.spend, "领用", [{"物品": "网线", "数量": "80米"}], project="滨江")
    assert segments(ask) == [50, 30]
    go(ledger.spend, "领用", [{"物品": "网线", "数量": "28"}], project="滨江")
    assert segments(ask) == [50, 2]  # 用够用的最短段
    go(ledger.spend, "领用", [{"物品": "网线", "数量": "52"}], project="滨江", multi=True)
    assert segments(ask) == []


def test_whole_boxes_and_pieces_stay_continuous(go, ask):
    stocked(go, "网线", "3箱", "610")
    go(ledger.spend, "领用", [{"物品": "网线", "数量": "100", "根数": "4"}], project="滨江")
    assert segments(ask) == [305, 205, 5]
    stocked(go, "网线", "1箱", "610")
    with pytest.raises(StockError, match="单段"):  # 合计 820 米够 750，但没有三根 250 米的
        go(ledger.spend, "领用", [{"物品": "网线", "数量": "250", "根数": "3"}], project="滨江")
    go(ledger.spend, "领用", [{"物品": "网线", "数量": "2箱"}], project="滨江")
    assert segments(ask) == [205, 5]


def test_batches_10x500_and_20x560(go, ask):
    stocked(go, "摄像机", "10", "500")
    stocked(go, "摄像机", "20", "560")
    go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "15"}], project="滨江")
    assert cost(ask) == (15000, 780000, 0)
    assert ask(pricing.stock_price, 3)[0] == 5600000


def test_same_purchases_under_moving_average(go, ask):
    stocked(go, "水晶头", "10", "500")
    stocked(go, "水晶头", "20", "560")
    go(ledger.spend, "领用", [{"物品": "水晶头", "数量": "15"}], project="滨江")
    assert cost(ask) == (15000, 810000, 0)


def test_compare_latest_and_lowest(go, ask):
    buy(go, "摄像机", "10", "500", date="2026-10-01")
    buy(go, "摄像机", "20", "560", "供应商二", date="2026-11-01")
    got = ask(pricing.compare, "摄像机")
    assert (got["最近有效价"], got["最近日期"], got["历史最低"], got["最低日期"]) == ("560.00", "2026-11-01", "500.00", "2026-10-01")
    assert [x["供应商"] for x in got["供应商"]] == ["供应商一", "供应商二"]


# ── 收货 ──

def test_batch_pack_factor_overrides_item(go, ask):
    po = buy(go, "网线", "2箱", "600")
    go(buying.receive, po, [{"数量": "1箱", "换算": "箱=300"}])
    assert segments(ask) == [300]
    assert ask(lambda db: buying.state(db, buying.po(db, po)["id"]))["交付"] == "部分收货"
    go(buying.receive, po, [])
    assert segments(ask) == [305, 300, 5]
    with pytest.raises(StockError, match="超出|已收齐"):
        go(buying.receive, po, [{"数量": "1"}])


def test_partial_receipts_split_cents_exactly(go, ask):
    po = buy(go, "摄像机", "3", "33.3333", fees=["运费=0.01"])
    for _ in range(3):
        go(buying.receive, po, [{"数量": "1"}])
    assert total(ask, "SELECT sum(value) FROM batch") == 10001


@pytest.mark.parametrize("mode, shares", [("金额", [7500, 2500]), ("数量", [2500, 7500]), ("指定:1=40;2=60", [4000, 6000]), ("单独:滨江", [0, 0])])
def test_fee_modes(go, ask, mode, shares):
    go(buying.create, "供应商一", [{"物品": "水晶头", "数量": "10", "单价": "90"}, {"物品": "摄像机", "数量": "30", "单价": "10"}] if mode != "数量" else
       [{"物品": "水晶头", "数量": "10", "单价": "90"}, {"物品": "水晶头", "数量": "30", "单价": "10"}], fees=[f"运费=100:{mode}"])
    assert [x[0] for x in ask(lambda db: db.all("SELECT fee FROM po_line ORDER BY n"))] == shares


def test_quality_damage_and_replacement(go, ask):
    po = buy(go, "摄像机", "10", "100")
    go(buying.receive, po, [{"数量": "10", "损坏": "2", "待检": "3"}])
    with pytest.raises(StockError, match="可用"):
        go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "6"}], project="滨江")
    go(ledger.inspect, [{"物品": "摄像机", "数量": "3"}], "良品")
    go(buying.send_back, po, [{"数量": "2"}], "换货")
    s = ask(lambda db: buying.state(db, buying.po(db, po)["id"]))
    assert s["应付"] == 100000 and s["交付"] == "部分收货"
    go(buying.receive, po, [])
    assert total(ask, "SELECT sum(value) FROM stock") == 100000
    go(buying.send_back, po, [{"数量": "1"}], "退款")
    assert ask(lambda db: buying.state(db, buying.po(db, po)["id"]))["应付"] == 90000
    with pytest.raises(StockError, match="不够|超过"):
        go(buying.send_back, po, [{"数量": "10"}], "退款")


def test_direct_delivery_goes_to_project(go, ask):
    po = buy(go, "水晶头", "10", "3")
    out = go(buying.receive, po, [], project="滨江")
    assert cost(ask) == (10000, 3000, 0) and total(ask, "SELECT sum(qty) FROM stock") == 0
    go(ledger.give_back, out, [{"物品": "水晶头", "数量": "4"}])
    assert cost(ask) == (6000, 1800, 0)


def test_serials(go, ask):
    po = buy(go, "录像机", "2", "1500")
    with pytest.raises(StockError, match="序列号"):
        go(buying.receive, po, [])
    go(buying.receive, po, [{"序列号": "A1;A2"}])
    with pytest.raises(Conflict, match="已经入过库"):
        go(buying.receive, buy(go, "录像机", "1", "1600"), [{"序列号": "A1"}])
    with pytest.raises(StockError, match="序列号"):
        go(ledger.spend, "领用", [{"物品": "录像机", "数量": "1"}], project="滨江")
    out = go(ledger.spend, "领用", [{"物品": "录像机", "序列号": "A2"}], project="滨江")
    go(ledger.give_back, out, [{"物品": "录像机", "序列号": "A2"}])
    with pytest.raises(StockError, match="超退"):
        go(ledger.give_back, out, [{"物品": "录像机", "序列号": "A2"}])


# ── 未知价、补价、客户提供 ──

@pytest.mark.parametrize("item", ["水晶头", "摄像机"])
def test_unknown_price_is_not_zero_and_can_be_settled(go, ask, item):
    po = buy(go, item, "10", "")
    go(buying.receive, po, [])
    out = go(ledger.spend, "领用", [{"物品": item, "数量": "4"}], project="滨江")
    assert cost(ask) == (4000, 0, 4000)
    go(ledger.give_back, out, [{"物品": item, "数量": "1"}])
    fix = go(buying.reprice, po, 1, "7")
    assert cost(ask) == (3000, 2100, 0)
    assert ask(pricing.stock_price, 2 if item == "水晶头" else 3) == (70000, 7000, 0)
    go(undo.reverse, fix)
    assert cost(ask) == (3000, 0, 3000)
    assert ask(pricing.stock_price, 2 if item == "水晶头" else 3) == (None, 0, 7000)
    go(buying.reprice, po, 1, "0")
    assert cost(ask) == (3000, 0, 0)


def test_estimate_then_actual(go, ask):
    go(ledger.opening, [{"物品": "摄像机", "数量": "10", "单价": "100", "暂估": "是"}])
    go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "3"}], project="滨江")
    code = total(ask, "SELECT code FROM batch")
    go(buying.settle_batch, code, "110")
    assert cost(ask) == (3000, 33000, 0) and total(ask, "SELECT sum(value) FROM stock") == 77000
    assert total(ask, "SELECT estimated FROM batch") == 0


def test_customer_goods_cost_nothing(go, ask):
    go(ledger.opening, [{"物品": "摄像机", "数量": "5"}], owner="某客户")
    with pytest.raises(StockError, match="客户"):
        go(ledger.opening, [{"物品": "摄像机", "数量": "5", "单价": "3"}], owner="某客户")
    go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "2"}], project="滨江")
    assert cost(ask) == (2000, 0, 0)
    assert ask(pricing.stock_price, 3) == (None, 0, 0)


# ── 多公司、借还、调拨、预留 ──

def test_cross_company_use_keeps_owner(go, ask):
    po = buy(go, "摄像机", "10", "100", buyer="乙公司")
    go(buying.receive, po, [])
    got = D.execute(lambda db: ledger.spend(db, "领用", [{"物品": "摄像机", "数量": "4"}], project="滨江"), True)
    assert any("跨公司" in w for w in got.warnings)
    loan = go(ledger.lend, [{"物品": "摄像机", "数量": "3"}], "张三", company="甲公司", due="2026-12-20")
    assert total(ask, "SELECT count(DISTINCT owner_id) FROM stock WHERE qty>0") == 1
    with pytest.raises(StockError, match="不够|超过"):
        go(ledger.returned, loan, [{"物品": "摄像机", "数量": "4"}])
    go(ledger.returned, loan, [{"物品": "摄像机", "数量": "1"}])
    go(ledger.returned, loan, [])
    with pytest.raises(StockError, match="全部归还"):
        go(ledger.returned, loan, [])
    assert total(ask, "SELECT sum(qty) FROM stock s JOIN location l ON l.id=s.location_id WHERE l.kind='仓库'") == 6000


def test_two_owners_must_be_named(go):
    for c in ("甲公司", "乙公司"):
        go(buying.receive, buy(go, "摄像机", "5", "100", buyer=c), [])
    with pytest.raises(StockError, match="--owner"):
        go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "1"}], person="张三")
    go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "1"}], person="张三", owner="乙公司")


def test_transfer_in_transit_then_arrive(go, ask):
    go(master.add, "location", {"名称": "分仓"})
    stocked(go, "网线", "2箱", "610")
    code = total(ask, "SELECT min(code) FROM stock")
    move = go(ledger.transfer, [{"物品": "网线", "数量": "1箱"}], "分仓", transit=True)
    with pytest.raises(StockError, match="不够"):  # 在途的不能领
        go(ledger.spend, "领用", [{"物品": "网线", "数量": "2箱"}], project="滨江")
    go(ledger.arrive, move)
    with pytest.raises(StockError, match="没有在途"):
        go(ledger.arrive, move)
    assert total(ask, "SELECT l.name FROM stock s JOIN location l ON l.id=s.location_id WHERE s.code=?", code) == "分仓"  # 整段移动，标签不变


def test_reservation_protects_and_is_consumed(go, ask):
    stocked(go, "水晶头", "100", "1")
    held = go(ledger.reserve, "滨江", [{"物品": "水晶头", "数量": "80"}], until="2026-12-01")
    for bad in (lambda: go(ledger.spend, "领用", [{"物品": "水晶头", "数量": "21"}], project="城东"),
                lambda: go(ledger.reserve, "城东", [{"物品": "水晶头", "数量": "21"}])):
        with pytest.raises(StockError, match="预留"):
            bad()
    go(ledger.spend, "领用", [{"物品": "水晶头", "数量": "30"}], project="滨江")
    assert ask(lambda db: ledger.reserved(db, 2, 1)[0]["remain"]) == 50000
    with pytest.raises(Conflict):
        go(undo.reverse, held)
    go(ledger.release, expired=True)
    go(ledger.spend, "领用", [{"物品": "水晶头", "数量": "70"}], project="城东")


def test_need_plan_reserve_and_purchase(go, ask):
    go(lambda db: master.edit(db, "item", master.item(db, "水晶头"), {"供应商": "供应商二"}))
    stocked(go, "水晶头", "30", "1")
    go(buying.need, "滨江", [{"物品": "水晶头", "数量": "100", "预算单价": "1.2"}])
    D.execute(lambda db: buying.plan(db, "滨江", until="2027-01-01"), True)
    row = ask(lambda db: buying.gaps(db, 1))[0]
    assert (row["已预留"], row["在途采购"], row["缺口"]) == (30000, 70000, 0)
    po = total(ask, "SELECT d.no FROM po p JOIN doc d ON d.id=p.id WHERE p.state='计划'")
    with pytest.raises(StockError, match="计划"):
        go(buying.receive, po, [])
    go(buying.order, po, 1)
    go(buying.receive, po, [])
    go(ledger.spend, "领用", [{"物品": "水晶头", "数量": "40"}], project="滨江")
    assert ask(lambda db: buying.gaps(db, 1))[0]["已领用"] == 40000


# ── 盘点、报废、冲销 ──

def test_count_gain_loss_conflict(go, ask):
    stocked(go, "摄像机", "10", "100")
    one = lambda book, actual: [{"stock": 1, "book": book * 1000, "actual": actual * 1000}]
    go(ledger.count, one(10, 8))
    with pytest.raises(Conflict, match="变过"):
        go(ledger.count, one(10, 9))
    go(ledger.count, one(8, 9), source="file:1")
    with pytest.raises(Duplicate):
        go(ledger.count, one(8, 9), source="file:1")
    assert total(ask, "SELECT sum(qty) FROM stock") == 9000 and total(ask, "SELECT sum(value) FROM stock") == 90000


def test_scrap_damaged(go, ask):
    stocked(go, "摄像机", "10", "100", 数量="10", 损坏="1")
    go(ledger.scrap, [{"物品": "摄像机", "数量": "1"}], "摔坏", cond="损坏")
    assert total(ask, "SELECT sum(value) FROM stock") == 90000


def test_undo_is_blocked_by_dependents_and_restores_exactly(go, ask):
    receipt = stocked(go, "摄像机", "10", "100")
    before = ask(lambda db: [tuple(x) for x in db.all("SELECT id,qty,value FROM stock")])
    out = go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "4"}], project="滨江")
    with pytest.raises(Conflict, match=out):
        go(undo.reverse, receipt)
    go(undo.reverse, out)
    assert ask(lambda db: [tuple(x) for x in db.all("SELECT id,qty,value FROM stock")]) == before
    assert cost(ask) == (0, 0, 0)
    with pytest.raises(StockError, match="已冲销"):
        go(undo.reverse, out)
    go(undo.reverse, receipt)
    assert total(ask, "SELECT sum(qty) FROM stock") == 0


def test_weighted_receipt_undo_blocked_after_average_used(go):
    stocked(go, "水晶头", "10", "1")
    second = stocked(go, "水晶头", "10", "3")
    out = go(ledger.spend, "领用", [{"物品": "水晶头", "数量": "5"}], project="滨江")
    with pytest.raises(Conflict, match="加权"):
        go(undo.reverse, second)
    go(undo.reverse, out)
    go(undo.reverse, second)


def test_undo_of_moves_restores_place(go, ask):
    go(master.add, "location", {"名称": "分仓"})
    stocked(go, "录像机", "1", "100", 序列号="S1")
    stocked(go, "网线", "1箱", "610")
    place = lambda: ask(lambda db: [(x["serial"], x["location_id"], x["qty"]) for x in db.all("SELECT * FROM stock WHERE qty>0 ORDER BY id")])
    before = place()
    for lines in ([{"物品": "录像机", "序列号": "S1"}], [{"物品": "网线", "数量": "1箱"}], [{"物品": "网线", "数量": "100"}]):
        go(undo.reverse, go(ledger.transfer, lines, "分仓"))
        assert place() == before


def test_undo_master_data(go):
    a = go(master.add, "supplier", {"名称": "供应商三"})
    go(undo.reverse, a)
    b = go(master.add, "supplier", {"名称": "供应商三"})
    buy(go, "水晶头", "1", "1", "供应商三")
    with pytest.raises(Conflict, match="引用"):
        go(undo.reverse, b)


# ── 事务、并发、防重 ──

def test_failure_midway_leaves_nothing(go, monkeypatch):
    stocked(go, "摄像机", "10", "100")
    before, real, n = dump(), ledger.post, []

    def fail(*a, **kw):
        n.append(1)
        if len(n) == 2:
            raise sqlite3.OperationalError("disk I/O error")
        return real(*a, **kw)
    monkeypatch.setattr(ledger, "post", fail)
    with pytest.raises(StockError, match="没有写入"):
        go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "1"}, {"物品": "摄像机", "数量": "2"}], project="滨江")
    assert dump() == before


def test_bad_second_line_leaves_nothing(go):
    stocked(go, "摄像机", "10", "100")
    before = dump()
    with pytest.raises(StockError):
        go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "1"}, {"物品": "摄像机", "数量": "20"}], project="滨江")
    assert dump() == before


def test_preview_equals_execution_and_writes_nothing(go):
    stocked(go, "摄像机", "10", "100")
    work = lambda db: ledger.spend(db, "领用", [{"物品": "摄像机", "数量": "1"}], project="滨江")
    before, seen = dump(), D.execute(work, False)
    assert dump() == before
    done = D.execute(work, True, seen.data["库版本"])
    assert (done.lines, done.docs) == (seen.lines, seen.docs)
    with pytest.raises(Conflict, match="预览之后"):
        D.execute(work, True, seen.data["库版本"])


def test_handoff_counts_once(go, ask):
    stocked(go, "摄像机", "10", "100")
    take = lambda: go(ledger.spend, "领用", [{"物品": "摄像机", "数量": "1"}], project="滨江", handoff="JJ-1")
    first = take()
    with pytest.raises(Duplicate, match=first):
        take()
    assert total(ask, "SELECT sum(qty) FROM stock") == 9000
    go(undo.reverse, first)
    take()


def test_master_version_conflict(go, ask):
    v = ask(lambda db: master.item(db, "水晶头")["version"])
    edit = lambda val: go(lambda db: master.edit(db, "item", master.item(db, "水晶头"), {"最低库存": val}, version=v))
    edit("5")
    with pytest.raises(Conflict, match="已被改过"):
        edit("6")


def test_moves_cannot_be_edited(go):
    stocked(go, "摄像机", "1", "1")
    with sqlite3.connect(D.db_path()) as con:
        for sql in ("UPDATE move SET qty=1", "DELETE FROM move", "UPDATE stock SET qty=-1", "UPDATE stock SET value=1.5"):
            with pytest.raises(sqlite3.IntegrityError):
                con.execute(sql)


def test_two_processes_never_oversell(go, ask, tmp_path):
    import os
    import subprocess
    import sys
    stocked(go, "摄像机", "5", "100")
    code = "from stock import db,ledger\nfrom stock.base import StockError\ntry:\n db.execute(lambda d: ledger.spend(d,'领用',[{'物品':'摄像机','数量':'1'}],project='滨江'),True); print('ok')\nexcept StockError as e: print(e)"
    ps = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env=os.environ.copy()) for _ in range(8)]
    out = [p.communicate()[0].strip() for p in ps]
    assert out.count("ok") == 5 and all(x == "ok" or "没有可用库存" in x for x in out), out
    assert total(ask, "SELECT count(DISTINCT no) FROM doc WHERE kind='领用'") == 5
