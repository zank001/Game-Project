"""ตัวอ่านราคาสด: ใช้ ccxt ตัวจริงต่อกับ Binance ปลอมในเครื่อง ผลต้องตรงกับการเล่นข้อมูลย้อนหลังทุกไม้"""
import numpy as np
import pytest

from core import market
from core.costs import funding_paid
from engine import paper_engine as pe
from engine.feed import LiveFeed, ReplayFeed, Unpublished
from engine.ledger import Ledger
from tests.fake import DAY, HOUR, T0, World, strat, walk
from tests.mock_binance import MockBinance


@pytest.fixture
def live(monkeypatch):
    """(ตลาดปลอม, ตัวอ่านราคาสด) นาฬิกาเดินตามตลาดปลอมเท่านั้น"""
    made = []

    def build(world, t, size=30):
        srv = MockBinance(world, t)
        made.append(srv)
        feed = LiveFeed(size, *reversed(srv.exchange()))
        monkeypatch.setattr(feed, "now", lambda: srv.t)
        real = feed.quotes

        def quotes():
            feed._quotes_at = 0.0                                     # เทสต์หมุนเวลาเร็วกว่าของจริง จึงไม่ใช้ราคาที่จำไว้
            return real()
        feed.quotes = quotes
        return srv, feed
    yield build
    for srv in made:
        srv.shutdown()


def coins(n=24 * 60):
    return World(*(walk(s, n=n, seed=k, vol=0.012, usd=u) for k, (s, u) in enumerate((("BTCUSDT", 9e8), ("ETHUSDT", 2e8), ("SOLUSDT", 4e7)))))


def test_clock_comes_from_the_exchange():
    srv = MockBinance(coins(), T0 + 50 * HOUR)
    try:
        assert abs(LiveFeed(30, *reversed(srv.exchange())).now() - srv.t) < 2000
    finally:
        srv.shutdown()


def test_candles_never_include_the_open_one_and_match_history(live):
    w = coins()
    srv, feed = live(w, T0 + 1200 * HOUR + 12 * 60_000)
    replay = ReplayFeed(w, srv.t)
    for _ in range(3):
        for sym in w.data:
            a, b = feed.candles(sym), replay.candles(sym)
            assert a.t[-1] + HOUR <= srv.t and np.array_equal(a.t, b.t)
            for k in "ohlc":
                assert np.allclose(getattr(a, k), getattr(b, k))
            assert np.allclose(a.qv, b.qv) and np.allclose(a.fr, b.fr) and np.array_equal(a.ft, b.ft)
        srv.t += HOUR
        replay.t += HOUR


def test_gap_after_sleep_is_filled(live):
    w = coins()
    srv, feed = live(w, T0 + 1100 * HOUR)
    feed.candles("BTCUSDT")
    srv.t += 37 * HOUR
    c = feed.candles("BTCUSDT")
    assert c.t[-1] + HOUR == srv.t and np.all(np.diff(c.t) == HOUR) and np.allclose(c.c[-5:], ReplayFeed(w, srv.t).candles("BTCUSDT").c[-5:])


def test_universe_skips_quarterly_and_stock_contracts(live, monkeypatch):
    srv, feed = live(coins(), T0 + 35 * DAY, size=2)
    monkeypatch.setattr("data.build_universe.NOT_A_COIN", frozenset())
    assert feed.members("liquid", srv.t) == ["BTCUSDT", "ETHUSDT"]                 # เรียงตามมูลค่าซื้อขาย 30 วันก่อนต้นเดือน
    assert feed.members("any", srv.t) == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert feed.members("majors", srv.t) == ["BTCUSDT", "ETHUSDT"]


def test_minute_bars_cover_a_long_sleep(live):
    srv, feed = live(coins(), T0 + 1100 * HOUR)
    bars = feed.bars("BTCUSDT", srv.t - 40 * HOUR)
    assert len(bars) == 40 * 60 and bars[-1][0] == srv.t and all(b[0] - a[0] == 60_000 for a, b in zip(bars, bars[1:]))
    assert feed.bars("BTCUSDT", srv.t) == []


