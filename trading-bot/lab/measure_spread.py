"""วัดต้นทุนสเปรดจริงจากข้อมูลซื้อขายรายไม้ (aggTrades) ของ Binance เฉพาะวันในห้องวิจัย

วิธีวัด: หาคู่ไม้ "ไล่ซื้อ" กับ "ไล่ขาย" ที่เกิดติดกันภายใน 1 วินาที
ส่วนต่างราคาของคู่นั้นหารสอง = ต้นทุนครึ่งสเปรดที่คนกดซื้อขายทันทีจ่ายจริง
ใช้ยืนยันว่าค่าใน core/costs.py ไม่ต่ำเกินจริง
"""
from __future__ import annotations

import io
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import market  # noqa: E402
from core.costs import normal_slip  # noqa: E402
from core.settings import DAY, utc_ms  # noqa: E402
from data.download import BUCKET, _get  # noqa: E402

DAYS = ["2023-06-14", "2024-09-10", "2025-02-12"]
COINS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "LINKUSDT", "AVAXUSDT", "APTUSDT", "ARBUSDT", "GALAUSDT", "DYDXUSDT", "CHZUSDT", "ZILUSDT"]


def one(job):
    sym, day = job
    raw = _get(f"{BUCKET}/data/futures/um/daily/aggTrades/{sym}/{sym}-aggTrades-{day}.zip")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0])
    lines = text[:40_000_000].split(b"\n")
    lines = lines[0 if lines[0][:1].isdigit() else 1:-1][:400_000]
    p = np.array([float(x.split(b",")[1]) for x in lines])
    t = np.array([int(x.split(b",")[5]) for x in lines])
    sell = np.array([x.rstrip().endswith((b"true", b"True")) for x in lines])
    flip = (sell[1:] != sell[:-1]) & (t[1:] - t[:-1] <= 1000)
    buy_px = np.where(sell[1:], p[:-1], p[1:])[flip]
    sell_px = np.where(sell[1:], p[1:], p[:-1])[flip]
    half = (buy_px - sell_px) / (buy_px + sell_px)
    c = market.load(sym)
    i = c.index(utc_ms(*map(int, day.split("-"))))
    usd = c.qv[i - 168:i].mean() * 24
    return sym, day, usd, float(np.median(half)), float(half.mean()), len(half)


if __name__ == "__main__":
    with ThreadPoolExecutor(8) as ex:
        rows = sorted(ex.map(one, [(s, d) for s in COINS for d in DAYS]), key=lambda r: -r[2])
    print(f"{'เหรียญ':10} {'วัน':10} {'ซื้อขาย/วัน $M':>14} {'ครึ่งสเปรดกลาง':>14} {'เฉลี่ย':>8} {'ค่าที่บอทใช้':>12}  (bp)")
    for s, d, usd, med, avg, n in rows:
        flag = "" if normal_slip(usd) >= avg else "  <-- ต่ำกว่าจริง"
        print(f"{s:10} {d:10} {usd/1e6:14,.0f} {med*1e4:14.2f} {avg*1e4:8.2f} {normal_slip(usd)*1e4:12.1f}{flag}")
