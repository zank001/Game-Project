"""ตัวจำลองเทรด: ราคาเข้าออก ต้นทุน funding จุดตัดขาดทุน และกติกาพอร์ต คำนวณเทียบมือ"""
import numpy as np
import pytest

from core import costs, market
from core.settings import DAY, HOUR
from core.simulate import Signal, portfolio, run_trade, stats

T0 = 1_700_006_400_000 - 1_700_006_400_000 % DAY          # เที่ยงคืน UTC


def candles(opens, highs=None, lows=None, closes=None, sym="AAA", ft=None, fr=None, t0=T0):
    o = np.array(opens, float)
    c = np.array(closes, float) if closes is not None else np.append(o[1:], o[-1])
    h = np.maximum(o, c) if highs is None else np.array(highs, float)
    l = np.minimum(o, c) if lows is None else np.array(lows, float)
    return market.make(sym, t0 + np.arange(len(o)) * HOUR, o, h, l, c, np.full(len(o), 1e6), ft, fr)


def sig(c, i, d=1, stop=90.0, hold=2, **kw):
    kw = {"strategy": "s", "behavior": "b", "slip": 0.0, **kw}
    return Signal(sym=c.sym, i=i, t=int(c.t[i]) + HOUR, d=d, stop=stop, hold=hold, **kw)


def test_enters_next_open_and_exits_on_time():
    c = candles([100, 101, 102, 110, 120])
    t = run_trade(c, sig(c, 0), slip_x=0)
    assert (t.entry, t.exit, t.why) == (101, 110, "ครบเวลา")
    assert t.entry_t == c.t[1] and t.exit_t == c.t[3] and t.signal_t == c.t[1]
    assert t.net == pytest.approx(110 / 101 - 1 - 0.0005 * (1 + 110 / 101))


def test_extra_delay_enters_one_candle_later():
    c = candles([100, 101, 102, 110, 120])
    t = run_trade(c, sig(c, 0), slip_x=0, delay=1)
    assert (t.entry, t.exit) == (102, 120)


@pytest.mark.parametrize("d, stop, bar, fill", [
    (+1, 95, (100, 101, 94, 99), 95),          # แตะจุดตัดระหว่างชั่วโมง
    (+1, 95, (93, 99, 92, 98), 93),            # เปิดกระโดดข้าม ได้ราคาเปิดที่แย่กว่า
    (-1, 105, (100, 106, 99, 100), 105),
    (-1, 105, (108, 109, 100, 101), 108),
], ids=["ซื้อ แตะจุดตัด", "ซื้อ กระโดดข้าม", "ขาย แตะจุดตัด", "ขาย กระโดดข้าม"])
def test_stop_fill_never_better_than_market(d, stop, bar, fill):
    o, h, l, cl = bar
    c = candles([100, 100, o, 100, 100], [100, 100, h, 100, 100], [100, 100, l, 100, 100], [100, 100, cl, 100, 100])
    t = run_trade(c, sig(c, 0, d, stop, hold=3), slip_x=0)
    assert (t.exit, t.why) == (fill, "ตัดขาดทุน")


def test_no_entry_when_price_already_past_the_stop():
    c = candles([100, 89, 88, 87])
    assert run_trade(c, sig(c, 0, +1, 90)) is None


def test_slippage_hurts_both_sides_both_ways():
    c = candles([100] * 6)
    for d, stop in ((1, 90), (-1, 110)):
        t = run_trade(c, sig(c, 0, d, stop, slip=0.001), slip_x=3)
        assert t.net == pytest.approx(-(0.0005 * 2 + 0.003 * 2), rel=0.02)


def test_funding_sign_and_entry_instant():
    ft, fr = np.array([10, 20, 30]), np.array([0.001, 0.002, -0.004])
    assert costs.funding_paid(+1, 10, 30, ft, fr) == pytest.approx(0.002 - 0.004 + 0.001)   # จ่าย ณ เวลาเข้า นับเป็นต้นทุน
    assert costs.funding_paid(-1, 10, 30, ft, fr) == pytest.approx(-0.002 + 0.004)          # ได้รับ ณ เวลาเข้า ไม่นับ
    assert costs.funding_paid(+1, 11, 19, ft, fr) == 0


def test_delisted_coin_closes_at_last_price():
    c = candles([100, 100, 80, 70], closes=[100, 100, 75, 60])
    t = run_trade(c, sig(c, 0, +1, 10, hold=24), slip_x=0)
    assert (t.exit, t.why) == (60, "ข้อมูลหมด")
    p = portfolio([sig(c, 0, +1, 10, hold=24)], {"AAA": c}, slip_x=0)
    assert (p.trades[0].exit, p.trades[0].why) == (60, "ข้อมูลหมด")


