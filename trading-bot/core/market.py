"""ตัวอ่านแท่งเทียนและ funding

ข้อมูลห้อง hidden อ่านได้เมื่อมีใบอนุญาตจาก core/holdout.py เท่านั้น
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from core import holdout
from core.settings import DAY, HOUR, ROOT

HIST = ROOT / "data" / "history"


@dataclass
class Candles:
    """แท่งเทียนรายชั่วโมงเรียงต่อเนื่อง ไม่มีรู (ชั่วโมงที่ขาดเติมราคาปิดเดิม ปริมาณ 0 และ ok=False)"""
    sym: str
    t: np.ndarray                       # เวลาเปิดแท่ง (ms, UTC)
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    qv: np.ndarray                      # มูลค่าซื้อขายในชั่วโมงนั้น (USDT)
    ok: np.ndarray                      # มีการซื้อขายจริงในชั่วโมงนั้นไหม
    ft: np.ndarray = field(default_factory=lambda: np.empty(0, np.int64))   # เวลาจ่าย funding
    fr: np.ndarray = field(default_factory=lambda: np.empty(0))             # อัตราที่จ่ายจริง
    btc: np.ndarray = field(default_factory=lambda: np.empty(0))            # ราคาปิดของ BTC ในชั่วโมงเดียวกัน (NaN = ไม่มี)

    def __len__(self) -> int:
        return len(self.t)

    def index(self, t_ms: int) -> int:
        """ตำแหน่งของแท่งที่เปิดเวลา t_ms (-1 ถ้าไม่มี)"""
        if not len(self.t):
            return -1
        i = (t_ms - int(self.t[0])) // HOUR
        return int(i) if 0 <= i < len(self.t) and self.t[i] == t_ms else -1

    def upto(self, i: int) -> "Candles":
        """ตัดเหลือเฉพาะสิ่งที่รู้ ณ เวลาที่แท่ง i ปิด ใช้ตรวจว่ากลยุทธ์แอบดูอนาคตหรือไม่"""
        n = i + 1
        m = self.ft <= self.t[i] + HOUR
        return Candles(self.sym, self.t[:n], self.o[:n], self.h[:n], self.l[:n], self.c[:n],
                       self.qv[:n], self.ok[:n], self.ft[m], self.fr[m], self.btc[:n])


def beside(c: Candles, btc: Candles | None) -> Candles:
    """วางราคาปิดของ BTC ไว้ข้างแท่งของเหรียญนี้ ชั่วโมงต่อชั่วโมง"""
    c.btc = np.full(len(c), np.nan)
    if btc is not None and len(btc) and len(c):
        k = (c.t - btc.t[0]) // HOUR
        hit = (k >= 0) & (k < len(btc))
        c.btc[hit] = btc.c[k[hit]]
    return c


def make(sym, t, o, h, l, c, qv, ft=None, fr=None) -> Candles:
    """สร้าง Candles จากข้อมูลดิบ เติมชั่วโมงที่ขาดให้เรียงต่อเนื่อง"""
    t = np.asarray(t, np.int64)
    o, h, l, c, qv = (np.asarray(x, float) for x in (o, h, l, c, qv))
    if len(t):
        grid = np.arange(t[0], t[-1] + HOUR, HOUR, dtype=np.int64)
        if len(grid) != len(t):
            pos = np.searchsorted(t, grid, side="right") - 1
            hit = t[pos] == grid
            c2 = c[pos]
            o, h, l = (np.where(hit, x[pos], c2) for x in (o, h, l))
            c, qv, t = c2, np.where(hit, qv[pos], 0.0), grid
    ft = np.empty(0, np.int64) if ft is None else np.asarray(ft, np.int64)
    fr = np.empty(0) if fr is None else np.asarray(fr, float)
    return Candles(sym, t, o, h, l, c, qv, qv > 0, ft, fr)


def _read(zone: str, sym: str):
    k, f = HIST / zone / "klines" / f"{sym}.npz", HIST / zone / "funding" / f"{sym}.npz"
    kd = dict(np.load(k)) if k.exists() else None
    fd = dict(np.load(f)) if f.exists() else None
    return kd, fd


def load(sym: str, permit: holdout.ExamPermit | None = None, zones: tuple[str, ...] = ("research",)) -> Candles | None:
    """อ่านเหรียญหนึ่งตัว ปกติได้แค่ห้อง research"""
    if set(zones) - {"research", "hidden", "fresh"}:
        raise ValueError(f"ไม่รู้จักห้อง {zones}")
    if "hidden" in zones:
        holdout.check(permit)
    ks, fs = [], []
    for z in zones:
        k, f = _read(z, sym)
        if k is not None:
            ks.append(k)
        if f is not None:
            fs.append(f)
    if not ks:
        return None
    cat = lambda parts, key: np.concatenate([p[key] for p in parts])  # noqa: E731
    ft, fr = (cat(fs, "t"), cat(fs, "rate")) if fs else (None, None)
    return make(sym, cat(ks, "t"), cat(ks, "o"), cat(ks, "h"), cat(ks, "l"), cat(ks, "c"), cat(ks, "qv"), ft, fr)


@lru_cache(maxsize=1)
def universe_info() -> dict:
    return json.loads((ROOT / "data" / "universe.json").read_text(encoding="utf-8"))


def coins() -> list[str]:
    """ทุกเหรียญที่เคยเทรดได้ (รวมตัวที่ถูกถอดไปแล้ว)"""
    return [s for s, r in universe_info().items() if "excluded" not in r]


@lru_cache(maxsize=1)
def _spot_ms() -> dict[str, int]:
    from datetime import datetime, timezone
    return {s: int(datetime.fromisoformat(r["spot_since"]).replace(tzinfo=timezone.utc).timestamp() * 1000)
            for s, r in universe_info().items() if r.get("spot_since")}


def spot_since(sym: str) -> int:
    """วันแรกที่เหรียญนี้มีตลาด spot บน Binance (ms)"""
    return _spot_ms().get(sym, 1 << 62)


def daily_usd(c: Candles) -> np.ndarray:
    """มูลค่าซื้อขายเฉลี่ยต่อวันของ 7 วันล่าสุด ณ แต่ละแท่ง (เหรียญใหม่ที่ยังไม่ครบ 7 วัน ใช้เท่าที่มี)"""
    run = np.cumsum(c.qv)
    back = np.concatenate([np.zeros(min(168, len(c))), run[:-168]]) if len(c) > 168 else np.zeros(len(c))
    return (run - back) / np.minimum(np.arange(1, len(c) + 1), 168) * 24


def month_start(t_ms: int) -> int:
    from datetime import datetime, timezone
    d = datetime.fromtimestamp(t_ms / 1000, timezone.utc)
    return int(d.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)


class Universe:
    """รายชื่อเหรียญที่หนาแน่นสุด N อันดับของแต่ละเดือน คิดจาก 30 วันก่อนเดือนนั้นเท่านั้น"""

    def __init__(self, data: dict[str, Candles], size: int):
        self.size = size
        self.by_month: dict[int, list[str]] = {}
        vol: dict[int, list[tuple[float, str]]] = {}
        for sym, c in data.items():
            day = (c.t // DAY) * DAY
            days, first = np.unique(day, return_index=True)
            usd = np.add.reduceat(c.qv, first)
            cum = np.concatenate([[0.0], np.cumsum(usd)])
            for m in np.unique([month_start(int(x)) for x in days]):
                j = int(np.searchsorted(days, m))          # วันแรกของเดือนนี้
                if j < 30:
                    continue                                # ยังมีประวัติไม่ครบ 30 วัน
                if spot_since(sym) > m or usd[j - 1] <= 0:
                    continue                                # ยังไม่มี spot หรือหยุดซื้อขายแล้ว
                vol.setdefault(int(m), []).append(((cum[j] - cum[j - 30]) / 30, sym))
        for m, rows in vol.items():
            rows.sort(reverse=True)
            self.by_month[m] = [s for _, s in rows[:size]]

    def members(self, t_ms: int) -> list[str]:
        return self.by_month.get(month_start(t_ms), [])

    def mask(self, c: Candles) -> np.ndarray:
        """แท่งไหนของเหรียญนี้อยู่ในรายชื่อของเดือนนั้น"""
        out = np.zeros(len(c), bool)
        for m, syms in self.by_month.items():
            if c.sym in syms:
                a = np.searchsorted(c.t, m)
                b = np.searchsorted(c.t, month_start(m + 32 * DAY))
                out[a:b] = True
        return out

    def rank(self, t_ms: int, sym: str) -> int:
        mem = self.members(t_ms)
        return mem.index(sym) if sym in mem else 10**6
