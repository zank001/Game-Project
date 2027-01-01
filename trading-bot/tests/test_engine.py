"""เครื่องเทรดเงินจำลอง: ซ้อมสี่เรื่องที่คู่มือหน้า 07 บังคับให้ผ่านก่อนเดิน 24/7 และเทียบกับ backtest ทุกไม้

  เครื่องดับแล้วเปิดใหม่ / ราคาค้าง / สัญญาณซ้ำ / STOP.flag
"""
import csv
from dataclasses import replace
from functools import lru_cache
from types import SimpleNamespace

import numpy as np
import pytest

from core import events
from core.simulate import portfolio, run_trade
from engine import paper_engine as pe
from engine.feed import Quote, ReplayFeed
from engine.ledger import Ledger
from lab import strategy
from risk import risk_wall
from tests.fake import DAY, HOUR, T0, World, strat, walk


@pytest.fixture
def desk(tmp_path):
    """โต๊ะเทรดพร้อมใช้: คืนฟังก์ชันสร้างเครื่องใหม่บนสมุดบัญชีเดิม"""
    def build(feed, mods, **kw):
        return pe.Engine(feed, Ledger(tmp_path / "state" / "paper.db", 10_000), lambda: dict(mods), tmp_path, **kw)
    build.root = tmp_path
    return build


def warm(feed, eng, hours=30):
    """เก็บสเปรดให้ครบก่อนเริ่มเทรด เหมือนวันแรกของเครื่องจริง"""
    mods, eng.strategies, eng.mods = eng.strategies, lambda: {}, {}
    for _ in range(hours):
        eng.step()
        feed.t += HOUR
    eng.strategies, eng.mods = mods, mods()


def run(feed, eng, until):
    while feed.t <= until:
        eng.step()
        feed.t += HOUR


def read(root, name):
    with (root / "reports" / name).open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


# ---------- เทียบกับ backtest ----------

def test_engine_and_backtest_agree_on_every_trade(desk, monkeypatch):
    """ข้อมูลเดียวกัน กติกาเดียวกัน ต้องได้ไม้เดียวกัน ราคาเดียวกัน กำไรเท่ากัน"""
    monkeypatch.setattr(pe.passmarks, "REVIEW_EVERY", 10**9)                 # backtest ไม่มีการพักกลยุทธ์ จึงปิดไว้เฉพาะเทสต์นี้
    w = World(*(walk(s, seed=k, vol=0.012, usd=u) for k, (s, u) in enumerate((("AAA", 9e8), ("BBB", 2e8), ("CCC", 4e7), ("DDD", 5e6)))))
    mods = {"toy": strat(), "toy2": strat("toy2", "other-behavior", every=11, hold=9, stop_pct=0.012)}
    for m in mods.values():
        m.RISK = 0.001                                                       # ไม้เล็ก จะได้ไม่ชนเบรก 5% ก่อนเทียบครบ
    start = T0 + 200 * HOUR
    feed = ReplayFeed(w, start - 31 * HOUR)
    eng = desk(feed, mods)
    warm(feed, eng, 30)
    run(feed, eng, T0 + 24 * 40 * HOUR + 2 * DAY)
    sig = [s for m in mods.values() for s in strategy.all_signals(w, m, since=start)]
    test = portfolio(sig, w.data, slip_x=1)
    end = test.brake_date or 1 << 62                                         # เครื่องจริงหยุดที่เบรก 5% ส่วน backtest แค่จดวันที่ไว้
    want = {(t.strategy, t.sym, t.signal_t): t for t in test.trades if t.signal_t < end}
    got = {(r["strategy"], r["sym"], r["signal_t"]): r for r in eng.led.rows("status='closed' AND signal_t<?", end)}
    assert len(want) > 100 and set(got) == set(want)
    assert test.brake_date is None or risk_wall.stop_flag_on(desk.root)       # เบรกทำงานวันเดียวกับที่ backtest บอก
    for k, t in want.items():
        r = got[k]
        assert (r["entry_t"], r["exit_t"], r["why"]) == (t.entry_t, t.exit_t, t.why), k
        assert r["net"] == pytest.approx(t.net, abs=1e-9) and r["pnl"] == pytest.approx(t.pnl, rel=1e-5)
    assert {t.why for t in want.values()} >= {"ครบเวลา", "ตัดขาดทุน"}
    assert eng.led.get("cash") == pytest.approx(10_000 + sum(r["pnl"] for r in eng.led.rows("status='closed'")))


