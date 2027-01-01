"""ด่านทดสอบ: ล็อกข้อสอบ แบ่งช่วงเวลา เกณฑ์ผ่านและตก จับกลยุทธ์ที่แอบดูอนาคต"""
import csv
import re
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from backtest import backtest as bt
from core import behaviors, events, holdout, ideas, market, passmarks as pm, ta, trials
from core.settings import DAY, HISTORY_START, HOLDOUT_START, HOUR
from lab import lab, napkin, strategy, world
from lab.triggers import Trigger
from tests.fake import T0, World, result, walk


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
    assert holdout.sat(book) == ["idea-x"]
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


def test_night_ideas_sit_the_last_gate_on_research_data():
    """กะกลางคืนไม่ได้ใช้ข้อสอบซ่อน จึงต้องผ่านข้ออื่นของด่านสุดท้ายให้ครบก่อนถึงมือเจ้าของ"""
    ok = result(GOOD, step=9 * DAY)
    assert bt.night_gate(ok, ok)[0] == []
    few = result([30, -20, 30], step=600 * DAY)
    assert bt.research_gate(few)[0] == [] and any("รวม 3 ไม้ ต้อง 120" in f for f in bt.night_gate(few, few)[0])
    lucky = result(([300] + [-5] * 19 + [-4, 5] * 20) * 3, step=10 * DAY)
    assert bt.research_gate(lucky)[0] == [] and any("ดีที่สุด" in f for f in bt.night_gate(lucky, ok)[0])
    assert any("ช้า" in f for f in bt.night_gate(ok, result([-1] * 150, step=9 * DAY))[0])


def test_passmarks_were_not_loosened():
    assert (pm.SCORE_PASS, pm.NAPKIN_EVENTS, pm.NAPKIN_RIGHT, pm.SAME_EVENTS, pm.MAX_SETTINGS) == (9, 20, 12, 0.5, 3)
    assert (pm.PERIODS, pm.GOOD_PERIODS, pm.PROFIT_FACTOR, pm.MAX_DRAWDOWN) == (3, 2, 1.2, 0.08)
    assert (pm.TRADES_TOTAL, pm.TRADES_HIDDEN, pm.DROP_BEST, pm.EXTRA_DELAY_H, pm.TWIN_PAIRS) == (120, 30, 3, 1, 30)


# ---------- ฝาแฝดปลอม ----------

def rule(signals, hold=12, id_="x"):
    return SimpleNamespace(ID=id_, BEHAVIOR="b", UNIVERSE="any", HOLD=hold, RISK=0.0025, SETTINGS={}, signals=signals)


