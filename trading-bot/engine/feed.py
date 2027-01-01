"""แหล่งราคาของเครื่องเทรดเงินจำลอง: ราคาสาธารณะเท่านั้น ไม่มีบัญชี ไม่มี API key ไม่มีคำสั่งซื้อขาย

  LiveFeed    ราคาสดของ Binance USDT perpetual ผ่าน ccxt (ตลาดเดียวกับที่ใช้ทดสอบกฎ)
  ReplayFeed  เล่นข้อมูลห้องวิจัยทีละชั่วโมงเหมือนตลาดสด ใช้ซ้อมและเทียบกับ backtest

ไม่มีตลาดสำรองโดยตั้งใจ: กฎถูกทดสอบกับราคาของ Binance ถ้าต่อไม่ได้ บอทหยุดเปิดไม้ใหม่ ไม่ไปใช้ราคาที่อื่นแทน
"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from core import market
from core.market import Candles
from core.settings import DAY, HOUR, iso

LOOKBACK = 1000                  # แท่งรายชั่วโมงที่กลยุทธ์มองเห็น (ราว 41 วัน)
MINUTE = 60_000
PUBLISH = 2 * MINUTE             # รอตลาดประกาศค่า funding ได้ไม่เกินนี้ แล้วเดินต่อเท่าที่มี


class Unpublished(Exception):
    """ถึงเวลาจ่าย funding แล้วแต่ตลาดยังไม่ประกาศ ปกติช้าไม่กี่วินาที ผู้เรียกเลือกเองว่าจะรอ หรือใช้เท่าที่มีใน `known`"""

    def __init__(self, sym: str, due: int, known: tuple[np.ndarray, np.ndarray]):
        super().__init__(f"ตลาดยังไม่ประกาศ funding ของ {sym} รอบ {iso(due)} UTC")
        self.due, self.known = due, known


def why_offline(e: BaseException | None) -> str:
    """บอกเจ้าของว่าทำไมถามตลาดไม่ได้ ไล่หาสาเหตุจริงที่ซ่อนอยู่ใต้ข้อผิดพลาดชั้นนอก"""
    first, text = e, ""
    while e is not None:
        text += f" {type(e).__name__}: {e}"
        e = e.__cause__ or e.__context__
    for sign, why in ((r"restricted location|\b451\b", "Binance ไม่ให้บริการจากประเทศที่เครื่องนี้ต่อเน็ตออกไป"),
                      (r"Tunnel", "ตัวกรองเครือข่ายของเครื่องนี้ไม่อนุญาตให้ไป Binance"),
                      (r"resolve", "หาเซิร์ฟเวอร์ไม่เจอ เน็ตหลุดหรือผู้ให้บริการอินเทอร์เน็ตปิดกั้น"),
                      (r"timed out", "ตลาดตอบช้าเกิน 20 วินาที")):
        if re.search(sign, text):
            return why
    return f"{type(first).__name__}: {str(first)[:200]}"


@dataclass(frozen=True)
class Quote:
    t: int                       # เวลาที่ตลาดประทับบนราคานี้
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    @property
    def spread(self) -> float:
        return (self.ask - self.bid) / self.mid


class ReplayFeed:
    """ตลาดจำลองจากข้อมูลย้อนหลัง ราคาเสนอ = ราคาเปิดของแท่งปัจจุบัน"""

    def __init__(self, world, start: int):
        self.w, self.t = world, start
        self._mask: dict[str, dict[str, np.ndarray]] = {}

    def now(self) -> int:
        return self.t

    def members(self, kind: str, t: int) -> list[str]:
        """เหรียญที่ไอเดียใช้ได้ ณ แท่งที่ปิดเวลา t"""
        if kind not in self._mask:
            self._mask[kind] = {s: self.w.allowed(kind, c) for s, c in self.w.data.items()}
        out = []
        for sym, ok in self._mask[kind].items():
            i = self.w.data[sym].index(t - HOUR)
            if i >= 0 and ok[i]:
                out.append(sym)
        return out

    def candles(self, sym: str) -> Candles | None:
        c = self.w.data[sym]
        n = int(min((self.t - c.t[0]) // HOUR, len(c)))          # จำนวนแท่งที่ปิดแล้ว
        if n <= 0:
            return None
        a = max(0, n - LOOKBACK)
        m = (c.ft >= c.t[a]) & (c.ft <= self.t)
        return Candles(sym, *(x[a:n] for x in (c.t, c.o, c.h, c.l, c.c, c.qv, c.ok)), c.ft[m], c.fr[m], c.btc[a:n])

    def quotes(self) -> dict[str, Quote]:
        out = {}
        for sym, c in self.w.data.items():
            k = c.index(self.t - self.t % HOUR)
            if k >= 0:
                out[sym] = Quote(self.t, c.o[k] * (1 - 5e-7), c.o[k] * (1 + 5e-7))
        return out

    def bars(self, sym: str, since: int) -> list[tuple[int, float, float, float, float]]:
        """แท่งย่อยที่ปิดแล้วตั้งแต่ since: (เวลาที่แท่งปิด, o, h, l, c)"""
        c = self.w.data[sym]
        a, b = np.searchsorted(c.t, [since, self.t - HOUR + 1])
        return [(int(c.t[k]) + HOUR, c.o[k], c.h[k], c.l[k], c.c[k]) for k in range(a, b)]

    def funding(self, sym: str, a: int, b: int) -> tuple[np.ndarray, np.ndarray]:
        c = self.w.data[sym]
        m = (c.ft >= a) & (c.ft <= b)
        return c.ft[m], c.fr[m]

    def next_funding(self) -> dict[str, tuple[int, int, float]]:
        """{เหรียญ: (เวลาของข้อมูล, เวลาจ่ายครั้งถัดไป, อัตราล่าสุด)} ในการซ้อมใช้อัตราที่จ่ายไปแล้วครั้งล่าสุด"""
        out = {}
        for sym, c in self.w.data.items():
            k = int(np.searchsorted(c.ft, self.t, side="right"))
            if 0 < k < len(c.ft):
                out[sym] = (self.t, int(c.ft[k]), float(c.fr[k - 1]))
        return out

    def gone(self, sym: str) -> bool:
        """เหรียญนี้เลิกซื้อขายแล้วหรือยัง"""
        return self.t > self.w.data[sym].t[-1]

    def last_price(self, sym: str) -> float | None:
        """ราคาปิดล่าสุดที่รู้ (None = ไม่รู้) ใช้เมื่อตลาดไม่ส่งราคาเสนอ"""
        c = self.candles(sym)
        return float(c.c[-1]) if c is not None else None


class LiveFeed:
    """ราคาสดจาก Binance ผ่าน ccxt ใช้เฉพาะ endpoint สาธารณะ"""

    def __init__(self, size: int = 30, spot=None, futures=None):
        import ccxt
        opt = {"enableRateLimit": True, "timeout": 20_000, "requests_trust_env": True}   # ใช้ proxy ของเครื่องถ้ามีตั้งไว้
        self.fut = futures or ccxt.binanceusdm(opt)
        self.spot = spot or ccxt.binance(opt)
        self.size = size
        self._offset, self._offset_at = 0, 0.0
        self._cache: dict[str, Candles] = {}
        self._rank: dict[int, list[str]] = {}
        self._quotes: dict[str, Quote] = {}
        self._quotes_at = 0.0
        self._info: list[dict] = []
        self._alive: set[str] = set()
        self._info_at = 0.0

    def now(self) -> int:
        """เวลาของตลาด ไม่ใช่เวลาเครื่อง (กันนาฬิกาเครื่องเพี้ยน)"""
        if time.time() - self._offset_at > 600:
            a = time.time()
            server = int(self.fut.fapiPublicGetTime()["serverTime"])
            self._offset = server - int((a + time.time()) / 2 * 1000)
            self._offset_at = time.time()
        return int(time.time() * 1000) + self._offset

    # ---------- รายชื่อเหรียญ ----------

    def _contracts(self) -> list[dict]:
        """สัญญาทั้งหมดของตลาดพร้อมสถานะ ถามใหม่ไม่เกินทุก 10 นาที"""
        if time.time() - self._info_at > 600:
            self._info = self.fut.fapiPublicGetExchangeInfo()["symbols"]
            self._alive = {s["symbol"] for s in self._info if s["status"] == "TRADING"}
            self._info_at = time.time()
        return self._info

    def gone(self, sym: str) -> bool:
        """เหรียญนี้ถูกถอดออกจากตลาดแล้วหรือยัง ถ้า BTC ก็หยุดด้วย แปลว่าตลาดปิดปรับปรุงทั้งกระดาน ไม่ใช่เหรียญถูกถอด"""
        self._contracts()
        return sym not in self._alive and "BTCUSDT" in self._alive

    def _tradable(self) -> list[str]:
        """สัญญา perpetual ของเหรียญจริงที่มีตลาด spot ด้วย (กติกาเดียวกับ data/build_universe.py)"""
        from data.build_universe import NOT_A_COIN, spot_name
        info = self._contracts()
        spot = {s["symbol"] for s in self.spot.publicGetExchangeInfo()["symbols"] if s["status"] == "TRADING"}
        return [s["symbol"] for s in info
                if s["status"] == "TRADING" and s["contractType"] == "PERPETUAL" and s["quoteAsset"] == "USDT"
                and s.get("underlyingType", "COIN") == "COIN" and s["symbol"] not in NOT_A_COIN
                and any(n in spot for n in spot_name(s["symbol"]))]

    def _month_rank(self, t: int) -> list[str]:
        """เรียงเหรียญตามมูลค่าซื้อขาย 30 วันก่อนต้นเดือน คำนวณเดือนละครั้ง"""
        m = market.month_start(t)
        if m not in self._rank:
            def volume(sym):
                k = self.fut.fapiPublicGetKlines({"symbol": sym, "interval": "1d", "startTime": m - 30 * DAY, "endTime": m - 1, "limit": 31})
                return (sum(float(x[7]) for x in k), sym) if len(k) >= 30 else (0.0, sym)
            with ThreadPoolExecutor(4) as ex:
                rows = [r for r in ex.map(volume, self._tradable()) if r[0] > 0]
            self._rank = {m: [s for _, s in sorted(rows, reverse=True)]}
        return self._rank[m]

    def members(self, kind: str, t: int) -> list[str]:
        if kind == "majors":
            return ["BTCUSDT", "ETHUSDT"]
        if kind == "any":
            return sorted(self._tradable())
        rank = self._month_rank(t - HOUR)[:{"liquid": self.size, "wide": 100}[kind]]
        return [s for s in rank if not self.gone(s)]                  # อันดับคิดเดือนละครั้ง แต่เหรียญอาจถูกถอดกลางเดือน

    # ---------- ราคา ----------

    @staticmethod
    def _rows(raw) -> np.ndarray:
        return np.array([[float(x[0]), *(float(x[k]) for k in (1, 2, 3, 4)), float(x[7])] for x in raw]).reshape(-1, 6)

    def candles(self, sym: str) -> Candles | None:
        """แท่งรายชั่วโมงที่ปิดแล้ว (เก็บไว้ในหน่วยความจำ ขอเพิ่มเฉพาะแท่งใหม่)

        ค่า funding ของชั่วโมงที่เพิ่งปิดต้องมาด้วย เพราะใน backtest กลยุทธ์เห็น ถ้าตลาดยังไม่ประกาศ จะโยน Unpublished ให้รอรอบหน้า
        """
        last_open = self.now() // HOUR * HOUR - HOUR
        old = self._cache.get(sym)
        if old is not None and old.t[-1] == last_open:
            return old
        missing = LOOKBACK if old is None else int((last_open - old.t[-1]) // HOUR) + 2
        k = self._rows(self.fut.fapiPublicGetKlines({"symbol": sym, "interval": "1h", "limit": min(missing, LOOKBACK) + 1}))
        k = k[k[:, 0] <= last_open]                              # ทิ้งแท่งที่ยังไม่ปิด
        if not len(k):
            return old
        if old is not None:
            keep = old.t < k[0, 0]
            k = np.vstack([np.column_stack([x[keep] for x in (old.t, old.o, old.h, old.l, old.c, old.qv)]), k])[-LOOKBACK:]
        try:
            ft, fr = self.funding(sym, int(k[0, 0]), int(k[-1, 0]) + HOUR)
        except Unpublished as e:
            if self.now() - e.due < PUBLISH:
                raise
            ft, fr = e.known
        new = market.make(sym, k[:, 0].astype(np.int64), *(k[:, j] for j in range(1, 6)), ft, fr)
        btc = new if sym == "BTCUSDT" else self.candles("BTCUSDT")
        if btc is None or btc.t[-1] < last_open:
            return old                                           # แท่งของ BTC ยังมาไม่ถึง รอบหน้าลองใหม่
        self._cache[sym] = market.beside(new, btc)
        return self._cache[sym]

    def quotes(self) -> dict[str, Quote]:
        """ราคาเสนอซื้อขายของทุกเหรียญในคำขอเดียว"""
        if time.time() - self._quotes_at >= 2:
            self._quotes = {q["symbol"]: Quote(int(q["time"]), float(q["bidPrice"]), float(q["askPrice"]))
                            for q in self.fut.fapiPublicGetTickerBookTicker() if float(q["bidPrice"]) > 0 and float(q["askPrice"]) > 0}
            self._quotes_at = time.time()
        return self._quotes

    def bars(self, sym: str, since: int) -> list[tuple[int, float, float, float, float]]:
        """แท่ง 1 นาทีที่ปิดแล้วตั้งแต่ since ใช้เช็กจุดตัดขาดทุนย้อนหลังหลังบอทหลับหรือเน็ตหลุด"""
        out, now = [], self.now()
        while since + MINUTE <= now:
            limit = min(1000, (now - since) // MINUTE + 1)
            k = self.fut.fapiPublicGetKlines({"symbol": sym, "interval": "1m", "startTime": since, "limit": limit})
            got = [(int(x[0]) + MINUTE, *(float(x[j]) for j in (1, 2, 3, 4))) for x in k if int(x[0]) + MINUTE <= now]
            out += got
            if not got:
                break
            since = got[-1][0]
        return out

    def funding(self, sym: str, a: int, b: int) -> tuple[np.ndarray, np.ndarray]:
        """ค่า funding ที่จ่ายในช่วง [a, b] ตลาดประทับเวลาหลังชั่วโมงจริงไม่กี่มิลลิวินาที จึงปัดลงเป็นวินาที

        ไม่ส่ง endTime: ถ้าส่ง b ที่ตรงชั่วโมงพอดี ตลาดจะตัดรอบที่เพิ่งจ่ายทิ้ง และเห็นรอบหลัง b ทำให้รู้ว่ารอบไหนขาดจริง
        """
        rows, start = [], min(a, b - 2 * DAY)                    # ขอย้อนเพิ่ม เพื่อรู้ว่าเหรียญนี้จ่ายทุกกี่ชั่วโมง
        while True:                                              # บางเหรียญจ่ายทุกชั่วโมง จึงอาจเกินหนึ่งหน้า
            page = self.fut.fapiPublicGetFundingRate({"symbol": sym, "startTime": start, "limit": 1000})
            rows += page
            if len(page) < 1000:
                break
            start = int(page[-1]["fundingTime"]) + 1
        t = np.array([int(x["fundingTime"]) // 1000 * 1000 for x in rows], np.int64)
        r = np.array([float(x["fundingRate"]) for x in rows])
        inside = (t >= a) & (t <= b)
        every = int(t[-1] - t[-2]) if len(t) > 1 else 8 * HOUR   # ทุกสัญญาจ่ายอย่างน้อยทุก 8 ชั่วโมง
        due = (int(t[-1]) if len(t) else start) + every
        if due <= b:
            raise Unpublished(sym, due, (t[inside], r[inside]))
        return t[inside], r[inside]

    def next_funding(self) -> dict[str, tuple[int, int, float]]:
        return {x["symbol"]: (int(x["time"]), int(x["nextFundingTime"]), float(x["lastFundingRate"] or 0))
                for x in self.fut.fapiPublicGetPremiumIndex() if int(x["nextFundingTime"])}

    def last_price(self, sym: str) -> float | None:
        try:
            c = self.candles(sym)
        except Exception:                                        # ตลาดไม่ให้แท่งของเหรียญที่ถอดแล้ว ใช้แท่งสุดท้ายที่เคยได้
            c = self._cache.get(sym)
        return float(c.c[-1]) if c is not None else None