@pytest.mark.parametrize("forgets", [False, True])
def test_coin_delisted_mid_month_is_noticed_within_minutes(live, monkeypatch, forgets):
    """ตลาดถอดเหรียญกลางเดือน: ต้องรู้เองภายใน 10 นาที เลิกฟังสัญญาณของมัน และยังบอกราคาสุดท้ายได้"""
    w = coins()
    srv, feed = live(w, T0 + 1100 * HOUR)
    clock = [1_000_000.0]
    monkeypatch.setattr("engine.feed.time.time", lambda: clock[0])
    assert "SOLUSDT" in feed.members("liquid", srv.t) and not feed.gone("SOLUSDT")
    last = feed.candles("SOLUSDT").c[-1]
    srv.halted.add("SOLUSDT")
    srv.forgets = forgets
    clock[0] += 601
    assert "SOLUSDT" not in feed.quotes() and feed.gone("SOLUSDT") and not feed.gone("BTCUSDT")
    assert feed.members("liquid", srv.t) == ["BTCUSDT", "ETHUSDT"]
    assert feed.last_price("SOLUSDT") == pytest.approx(last) == pytest.approx(w.data["SOLUSDT"].c[1099])


def test_exchange_maintenance_is_not_a_delisting(live):
    """ตลาดปิดปรับปรุงทั้งกระดาน ไม่ใช่เหรียญถูกถอด ห้ามปิดไม้ทั้งพอร์ต"""
    srv, feed = live(coins(), T0 + 1100 * HOUR)
    srv.halted |= set(srv.w.data)
    assert not any(feed.gone(s) for s in srv.w.data)


