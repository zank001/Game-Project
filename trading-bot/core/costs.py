"""ต้นทุนต่อการเทรดหนึ่งขา (เข้า หรือ ออก)

ค่าธรรมเนียม: 0.05% ต่อขา = taker ระดับเริ่มต้นของ Binance USDT-M
  ที่มา: ตารางค่าธรรมเนียมสาธารณะของ Binance (VIP 0) บอทสมมติว่าเป็น taker ทุกครั้ง ไม่แอบใช้ราคา maker

slippage ปกติ: ขึ้นกับความหนาแน่นของเหรียญ (มูลค่าซื้อขายเฉลี่ยต่อวัน 7 วันล่าสุด)
  วัดเทียบกับข้อมูลซื้อขายจริงรายไม้ใน lab/measure_spread.py
ด่านทดสอบใช้ 3 เท่าของค่าปกติเสมอ (หน้า 05 ของคู่มือ)
"""
from __future__ import annotations

FEE = 0.0005
STRESS = 3.0          # ตัวคูณ slippage ในทุกด่านทดสอบ

# (มูลค่าซื้อขายต่อวันขั้นต่ำเป็น USDT, slippage ปกติต่อขา)
TIERS = (
    (2_000_000_000, 0.0001),
    (500_000_000, 0.0002),
    (100_000_000, 0.0003),
    (30_000_000, 0.0005),
    (0, 0.0010),
)


def normal_slip(daily_usd: float) -> float:
    """slippage ปกติต่อขา ของเหรียญที่ซื้อขายวันละ daily_usd"""
    for floor, slip in TIERS:
        if daily_usd >= floor:
            return slip
    return TIERS[-1][1]


def round_trip(daily_usd: float, stress: float = STRESS) -> float:
    """ต้นทุนไป-กลับโดยประมาณ (สัดส่วนของขนาดไม้)"""
    return 2 * (FEE + stress * normal_slip(daily_usd))


def funding_paid(direction: int, entry_t: int, exit_t: int, ft, fr) -> float:
    """funding ที่จ่ายสุทธิระหว่างถือ (บวก = เราจ่าย) เป็นสัดส่วนของขนาดไม้

    ฝั่ง long จ่ายเมื่ออัตราเป็นบวก ฝั่ง short รับ
    จังหวะที่เข้าไม้ตรงเวลาจ่ายพอดี นับเฉพาะเมื่อเป็นต้นทุนของเรา (คิดแบบเสียเปรียบไว้ก่อน)
    """
    if len(ft) == 0:
        return 0.0
    paid = float(direction * fr[(ft > entry_t) & (ft <= exit_t)].sum())
    at_entry = float(direction * fr[ft == entry_t].sum())
    return paid + max(0.0, at_entry)
