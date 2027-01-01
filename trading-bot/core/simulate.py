"""ตัวจำลองเทรด: กติกาเดียวกันทั้งทดสอบย้อนหลังและบอทเงินจำลองตัวจริง

ลำดับเวลา (ไม่มีทางรู้อนาคต)
  แท่ง i ปิด -> คำนวณสัญญาณ -> เข้าที่ราคาเปิดของแท่ง i+1 -> ถือไม่เกิน hold ชั่วโมง
  ระหว่างทางถ้าราคาแตะจุดตัดขาดทุน ออกที่จุดนั้น ถ้าเปิดแท่งกระโดดข้ามไปแล้ว ออกที่ราคาเปิด (แย่กว่า)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from core.costs import FEE, STRESS, funding_paid
from core.market import Candles
from core.settings import DAY, HOUR
from risk import risk_wall


@dataclass(frozen=True)
class Signal:
    strategy: str
    behavior: str
    sym: str
    i: int                  # แท่งที่ทำให้เกิดสัญญาณ
    t: int                  # เวลาที่แท่งนั้นปิด = เวลาที่รู้สัญญาณ
    d: int                  # +1 ซื้อ, -1 ขาย
    stop: float
    hold: int               # ชั่วโมง
    slip: float             # slippage ปกติต่อขา
    risk: float = 0.0025
    rank: int = 0           # อันดับความหนาแน่น ตัวน้อยได้เข้าก่อน


@dataclass
class Trade:
    strategy: str
    behavior: str
    sym: str
    d: int
    signal_t: int
    entry_t: int
    entry: float
    stop: float
    exit_t: int = 0
    exit: float = 0.0
    why: str = ""
    move: float = 0.0       # ราคาขยับไปทางที่ทำนายเท่าไร ก่อนหักต้นทุน
    fees: float = 0.0
    slip: float = 0.0
    funding: float = 0.0
    net: float = 0.0        # ผลสุทธิเป็นสัดส่วนของขนาดไม้
    notional: float = 0.0
    risk: float = 0.0
    pnl: float = 0.0


def stop_fill(d: int, stop: float, o: float, h: float, l: float) -> float | None:
    """ราคาที่จุดตัดขาดทุนทำงานในแท่งนี้ (None = ไม่โดน)"""
    if d > 0:
        return o if o <= stop else stop if l <= stop else None
    return o if o >= stop else stop if h >= stop else None


def settle(tr: Trade, raw_entry: float, raw_exit: float, slip: float, ft, fr, fee: float = FEE) -> None:
    """คิดผลสุทธิของไม้: ราคา, slippage สองขา, ค่าธรรมเนียมสองขา, funding"""
    d = tr.d
    tr.entry = raw_entry * (1 + d * slip)
    tr.exit = raw_exit * (1 - d * slip)
    ratio = tr.exit / tr.entry
    tr.move = d * (raw_exit / raw_entry - 1)
    tr.slip = tr.move - d * (ratio - 1)
    tr.fees = fee * (1 + ratio)
    tr.funding = funding_paid(d, tr.entry_t, tr.exit_t, ft, fr)
    tr.net = d * (ratio - 1) - tr.fees - tr.funding


def run_trade(c: Candles, s: Signal, slip_x: float = STRESS, delay: int = 0) -> Trade | None:
    """เทรดเดี่ยวหนึ่งไม้ ไม่สนวงเงินพอร์ต (ใช้กับ napkin test และฝาแฝดปลอม)"""
    e = s.i + 1 + delay
    if e >= len(c) or not c.ok[e]:
        return None
    o = c.o[e]
    if (o - s.stop) * s.d <= 0:
        return None                                  # ราคาเลยจุดตัดขาดทุนไปแล้ว ไม่เข้า
    tr = Trade(s.strategy, s.behavior, s.sym, s.d, s.t, int(c.t[e]), o, s.stop)
    x = e + s.hold
    for k in range(e, min(x, len(c))):
        px = stop_fill(s.d, s.stop, c.o[k], c.h[k], c.l[k])
        if px is not None:
            gap = (c.o[k] - s.stop) * s.d <= 0                       # เปิดแท่งก็เลยจุดตัดแล้ว ออกตอนเปิด
            raw, tr.exit_t, tr.why = px, int(c.t[k]) + (0 if gap else HOUR), "ตัดขาดทุน"
            break
    else:
        raw, tr.exit_t, tr.why = (c.o[x], int(c.t[x]), "ครบเวลา") if x < len(c) else (c.c[-1], int(c.t[-1]) + HOUR, "ข้อมูลหมด")
    settle(tr, o, raw, s.slip * slip_x, c.ft, c.fr)
    return tr


@dataclass
class Result:
    trades: list[Trade]
    times: np.ndarray
    equity: np.ndarray
    start: float
    refused: dict[str, int] = field(default_factory=dict)
    brake_date: int | None = None      # วันที่เบรก 5% จะทำงาน ถ้าเป็นบัญชีจริง


def floating(tr: Trade, px: float) -> float:
    """กำไรขาดทุนที่ยังไม่ปิดของไม้ ณ ราคา px หักค่าธรรมเนียมขาเข้าแล้ว"""
    return tr.notional * (tr.d * (px / tr.entry - 1) - FEE)


def week_of(t_ms: int) -> int:
    """เลขสัปดาห์ เริ่มวันจันทร์ 00:00 UTC"""
    return (t_ms // DAY + 3) // 7


def sealed(start: float, equity: float, limit: float) -> float:
    """ยอดต้นวัน (หรือต้นสัปดาห์) ที่ส่งให้กำแพงเทียบ พอขาดทุนถึงเพดานหนึ่งครั้งจะกลายเป็นอนันต์

    กำแพงเห็นแค่ยอด ณ ตอนนั้น ถ้าส่งยอดเดิม พอพอร์ตเด้งกลับล็อกจะหลุดก่อนหมดวัน อนันต์ทำให้ล็อกค้างจนเริ่มวันใหม่
    """
    return math.inf if equity <= start * (1 - limit) + 1e-9 else start


def portfolio(signals: list[Signal], data: dict[str, Candles], start: float = 10_000.0,
              slip_x: float = STRESS, delay: int = 0) -> Result:
    """จำลองทั้งพอร์ตตามเวลาจริง ทุกไม้ต้องผ่าน risk_wall.check เหมือนบอทตัวจริง

    ลำดับในแต่ละชั่วโมง: ตีมูลค่าพอร์ตที่ราคาเปิด -> ปิดไม้ที่ถึงเวลา -> เปิดไม้ใหม่ -> จุดตัดขาดทุนระหว่างชั่วโมง
    STOP.flag ที่ -5% ไม่ถูกใช้ในแบบทดสอบ (ไม่งั้นการทดสอบจะหยุดกลางทาง) แต่จดวันที่ไว้ให้เห็น
    """
    queue: dict[int, list[Signal]] = {}
    for s in signals:
        queue.setdefault(s.t + delay * HOUR, []).append(s)
    hours = sorted(queue)
    cash, peak = start, start
    day, week, day0, week0 = None, None, start, start
    live: list[tuple[Trade, Signal, int, float]] = []     # (ไม้, สัญญาณ, แท่งที่ต้องปิด, ราคาเข้าดิบ)
    done: list[Trade] = []
    times, curve, refused, brake = [], [], {}, None
    qi, T = 0, hours[0] if hours else 0

    def refuse(why):
        refused[why] = refused.get(why, 0) + 1

    def seal(equity):
        nonlocal day0, week0
        day0, week0 = sealed(day0, equity, risk_wall.DAY_LOSS_LOCK), sealed(week0, equity, risk_wall.WEEK_LOSS_LOCK)

    def close(pos, raw, t, why):
        nonlocal cash
        tr, s, _, raw_in = pos
        c = data[s.sym]
        tr.exit_t, tr.why = t, why
        settle(tr, raw_in, raw, s.slip * slip_x, c.ft, c.fr)
        tr.pnl = tr.net * tr.notional
        cash += tr.pnl
        done.append(tr)

    def equity_at(price: str, t: int) -> float:
        total = cash
        for tr, s, _, _ in live:
            c = data[s.sym]
            k = c.index(t)
            total += floating(tr, getattr(c, price)[k] if k >= 0 else c.c[-1])
        return total

    while live or qi < len(hours):
        if not live:
            T = hours[qi]
        # 0) ตีมูลค่าพอร์ตที่ราคาเปิด แล้วเริ่มวัน/สัปดาห์ใหม่ถ้าถึงเวลา
        equity = equity_at("o", T)
        if T // DAY != day:
            day, day0 = T // DAY, equity
        if week_of(T) != week:
            week, week0 = week_of(T), equity
        seal(equity)

        # 1) ปิดไม้ที่ครบเวลา หรือราคาเปิดกระโดดเลยจุดตัดไปแล้ว ณ ราคาเปิดของชั่วโมงนี้
        keep = []
        for pos in live:
            s, c, k = pos[1], data[pos[1].sym], data[pos[1].sym].index(T)
            if k < 0:
                close(pos, c.c[-1], T, "ข้อมูลหมด")
            elif k >= pos[2]:
                close(pos, c.o[k], T, "ครบเวลา")
            elif (c.o[k] - s.stop) * s.d <= 0:
                close(pos, c.o[k], T, "ตัดขาดทุน")
            else:
                keep.append(pos)
        live = keep

        # 2) เปิดไม้ใหม่ (เหรียญหนาแน่นกว่าได้ก่อน) ทุกไม้ผ่านกำแพงความเสี่ยง
        while qi < len(hours) and hours[qi] <= T:
            for s in sorted(queue[hours[qi]], key=lambda q: (q.rank, q.strategy, q.sym)):
                c, e = data[s.sym], s.i + 1 + delay
                if e >= len(c) or not c.ok[e]:
                    continue
                if any(p[1].strategy == s.strategy and p[1].sym == s.sym for p in live):
                    refuse("ถือเหรียญนี้อยู่แล้ว")
                    continue
                o, slip = c.o[e], s.slip * slip_x
                if (o - s.stop) * s.d <= 0:
                    refuse("ราคาเลยจุดตัดไปแล้ว")
                    continue
                order = risk_wall.Order(s.strategy, s.behavior, s.sym, s.d, o, s.stop, FEE + slip, s.risk,
                                        spread=1.0, spread_median=1.0)
                equity = equity_at("o", T)
                seal(equity)
                # peak = equity: แบบทดสอบไม่ใช้เบรก 5% (ดูคำอธิบายด้านบน) ข้ออื่นใช้ครบ
                acct = risk_wall.Account(equity, equity, day0, week0,
                                         tuple(risk_wall.OpenRisk(p[0].behavior, p[0].risk, p[0].notional) for p in live))
                v = risk_wall.check(order, acct)
                if not v.allowed:
                    for r in v.reasons:
                        refuse(r)
                    continue
                fill = o * (1 + s.d * slip)
                tr = Trade(s.strategy, s.behavior, s.sym, s.d, s.t, int(c.t[e]), fill, s.stop,
                           notional=v.qty * fill, risk=v.risk)
                live.append((tr, s, e + s.hold, o))
            qi += 1

        # 3) จุดตัดขาดทุนระหว่างชั่วโมง และตีมูลค่าพอร์ตที่ราคาปิด
        keep = []
        for pos in live:
            s, c = pos[1], data[pos[1].sym]
            k = c.index(T)
            px = stop_fill(s.d, s.stop, c.o[k], c.h[k], c.l[k]) if k >= 0 else None
            if px is not None:
                close(pos, px, T + HOUR, "ตัดขาดทุน")
            else:
                keep.append(pos)
        live = keep
        equity = equity_at("c", T)
        peak = max(peak, equity)
        if brake is None and risk_wall.must_stop(equity, peak):
            brake = T
        times.append(T + HOUR)
        curve.append(equity)
        T += HOUR

    return Result(done, np.array(times, np.int64), np.array(curve), start, refused, brake)


def stats(r: Result) -> dict:
    """สรุปผลของพอร์ต"""
    p = np.array([t.pnl for t in r.trades])
    if not len(p):
        return {"trades": 0, "pf": 0.0, "net_pct": 0.0, "mdd": 0.0, "win": 0.0, "avg_net": 0.0, "avg_r": 0.0}
    wins, losses = p[p > 0].sum(), -p[p < 0].sum()
    eq = np.concatenate([[r.start], r.equity])
    peak = np.maximum.accumulate(eq)
    return {
        "trades": len(p),
        "pf": float(wins / losses) if losses > 0 else float("inf"),
        "net_pct": float(p.sum() / r.start),
        "mdd": float((1 - eq / peak).max()),
        "win": float((p > 0).mean()),
        "avg_net": float(np.mean([t.net for t in r.trades])),
        "avg_r": float(np.mean([t.pnl / (t.risk * r.start) if t.risk else 0 for t in r.trades])),
    }
