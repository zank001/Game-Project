"""listing-break: ขายเหรียญใหม่ เมื่อราคาปิดหลุดจุดต่ำสุดของวันแรกเป็นครั้งแรก

ใครต้องขาย   คนได้เหรียญแจกฟรีมีต้นทุนเกือบศูนย์ ส่วนคนซื้อวันเปิดขาดทุนพร้อมกันทุกคน ณ จุดนี้
เห็นเมื่อไร   แท่งชั่วโมงปิดต่ำกว่าจุดต่ำสุดของ 24 ชม. แรก ภายใน 30 วันหลังเปิดสัญญา perp (ครั้งแรกครั้งเดียว)
เข้า          ขายที่ราคาเปิดของชั่วโมงถัดไป
จุดตัดขาดทุน   เหนือราคาปิดของแท่งสัญญาณ 6 เท่าของการแกว่งปกติต่อชั่วโมง
ออก          ครบ 24 ชม. หรือโดนจุดตัดขาดทุน

ตัวอย่างที่ต้องเข้า   NILUSDT 25 มี.ค. 2025 17:00 UTC ปิด 0.6310 ต่ำกว่าจุดต่ำวันแรก 0.6635
ตัวอย่างที่ต้องข้าม  NILUSDT 25 มี.ค. 2025 16:00 UTC ไส้เทียนแตะ 0.6537 แต่ปิด 0.6652 ยังอยู่เหนือจุดต่ำ ถือว่ายังไม่หลุด
"""
import numpy as np

from core import ta

ID = "listing-break"
BEHAVIOR = "listing"
UNIVERSE = "any"
HOLD = 24
RISK = 0.0025
SETTINGS = {"first_hours": 24, "days_after_listing": 30, "stop_x_normal": 6}

HISTORY_EDGE = 1_580_515_200_000        # 2020-02-01 เหรียญที่ข้อมูลเริ่มก่อนนี้ ไม่รู้วันเปิดจริง


def signals(c):
    """คืน (ทิศ, จุดตัดขาดทุน) ของทุกแท่ง ใช้เฉพาะแท่งที่ปิดแล้ว"""
    first, last = SETTINGS["first_hours"], SETTINGS["days_after_listing"] * 24
    d, stop = np.zeros(len(c), np.int8), np.full(len(c), np.nan)
    if len(c) <= first or c.t[0] < HISTORY_EDGE:
        return d, stop
    below = np.flatnonzero(c.c[first:last] < c.l[:first].min())
    if len(below):
        i = first + below[0]
        d[i] = -1
        stop[i] = c.c[i] + SETTINGS["stop_x_normal"] * ta.atr(c.h, c.l, c.c, least=24)[i]
    return d, stop
