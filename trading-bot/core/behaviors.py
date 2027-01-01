"""คำเรียกพฤติกรรมที่ใช้ได้ในการ์ด และตระกูลที่ใช้เพดานความเสี่ยง 0.5% ร่วมกัน

กำแพงความเสี่ยงรู้ว่า "พฤติกรรมเดียวกัน" จากชื่อเท่านั้น ถ้าสะกดต่างกันหรือตั้งชื่อใหม่ เพดานจะแยกเป็นสองก้อน
การ์ดและกลยุทธ์จึงใช้ได้เฉพาะคำในตารางนี้ พฤติกรรมใหม่จริงๆ ให้เพิ่มบรรทัด ถ้าคนที่ต้องซื้อขายเป็นกลุ่มเดียวกับบรรทัดไหน ต้องใช้ตระกูลเดียวกัน
"""
from __future__ import annotations

import re

WORDS = {                                          # คำ: (ตระกูล, ความหมาย)
    "liquidation": ("forced_close", "ตลาดบังคับปิดไม้ของคนใช้เงินกู้"),
    "funding": ("forced_close", "ค่า funding บีบให้คนถือฝั่งที่แน่นปิดไม้"),
    "crowded_longs": ("forced_close", "คนซื้อด้วยเงินกู้แน่นเกินไป"),
    "trend": ("breakout", "ไล่ตามราคาที่ทะลุกรอบ"),
    "breakout_trap": ("breakout", "คนที่ไล่ราคาทะลุกรอบติดดอย"),
    "round_number": ("round_number", "คำสั่งกองอยู่ที่เลขกลม"),
    "session_open": ("session_open", "ตลาดลอนดอนหรือนิวยอร์กเปิด"),
    "time_of_day": ("time_of_day", "ชั่วโมงหนึ่งของวันดีกว่าชั่วโมงอื่น"),
    "weekend": ("weekend", "ตลาดบางช่วงสุดสัปดาห์"),
    "options_expiry": ("options_expiry", "ออปชันหมดอายุ"),
    "macro_calendar": ("macro_calendar", "ประกาศเศรษฐกิจตามกำหนด"),
    "etf_fixing": ("etf_fixing", "ETF ซื้อขายให้ตรงราคาอ้างอิง"),
    "index_rebalance": ("index_rebalance", "กองทุนดัชนีปรับน้ำหนัก"),
    "token_unlock": ("token_unlock", "เหรียญที่ล็อกไว้ถูกปลด"),
    "listing": ("listing", "เหรียญเพิ่งเปิดซื้อขาย"),
    "attention": ("attention", "คนแห่ซื้อเหรียญที่เพิ่งพุ่ง"),
    "abnormal_day": ("abnormal_day", "วันที่ราคาขยับผิดปกติ"),
    "liquidity_provision": ("liquidity_provision", "รับซื้อขายสวนวันที่ราคาวิ่งโดยไม่มีข่าว"),
    "slow_news": ("slow_news", "เหรียญเล็กตามข่าวของเหรียญใหญ่ช้า"),
}


def known(word: str) -> bool:
    return word in WORDS


def family(word: str) -> str:
    """ชื่อที่ส่งให้กำแพงความเสี่ยง คำที่อยู่ตระกูลเดียวกันได้ชื่อเดียวกัน ไม่ว่าสะกดแบบไหน"""
    return WORDS.get(re.sub(r"[^a-z]+", "_", word.lower()).strip("_"), (word,))[0]
