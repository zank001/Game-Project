"""เครื่องเทรดเงินจำลอง 24/7: โค้ดล้วน ไม่มี AI ไม่มีคำสั่งซื้อขายจริง

  python engine/paper_engine.py            เดินเครื่องกับราคาสด
  python engine/paper_engine.py --once     ทำหนึ่งรอบแล้วจบ

แต่ละรอบทำตามลำดับนี้เสมอ
  1. จุดตัดขาดทุน     เช็กทุกแท่งย่อยตั้งแต่รอบก่อน (หลับไปนานแค่ไหนก็ไล่ย้อนให้ครบ)
  2. ตีมูลค่าพอร์ต     เริ่มวัน/สัปดาห์ใหม่ ถ้าต่ำกว่าจุดสูงสุด 5% สร้าง STOP.flag
  3. ปิดไม้ที่ครบเวลา หรือราคาปัจจุบันเลยจุดตัดแล้ว
  4. แท่งชั่วโมงใหม่ปิด  จดทุกสัญญาณของกลยุทธ์ที่เจ้าของอนุมัติ
  5. เข้าไม้           เฉพาะสัญญาณสด ราคาสด และผ่านกำแพงความเสี่ยง ที่เหลือลง skipped.csv
  6. คิดผลของไม้ที่ไม่ได้เข้า  ด้วยต้นทุนเดียวกัน เพื่อรู้ว่าการข้ามนั้นคุ้มไหม
STOP.flag หยุดแค่ข้อ 5 จุดตัดขาดทุนและการปิดตามเวลาทำงานเสมอ
"""
from __future__ import annotations

import csv
import logging
import math
import sqlite3
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from core import events, market, passmarks  # noqa: E402
from core.costs import FEE  # noqa: E402
from core.settings import DAY, HOUR, config, iso  # noqa: E402
from core.simulate import Signal, Trade, floating, run_trade, sealed, settle, stop_fill, week_of  # noqa: E402
from engine.feed import PUBLISH, Unpublished  # noqa: E402
from engine.ledger import Ledger  # noqa: E402
from lab import strategy  # noqa: E402
from risk import risk_wall  # noqa: E402

log = logging.getLogger("engine")
STALE_MS = 60_000                 # ราคาเก่ากว่านี้ ห้ามเปิดไม้ใหม่
SPREAD_EVERY = HOUR // 2          # เก็บสเปรดของทุกเหรียญทุกครึ่งชั่วโมง
SPREAD_NEED = 24                  # ต้องมีอย่างน้อย 24 ตัวอย่าง (12 ชั่วโมง) ก่อนเปิดไม้แรก
CATCH_UP = 7 * DAY                # เปิดเครื่องหลังหลับนาน ไล่จดสัญญาณย้อนหลังไม่เกินนี้
CANDLE_GRACE = 5 * 60_000         # รอแท่งที่ตลาดส่งช้าได้ไม่เกินนี้ แล้วเดินต่อโดยไม่มีเหรียญนั้น
ASLEEP = 5 * 60_000               # เริ่มวันใหม่ช้ากว่าเที่ยงคืน UTC เกินนี้ = เครื่องหลับข้ามวันมา

WORDS = {
    "EXPIRED": "เห็นช้าเกินเวลาเข้า ไม่ไล่ราคา", "STALE": "ราคาเก่าเกิน 60 วินาทีจนหมดเวลาเข้า",
    "PAUSED": "กลยุทธ์ถูกพักเพราะผลจริงไม่ตรงคำทำนาย", "NOT_APPROVED": "เจ้าของถอนอนุมัติ หรือโค้ดถูกแก้",
    "HOLDING": "ถือเหรียญนี้อยู่แล้ว", "PAST_STOP": "ราคาเลยจุดตัดขาดทุนไปแล้ว",
    **risk_wall.WHY,
}


def words(reason: str) -> str:
    return "; ".join(WORDS.get(r, r) for r in reason.split(",") if r)


