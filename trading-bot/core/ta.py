"""เครื่องมือคำนวณจากแท่งเทียน: ทุกตัวมองย้อนหลังเท่านั้น ไม่มีตัวไหนมองอนาคต

ค่าที่ตำแหน่ง i ใช้ข้อมูลถึงแท่ง i ที่ "ปิดแล้ว" เท่านั้น
ไฟล์นี้ถูกล็อกด้วยลายนิ้วมือเดียวกับไฟล์กลยุทธ์ แก้แล้วกลยุทธ์ที่อนุมัติไว้จะหยุดทำงาน
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def mean(x: np.ndarray, n: int) -> np.ndarray:
    """ค่าเฉลี่ย n แท่งล่าสุด (รวมแท่งปัจจุบัน)"""
    return pd.Series(x).rolling(n, min_periods=n).mean().to_numpy()


def total(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).rolling(n, min_periods=n).sum().to_numpy()


def highest(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).rolling(n, min_periods=n).max().to_numpy()


def lowest(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).rolling(n, min_periods=n).min().to_numpy()


def shift(x: np.ndarray, k: int) -> np.ndarray:
    """ค่าของ k แท่งก่อนหน้า (k ต้องเป็นบวก: ห้ามดึงอนาคตมาใช้)"""
    if k < 0:
        raise ValueError("shift ติดลบ = มองอนาคต")
    if k == 0:
        return x.astype(float)
    out = np.full(len(x), np.nan)
    out[k:] = x[:-k]
    return out


def atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 168, least: int | None = None) -> np.ndarray:
    """ระยะแกว่งปกติต่อชั่วโมง เฉลี่ย n ชั่วโมง (168 = 7 วัน) least = ยอมให้เหรียญใหม่ใช้เท่าที่มี ตั้งแต่กี่ชั่วโมง"""
    prev = shift(c, 1)
    prev[:1] = c[:1]
    tr = np.maximum(h, prev) - np.minimum(l, prev)
    return pd.Series(tr).rolling(n, min_periods=least or n).mean().to_numpy()


def first_in(flag: np.ndarray, n: int) -> np.ndarray:
    """เก็บเฉพาะครั้งแรก: จริงเมื่อ flag จริง และไม่มี flag จริงเลยใน n แท่งก่อนหน้า"""
    f = flag.astype(float)
    before = pd.Series(f).rolling(n, min_periods=1).sum().shift(1).fillna(0).to_numpy()
    return flag & (before == 0)
