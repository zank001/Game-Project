"""วัดความเข้มของด่าน: ส่งไอเดียปลอมที่ "รู้คำตอบอยู่แล้ว" เข้าไป แล้วดูว่าด่านคัดถูกไหม (ใช้ราคาจริงในห้องวิจัยเท่านั้น)

  python lab/calibrate.py [จำนวนไอเดียต่อระดับ]

ไอเดียปลอมมีสามแบบ ทุกแบบรู้ล่วงหน้าว่าถูกทางกี่เปอร์เซ็นต์
  เวลาสุ่ม        จังหวะสุ่มบนราคาจริง แล้วเลือกทิศให้ถูกตามอัตราที่กำหนด เหมือนไอเดียที่ใช้นาฬิกาหรือปฏิทิน
  ตามราคาที่วิ่ง    เหรียญวิ่งแรงใน 24 ชม. แล้วตามทิศนั้น เหตุการณ์จริงทุกครั้ง ตัดทิ้งแบบสุ่มจนเหลืออัตราถูกตามที่กำหนด
  สวนราคาที่วิ่ง    เหมือนกันแต่เดินสวนทาง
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
SIZES = (0.06, 0.08, 0.10, 0.15)              # วิ่งเท่านี้ใน 24 ชม. ถึงนับว่าเกิดเหตุการณ์
KINDS = {"เวลาสุ่ม": 0, "ตามราคาที่วิ่ง": 1, "สวนราคาที่วิ่ง": -1}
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


def runner(size: float, way: int):
    """กฎจริงที่อยู่ข้างใต้ไอเดียปลอมแบบราคาวิ่ง: แท่งแรกที่ราคาขยับเกิน size ใน 24 ชม. ตามทิศ (+1) หรือสวนทาง (-1)"""
    def signals(c):
        normal = ta.atr(c.h, c.l, c.c)
        past = np.nan_to_num(c.c / ta.shift(c.c, 24) - 1)
        on = np.abs(past) >= size
        on[1:] &= ~on[:-1]
        d = np.where(on & np.isfinite(normal), np.sign(past) * way, 0).astype(np.int8)
        return d, c.c - d * 4 * normal
    return signals


def jump(seed: int, right: float, way: int) -> SimpleNamespace:
    """ไอเดียปลอมที่เกิดจากราคา: เหตุการณ์จริงทุกครั้ง แต่ตัดทิ้งแบบสุ่มจนถูกทางตามอัตราที่กำหนด"""
    hold, rule = HOLDS[1:][seed % 4], runner(SIZES[seed // 4 % 4], way)
    plan: dict[str, tuple] = {}

    def signals(c):
        if c.sym not in plan:
            d, stop = rule(c)
            d[-(hold + 2):] = 0
            n, ahead = len(c) - hold - 1, np.zeros(len(c))
            ahead[:n] = c.o[1 + hold:1 + hold + n] / c.o[1:1 + n] - 1
            good = ahead * d > 0
            g, b = max(1, (good & (d != 0)).sum()), max(1, (~good & (d != 0)).sum())
            keep = np.where(good, right / (1 - right) * b / g, (1 - right) / right * g / b)      # ฝั่งที่เกินถูกตัด อีกฝั่งอยู่ครบ
            r = np.random.default_rng([seed, 9, sum(map(ord, c.sym)) * 7919 + len(c.sym)])
            plan[c.sym] = np.where(r.random(len(c)) < keep, d, 0).astype(np.int8), stop
        return plan[c.sym]
    return SimpleNamespace(ID=f"jump-{seed}", BEHAVIOR="fake", UNIVERSE="liquid", HOLD=hold, RISK=passmarks.RISK_PER_TRADE, SETTINGS={}, signals=signals,
                           rule=SimpleNamespace(signals=rule))


def trial(job: tuple[str, int, float]) -> dict:
    kind, seed, right = job
    mod = jump(seed, right, KINDS[kind]) if KINDS[kind] else fake(W, seed, right)
    quick = napkin.run(W, mod.ID, Trigger(lambda c: mod.signals(c)[0], mod.UNIVERSE, mod.HOLD))
    sig = strategy.all_signals(W, mod)
    look = strategy.memory(W, mod.rule, sig) if KINDS[kind] else 0          # วัดจากกฎจริงข้างใต้ เหมือนที่ห้องแล็บวัดกลยุทธ์จริง
    twins = lab.verdict(lab.compare(W, sig, look))
    fails, s = research_gate(portfolio(sig, W.data))
    return {"kind": kind, "right": right, "look": look, "napkin": not quick["fails"], "twins": not twins, "research": not fails, "trades": s["trades"], "avg": s["avg_net"]}


def load() -> None:
    global W
    if W is None:
        W = World()
        for sym in W.data:
            W.usd(sym)


def main(n: int) -> None:
    load()
    jobs = [(kind, k, r) for kind, way in KINDS.items() for r in LEVELS                     # ระดับเดาสุ่มสำคัญสุด จึงลองเป็นสี่เท่า
            for k in range((n // 2 if way else n) * (1 if r > 0.5 else 4))]
    with ProcessPoolExecutor(3, initializer=load) as ex:
        got = list(ex.map(trial, jobs, chunksize=2))
    gates = ("napkin", "twins", "research")

    def row(name: str, g: list[dict]) -> str:
        cells = [f"{np.mean([x[k] for x in g]):.0%}" for k in gates] + [f"**{np.mean([all(x[k] for k in gates) for x in g]):.0%}**"]
        return f"| {name} | {len(g)} | {np.mean([x['avg'] for x in g]):+.2%} | " + " | ".join(cells) + " |"

    head = "| {} | จำนวนไอเดีย | กำไรเฉลี่ยต่อไม้หลังต้นทุน | ผ่าน napkin | ผ่านฝาแฝด | ผ่านวิจัย | ผ่านครบสามด่าน |"
    line = "|---|---|---|---|---|---|---|"
    out = ["# ด่านเข้มแค่ไหน: ทดสอบด้วยไอเดียปลอมที่รู้คำตอบ", "",
           "ไอเดียปลอมทุกตัวเทรดบนราคาจริงของห้องวิจัย หักต้นทุนเต็ม ผ่านกำแพงความเสี่ยงเดียวกับของจริง",
           "ไม่ได้วัดข้อสอบซ่อน เพราะต้องเปิดข้อมูลที่ซ่อนไว้", ""]
    for kind in KINDS:
        mine = [x for x in got if x["kind"] == kind]
        out += [f"## ไอเดียแบบ{kind}: ค่ากลาง {int(np.median([x['trades'] for x in mine])):,} ไม้ต่อไอเดีย", "", head.format("ทายทิศถูก"), line]
        out += [row(f"{r:.0%}" + (" (เดาสุ่ม)" if r == 0.5 else ""), [x for x in mine if x["right"] == r]) for r in LEVELS] + [""]
    out += ["## แยกตามกำไรที่ไอเดียปลอมทำได้บนราคาชุดนี้", "",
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
