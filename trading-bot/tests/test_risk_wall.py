"""กำแพงความเสี่ยง: หนึ่งเทสต์ต่อหนึ่งกรณีที่ต้องถูกบล็อก (หน้า 06 ของคู่มือ)

อ่านผลแบบคน:  python -m pytest tests/test_risk_wall.py -v
"""
from dataclasses import replace

import pytest

from risk import risk_wall as rw

ACCT = rw.Account(equity=10_000, peak=10_000, day_start=10_000, week_start=10_000)
ORDER = rw.Order("idea-a", "forced-selling", "BTCUSDT", +1, entry=100.0, stop=96.0, cost_per_side=0.0008,
                 risk=0.005, spread=0.0001, spread_median=0.0001)


def held(*rows):
    return tuple(rw.OpenRisk(b, r, n) for b, r, n in rows)


def test_normal_trade_passes_and_loses_at_most_half_percent():
    d = rw.check(ORDER, ACCT)
    assert d.allowed and not d.reasons
    fees = d.qty * (100 + 96) * 0.0008
    assert d.qty * (100 - 96) + fees == pytest.approx(50.0)          # 0.5% ของ 10,000 รวมต้นทุนแล้ว
    assert d.risk == pytest.approx(0.005)


BLOCKED = {
    "มี STOP.flag": (ORDER, replace(ACCT, stop_flag=True), "STOP_FLAG"),
    "ต่ำกว่าจุดสูงสุด 5%": (ORDER, replace(ACCT, equity=9_500, day_start=9_500, week_start=9_500), "DRAWDOWN"),
    "ขาดทุน 1% ในวันเดียว": (ORDER, replace(ACCT, equity=9_900, week_start=9_900), "DAY_LOCK"),
    "ขาดทุน 2.5% ในสัปดาห์": (ORDER, replace(ACCT, equity=9_750, day_start=9_750), "WEEK_LOCK"),
    "เปิดครบ 4 ไม้แล้ว": (replace(ORDER, risk=0.001), replace(ACCT, open=held(*[(f"b{i}", 0.001, 100) for i in range(4)])), "MAX_OPEN"),
    "ขอเสี่ยงเกิน 0.5% ต่อไม้": (replace(ORDER, risk=0.006), ACCT, "TRADE_RISK"),
    "สองกลยุทธ์ พฤติกรรมเดียวกัน": (replace(ORDER, idea_id="idea-b"), replace(ACCT, open=held(("forced-selling", 0.005, 1_000))), "BEHAVIOR_CAP"),
    "ความเสี่ยงรวมเกิน 1.5%": (ORDER, replace(ACCT, open=held(("x", 0.005, 100), ("y", 0.005, 100), ("z", 0.004, 100))), "TOTAL_CAP"),
    "สเปรดกว้างเกิน 3 เท่า": (replace(ORDER, spread=0.00031), ACCT, "WIDE_SPREAD"),
    "ไม่รู้สเปรด": (replace(ORDER, spread=None), ACCT, "NO_SPREAD"),
    "ไม่รู้สเปรดปกติ": (replace(ORDER, spread_median=float("nan")), ACCT, "NO_SPREAD"),
    "ไม่มีจุดตัดขาดทุน": (replace(ORDER, stop=0.0), ACCT, "BAD_STOP"),
    "จุดตัดขาดทุนอยู่ผิดฝั่ง (ซื้อ)": (replace(ORDER, stop=101.0), ACCT, "BAD_STOP"),
    "จุดตัดขาดทุนอยู่ผิดฝั่ง (ขาย)": (replace(ORDER, direction=-1, stop=99.0), ACCT, "BAD_STOP"),
    "ไม่รู้ต้นทุน": (replace(ORDER, cost_per_side=float("nan")), ACCT, "BAD_STOP"),
    "ราคาเข้าเพี้ยน": (replace(ORDER, entry=float("nan")), ACCT, "BAD_STOP"),
    "ไม่มีเงินเหลือให้เปิดโดยไม่กู้": (ORDER, replace(ACCT, open=held(("x", 0.005, 9_990))), "NO_ROOM"),
    "ไม่รู้มูลค่าพอร์ต": (ORDER, replace(ACCT, equity=float("nan")), "NO_ROOM"),
}


