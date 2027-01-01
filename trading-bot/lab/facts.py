"""ข้อเท็จจริงของแต่ละไอเดียก่อนให้คะแนน: เกิดกี่ครั้ง และราคาแกว่งพอจ่ายค่าธรรมเนียมไหม

จงใจไม่แสดงทิศหรือกำไรขาดทุน เพื่อไม่ให้ใครเห็นผลก่อนให้คะแนน
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.costs import round_trip  # noqa: E402
from core.settings import DAY  # noqa: E402
from lab.triggers import TRIGGERS, Trigger  # noqa: E402
from lab.world import World  # noqa: E402


def events_of(w: World, trig: Trigger) -> list[tuple[int, int, str, int, int]]:
    """ทุกเหตุการณ์ในห้องวิจัย: (เวลาที่รู้, อันดับความหนาแน่น, เหรียญ, แท่ง, ทิศ) เรียงตามเวลา"""
    out = []
    for sym, c in w.data.items():
        ok = w.allowed(trig.universe, c)
        if not ok.any():
            continue
        d = trig.find(c)
        for i in np.flatnonzero((d != 0) & ok):
            e = i + 1
            if e + trig.hold < len(c) and c.ok[e]:
                t = int(c.t[i]) + 3_600_000
                out.append((t, w.rank(int(c.t[i]), sym), sym, int(i), int(d[i])))
    out.sort()
    return out


def facts(w: World, idea: str) -> dict:
    trig = TRIGGERS[idea]
    ev = events_of(w, trig)
    if not ev:
        return {"events": 0, "days": 0, "typical_move": 0.0, "cost": 0.0, "ratio": 0.0}
    moves, costs = [], []
    for _, _, sym, i, _ in ev:
        c = w.data[sym]
        moves.append(abs(c.o[i + 1 + trig.hold] / c.o[i + 1] - 1))
        costs.append(round_trip(w.usd(sym)[i]))
    return {"events": len(ev), "days": len({t // DAY for t, *_ in ev}), "typical_move": float(np.median(moves)),
            "cost": float(np.median(costs)), "ratio": float(np.median(np.array(moves) / np.array(costs))),
            "per_year": {y: sum(1 for t, *_ in ev if t // (365.25 * DAY) + 1970 == y) for y in range(2020, 2026)}}


def history_points(days: int) -> int:
    return 0 if days < 20 else 1 if days < 60 else 2 if days < 200 else 3


def room_points(ratio: float) -> int:
    return 0 if ratio < 2 else 1 if ratio < 5 else 2 if ratio < 10 else 3


if __name__ == "__main__":
    w = World()
    print(f"{'ไอเดีย':15} {'เหตุการณ์':>9} {'วันที่ต่างกัน':>10} {'แกว่งทั่วไป':>10} {'ต้นทุน':>7} {'เท่า':>5}  ประวัติ/ที่ว่าง  ต่อปี")
    for k in sys.argv[1:] or TRIGGERS:
        f = facts(w, k)
        print(f"{k:15} {f['events']:9,} {f['days']:10,} {f['typical_move']:10.2%} {f['cost']:7.2%} {f['ratio']:5.1f}"
              f"  {history_points(f['days'])}/{room_points(f['ratio'])}  {list(f.get('per_year', {}).values())}")
