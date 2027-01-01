"""การ์ดไอเดีย: อ่าน เขียน ฝังลงสุสาน และจับไอเดียตายแล้วที่กลับมาในชื่อใหม่

ไฟล์ .md สามไฟล์ใน ideas/ อ่านได้ทั้งคนและโปรแกรม
  inbox.md      ไอเดียรอทดสอบ (เขียนคำทำนายก่อนเห็นผลเสมอ)
  survivors.md  ผ่าน napkin test รอสร้างเป็นกลยุทธ์
  graveyard.md  ตายแล้ว พร้อมสาเหตุ วันที่ ด่านที่ตก และหลักฐาน

ลายเซ็นไอเดีย (signature) = พฤติกรรม | ทิศ | ส่วนประกอบของ trigger  เทียบโดยไม่สนตัวเลข ทิศ และชื่อ
จึงจับได้ทั้งการเปลี่ยนชื่อ (rename) ขยับตัวเลข (retune) และกลับทิศ แต่จับได้เท่าที่คนเขียนการ์ดใช้คำเดิม
ด่านที่สองอยู่ใน lab/napkin.py (same_events) เทียบว่าเหตุการณ์เกิดที่เดียวกันจริงไหม เปลี่ยนคำกี่คำก็หนีไม่พ้น
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from core import behaviors, passmarks
from core.settings import DAY, ROOT, iso, now_ms

IDEAS = ROOT / "ideas"
INBOX, SURVIVORS, GRAVEYARD = IDEAS / "inbox.md", IDEAS / "survivors.md", IDEAS / "graveyard.md"

REQUIRED = ("behavior", "direction", "พฤติกรรม", "ทำไมเกิดซ้ำ", "trigger", "time_window", "ผิดเมื่อ", "signature", "ต่อยอดจาก", "source")
COPY_LIMIT = 0.5        # พฤติกรรมเดียวกัน ส่วนประกอบ trigger ซ้ำกันตั้งแต่ครึ่งหนึ่ง ถือว่าเป็นไอเดียเดิม
RENAME_LIMIT = 2 / 3    # เรียกพฤติกรรมคนละชื่อ แต่ส่วนประกอบซ้ำกันตั้งแต่สองในสาม ก็ยังเป็นไอเดียเดิม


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
    """คืนการ์ดเก่าที่เป็นไอเดียเดียวกัน ไม่สนชื่อ ตัวเลข และทิศ (กลับทิศของไอเดียที่รู้ผลแล้ว คือการเลือกข้างหลังดูเฉลย)"""
    b, _, w = _parts(card["signature"])
    for old in others:
        if old.id == card.id:
            return old
        b2, _, w2 = _parts(old["signature"])
        if w and w2 and len(w & w2) / min(len(w), len(w2)) >= (COPY_LIMIT if b == b2 else RENAME_LIMIT):
            return old
    return None


def sources(text: str) -> list[str]:
    """ชื่อไอเดียเก่าในช่อง "ต่อยอดจาก" คั่นด้วยจุลภาค ("ไม่มี" = ไม่ได้มาจากผลของไอเดียไหน)"""
    return [x for x in re.split(r"[,\s]+", text) if x and x != "ไม่มี"]


def refuse(card: Card, night: bool, now: int | None = None) -> list[str]:
    """เหตุผลที่ไม่รับการ์ดใหม่เข้า inbox (ว่าง = รับได้) night = มาจากกะคืนวันอาทิตย์"""
    now = now_ms() if now is None else now
    alive, dead = read(INBOX) + read(SURVIVORS), read(GRAVEYARD)
    bad = [f"ช่องว่าง: {k}" for k in card.missing()]
    if card["signature"].count("|") != 2:
        bad.append("signature ต้องเป็น behavior|direction|ส่วนที่1+ส่วนที่2")
    if not behaviors.known(card["behavior"]):
        bad.append(f"ไม่รู้จักพฤติกรรม {card['behavior']}: ใช้คำใน core/behaviors.py หรือเพิ่มคำใหม่พร้อมบอกตระกูล")
    elif card["signature"].split("|")[0].strip() != card["behavior"]:
        bad.append("คำแรกของ signature ต้องเป็นคำเดียวกับช่อง behavior")
    ids = {c.id for c in alive + dead}
    bad += [f"ไม่มีไอเดียชื่อ {x} ให้ต่อยอด" for x in sources(card["ต่อยอดจาก"]) if x not in ids]
    if old := copy_of(card, dead):
        bad.append(f"ซ้ำกับไอเดียที่ตายแล้ว {old.id} (ตกด่าน {old['ตกด่าน']})")
    if old := copy_of(card, alive):
        bad.append(f"ซ้ำกับไอเดียที่ยังรออยู่ {old.id}")
    elif old := next((c for c in alive if c["behavior"] == card["behavior"]), None):
        bad.append(f"พฤติกรรม {card['behavior']} มีใบที่รออยู่แล้ว: {old.id}")
    m = re.match(r"([0-3])\+([0-3])\+([0-3])\+([0-3])\b", card["score"])
    if not m:
        bad.append("ต้องมีช่อง score แบบ 2+2+3+2 แล้วตามด้วยเหตุผล (สาเหตุ+จังหวะ+ประวัติ+ที่ว่าง)")
    elif sum(map(int, m.groups())) < passmarks.SCORE_PASS:
        bad.append(f"คะแนนรวม {sum(map(int, m.groups()))} ต่ำกว่า {passmarks.SCORE_PASS}")
    if night:
        bad += [f"กะกลางคืนต้องมีช่อง: {k}" for k in ("เกิดจากบันทึก", "ไม่ใช่ตัวเดิมเพราะ") if not card[k]]
    since = iso(now - now % DAY) if not night else iso(now - DAY)
    limit = passmarks.NIGHT_CARDS if night else passmarks.CARDS_PER_DAY
    born = [(c["written_utc"] or c["เขียนการ์ดเมื่อ"], "night" in c["written_by"]) for c in alive + dead]
    if sum(w >= since and (n or not night) for w, n in born if w) >= limit:
        bad.append(f"ครบโควตา {limit} ใบแล้ว")
    return bad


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