def yes_list(root: Path = ROOT) -> dict[str, object]:
    """ทุกกลยุทธ์ที่เจ้าของเขียน approved=yes: ตัวกลยุทธ์ถ้าเดินได้ หรือเหตุผลเป็นข้อความถ้าเดินไม่ได้"""
    p = root / "reports" / "winners.csv"
    if not p.exists():
        return {}
    out = {}
    with p.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["approved"].strip().lower() != "yes":
                continue
            try:
                if strategy.fingerprint(r["idea_id"]) != r["code_hash"]:
                    raise strategy.RuleError("โค้ดไม่ตรงกับตอนที่ผ่านทดสอบ")
                out[r["idea_id"]] = strategy.verify(r["idea_id"])
            except strategy.RuleError as e:
                out[r["idea_id"]] = str(e)
    return out


def approved(root: Path = ROOT) -> dict[str, object]:
    """เฉพาะตัวที่เดินได้: เจ้าของอนุมัติ โค้ดยังเป็นตัวเดียวกับตอนที่ผ่านทดสอบ และใช้กับเหรียญจำนวนเดิม"""
    got = yes_list(root)
    for k, v in got.items():
        if isinstance(v, str):
            log.error("ไม่เดินเครื่อง %s: %s", k, v)
    return {k: v for k, v in got.items() if not isinstance(v, str)}


