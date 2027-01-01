"""วัดความเข้มของด่าน: ส่งไอเดียปลอมที่ "รู้คำตอบอยู่แล้ว" เข้าไป แล้วดูว่าด่านคัดถูกไหม (ใช้ราคาจริงในห้องวิจัยเท่านั้น)

  python lab/calibrate.py [จำนวนไอเดียต่อระดับ]

ไอเดียปลอมหนึ่งตัว = จังหวะสุ่มบนราคาจริง แล้วเลือกทิศให้ถูกตามอัตราที่กำหนด
  ถูก 50%   = เดาสุ่ม ไม่มีอะไรดีเลย ด่านที่ดีต้องให้ตกเกือบหมด
  ถูก 60%+  = มีของจริง ด่านที่ดีต้องให้ผ่าน ถ้าตกหมดแปลว่าด่านโหดเกินไป
ไม่ใช่ไอเดียจริง จึงไม่จดใน reports/trials.csv และไม่มีทางไปถึง reports/winners.csv
"""
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backtest.backtest import research_gate  # noqa: E402
from core import passmarks, ta  # noqa: E402
from core.simulate import portfolio  # noqa: E402
from lab import lab, napkin, strategy  # noqa: E402
from lab.triggers import Trigger  # noqa: E402
from lab.world import World  # noqa: E402

REPORT = ROOT / "reports" / "calibration.md"
LEVELS = (0.50, 0.55, 0.60, 0.65, 0.70)       # โอกาสที่ทิศถูก
HOLDS = (4, 8, 12, 16, 24)
STEP = 16                                     # ให้เหตุการณ์ของเหรียญเดียวกันห่างกันพอควร
W: World | None = None


def fake(w: World, seed: int, right: float) -> SimpleNamespace:
    """ไอเดียปลอม: ตลาดมี "ชั่วโมงที่เกิดเรื่อง" ร่วมกัน เหรียญส่วนหนึ่งโดนพร้อมกัน เหมือนเหตุการณ์จริงที่มักเกิดเป็นกลุ่ม"""
    rng = np.random.default_rng([seed, int(right * 100)])
    hold, busy, share, side = int(rng.choice(HOLDS)), rng.uniform(0.004, 0.02), rng.uniform(0.1, 0.5), rng.choice([-1, 0, 1])
    first = min(int(c.t[0]) for c in w.data.values())
    hours = rng.random(60_000) < busy
    plan: dict[str, np.ndarray] = {}

    def signals(c):
        if c.sym not in plan:
            r = np.random.default_rng([seed, sum(map(ord, c.sym)) * 7919 + len(c.sym)])
            k = (c.t - first) // 3_600_000
            on = hours[k] & (r.random(len(c)) < share)
            on[-(hold + 2):] = False
            ahead = np.zeros(len(c))
            n = len(c) - hold - 1
            ahead[:n] = c.o[1 + hold:1 + hold + n] / c.o[1:1 + n] - 1                # คำตอบในอนาคต รู้ได้เพราะเป็นไอเดียปลอม
            true = np.where(ahead >= 0, 1, -1)
            d = np.where(r.random(len(c)) < right, true, -true)
            if side:                                                                 # ไอเดียที่ซื้อหรือขายอย่างเดียว
                on &= d == side
            plan[c.sym] = np.where(on, d, 0).astype(np.int8)
        normal = ta.atr(c.h, c.l, c.c)
        return plan[c.sym], c.c - plan[c.sym] * 4 * normal
    return SimpleNamespace(ID=f"fake-{seed}", BEHAVIOR="fake", UNIVERSE="liquid", HOLD=hold, RISK=passmarks.RISK_PER_TRADE, SETTINGS={}, signals=signals)


def trial(job: tuple[int, float]) -> dict:
    seed, right = job
    mod = fake(W, seed, right)
    quick = napkin.run(W, mod.ID, Trigger(lambda c: mod.signals(c)[0], mod.UNIVERSE, mod.HOLD))
    sig = strategy.all_signals(W, mod)
    twins = lab.verdict(lab.compare(W, sig))
    fails, s = research_gate(portfolio(sig, W.data))
    return {"right": right, "napkin": not quick["fails"], "twins": not twins, "research": not fails, "trades": s["trades"], "avg": s["avg_net"]}


def load() -> None:
    global W
    if W is None:
        W = World()
        for sym in W.data:
            W.usd(sym)


def main(n: int) -> None:
    load()
    jobs = [(k, r) for r in LEVELS for k in range(n if r > 0.5 else 4 * n)]           # ระดับเดาสุ่มสำคัญสุด จึงลองเป็นสี่เท่า
    with ProcessPoolExecutor(4, initializer=load) as ex:
        got = list(ex.map(trial, jobs, chunksize=2))
    gates = ("napkin", "twins", "research")

    def row(name: str, g: list[dict]) -> str:
        cells = [f"{np.mean([x[k] for x in g]):.0%}" for k in gates] + [f"**{np.mean([all(x[k] for k in gates) for x in g]):.0%}**"]
        return f"| {name} | {len(g)} | {np.mean([x['avg'] for x in g]):+.2%} | " + " | ".join(cells) + " |"

    head = "| {} | จำนวนไอเดีย | กำไรเฉลี่ยต่อไม้หลังต้นทุน | ผ่าน napkin | ผ่านฝาแฝด | ผ่านวิจัย | ผ่านครบสามด่าน |"
    line = "|---|---|---|---|---|---|---|"
    out = ["# ด่านเข้มแค่ไหน: ทดสอบด้วยไอเดียปลอมที่รู้คำตอบ", "",
           "ไอเดียปลอมทุกตัวใช้จังหวะสุ่มบนราคาจริงของห้องวิจัย หักต้นทุนเต็ม ผ่านกำแพงความเสี่ยงเดียวกับของจริง",
           f"ค่ากลาง {int(np.median([x['trades'] for x in got]))} ไม้ต่อไอเดีย ไม่ได้วัดข้อสอบซ่อน เพราะต้องเปิดข้อมูลที่ซ่อนไว้", "",
           "## แยกตามโอกาสที่ทายทิศถูก", "", head.format("ทายทิศถูก"), line]
    out += [row(f"{r:.0%}" + (" (เดาสุ่ม)" if r == 0.5 else ""), [x for x in got if x["right"] == r]) for r in LEVELS]
    out += ["", "## แยกตามกำไรที่ไอเดียปลอมทำได้บนราคาชุดนี้", "",
            "กลุ่มขาดทุนตกทุกตัวอยู่แล้วโดยกติกา เพราะด่านวิจัยดูกำไรจากราคาชุดเดียวกัน จึงไม่ใช่หลักฐานว่าด่านแม่น ให้ดูแถวเดาสุ่มข้างบนแทน", "",
            head.format("กำไรต่อไม้"), line]
    for name, lo, hi in (("ขาดทุน", -9, 0), ("0 ถึง 0.25%", 0, 0.0025), ("0.25 ถึง 0.5%", 0.0025, 0.005), ("0.5 ถึง 1%", 0.005, 0.01), ("เกิน 1%", 0.01, 9)):
        if g := [x for x in got if lo <= x["avg"] < hi]:
            out.append(row(name, g))
    out.append("")
    REPORT.write_text("\n".join(out), encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 50)
