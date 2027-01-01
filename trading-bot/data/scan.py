"""กวาดตลาดทุก 2 ชั่วโมง: 24 ชม. ข้างหน้ามีอะไรนัดไว้ และ 2 ชม. ที่ผ่านมาเกิดอะไร (หน้า 03 ของคู่มือ)

  python data/scan.py                              ราคาสด
  python data/scan.py --replay "2025-03-10 14:00"   ซ้อมกับข้อมูลย้อนหลัง (UTC)

สคริปต์นี้แค่ "เห็น" ไม่ได้คิดไอเดีย นักวิจัย (.claude/agents/researcher.md) อ่าน reports/scan.md แล้วเขียนการ์ด
ข้อมูลเก่ากว่า 10 นาทีข้าม แหล่งที่ไม่มีเขียนว่า "ขาด" ไม่เดา
"""
from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import events, ideas, ta  # noqa: E402
from core.settings import DAY, HOUR, iso  # noqa: E402
from engine.feed import why_offline  # noqa: E402

FRESH_MS = 10 * 60_000
BACK_H = 2
REPORT = ROOT / "reports" / "scan.md"


@dataclass(frozen=True)
class Seen:
    behavior: str          # ใช้ชื่อเดียวกับในการ์ด เพื่อเทียบกับสุสานได้
    symbol: str
    utc: str
    what: str


def unlocks(now: int, **_) -> list[Seen] | str:
    """เหรียญปลดล็อกใน 24 ชม. เฉพาะวันที่ที่เจ้าของอนุมัติใน data/calendar.csv"""
    rows = [r for r in events.read_calendar() if r["kind"] == "token_unlock" and now < r["t"] <= now + DAY]
    ok = [r for r in rows if r["approved"].strip().lower() == "yes"]
    if rows and not ok:
        return f"มี {len(rows)} รายการใน 24 ชม. แต่ยังไม่ได้อนุมัติใน data/calendar.csv"
    return [Seen("token_unlock", r["symbol"], iso(r["t"]), r["note"]) for r in ok]


def index_rebalances(now: int, **_) -> list[Seen] | str:
    rows = [r for r in events.read_calendar() if r["kind"] == "index_rebalance"]
    if not rows:
        return "ขาด ไม่พบปฏิทินที่เปิดเผยและตรวจสอบได้"
    return [Seen("index_rebalance", r["symbol"], iso(r["t"]), r["note"]) for r in rows
            if r["approved"].strip().lower() == "yes" and now < r["t"] <= now + DAY]


def fundings(now: int, feed, top, **_) -> list[Seen]:
    """เวลาจ่าย funding ครั้งถัดไปของเหรียญที่อัตราสูงหรือต่ำผิดปกติ (เกิน 0.03% ต่อครั้ง)"""
    got = feed.next_funding()
    hot = [(s, *got[s]) for s in top if s in got and now - got[s][0] <= FRESH_MS and abs(got[s][2]) >= 0.0003 and now < got[s][1] <= now + DAY]
    hot.sort(key=lambda x: -abs(x[3]))
    return [Seen("funding", s, iso(t), f"อัตราล่าสุด {r:+.3%} {'ฝั่งซื้อจ่าย' if r > 0 else 'ฝั่งขายจ่าย'}") for s, _, t, r in hot[:10]]


def _recent(c, now: int) -> np.ndarray:
    return np.flatnonzero((c.t + HOUR > now - BACK_H * HOUR) & (c.t + HOUR <= now))


def forced_selling(now: int, candles, **_) -> list[Seen]:
    """ตัวแทนของการบังคับปิดไม้: ปริมาณ 2 ชม. >= 3 เท่าของเฉลี่ย 7 วัน และราคาวิ่ง >= 3 เท่าของปกติ"""
    out = []
    for c in candles.values():
        i = len(c) - 1
        if i < 200:
            continue
        busy = c.qv[i - 1:i + 1].mean() / max(ta.mean(c.qv, 168)[i - 2], 1e-9)
        move = (c.c[i] - c.o[i - 1]) / ta.atr(c.h, c.l, c.c)[i - 2]
        if busy >= 3 and abs(move) >= 3:
            out.append(Seen("liquidation", c.sym, iso(int(c.t[i]) + HOUR), f"ปริมาณ {busy:.1f} เท่า ราคา {move:+.1f} เท่าของปกติ ใน 2 ชม."))
    return out


def round_numbers(now: int, candles, **_) -> list[Seen]:
    out = []
    for c in candles.values():
        for i in _recent(c, now):
            step = 5 * 10.0 ** (np.floor(np.log10(c.o[i])) - 1)
            a, b = np.floor(c.o[i] / step), np.floor(c.c[i] / step)
            if a != b:
                out.append(Seen("round_number", c.sym, iso(int(c.t[i]) + HOUR), f"ปิดข้าม {max(a, b) * step:g} {'ขึ้น' if b > a else 'ลง'}"))
    return out


