"""รายงานของกะกลางคืน: โค้ดล้วน ไม่มี AI อ่านอย่างเดียว ไม่แก้อะไรในบอท

  summary  01:00       เมื่อวานเกิดอะไรกับเงินจำลอง ไม้ที่ไม่ได้เข้า และสุสาน   -> reports/night/<วันที่>.md
  review   ทุกชั่วโมง   ผลจริงยังตรงคำทำนายไหม เครื่องยังเดินไหม                 -> หน้าจอ
  brief    07:00       เรื่องที่ต้องให้เจ้าของตัดสินใจ ไม่เกิน 3 เรื่อง            -> reports/brief.md
เวลาในรายงานเป็นเวลาของเจ้าของ (config.toml) ข้อมูลที่ไม่มีเขียนว่า "ขาดข้อมูล"
"""
from __future__ import annotations

import csv
import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from core import events, ideas, passmarks
from core.settings import DAY, ROOT, local, zone
from core.simulate import week_of
from engine.ledger import Ledger
from engine.paper_engine import approved, words
from risk import risk_wall
from risk.risk_wall import flag_path, stop_flag_on

MAX_DECISIONS = 3
QUIET_MS = 10 * 60_000            # เครื่องเทรดเงียบเกินนี้ = หยุดเดิน


@dataclass(frozen=True)
class Decision:
    title: str
    evidence: str
    yes: str
    nothing: str


def ledger(root: Path = ROOT) -> Ledger | None:
    return Ledger.view(root / "state" / "paper.db")


def winners(root: Path = ROOT) -> list[dict]:
    p = root / "reports" / "winners.csv"
    if not p.exists():
        return []
    with p.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def yesterday(now: int) -> tuple[int, int, str]:
    """วันเต็มล่าสุดที่จบไปแล้วตามเวลาเจ้าของ: (เริ่ม, จบ, ชื่อวัน)"""
    today = datetime.fromtimestamp(now / 1000, zone()).replace(hour=0, minute=0, second=0, microsecond=0)
    start = (today - timedelta(hours=12)).replace(hour=0)
    return int(start.timestamp() * 1000), int(today.timestamp() * 1000), start.strftime("%Y-%m-%d")


def quiet(led: Ledger | None, now: int) -> str | None:
    """ข้อความเตือนถ้าเครื่องเทรดไม่ได้เดิน"""
    if led is None or not led.get("beat"):
        return "เครื่องเทรดยังไม่เคยเดิน"
    gap = now - led.get("beat")
    return f"เครื่องเทรดหยุดเดินตั้งแต่ {local(led.get('beat'))}" if gap > QUIET_MS else None


