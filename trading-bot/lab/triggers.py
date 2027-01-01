"""ตัวหาเหตุการณ์ของแต่ละไอเดีย ใช้กับ napkin test (ยังไม่ใช่กลยุทธ์: ไม่มีจุดตัดขาดทุน ไม่มีขนาดไม้)

แต่ละฟังก์ชันรับแท่งเทียนที่ปิดแล้ว คืนทิศที่ทำนาย ณ แต่ละแท่ง: +1 ขึ้น, -1 ลง, 0 ไม่มีเหตุการณ์
เขียนและ commit ก่อนเห็นผลทดสอบใดๆ ตัวเลขทุกตัวเลือกจากเหตุผลในการ์ด ไม่ได้จูนกับข้อมูล

ระยะเคลื่อนไหววัดเป็น "เท่าของการแกว่งปกติต่อชั่วโมง" (ATR 7 วัน) ใช้เกณฑ์เดียวกับทุกเหรียญได้
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd

from core import events, ta
from core.market import Candles, universe_info

HOUR = 3_600_000
LISTING_ERA = 1_580_515_200_000        # 2020-02-01: ก่อนหน้านี้ข้อมูลเริ่มพร้อมกันทุกเหรียญ ไม่ใช่วันเปิดจริง


@dataclass(frozen=True)
class Trigger:
    find: Callable[[Candles], np.ndarray]
    universe: str          # liquid = 30 อันดับแรก, wide = 100 อันดับแรก, majors = BTC+ETH, any = ทุกเหรียญที่เทรดได้
    hold: int              # ชั่วโมง
    learned_from: str = ""  # ต้องตรงกับช่อง "ต่อยอดจาก" ในการ์ด เหตุการณ์ที่ไอเดียต้นทางใช้ไปแล้วห้ามใช้ทดสอบซ้ำ


def _dir(up: np.ndarray, down: np.ndarray) -> np.ndarray:
    return np.where(up, 1, np.where(down, -1, 0)).astype(np.int8)


def _funding_8h(c: Candles) -> np.ndarray:
    """อัตรา funding ที่เพิ่งจ่าย ณ เวลาที่แท่งปิด เทียบเท่าต่อ 8 ชั่วโมง (NaN = ไม่ใช่เวลาจ่าย)"""
    out = np.full(len(c), np.nan)
    if len(c.ft) < 2:
        return out
    gap = np.diff(c.ft, prepend=c.ft[0] - 8 * HOUR) / HOUR
    rate = c.fr * 8 / np.clip(gap, 1, 8)
    pos = (c.ft - c.t[0]) // HOUR - 1                     # แท่งที่ปิดตรงเวลาจ่าย
    m = (pos >= 0) & (pos < len(c))
    out[pos[m]] = rate[m]
    return out


def liq_flush(c: Candles) -> np.ndarray:
    """แรงขายบังคับ: 4 ชม. ร่วง >= 5 เท่าของปกติ ปริมาณ >= 3 เท่าของเฉลี่ย 7 วัน แล้วเกิดแท่งสงบแท่งแรก"""
    a, v = ta.shift(ta.atr(c.h, c.l, c.c), 5), ta.shift(ta.mean(c.qv, 168), 5)
    low4 = ta.shift(ta.lowest(c.l, 4), 1)
    fall = ta.shift(c.o, 4) - low4
    vol4 = ta.shift(ta.total(c.qv, 4), 1)
    calm = (c.c > c.o) & (c.l > low4)
    hit = (fall >= 5 * a) & (vol4 >= 3 * 4 * v) & calm
    return _dir(ta.first_in(hit, 4), np.zeros(len(c), bool))


def short_squeeze(c: Candles) -> np.ndarray:
    """คนขายติดกับดัก: funding ติดลบหนัก (<= -0.03% ต่อ 8 ชม.) แต่ราคากลับขึ้น >= 2 เท่าของปกติใน 8 ชม."""
    f = _funding_8h(c)
    with np.errstate(invalid="ignore", divide="ignore"):
        move = (c.c - ta.shift(c.c, 8)) / ta.shift(ta.atr(c.h, c.l, c.c), 8)
        return _dir((f <= -0.0003) & (move >= 2), np.zeros(len(c), bool))


def weekend_fade(c: Candles) -> np.ndarray:
    """ราคาวิ่งแรงตอนตลาดบางช่วงสุดสัปดาห์: สวนทางตอนเริ่มวันจันทร์ UTC"""
    hour, wd = events.utc_parts(c.t + HOUR)
    monday = (hour == 0) & (wd == 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        move = (c.c - ta.shift(c.c, 51)) / ta.shift(ta.atr(c.h, c.l, c.c), 51)   # ตั้งแต่ศุกร์ 21:00 UTC
        return _dir(monday & (move <= -5), monday & (move >= 5))


def round_sweep(c: Candles) -> np.ndarray:
    """ราคาแทงทะลุเลขกลมแล้วปิดกลับเข้ามา: ตามทางที่ปิดกลับ"""
    a = ta.atr(c.h, c.l, c.c)
    step = 5 * 10.0 ** (np.floor(np.log10(c.o)) - 1)
    above, below = np.ceil(c.o / step) * step, np.floor(c.o / step) * step
    hi24, lo24 = ta.shift(ta.highest(c.h, 24), 1), ta.shift(ta.lowest(c.l, 24), 1)
    with np.errstate(invalid="ignore"):
        up_sweep = (c.h >= above + 0.25 * a) & (c.c < above) & (hi24 < above)
        dn_sweep = (c.l <= below - 0.25 * a) & (c.c > below) & (lo24 > below)
    return _dir(dn_sweep & ~up_sweep, up_sweep & ~dn_sweep)


def ny_drive(c: Candles) -> np.ndarray:
    """2 ชั่วโมงแรกของตลาดนิวยอร์ก (09:00-11:00 ET) วิ่งแรง: ตามทิศนั้นจนตลาดหุ้นปิด 16:00 ET"""
    hour, trading = events.new_york(c.t + HOUR)
    at = trading & (hour == 11)
    with np.errstate(invalid="ignore", divide="ignore"):
        drive = (c.c - ta.shift(c.o, 1)) / ta.shift(ta.atr(c.h, c.l, c.c), 2)
        return _dir(at & (drive >= 1.5), at & (drive <= -1.5))


def unlock_eve(c: Candles) -> np.ndarray:
    """24 ชั่วโมงก่อนวันปลดล็อกเหรียญ: ขายนำ"""
    out = np.zeros(len(c), np.int8)
    for t, announced in events.unlock_times(c.sym):
        i = c.index(t - 25 * HOUR)                          # แท่งที่ปิดก่อนปลดล็อก 24 ชม. พอดี
        if i >= 168 and announced < c.t[i]:
            out[i] = -1
    return out


def listing_break(c: Candles) -> np.ndarray:
    """เหรียญใหม่ (เปิด perp ไม่เกิน 30 วัน) ปิดต่ำกว่าจุดต่ำสุดของวันแรกเป็นครั้งแรก: คนซื้อวันเปิดขาดทุนทุกคน"""
    out = np.zeros(len(c), np.int8)
    first = universe_info()[c.sym]["perp_first_ms"]
    if len(c) < 25 or c.t[0] != first or first < LISTING_ERA:
        return out
    below = np.flatnonzero(c.c[24:720] < c.l[:24].min())
    if len(below):
        out[24 + below[0]] = -1
    return out


def breakout_run(c: Candles) -> np.ndarray:
    """ปิดเหนือจุดสูงสุด (หรือต่ำกว่าจุดต่ำสุด) 20 วัน ครั้งแรกใน 3 วัน ปริมาณ >= 3 เท่า: ตามทิศ"""
    v = ta.shift(ta.mean(c.qv, 168), 1)
    hi, lo = ta.shift(ta.highest(c.h, 480), 1), ta.shift(ta.lowest(c.l, 480), 1)
    busy = c.qv >= 3 * v
    with np.errstate(invalid="ignore"):
        up, dn = ta.first_in(c.c > hi, 72) & busy, ta.first_in(c.c < lo, 72) & busy
    return _dir(up, dn)


def pump_fade(c: Candles) -> np.ndarray:
    """บวก >= 25% ใน 24 ชม. ด้วยปริมาณ 3 เท่า แล้วแรงซื้อแตก (ปิดต่ำกว่าจุดต่ำของแท่งก่อน): ขายสวน"""
    v = ta.shift(ta.mean(c.qv, 168), 24)
    gain = c.c / ta.shift(c.c, 24) - 1
    busy = ta.mean(c.qv, 24) >= 3 * v
    fresh_high = ta.highest(c.h, 6) >= ta.highest(c.h, 24)
    crack = c.c < ta.shift(c.l, 1)
    with np.errstate(invalid="ignore"):
        hit = (gain >= 0.25) & busy & fresh_high & crack
    return _dir(np.zeros(len(c), bool), ta.first_in(hit, 24))


def expiry_revert(c: Candles) -> np.ndarray:
    """4 ชั่วโมงก่อนออปชัน Deribit หมดอายุ (ทุกวันศุกร์ 08:00 UTC) ราคาถูกแรงป้องกันความเสี่ยงดึง: สวนทางหลังหมดอายุ"""
    hour, wd = events.utc_parts(c.t + HOUR)
    at = (hour == 8) & (wd == 4)
    with np.errstate(invalid="ignore", divide="ignore"):
        move = (c.c - ta.shift(c.c, 4)) / ta.shift(ta.atr(c.h, c.l, c.c), 4)
        return _dir(at & (move <= -0.5), at & (move >= 0.5))


def us_night(c: Candles) -> np.ndarray:
    """ซื้อ 21:00 UTC ขาย 23:00 UTC ทุกวัน"""
    hour, _ = events.utc_parts(c.t + HOUR)
    return _dir(hour == 21, np.zeros(len(c), bool))


# ---------- รอบกะกลางคืน 2027-01-01: 3 ไอเดียจากช่องว่างในสุสาน ----------

def failed_break(c: Candles) -> np.ndarray:
    """ทะลุจุดสูงสุด/ต่ำสุด 20 วันด้วยปริมาณ 3 เท่า แต่ปิดกลับเข้ามาในกรอบภายใน 24 ชม.: สวนทางคนที่ไล่ราคา"""
    out = np.zeros(len(c), np.int8)
    hi, lo = ta.shift(ta.highest(c.h, 480), 1), ta.shift(ta.lowest(c.l, 480), 1)
    brk = breakout_run(c)
    for k in np.flatnonzero(brk):
        w = c.c[k + 1:k + 25]
        back = np.flatnonzero(w < hi[k] if brk[k] > 0 else w > lo[k])
        if len(back):
            out[k + 1 + back[0]] = -brk[k]
    return out


def _usual_day(c: Candles) -> tuple[np.ndarray, np.ndarray]:
    """(ชั่วโมง UTC ที่แท่งปิด, การแกว่งต่อวันทั่วไป) = ส่วนเบี่ยงเบนของผลตอบแทนรายวัน 30 วันก่อนวันนี้"""
    hour, _ = events.utc_parts(c.t + HOUR)
    mid = np.flatnonzero(hour == 0)                          # แท่งที่ปิดตอนเที่ยงคืน UTC
    if len(mid) < 32:
        return hour, np.full(len(c), np.nan)
    daily = c.c[mid][1:] / c.c[mid][:-1] - 1                 # daily[k] รู้ตอนเที่ยงคืนที่ k+1
    sd = pd.Series(daily).rolling(30).std().to_numpy()
    k = np.searchsorted(mid, np.arange(len(c)), side="left") - 2     # วันล่าสุดที่จบไปแล้วก่อนวันนี้เริ่ม
    return hour, np.where(k >= 0, sd[np.maximum(k, 0)], np.nan)


def day_push(c: Candles) -> np.ndarray:
    """16:00 UTC ราคาวิ่งจากเที่ยงคืนเกิน 2 เท่าของการแกว่งต่อวันทั่วไป: ตามทิศจนจบวัน"""
    hour, usual = _usual_day(c)
    with np.errstate(invalid="ignore"):
        move = c.c / ta.shift(c.c, 16) - 1
        return _dir((hour == 16) & (move >= 2 * usual), (hour == 16) & (move <= -2 * usual))


def quiet_fade(c: Candles) -> np.ndarray:
    """จบวันแล้วราคาวิ่งเกิน 1.5 เท่าของการแกว่งต่อวันทั่วไป แต่ปริมาณไม่เกินค่าเฉลี่ย 30 วัน: สวนทาง"""
    hour, usual = _usual_day(c)
    with np.errstate(invalid="ignore"):
        move = c.c / ta.shift(c.c, 24) - 1
        quiet = (hour == 0) & (ta.total(c.qv, 24) <= ta.shift(ta.mean(c.qv, 720), 24) * 24)
        return _dir(quiet & (move <= -1.5 * usual), quiet & (move >= 1.5 * usual))


# ---------- รอบ 3 2027-01-01: เลือกจากแรงซื้อขายที่ถูกบังคับและงานวิจัยที่วัดในคริปโตโดยตรง ----------

ETF_START = {"BTCUSDT": 1_704_931_200_000, "ETHUSDT": 1_721_692_800_000}      # วันแรกที่ ETF ซื้อขายในสหรัฐ: 2024-01-11, 2024-07-23


def fix_fade(c: Candles) -> np.ndarray:
    """จบช่วงคิดราคาอ้างอิงของ ETF (15:00-16:00 นิวยอร์ก): สวนทางราคาที่ถูกดัน >= 0.3 เท่าของปกติในชั่วโมงนั้น"""
    if c.sym not in ETF_START:
        return np.zeros(len(c), np.int8)
    hour, trading = events.new_york(c.t + HOUR)
    at = trading & (hour == 16) & (c.t >= ETF_START[c.sym])
    with np.errstate(invalid="ignore", divide="ignore"):
        push = (c.c - c.o) / ta.shift(ta.atr(c.h, c.l, c.c), 1)
        return _dir(at & (push <= -0.3), at & (push >= 0.3))


def crowd_crack(c: Candles) -> np.ndarray:
    """คนซื้อด้วยเงินกู้แน่นเกินไป: funding >= +0.05% ต่อ 8 ชม. แล้วราคาเริ่มร่วง >= 2 เท่าของปกติใน 8 ชม.: ขาย"""
    f = _funding_8h(c)
    with np.errstate(invalid="ignore", divide="ignore"):
        move = (c.c - ta.shift(c.c, 8)) / ta.shift(ta.atr(c.h, c.l, c.c), 8)
        return _dir(np.zeros(len(c), bool), (f >= 0.0005) & (move <= -2))


def slow_coin(c: Candles) -> np.ndarray:
    """BTC วิ่ง >= 5 เท่าของการขยับต่อชั่วโมงทั่วไปภายใน 4 ชม. แต่เหรียญนี้ตามไม่ถึงหนึ่งในสี่: ตามทิศ BTC"""
    with np.errstate(invalid="ignore", divide="ignore"):
        usual = ta.shift(ta.mean(np.abs(c.btc / ta.shift(c.btc, 1) - 1), 168), 4)
        lead, own = c.btc / ta.shift(c.btc, 4) - 1, c.c / ta.shift(c.c, 4) - 1
        up, dn = lead >= 5 * usual, lead <= -5 * usual
        return _dir(ta.first_in(up, 4) & (own < lead / 4), ta.first_in(dn, 4) & (own > lead / 4))


TRIGGERS: dict[str, Trigger] = {
    "liq-flush": Trigger(liq_flush, "liquid", 12),
    "short-squeeze": Trigger(short_squeeze, "liquid", 16),
    "weekend-fade": Trigger(weekend_fade, "liquid", 24),
    "round-sweep": Trigger(round_sweep, "liquid", 12),
    "ny-drive": Trigger(ny_drive, "majors", 5),
    "unlock-eve": Trigger(unlock_eve, "any", 24),
    "listing-break": Trigger(listing_break, "any", 24),
    "breakout-run": Trigger(breakout_run, "liquid", 16),
    "pump-fade": Trigger(pump_fade, "wide", 16),
    "expiry-revert": Trigger(expiry_revert, "majors", 12),
    "us-night": Trigger(us_night, "majors", 2),
    "failed-break": Trigger(failed_break, "liquid", 12, learned_from="breakout-run"),
    "day-push": Trigger(day_push, "liquid", 8),
    "quiet-fade": Trigger(quiet_fade, "wide", 24),
    "fix-fade": Trigger(fix_fade, "majors", 8),
    "crowd-crack": Trigger(crowd_crack, "liquid", 16),
    "slow-coin": Trigger(slow_coin, "liquid", 8),
}
