"""ค่าคงที่ของทั้งระบบ และตัวอ่าน config.toml

วันแบ่งข้อมูลตรึงไว้ครั้งเดียวตั้งแต่วันแรก ห้ามเลื่อน
  ประวัติราคาที่มี = 2020-01-01 ถึง 2026-12-31 (7 ปี = 2,557 วัน)
  75% แรก = 1,917.75 วัน  ->  ตัดที่ 2025-04-01 00:00 UTC
ถ้าเลื่อนวันนี้ทีหลัง ข้อสอบที่ซ่อนไว้จะรั่วทันที
"""
from __future__ import annotations

import tomllib
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
HOUR = 3_600_000
DAY = 24 * HOUR


def utc_ms(*ymd) -> int:
    return int(datetime(*ymd, tzinfo=timezone.utc).timestamp() * 1000)


HISTORY_START = utc_ms(2020, 1, 1)
HOLDOUT_START = utc_ms(2025, 4, 1)
FRESH_START = utc_ms(2027, 1, 1)


@lru_cache(maxsize=1)
def config() -> dict:
    return tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))


def iso(ms: int) -> str:
    """เวลาแบบอ่านง่าย (UTC)"""
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")


def zone() -> ZoneInfo:
    return ZoneInfo(config()["account"]["timezone"])


def local(ms: int) -> str:
    """เวลาของเจ้าของ (ตั้งใน config.toml)"""
    return datetime.fromtimestamp(ms / 1000, zone()).strftime("%Y-%m-%d %H:%M")


def now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)
