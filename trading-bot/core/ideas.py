"""การ์ดไอเดีย: อ่าน เขียน ฝังลงสุสาน และจับไอเดียตายแล้วที่กลับมาในชื่อใหม่

ไฟล์ .md สามไฟล์ใน ideas/ อ่านได้ทั้งคนและโปรแกรม
  inbox.md      ไอเดียรอทดสอบ (เขียนคำทำนายก่อนเห็นผลเสมอ)
  survivors.md  ผ่าน napkin test รอสร้างเป็นกลยุทธ์
  graveyard.md  ตายแล้ว พร้อมสาเหตุ วันที่ ด่านที่ตก และหลักฐาน

ลายเซ็นไอเดีย (signature) = พฤติกรรม | ทิศ | ส่วนประกอบของ trigger  ไม่มีตัวเลข
จึงจับได้ทั้งการเปลี่ยนชื่อ (rename) และการขยับตัวเลข (retune)
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from core.settings import ROOT, iso, now_ms

IDEAS = ROOT / "ideas"
INBOX, SURVIVORS, GRAVEYARD = IDEAS / "inbox.md", IDEAS / "survivors.md", IDEAS / "graveyard.md"

REQUIRED = ("behavior", "direction", "พฤติกรรม", "ทำไมเกิดซ้ำ", "trigger", "time_window", "ผิดเมื่อ", "signature", "source")
COPY_LIMIT = 0.5        # ส่วนประกอบ trigger ซ้ำกันตั้งแต่ครึ่งหนึ่ง ถือว่าเป็นไอเดียเดิม


@dataclass
class Card:
    id: str
    title: str
    fields: dict[str, str] = field(default_factory=dict)

    def __getitem__(self, k: str) -> str:
        return self.fields.get(k, "")

    def missing(self) -> list[str]:
        return [k for k in REQUIRED if not self.fields.get(k, "").strip()]

    def text(self) -> str:
        body = "\n".join(f"- {k}: {' '.join(str(v).split())}" for k, v in self.fields.items())
        return f"## {self.id} · {self.title}\n\n{body}\n"


def read(path: Path) -> list[Card]:
    if not path.exists():
        return []
    cards: list[Card] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if m := re.match(r"^## (\S+)(?: · (.*))?$", line):
            cards.append(Card(m[1], (m[2] or "").strip()))
        elif cards and (m := re.match(r"^- ([^:]+): ?(.*)$", line)):
            cards[-1].fields[m[1].strip()] = m[2].strip()
    return cards


def _header(path: Path) -> str:
    if path.exists():
        return path.read_text(encoding="utf-8").split("\n## ", 1)[0].rstrip() + "\n"
    return f"# {path.stem}\n"


def write(path: Path, cards: list[Card]) -> None:
    text = _header(path) + "".join("\n" + c.text() for c in cards)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def find(idea_id: str, path: Path) -> Card | None:
    return next((c for c in read(path) if c.id == idea_id), None)


def add(path: Path, card: Card) -> None:
    cards = [c for c in read(path) if c.id != card.id]
    write(path, cards + [card])


def remove(path: Path, idea_id: str) -> None:
    write(path, [c for c in read(path) if c.id != idea_id])


def _parts(sig: str) -> tuple[str, str, set[str]]:
    behavior, direction, trig = (sig.lower().split("|") + ["", "", ""])[:3]
    words = {re.sub(r"\d+(\.\d+)?[a-z%]*", "", w).strip("-_ ") for w in trig.split("+")}
    return behavior.strip(), direction.strip(), {w for w in words if w}


def copy_of(card: Card, others: list[Card]) -> Card | None:
    """คืนการ์ดเก่าที่เป็นไอเดียเดียวกัน (พฤติกรรมเดียวกัน ทิศทับกัน trigger คล้ายกัน) ไม่สนชื่อและตัวเลข"""
    b, d, w = _parts(card["signature"])
    for old in others:
        if old.id == card.id:
            return old
        b2, d2, w2 = _parts(old["signature"])
        same_way = d == d2 or "both" in (d, d2)
        if b == b2 and same_way and w and w2 and len(w & w2) / min(len(w), len(w2)) >= COPY_LIMIT:
            return old
    return None


def bury(card: Card, stage: str, evidence: str, source: Path = INBOX) -> None:
    """ย้ายไอเดียลงสุสาน พร้อมสาเหตุการตาย"""
    dead = Card(card.id, card.title, {
        "behavior": card["behavior"], "direction": card["direction"], "trigger": card["trigger"],
        "signature": card["signature"], "ตายวันที่": iso(now_ms()) + " UTC",
        "ตกด่าน": stage, "หลักฐาน": evidence, "เขียนการ์ดเมื่อ": card["written_utc"],
    })
    add(GRAVEYARD, dead)
    remove(source, card.id)


def promote(card: Card, src: Path, dst: Path, **extra: str) -> None:
    add(dst, Card(card.id, card.title, {**card.fields, **extra}))
    remove(src, card.id)
