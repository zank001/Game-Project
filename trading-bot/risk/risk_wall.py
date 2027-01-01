"""กำแพงความเสี่ยง: โค้ดล้วน ไม่มี AI ทุกไม้ที่จะ "เข้า" ต้องผ่านที่นี่ก่อน

ตัวเลขด้านล่างคือเพดานทั้งหมดของบอท Claude แก้ไฟล์นี้ไม่ได้ (ดู .claude/settings.json)

  ต่อไม้              เสี่ยงไม่เกิน 0.5% ของพอร์ต คิดจากราคาเข้า จุดตัดขาดทุน และต้นทุน
  พฤติกรรมเดียวกัน     รวมกันไม่เกิน 0.5%   (3 ไอเดียที่เก็งเรื่องเดียวกัน = ไอเดียเดียว)
  ทุกไม้ที่เปิดอยู่      รวมกันไม่เกิน 1.5% และไม่เกิน 4 ไม้
  ไม่กู้               มูลค่าไม้รวมกันไม่เกินเงินในพอร์ต
  สเปรดกว้างผิดปกติ    เกิน 3 เท่าของค่ากลาง 7 วัน ไม่เข้า
  ขาดทุน 1% ในวัน (UTC) หรือ 2.5% ในสัปดาห์   หยุดเปิดไม้ใหม่
  พอร์ตต่ำกว่าจุดสูงสุด 5%                     สร้าง STOP.flag

การ "ออก" ไม่ต้องขออนุญาตใคร: จุดตัดขาดทุนและการปิดตามเวลาทำงานเสมอ แม้มี STOP.flag
ไฟล์นี้ไม่มีคำสั่งลบ STOP.flag โดยตั้งใจ คนเท่านั้นที่ลบได้
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

RISK_PER_TRADE = 0.005
RISK_PER_BEHAVIOR = 0.005
RISK_ALL_OPEN = 0.015
MAX_OPEN_TRADES = 4
DAY_LOSS_LOCK = 0.01
WEEK_LOSS_LOCK = 0.025
DRAWDOWN_STOP = 0.05
SPREAD_LIMIT_X = 3.0
MIN_NOTIONAL = 20.0           # ไม้เล็กกว่านี้ (USDT) ไม่คุ้มเปิด
_TINY = 1e-9                  # กันเศษทศนิยม

WHY = {
    "STOP_FLAG": "มี STOP.flag อยู่ ห้ามเปิดไม้ใหม่จนกว่าคนจะลบไฟล์นี้เอง",
    "DRAWDOWN": "พอร์ตต่ำกว่าจุดสูงสุด 5% แล้ว",
    "DAY_LOCK": "วันนี้ขาดทุนถึง 1% แล้ว พักจนถึงเที่ยงคืน UTC",
    "WEEK_LOCK": "สัปดาห์นี้ขาดทุนถึง 2.5% แล้ว พักจนถึงวันจันทร์ UTC",
    "MAX_OPEN": "มีไม้เปิดครบ 4 ไม้แล้ว",
    "TRADE_RISK": "ขอเสี่ยงเกิน 0.5% ต่อไม้",
    "BEHAVIOR_CAP": "พฤติกรรมนี้ใช้วงเงินเสี่ยง 0.5% เต็มแล้ว",
    "TOTAL_CAP": "ความเสี่ยงของทุกไม้รวมกันจะเกิน 1.5%",
    "WIDE_SPREAD": "สเปรดกว้างเกิน 3 เท่าของค่ากลาง 7 วัน",
    "NO_SPREAD": "ไม่มีข้อมูลสเปรดพอจะตัดสิน จึงไม่เข้า",
    "BAD_STOP": "ไม่มีจุดตัดขาดทุน จุดตัดอยู่ผิดฝั่ง หรือไม่รู้ต้นทุน",
    "NO_ROOM": "เงินที่เหลือไม่พอเปิดไม้โดยไม่กู้",
}


@dataclass(frozen=True)
class OpenRisk:
    """ไม้ที่เปิดอยู่ หรือคำสั่งที่รอเข้า: risk = สัดส่วนพอร์ตที่เสี่ยง ณ ตอนเข้า"""
    behavior: str
    risk: float
    notional: float


@dataclass(frozen=True)
class Account:
    equity: float
    peak: float
    day_start: float
    week_start: float
    open: tuple[OpenRisk, ...] = ()
    stop_flag: bool = False


@dataclass(frozen=True)
class Order:
    idea_id: str
    behavior: str
    symbol: str
    direction: int              # +1 ซื้อ, -1 ขาย
    entry: float
    stop: float
    cost_per_side: float        # ค่าธรรมเนียม + slippage ต่อขา (สัดส่วน)
    risk: float = RISK_PER_TRADE
    spread: float | None = None
    spread_median: float | None = None


@dataclass(frozen=True)
class Decision:
    allowed: bool
    qty: float
    notional: float
    risk: float
    reasons: tuple[str, ...]

    @property
    def text(self) -> str:
        return "; ".join(WHY[r] for r in self.reasons) if self.reasons else "ผ่านทุกข้อ"


def must_stop(equity: float, peak: float) -> bool:
    """ถึงเวลาดึงเบรกฉุกเฉินหรือยัง"""
    return equity <= peak * (1 - DRAWDOWN_STOP) + _TINY


def check(order: Order, acct: Account) -> Decision:
    """ตัดสินว่าให้เข้าไหม และเข้าได้กี่หน่วย ผิดข้อเดียวก็ไม่ให้เข้า"""
    bad: list[str] = []
    if acct.stop_flag:
        bad.append("STOP_FLAG")
    if must_stop(acct.equity, acct.peak):
        bad.append("DRAWDOWN")
    if acct.equity <= acct.day_start * (1 - DAY_LOSS_LOCK) + _TINY:
        bad.append("DAY_LOCK")
    if acct.equity <= acct.week_start * (1 - WEEK_LOSS_LOCK) + _TINY:
        bad.append("WEEK_LOCK")
    if len(acct.open) >= MAX_OPEN_TRADES:
        bad.append("MAX_OPEN")

    if not 0 < order.risk <= RISK_PER_TRADE + _TINY:
        bad.append("TRADE_RISK")
    same = sum(o.risk for o in acct.open if o.behavior == order.behavior)
    if same + order.risk > RISK_PER_BEHAVIOR + _TINY:
        bad.append("BEHAVIOR_CAP")
    if sum(o.risk for o in acct.open) + order.risk > RISK_ALL_OPEN + _TINY:
        bad.append("TOTAL_CAP")

    if order.spread is None or order.spread_median is None or not order.spread_median > 0 or not order.spread >= 0:
        bad.append("NO_SPREAD")
    elif order.spread > SPREAD_LIMIT_X * order.spread_median:
        bad.append("WIDE_SPREAD")

    gap = (order.entry - order.stop) * order.direction
    if order.direction not in (1, -1) or not order.entry > 0 or not order.stop > 0 or not gap > 0 or not order.cost_per_side >= 0:
        bad.append("BAD_STOP")
        return Decision(False, 0.0, 0.0, 0.0, tuple(bad))

    # ขนาดไม้: ถ้าโดนจุดตัดขาดทุน ต้องเสียไม่เกินที่ตั้งไว้ รวมค่าธรรมเนียมและ slippage ทั้งสองขา
    loss_per_unit = gap + (order.entry + order.stop) * order.cost_per_side
    qty = max(0.0, order.risk) * acct.equity / loss_per_unit
    room = acct.equity - sum(o.notional for o in acct.open)
    need = order.entry * (1 + order.cost_per_side)   # เงินที่ต้องใช้ต่อหน่วย รวมต้นทุนขาเข้า
    if qty * need > room:                            # ไม่กู้: ลดขนาดลงให้พอดีเงินที่เหลือ
        qty = max(0.0, room) / need
    notional = qty * order.entry
    if not notional >= MIN_NOTIONAL:                 # เขียนแบบนี้ ค่าที่คำนวณไม่ได้ (NaN) จึงไม่ผ่านด้วย
        bad.append("NO_ROOM")
    if bad:
        return Decision(False, 0.0, 0.0, 0.0, tuple(bad))
    return Decision(True, qty, notional, qty * loss_per_unit / acct.equity, ())


# ---------- STOP.flag ----------

def flag_path(root: Path) -> Path:
    return Path(root) / "STOP.flag"


def stop_flag_on(root: Path) -> bool:
    return flag_path(root).exists()


def raise_stop_flag(root: Path, reason: str, when: str) -> None:
    """ดึงเบรกฉุกเฉิน ถ้ามีอยู่แล้วไม่เขียนทับ (เก็บเหตุผลแรกไว้)"""
    try:
        fd = os.open(flag_path(root), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"{when} UTC\n{reason}\n\nคนเท่านั้นที่ลบไฟล์นี้ได้ ลบเมื่อคุณเข้าใจสาเหตุแล้ว\n")


def log_refusal(path: Path, when: str, order: Order, d: Decision) -> None:
    """จดทุกครั้งที่ปฏิเสธ พร้อมรหัสไอเดีย ต่อท้ายไฟล์เท่านั้น"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{when} | {order.idea_id} | {order.behavior} | {order.symbol} | "
                f"{'long' if order.direction > 0 else 'short'} | {','.join(d.reasons)} | {d.text}\n")
