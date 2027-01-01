"""ปฏิทินเหตุการณ์ที่รู้ล่วงหน้า: ตลาดหุ้นนิวยอร์ก วันปลดล็อกเหรียญ

ทุกฟังก์ชันคำนวณจากกติกาหรือประกาศที่เปิดเผยก่อนวันจริง ไฟล์นี้ถูกล็อกพร้อมกลยุทธ์
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

HOUR = 3_600_000
CALENDAR = Path(__file__).resolve().parent.parent / "data" / "calendar.csv"


def _nth(y: int, m: int, weekday: int, n: int) -> date:
    d = date(y, m, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7 + 7 * (n - 1))
    return d


def _last(y: int, m: int, weekday: int) -> date:
    d = date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(y: int) -> date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mo, da = divmod(h + l - 7 * m + 114, 31)
    return date(y, mo, da + 1)


@lru_cache(maxsize=None)
def nyse_holidays(y: int) -> frozenset[date]:
    """วันหยุดเต็มวันของตลาดหุ้นนิวยอร์ก ตามกติกาถาวรของตลาด"""
    def observed(d: date) -> date:
        return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d

    days = {_nth(y, 1, 0, 3), _nth(y, 2, 0, 3), _easter(y) - timedelta(days=2), _last(y, 5, 0),
            observed(date(y, 7, 4)), _nth(y, 9, 0, 1), _nth(y, 11, 3, 4), observed(date(y, 12, 25))}
    if date(y, 1, 1).weekday() != 5:                # 1 ม.ค. ตรงวันเสาร์ ตลาดไม่ชดเชย
        days.add(observed(date(y, 1, 1)))
    if y >= 2022:
        days.add(observed(date(y, 6, 19)))
    return frozenset(days)


def new_york(close_ms: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(ชั่วโมงตามเวลานิวยอร์ก, เป็นวันทำการของตลาดหุ้นหรือไม่) ณ เวลาที่แท่งปิด ปรับเวลาออมแสงให้เอง"""
    ny = pd.to_datetime(close_ms, unit="ms", utc=True).tz_convert("America/New_York")
    days = ny.date
    uniq = {d: d.weekday() < 5 and d not in nyse_holidays(d.year) for d in set(days)}
    return ny.hour.to_numpy(), np.array([uniq[d] for d in days])


def utc_parts(close_ms: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(ชั่วโมง UTC, วันในสัปดาห์ จันทร์=0) ณ เวลาที่แท่งปิด"""
    hours = close_ms // HOUR
    return hours % 24, (hours // 24 + 3) % 7


@lru_cache(maxsize=4)
def read_calendar(path: str = str(CALENDAR)) -> tuple[dict, ...]:
    """อ่าน data/calendar.csv ข้ามแถวที่ระบุว่าขาดข้อมูล"""
    p = Path(path)
    if not p.exists():
        return ()
    with p.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        if r["status"] == "missing":
            continue
        t = datetime.fromisoformat(r["event_utc"]).replace(tzinfo=timezone.utc)
        a = datetime.fromisoformat(r["announced_utc"]).replace(tzinfo=timezone.utc)
        out.append({**r, "t": int(t.timestamp() * 1000), "announced": int(a.timestamp() * 1000)})
    return tuple(out)


def unlock_times(sym: str, path: str = str(CALENDAR)) -> list[tuple[int, int]]:
    """[(เวลาปลดล็อก, เวลาที่ประกาศต่อสาธารณะ)] ของเหรียญหนึ่ง"""
    return [(r["t"], r["announced"]) for r in read_calendar(path) if r["kind"] == "token_unlock" and r["symbol"] == sym]
