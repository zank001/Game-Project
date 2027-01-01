"""ด่าน 1: ให้คะแนนเต็ม 12 Lead กับ Red team ให้แยกกัน ใช้ผลรวมที่ต่ำกว่า ต่ำกว่า 9 ลงสุสาน

ใช้:  python lab/score.py <lead.json> <redteam.json>
ไฟล์คะแนนแต่ละไฟล์: {"<id>": {"cause": [0-3, "เหตุผล"], "timing": [0-3, "เหตุผล"]}}
อีกสองข้อ (ประวัติ, ที่ว่าง) คำนวณจากข้อมูลโดยไม่ดูทิศ จึงเท่ากันทั้งสองฝ่าย
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import ideas, passmarks, trials  # noqa: E402
from core.settings import iso, now_ms  # noqa: E402
from lab import facts  # noqa: E402
from lab.triggers import TRIGGERS  # noqa: E402
from risk.risk_wall import stop_flag_on  # noqa: E402

REPORT = ROOT / "reports" / "scores.md"


# ไอเดียที่นับวันเกิดได้จากกติกาของเหตุการณ์ ยังไม่ต้องเขียนตัวหาเหตุการณ์
COUNTED = {"fomc-eve": (42, "Fed ประชุมตามกำหนดปีละ 8 ครั้ง ในห้องวิจัยจึงมีราว 42 ครั้ง")}


def machine_rows(w, idea_id: str) -> tuple[int, int, str]:
    """(ประวัติ, ที่ว่าง, คำอธิบาย) ถ้ายังวัดที่ว่างไม่ได้ให้เต็ม 3 ไว้ก่อน: ได้เต็มแล้วยังตก แปลว่าตกแน่"""
    if idea_id not in TRIGGERS:
        days, note = COUNTED.get(idea_id, (200, "ยังนับไม่ได้ ให้เต็มไว้ก่อน"))
        return facts.history_points(days), 3, note + " ที่ว่างยังไม่ได้วัด ให้เต็มไว้ก่อน"
    f = facts.facts(w, idea_id)
    return (facts.history_points(f["days"]), facts.room_points(f["ratio"]),
            f"เกิด {f['days']:,} วัน, แกว่งทั่วไป {f['typical_move']:.2%} เทียบต้นทุน {f['cost']:.2%} = {f['ratio']:.1f} เท่า")


def main(lead_file: str, red_file: str) -> None:
    if stop_flag_on(ROOT):
        raise SystemExit("มี STOP.flag หยุดงานวิจัยทั้งหมด")
    from lab.world import World
    lead, red = (json.loads(Path(f).read_text(encoding="utf-8")) for f in (lead_file, red_file))
    cards = [c for c in ideas.read(ideas.INBOX) if c["status"] in ("", "pending")]
    unscored = [c.id for c in cards if c.id not in lead or c.id not in red]
    if unscored:
        raise SystemExit(f"ยังไม่มีคะแนนครบสองฝ่าย: {unscored}")
    w = World() if any(c.id in TRIGGERS for c in cards) else None
    dead = ideas.read(ideas.GRAVEYARD)
    lines = [f"\n## รอบ {iso(now_ms())} UTC\n",
             "| ไอเดีย | สาเหตุ Lead/Red | จังหวะ Lead/Red | ประวัติ | ที่ว่าง | รวม Lead/Red | ใช้ | ผล |",
             "|---|---|---|---|---|---|---|---|"]
    why = []
    for c in cards:
        if old := ideas.copy_of(c, dead):
            trials.log(c.id, c["behavior"], "score", "-", "ตก", 0, {"copy_of": old.id})
            ideas.bury(c, "ให้คะแนน", f"ซ้ำกับไอเดียที่ตายแล้ว: {old.id}")
            lines.append(f"| {c.id} | | | | | | | ซ้ำกับ {old.id} |")
            continue
        h, r, note = machine_rows(w, c.id)
        (lc, lcw), (lt, ltw) = lead[c.id]["cause"], lead[c.id]["timing"]
        (rc, rcw), (rt, rtw) = red[c.id]["cause"], red[c.id]["timing"]
        a, b = lc + lt + h + r, rc + rt + h + r
        total = min(a, b)
        ok = total >= passmarks.SCORE_PASS
        lines.append(f"| {c.id} | {lc}/{rc} | {lt}/{rt} | {h} | {r} | {a}/{b} | **{total}** | {'ผ่าน' if ok else 'ตก'} |")
        why.append(f"- **{c.id}**: {note}\n  - Lead: {lcw} · {ltw}\n  - Red team: {rcw} · {rtw}")
        trials.log(c.id, c["behavior"], "score", "-", "ผ่าน" if ok else "ตก", 0,
                   {"lead": a, "redteam": b, "cause": [lc, rc], "timing": [lt, rt], "history": h, "room": r})
        if ok:
            c.fields["status"] = f"scored {total}/12"
            ideas.add(ideas.INBOX, c)
        else:
            weak = rcw if b <= a else lcw
            ideas.bury(c, "ให้คะแนน", f"ได้ {total}/12 (ต้อง {passmarks.SCORE_PASS}) {note} จุดอ่อน: {weak}")
    REPORT.parent.mkdir(exist_ok=True)
    head = "" if REPORT.exists() else "# คะแนนไอเดีย (เต็ม 12 ผ่านที่ 9 ใช้ผลรวมที่ต่ำกว่า)\n"
    with REPORT.open("a", encoding="utf-8") as f:
        f.write(head + "\n".join(lines) + "\n\n" + "\n".join(why) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
