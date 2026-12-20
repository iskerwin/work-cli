"""照片归组：标识互相矛盾时不合并、保留两份证据、核实前不导出；缺拍摄时间不说时间相近。"""
from device import records as rec

IMEI = '860000000000066'


def plate(imei='', sn='', taken='2026-12-02 10:00', place='一层'):
    return {'类型': '铭牌', '拍摄时间': taken, 'devices': [{'IMEI码': imei, '设备序列号': sn, '安装位置': place}]}


def test_same_imei_different_sn_stays_two_rows_marked_for_check():
    rows, links = rec.group({'a.jpg': plate(IMEI, 'SN-A'), 'b.jpg': plate(IMEI, 'SN-B')}, {})
    assert len(rows) == 2
    assert {r['设备序列号'] for r in rows} == {'SN-A', 'SN-B'}  # 两份证据原样保留，不改成问号
    assert all(rec.blocked(r) for r in rows)
    assert {l['照片'] for l in links} == {'a.jpg', 'b.jpg'} and len({l['记录号'] for l in links}) == 2


def test_same_sn_different_imei_stays_two_rows():
    other = '490154203237518'
    rows, _ = rec.group({'a.jpg': plate(IMEI, 'SN-A'), 'b.jpg': plate(other, 'SN-A')}, {})
    assert len(rows) == 2 and {r['IMEI码'] for r in rows} == {IMEI, other}
    assert all(rec.blocked(r) for r in rows)


def test_complementary_shots_still_merge():
    rows, _ = rec.group({'a.jpg': plate(IMEI, ''), 'b.jpg': plate(IMEI, 'SN-A')}, {})
    assert len(rows) == 1 and rows[0]['设备序列号'] == 'SN-A' and not rec.blocked(rows[0])


def test_blocked_rows_are_not_exported_until_checked():
    rows, _ = rec.group({'a.jpg': plate(IMEI, 'SN-A'), 'b.jpg': plate(IMEI, 'SN-B')}, {})
    rows[0]['待核对'] = ''  # 人工核实后删掉说明
    assert not rec.blocked(rows[0]) and rec.blocked(rows[1])


def test_near_shot_without_time_is_not_called_close_in_time():
    facts = {'a.jpg': plate(IMEI, 'SN-A', taken=''),
             'b.jpg': {'类型': '近景', '拍摄时间': '', 'devices': [{'安装位置': '一层'}]}}
    _, links = rec.group(facts, {})
    near = next(l for l in links if l['照片'] == 'b.jpg')
    assert near['确认'] == '待确认' and '时间相近' not in near['依据'] and '缺少拍摄时间' in near['依据']
    facts['a.jpg']['拍摄时间'] = '2026-12-02 10:00'
    facts['b.jpg']['拍摄时间'] = '2026-12-02 10:05'
    _, links = rec.group(facts, {})
    assert '相差 5 分钟' in next(l for l in links if l['照片'] == 'b.jpg')['依据']