def test_portfolio_matches_single_trade_math():
    rng = np.random.default_rng(1)
    o = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 400)))
    cl = np.append(o[1:], o[-1])
    h, l = np.maximum(o, cl) * 1.004, np.minimum(o, cl) * 0.996
    c = candles(o, h, l, cl, ft=T0 + np.arange(0, 50) * 8 * HOUR, fr=rng.normal(0, 1e-4, 50))
    sigs = [sig(c, i, d, o[i] * (1 - d * 0.03), hold=12, slip=0.0003) for i, d in ((20, 1), (60, -1), (100, 1), (200, -1))]
    r = portfolio(sigs, {"AAA": c})
    assert len(r.trades) == 4
    for t in r.trades:
        s = next(s for s in sigs if s.t == t.signal_t)
        u = run_trade(c, s)
        assert (t.exit_t, t.why) == (u.exit_t, u.why)
        assert t.net == pytest.approx(u.net) and t.move == pytest.approx(u.move)
    assert r.equity[-1] == pytest.approx(10_000 + sum(t.pnl for t in r.trades))


def test_portfolio_stop_loses_what_was_planned():
    """โดนจุดตัดพอดี ต้องเสียเท่าความเสี่ยงที่ตั้งไว้ 0.25% รวมต้นทุน"""
    c = candles([100, 100, 100, 100], lows=[100, 100, 90, 100], highs=[100] * 4, closes=[100] * 4)
    r = portfolio([sig(c, 0, +1, 95, hold=3, slip=0.0005)], {"AAA": c})
    assert r.trades[0].why == "ตัดขาดทุน"
    assert r.trades[0].pnl == pytest.approx(-25.0, rel=0.002)


def test_portfolio_respects_behavior_cap_and_liquidity_order():
    cs = {k: candles([100.0] * 30, sym=k) for k in "ABC"}
    s = [sig(cs[k], 0, +1, 95, hold=10, rank=n) for n, k in ((2, "A"), (0, "B"), (1, "C"))]
    r = portfolio(s, cs)
    assert sorted(t.sym for t in r.trades) == ["B", "C"]                # หนาแน่นสุดสองตัวได้เข้า ตัวที่สามชนเพดาน
    assert r.refused == {"BEHAVIOR_CAP": 1}


def test_portfolio_locks_after_one_percent_day_and_reopens_next_day():
    n = 60
    crash = candles([100.0] * n, lows=[100, 100] + [50] * (n - 2), highs=[100.0] * n, closes=[100.0] * n, sym="X")
    s = [sig(crash, i, +1, 90, hold=5, behavior=f"b{i}", strategy=f"s{i}", risk=0.005) for i in (1, 2, 3, 4, 30)]
    r = portfolio(s, {"X": crash})
    # สองไม้แรกเสียรวม 0.9975% ยังไม่ถึง 1% ไม้ที่สามจึงเข้าได้ ไม้ที่สี่โดนล็อก วันถัดไปเข้าได้อีก
    assert [t.signal_t for t in r.trades] == [s[k].t for k in (0, 1, 2, 4)]
    assert r.refused["DAY_LOCK"] == 1


def test_stats_numbers():
    c = candles([100, 100, 110, 100, 100, 95, 95, 95])
    r = portfolio([sig(c, 0, +1, 50, hold=1), sig(c, 3, +1, 50, hold=1)], {"AAA": c}, slip_x=0)
    st = stats(r)
    assert st["trades"] == 2 and st["win"] == 0.5
    assert st["pf"] == pytest.approx(r.trades[0].pnl / -r.trades[1].pnl)
    assert st["mdd"] == pytest.approx(-r.trades[1].pnl / (10_000 + r.trades[0].pnl), rel=0.02)   # ระหว่างถือคิดค่าธรรมเนียมขาเดียว จึงต่างเล็กน้อย


def test_cut_candles_hide_the_future():
    c = candles(range(100, 130), ft=T0 + np.arange(1, 4) * 8 * HOUR, fr=np.ones(3))
    k = c.upto(7)
    assert len(k) == 8 and k.t[-1] == c.t[7]
    assert list(k.ft) == [T0 + 8 * HOUR]                                 # funding ที่จ่ายตอนแท่ง 7 ปิดพอดี รู้แล้ว


def test_missing_hours_are_filled_without_fake_volume():
    c = market.make("A", [0, HOUR, 4 * HOUR], [1, 2, 5], [1, 2, 5], [1, 2, 5], [1, 3, 5], [9, 9, 9])
    assert list(c.ok) == [True, True, False, False, True]
    assert list(c.o) == [1, 2, 3, 3, 5]
