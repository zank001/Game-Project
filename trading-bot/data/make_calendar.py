"""สร้าง data/calendar.csv จากตารางปลดล็อกที่ประกาศต่อสาธารณะ

กติกา: ใส่เฉพาะวันที่ที่แหล่งข้อมูลตรงกัน ถ้าขัดกันให้ทำเครื่องหมาย missing ห้ามเดา
  announced_utc  = วันที่ตารางนี้ถูกเปิดเผย (บอทใช้ได้เฉพาะหลังวันนั้น)
  approved       = no จนกว่าคุณจะเปลี่ยนเป็น yes เอง  scanner ใช้เฉพาะแถวที่เป็น yes
"""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

OUT = Path(__file__).resolve().parent / "calendar.csv"

# เหรียญ, วันที่ของเดือน, เดือนแรก, เดือนสุดท้าย, วันที่ประกาศ, หมายเหตุ, แหล่งที่มา
SCHEDULES = [
    ("STRKUSDT", 15, (2024, 4), (2027, 3), "2024-02-22", "64 ล้าน STRK/เดือน แล้วเพิ่มเป็น 127 ล้านตั้งแต่ เม.ย. 2025",
     "https://www.theblock.co/amp/post/278714/starkware-opts-to-gradually-release-strk-token-following-user-feedback"),
    ("ARBUSDT", 16, (2024, 3), (2027, 3), "2023-03-16", "ทีมและนักลงทุน ~92.65 ล้าน ARB/เดือน",
     "https://cryptonews.com/news/arbitrum-to-unlock-2-32-billion-in-vested-arb-tokens-on-march-16/"),
    ("APTUSDT", 12, (2023, 11), (2026, 10), "2022-10-17", "ทีมและนักลงทุน เริ่มเดือนที่ 13 หลังเปิด mainnet 12 ต.ค. 2022",
     "https://aptosfoundation.org/currents/aptos-tokenomics-overview"),
    ("DYDXUSDT", 1, (2023, 12), (2026, 6), "2023-01-25", "30% วันที่ 1 ธ.ค. 2023 ที่เหลือทยอยวันที่ 1 ของเดือน (UTC)",
     "https://dydx.foundation/blog/update-on-dydx-unlock"),
    ("APEUSDT", 17, (2023, 3), (2026, 3), "2022-03-17", "Yuga Labs และผู้ก่อตั้ง ทยอย 36 เดือนหลังล็อก 12 เดือน",
     "https://decrypt.co/109939/apecoin-treasury-unlock-25m-ape-tokens"),
]
MISSING = [
    ("token_unlock", "OPUSDT", "แหล่งข้อมูลขัดกันเรื่องวันที่ (29-31 ของเดือน)", "https://www.coindesk.com/markets/2023/05/30/optimism-token-prices-slide-7-ahead-of-580m-op-unlock-doubling-token-supply/"),
    ("token_unlock", "SUIUSDT", "แหล่งข้อมูลขัดกัน (วันที่ 1 หรือ 3)", "https://blog.sui.io/token-release-schedule/"),
    ("index_rebalance", "", "ไม่พบปฏิทินปรับน้ำหนักดัชนีคริปโตที่เปิดเผยและตรวจสอบได้", ""),
]
FIELDS = ["kind", "symbol", "event_utc", "announced_utc", "status", "approved", "note", "source"]


def rows() -> list[dict]:
    out = []
    for sym, day, (y, m), (y2, m2), ann, note, src in SCHEDULES:
        while (y, m) <= (y2, m2):
            out.append(dict(kind="token_unlock", symbol=sym, event_utc=date(y, m, day).isoformat(), announced_utc=ann,
                            status="sourced", approved="no", note=note, source=src))
            y, m = y + m // 12, m % 12 + 1
    out.sort(key=lambda r: (r["event_utc"], r["symbol"]))
    for kind, sym, note, src in MISSING:
        out.append(dict(kind=kind, symbol=sym, event_utc="", announced_utc="", status="missing", approved="no", note=note, source=src))
    return out


if __name__ == "__main__":
    if OUT.exists():
        raise SystemExit("มี data/calendar.csv อยู่แล้ว ไม่เขียนทับ (อาจมีแถวที่คุณอนุมัติไว้) ลบเองก่อนถ้าต้องการสร้างใหม่")
    with OUT.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows())
    print(f"เขียน {OUT.name}: {len(rows())} แถว")