def resting(led: Ledger | None, now: int) -> list[str]:
    """กำลังพักเปิดไม้ใหม่เพราะขาดทุนถึงเพดานของวันหรือสัปดาห์อยู่ไหม"""
    if led is None:
        return []
    return [risk_wall.WHY[why] for k, number, why in (("day", now // DAY, "DAY_LOCK"), ("week", week_of(now), "WEEK_LOCK"))
            if led.get(k) == number and math.isinf(led.get(f"{k}_start", 0))]


def why_stopped(root: Path) -> str:
    """เหตุผลใน STOP.flag (เจ้าของอาจสร้างไฟล์เปล่าเอง)"""
    lines = [x for x in flag_path(root).read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    return " ".join(lines[:2]) or "ไฟล์ว่าง ไม่ได้ระบุเหตุผล"


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


# ---------- 01:00 ----------

def summary(now: int, root: Path = ROOT, led: Ledger | None = None) -> str:
    a, b, name = yesterday(now)
    out = [f"# สรุปวันที่ {name}", ""]
    if led is None:
        out += ["## เงินจำลอง", "", "ขาดข้อมูล: เครื่องเทรดยังไม่เคยเดิน จึงไม่มีสมุดบัญชี", ""]
    else:
        done = led.rows("status='closed' AND exit_t>=? AND exit_t<?", a, b)
        opened = led.rows("status IN ('open','closed') AND entry_t>=? AND entry_t<?", a, b)
        skip = led.rows("status='skipped' AND signal_t>=? AND signal_t<?", a, b)
        out += ["## เงินจำลอง", "", f"ยอดล่าสุด {led.get('equity', led.get('cash')):,.2f} USDT (เริ่มที่ {led.get('start_cash'):,.2f})",
                f"เปิด {len(opened)} ไม้ ปิด {len(done)} ไม้ ถูกทาง {sum(r['move'] > 0 for r in done)} ผลรวม {sum(r['pnl'] for r in done):+,.2f} USDT", ""]
        if done:
            out += ["| ไม้ | ทำนาย | ขยับตามทำนาย | สุทธิ | ออกเพราะ |", "|---|---|---|---|---|"]
            out += [f"| {r['strategy']} {r['sym']} | {'ขึ้น' if r['d'] > 0 else 'ลง'} | {r['move']:+.2%} | {r['net']:+.2%} | {r['why']} |" for r in done] + [""]
        out += [f"## ไม้ที่ไม่ได้เข้า: {len(skip)}", ""]
        if skip:
            by: dict[str, list] = {}
            for r in skip:
                by.setdefault(r["reason"], []).append(r)
            out += ["| เพราะ | กี่ไม้ | ถ้าเข้าจะได้เฉลี่ย |", "|---|---|---|"]
            for k, v in sorted(by.items(), key=lambda x: -len(x[1])):
                known = [r["net"] for r in v if r["net"] is not None]
                out.append(f"| {words(k)} | {len(v)} | {f'{_mean(known):+.2%}' if known else 'ยังไม่รู้ผล'} |")
            out.append("")
    dead = ideas.read(ideas.GRAVEYARD)
    new = [c for c in dead if c["ตายวันที่"] and a <= _utc(c["ตายวันที่"]) < b]
    out += [f"## สุสาน: {len(dead)} ไอเดีย", "", "ตกที่ด่าน " + ", ".join(f"{k} {n}" for k, n in Counter(c["ตกด่าน"] for c in dead).most_common())
            if dead else "ยังว่าง"]
    out += [f"- เมื่อวาน **{c.id}** ตกด่าน {c['ตกด่าน']}: {c['หลักฐาน']}" for c in new]
    return "\n".join(out) + "\n"


def _utc(text: str) -> int:
    return int(datetime.fromisoformat(text.replace(" UTC", "+00:00")).timestamp() * 1000)


# ---------- ทุกชั่วโมง ----------

def review(now: int, root: Path = ROOT, led: Ledger | None = None) -> str:
    """เทียบผลจริงกับคำทำนาย อ่านอย่างเดียว"""
    out = [f"# ตรวจเครื่อง {local(now)}", ""]
    if stop_flag_on(root):
        out.append(f"- **STOP.flag ทำงานอยู่**: {why_stopped(root)}")
    if q := quiet(led, now):
        out.append(f"- **{q}**")
    out += [f"- **{x}**" for x in resting(led, now)]
    if led is None:
        return "\n".join(out) + "\n"
    ids = sorted({r["strategy"] for r in led.rows("status='closed'")})
    if not ids:
        out.append("- ยังไม่มีไม้ที่ปิด จึงยังเทียบกับคำทำนายไม่ได้")
    else:
        out += ["| กลยุทธ์ | ปิดแล้ว | ไม้ล่าสุด | ถูกทาง | เฉลี่ยสุทธิ | สถานะ |", "|---|---|---|---|---|---|"]
    for sid in ids:
        rows = sorted(led.rows("status='closed' AND strategy=?", sid), key=lambda r: r["exit_t"])
        last = rows[-passmarks.REVIEW_EVERY:]
        right, avg = sum(r["move"] > 0 for r in last), _mean([r["net"] for r in last])
        drift = right < len(last) / 2 and avg < 0
        state = "พักอยู่" if led.get(f"paused:{sid}") else "เริ่มไม่ตรงคำทำนาย" if drift else "ปกติ"
        out.append(f"| {sid} | {len(rows)} | {len(last)} | {right} | {avg:+.2%} | {state} |")
    for r in led.rows("status='open'"):
        if now > r["due_t"] + QUIET_MS:
            out.append(f"- **{r['id']} ควรปิดตั้งแต่ {local(r['due_t'])} แต่ยังเปิดอยู่**")
    return "\n".join(out) + "\n"


# ---------- 07:00 ----------

def decisions(now: int, root: Path = ROOT, led: Ledger | None = None) -> list[Decision]:
    """เรื่องที่ต้องใช้คนตัดสินใจ เรียงจากเร่งที่สุด"""
    out = []
    if stop_flag_on(root):
        out.append(Decision("บอทหยุดเปิดไม้ใหม่เพราะ STOP.flag จะให้เดินต่อไหม", why_stopped(root),
                            "อ่าน reports/paper_trades.csv ให้เข้าใจสาเหตุ แล้วลบไฟล์ STOP.flag เอง (ถ้าหยุดเพราะขาดทุน 5% ให้สั่ง python desk.py accept-loss ก่อน)",
                            "บอทไม่เปิดไม้ใหม่ ไม้ที่เปิดอยู่ยังมีจุดตัดขาดทุนและปิดตามเวลา"))
    rows = winners(root)
    live = [r["idea_id"] for r in rows if r["approved"].strip().lower() == "yes"]
    if (q := quiet(led, now)) and live:
        out.append(Decision("เครื่องเทรดไม่ได้เดิน จะเปิดไหม", q, "สั่ง python desk.py run ทิ้งไว้", "ไม้ที่เปิดอยู่ไม่มีใครเฝ้าจุดตัดขาดทุนจนกว่าจะเปิดเครื่อง"))
    for sid in sorted({r["idea_id"] for r in rows}):
        if led is not None and led.get(f"paused:{sid}"):
            r = led.db.execute("SELECT * FROM reviews WHERE strategy=? AND paused=1 ORDER BY n DESC", (sid,)).fetchone()
            ev = f"{passmarks.REVIEW_EVERY} ไม้ล่าสุดถูกทาง {r['right']} เฉลี่ยสุทธิ {r['avg_net']:+.2%}" if r else "ดู reports/reviews.md"
            out.append(Decision(f"{sid} ถูกพักเพราะผลจริงไม่ตรงคำทำนาย จะเลิกใช้หรือให้เดินต่อ", ev,
                                f"เดินต่อ: python desk.py resume {sid}  เลิกใช้: เปลี่ยน approved เป็น no ใน reports/winners.csv", "พักต่อไป ยังจดผลของไม้ที่ไม่ได้เข้าให้"))
    broken = [s for s in live if s not in approved(root)]
    out += [Decision(f"{s} อนุมัติแล้วแต่ไม่เดิน เพราะโค้ดไม่ตรงกับตอนที่ผ่านทดสอบ", "ลายนิ้วมือของไฟล์เปลี่ยน", "ย้อนไฟล์กลยุทธ์กลับเป็นตัวที่ผ่านทดสอบ", "กลยุทธ์นี้ไม่เทรด")
            for s in broken]
    out += [Decision(f"{r['idea_id']} ผ่านทุกด่านที่ต้องผ่าน จะให้เทรดเงินจำลองไหม",
                     f"{r['evidence']} · {r['trades']} ไม้ · profit factor วิจัย {r['research_pf']} ซ่อน {r['hidden_pf'] or 'ไม่ได้ใช้'}",
                     f"python desk.py approve {r['idea_id']}", "ยังไม่เทรด") for r in rows if r["approved"].strip().lower() != "yes"]
    soon = [r for r in events.read_calendar(str(root / "data" / "calendar.csv")) if now < r["t"] <= now + 7 * DAY and r["approved"].strip().lower() != "yes"]
    if soon:
        out.append(Decision(f"มี {len(soon)} เหตุการณ์ใน 7 วันข้างหน้าที่คุณยังไม่ได้อนุมัติวันที่", ", ".join(f"{r['symbol']} {r['event_utc']}" for r in soon[:5]),
                            "เปิดลิงก์ที่มาใน data/calendar.csv ตรวจวันที่ แล้วสั่ง python desk.py approve-dates <เหรียญ>", "ตัวสแกนไม่ใช้วันที่เหล่านี้"))
    return out


def brief(now: int, root: Path = ROOT, led: Ledger | None = None) -> str:
    found = decisions(now, root, led)
    out = [f"# เช้านี้ {local(now)}", ""]
    if not found:
        out += ["ไม่มีเรื่องที่ต้องตัดสินใจ", ""]
    for k, d in enumerate(found[:MAX_DECISIONS], 1):
        out += [f"## {k}. {d.title}", "", f"- หลักฐาน: {d.evidence}", f"- ถ้าจะทำ: {d.yes}", f"- ถ้าไม่ทำอะไร: {d.nothing}", ""]
    if len(found) > MAX_DECISIONS:
        out += [f"ยังมีอีก {len(found) - MAX_DECISIONS} เรื่องที่รอได้ ดูได้ด้วย python desk.py status", ""]
    a, b, name = yesterday(now)
    out += [f"## เมื่อวาน ({name})", ""]
    if led is None:
        out.append("ขาดข้อมูล: เครื่องเทรดยังไม่เคยเดิน")
    else:
        done = led.rows("status='closed' AND exit_t>=? AND exit_t<?", a, b)
        skip = led.rows("status='skipped' AND signal_t>=? AND signal_t<?", a, b)
        out.append(f"ปิด {len(done)} ไม้ ถูกทาง {sum(r['move'] > 0 for r in done)} ผลรวม {sum(r['pnl'] for r in done):+,.2f} USDT · ไม่ได้เข้า {len(skip)} สัญญาณ · "
                   f"ยอด {led.get('equity', led.get('cash')):,.2f} USDT")
    out.append(f"ไอเดียรอทดสอบ {len(ideas.read(ideas.INBOX))} ใบ · สุสาน {len(ideas.read(ideas.GRAVEYARD))} ใบ")
    return "\n".join(out) + "\n"
