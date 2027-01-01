"""ด่าน 2: napkin test เช็กเร็วก่อนลงแรงเขียนกลยุทธ์ ทดสอบได้ครั้งเดียวต่อไอเดีย

  เหตุการณ์  20 ครั้งล่าสุดในห้องวิจัย (วันละหนึ่ง เลือกเหรียญที่หนาแน่นสุดของวันนั้น)
  เทียบกับ   20 ช่วงธรรมดา: เหรียญเดียวกัน วันเดียวกันของสัปดาห์ ชั่วโมงเดียวกัน ห่างไม่เกิน 8 สัปดาห์ และไม่มีเหตุการณ์ใกล้ 48 ชม.
  ผ่านเมื่อ   ขยับถูกทาง >= 12 จาก 20, ค่ากลางหลังหักต้นทุนเป็นบวก และชนะช่วงธรรมดา

ด่านนี้หยาบโดยตั้งใจ: เหรียญโยนหัวก้อยถูก >= 12 จาก 20 ได้ราว 25% ของเวลา ด่านถัดไปถึงจะเข้ม

ก่อนดูผล โปรแกรมเช็กว่าไม่ใช่ไอเดียเดิมในชื่อใหม่ (เหตุการณ์เกิดที่เดียวกับไอเดียที่เคยเห็นผลแล้ว)
ไอเดียที่ต่อยอดจากตัวเก่า ต้องสอบกับเหตุการณ์ที่ตัวเก่าไม่เคยใช้ ถ้าเหลือไม่ถึง 20 ก็ตกเพราะขาดข้อมูล

ใช้:  python lab/napkin.py <id> [<id> ...]     หรือ --all
"""
from __future__ import annotations

import csv
import sys
import zlib
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import ideas, passmarks, trials  # noqa: E402
from core.costs import funding_paid, round_trip  # noqa: E402
from core.settings import DAY, HOUR, iso  # noqa: E402
from lab import strategy  # noqa: E402
from lab.facts import events_of  # noqa: E402
from lab.triggers import TRIGGERS, Trigger  # noqa: E402
from lab.world import World  # noqa: E402
from risk.risk_wall import stop_flag_on  # noqa: E402

REPORT = ROOT / "reports" / "napkin.md"
SEEN = ROOT / "reports" / "napkin_events.csv"       # ทุกเหตุการณ์ที่เคยเห็นผลแล้ว ใช้กันการทดสอบซ้ำกับเหตุการณ์เดิม
WEEK = 168


def outcome(w: World, sym: str, i: int, d: int, hold: int) -> tuple[float, float]:
    """(ขยับไปทางที่ทำนาย, ผลหลังหักค่าธรรมเนียม slippage 3 เท่า และ funding) เข้าแท่งถัดไป"""
    c, e = w.data[sym], i + 1
    move = d * (c.o[e + hold] / c.o[e] - 1)
    return move, move - round_trip(w.usd(sym)[i]) - funding_paid(d, int(c.t[e]), int(c.t[e + hold]), c.ft, c.fr)