def test_live_engine_makes_the_same_trades_as_replay(live, tmp_path, monkeypatch):
    """เครื่องเดียวกัน กลยุทธ์เดียวกัน ราคาสดผ่าน ccxt กับข้อมูลย้อนหลัง ต้องเปิดไม้เดียวกันที่ราคาเดียวกัน"""
    w, start, end = coins(), T0 + 1010 * HOUR, T0 + 1110 * HOUR
    mods = {"toy": strat(stop_pct=0.03)}
    srv, feed = live(w, start + 5000)                                 # ของจริงไม่เคยตื่นตรงต้นชั่วโมงเป๊ะ
    monkeypatch.setattr(feed, "members", lambda kind, t: sorted(w.data))
    replay, led = ReplayFeed(w, start), {}
    for name, f, tick in (("live", feed, srv), ("replay", replay, replay)):
        eng = pe.Engine(f, Ledger(tmp_path / name / "p.db", 10_000), lambda: dict(mods), tmp_path / name)
        monkeypatch.setattr(pe, "SPREAD_NEED", 3)
        while tick.t <= end:
            eng.step()
            tick.t += HOUR
        led[name] = eng.led
    get = lambda x: {r["id"]: (r["entry_t"] // HOUR, r["status"], round(r["entry"], 9)) for r in x.rows("status IN ('open','closed')")}   # noqa: E731
    a, b = get(led["live"]), get(led["replay"])
    assert a == b and len(a) > 8
    nets = [(r["net"], led["replay"].rows("id=?", r["id"])[0]["net"]) for r in led["live"].rows("status='closed' AND why='ครบเวลา'")
            if r["signal_t"] % (8 * HOUR)]                            # เข้าตรงเวลาจ่าย funding พอดี backtest คิดแบบเสียเปรียบไว้ก่อน จึงไม่เท่ากัน
    assert len(nets) > 5 and all(x == pytest.approx(y, abs=1e-9) for x, y in nets)


@pytest.mark.parametrize("lag, looks", [(0, (5,)), (40, (5, 20, 65)), (1 << 40, (5, 65, 130))], ids=["ประกาศทันที", "ประกาศช้า 40 วินาที", "ไม่ประกาศเลย"])
def test_funding_due_at_the_very_moment_of_exit_is_paid(live, tmp_path, monkeypatch, lag, looks):
    """ไม้ครบเวลาตรงชั่วโมงจ่าย funding พอดี: ตลาดประทับเวลาหลังชั่วโมงไม่กี่มิลลิวินาที และอาจประกาศช้า ต้องยังถูกนับเหมือน backtest"""
    w, start, end = coins(), T0 + 1008 * HOUR, T0 + 1104 * HOUR
    mods = {"toy": strat(every=8, hold=8, stop_pct=0.2)}
    srv, feed = live(w, start)
    monkeypatch.setattr(feed, "members", lambda kind, t: sorted(w.data))
    monkeypatch.setattr(pe, "SPREAD_NEED", 1)
    eng = pe.Engine(feed, Ledger(tmp_path / "live" / "p.db", 10_000), lambda: dict(mods), tmp_path / "live")
    for hour in range(start, end + 1, HOUR):
        for sec in looks:                                             # เครื่องเทรดดูตลาดหลังต้นชั่วโมงเสมอ ไม่เคยตรงพอดี
            srv.t = hour + sec * 1000
            srv.funding_lag = lag * 1000 if hour >= start + 48 * HOUR else 0
            eng.step()
    done = eng.led.rows("status='closed' AND due_t>=?", start + 48 * HOUR)
    assert len(done) >= 10 and all(r["why"].startswith("ครบเวลา") and r["exit_t"] - r["due_t"] < 3 * 60_000 for r in done)
    for r in done:
        c = w.data[r["sym"]]
        paid = funding_paid(r["d"], r["entry_t"], r["due_t"], c.ft, c.fr)
        if lag > 1e6:
            assert r["funding"] == 0 and "ขาดข้อมูล funding" in r["why"]       # รอ 2 นาทีแล้วไม่มา: ปิดไม้ แต่ต้องบอกว่าต้นทุนไม่ครบ
        else:
            assert paid and r["funding"] == pytest.approx(paid) and "ขาดข้อมูล" not in r["why"]


def test_signals_wait_until_this_hours_funding_is_published(live):
    """กลยุทธ์ที่ใช้ funding ต้องเห็นรอบที่เพิ่งจ่ายเหมือนใน backtest ถ้าตลาดยังไม่ประกาศ แท่งนี้ถือว่ายังมาไม่ครบ"""
    w = coins()
    srv, feed = live(w, T0 + 1111 * HOUR + 5000)
    assert feed.candles("ETHUSDT").t[-1] + HOUR == T0 + 1111 * HOUR
    srv.t, srv.funding_lag = T0 + 1112 * HOUR + 5000, 30_000                    # 1112 หาร 8 ลงตัว = เวลาจ่าย
    with pytest.raises(Unpublished, match="ETHUSDT"):
        feed.candles("ETHUSDT")
    srv.t += 30_000
    c = feed.candles("ETHUSDT")
    assert c.t[-1] + HOUR == T0 + 1112 * HOUR == c.ft[-1]


def test_exchange_error_reaches_the_engine_loop(live):
    """ตลาดล่ม ต้องเป็นข้อผิดพลาดที่ main loop จับแล้วลองใหม่ได้ ไม่ใช่ราคาว่างเปล่าเงียบๆ"""
    import ccxt
    srv, feed = live(coins(), T0 + 1100 * HOUR)
    srv.fail = "bookTicker"
    with pytest.raises(ccxt.BaseError):
        feed.quotes()


def test_country_refusal_is_explained_in_thai_everywhere(live, monkeypatch, tmp_path, capsys, caplog):
    """Binance ไม่ให้บริการบางประเทศ เจ้าของต้องเห็นเหตุผลเดียวกันทุกที่ ไม่ใช่ข้อความโปรแกรม"""
    import desk
    from data import scan
    srv, _ = live(coins(), T0 + 1100 * HOUR)
    srv.refused = True
    monkeypatch.setattr("engine.feed.LiveFeed", lambda size: LiveFeed(size, *reversed(srv.exchange())))
    monkeypatch.setattr(pe, "_logging", lambda: None)
    monkeypatch.setattr("sys.argv", ["x"])
    for m in (desk, scan, pe):
        monkeypatch.setattr(m, "ROOT", tmp_path)
    why = "Binance ไม่ให้บริการจากประเทศที่เครื่องนี้ต่อเน็ตออกไป"

    assert not desk.check() and why in capsys.readouterr().out
    with pytest.raises(SystemExit, match=why):
        scan.main()
    with pytest.raises(Exception):
        pe.main(once=True)
    assert why in caplog.text and "restricted location" not in caplog.text


def test_451_inside_a_web_address_is_not_a_country_refusal():
    """เวลาในลิงก์มีเลข 451 อยู่ได้ ต้องไม่บอกสาเหตุผิด"""
    from engine.feed import why_offline
    why = why_offline(ConnectionError("GET https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&startTime=1704514500000"))
    assert why.startswith("ConnectionError") and "ประเทศ" not in why


def test_scan_runs_on_live_feed(live, monkeypatch):
    from data import scan
    srv, feed = live(coins(), T0 + 35 * DAY + 20 * 60_000)
    r = scan.scan(feed)
    assert r["coins"] == 3 and len(r["found"]["จ่าย funding"]) == 3
    assert any("ดัชนี" in m for m in r["missing"])