@pytest.mark.parametrize("order, acct, reason", BLOCKED.values(), ids=BLOCKED.keys())
def test_blocked(order, acct, reason):
    d = rw.check(order, acct)
    assert not d.allowed and d.qty == 0
    assert reason in d.reasons
    assert rw.WHY[reason] in d.text


def test_just_under_each_limit_still_passes():
    assert rw.check(ORDER, replace(ACCT, equity=9_901, week_start=9_901)).allowed
    assert rw.check(ORDER, replace(ACCT, equity=9_751, day_start=9_751)).allowed
    assert rw.check(ORDER, replace(ACCT, equity=9_501, day_start=9_501, week_start=9_501)).allowed
    assert rw.check(replace(ORDER, spread=0.0003), ACCT).allowed
    assert rw.check(ORDER, replace(ACCT, open=held(("x", 0.005, 100), ("y", 0.005, 100)))).allowed


def test_two_strategies_same_behavior_share_one_cap():
    """ไม้ละ 0.25%: ไอเดียแรกกับไอเดียที่สองเข้าได้ ไอเดียที่สามในพฤติกรรมเดียวกันไม่ได้ แต่พฤติกรรมอื่นยังเข้าได้"""
    small = replace(ORDER, risk=0.0025)
    one = held(("forced-selling", 0.0025, 1_000))
    assert rw.check(replace(small, idea_id="idea-b"), replace(ACCT, open=one)).allowed
    assert rw.check(replace(small, idea_id="idea-c"), replace(ACCT, open=one * 2)).reasons == ("BEHAVIOR_CAP",)
    assert rw.check(replace(small, idea_id="idea-d", behavior="other"), replace(ACCT, open=one * 2)).allowed


def test_no_leverage_shrinks_the_trade():
    """จุดตัดชิดมากทำให้ไม้ใหญ่กว่าเงินที่มี ต้องลดขนาด ไม่ใช่กู้"""
    d = rw.check(replace(ORDER, stop=99.9), replace(ACCT, open=held(("x", 0.002, 4_000))))
    assert d.allowed and d.notional * 1.0008 == pytest.approx(6_000) and d.risk < 0.005


def test_every_reason_has_words_and_all_reasons_are_reported():
    acct = replace(ACCT, equity=9_000, stop_flag=True, open=held(*[("forced-selling", 0.005, 2_000)] * 4))
    d = rw.check(replace(ORDER, spread=None), acct)
    assert set(d.reasons) >= {"STOP_FLAG", "DRAWDOWN", "DAY_LOCK", "WEEK_LOCK", "MAX_OPEN", "BEHAVIOR_CAP", "TOTAL_CAP", "NO_SPREAD"}
    assert {r for _, _, r in BLOCKED.values()} == set(rw.WHY)          # ทุกเหตุผลมีเทสต์


def test_stop_flag_keeps_first_reason_and_has_no_delete(tmp_path):
    assert not rw.stop_flag_on(tmp_path)
    rw.raise_stop_flag(tmp_path, "เหตุผลแรก", "2027-01-01 00:00")
    rw.raise_stop_flag(tmp_path, "เหตุผลที่สอง", "2027-01-02 00:00")
    assert rw.stop_flag_on(tmp_path)
    assert "เหตุผลแรก" in rw.flag_path(tmp_path).read_text(encoding="utf-8")
    source = open(rw.__file__, encoding="utf-8").read()
    assert "unlink" not in source and "os.remove" not in source


def test_refusals_are_logged_with_the_idea(tmp_path):
    log = tmp_path / "reports" / "risk.log"
    o = replace(ORDER, spread=None)
    for _ in range(2):
        rw.log_refusal(log, "2027-01-01 00:00", o, rw.check(o, ACCT))
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and "idea-a" in lines[0] and "NO_SPREAD" in lines[0]
