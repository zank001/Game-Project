"""โหลดกลยุทธ์ ล็อกกฎด้วยลายนิ้วมือ และแปลงเป็นรายการสัญญาณ

ไฟล์กลยุทธ์หนึ่งไฟล์ = หนึ่งไอเดีย ต้องมี
  ID, BEHAVIOR, UNIVERSE, HOLD (ชม.), RISK, SETTINGS (ไม่เกิน 3 ตัว) และ signals(c) -> (ทิศ, จุดตัดขาดทุน)
"""
from __future__ import annotations

import importlib.util
import json
from dataclasses import replace
from pathlib import Path
from types import ModuleType

import numpy as np

from core import behaviors, events, passmarks, trials
from core.costs import normal_slip
from core.market import Candles
from core.settings import HOUR, ROOT, config, iso, now_ms
from core.simulate import Signal

DIR = ROOT / "strategies"
LOCKS = DIR / "LOCKS.json"
DATED = ("token_unlock", "index_rebalance")     # พฤติกรรมที่ใช้วันจาก data/calendar.csv (ตรงกับช่อง kind)
LOOKS = (0, 1, 2, 4, 8, 12, 24, 48, 72, 120, 168, 336, 720)      # ชั่วโมงย้อนหลังที่ใช้วัดว่ากฎมองไกลแค่ไหน


class RuleError(ValueError):
    """กฎของกลยุทธ์ไม่ครบ หรือถูกแก้หลังล็อก"""


def path_of(idea_id: str) -> Path:
    p = DIR / f"{idea_id.replace('-', '_')}.py"
    if not p.exists():
        raise RuleError(f"ไม่มีไฟล์ {p.name}")
    return p


