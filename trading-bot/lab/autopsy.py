"""ชันสูตรไอเดียที่ตายแล้ว: ถ้าดูทุกเหตุการณ์ในห้องวิจัย ไม่ใช่แค่ 20 ครั้งล่าสุด มันดีหรือแย่แค่ไหน

  python lab/autopsy.py

ใช้เรียนรู้เท่านั้น ไอเดียที่ตายแล้วไม่กลับมา ไม่ว่าผลตรงนี้จะสวยแค่ไหน ทุกตัวที่ดูถูกจดใน reports/trials.csv
วันละหนึ่งเหตุการณ์ (เหรียญที่หนาแน่นสุด) เข้าแท่งถัดไป ถือครบเวลา หักต้นทุนเต็ม ไม่มีจุดตัดขาดทุน เทียบกับช่วงธรรมดาของเหรียญเดียวกัน
"""
from __future__ import annotations

import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import ideas, trials  # noqa: E402
from core.settings import iso, now_ms  # noqa: E402
from lab import napkin  # noqa: E402
from lab.triggers import TRIGGERS  # noqa: E402
from lab.world import World  # noqa: E402

REPORT = ROOT / "reports" / "autopsy.md"


def likely(x: np.ndarray, n: int = 4000) -> tuple[float, float]:
    """ช่วง 90% ของค่าเฉลี่ย จากการสุ่มวันซ้ำ"""
    k = np.random.default_rng(11).integers(0, len(x), (n, len(x)))
    return tuple(float(v) for v in np.percentile(x[k].mean(1), [5, 95]))


def examine(w: World, idea_id: str) -> dict:
    trig, rng, busy = TRIGGERS[idea_id], np.random.default_rng(zlib.crc32(idea_id.encode())), {}
    t, move, net, base = [], [], [], []
    for when, _, sym, i, d in napkin.pick_events(w, trig):
        if sym not in busy:
            busy[sym] = np.flatnonzero(trig.find(w.data[sym]) != 0)
        j = napkin.ordinary(w, trig, sym, i, busy[sym], rng)
        m, x = napkin.outcome(w, sym, i, d, trig.hold)
        t.append(when), move.append(m), net.append(x)
        base.append(napkin.outcome(w, sym, j, d, trig.hold)[1] if j is not None else np.nan)
    move, net, base = np.array(move), np.array(net), np.array(base)
    years = np.array([datetime.fromtimestamp(x / 1000, timezone.utc).year for x in t])
    by_year = {int(y): (int((years == y).sum()), float(net[years == y].mean())) for y in np.unique(years)}
    return {"n": len(net), "right": float((move > 0).mean()), "avg": float(net.mean()), "range": likely(net), "median": float(np.median(net)),
            "ordinary": float(np.nanmean(base)), "years": by_year}


def main() -> None:
    dead = [c for c in ideas.read(ideas.GRAVEYARD) if c.id in TRIGGERS and trials.last(c.id, "napkin")]
    w = World()
    rows, years = [], []
    for c in dead:
        r = examine(w, c.id)
        good = sum(a > 0 for _, a in r["years"].values())
        rows.append(f"| {c.id} | {c['ตกด่าน']} | {r['n']:,} | {r['right']:.0%} | {r['avg']:+.2%} | {r['range'][0]:+.2%} ถึง {r['range'][1]:+.2%} | {r['median']:+.2%} | {r['ordinary']:+.2%} | {good} จาก {len(r['years'])} |")
        years.append(f"| {c.id} | " + " | ".join(f"{r['years'][y][1]:+.2%} ({r['years'][y][0]})" if y in r["years"] else "-" for y in range(2020, 2026)) + " |")
        if not trials.last(c.id, "autopsy"):
            trials.log(c.id, c["behavior"], "autopsy", "research", "ไม่นับ", r["n"], {"avg": round(r["avg"], 6), "right": round(r["right"], 4), "ordinary": round(r["ordinary"], 6)})
    text = "\n".join([f"# ชันสูตรไอเดียที่ตายแล้ว ({iso(now_ms())} UTC)", "", (__doc__ or "").split("\n\n")[2].strip(), "",
                      "| ไอเดีย | ตกด่าน | จำนวนวัน | ถูกทาง | เฉลี่ยหลังต้นทุน | ช่วง 90% | ค่ากลาง | ช่วงธรรมดา | ปีที่กำไร |", "|---|---|---|---|---|---|---|---|---|", *rows, "",
                      "## เฉลี่ยหลังต้นทุนรายปี (จำนวนวัน)", "", "| ไอเดีย | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 (ถึง มี.ค.) |", "|---|---|---|---|---|---|---|", *years, ""])
    REPORT.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
