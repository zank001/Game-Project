"""กุญแจห้องข้อสอบ (25% ท้าย): แต่ละไอเดียเปิดได้ครั้งเดียวในชีวิต

ก่อนเปิด ต้องผ่านทุกข้อ
  1. ไม่เคยเปิดมาก่อน (ดู reports/holdout_ledger.csv)
  2. ไฟล์กลยุทธ์ตรงกับลายนิ้วมือที่ล็อกไว้ก่อนทดสอบ
  3. ผ่านด่านวิจัยแล้ว (backtest.py เป็นคนเรียก)
ระบบจดลงสมุด "ก่อน" เปิดเสมอ ถ้าโปรแกรมล้มกลางทาง ก็นับว่าใช้สิทธิ์ไปแล้ว
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

from core.settings import ROOT, iso, now_ms

LEDGER = ROOT / "reports" / "holdout_ledger.csv"
FIELDS = ["utc", "idea_id", "behavior", "code_hash", "research_trades", "research_pf", "note"]


class HoldoutLocked(PermissionError):
    """พยายามเปิดห้องข้อสอบโดยไม่มีสิทธิ์"""


@dataclass(frozen=True)
class ExamPermit:
    idea_id: str
    code_hash: str
    opened_utc: str


_issued: list[ExamPermit] = []          # เก็บตัวใบอนุญาตไว้เอง ปลอมขึ้นมาใหม่ให้หน้าตาเหมือนก็ใช้ไม่ได้


def used(idea_id: str, ledger: Path = LEDGER) -> bool:
    if not ledger.exists():
        return False
    with ledger.open(encoding="utf-8") as f:
        return any(r["idea_id"] == idea_id for r in csv.DictReader(f))


def open_exam(idea_id: str, behavior: str, code_hash: str, research_trades: int,
              research_pf: float, ledger: Path = LEDGER) -> ExamPermit:
    """ออกใบอนุญาตเปิดห้องข้อสอบหนึ่งครั้ง"""
    if used(idea_id, ledger):
        raise HoldoutLocked(f"{idea_id} เคยสอบไปแล้ว ข้อสอบซ่อนเปิดดูได้ครั้งเดียว")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    new = not ledger.exists()
    stamp = iso(now_ms())
    with ledger.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        if new:
            w.writeheader()
        w.writerow({"utc": stamp, "idea_id": idea_id, "behavior": behavior, "code_hash": code_hash,
                    "research_trades": research_trades, "research_pf": f"{research_pf:.3f}", "note": "เปิดข้อสอบ"})
    permit = ExamPermit(idea_id, code_hash, stamp)
    _issued.append(permit)
    return permit


def check(permit: ExamPermit | None) -> None:
    """ตัวโหลดข้อมูลเรียกฟังก์ชันนี้ก่อนแตะห้อง hidden"""
    if not any(permit is p for p in _issued):
        raise HoldoutLocked("ข้อมูล 25% ท้ายถูกล็อก: เปิดได้ผ่าน backtest/backtest.py --final เท่านั้น")
