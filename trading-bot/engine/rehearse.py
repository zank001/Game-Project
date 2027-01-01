"""ซ้อมใหญ่: ให้เครื่องเทรดตัวจริงเดินบนราคาจริงในอดีต ดับเครื่องแล้วเปิดใหม่เป็นระยะ แล้วเทียบกับ backtest ทุกไม้

  python engine/rehearse.py crowd-crack 2021-01-20 2021-04-20

ใช้สมุดบัญชีชั่วคราว ไม่แตะ state/ ของจริง ใช้กลยุทธ์ที่ตายแล้วก็ได้ เพราะซ้อมนี้วัดว่าเครื่องทำงานถูก ไม่ได้วัดว่ากลยุทธ์ดี
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import passmarks  # noqa: E402
from core.settings import DAY, HOUR, iso  # noqa: E402
from core.simulate import portfolio  # noqa: E402
from engine import paper_engine  # noqa: E402
from engine.feed import ReplayFeed  # noqa: E402
from engine.ledger import Ledger  # noqa: E402
from lab import strategy  # noqa: E402

RESTART_EVERY = 37                  # ดับเครื่องทุกกี่ชั่วโมง
WARM_H = 30                         # เก็บสเปรดก่อนเริ่มเทรด


def rehearse(w, idea_id: str, start: int, end: int) -> dict:
    """คืนผลเทียบทุกไม้ระหว่างเครื่องเทรดกับ backtest ในช่วงเวลาเดียวกัน"""
    mod, feed, boots = strategy.verify(idea_id), ReplayFeed(w, start - WARM_H * HOUR), 0
    every, passmarks.REVIEW_EVERY = passmarks.REVIEW_EVERY, 10**9          # backtest ไม่มีการพักกลยุทธ์ จึงปิดไว้ระหว่างซ้อม
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root, eng = Path(tmp), None
            while feed.t <= end + DAY:
                if eng is None or (feed.t // HOUR) % RESTART_EVERY == 0:
                    if eng is not None:
                        eng.led.db.close()
                    eng = paper_engine.Engine(feed, Ledger(root / "state" / "paper.db", 10_000), lambda: {idea_id: mod} if feed.t >= start else {}, root)
                    boots += 1
                eng.step()
                feed.t += HOUR
            got = {(r["sym"], r["signal_t"]): dict(r) for r in eng.led.rows("status='closed'")}
            fills = eng.led.db.execute("SELECT MAX(n) FROM (SELECT COUNT(*) n FROM fills GROUP BY order_id, side)").fetchone()[0]
            cash, braked = eng.led.get("cash"), paper_engine.risk_wall.stop_flag_on(root)
            eng.led.db.close()
    finally:
        passmarks.REVIEW_EVERY = every
    test = portfolio([s for s in strategy.all_signals(w, mod, since=start) if s.t <= end], w.data, slip_x=1)
    stop = test.brake_date or 1 << 62
    want = {(t.sym, t.signal_t): t for t in test.trades if t.signal_t < stop}
    got = {k: r for k, r in got.items() if k[1] < stop and k[1] <= end}
    same = [k for k in want if k in got and (got[k]["entry_t"], got[k]["exit_t"], got[k]["why"]) == (want[k].entry_t, want[k].exit_t, want[k].why)
            and abs(got[k]["net"] - want[k].net) < 1e-9]
    return {"backtest": len(want), "engine": len(got), "same": len(same), "boots": boots, "max_fills_per_side": fills, "cash": cash,
            "braked": braked, "backtest_brake": test.brake_date, "different": sorted(set(want) ^ set(got)) + [k for k in want if k in got and k not in same]}


def main(idea_id: str, a: str, b: str) -> bool:
    from lab.world import World
    start, end = (int(datetime.fromisoformat(x).replace(tzinfo=timezone.utc).timestamp() * 1000) for x in (a, b))
    r = rehearse(World(), idea_id, start, end)
    print(f"ซ้อม {idea_id} {a} ถึง {b} เปิดเครื่องใหม่ {r['boots']} ครั้ง\n"
          f"ไม้ใน backtest {r['backtest']} ไม้ในเครื่องเทรด {r['engine']} ตรงกันทุกอย่าง {r['same']}\n"
          f"เติมซ้ำมากสุดต่อขา {r['max_fills_per_side']} (ต้องเป็น 1) เงินปลายทาง {r['cash']:,.2f} USDT"
          + (f"\nเบรก 5% ทำงาน ตรงกับที่ backtest บอก {iso(r['backtest_brake'])}" if r["braked"] and r["backtest_brake"] else ""))
    for sym, t in r["different"][:10]:
        print("  ไม่ตรง", sym, iso(t))
    return not r["different"] and r["max_fills_per_side"] in (None, 1)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    raise SystemExit(0 if main(*sys.argv[1:]) else 1)
