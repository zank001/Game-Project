"""ด่าน 3: ห้องแล็บ ล็อกกฎ แล้วให้กลยุทธ์สู้กับฝาแฝดปลอม (ใช้ข้อมูลห้องวิจัยเท่านั้น)

  python lab/lab.py lock <id>     ตรึงกฎ: ตั้งค่าได้ไม่เกิน 3 ตัว และสัญญาณต้องตรงกับที่ผ่าน napkin test
  python lab/lab.py test <id>     เทียบกับฝาแฝดและ BTC

ฝาแฝดปลอม = เทรดเดียวกันทุกอย่าง แต่เลื่อนเวลาเข้าไปก่อนหน้า 24 ชม. และหลัง 24 ชม. ทิ้งตัวที่ทับเหตุการณ์จริง
ถ้าวันปลอมได้ผลพอกัน แปลว่าเหตุการณ์ไม่ได้ทำให้ราคาขยับ เราแค่บังเอิญอยู่ถูกฝั่งของตลาด

ตัวก่อนมีข้อยกเว้น: ถ้ากฎเกิดจากราคาที่เพิ่งวิ่ง (เช่น "บวกเกิน 8% ใน 24 ชม. แล้วซื้อ") การเลื่อนไปก่อน 24 ชม. พอดี
คือการซื้อก่อนราคาวิ่งทุกครั้ง กำไรของมันมาจากการรู้อนาคต ไม่มีใครชนะได้ ส่วนกฎที่สวนทางจะชนะเสมอโดยไม่ต้องเก่ง
จึงเลื่อนถอยเป็นวันๆ จนไม้ปลอมปิดก่อนช่วงราคาที่สร้างสัญญาณ กฎที่ใช้นาฬิกาหรือปฏิทินยังเลื่อน 24 ชม. เท่าเดิม
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import ideas, passmarks, trials  # noqa: E402
from core.costs import FEE, STRESS, funding_paid, normal_slip  # noqa: E402
from core.settings import HOUR, iso, now_ms  # noqa: E402
from core.simulate import Signal, Trade, portfolio, run_trade  # noqa: E402
from lab import napkin, strategy  # noqa: E402
from lab.triggers import TRIGGERS  # noqa: E402
from lab.world import World  # noqa: E402
from risk.risk_wall import stop_flag_on  # noqa: E402

REPORT = ROOT / "reports" / "lab.md"


def twin(w: World, s: Signal, entry: float, shift: int, real: dict[str, np.ndarray]) -> Trade | None:
    """เทรดเดียวกันที่เลื่อนเวลา: ทิศเดิม เหรียญเดิม ระยะจุดตัดเท่าเดิม (เป็น %) ถือเท่าเดิม"""
    c, j = w.data[s.sym], s.i + shift
    if j < 0 or j + 1 + s.hold >= len(c) or not c.ok[j + 1]:
        return None
    if np.abs(real[s.sym] - j).min() < s.hold:           # ทับช่วงถือของเหตุการณ์จริงอีกครั้งหนึ่ง
        return None
    stop = c.o[j + 1] * (1 + (s.stop / entry - 1))
    return run_trade(c, Signal(s.strategy, s.behavior, s.sym, j, int(c.t[j]) + HOUR, s.d, stop, s.hold, s.slip, s.risk))


def same_window_btc(w: World, t: Trade) -> float | None:
    """ผลสุทธิของการเทรด BTC ทิศเดียวกัน เข้าและออกเวลาเดียวกันเป๊ะ"""
    b = w.data["BTCUSDT"]
    i, x = b.index(t.entry_t), b.index(t.exit_t)
    if t.sym == "BTCUSDT" or i < 0 or x < 0:
        return None
    slip = STRESS * normal_slip(w.usd("BTCUSDT")[max(0, i - 1)])
    ratio = b.o[x] * (1 - t.d * slip) / (b.o[i] * (1 + t.d * slip))
    return t.d * (ratio - 1) - FEE * (1 + ratio) - funding_paid(t.d, t.entry_t, t.exit_t, b.ft, b.fr)


def early_shift(look: int | None, hold: int) -> int | None:
    """ฝาแฝดตัวก่อนต้องถอยกี่ชั่วโมง ถึงจะปิดไม้ก่อนช่วงราคาที่สร้างสัญญาณ (เป็นวันเต็ม เพื่อให้ตรงชั่วโมงเดิมของวัน)"""
    day = passmarks.TWIN_SHIFT_H
    return None if look is None else math.ceil((look + hold) / day) * day


def compare(w: World, signals: list[Signal], look: int | None) -> dict:
    """เทรดจริง (ผ่านกำแพงความเสี่ยงแล้ว) เทียบกับฝาแฝดและ BTC ทีละคู่ look = กฎมองราคาย้อนหลังกี่ชั่วโมง (strategy.memory)"""
    r = portfolio(signals, w.data)
    by_key = {(s.sym, s.t): s for s in signals}
    real: dict[str, list[int]] = {}
    for s in signals:
        real.setdefault(s.sym, []).append(s.i)
    real = {k: np.array(v) for k, v in real.items()}
    net = np.array([t.net for t in r.trades])
    out = {"trades": len(net), "average": float(net.mean()) if len(net) else 0.0, "pairs": {}}
    early, late = early_shift(look, max((s.hold for s in signals), default=1)), passmarks.TWIN_SHIFT_H
    rivals = {f"ฝาแฝดก่อน {early} ชม." if early else "ฝาแฝดก่อน": [], f"ฝาแฝดหลัง {late} ชม.": [], "BTC ช่วงเดียวกัน": []}
    for t in r.trades:
        s = by_key[t.sym, t.signal_t]
        raw = w.data[s.sym].o[s.i + 1]
        a, b = (twin(w, s, raw, k, real) if k else None for k in (-(early or 0), late))
        for name, v in zip(rivals, (a and a.net, b and b.net, same_window_btc(w, t))):
            if v is not None:
                rivals[name].append((t.net, v))
    if all(t.sym == "BTCUSDT" for t in r.trades):                # ไม้ BTC ล้วน เทียบกับตัวเองไม่มีความหมาย
        rivals.popitem()
    for name, rows in rivals.items():
        x = np.array(rows).reshape(-1, 2)
        out["pairs"][name] = {"n": len(x), "real": float(x[:, 0].mean()) if len(x) else 0.0,
                              "rival": float(x[:, 1].mean()) if len(x) else 0.0}
    return out


def verdict(r: dict) -> list[str]:
    fails = []
    if r["average"] <= 0:
        fails.append(f"ค่าเฉลี่ยหลังหักต้นทุน {r['average']:+.3%} ไม่เป็นบวก")
    for name, p in r["pairs"].items():
        if p["n"] < passmarks.TWIN_PAIRS:
            fails.append(f"ขาดข้อมูล: {name} มีแค่ {p['n']} คู่ ต้อง {passmarks.TWIN_PAIRS}")
        elif p["real"] <= p["rival"]:
            fails.append(f"แพ้{name} ({p['real']:+.3%} ต่อ {p['rival']:+.3%} จาก {p['n']} คู่)")
    return fails


def cmd_lock(idea_id: str, w: World | None = None) -> None:
    if not ideas.find(idea_id, ideas.SURVIVORS):
        raise SystemExit(f"{idea_id} ไม่ได้อยู่ใน ideas/survivors.md")
    mod = strategy.load(idea_id)
    trig = TRIGGERS[idea_id]
    w = w or World()
    for sym, c in w.data.items():
        d, _ = mod.signals(c)
        if not np.array_equal(d != 0, trig.find(c) != 0) or not np.array_equal(d, trig.find(c)):
            raise SystemExit(f"สัญญาณของกลยุทธ์ไม่ตรงกับที่ผ่าน napkin test (เหรียญ {sym}) ห้ามล็อก")
    if (mod.UNIVERSE, mod.HOLD) != (trig.universe, trig.hold):
        raise SystemExit("กลุ่มเหรียญหรือเวลาถือไม่ตรงกับที่ผ่าน napkin test ห้ามล็อก")
    if [(r["t"], r["sym"], r["d"]) for r in napkin.run(w, idea_id)["rows"]] != napkin.published(idea_id):
        raise SystemExit("ตัวหาเหตุการณ์ใน lab/triggers.py ถูกแก้หลัง napkin test (20 เหตุการณ์ไม่ตรงกับที่จดไว้) ห้ามล็อก")
    print(f"ล็อก {idea_id} แล้ว ลายนิ้วมือ {strategy.lock(idea_id)} ตั้งค่า {mod.SETTINGS}")


def cmd_test(idea_id: str, w: World | None = None) -> bool:
    card = ideas.find(idea_id, ideas.SURVIVORS)
    if not card:
        raise SystemExit(f"{idea_id} ไม่ได้อยู่ใน ideas/survivors.md")
    if trials.last(idea_id, "twins"):
        raise SystemExit(f"{idea_id} ทดสอบในห้องแล็บไปแล้ว")
    mod = strategy.verify(idea_id)
    w = w or World()
    sig = strategy.all_signals(w, mod)
    leak = strategy.leaks(w, mod, sig)
    look = strategy.memory(w, mod, sig)
    r = compare(w, sig, look)
    fails = ([f"แอบดูอนาคต: {leak[0]}"] if leak else []) + verdict(r)
    ok = not fails
    detail = {"average": round(r["average"], 6), "leaks": len(leak), "looks_back_h": look,
              **{k: {"n": p["n"], "real": round(p["real"], 6), "rival": round(p["rival"], 6)} for k, p in r["pairs"].items()}}
    trials.log(idea_id, mod.BEHAVIOR, "twins", "research", "ผ่าน" if ok else "ตก", r["trades"], detail, mod.SETTINGS, strategy.fingerprint(idea_id))
    rows = [f"\n## {idea_id}: {'ผ่าน' if ok else 'ตก'} ({iso(now_ms())} UTC)\n",
            f"{r['trades']} ไม้ เฉลี่ยหลังหักต้นทุน {r['average']:+.3%} ต่อไม้ · ตรวจแอบดูอนาคต {'ไม่พบ' if not leak else 'พบ'}"
            f" · กฎนี้{'มองราคาเก่ากว่า 30 วัน จึงไม่มีฝาแฝดก่อน' if look is None else f'ดูราคาย้อนหลังราว {look} ชม.' if look else 'ไม่ได้ดูราคา'}",
            *([f"ตกเพราะ: {'; '.join(fails)}"] if fails else []),
            "", "| คู่แข่ง | จำนวนคู่ | เทรดจริง | คู่แข่ง |", "|---|---|---|---|",
            *(f"| {k} | {p['n']} | {p['real']:+.3%} | {p['rival']:+.3%} |" for k, p in r["pairs"].items())]
    head = "" if REPORT.exists() else "# ห้องแล็บ: กลยุทธ์จริงเทียบฝาแฝดปลอม\n"
    with REPORT.open("a", encoding="utf-8") as f:
        f.write(head + "\n".join(rows) + "\n")
    print("\n".join(rows[1:]))
    if ok:
        card.fields["status"] = "ผ่านห้องแล็บ"
        ideas.add(ideas.SURVIVORS, card)
    else:
        ideas.bury(card, "ห้องแล็บ (ฝาแฝดปลอม)", "; ".join(fails), ideas.SURVIVORS)
    return ok


if __name__ == "__main__":
    if stop_flag_on(ROOT):
        raise SystemExit("มี STOP.flag หยุดงานวิจัยทั้งหมด")
    if len(sys.argv) < 3 or sys.argv[1] not in ("lock", "test"):
        raise SystemExit(__doc__)
    world = World()
    for k in sys.argv[2:]:
        (cmd_lock if sys.argv[1] == "lock" else cmd_test)(k, world)