# ---------- เครื่องดับแล้วเปิดใหม่ ----------

def test_restart_changes_nothing(desk, tmp_path):
    """ดับเครื่องทุกชั่วโมงแล้วเปิดใหม่ ผลต้องเท่ากับเครื่องที่ไม่เคยดับ"""
    w, end = World(walk("AAA", seed=5), walk("BBB", seed=6)), T0 + 400 * HOUR
    a = ReplayFeed(w, T0 + 170 * HOUR)
    eng = desk(a, {"toy": strat()})
    while a.t <= end:
        eng.step()
        a.t += HOUR
        eng.led.db.close()
        eng = desk(a, {"toy": strat()})
    b = ReplayFeed(w, T0 + 170 * HOUR)
    never = pe.Engine(b, Ledger(tmp_path / "other" / "p.db", 10_000), lambda: {"toy": strat()}, tmp_path / "other")
    run(b, never, end)
    dump = lambda e: [tuple(r) for r in e.led.rows()]                       # noqa: E731
    assert dump(eng) == dump(never) and eng.led.rows("status='closed'")
    fills = eng.led.db.execute("SELECT order_id, side, COUNT(*) n FROM fills GROUP BY 1,2").fetchall()
    assert all(f["n"] == 1 for f in fills)


def test_crash_between_fill_and_status_leaves_no_half_trade(desk):
    """ล้มกลางการบันทึก: ต้องไม่เหลือไม้ครึ่งเดียว"""
    w = World(walk("AAA", seed=5))
    feed = ReplayFeed(w, T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    warm(feed, eng)
    while not eng.led.rows("status='pending'"):
        eng._listen(feed.t)
        feed.t += HOUR
    oid = eng.led.rows("status='pending'")[0]["id"]
    bad = dict(entry_t=1, entry_raw=1.0, entry=1.0, used_slip=0.0, notional=None, used_risk=0.0, due_t=1, checked_t=1)
    with pytest.raises(Exception):
        eng.led.open(oid, **bad)                                            # fill ต้องมีขนาดไม้ จึงล้ม
    assert eng.led.rows("id=?", oid)[0]["status"] == "pending"
    assert eng.led.db.execute("SELECT COUNT(*) FROM fills").fetchone()[0] == 0


def test_stop_hit_while_bot_was_asleep(desk):
    """บอทหลับ 10 ชั่วโมง ราคาแตะจุดตัดระหว่างนั้น ต้องปิดที่ราคาและเวลาที่แตะจริง"""
    w = World(walk("AAA", seed=5, vol=0.02))
    feed = ReplayFeed(w, T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat(hold=24, stop_pct=0.01)})
    warm(feed, eng)
    while not eng.led.rows("status='open'"):
        eng.step()
        feed.t += HOUR
    sid = eng.led.rows("status='open'")[0]["id"]
    feed.t += 10 * HOUR
    eng.step()
    r = eng.led.rows("id=?", sid)[0]
    assert r["why"] == "ตัดขาดทุน" and r["exit_t"] < feed.t


# ---------- ราคาค้าง ----------

class Frozen(ReplayFeed):
    """ตลาดที่ราคาเสนอหยุดเดินไป `age` มิลลิวินาที"""
    age = 0

    def quotes(self):
        return {s: replace(q, t=q.t - self.age) for s, q in super().quotes().items()}


def first_signal(feed, eng):
    """เดินเครื่องจนถึงแท่งที่จะมีสัญญาณ แล้วหยุดก่อนทำรอบนั้น"""
    while (feed.t - T0) // HOUR % 17:
        eng.step()
        feed.t += HOUR