class Engine:
    def __init__(self, feed, ledger: Ledger, strategies, root: Path = ROOT, slip_x: float = 1.0, entry_window: int | None = None):
        """strategies = ฟังก์ชันที่คืน {id: โมดูล} ถูกเรียกใหม่ทุกชั่วโมง เจ้าของอนุมัติหรือถอนเมื่อไรก็มีผลทันที"""
        self.feed, self.led, self.strategies, self.root, self.slip_x = feed, ledger, strategies, root, slip_x
        self.window = entry_window or config()["engine"]["entry_window_minutes"] * 60_000
        self.mods = strategies()
        self.dirty = True                                              # เปิดเครื่องใหม่ทุกครั้ง สร้างไฟล์รายงานใหม่จากสมุดบัญชี
        for sid in {r["strategy"] for r in ledger.rows("status='closed'")}:
            self._review(sid, feed.now())                              # เผื่อเครื่องดับก่อนรีวิวครั้งล่าสุด

    # ---------- หนึ่งรอบ ----------

    def step(self) -> None:
        now = self.feed.now()
        quotes = self.feed.quotes()
        blind = self._stops(now)
        equity = self._mark(now, quotes)
        self._exits_now(now, quotes, blind)
        self._sample_spreads(now, quotes)
        self._listen(now)
        now, quotes = self.feed.now(), self.feed.quotes()              # การดึงแท่งอาจกินเวลาเป็นนาที จึงอ่านราคาใหม่ก่อนเข้าไม้
        if not blind:                                                  # ยังไม่รู้ว่าไม้ไหนโดนตัดขาดทุนไปแล้ว ก็ยังไม่รู้ว่าเสี่ยงเพิ่มได้แค่ไหน
            self._enter(now, quotes)
        self._imagine(now)
        self.led.put(beat=now, equity=equity)
        if self.dirty:
            try:
                self.led.export(self.root / "reports", words)
                self.dirty = False
            except OSError as e:                                       # เช่นไฟล์เปิดค้างใน Excel: สมุดบัญชีครบแล้ว รายงานรอรอบหน้าได้
                log.warning("เขียนไฟล์รายงานไม่ได้ จะลองใหม่รอบหน้า (ปิดไฟล์ใน Excel ก่อน): %s", e)

    # ---------- ออก (ทำงานเสมอ) ----------

    def _as_trade(self, r) -> Trade:
        return Trade(r["strategy"], r["behavior"], r["sym"], r["d"], r["signal_t"], r["entry_t"], r["entry"], r["stop"],
                     notional=r["notional"], risk=r["used_risk"])

    def _close(self, r, raw: float, t: int, why: str) -> None:
        tr = self._as_trade(r)
        tr.exit_t, tr.why = t, why
        try:
            ft, fr = self.feed.funding(r["sym"], tr.entry_t, t)
        except Unpublished as e:
            if self.feed.now() - e.due < PUBLISH:
                raise
            (ft, fr), tr.why = e.known, why + " ขาดข้อมูล funding"
        except Exception:
            if not self.feed.gone(r["sym"]):
                raise
            ft, fr, tr.why = np.empty(0, np.int64), np.empty(0), why + " ขาดข้อมูล funding"
        settle(tr, r["entry_raw"], raw, r["used_slip"], ft, fr)
        tr.pnl = tr.net * tr.notional
        if self.led.close(r["id"], tr):
            self.dirty = True
            log.info("ปิด %s %s สุทธิ %+.3f%% (%+.2f USDT)", r["id"], tr.why, tr.net * 100, tr.pnl)
            self._review(r["strategy"], t)

    def _stops(self, now: int) -> set[str]:
        """ไล่ทุกแท่งย่อยที่ปิดแล้วตั้งแต่รอบก่อน เหมือนคำสั่งตัดขาดทุนที่วางค้างไว้ในตลาด คืนเลขไม้ที่เช็กไม่สำเร็จ"""
        blind = set()
        for r in self.led.rows("status='open'"):
            try:
                for t, o, h, l, _ in self.feed.bars(r["sym"], r["checked_t"]):
                    px = stop_fill(r["d"], r["stop"], o, h, l)
                    if px is not None:
                        self._close(r, px, t, "ตัดขาดทุน")
                        break
                    self.led.db.execute("UPDATE orders SET checked_t=? WHERE id=?", (t, r["id"]))
            except Exception as e:                                     # ไม้หนึ่งมีปัญหา ต้องไม่ขวางจุดตัดขาดทุนของไม้อื่น
                blind.add(r["id"])
                self._again("เช็กจุดตัดของ", r, e)
        return blind

    def _exits_now(self, now: int, quotes: dict, blind: set[str]) -> None:
        """ปิดที่ราคาปัจจุบัน: ครบเวลา หรือราคาเลยจุดตัดระหว่างแท่งที่ยังไม่ปิด ราคาค้างให้รอราคาสดก่อน เว้นแต่เหรียญถูกถอดไปแล้ว

        ไม้ที่ควรปิดแต่ยังปิดไม่ได้ใส่เพิ่มใน `blind` ด้วย: วงเงินเสี่ยงยังไม่คืน ไม้ใหม่จึงต้องรอ เหมือน backtest ที่ปิดก่อนเปิดเสมอ
        """
        for r in self.led.rows("status='open'"):
            q = quotes.get(r["sym"])
            try:
                if q is None or now - q.t > STALE_MS:
                    if self.feed.gone(r["sym"]):
                        self._close(r, self._final_price(r, r["id"] in blind), now, "ข้อมูลหมด")
                elif now >= r["due_t"] and r["id"] not in blind:        # ยังไม่รู้ว่าโดนตัดไปก่อนหรือยัง ห้ามสรุปว่าอยู่จนครบเวลา
                    late = (now - r["due_t"]) // 60_000
                    self._close(r, q.mid, now if late else r["due_t"], f"ครบเวลา (ช้า {late} นาที)" if late else "ครบเวลา")
                elif (q.mid - r["stop"]) * r["d"] <= 0:
                    self._close(r, q.mid, now, "ตัดขาดทุน")
            except Exception as e:
                blind.add(r["id"])
                self._again("ปิด", r, e)

    @staticmethod
    def _again(what: str, r, e: Exception) -> None:
        level = logging.INFO if isinstance(e, Unpublished) else logging.ERROR
        log.log(level, "%s %s ไม่ได้ รอบหน้าลองใหม่: %s: %s", what, r["id"], type(e).__name__, str(e)[:200])

    def _final_price(self, r, blind: bool) -> float:
        """ราคาปิดของเหรียญที่ถูกถอด ส่วนที่ไม่รู้ให้คิดว่าโดนตัดขาดทุน ไม่เดาเข้าข้างตัวเอง"""
        last = self.feed.last_price(r["sym"])
        if last is None or blind and (last - r["stop"]) * r["d"] > 0:
            return r["stop"]
        return last

    # ---------- มูลค่าพอร์ตและเบรก ----------

    def _equity(self, quotes: dict) -> float:
        total = self.led.get("cash")
        for r in self.led.rows("status='open'"):
            q = quotes.get(r["sym"])
            px = q.mid if q else self.feed.last_price(r["sym"]) or r["entry_raw"]
            total += floating(self._as_trade(r), px)
        return total

    def _mark(self, now: int, quotes: dict) -> float:
        eq, s, before = self._equity(quotes), {}, self.led.get("equity")
        for name, number, began in (("day", now // DAY, now // DAY * DAY), ("week", week_of(now), (week_of(now) * 7 - 3) * DAY)):
            if number != self.led.get(name):
                slept = before is not None and now - began > ASLEEP    # เริ่มจากพอร์ตก่อนหลับ ขาดทุนที่เกิดระหว่างหลับจึงไม่หายไปจากการนับ
                s.update({name: number, f"{name}_start": max(eq, before) if slept else eq})
        peak = max(self.led.get("peak"), eq)
        self.led.put(peak=peak, **s)
        self._seal(eq)
        if now // HOUR != (self.led.get("equity_t") or 0) // HOUR:
            self.led.db.execute("INSERT OR REPLACE INTO equity VALUES(?,?,?)", (now, eq, self.led.get("cash")))
            self.led.put(equity_t=now)
        if risk_wall.must_stop(eq, peak) and not risk_wall.stop_flag_on(self.root):
            risk_wall.raise_stop_flag(self.root, f"พอร์ต {eq:,.2f} ต่ำกว่าจุดสูงสุด {peak:,.2f} ครบ 5% ถ้าจะเดินต่อ สั่ง python desk.py accept-loss ก่อน แล้วค่อยลบไฟล์นี้", iso(now))
            log.critical("สร้าง STOP.flag: พอร์ต %.2f จุดสูงสุด %.2f", eq, peak)
        return eq

    def _seal(self, eq: float) -> None:
        """ขาดทุนถึงเพดานของวันหรือสัปดาห์: ล็อกจนหมดช่วงนั้น แม้พอร์ตจะเด้งกลับมาก่อน"""
        for k, limit, until in (("day_start", risk_wall.DAY_LOSS_LOCK, "เที่ยงคืน UTC"), ("week_start", risk_wall.WEEK_LOSS_LOCK, "วันจันทร์ UTC")):
            start = self.led.get(k)
            if math.isinf(sealed(start, eq, limit)) and not math.isinf(start):
                self.led.put(**{k: math.inf})
                log.warning("พอร์ต %.2f ต่ำกว่ายอดตั้งต้น %.2f ถึงเพดาน %.1f%% พักเปิดไม้ใหม่จนถึง%s", eq, start, limit * 100, until)

    def _sample_spreads(self, now: int, quotes: dict) -> None:
        if now - (self.led.get("spread_t") or 0) >= SPREAD_EVERY:
            self.led.add_spreads(now, {s: q for s, q in quotes.items() if now - q.t <= STALE_MS})
            self.led.put(spread_t=now)

    # ---------- สัญญาณ ----------

    def _listen(self, now: int) -> None:
        """แท่งชั่วโมงใหม่ปิดแล้ว: จดทุกสัญญาณ รวมสัญญาณที่เกิดระหว่างบอทหลับ"""
        closed = now // HOUR * HOUR
        heard = self.led.get("heard") or closed - HOUR
        if closed <= heard:
            return
        self.mods = self.strategies()
        events.read_calendar.cache_clear()                             # เจ้าของอาจเพิ่งอนุมัติวันใหม่ ไม่ต้องรอเปิดเครื่องใหม่
        since, n, late, failed = max(heard, closed - CATCH_UP), 0, [], 0
        todo = [(mod, sym) for mod in self.mods.values() for sym in self.feed.members(mod.UNIVERSE, closed)]
        for mod, sym in todo:
            try:
                c, failed = self.feed.candles(sym), 0
            except Unpublished as e:                                   # ค่า funding ออกพร้อมกันทั้งตลาด เหรียญที่เหลือก็ยังไม่มา ไม่ต้องถามซ้ำ
                log.info("%s รอบหน้าลองใหม่", e)
                late.append(sym)
                break
            except Exception as e:                                     # เหรียญเดียวมีปัญหา ข้ามไปก่อน ติดกันสามเหรียญ (หรือครบทุกเหรียญ) คือตลาดล่ม รอทั้งรอบ
                c, failed = None, failed + 1
                if failed == min(3, len(todo)):
                    raise
                log.warning("ขอแท่งของ %s ไม่ได้: %s: %s", sym, type(e).__name__, str(e)[:200])
            if c is None or c.t[-1] + HOUR < closed:
                late.append(sym)
                continue
            d, stop = strategy.signals(mod, c)
            usd = market.daily_usd(c)
            for i in np.flatnonzero((d != 0) & c.ok & (c.t + HOUR > since) & (c.t + HOUR <= closed)):
                n += self.led.hear(strategy.signal_at(mod, c, i, d[i], stop[i], usd[i]))
        if n:
            self.dirty = True
            log.info("แท่งปิด %s ได้ %d สัญญาณ", iso(closed), n)
        if late and now - closed < CANDLE_GRACE:                       # แท่งล่าสุดยังมาไม่ครบ รอบหน้าลองใหม่ ไม่ข้ามสัญญาณ
            return
        if late:
            log.warning("แท่ง %s ขาดข้อมูล: %s", iso(closed), ", ".join(sorted(set(late))))
        self.led.put(heard=closed)

    def _slip(self, r, q) -> float:
        """slippage ต่อขาถ้าเทรดที่ราคาเสนอนี้: ค่าปกติของเหรียญ หรือครึ่งสเปรดจริง อย่างไหนแพงกว่าใช้อย่างนั้น"""
        return max(q.spread / 2, r["slip"] * self.slip_x)

    def _skip(self, r, reason: str, q=None) -> None:
        """ไม่เข้าไม้นี้ ถ้ารู้ราคาเสนอตอนนั้น จดต้นทุนจริงไว้คิดผลสมมติ จะได้ไม่ดูดีเกินจริงตอนสเปรดกว้าง"""
        self.led.skip(r["id"], reason, self._slip(r, q) if q is not None else None)
        self.dirty = True
        log.info("ข้าม %s: %s", r["id"], words(reason))

    def _refuse(self, r, order: risk_wall.Order, v: risk_wall.Decision, now: int, q=None) -> None:
        """กำแพงความเสี่ยงไม่ให้เข้า: จดทั้งใน risk.log และสมุดบัญชี"""
        risk_wall.log_refusal(self.root / "reports" / "risk.log", iso(now), order, v)
        self._skip(r, ",".join(v.reasons), q)

    # ---------- เข้า ----------

    def _enter(self, now: int, quotes: dict) -> None:
        for r in self.led.rows("status='pending'"):
            q = quotes.get(r["sym"])
            fresh = q is not None and now - q.t <= STALE_MS
            expired = now - r["signal_t"] > self.window
            seen = q if fresh and not expired else None                # ราคาเสนอที่จะได้จริงถ้าเข้าตอนนี้
            if risk_wall.stop_flag_on(self.root):
                order = risk_wall.Order(r["strategy"], r["behavior"], r["sym"], r["d"], q.mid if q else 0.0, r["stop"], FEE + r["slip"], r["risk"])
                self._refuse(r, order, risk_wall.Decision(False, 0.0, 0.0, 0.0, ("STOP_FLAG",)), now, seen)
            elif r["strategy"] not in self.mods:
                self._skip(r, "NOT_APPROVED", seen)
            elif self.led.get(f"paused:{r['strategy']}"):
                self._skip(r, "PAUSED", seen)
            elif expired:
                self._skip(r, "EXPIRED" if fresh else "STALE")
            elif not fresh:
                log.warning("ราคา %s เก่าเกิน 60 วินาที รอราคาสด", r["sym"])
            elif self.led.rows("status='open' AND strategy=? AND sym=?", r["strategy"], r["sym"]):
                self._skip(r, "HOLDING", seen)
            elif (q.mid - r["stop"]) * r["d"] <= 0:
                self._skip(r, "PAST_STOP", seen)
            else:
                self._try_open(r, q, now, quotes)

    def _try_open(self, r, q, now: int, quotes: dict) -> None:
        slip = self._slip(r, q)
        order = risk_wall.Order(r["strategy"], r["behavior"], r["sym"], r["d"], q.mid, r["stop"], FEE + slip, r["risk"],
                                q.spread, self.led.spread_median(r["sym"], now, SPREAD_NEED))
        eq = self._equity(quotes)
        self._seal(eq)
        acct = risk_wall.Account(
            eq, self.led.get("peak"), self.led.get("day_start"), self.led.get("week_start"),
            tuple(risk_wall.OpenRisk(o["behavior"], o["used_risk"], o["notional"]) for o in self.led.rows("status='open'")),
            risk_wall.stop_flag_on(self.root))
        v = risk_wall.check(order, acct)
        if not v.allowed:
            self._refuse(r, order, v, now, q)
            return
        fill = q.mid * (1 + r["d"] * slip)
        if self.led.open(r["id"], entry_t=now, entry_raw=q.mid, entry=fill, used_slip=slip, notional=v.qty * fill,
                         used_risk=v.risk, due_t=r["signal_t"] + r["hold"] * HOUR, checked_t=now // 60_000 * 60_000):
            self.dirty = True
            log.info("เปิด %s %s ที่ %.8g ขนาด %.0f USDT เสี่ยง %.2f%%", r["id"], "ซื้อ" if r["d"] > 0 else "ขาย", fill, v.qty * fill, v.risk * 100)

    # ---------- เรียนรู้จากไม้ที่ไม่ได้เข้า และพักกลยุทธ์ที่ไม่ตรงคำทำนาย ----------

    def _imagine(self, now: int) -> None:
        for r in self.led.rows("status='skipped' AND why IS NULL AND signal_t+(hold+1)*?<=?", HOUR, now):
            try:
                c = self.feed.candles(r["sym"])
            except Exception:
                if self.feed.gone(r["sym"]):
                    self.led.imagine(r["id"], None, "ขาดข้อมูล")
                    self.dirty = True
                continue
            i = c.index(r["signal_t"] - HOUR) if c is not None else -1
            if i < 0 and c is not None and c.t[0] <= r["signal_t"]:
                continue                                                # แท่งยังมาไม่ถึง รอบหน้าลองใหม่
            slip = r["used_slip"] if r["used_slip"] is not None else r["slip"] * self.slip_x
            s = Signal(r["strategy"], r["behavior"], r["sym"], i, r["signal_t"], r["d"], r["stop"], r["hold"], slip, r["risk"])
            self.led.imagine(r["id"], run_trade(c, s, 1.0) if i >= 0 else None)
            self.dirty = True

    def _review(self, sid: str, now: int) -> None:
        """ทุก 20 ไม้ที่ปิด: ถูกทางไม่ถึงครึ่ง และเฉลี่ยขาดทุน = พัก พร้อมเก็บหลักฐาน"""
        every = passmarks.REVIEW_EVERY
        done = sorted(self.led.rows("status='closed' AND strategy=?", sid), key=lambda r: (r["exit_t"], r["id"]))
        n = len(done) // every * every
        if not n or self.led.db.execute("SELECT 1 FROM reviews WHERE strategy=? AND n=?", (sid, n)).fetchone():
            return
        last = done[n - every:n]
        right, avg = sum(r["move"] > 0 for r in last), float(np.mean([r["net"] for r in last]))
        pause = right < every / 2 and avg < 0
        if pause:
            self.led.put(**{f"paused:{sid}": True})
        self.led.db.execute("INSERT INTO reviews VALUES(?,?,?,?,?,?)", (sid, n, now, right, avg, int(pause)))
        path = self.root / "reports" / "reviews.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(f"- {iso(now)} UTC **{sid}** ครบ {n} ไม้: {every} ไม้ล่าสุดถูกทาง {right} เฉลี่ยสุทธิ {avg:+.3%} -> "
                    f"{'**พัก** รอเจ้าของตัดสินใจ' if pause else 'เดินต่อ'}\n")
        log.warning("รีวิว %s: ถูก %d/%d เฉลี่ย %+.3f%% %s", sid, right, every, avg * 100, "-> พัก" if pause else "")


# ---------- เดินเครื่อง ----------

def _logging() -> None:
    (ROOT / "logs").mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    fmt.converter = time.gmtime
    for h in (RotatingFileHandler(ROOT / "logs" / "engine.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"), logging.StreamHandler()):
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)


def only_one(folder: Path, name: str = "engine.lock", busy: str = "มีเครื่องเทรดเดินอยู่แล้วหนึ่งตัว") -> sqlite3.Connection:
    """กันเปิดโปรแกรมซ้อนสองตัว: จองกุญแจในไฟล์ SQLite ใช้ได้ทุกระบบ และคืนเองเมื่อโปรแกรมปิดหรือล้ม"""
    folder.mkdir(parents=True, exist_ok=True)
    key = sqlite3.connect(folder / name, timeout=0, isolation_level=None)
    try:
        key.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError:
        raise SystemExit(busy)
    return key


def main(once: bool = False) -> None:
    from engine.feed import LiveFeed
    _logging()
    key = only_one(ROOT / "state")                                       # noqa: F841  ต้องถือไว้ตลอดที่เครื่องเดิน
    cfg = config()
    led = Ledger(ROOT / "state" / "paper.db", cfg["account"]["paper_balance"])
    eng = Engine(LiveFeed(cfg["market"]["universe_size"]), led, approved)
    log.info("เริ่มเดินเครื่อง (เงินจำลอง) กลยุทธ์ที่อนุมัติ: %s", ", ".join(eng.mods) or "ยังไม่มี รอเจ้าของอนุมัติใน reports/winners.csv")
    fails = 0
    while True:
        try:
            eng.step()
            fails = 0
        except Exception as e:                                           # เน็ตหลุด ตลาดล่ม: จดไว้ รอ แล้วลองใหม่ ไม่ล้มทั้งเครื่อง
            fails += 1
            log.error("รอบนี้ไม่สำเร็จ (ครั้งที่ %d): %s: %s", fails, type(e).__name__, str(e)[:300])
            if once:
                raise
        if once:
            return
        time.sleep(min(60, cfg["engine"]["poll_seconds"] * 2 ** min(fails, 5)))      # รอไม่เกินหนึ่งนาที เพราะอาจมีไม้ที่ต้องเฝ้าจุดตัดขาดทุน


if __name__ == "__main__":
    try:
        main(once="--once" in sys.argv)
    except KeyboardInterrupt:
        log.info("หยุดโดยผู้ใช้ ไม้ที่เปิดอยู่จะถูกดูแลต่อเมื่อเปิดเครื่องใหม่")