def load(idea_id: str) -> ModuleType:
    p = path_of(idea_id)
    spec = importlib.util.spec_from_file_location(f"strategy_{p.stem}", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if mod.ID != idea_id:
        raise RuleError(f"ID ในไฟล์คือ {mod.ID} ไม่ตรงกับ {idea_id}")
    if len(mod.SETTINGS) > passmarks.MAX_SETTINGS:
        raise RuleError(f"ปรับได้ {len(mod.SETTINGS)} ตัว เกิน {passmarks.MAX_SETTINGS}")
    if not 1 <= mod.HOLD <= passmarks.TWIN_SHIFT_H:
        raise RuleError("ต้องถือ 1-24 ชม. ไม่งั้นฝาแฝดปลอมจะทับเหตุการณ์จริง")
    if mod.RISK != passmarks.RISK_PER_TRADE:
        raise RuleError("RISK ต้องเท่ากับค่าใน core/passmarks.py")
    return mod


def fingerprint(idea_id: str) -> str:
    return trials.code_hash(path_of(idea_id))


def locks() -> dict:
    return json.loads(LOCKS.read_text(encoding="utf-8")) if LOCKS.exists() else {}


def lock(idea_id: str) -> str:
    """ตรึงกฎก่อนทดสอบ ล็อกแล้วแก้ไม่ได้"""
    mod, fp, book = load(idea_id), fingerprint(idea_id), locks()
    if not behaviors.known(mod.BEHAVIOR):
        raise RuleError(f"ไม่รู้จักพฤติกรรม {mod.BEHAVIOR}: ใช้คำใน core/behaviors.py ไม่งั้นเพดาน 0.5% ต่อพฤติกรรมจะนับแยก")
    if idea_id in book and book[idea_id]["hash"] != fp:
        raise RuleError(f"{idea_id} ถูกล็อกไว้แล้วเมื่อ {book[idea_id]['locked_utc']} และไฟล์ถูกแก้หลังจากนั้น")
    book.setdefault(idea_id, {"hash": fp, "locked_utc": iso(now_ms()), "settings": mod.SETTINGS, "universe_size": config()["market"]["universe_size"]})
    LOCKS.write_text(json.dumps(book, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return fp


def verify(idea_id: str) -> ModuleType:
    """โหลดเฉพาะกลยุทธ์ที่ล็อกแล้ว ไม่มีใครแก้ และยังใช้กับเหรียญจำนวนเดิมที่เคยทดสอบ"""
    fp, book = fingerprint(idea_id), locks()
    if idea_id not in book:
        raise RuleError(f"{idea_id} ยังไม่ได้ล็อกกฎ")
    if book[idea_id]["hash"] != fp:
        raise RuleError(f"{idea_id} ถูกแก้หลังล็อก (ลายนิ้วมือไม่ตรง)")
    mod, tested, now = load(idea_id), book[idea_id]["universe_size"], config()["market"]["universe_size"]
    if mod.UNIVERSE == "liquid" and tested != now:
        raise RuleError(f"{idea_id} ทดสอบกับ {tested} เหรียญ แต่ universe_size ใน config.toml ตั้งไว้ {now} ซึ่งยังไม่เคยทดสอบ")
    return mod


def unapproved(kind: str, sym: str, times: np.ndarray) -> np.ndarray:
    """เวลาไหนอิงวันในปฏิทินที่เจ้าของยังไม่อนุมัติ (ดูวันของเหรียญนั้นที่ใกล้ที่สุด ไม่มีวันเลยถือว่ายังไม่อนุมัติ)"""
    rows = [(r["t"], r["approved"].strip().lower() == "yes") for r in events.read_calendar() if (r["kind"], r["symbol"]) == (kind, sym)]
    if not rows:
        return np.ones(len(times), bool)
    day, yes = (np.array(x) for x in zip(*rows))
    return ~yes[np.abs(day[:, None] - times).argmin(0)]


def signals(mod: ModuleType, c: Candles) -> tuple[np.ndarray, np.ndarray]:
    """สัญญาณที่ใช้ได้จริง ทั้งตอนทดสอบและตอนเดินเครื่อง: ตัดตัวที่อิงวันซึ่งเจ้าของยังไม่อนุมัติ"""
    d, stop = mod.signals(c)
    if mod.BEHAVIOR in DATED and d.any():
        d = np.where(unapproved(mod.BEHAVIOR, c.sym, c.t + HOUR), 0, d)
    return d, stop


def signal_at(mod: ModuleType, c: Candles, i: int, d: int, stop: float, usd: float) -> Signal:
    """สัญญาณหนึ่งรายการ เหรียญที่หนาแน่นกว่าได้ rank ต่ำกว่า = ได้เข้าก่อน"""
    return Signal(mod.ID, behaviors.family(mod.BEHAVIOR), c.sym, int(i), int(c.t[i]) + HOUR, int(d), float(stop), mod.HOLD,
                  normal_slip(usd), mod.RISK, rank=-int(usd))


def all_signals(w, mod: ModuleType, since: int = 0) -> list[Signal]:
    """ทุกสัญญาณของกลยุทธ์ในข้อมูลที่โหลดมา ตั้งแต่เวลา since"""
    out = []
    for sym, c in w.data.items():
        ok = w.allowed(mod.UNIVERSE, c)
        if not ok.any():
            continue
        d, stop = signals(mod, c)
        usd = w.usd(sym)
        out += [signal_at(mod, c, i, d[i], stop[i], usd[i])
                for i in np.flatnonzero((d != 0) & ok & (c.t + HOUR >= since))]
    out.sort(key=lambda s: (s.t, s.rank))
    return out


def leaks(w, mod: ModuleType, signals: list[Signal], n: int = 150) -> list[str]:
    """ตัดข้อมูลหลังแท่งสัญญาณทิ้งแล้วคำนวณใหม่ ผลต้องเหมือนเดิม ไม่เหมือน = แอบดูอนาคต"""
    rng = np.random.default_rng(7)
    picks = [(s.sym, s.i) for s in signals]
    picks = [picks[k] for k in rng.choice(len(picks), min(n, len(picks)), replace=False)] if picks else []
    syms = sorted({s for s, _ in picks}) or list(w.data)[:1]
    for _ in range(n):                                   # แท่งที่ไม่มีสัญญาณก็ต้องไม่มีสัญญาณเหมือนเดิม
        sym = syms[rng.integers(len(syms))]
        picks.append((sym, int(rng.integers(0, len(w.data[sym])))))
    bad, full = [], {}
    for sym, i in picks:
        c = w.data[sym]
        if sym not in full:
            full[sym] = mod.signals(c)
        d, stop = full[sym]
        d2, stop2 = mod.signals(c.upto(i))
        if d2[-1] != d[i] or (d[i] != 0 and not np.isclose(stop2[-1], stop[i])):
            bad.append(f"{sym} แท่ง {iso(int(c.t[i]))}")
    return bad


def mirrored(c: Candles, h: int) -> Candles:
    """แท่งชุดเดิม แต่ราคาที่เก่ากว่า h ชั่วโมงถูกกลับด้าน: ที่เคยขึ้นกลายเป็นลง แกว่งแรงเท่าเดิม ต่อกับราคาช่วงหลังพอดี"""
    m = len(c) - h
    if m <= 0:
        return c

    def flip(new: np.ndarray, old: np.ndarray, at: float) -> np.ndarray:
        return np.concatenate([at * at / old[:m], new[m:]])
    p = c.c[m - 1]
    return replace(c, o=flip(c.o, c.o, p), h=flip(c.h, c.l, p), l=flip(c.l, c.h, p), c=flip(c.c, c.c, p),
                   btc=flip(c.btc, c.btc, c.btc[m - 1]) if len(c.btc) else c.btc)


def memory(w, mod: ModuleType, signals: list[Signal], n: int = 60) -> int | None:
    """กฎนี้ตัดสินใจจากราคาย้อนหลังกี่ชั่วโมง วัดจากสิ่งที่โค้ดทำจริง ไม่ต้องเชื่อคำบอก

    กลับด้านราคาที่เก่ากว่า h ชั่วโมง สัญญาณเดิมต้องยังเกิดอย่างน้อย 9 ใน 10 ครั้ง คำตอบคือ h ที่น้อยที่สุด
    0 = ไม่ได้ดูราคา (นาฬิกาหรือปฏิทิน)   None = ต้องเห็นราคาเก่ากว่า 30 วัน
    """
    pick = np.random.default_rng(7).choice(len(signals), min(n, len(signals)), replace=False) if signals else []
    known = [(w.data[signals[k].sym].upto(signals[k].i), signals[k].d) for k in pick]
    for h in LOOKS:
        if sum(mod.signals(mirrored(c, h))[0][-1] == d for c, d in known) >= 0.9 * len(known):
            return h
    return None
