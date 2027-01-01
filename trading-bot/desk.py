"""โต๊ะควบคุมบอท

  python desk.py check                  เครื่องนี้พร้อมเดินไหม
  python desk.py run                    เดินบอท 24 ชม. (เครื่องเทรด + กวาดตลาด + สรุป + รายงานเช้า)
  python desk.py status                 เงินจำลอง ไม้ที่เปิด และเรื่องที่รอคุณ
  python desk.py stop "เหตุผล"           เบรกฉุกเฉิน: หยุดเปิดไม้ใหม่ทันที

เฉพาะเจ้าของ พิมพ์เองในเทอร์มินัล (Claude สั่งแทนไม่ได้)
  python desk.py approve <id>           ให้กลยุทธ์ที่ผ่านด่านแล้วเทรดเงินจำลอง
  python desk.py approve-dates <เหรียญ>  ยอมรับวันที่ของเหรียญนี้ใน data/calendar.csv (ตรวจลิงก์ที่มาก่อน)
  python desk.py resume <id>            ให้กลยุทธ์ที่ถูกพักเดินต่อ
  python desk.py accept-loss            รับรู้ขาดทุน เริ่มนับจุดสูงสุดใหม่จากยอดปัจจุบัน

สำหรับนักวิจัย ฝ่ายค้าน และกะกลางคืน
  python desk.py copycheck "<signature>"   ไอเดียนี้ซ้ำกับของเดิมไหม
  python desk.py blind                     การ์ดใน inbox แบบซ่อนคะแนนของ Lead (ฝ่ายค้านอ่านจากตรงนี้ที่เดียว)
  python desk.py card <ไฟล์.md> [--night]    ส่งการ์ดใหม่เข้า inbox
  python desk.py summary | review | brief  รายงาน
"""
from __future__ import annotations

import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core import ideas  # noqa: E402
from core.settings import config, iso, local, now_ms  # noqa: E402
from engine.ledger import Ledger  # noqa: E402
from engine.paper_engine import yes_list  # noqa: E402
from night import report  # noqa: E402
from risk.risk_wall import flag_path, raise_stop_flag, stop_flag_on  # noqa: E402

WINNERS, CALENDAR = ROOT / "reports" / "winners.csv", ROOT / "data" / "calendar.csv"


def human(word: str) -> None:
    """ยืนยันว่ามีคนนั่งพิมพ์อยู่จริง"""
    if not sys.stdin.isatty():
        raise SystemExit("คำสั่งนี้ต้องให้เจ้าของพิมพ์เองในเทอร์มินัล")
    if input(f"พิมพ์ {word} แล้วกด Enter เพื่อยืนยัน: ").strip() != word:
        raise SystemExit("ยกเลิก ไม่มีอะไรเปลี่ยน")
    path = ROOT / "state" / "owner.log"                                  # ใบเสร็จ: ยามใน .claude/hooks ใช้แยกเจ้าของออกจากสคริปต์
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{iso(now_ms())} {word}\n")


def rewrite(path: Path, rows: list[dict]) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


# ---------- เฉพาะเจ้าของ ----------

def approve(idea_id: str) -> None:
    rows = report.winners(ROOT)
    row = next((r for r in rows if r["idea_id"] == idea_id), None)
    if row is None:
        raise SystemExit(f"{idea_id} ไม่อยู่ใน reports/winners.csv: ยังไม่ผ่านด่านทดสอบ จึงอนุมัติไม่ได้")
    print(f"{idea_id}: {row['evidence']} · {row['trades']} ไม้ · profit factor วิจัย {row['research_pf']} ซ่อน {row['hidden_pf'] or 'ไม่ได้ใช้'}\nเทรดเงินจำลองเท่านั้น")
    human(idea_id)
    row["approved"] = "yes"
    rewrite(WINNERS, rows)
    print("อนุมัติแล้ว บอทเริ่มฟังสัญญาณตั้งแต่แท่งชั่วโมงถัดไป")