def pick_events(w: World, trig) -> list[tuple]:
    """วันละหนึ่งเหตุการณ์ เหรียญที่หนาแน่นสุด ใหม่สุดก่อน"""
    best: dict[int, tuple] = {}
    for ev in events_of(w, trig):
        t, _, sym, i, _ = ev
        usd = w.usd(sym)[i]
        if t // DAY not in best or usd > best[t // DAY][0]:
            best[t // DAY] = (usd, ev)
    return [best[k][1] for k in sorted(best, reverse=True)]


def ordinary(w: World, trig, sym: str, i: int, busy: np.ndarray, rng) -> int | None:
    """หาช่วงธรรมดาที่หน้าตาคล้ายกันหนึ่งช่วง"""
    c = w.data[sym]
    for weeks in (8, 26):
        opts = []
        for k in range(1, weeks + 1):
            for j in (i - k * WEEK, i + k * WEEK):
                if j < 168 or j + 1 + trig.hold >= len(c) or not (c.ok[j] and c.ok[j + 1]):
                    continue
                if len(busy) and np.abs(busy - j).min() <= 48:
                    continue
                opts.append(j)
        if opts:
            return int(rng.choice(opts))
    return None


def seen_times(idea_id: str) -> np.ndarray:
    """เวลาของ 20 เหตุการณ์ที่ไอเดียต้นทางพิมพ์ผลออกมาแล้ว"""
    return np.array([t for t, _, _ in published(idea_id)], np.int64)


def happenings(w: World, trig: Trigger) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """ทุกเหตุการณ์ของไอเดีย: เหรียญ -> (เวลาที่รู้, ทิศ)"""
    out = {}
    for sym, c in w.data.items():
        ok = w.allowed(trig.universe, c)
        d = np.where(ok, trig.find(c), 0) if ok.any() else np.zeros(0)
        if d.any():
            i = np.flatnonzero(d)
            out[sym] = c.t[i] + HOUR, d[i]
    return out


def meet(a: dict, b: dict, tol: int) -> tuple[float, float]:
    """เหตุการณ์ของ a ที่มีเหตุการณ์ของ b บนเหรียญเดียวกันห่างไม่เกิน tol: (สัดส่วนของ a, ในนั้นทิศตรงกันกี่ส่วน)"""
    hit = same = 0
    for sym in a.keys() & b.keys():
        (t, d), (ref, way) = a[sym], b[sym]
        j = np.searchsorted(ref, t)
        lo, hi = np.maximum(j - 1, 0), np.minimum(j, len(ref) - 1)
        k = np.where(np.abs(ref[lo] - t) <= np.abs(ref[hi] - t), lo, hi)
        on = np.abs(ref[k] - t) <= tol
        hit, same = hit + int(on.sum()), same + int((on & (way[k] == d)).sum())
    return hit / max(1, sum(len(t) for t, _ in a.values())), same / max(1, hit)


def same_events(w: World, idea_id: str, others: list[str]) -> tuple[str, float] | None:
    """ไอเดียเก่าที่เหตุการณ์เกิดเหรียญเดียวกันชั่วโมงเดียวกันเกินครึ่ง และทิศตรงกัน (หรือกลับกัน) แทบทุกครั้ง = ไอเดียเดิมในชื่อใหม่"""
    mine = happenings(w, TRIGGERS[idea_id])
    for old in others:
        theirs = happenings(w, TRIGGERS[old])
        (new_share, way), (old_share, _) = meet(mine, theirs, HOUR), meet(theirs, mine, HOUR)
        if max(new_share, old_share) >= passmarks.SAME_EVENTS and not 0.2 < way < 0.8:
            return old, max(new_share, old_share)
    return None


def published(idea_id: str) -> list[tuple[int, str, int]]:
    """(เวลา, เหรียญ, ทิศ) ของ 20 เหตุการณ์ที่จดไว้ตอน napkin test"""
    with SEEN.open(encoding="utf-8") as f:
        return [(int(r["t_ms"]), r["symbol"], int(r["predicted"])) for r in csv.DictReader(f) if r["idea_id"] == idea_id]


def remember(idea_id: str, rows: list[dict]) -> None:
    new = not SEEN.exists()
    with SEEN.open("a", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        if new:
            out.writerow(["idea_id", "t_ms", "utc", "symbol", "predicted", "move", "net", "ordinary_utc", "ordinary_net"])
        out.writerows([idea_id, r["t"], iso(r["t"]), r["sym"], r["d"], f"{r['move']:.6f}", f"{r['net']:.6f}", iso(r["t0"]), f"{r['base']:.6f}"] for r in rows)


def run(w: World, idea_id: str, trig: Trigger | None = None) -> dict:
    trig = trig or TRIGGERS[idea_id]
    rng = np.random.default_rng(zlib.crc32(idea_id.encode()))      # สุ่มแบบตายตัว รันซ้ำได้ผลเดิม
    rows, busy = [], {}
    used = [(seen_times(x), happenings(w, TRIGGERS[x])) for x in ideas.sources(trig.learned_from)]
    for t, _, sym, i, d in pick_events(w, trig):
        if any((len(seen) and np.abs(seen - t).min() <= DAY)       # วันที่ไอเดียต้นทางพิมพ์ผลแล้ว ไม่ว่าเหรียญไหน
               or (sym in old and np.abs(old[sym][0] - t).min() <= DAY) for seen, old in used):   # และทุกเหตุการณ์ของมันบนเหรียญนี้
            continue
        if sym not in busy:
            busy[sym] = np.flatnonzero(trig.find(w.data[sym]) != 0)
        j = ordinary(w, trig, sym, i, busy[sym], rng)
        if j is None:
            continue
        move, net = outcome(w, sym, i, d, trig.hold)
        _, base = outcome(w, sym, j, d, trig.hold)
        rows.append({"t": t, "sym": sym, "d": d, "move": move, "net": net,
                     "t0": int(w.data[sym].t[j]) + HOUR, "base": base})
        if len(rows) == passmarks.NAPKIN_EVENTS:
            break
    right = sum(r["move"] > 0 for r in rows)
    med, base = (float(np.median([r[k] for r in rows])) if rows else 0.0 for k in ("net", "base"))
    fails = []
    if len(rows) < passmarks.NAPKIN_EVENTS:
        fails.append(f"ขาดข้อมูล: มีเหตุการณ์{'ที่ไอเดียต้นทางยังไม่เคยใช้' if trig.learned_from else ''}แค่ {len(rows)}")
    if right < passmarks.NAPKIN_RIGHT:
        fails.append(f"ถูกทาง {right}/{len(rows)} ต้องอย่างน้อย {passmarks.NAPKIN_RIGHT}")
    if med <= 0:
        fails.append(f"ค่ากลางหลังหักต้นทุน {med:+.2%} ไม่เป็นบวก")
    if med <= base:
        fails.append(f"ไม่ชนะช่วงธรรมดา ({base:+.2%})")
    return {"rows": rows, "right": right, "median": med, "ordinary": base, "fails": fails}


def table(idea_id: str, r: dict) -> str:
    out = [f"\n## {idea_id}: {'ผ่าน' if not r['fails'] else 'ตก'}\n",
           f"ถูกทาง {r['right']}/{len(r['rows'])} · ค่ากลางหลังหักต้นทุน {r['median']:+.2%} · ช่วงธรรมดา {r['ordinary']:+.2%}"]
    if r["fails"]:
        out.append("ตกเพราะ: " + "; ".join(r["fails"]))
    out += ["", "| เวลา (UTC) | เหรียญ | ทำนาย | ขยับถูกทาง | หลังหักต้นทุน | ช่วงธรรมดาที่เทียบ | ผลช่วงธรรมดา |", "|---|---|---|---|---|---|---|"]
    out += [f"| {iso(x['t'])} | {x['sym']} | {'ขึ้น' if x['d'] > 0 else 'ลง'} | {x['move']:+.2%} | {x['net']:+.2%} | {iso(x['t0'])} | {x['base']:+.2%} |"
            for x in r["rows"]]
    return "\n".join(out) + "\n"


def waiting(w: World, card) -> list[str]:
    """เหรียญที่ไอเดียนี้ใช้วันซึ่งเจ้าของยังไม่อนุมัติ ต้องรอก่อน ห้ามเปิดดูผล"""
    if card["behavior"] not in strategy.DATED:
        return []
    return sorted(s for s, (t, _) in happenings(w, TRIGGERS[card.id]).items() if strategy.unapproved(card["behavior"], s, t).any())


def main(ids: list[str]) -> None:
    if stop_flag_on(ROOT):
        raise SystemExit("มี STOP.flag หยุดงานวิจัยทั้งหมด")
    cards = {c.id: c for c in ideas.read(ideas.INBOX)}
    if ids == ["--all"]:
        ids = [k for k, c in cards.items() if c["status"].startswith("scored")]
    for k in ids:
        if k not in cards or not cards[k]["status"].startswith("scored"):
            raise SystemExit(f"{k} ยังไม่ผ่านการให้คะแนน")
        if trials.last(k, "napkin"):
            raise SystemExit(f"{k} เคยทำ napkin test แล้ว ทดสอบได้ครั้งเดียว")
        if set(ideas.sources(cards[k]["ต่อยอดจาก"])) != set(ideas.sources(TRIGGERS[k].learned_from)):
            raise SystemExit(f"{k}: ช่อง ต่อยอดจาก ในการ์ดไม่ตรงกับ learned_from ใน lab/triggers.py")
    w = World()
    for k in ids:
        if wait := waiting(w, cards[k]):
            raise SystemExit(f"{k} รอเจ้าของ: วันที่ใน data/calendar.csv ยังไม่อนุมัติ ตรวจที่มาแล้วสั่ง " + ", ".join(f"python desk.py approve-dates {s}" for s in wait))
    for k in ids:
        if old := same_events(w, k, [x for x in TRIGGERS if x != k and trials.last(x, "napkin")]):
            trials.log(k, cards[k]["behavior"], "copy", "research", "ตก", 0, {"same_events_as": old[0], "share": round(old[1], 3)})
            ideas.bury(cards[k], "ไอเดียซ้ำ", f"เหตุการณ์ {old[1]:.0%} เกิดที่เหรียญและชั่วโมงเดียวกับ {old[0]} ซึ่งเคยเห็นผลแล้ว จึงไม่ดูผลซ้ำ")
            print(f"ตก   {k:15} ซ้ำกับ {old[0]} ({old[1]:.0%} ของเหตุการณ์)")
            continue
        r = run(w, k)
        ok = not r["fails"]
        trials.log(k, cards[k]["behavior"], "napkin", "research", "ผ่าน" if ok else "ตก", len(r["rows"]),
                   {"right": r["right"], "median_net": round(r["median"], 6), "ordinary": round(r["ordinary"], 6)},
                   hash_=trials.code_hash(ROOT / "lab" / "triggers.py"))
        remember(k, r["rows"])
        head = "" if REPORT.exists() else "# Napkin test: 20 เหตุการณ์ล่าสุดเทียบ 20 ช่วงธรรมดา\n"
        with REPORT.open("a", encoding="utf-8") as f:
            f.write(head + table(k, r))
        line = f"ถูกทาง {r['right']}/{len(r['rows'])}, ค่ากลางสุทธิ {r['median']:+.2%}, ช่วงธรรมดา {r['ordinary']:+.2%}"
        if ok:
            ideas.promote(cards[k], ideas.INBOX, ideas.SURVIVORS, napkin=line, status="survivor")
        else:
            ideas.bury(cards[k], "napkin test", "; ".join(r["fails"]))
        print(f"{'ผ่าน' if ok else 'ตก  '} {k:15} {line}" + ("" if ok else f"   <- {'; '.join(r['fails'])}"))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
