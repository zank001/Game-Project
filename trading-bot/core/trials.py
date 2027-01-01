"""สมุดนับทุกการทดลอง: reports/trials.csv

ยิ่งลองหลายไอเดีย ยิ่งมีโอกาสเจอตัวที่ "ดูดีเพราะโชค" จึงต้องนับทุกครั้ง รวมครั้งที่ตก
ต่อท้ายไฟล์เท่านั้น ไม่มีฟังก์ชันลบ
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from core.settings import ROOT, iso, now_ms

TRIALS = ROOT / "reports" / "trials.csv"
FIELDS = ["utc", "idea_id", "behavior", "stage", "zone", "verdict", "n", "detail", "settings", "code_hash"]
TOOLBOX = ("core/ta.py", "core/events.py")     # เครื่องมือที่กลยุทธ์เรียกใช้ ล็อกพร้อมกัน


def code_hash(*files: Path) -> str:
    """ลายนิ้วมือของโค้ด: กลยุทธ์ + กล่องเครื่องมือที่มันเรียกใช้"""
    h = hashlib.sha256()
    for f in [*files, *(ROOT / t for t in TOOLBOX)]:
        h.update(Path(f).read_bytes())
    return h.hexdigest()[:16]


def log(idea_id: str, behavior: str, stage: str, zone: str, verdict: str, n: int,
        detail: dict, settings: dict | None = None, hash_: str = "", path: Path = TRIALS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        if new:
            w.writeheader()
        w.writerow({"utc": iso(now_ms()), "idea_id": idea_id, "behavior": behavior, "stage": stage, "zone": zone,
                    "verdict": verdict, "n": n, "detail": json.dumps(detail, ensure_ascii=False, default=float),
                    "settings": json.dumps(settings or {}, ensure_ascii=False), "code_hash": hash_})


def rows(path: Path = TRIALS) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def last(idea_id: str, stage: str, path: Path = TRIALS) -> dict | None:
    hits = [r for r in rows(path) if r["idea_id"] == idea_id and r["stage"] == stage]
    return hits[-1] if hits else None


def ideas_tried(path: Path = TRIALS) -> int:
    """จำนวนไอเดียที่เคยเห็นผลราคาแล้ว (นับตั้งแต่ napkin test)"""
    return len({r["idea_id"] for r in rows(path) if r["stage"] not in ("score", "copy")})