def approve_dates(symbol: str) -> None:
    with CALENDAR.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    mine = [r for r in rows if r["symbol"] == symbol and r["status"] != "missing"]
    if not mine:
        raise SystemExit(f"ไม่มีวันที่ของ {symbol} ใน data/calendar.csv")
    print(f"{symbol}: {len(mine)} วัน ตั้งแต่ {mine[0]['event_utc']} ถึง {mine[-1]['event_utc']}\nที่มา: " + "\n       ".join(sorted({r["source"] for r in mine})))
    human(symbol)
    for r in mine:
        r["approved"] = "yes"
    rewrite(CALENDAR, rows)
    print("บันทึกแล้ว ตัวสแกนจะใช้วันที่เหล่านี้")


def open_ledger() -> Ledger:
    path = ROOT / "state" / "paper.db"
    if not path.exists():
        raise SystemExit("เครื่องเทรดยังไม่เคยเดิน")
    return Ledger(path, config()["account"]["paper_balance"])


def resume(idea_id: str) -> None:
    led = open_ledger()
    if not led.get(f"paused:{idea_id}"):
        raise SystemExit(f"{idea_id} ไม่ได้ถูกพักอยู่")
    print("หลักฐานการพักอยู่ใน reports/reviews.md")
    human(idea_id)
    led.put(**{f"paused:{idea_id}": False})
    with (ROOT / "reports" / "reviews.md").open("a", encoding="utf-8") as f:
        f.write(f"- {iso(now_ms())} UTC **{idea_id}** เจ้าของให้เดินต่อ\n")
    print("เดินต่อแล้ว")


def accept_loss() -> None:
    led = open_ledger()
    eq, peak = led.get("equity", led.get("cash")), led.get("peak")
    print(f"ยอดปัจจุบัน {eq:,.2f} USDT ต่ำกว่าจุดสูงสุด {peak:,.2f} อยู่ {1 - eq / peak:.1%}\nหลังยืนยัน เบรก 5% จะนับใหม่จาก {eq:,.2f}")
    human("accept")
    led.put(peak=eq)
    print("นับใหม่แล้ว" + (" ต่อไปลบไฟล์ STOP.flag ด้วยตัวเอง บอทจึงจะเปิดไม้ใหม่" if stop_flag_on(ROOT) else ""))


# ---------- ดูสถานะ ----------

def strategies() -> tuple[bool, str]:
    """(มีตัวที่เดินได้ไหม, ข้อความ) ตัวที่อนุมัติแล้วแต่เดินไม่ได้ต้องบอกเหตุผลด้วย ไม่งั้นเจ้าของจะรอไม้ที่ไม่มีวันมา"""
    got = yes_list(ROOT)
    live, stuck = [k for k, v in got.items() if not isinstance(v, str)], [f"{k} อนุมัติแล้วแต่ไม่เดิน: {v}" for k, v in got.items() if isinstance(v, str)]
    return bool(live), "\n    ".join([", ".join(live) or "ยังไม่มี", *stuck])


def balance_note(led) -> str | None:
    """เงินเริ่มต้นถูกจดลงสมุดบัญชีตั้งแต่วันแรก แก้ config ทีหลังไม่มีผล ต้องบอก ไม่ใช่เงียบ"""
    began, now = led.get("start_cash"), config()["account"]["paper_balance"]
    return None if began == now else (f"เงินจำลองเริ่มที่ {began:,.0f} ไปแล้ว ค่า {now:,.0f} ใน config.toml จึงยังไม่มีผล "
                                      "ถ้าอยากเริ่มบัญชีใหม่ ให้หยุดบอทแล้วย้ายไฟล์ state/paper.db ไปเก็บที่อื่น")


