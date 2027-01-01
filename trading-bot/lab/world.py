"""โหลดข้อมูลทุกเหรียญพร้อมรายชื่อเหรียญหนาแน่นของแต่ละเดือน ใช้ร่วมกันทุกด่าน"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import numpy as np

from core import market
from core.market import Candles, Universe

MAJORS = ("BTCUSDT", "ETHUSDT")


class World:
    def __init__(self, permit=None, zones=("research",)):
        with ThreadPoolExecutor(4) as ex:
            got = ex.map(lambda s: market.load(s, permit, zones), market.coins())
        self.data: dict[str, Candles] = {c.sym: c for c in got if c is not None and len(c) > 1}
        self.top = Universe(self.data, 100)               # เรียงอันดับไว้แล้ว 30 อันดับแรก = ส่วนหัวของรายชื่อ
        self._usd: dict[str, np.ndarray] = {}

    def usd(self, sym: str) -> np.ndarray:
        """มูลค่าซื้อขายต่อวัน (เฉลี่ย 7 วันล่าสุด) ของทุกแท่ง"""
        if sym not in self._usd:
            c = self.data[sym]
            v = market.daily_usd(c)
            seen = np.maximum(1, np.minimum(np.arange(1, len(c) + 1), 168))
            early = np.cumsum(c.qv) / seen * 24            # เหรียญใหม่ที่ยังไม่ครบ 7 วัน ใช้เท่าที่มี
            self._usd[sym] = np.where(np.isnan(v), early, v)
        return self._usd[sym]

    def allowed(self, kind: str, c: Candles) -> np.ndarray:
        """แท่งไหนของเหรียญนี้อยู่ในกลุ่มเหรียญที่ไอเดียใช้ได้ ณ ตอนนั้น"""
        base = c.ok.copy()
        if kind == "majors":
            return base & (c.sym in MAJORS)
        if kind == "any":
            return base & (c.t >= market.spot_since(c.sym))
        size = {"liquid": 30, "wide": 100}[kind]
        out = np.zeros(len(c), bool)
        for m, syms in self.top.by_month.items():
            if c.sym in syms[:size]:
                a, b = np.searchsorted(c.t, [m, market.month_start(m + 32 * 86_400_000)])
                out[a:b] = True
        return base & out

    def rank(self, t_ms: int, sym: str) -> int:
        return self.top.rank(t_ms, sym)
