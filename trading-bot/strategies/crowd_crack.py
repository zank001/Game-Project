"""crowd-crack: ขายเมื่อคนซื้อด้วยเงินกู้แน่นเกินไป แล้วราคาเริ่มหลุด

ใครต้องขาย   คนถือไม้ซื้อที่ใช้เงินกู้ พอราคาร่วง ตลาดบังคับปิดไม้ที่หลักประกันไม่พอ ต่อกันเป็นทอด
เห็นเมื่อไร   ณ เวลาจ่าย funding อัตราตั้งแต่ +0.05% ต่อ 8 ชม. และ 8 ชม. ล่าสุดราคาร่วงตั้งแต่ 2 เท่าของการแกว่งปกติ
เข้า          ขายที่ราคาเปิดของชั่วโมงถัดไป
จุดตัดขาดทุน   เหนือราคาปิดของแท่งสัญญาณ 4 เท่าของการแกว่งปกติต่อชั่วโมง
ออก          ครบ 16 ชม. หรือโดนจุดตัดขาดทุน

ตัวอย่างที่ต้องเข้า   HBARUSDT 4 ธ.ค. 2024 16:00 UTC funding +0.0736% และราคาร่วง 2.8 เท่าของปกติใน 8 ชม.
ตัวอย่างที่ต้องข้าม  HBARUSDT 3 ธ.ค. 2024 16:00 UTC ราคาร่วง 2.5 เท่าเหมือนกัน แต่ funding แค่ +0.0388% คนซื้อยังไม่แน่นพอ
"""
import numpy as np

from core import ta

ID = "crowd-crack"
BEHAVIOR = "crowded_longs"
UNIVERSE = "liquid"
HOLD = 16
RISK = 0.0025
SETTINGS = {"funding_per_8h": 0.0005, "drop_x_normal": 2, "stop_x_normal": 4}

HOUR = 3_600_000
LOOKBACK = 8                            # หนึ่งรอบ funding มาตรฐาน ไม่ใช่ค่าที่ปรับ


def funding_per_8h(c):
    """อัตราที่เพิ่งจ่าย ณ เวลาที่แท่งปิด เทียบเท่าต่อ 8 ชม. (บางเหรียญจ่ายทุก 1-4 ชม.) NaN = ไม่ใช่เวลาจ่าย"""
    out = np.full(len(c), np.nan)
    if len(c.ft) < 2:
        return out
    gap = np.diff(c.ft, prepend=c.ft[0] - 8 * HOUR) / HOUR
    rate, pos = c.fr * 8 / np.clip(gap, 1, 8), (c.ft - c.t[0]) // HOUR - 1
    m = (pos >= 0) & (pos < len(c))
    out[pos[m]] = rate[m]
    return out


def signals(c):
    """คืน (ทิศ, จุดตัดขาดทุน) ของทุกแท่ง ใช้เฉพาะแท่งที่ปิดแล้ว"""
    normal = ta.atr(c.h, c.l, c.c)
    with np.errstate(invalid="ignore", divide="ignore"):
        move = (c.c - ta.shift(c.c, LOOKBACK)) / ta.shift(normal, LOOKBACK)
        on = (funding_per_8h(c) >= SETTINGS["funding_per_8h"]) & (move <= -SETTINGS["drop_x_normal"])
    return np.where(on, -1, 0).astype(np.int8), c.c + SETTINGS["stop_x_normal"] * normal
