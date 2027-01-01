"""ด่านทดสอบ: ล็อกข้อสอบ แบ่งช่วงเวลา เกณฑ์ผ่านและตก จับกลยุทธ์ที่แอบดูอนาคต"""
import csv
from types import SimpleNamespace

import numpy as np
import pytest

from backtest import backtest as bt
from core import holdout, ideas, market, passmarks as pm, trials
from core.settings import DAY, HISTORY_START, HOLDOUT_START, HOUR
from core.simulate import Result, Trade
from lab import strategy


def result(pnls, start=HISTORY_START, step=DAY):
    tr = [Trade("s", "b", "BTCUSDT", 1, start + k * step, start + k * step, 100, 95, start + k * step + HOUR,
                100, "ครบเวลา", net=p / 1_000, notional=1_000, risk=0.0025, pnl=p) for k, p in enumerate(pnls)]
    eq = 10_000 + np.cumsum(pnls)
    return Result(tr, np.array([t.exit_t for t in tr], np.int64), eq, 10_000.0)


# ---------- ห้องข้อสอบ ----------

def test_hidden_data_is_locked():
    with pytest.raises(holdout.HoldoutLocked):
        market.load("BTCUSDT", zones=("research", "hidden"))
    with pytest.raises(holdout.HoldoutLocked):                       # ปลอมใบอนุญาตเองไม่ได้
        market.load("BTCUSDT", holdout.ExamPermit("x", "y", "z"), ("hidden",))


def test_exam_opens_once(tmp_path):
    book = tmp_path / "ledger.csv"
    permit = holdout.open_exam("idea-x", "b", "hash", 200, 1.3, ledger=book)
    holdout.check(permit)
    with pytest.raises(holdout.HoldoutLocked):                       # ลอกข้อความบนใบจริงมาก็ใช้ไม่ได้
        holdout.check(holdout.ExamPermit(permit.idea_id, permit.code_hash, permit.opened_utc))
    assert holdout.used("idea-x", book) and not holdout.used("idea-y", book)
    with pytest.raises(holdout.HoldoutLocked):
        holdout.open_exam("idea-x", "b", "hash", 200, 1.3, ledger=book)
    assert len(list(csv.DictReader(book.open(encoding="utf-8")))) == 1


def test_split_day_never_moves():
    assert HOLDOUT_START == 1_743_465_600_000                          # 2025-04-01 00:00 UTC
    share = (HOLDOUT_START - HISTORY_START) / (1_798_761_600_000 - HISTORY_START)
    assert share == pytest.approx(0.75, abs=0.001)


# ---------- เกณฑ์ ----------

GOOD = [30, -20] * 100


def test_research_gate_passes_steady_profit():
    fails, s = bt.research_gate(result(GOOD, step=9 * DAY))
    assert fails == [] and s["good_periods"] == 3 and s["pf"] == pytest.approx(1.5)


def test_research_gate_needs_two_good_periods():
    """กำไรทั้งหมดมาจากช่วงเดียว = ไม่ผ่าน แม้รวมแล้วบวก"""
    fails, _ = bt.research_gate(result([60, -20] * 33 + [-21, 20] * 66, step=9 * DAY))
    assert any("ช่วง" in f for f in fails)


@pytest.mark.parametrize("pnls, word", [
    ([20, -20.0] * 100, "profit factor"),
    ([-30, 20] * 100, "ขาดทุน"),
    ([30, -20] * 60 + [-90] * 10 + [30, -20] * 130, "จุดสูงสุด"),
], ids=["กำไรน้อยไป", "ขาดทุนรวม", "ร่วงเกิน 8%"])
def test_quality_gate_failures(pnls, word):
    fails, _ = bt.research_gate(result(pnls, step=4 * DAY))
    assert any(word in f for f in fails), fails


def test_final_gate_checks_luck_delay_and_count():
    ok = result(GOOD, HOLDOUT_START)
    assert bt.final_gate(ok, ok, 100)[0] == []
    lucky = result([-20] * 60 + [500, 500, 500] + [1] * 40, HOLDOUT_START)
    assert any("ดีที่สุด" in f for f in bt.final_gate(lucky, ok, 200)[0])
    assert any("ช้า" in f for f in bt.final_gate(ok, result([-1] * 10, HOLDOUT_START), 200)[0])
    few = result([30, -20] * 10, HOLDOUT_START)
    assert sum("ไม้ ต้อง" in f for f in bt.final_gate(few, few, 20)[0]) == 2


def test_passmarks_were_not_loosened():
    assert (pm.SCORE_PASS, pm.NAPKIN_EVENTS, pm.NAPKIN_RIGHT, pm.MAX_SETTINGS) == (9, 20, 12, 3)
    assert (pm.PERIODS, pm.GOOD_PERIODS, pm.PROFIT_FACTOR, pm.MAX_DRAWDOWN) == (3, 2, 1.2, 0.08)
    assert (pm.TRADES_TOTAL, pm.TRADES_HIDDEN, pm.DROP_BEST, pm.EXTRA_DELAY_H) == (120, 30, 3, 1)


# ---------- แอบดูอนาคต / ไอเดียเปลี่ยนชื่อ / สมุดทดลอง ----------

def test_leak_detector_catches_a_cheater():
    n = 600
    rng = np.random.default_rng(3)
    o = 100 + np.cumsum(rng.normal(0, 1, n))
    c = market.make("A", np.arange(n) * HOUR, o, o + 1, o - 1, np.append(o[1:], o[-1]), np.ones(n))
    w = SimpleNamespace(data={"A": c}, allowed=lambda k, c: c.ok, usd=lambda s: np.full(n, 1e9))

    def honest(c):
        d = np.zeros(len(c), np.int8)
        d[1:] = np.where(c.c[1:] > c.c[:-1] + 1, 1, 0)
        return d, c.c - 5

    def cheater(c):
        d = np.zeros(len(c), np.int8)
        d[:-1] = np.where(c.c[1:] > c.c[:-1] + 1, 1, 0)               # ใช้ราคาของแท่งถัดไป
        return d, c.c - 5

    for fn, caught in ((honest, False), (cheater, True)):
        mod = SimpleNamespace(ID="x", BEHAVIOR="b", UNIVERSE="any", HOLD=4, RISK=0.0025, signals=fn)
        assert bool(strategy.leaks(w, mod, strategy.all_signals(w, mod))) is caught


def card(id_, sig):
    return ideas.Card(id_, id_, {"signature": sig})


def test_renamed_and_retuned_ideas_are_rejected():
    dead = [card("old", "forced-selling|long|drop-5atr+volume-3x+calm-candle")]
    assert ideas.copy_of(card("brand-new-name", "forced-selling|long|drop-7atr+volume-2x+calm-candle"), dead)
    assert ideas.copy_of(card("other", "forced-selling|long|drop-4atr+calm-candle+hour-filter"), dead)
    assert not ideas.copy_of(card("other", "forced-selling|short|drop-5atr+volume-3x"), dead)
    assert not ideas.copy_of(card("other", "token-unlock|short|calendar-24h"), dead)


def test_trials_book_only_grows(tmp_path):
    p = tmp_path / "trials.csv"
    for k in range(3):
        trials.log(f"i{k % 2}", "b", "napkin", "research", "ตก", 20, {"right": k}, path=p)
    assert len(trials.rows(p)) == 3 and trials.ideas_tried(p) == 2
    assert trials.last("i0", "napkin", p)["detail"] == '{"right": 2}'