def status() -> None:
    now, led = now_ms(), report.ledger(ROOT)
    print(f"{local(now)} ({config()['account']['timezone']})")
    if led is not None:
        eq, start, peak = led.get("equity", led.get("cash")), led.get("start_cash"), led.get("peak")
        n = {s: len(led.rows("status=?", s)) for s in ("open", "closed", "skipped")}
        print(f"เงินจำลอง {eq:,.2f} USDT (เริ่ม {start:,.2f}, ต่ำกว่าจุดสูงสุด {max(0, 1 - eq / peak):.2%})")
        print(f"ไม้เปิดอยู่ {n['open']} ปิดแล้ว {n['closed']} ไม่ได้เข้า {n['skipped']}")
        if note := balance_note(led):
            print(note)
        for r in led.rows("status='open'"):
            print(f"  {r['strategy']} {r['sym']} {'ซื้อ' if r['d'] > 0 else 'ขาย'} ที่ {r['entry']:.8g} ตัดขาดทุน {r['stop']:.8g} ปิดไม่เกิน {local(r['due_t'])}")
    print("\n".join([report.quiet(led, now) or "เครื่องเทรดเดินอยู่", *report.resting(led, now)]))
    print("กลยุทธ์ที่คุณอนุมัติ: " + strategies()[1])
    todo = report.decisions(now, ROOT, led)
    print(f"เรื่องที่รอคุณ: {len(todo)}")
    for d in todo:
        print(f"- {d.title}\n    {d.yes}")


def why_offline(e: BaseException | None) -> str:
    """ไล่หาสาเหตุจริงที่ซ่อนอยู่ใต้ข้อผิดพลาดชั้นนอก"""
    first, text = e, ""
    while e is not None:
        text += f" {type(e).__name__}: {e}"
        e = e.__cause__ or e.__context__
    for sign, why in (("451", "Binance ไม่ให้บริการจากประเทศที่เครื่องนี้ต่อเน็ตออกไป"),
                      ("Tunnel", "ตัวกรองเครือข่ายของเครื่องนี้ไม่อนุญาตให้ไป fapi.binance.com"),
                      ("resolve", "หาเซิร์ฟเวอร์ไม่เจอ เน็ตหลุดหรือผู้ให้บริการอินเทอร์เน็ตปิดกั้น"),
                      ("timed out", "ตลาดตอบช้าเกิน 20 วินาที ลองใหม่อีกครั้ง")):
        if sign in text:
            return why
    return f"{type(first).__name__}: {str(first)[:160]}"


def check() -> bool:
    """ตรวจทุกอย่างที่บอทต้องใช้ คืน True ถ้าพร้อมเดิน"""
    good = True

    def line(ok: bool | None, text: str) -> None:
        nonlocal good
        good &= ok is not False
        print({True: "พร้อม   ", False: "ไม่พร้อม", None: "เตือน   "}[ok] + " " + text)

    line(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]} (ต้อง 3.11 ขึ้นไป)")
    missing = []
    for name in ("ccxt", "numpy", "pandas", "requests", "tzdata"):
        try:
            __import__(name)
        except ImportError:
            missing.append(name)
    line(not missing, "ไลบรารีครบ" if not missing else f"ขาด {', '.join(missing)}: สั่ง pip install -r requirements.txt")
    line(None if stop_flag_on(ROOT) else True, "มี STOP.flag บอทจะไม่เปิดไม้ใหม่" if stop_flag_on(ROOT) else "ไม่มี STOP.flag")
    hist = len(list((ROOT / "data" / "history" / "research" / "klines").glob("*.npz")))
    line(True if hist else None, f"ราคาย้อนหลัง {hist} เหรียญ" if hist else "ยังไม่มีราคาย้อนหลัง (ใช้เฉพาะงานวิจัย): สั่ง python data/download.py")
    if (led := report.ledger(ROOT)) is not None and (note := balance_note(led)):
        line(None, note)
    if not missing:
        ok, text = strategies()
        line(True if ok else None, f"กลยุทธ์ที่อนุมัติ: {text}" + ("" if ok else "\n    บอทจะเฝ้าตลาดแต่ไม่เทรด"))
        from engine.feed import LiveFeed
        try:
            feed = LiveFeed(config()["market"]["universe_size"])
            feed.now()
            line(True, f"ต่อ Binance ได้ นาฬิกาเครื่องต่างจากตลาด {abs(feed._offset) / 1000:.1f} วินาที")
        except Exception as e:
            line(False, f"ต่อ Binance ไม่ได้: {why_offline(e)}")
    print("\nพร้อมเดิน: สั่ง python desk.py run" if good else "\nยังเดินไม่ได้ แก้ข้อที่ขึ้นว่า ไม่พร้อม ก่อน")
    return good