def clock(c):
    """ซื้อทุกวันตอน 21:00 ไม่ดูราคาเลย"""
    return np.where((c.t // HOUR + 1) % 24 == 21, 1, 0).astype(np.int8), c.c * 0.9


def chase(way):
    """ราคาวิ่งเกิน 6% ใน 24 ชม. ครั้งแรก: ตามทิศ (+1) หรือสวนทาง (-1)"""
    def signals(c):
        move = np.nan_to_num(c.c / ta.shift(c.c, 24) - 1)
        on = np.abs(move) >= 0.06
        on[1:] &= ~on[:-1]
        d = np.where(on, np.sign(move) * way, 0).astype(np.int8)
        return d, c.c * (1 - d * 0.5)
    return signals


def old_high(c):
    """ทะลุจุดสูงสุด 10 วัน"""
    d = np.nan_to_num(c.c > ta.shift(ta.highest(c.h, 240), 1)).astype(np.int8)
    return d, c.c * 0.9


def first_day_low(c):
    """ต่ำกว่าจุดต่ำสุดของวันแรกเป็นครั้งแรก: ต้องเห็นราคาตั้งแต่วันเปิดตลาด"""
    d, below = np.zeros(len(c), np.int8), np.flatnonzero(c.c[24:] < c.l[:24].min())
    if len(below):
        d[24 + below[0]] = -1
    return d, c.c * 1.1


@pytest.fixture(scope="module")
def noise():
    """ตลาดที่เดินสุ่มล้วน ไม่มีไอเดียไหนได้เปรียบ"""
    return World(walk("BTCUSDT", n=24 * 365, seed=99, vol=0.004), *(walk(f"C{k}", n=24 * 365, seed=k, vol=0.008) for k in range(8)))


def test_memory_is_how_far_back_a_rule_looks(noise):
    days = {name: strategy.memory(noise, rule(fn), strategy.all_signals(noise, rule(fn)))
            for name, fn in (("clock", clock), ("chase", chase(1)), ("old_high", old_high))}
    assert days["clock"] == 0 and 24 <= days["chase"] <= 72 and 240 <= days["old_high"] <= 336


def test_early_twin_never_rides_the_move_that_made_the_signal(noise):
    """ตลาดเดินสุ่ม ฝาแฝดทุกตัวต้องเสียแค่ต้นทุน ถ้าฝาแฝดก่อนกำไรหรือขาดทุนเกินนั้น แปลว่ามันนั่งอยู่บนราคาที่สร้างสัญญาณ"""
    for way in (1, -1):
        mod = rule(chase(way))
        sig = strategy.all_signals(noise, mod)
        fair = lab.compare(noise, sig, strategy.memory(noise, mod, sig))
        early, late, _ = fair["pairs"].values()
        assert early["n"] >= 200 and abs(early["rival"] - late["rival"]) < 0.006, (way, fair["pairs"])
        literal = lab.compare(noise, sig, 0)["pairs"]["ฝาแฝดก่อน 24 ชม."]["rival"]       # เลื่อนแค่ 24 ชม. ตามตัวอักษร: ลำเอียงไปทางเดียวเสมอ
        assert way * literal > 0.02


def test_clock_ideas_keep_the_24_hour_twins(noise):
    sig = strategy.all_signals(noise, rule(clock))
    assert list(lab.compare(noise, sig, 0)["pairs"]) == ["ฝาแฝดก่อน 24 ชม.", "ฝาแฝดหลัง 24 ชม.", "BTC ช่วงเดียวกัน"]


def test_ideas_that_need_the_whole_history_have_no_early_twin(noise):
    mod = rule(first_day_low)
    sig = strategy.all_signals(noise, mod)
    r = lab.compare(noise, sig, strategy.memory(noise, mod, sig))
    assert next(iter(r["pairs"].values()))["n"] == 0 and any("ขาดข้อมูล" in f and "ก่อน" in f for f in lab.verdict(r))


def test_winning_against_too_few_twins_is_not_winning():
    """ไม่มีฝาแฝดให้เทียบ ไม่ได้แปลว่าชนะ"""
    def r(n):
        return {"average": 0.01, "pairs": {"ฝาแฝดก่อน 24 ชม.": {"n": n, "real": 0.01, "rival": 0.0}, "ฝาแฝดหลัง 24 ชม.": {"n": 90, "real": 0.01, "rival": 0.0}}}
    assert pm.TWIN_PAIRS == 30 and lab.verdict(r(30)) == []
    for n in (0, 29):
        assert [f for f in lab.verdict(r(n)) if "ขาดข้อมูล" in f and f"{n} คู่" in f]


def test_btc_only_ideas_are_not_compared_with_themselves(noise):
    sig = [s for s in strategy.all_signals(noise, rule(clock)) if s.sym == "BTCUSDT"]
    assert "BTC ช่วงเดียวกัน" not in lab.compare(noise, sig, 0)["pairs"]


# ---------- เหรียญที่ใช้ทดสอบ ----------

def test_lab_uses_the_number_of_coins_in_config(monkeypatch):
    """config.toml บอกกี่เหรียญ ห้องวิจัยต้องทดสอบกับเท่านั้น ไม่งั้นบอทเทรดเหรียญที่ไม่เคยถูกทดสอบ"""
    c = walk("C", n=48, t0=HOLDOUT_START - 2 * DAY)
    top = SimpleNamespace(by_month={market.month_start(int(c.t[0])): ["A", "B", "C"]})
    for size, inside in ((3, True), (2, False)):
        monkeypatch.setattr(world, "config", lambda: {"market": {"universe_size": size}})
        assert world.World.allowed(SimpleNamespace(top=top), "liquid", c).any() == inside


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
    assert ideas.copy_of(card("other", "forced-selling|short|drop-5atr+volume-3x"), dead)                     # กลับทิศ: รู้ผลของเหตุการณ์ชุดนี้แล้ว
    assert ideas.copy_of(card("other", "panic|long|drop-6atr+volume-4x+calm-candle"), dead)                   # เปลี่ยนคำเรียกพฤติกรรม
    assert not ideas.copy_of(card("other", "panic|long|volume-3x+new-low"), dead)                             # แค่ปริมาณสูงเหมือนกัน ไม่ใช่ไอเดียเดิม
    assert not ideas.copy_of(card("other", "token-unlock|short|calendar-24h"), dead)


def test_no_buried_idea_is_a_false_alarm():
    """ไอเดียที่เคยรับเข้ามาอย่างถูกต้อง ต้องไม่ถูกหาว่าลอกกันเองหลังกติกาเข้มขึ้น"""
    dead = ideas.read(ideas.GRAVEYARD)
    assert len(dead) >= 18 and [(a.id, b.id) for a in dead for b in dead if a.id != b.id and ideas.copy_of(ideas.Card("", "", a.fields), [b])] == []


@pytest.mark.parametrize("change, same", [
    (lambda c: big_drop(c, 0.05), True), (lambda c: big_drop(c, 0.025), True), (lambda c: -big_drop(c, 0.04), True), (lambda c: np.roll(big_drop(c, 0.04), 1), True),
    (lambda c: np.roll(big_drop(c, 0.04), 7), False), (lambda c: clock(c)[0], False),
], ids=["เข้มกว่าเดิม", "ผ่อนกว่าเดิม", "กลับทิศ", "ช้าไปหนึ่งแท่ง", "คนละเวลา", "คนละเรื่อง"])
def test_same_events_under_a_new_name_are_caught(noise, monkeypatch, change, same):
    """เปลี่ยนทุกคำในการ์ดก็หนีไม่พ้น เพราะเทียบว่าเหตุการณ์เกิดที่เหรียญเดียวกัน ชั่วโมงเดียวกันหรือเปล่า"""
    monkeypatch.setattr(napkin, "TRIGGERS", {"old": Trigger(lambda c: big_drop(c, 0.04), "any", 4), "new": Trigger(change, "any", 4)})
    assert bool(napkin.same_events(noise, "new", ["old"])) is same


def test_ideas_learned_from_a_dead_one_skip_every_event_it_used(noise, monkeypatch):
    """ไอเดียที่ต่อยอดจากตัวที่ตายแล้ว ห้ามสอบกับเหตุการณ์ที่ตัวเดิมเคยเห็นผล ไม่ใช่แค่ 20 ครั้งที่พิมพ์ออกมา"""
    w = ranked(noise)
    monkeypatch.setattr(napkin, "seen_times", lambda _id: np.empty(0, np.int64))
    monkeypatch.setattr(napkin, "TRIGGERS", {"old": Trigger(lambda c: big_drop(c, 0.04), "any", 4)})
    later = lambda c: np.roll(big_drop(c, 0.04), 7)                       # noqa: E731  เกิด 7 ชม. หลังเหตุการณ์ของตัวเดิมทุกครั้ง
    assert len(napkin.run(w, "new", Trigger(later, "any", 4))["rows"]) == 20
    assert napkin.run(w, "new", Trigger(later, "any", 4, learned_from="old"))["rows"] == []


def big_drop(c, size):
    return np.where(c.c / c.o - 1 <= -size / 2, 1, 0).astype(np.int8)


def ranked(w):
    return SimpleNamespace(data=w.data, allowed=w.allowed, usd=w.usd, rank=lambda t, s: 0)


def test_same_behavior_shares_one_cap_however_it_is_spelled():
    """สามคำนี้คือเรื่องเดียวกัน: คนใช้เงินกู้ถูกบังคับปิดไม้ ต้องใช้เพดาน 0.5% ร่วมกัน"""
    c = walk("AAA", n=300)
    got = {strategy.signal_at(SimpleNamespace(**{**vars(rule(clock)), "BEHAVIOR": b}), c, 250, 1, 90.0, 1e8).behavior
           for b in ("liquidation", "Liquidation ", "funding", "crowded_longs", "crowded-longs")}
    assert len(got) == 1
    other = strategy.signal_at(SimpleNamespace(**{**vars(rule(clock)), "BEHAVIOR": "listing"}), c, 250, 1, 90.0, 1e8).behavior
    assert other not in got


def test_dead_coins_are_counted_by_their_last_real_trade(monkeypatch):
    """คลังราคาเติมแท่งเปล่าต่อให้เหรียญที่ถูกถอด ถ้านับจากไฟล์จะนึกว่ายังอยู่"""
    w = World(walk("ALIVE"), walk("DEAD"))
    w.data["DEAD"].qv[-24 * 30:] = 0
    monkeypatch.setattr(bt, "universe_info", lambda: {s: {"perp_last_ms": 2_000_000_000_000} for s in w.data})
    assert bt.delisted(w) == {"DEAD"}


def test_every_behavior_in_use_has_a_family():
    """คำที่ตัวสแกน สุสาน และกลยุทธ์ใช้อยู่ ต้องอยู่ในตาราง ไม่งั้นเพดานความเสี่ยงจะแยกก้อน"""
    from data import scan
    used = {c["behavior"] for c in ideas.read(ideas.GRAVEYARD)} | {strategy.load(k).BEHAVIOR for k in strategy.locks()}
    used |= set(re.findall(r'Seen\("(\w+)"', Path(scan.__file__).read_text(encoding="utf-8")))
    assert len(used) >= 18 and [b for b in used if not behaviors.known(b)] == []


def test_ideas_on_unapproved_dates_wait_for_the_owner(monkeypatch, tmp_path):
    """วันปลดล็อกยังไม่อนุมัติ: ไม่เปิดดูผลราคา และไม่ฝังไอเดีย แค่รอ"""
    for k in ("INBOX", "GRAVEYARD", "SURVIVORS"):
        monkeypatch.setattr(ideas, k, tmp_path / f"{k}.md")
    ideas.write(ideas.INBOX, [ideas.Card("unlock-two", "x", {"behavior": "token_unlock", "signature": "token_unlock|long|a", "ต่อยอดจาก": "ไม่มี", "status": "scored 9/12"})])
    c = walk("AAA", n=900)
    day = T0 + 20 * DAY
    row = {"kind": "token_unlock", "symbol": "AAA", "t": day, "announced": T0, "status": "sourced", "approved": "no"}
    monkeypatch.setattr(events, "read_calendar", lambda *a: (row,))
    monkeypatch.setattr(napkin, "TRIGGERS", {"unlock-two": Trigger(lambda c: (c.t + HOUR == day - DAY).astype(np.int8), "any", 4)})
    monkeypatch.setattr(napkin, "World", lambda: ranked(World(c)))
    monkeypatch.setattr(trials, "log", lambda *a, **k: pytest.fail("ห้ามเปิดดูผล"))
    with pytest.raises(SystemExit, match="approve-dates AAA"):
        napkin.main(["unlock-two"])
    assert ideas.find("unlock-two", ideas.INBOX)


def test_idea_that_repeats_an_exam_sitter_never_opens_the_hidden_exam(monkeypatch, tmp_path):
    """ไอเดียที่สอบไปแล้วกลับมาในชื่อใหม่ ต้องถูกจับก่อนเปิดข้อมูลซ่อน ไม่ใช่หลังเปิด"""
    book = tmp_path / "ledger.csv"
    holdout.open_exam("old", "trend", "h", 200, 1.3, ledger=book)
    monkeypatch.setattr(holdout, "LEDGER", book)
    monkeypatch.setattr(trials, "last", lambda *a, **k: {"verdict": "ผ่าน", "code_hash": "h2", "detail": '{"pf": 1.4}', "n": "200"})
    monkeypatch.setattr(strategy, "verify", lambda k: SimpleNamespace(BEHAVIOR="weekend"))
    monkeypatch.setattr(strategy, "fingerprint", lambda k: "h2")
    monkeypatch.setattr(bt, "World", lambda *a: ranked(World(walk("AAA", n=3000, vol=0.02))))
    monkeypatch.setattr(napkin, "TRIGGERS", {"old": Trigger(lambda c: big_drop(c, 0.04), "any", 4), "new": Trigger(lambda c: big_drop(c, 0.05), "any", 4)})
    before = book.read_text(encoding="utf-8")
    with pytest.raises(SystemExit, match="ซ้ำกับ old"):
        bt.run_final("new")
    assert book.read_text(encoding="utf-8") == before


def test_unknown_behavior_word_cannot_be_locked(tmp_path, monkeypatch):
    monkeypatch.setattr(strategy, "DIR", tmp_path)
    monkeypatch.setattr(strategy, "LOCKS", tmp_path / "LOCKS.json")
    body = 'ID="a-b"\nBEHAVIOR="{}"\nUNIVERSE="any"\nHOLD=4\nRISK=0.0025\nSETTINGS={{}}\ndef signals(c): ...\n'
    (tmp_path / "a_b.py").write_text(body.format("liquidations"), encoding="utf-8")
    with pytest.raises(strategy.RuleError, match="ไม่รู้จักพฤติกรรม"):
        strategy.lock("a-b")
    (tmp_path / "a_b.py").write_text(body.format("liquidation"), encoding="utf-8")
    assert strategy.lock("a-b")


def test_trials_book_only_grows(tmp_path):
    p = tmp_path / "trials.csv"
    for k in range(3):
        trials.log(f"i{k % 2}", "b", "napkin", "research", "ตก", 20, {"right": k}, path=p)
    assert len(trials.rows(p)) == 3 and trials.ideas_tried(p) == 2
    assert trials.last("i0", "napkin", p)["detail"] == '{"right": 2}'
