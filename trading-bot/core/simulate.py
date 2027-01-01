"""ตัวจำลองเทรด: กติกาเดียวกันทั้งทดสอบย้อนหลังและบอทเงินจำลองตัวจริง

ลำดับเวลา (ไม่มีทางรู้อนาคต)
  แท่ง i ปิด -> คำนวณสัญญาณ -> เข้าที่ราคาเปิดของแท่ง i+1 -> ถือไม่เกิน hold ชั่วโมง
  ระหว่างทางถ้าราคาแตะจุดตัดขาดทุน ออกที่จุดนั้น ถ้าเปิดแท่งกระโดดข้ามไปแล้ว ออกที่ราคาเปิด (แย่กว่า)
"""
from __future__ import annotations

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
    x = min(e + s.hold, len(c) - 1)
    raw, tr.exit_t, tr.why = (c.o[x], int(c.t[x]), "ครบเวลา") if e + s.hold < len(c) else (c.c[-1], int(c.t[-1]) + HOUR, "ข้อมูลหมด")
    for k in range(e, x):
        px = stop_fill(s.d, s.stop, c.o[k], c.h[k], c.l[k])
        if px is not None:
            raw, tr.exit_t, tr.why = px, int(c.t[k]) + HOUR, "ตัดขาดทุน"
            break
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


def portfolio(signals: list[Signal], data: dict[str, Candles], start: float = 10_000.0,
              slip_x: float = STRESS, delay: int = 0) -> Result:
    """จำลองทั้งพอร์ตตามเวลาจริง ทุกไม้ต้องผ่าน risk_wall.check เหมือนบอทตัวจริง

    STOP.flag ที่ -5% ไม่ถูกใช้ในแบบทดสอบ (ไม่งั้นการทดสอบจะหยุดกลางทาง) แต่จดวันที่ไว้ให้เห็น
    """
    queue: dict[int, list[Signal]] = {}
    for s in signals:
        queue.setdefault(s.t + delay * HOUR, []).append(s)
    hours = sorted(queue)
    cash, equity, peak = start, start, start
    day, week, day0, week0 = None, None, start, start
    live: list[tuple[Trade, Signal, int, float]] = []     # (ไม้, สัญญาณ, แท่งที่ต้องปิด, ราคาเข้าดิบ)
    done: list[Trade] = []
    times, curve, refused, brake = [], [], {}, None
    qi, T = 0, hours[0] if hours else 0

    def close(pos, raw, t, why):
        nonlocal cash
        tr, s, _, raw_in = pos
        c = data[s.sym]
        tr.exit_t, tr.why = t, why
        settle(tr, raw_in, raw, s.slip * slip_x, c.ft, c.fr)
        tr.pnl = tr.net * tr.notional
        cash += tr.pnl
        done.append(tr)

    while live or qi < len(hours):
        if not live:
            T = hours[qi]
        d = T // DAY
        if d != day:
            day, day0 = d, equity
        w = (d + 3) // 7                                  # สัปดาห์เริ่มวันจันทร์ UTC
        if w != week:
            week, week0 = w, equity

        # 1) ปิดไม้ที่ครบเวลา ณ ราคาเปิดของชั่วโมงนี้
        keep = []
        for pos in live:
            c, x = data[pos[1].sym], pos[2]
            if x < len(c) and c.t[x] <= T:
                close(pos, c.o[x], T, "ครบเวลา")
            elif T > c.t[-1]:
                close(pos, c.c[-1], T, "ข้อมูลหมด")
            else:
                keep.append(pos)
        live = keep

        # 2) เปิดไม้ใหม่ (เหรียญหนาแน่นกว่าได้ก่อน) ทุกไม้ผ่านกำแพงความเสี่ยง
        while qi < len(hours) and hours[qi] <= T:
            for s in sorted(queue[hours[qi]], key=lambda q: q.rank):
                c, e = data[s.sym], s.i + 1 + delay
                if e >= len(c) or not c.ok[e]:
                    continue
                if any(p[1].strategy == s.strategy and p[1].sym == s.sym for p in live):
                    refused["ถือเหรียญนี้อยู่แล้ว"] = refused.get("ถือเหรียญนี้อยู่แล้ว", 0) + 1
                    continue
                o, slip = c.o[e], s.slip * slip_x
                if (o - s.stop) * s.d <= 0:
                    refused["ราคาเลยจุดตัดไปแล้ว"] = refused.get("ราคาเลยจุดตัดไปแล้ว", 0) + 1
                    continue
                order = risk_wall.Order(s.strategy, s.behavior, s.sym, s.d, o * (1 + s.d * slip), s.stop,
                                        FEE + slip, s.risk, spread=1.0, spread_median=1.0)
                # peak = equity: แบบทดสอบไม่ใช้เบรก 5% (ดูคำอธิบายด้านบน) ข้ออื่นใช้ครบ
                acct = risk_wall.Account(equity, equity, day0, week0,
                                         tuple(risk_wall.OpenRisk(p[0].behavior, p[0].risk, p[0].notional) for p in live))
                v = risk_wall.check(order, acct)
                if not v.allowed:
                    for r in v.reasons:
                        refused[r] = refused.get(r, 0) + 1
                    continue
                tr = Trade(s.strategy, s.behavior, s.sym, s.d, s.t, int(c.t[e]), order.entry, s.stop,
                           notional=v.notional, risk=v.risk)
                live.append((tr, s, e + s.hold, o))
            qi += 1

        # 3) จุดตัดขาดทุนระหว่างชั่วโมง และตีมูลค่าพอร์ตที่ราคาปิด
        keep, floating = [], 0.0
        for pos in live:
            tr, s = pos[0], pos[1]
            c = data[s.sym]
            k = c.index(T)
            if k < 0:
                keep.append(pos)
                continue
            px = stop_fill(s.d, s.stop, c.o[k], c.h[k], c.l[k])
            if px is not None:
                close(pos, px, T + HOUR, "ตัดขาดทุน")
                continue
            floating += tr.notional * (s.d * (c.c[k] / tr.entry - 1) - FEE)
            keep.append(pos)
        live = keep
        equity = cash + floating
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
