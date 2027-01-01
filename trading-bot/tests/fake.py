"""ตลาดจำลองขนาดเล็กสำหรับเทสต์ ไม่ต้องมีข้อมูลจริง ไม่ต้องต่อเน็ต"""
from types import SimpleNamespace

import numpy as np

from core import market
from core.settings import DAY, HISTORY_START, HOUR
from core.simulate import Result, Trade

T0 = 1_704_067_200_000                # 2024-01-01 00:00 UTC วันจันทร์


def walk(sym, n=24 * 40, seed=0, vol=0.01, usd=50e6, t0=T0):
    """เหรียญสมมติที่ราคาเดินสุ่ม พร้อม funding ทุก 8 ชั่วโมง"""
    rng = np.random.default_rng(seed)
    o = 100 * np.exp(np.cumsum(rng.normal(0, vol, n)))
    c = np.append(o[1:], o[-1]) * np.exp(rng.normal(0, vol / 10, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, vol / 2, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, vol / 2, n)))
    ft = t0 + np.arange(1, n // 8) * 8 * HOUR
    return market.make(sym, t0 + np.arange(n) * HOUR, o, h, l, c, rng.uniform(0.5, 1.5, n) * usd / 24, ft, rng.normal(0, 2e-4, len(ft)))


class World:
    def __init__(self, *coins):
        self.data = {c.sym: c for c in coins}
        for c in coins:
            market.beside(c, self.data.get("BTCUSDT"))

    def allowed(self, kind, c):
        return c.ok.copy()

    def usd(self, sym):
        return market.daily_usd(self.data[sym])


def strat(id_="toy", behavior="toy-behavior", every=17, hold=6, stop_pct=0.02, side=0):
    """กลยุทธ์ของเล่น: เทรดทุก `every` ชั่วโมงหลังแท่งขยับแรง side: 0 สวนทาง, 1 ซื้ออย่างเดียว"""
    def signals(c):
        on = (c.t + HOUR - T0) // HOUR % every == 0
        d = np.where(on, np.ones(len(c)) if side else np.where(c.c < c.o, 1, -1), 0).astype(np.int8)
        return d, c.c * (1 - d * stop_pct)
    return SimpleNamespace(ID=id_, BEHAVIOR=behavior, UNIVERSE="any", HOLD=hold, RISK=0.0025, SETTINGS={"every": every}, signals=signals)


def result(pnls, start=HISTORY_START, step=DAY):
    """ผลทดสอบย้อนหลังที่กำหนดกำไรขาดทุนของแต่ละไม้เอง"""
    tr = [Trade("s", "b", "BTCUSDT", 1, start + k * step, start + k * step, 100, 95, start + k * step + HOUR,
                100, "ครบเวลา", net=p / 1_000, notional=1_000, risk=0.0025, pnl=p) for k, p in enumerate(pnls)]
    return Result(tr, np.array([t.exit_t for t in tr], np.int64), 10_000 + np.cumsum(pnls), 10_000.0)


__all__ = ["DAY", "HOUR", "T0", "World", "result", "strat", "walk"]