def test_stale_price_blocks_entry_but_fresh_price_lets_it_in(desk):
    feed = Frozen(World(walk("AAA", seed=5)), T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    warm(feed, eng)
    first_signal(feed, eng)
    feed.age = 61_000
    eng.step()
    assert [r["status"] for r in eng.led.rows("signal_t=?", feed.t)] == ["pending"]
    feed.t, feed.age = feed.t + 5 * 60_000, 0
    eng.step()
    assert eng.led.rows("status='open'")


def test_stale_price_until_window_ends_is_skipped(desk):
    feed = Frozen(World(walk("AAA", seed=5)), T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    warm(feed, eng)
    first_signal(feed, eng)
    feed.age = 61_000
    eng.step()
    feed.t += 11 * 60_000
    eng.step()
    r = eng.led.rows("status='skipped'")[-1]
    assert r["reason"] == "STALE" and not eng.led.rows("status='open'")


def test_slow_download_never_enters_on_the_price_from_before_it(desk):
    """ดึงแท่งของทุกเหรียญกินเวลา 90 วินาที ต้องเข้าที่ราคาล่าสุด ไม่ใช่ราคาที่อ่านไว้ก่อนเริ่มดึง"""
    class Slow(ReplayFeed):
        busy = 0

        def candles(self, sym):
            c = super().candles(sym)
            self.t += self.busy
            return c

        def quotes(self):                                                    # ราคาค่อยๆ ไหลขึ้นระหว่างชั่วโมง
            up = 1 + self.t % HOUR / HOUR * 0.01
            return {s: Quote(q.t, q.bid * up, q.ask * up) for s, q in super().quotes().items()}

    feed = Slow(World(walk("AAA", seed=5)), T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    warm(feed, eng)
    first_signal(feed, eng)
    feed.busy = 90_000
    eng.step()
    r = eng.led.rows("status='open'")[0]
    assert r["entry_t"] == feed.t and r["entry_raw"] == feed.quotes()["AAA"].mid


# ---------- เหรียญถูกถอดออกจากตลาด ----------

class Delisted(ReplayFeed):
    """เหรียญ `dead` ถูกถอดเมื่อเวลา `at`: ไม่มีราคาเสนอ และตลาดไม่ยอมให้ข้อมูลของมันอีกเลย"""
    dead, at = "BBB", 1 << 62

    def _out(self, sym):
        return sym == self.dead and self.t >= self.at

    def _ask(self, name, sym, *a):
        if self._out(sym):
            raise RuntimeError("Invalid symbol.")
        return getattr(super(), name)(sym, *a)

    def gone(self, sym):
        return self._out(sym) or super().gone(sym)

    def quotes(self):
        return {s: q for s, q in super().quotes().items() if not self._out(s)}

    def candles(self, sym):
        return self._ask("candles", sym)

    def bars(self, sym, since):
        return self._ask("bars", sym, since)

    def funding(self, sym, a, b):
        return self._ask("funding", sym, a, b)

    def last_price(self, sym):
        return None if self._out(sym) else super().last_price(sym)


def test_one_delisted_coin_never_blocks_the_others(desk):
    """BBB ถูกถอดขณะถืออยู่ จุดตัดขาดทุนของ CCC ต้องทำงาน สัญญาณใหม่ต้องยังถูกจด และ BBB ต้องไม่ค้างในพอร์ต"""
    c = walk("CCC", seed=6, vol=0.002)
    for x in (c.o, c.h, c.l, c.c):
        x[243:] *= 0.9                                                       # ร่วงแรงตอนชั่วโมงที่ 243
    feed = Delisted(World(walk("BBB", seed=5, vol=0.002), c), T0 + 200 * HOUR)
    eng = desk(feed, {"toy": strat(every=10, hold=20, side=1)})
    warm(feed, eng)
    run(feed, eng, T0 + 241 * HOUR)
    assert {r["sym"] for r in eng.led.rows("status='open'")} == {"BBB", "CCC"}
    feed.at = T0 + 242 * HOUR
    run(feed, eng, T0 + 262 * HOUR)
    bbb, ccc = (eng.led.rows("sym=? AND status='closed'", s)[0] for s in ("BBB", "CCC"))
    assert ccc["why"] == "ตัดขาดทุน" and ccc["exit_t"] == T0 + 243 * HOUR
    assert bbb["why"].startswith("ข้อมูลหมด") and bbb["exit_t"] == feed.at
    assert bbb["move"] == pytest.approx(bbb["stop"] / bbb["entry_raw"] - 1)   # ไม่รู้ราคาสุดท้าย จึงคิดว่าโดนตัดขาดทุน ไม่เดาเข้าข้างตัวเอง
    assert {(r["sym"], r["signal_t"]) for r in eng.led.rows("signal_t>?", feed.at)} == {("CCC", T0 + h * HOUR) for h in (250, 260)}
    assert eng.led.get("beat") == feed.t - HOUR


def test_trades_wait_when_the_stop_check_fails(desk):
    """ตลาดไม่ตอบเรื่องแท่งย่อย: ห้ามปิดตามเวลาโดยไม่รู้ว่าโดนตัดขาดทุนไปแล้วหรือยัง และห้ามเปิดไม้ใหม่ พอตลาดกลับมาค่อยทำต่อ"""
    class Mute(ReplayFeed):
        mute = False

        def bars(self, sym, since):
            if self.mute:
                raise RuntimeError("Too many requests")
            return super().bars(sym, since)

    feed = Mute(World(walk("AAA", seed=5, vol=0.002)), T0 + 200 * HOUR)
    eng = desk(feed, {"toy": strat(every=10, hold=5, side=1)})
    warm(feed, eng)
    eng.step()                                                                # ชั่วโมงที่ 230 มีสัญญาณ เปิดไม้แรก ครบเวลาชั่วโมงที่ 235
    first = eng.led.rows("status='open'")[0]
    feed.mute = True
    feed.t = T0 + 240 * HOUR                                                  # ครบเวลาไปแล้ว และมีสัญญาณใหม่รออยู่
    eng.step()
    assert eng.led.rows("id=?", first["id"])[0]["status"] == "open" and not eng.led.rows("status='open' AND id!=?", first["id"])
    feed.mute = False
    eng.step()
    assert eng.led.rows("id=?", first["id"])[0]["status"] == "closed" and eng.led.rows("status='open' AND id!=?", first["id"])


@pytest.mark.parametrize("coins", [1, 2, 4])
def test_signals_survive_an_outage_however_few_coins_are_traded(desk, coins):
    """ตลาดล่ม 7 นาทีตอนแท่งปิด (นานกว่าที่รอแท่งช้า): ต้องรอ ไม่ใช่ถือว่าฟังแล้ว สัญญาณของชั่วโมงนั้นจึงไม่หาย"""
    class Down(ReplayFeed):
        down = False

        def candles(self, sym):
            if self.down:
                raise ConnectionError("ตลาดล่ม")
            return super().candles(sym)

    feed = Down(World(*(walk(f"C{k}", seed=k) for k in range(coins))), T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    warm(feed, eng)
    first_signal(feed, eng)
    hour, feed.down = feed.t, True
    for minute in range(8):
        feed.t = hour + minute * 60_000
        with pytest.raises(ConnectionError):
            eng.step()
    feed.down = False
    eng.step()
    assert len(eng.led.rows("signal_t=?", hour)) == coins and eng.led.get("heard") == hour


# ---------- สัญญาณซ้ำ / หมดอายุ / ไม่ได้อนุมัติ ----------

def test_duplicate_signals_make_one_order(desk):
    w = World(walk("AAA", seed=5))
    feed = ReplayFeed(w, T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    warm(feed, eng)
    first_signal(feed, eng)
    for _ in range(3):
        eng.led.put(heard=feed.t - HOUR)                                     # บังคับให้ฟังแท่งเดิมซ้ำ
        eng.step()
    assert len(eng.led.rows("signal_t=?", feed.t)) == 1
    assert eng.led.db.execute("SELECT COUNT(*) FROM fills WHERE side='in'").fetchone()[0] == 1


def test_old_signals_are_logged_not_chased_and_get_imaginary_result(desk):
    w = World(walk("AAA", seed=5))
    feed = ReplayFeed(w, T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    warm(feed, eng)
    eng.step()
    feed.t += 60 * HOUR                                                      # หลับไป 60 ชั่วโมง
    eng.step()
    late = eng.led.rows("status='skipped' AND reason='EXPIRED'")
    assert len(late) >= 3
    sims = {(s.sym, s.t): s for s in strategy.all_signals(w, strat())}
    for r in late:
        if r["why"]:
            assert r["net"] == pytest.approx(run_trade(w.data["AAA"], sims["AAA", r["signal_t"]], 1.0).net)
    assert any(r["net"] is not None for r in late)
    rows = read(desk.root, "skipped.csv")
    assert rows[0]["ไม่เข้าเพราะ"] == pe.WORDS["EXPIRED"] and rows[0]["ถ้าเข้า สุทธิ %"]


def test_only_approved_untouched_strategies_run(tmp_path, monkeypatch):
    (tmp_path / "reports").mkdir()
    (tmp_path / "strategies").mkdir()
    monkeypatch.setattr(strategy, "DIR", tmp_path / "strategies")
    monkeypatch.setattr(strategy, "LOCKS", tmp_path / "strategies" / "LOCKS.json")
    code = 'ID="idea-{0}"\nBEHAVIOR="trend"\nUNIVERSE="any"\nHOLD=4\nRISK=0.0025\nSETTINGS={{}}\ndef signals(c): ...\n'
    book = []
    for k, ok in (("a", "yes"), ("b", "no"), ("c", "yes"), ("d", "YES ")):
        (tmp_path / "strategies" / f"idea_{k}.py").write_text(code.format(k))
        book.append({"idea_id": f"idea-{k}", "code_hash": strategy.lock(f"idea-{k}"), "approved": ok})
    with (tmp_path / "reports" / "winners.csv").open("w", newline="") as f:
        out = csv.DictWriter(f, ["idea_id", "code_hash", "approved"])
        out.writeheader()
        out.writerows(book)
    with (tmp_path / "strategies" / "idea_c.py").open("a") as f:
        f.write("# แก้หลังอนุมัติ\n")
    assert set(pe.approved(tmp_path)) == {"idea-a", "idea-d"}
    assert pe.approved(tmp_path / "nowhere") == {}


def test_strategy_tested_on_another_number_of_coins_does_not_run(tmp_path, monkeypatch):
    """ผ่านทดสอบกับ 30 เหรียญ แล้วเจ้าของเปลี่ยนเป็น 50 ใน config.toml: กลยุทธ์นั้นยังไม่เคยถูกทดสอบกับเหรียญชุดใหม่"""
    (tmp_path / "reports").mkdir()
    (tmp_path / "strategies").mkdir()
    monkeypatch.setattr(strategy, "DIR", tmp_path / "strategies")
    monkeypatch.setattr(strategy, "LOCKS", tmp_path / "strategies" / "LOCKS.json")
    code = 'ID="idea-{0}"\nBEHAVIOR="trend"\nUNIVERSE="{1}"\nHOLD=4\nRISK=0.0025\nSETTINGS={{}}\ndef signals(c): ...\n'
    with (tmp_path / "reports" / "winners.csv").open("w", newline="") as f:
        out = csv.DictWriter(f, ["idea_id", "code_hash", "approved"])
        out.writeheader()
        for k, group in (("a", "liquid"), ("b", "majors")):
            (tmp_path / "strategies" / f"idea_{k}.py").write_text(code.format(k, group))
            out.writerow({"idea_id": f"idea-{k}", "code_hash": strategy.lock(f"idea-{k}"), "approved": "yes"})
    assert set(pe.approved(tmp_path)) == {"idea-a", "idea-b"}
    monkeypatch.setattr(strategy, "config", lambda: {"market": {"universe_size": 50}})
    assert set(pe.approved(tmp_path)) == {"idea-b"}                            # b ใช้แค่ BTC กับ ETH จำนวนเหรียญไม่เกี่ยว
    with pytest.raises(strategy.RuleError, match="30 เหรียญ.*50"):
        strategy.verify("idea-a")


def test_unlock_dates_the_owner_has_not_approved_are_never_traded(desk, monkeypatch):
    """ไอเดียที่อิงวันปลดล็อก: วันที่ยังไม่อนุมัติไม่ถูกใช้ ทั้งตอนทดสอบย้อนหลังและตอนเดินเครื่อง อนุมัติระหว่างเดินเครื่องต้องมีผลเอง"""
    w = World(walk("AAA", seed=5))
    days = [T0 + k * DAY for k in (10, 15, 20)]
    book = [{"kind": "token_unlock", "symbol": "AAA", "t": t, "announced": T0, "status": "sourced", "approved": ok} for t, ok in zip(days, ("no", "yes", "no"))]
    monkeypatch.setattr(events, "read_calendar", lru_cache(lambda *a: tuple(dict(r) for r in book)))

    def eve(c):
        d = np.isin(c.t + HOUR, [t - DAY for t, _ in events.unlock_times("AAA")]).astype(np.int8) * -1
        return d, c.c * 1.2
    mod = SimpleNamespace(ID="eve", BEHAVIOR="token_unlock", UNIVERSE="any", HOLD=20, RISK=0.0025, SETTINGS={}, signals=eve)
    assert [s.t for s in strategy.all_signals(w, mod)] == [days[1] - DAY]
    feed = ReplayFeed(w, T0 + 170 * HOUR)
    eng = desk(feed, {"eve": mod})
    run(feed, eng, T0 + 17 * DAY)
    heard = lambda: [r["signal_t"] for r in eng.led.rows("1")]                 # noqa: E731
    assert heard() == [days[1] - DAY]
    book[2]["approved"] = "yes"
    run(feed, eng, T0 + 25 * DAY)
    assert heard() == [t - DAY for t in days[1:]]


# ---------- STOP.flag และกำแพงความเสี่ยง ----------

def test_stop_flag_cancels_entries_but_exits_still_work(desk):
    w = World(walk("AAA", seed=5), walk("BBB", seed=6))
    feed = ReplayFeed(w, T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat(hold=20)})
    warm(feed, eng)
    while not eng.led.rows("status='open'"):
        eng.step()
        feed.t += HOUR
    held = len(eng.led.rows("status='open'"))
    risk_wall.raise_stop_flag(desk.root, "ทดสอบ", "2024-01-01 00:00")
    run(feed, eng, feed.t + 60 * HOUR)
    assert not eng.led.rows("status='open'") and len(eng.led.rows("status='closed'")) == held
    skipped = eng.led.rows("status='skipped'")
    assert skipped and {r["reason"] for r in skipped} == {"STOP_FLAG"}
    refused = (desk.root / "reports" / "risk.log").read_text(encoding="utf-8").splitlines()
    assert len(refused) == len(skipped) and all("| toy | toy-behavior |" in x and "| STOP_FLAG |" in x for x in refused)


def test_five_percent_drawdown_raises_stop_flag(desk):
    """ตลาดร่วงหนักข้ามจุดตัดทุกไม้ พอร์ตต้องถูกเบรกเองและไม่เปิดไม้ใหม่อีก"""
    coins = []
    for k in range(4):
        c = walk(f"C{k}", seed=k, vol=0.002)
        for x in (c.o, c.h, c.l, c.c):
            x[240:] *= 0.55                                                  # กระโดดลง 45% ข้ามจุดตัด
        coins.append(c)
    feed = ReplayFeed(World(*coins), T0 + 200 * HOUR)
    mods = {f"s{k}": strat(f"s{k}", f"b{k}", every=238, hold=24, stop_pct=0.02, side=1) for k in range(4)}
    for k, m in enumerate(mods.values()):
        m.RISK = 0.0035
    eng = desk(feed, mods)
    warm(feed, eng)
    run(feed, eng, T0 + 300 * HOUR)
    lost = 1 - eng.led.get("cash") / 10_000
    assert lost > 0.05 and risk_wall.stop_flag_on(desk.root)
    assert "5%" in risk_wall.flag_path(desk.root).read_text(encoding="utf-8")


def test_loss_while_asleep_counts_toward_today(desk):
    """หลับตั้งแต่ 22:00 ราคาร่วงข้ามจุดตัดตอน 03:00 ตื่น 10:00 ขาดทุนก้อนนั้นเป็นของวันนี้ ต้องพักเปิดไม้ใหม่"""
    c = walk("AAA", seed=5, vol=0.002)
    for x in (c.o, c.h, c.l, c.c):
        x[243:] *= 0.9                                                       # ชั่วโมงที่ 243 = 03:00 ของวันที่ 11
    feed = ReplayFeed(World(c), T0 + 200 * HOUR)
    mods = {"a": strat("a", "b1", every=235, hold=24, side=1), "b": strat("b", "b2", every=250, side=1)}
    mods["a"].RISK = 0.0045
    eng = desk(feed, mods)
    warm(feed, eng)
    run(feed, eng, T0 + 238 * HOUR)
    before = eng.led.get("equity")
    assert eng.led.rows("status='open' AND strategy='a'")
    feed.t = T0 + 250 * HOUR
    eng.step()
    assert eng.led.get("cash") < before * 0.99
    assert "DAY_LOCK" in eng.led.rows("strategy='b'")[0]["reason"]


def only(sym, mod):
    """กลยุทธ์ของเล่นที่เทรดเหรียญเดียว"""
    real = mod.signals
    mod.signals = lambda c: real(c) if c.sym == sym else (np.zeros(len(c), np.int8), c.c)
    return mod


@pytest.mark.parametrize("size, again, free, reason", [(0.10, 250, 270, "DAY_LOCK"), (0.15, 280, 340, "WEEK_LOCK")], ids=["วัน", "สัปดาห์"])
def test_loss_lock_holds_until_the_period_ends_even_if_the_money_comes_back(desk, size, again, free, reason):
    """AAA ร่วงจนขาดทุนถึงเพดาน แล้ว BBB พุ่งจนพอร์ตกลับมาเท่าเดิม ต้องพักจนหมดวันหรือสัปดาห์อยู่ดี และ backtest ต้องตัดสินเหมือนกัน"""
    a, b, c = (walk(s, seed=k, vol=0.0005) for k, s in enumerate(("AAA", "BBB", "CCC")))
    for x in (a.o, a.h, a.l, a.c):
        x[243:] *= 1 - size
    for x in (b.o, b.h, b.l, b.c):
        x[246:] *= 1 + size
    w = World(a, b, c)
    mods = {"lose": only("AAA", strat("lose", "b1", every=235, hold=24, side=1)), "win": only("BBB", strat("win", "b2", every=235, hold=24, side=1)),
            "again": only("CCC", strat("again", "b3", every=again, side=1)), "free": only("CCC", strat("free", "b4", every=free, side=1))}
    for m in mods.values():
        m.RISK = 0.005
    feed = ReplayFeed(w, T0 + 200 * HOUR)
    eng = desk(feed, mods)
    warm(feed, eng)
    run(feed, eng, T0 + (free + 8) * HOUR)
    line = 10_000 * (1 - (0.01 if reason == "DAY_LOCK" else 0.025))
    marks = dict(eng.led.db.execute("SELECT (t-?)/?, equity FROM equity", (T0, HOUR)).fetchall())
    assert marks[244] < line < marks[again]                                   # ขาดทุนถึงเพดานจริง และเด้งกลับมาเหนือเพดานแล้วจริง
    assert reason in eng.led.rows("strategy='again'")[0]["reason"]
    assert eng.led.rows("strategy='free'")[0]["status"] == "closed"
    test = portfolio([s for m in mods.values() for s in strategy.all_signals(w, m, since=T0 + 230 * HOUR) if s.t <= feed.t - HOUR], w.data, slip_x=1)
    assert sorted(t.strategy for t in test.trades) == ["free", "lose", "win"] and test.refused == {reason: 1}


def test_refused_entries_land_in_risk_log_and_skipped(desk):
    """ไม่มีประวัติสเปรด = ไม่เข้า และต้องมีหลักฐานในสองไฟล์"""
    feed = ReplayFeed(World(walk("AAA", seed=5)), T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    run(feed, eng, T0 + 190 * HOUR)
    assert eng.led.rows("status='skipped'")[0]["reason"] == "NO_SPREAD"
    assert "toy | toy-behavior | AAA" in (desk.root / "reports" / "risk.log").read_text(encoding="utf-8")
    assert risk_wall.WHY["NO_SPREAD"] in read(desk.root, "skipped.csv")[0]["ไม่เข้าเพราะ"]


def test_wide_spread_is_skipped(desk):
    class Wide(ReplayFeed):
        x = 1

        def quotes(self):
            return {s: Quote(q.t, q.mid * (1 - 1e-4 * self.x), q.mid * (1 + 1e-4 * self.x)) for s, q in super().quotes().items()}

    feed = Wide(World(walk("AAA", seed=5)), T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    warm(feed, eng)
    first_signal(feed, eng)
    feed.x = 50                                                              # ต้นทุนครึ่งสเปรดกลายเป็น 0.5% ต่อขา
    eng.step()
    r = eng.led.rows("signal_t=?", feed.t)[0]
    assert r["reason"] == "WIDE_SPREAD"
    sig = next(s for s in strategy.all_signals(feed.w, strat()) if s.t == r["signal_t"])
    feed.x = 1
    run(feed, eng, feed.t + 10 * HOUR)
    net = eng.led.rows("id=?", r["id"])[0]["net"]                            # ผลสมมติต้องคิดต้นทุนของสเปรดตอนนั้น ไม่ใช่สเปรดปกติ
    assert net == pytest.approx(run_trade(feed.w.data["AAA"], replace(sig, slip=0.005), 1.0).net)
    assert net < run_trade(feed.w.data["AAA"], sig, 1.0).net - 0.008


# ---------- รีวิวทุก 20 ไม้ ----------

@pytest.mark.parametrize("always, paused", [(-1, True), (+1, False)], ids=["ทำนายผิดตลอด ต้องพัก", "ทำนายถูก เดินต่อ"])
def test_review_after_twenty_trades(desk, always, paused):
    w = World(walk("AAA", n=24 * 60, seed=9, vol=0.01))
    c = w.data["AAA"]
    future = np.sign(np.append(c.o[4:], [c.o[-1]] * 4) - np.append(c.o[1:], c.o[-1]))     # โกงเพื่อสร้างกลยุทธ์ที่ถูกหรือผิดเสมอ
    look = dict(zip(c.t.tolist(), (always * future).tolist()))
    m = strat(every=5, hold=3)
    m.signals = lambda c: (np.array([look[int(t)] if (t // HOUR) % 5 == 0 else 0 for t in c.t], np.int8),
                           c.c * (1 - 0.5 * np.array([look[int(t)] for t in c.t])))
    feed = ReplayFeed(w, T0 + 170 * HOUR)
    eng = desk(feed, {"toy": m})
    warm(feed, eng)
    run(feed, eng, T0 + 24 * 50 * HOUR)
    n = len(eng.led.rows("status='closed'"))
    assert bool(eng.led.get("paused:toy")) is paused
    if paused:
        assert n == 20 and eng.led.rows("status='skipped' AND reason='PAUSED'")
        assert "พัก" in (desk.root / "reports" / "reviews.md").read_text(encoding="utf-8")
    else:
        assert n > 40


def test_csv_shows_prediction_next_to_what_happened(desk):
    feed = ReplayFeed(World(walk("AAA", seed=5)), T0 + 170 * HOUR)
    eng = desk(feed, {"toy": strat()})
    warm(feed, eng)
    run(feed, eng, T0 + 300 * HOUR)
    rows = read(desk.root, "paper_trades.csv")
    assert {"ทำนาย", "ขยับตามทำนาย %", "ถูกทาง", "ต้นทุน %", "สุทธิ %"} <= set(rows[0])
    r = rows[0]
    assert (float(r["ขยับตามทำนาย %"]) > 0) == (r["ถูกทาง"] == "ถูก")
    assert float(r["ขยับตามทำนาย %"]) - float(r["ต้นทุน %"]) == pytest.approx(float(r["สุทธิ %"]), abs=0.002)