# ---------- งานวิจัย ----------

def copycheck(signature: str) -> None:
    c = ideas.Card("", "", {"signature": signature})
    for name, path in (("สุสาน", ideas.GRAVEYARD), ("inbox", ideas.INBOX), ("survivors", ideas.SURVIVORS)):
        if old := ideas.copy_of(c, ideas.read(path)):
            raise SystemExit(f"ซ้ำกับ {old.id} ใน{name}: {old['signature']}" + (f" (ตกด่าน {old['ตกด่าน']})" if old["ตกด่าน"] else ""))
    print("ไม่ซ้ำ")


def card(path: str, night: bool) -> None:
    if stop_flag_on(ROOT):
        raise SystemExit("มี STOP.flag หยุดงานวิจัยทั้งหมด")
    for c in ideas.read(Path(path)):
        if bad := ideas.refuse(c, night):
            print(f"ไม่รับ {c.id}: " + "; ".join(bad))
            continue
        c.fields |= {"written_utc": iso(now_ms()), "written_by": "night shift" if night else "scanner", "status": "pending"}
        ideas.add(ideas.INBOX, c)
        print(f"รับ {c.id} แล้ว ใช้ทดสอบเฉพาะเหตุการณ์ที่เกิดหลังจากนี้หรือที่ยังไม่เคยเห็นผล")


def blind() -> None:
    """ฝ่ายค้านต้องให้คะแนนเองก่อนเห็นของ Lead จึงพิมพ์การ์ดโดยไม่มีช่องคะแนน"""
    for c in ideas.read(ideas.INBOX):
        print(ideas.Card(c.id, c.title, {k: v for k, v in c.fields.items() if k not in ("score", "status")}).text())


def save(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(text)


def main(a: list[str]) -> None:
    cmd, rest = (a[0] if a else ""), a[1:]
    if cmd == "check":
        raise SystemExit(0 if check() else 1)
    if cmd == "run":
        from night.timetable import run
        run(ROOT)
    elif cmd == "status":
        status()
    elif cmd == "stop":
        raise_stop_flag(ROOT, " ".join(rest) or "เจ้าของสั่งหยุด", iso(now_ms()))
        print(f"สร้าง {flag_path(ROOT).name} แล้ว บอทจะไม่เปิดไม้ใหม่ ไม้ที่เปิดอยู่ยังมีจุดตัดขาดทุน ลบไฟล์นี้เองเมื่อพร้อม")
    elif cmd == "review":
        print(report.review(now_ms(), ROOT, report.ledger(ROOT)))
    elif cmd == "summary":
        save(ROOT / "reports" / "night" / f"{report.yesterday(now_ms())[2]}.md", report.summary(now_ms(), ROOT, report.ledger(ROOT)))
    elif cmd == "brief":
        save(ROOT / "reports" / "brief.md", report.brief(now_ms(), ROOT, report.ledger(ROOT)))
    elif cmd == "blind":
        blind()
    elif cmd == "accept-loss":
        accept_loss()
    elif cmd in ("approve", "approve-dates", "resume", "copycheck") and len(rest) == 1:
        {"approve": approve, "approve-dates": approve_dates, "resume": resume, "copycheck": copycheck}[cmd](rest[0])
    elif cmd == "card" and rest:
        card(rest[0], "--night" in rest)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