def sessions(now: int, candles, **_) -> list[Seen]:
    """ตลาดลอนดอนหรือนิวยอร์กเพิ่งเปิดใน 2 ชม. ที่ผ่านมา"""
    out = []
    for name, zone, h, m in (("ลอนดอน", "Europe/London", 8, 0), ("นิวยอร์ก", "America/New_York", 9, 30)):
        d = datetime.fromtimestamp(now / 1000, ZoneInfo(zone)).replace(hour=h, minute=m, second=0, microsecond=0)
        t = int(d.astimezone(timezone.utc).timestamp() * 1000)
        if d.weekday() < 5 and now - BACK_H * HOUR < t <= now and not (h == 9 and d.date() in events.nyse_holidays(d.year)):
            for s in ("BTCUSDT", "ETHUSDT"):
                c = candles.get(s)
                i = c.index(t // HOUR * HOUR) if c is not None else -1
                if i >= 0:
                    out.append(Seen("session_open", s, iso(t), f"ตลาด{name}เปิด ราคาขยับ {c.c[-1] / c.o[i] - 1:+.2%} นับจากชั่วโมงนั้น"))
    return out


def weekends(now: int, candles, **_) -> list[Seen]:
    """ต้นวันจันทร์ UTC: เหรียญที่วิ่งแรงช่วงสุดสัปดาห์"""
    hour, wd = (int(x) for x in events.utc_parts(np.int64(now)))
    if wd != 0 or hour >= BACK_H:
        return []
    out = []
    for c in candles.values():
        i = c.index(now // DAY * DAY - HOUR)
        if i >= 250:
            move = (c.c[i] - c.c[i - 51]) / ta.atr(c.h, c.l, c.c)[i - 51]
            if abs(move) >= 5:
                out.append(Seen("weekend", c.sym, iso(now // DAY * DAY), f"ตั้งแต่ศุกร์ 21:00 ราคาขยับ {move:+.1f} เท่าของปกติ"))
    return out


AHEAD = {"เหรียญปลดล็อก": unlocks, "ปรับน้ำหนักดัชนี": index_rebalances, "จ่าย funding": fundings}
BACK = {"แรงขาย/ซื้อบังคับ (ใช้ตัวแทน)": forced_selling, "ข้ามเลขกลม": round_numbers, "ตลาดใหญ่เปิด": sessions, "สุดสัปดาห์": weekends}
NO_SOURCE = ["ยอดบังคับปิดไม้: ขาด ไม่มีแหล่งสาธารณะที่ดึงย้อนหลังได้ จึงใช้ปริมาณกับระยะราคาเป็นตัวแทน"]


def scan(feed, size: int = 30) -> dict:
    now = feed.now()
    top = feed.members("liquid", now // HOUR * HOUR)[:size]
    quotes, candles, old = feed.quotes(), {}, []
    for s in top:
        q, c = quotes.get(s), None
        if q is not None and now - q.t <= FRESH_MS:
            try:
                c = feed.candles(s)
            except Exception:                                      # เหรียญเดียวมีปัญหา ไม่ทำให้ทั้งรอบเสีย ไปขึ้นรายชื่อที่ข้าม
                pass
        if c is None or now - (int(c.t[-1]) + HOUR) > HOUR + FRESH_MS:
            old.append(s)
        else:
            candles[s] = c
    found, missing = {}, list(NO_SOURCE)
    for label, fn in {**AHEAD, **BACK}.items():
        try:
            r = fn(now=now, feed=feed, top=top, candles=candles)
        except Exception as e:                                     # แหล่งข้อมูลหนึ่งล่ม ไม่ทำให้ทั้งรอบเสีย
            r = f"ขาด ต่อแหล่งข้อมูลไม่ได้ ({why_offline(e)})"
        if isinstance(r, str):
            missing.append(f"{label}: {r}")
        else:
            found[label] = [asdict(x) for x in r]
    if old:
        missing.append(f"ข้ามเพราะข้อมูลเก่าเกิน 10 นาทีหรือขอไม่ได้: {', '.join(old)}")
    dead: dict[str, list[str]] = {}
    for c in ideas.read(ideas.GRAVEYARD):
        dead.setdefault(c["behavior"], []).append(f"{c.id} (ตกด่าน {c['ตกด่าน']})")
    return {"utc": iso(now), "coins": len(candles), "found": found, "missing": missing,
            "dead": {b: dead[b] for b in sorted({x["behavior"] for v in found.values() for x in v}) if b in dead}}


def text(r: dict) -> str:
    out = [f"# กวาดตลาด {r['utc']} UTC ({r['coins']} เหรียญ)", ""]
    for label, rows in r["found"].items():
        out.append(f"## {label}: {len(rows)}")
        out += [f"- {x['utc']} UTC **{x['symbol']}** {x['what']}" for x in rows] + [""]
    out += ["## ขาดข้อมูล", *(f"- {m}" for m in r["missing"]), ""]
    if r["dead"]:
        out += ["## พฤติกรรมที่มีไอเดียตายแล้ว (ห้ามเสนอซ้ำแค่เปลี่ยนชื่อหรือตัวเลข)", *(f"- {b}: {', '.join(v)}" for b, v in r["dead"].items()), ""]
    return "\n".join(out)


def main() -> None:
    from risk.risk_wall import stop_flag_on
    if stop_flag_on(ROOT):
        raise SystemExit("มี STOP.flag หยุดงานตามเวลาทั้งหมด")
    if "--replay" in sys.argv:
        from engine.feed import ReplayFeed
        from lab.world import World
        when = datetime.fromisoformat(sys.argv[sys.argv.index("--replay") + 1]).replace(tzinfo=timezone.utc)
        print(text(scan(ReplayFeed(World(), int(when.timestamp() * 1000)))))
        return
    import ccxt
    from core.settings import config
    from engine.feed import LiveFeed
    try:
        r = scan(LiveFeed(config()["market"]["universe_size"]))
    except ccxt.BaseError as e:
        raise SystemExit(f"กวาดตลาดไม่ได้ เพราะต่อ Binance ไม่ได้: {why_offline(e)}")
    REPORT.write_text(text(r), encoding="utf-8")
    (ROOT / "state").mkdir(exist_ok=True)
    (ROOT / "state" / "scan.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    print(text(r))


if __name__ == "__main__":
    main()
