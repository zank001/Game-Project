"""ดาวน์โหลดราคาย้อนหลังจริงจากคลังสาธารณะของ Binance (ไม่ต้องมีบัญชี ไม่ต้องมี API key)

สิ่งที่ไฟล์นี้ทำ
  1. ดึงแท่งเทียนรายชั่วโมงและ funding rate ของ "ทุกเหรียญ" ที่เคยมีสัญญา USDT perpetual
     รวมเหรียญที่ถูกถอดออกไปแล้ว (LUNA, FTT, SRM ...) ไม่อย่างนั้นผลทดสอบจะสวยเกินจริง
  2. แยกเก็บเป็น 2 ห้องตั้งแต่ตอนเขียนไฟล์
       history/research/  75% แรก   ใช้วิจัยได้เต็มที่
       history/hidden/    25% ท้าย  ห้ามเปิดดู ยกเว้นข้อสอบครั้งสุดท้ายของ backtest/backtest.py
     ตัวสคริปต์พิมพ์แค่จำนวนแถวของห้อง hidden ไม่พิมพ์ราคา
  3. ข้อมูลหลังวันสร้างบอท (fresh) เก็บแยกอีกห้อง ใช้กับไอเดียใหม่ของกะกลางคืน

วิธีใช้
  python data/download.py            โหลดทั้งหมด (ครั้งแรกใช้เวลาหลายนาที)
  python data/download.py --symbols BTCUSDT ETHUSDT
"""
from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import zipfile
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.settings import FRESH_START, HISTORY_START, HOLDOUT_START  # noqa: E402

BUCKET = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
HIST = ROOT / "data" / "history"
HOUR = 3_600_000

_local = threading.local()


def _session() -> requests.Session:
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
    return _local.s


def _get(url: str, tries: int = 5) -> bytes:
    """ดึง URL พร้อมลองใหม่เมื่อเน็ตสะดุด"""
    for i in range(tries):
        try:
            r = _session().get(url, timeout=60)
            if r.status_code == 200:
                return r.content
            if r.status_code == 404:
                raise FileNotFoundError(url)
        except requests.RequestException:
            pass
        time.sleep(0.5 * 2**i)
    raise ConnectionError(f"ดึงไม่สำเร็จหลังลอง {tries} ครั้ง: {url}")


def list_bucket(prefix: str) -> tuple[list[str], list[str]]:
    """คืน (โฟลเดอร์ย่อย, ไฟล์) ใต้ prefix ในคลัง"""
    folders, files, marker = [], [], ""
    while True:
        q = urllib.parse.urlencode({"prefix": prefix, "delimiter": "/", "marker": marker})
        xml = _get(f"{BUCKET}?{q}").decode()
        folders += [html.unescape(x) for x in re.findall(r"<CommonPrefixes><Prefix>(.*?)</Prefix>", xml)]
        keys = [html.unescape(x) for x in re.findall(r"<Contents><Key>(.*?)</Key>", xml)]
        files += keys
        if "<IsTruncated>true" not in xml:
            return folders, files
        m = re.search(r"<NextMarker>(.*?)</NextMarker>", xml)
        marker = html.unescape(m.group(1)) if m else keys[-1]


def _read_csv(key: str, ncols: int) -> np.ndarray:
    """เปิด zip หนึ่งไฟล์ในหน่วยความจำ คืนตารางตัวเลข (ไฟล์เก่าไม่มีหัวตาราง ไฟล์ใหม่มี)"""
    raw = _get(f"{BUCKET}/{urllib.parse.quote(key)}")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0])
    skip = 0 if text[:1].isdigit() else 1
    if text.count(b"\n") <= skip and len(text.strip().splitlines()) <= skip:
        return np.empty((0, ncols))
    return np.loadtxt(io.BytesIO(text), delimiter=",", skiprows=skip, usecols=range(ncols), ndmin=2)


def _ms(ts: np.ndarray) -> np.ndarray:
    """บางไฟล์ใหม่ใช้หน่วยไมโครวินาที แปลงให้เป็นมิลลิวินาทีเหมือนกันหมด"""
    ts = ts.astype(np.int64)
    return np.where(ts > 10**14, ts // 1000, ts)


def _split_save(kind: str, sym: str, t: np.ndarray, cols: dict[str, np.ndarray]) -> dict[str, int]:
    """ตัดเป็น 3 ห้องตามเวลา แล้วเขียนไฟล์ (เขียนไฟล์ชั่วคราวก่อนเพื่อไม่ให้ได้ไฟล์ครึ่งๆ)"""
    zones = {
        "research": (HISTORY_START, HOLDOUT_START),
        "hidden": (HOLDOUT_START, FRESH_START),
        "fresh": (FRESH_START, 1 << 62),
    }
    counts = {}
    for zone, (lo, hi) in zones.items():
        m = (t >= lo) & (t < hi)
        counts[zone] = int(m.sum())
        if not counts[zone]:
            continue
        path = HIST / zone / kind / f"{sym}.npz"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp.npz")
        np.savez_compressed(tmp, t=t[m], **{k: v[m] for k, v in cols.items()})
        os.replace(tmp, path)
    return counts


def fetch_klines(sym: str, pool: ThreadPoolExecutor, last_day: str) -> dict:
    base = f"data/futures/um/monthly/klines/{sym}/1h/"
    months = [k for k in list_bucket(base)[1] if k.endswith(".zip")]
    parts = list(pool.map(lambda k: _read_csv(k, 11), months))
    last_month = months[-1][-11:-4] if months else None
    # เดือนล่าสุดที่ยังไม่มีไฟล์รวม ใช้ไฟล์รายวันแทน
    if last_month:
        y, m = map(int, last_month.split("-"))
        day = datetime(y + m // 12, m % 12 + 1, 1, tzinfo=timezone.utc)
        end = datetime.fromisoformat(last_day).replace(tzinfo=timezone.utc)
        if (end - day).days < 62:  # เหรียญที่เลิกซื้อขายไปนานแล้วไม่ต้องหาไฟล์รายวัน
            keys = []
            while day <= end:
                keys.append(f"data/futures/um/daily/klines/{sym}/1h/{sym}-1h-{day:%Y-%m-%d}.zip")
                day += timedelta(days=1)

            def daily(k):
                try:
                    return _read_csv(k, 11)
                except FileNotFoundError:
                    return np.empty((0, 11))

            parts += list(pool.map(daily, keys))
    parts = [p for p in parts if len(p)]
    if not parts:
        return {"symbol": sym, "rows": {}}
    a = np.vstack(parts)
    t = _ms(a[:, 0])
    _, idx = np.unique(t, return_index=True)
    a, t = a[idx], t[idx]
    counts = _split_save("klines", sym, t, {
        "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4],
        "qv": a[:, 7].astype(np.float32),          # มูลค่าซื้อขายเป็น USDT
        "n": a[:, 8].astype(np.int32),             # จำนวนไม้
        "tbq": a[:, 10].astype(np.float32),        # มูลค่าฝั่งไล่ซื้อ (taker buy)
    })
    return {"symbol": sym, "rows": counts, "first": int(t[0]), "last": int(t[-1])}


def fetch_funding(sym: str, pool: ThreadPoolExecutor) -> dict:
    base = f"data/futures/um/monthly/fundingRate/{sym}/"
    keys = [k for k in list_bucket(base)[1] if k.endswith(".zip")]
    parts = [p for p in pool.map(lambda k: _read_csv(k, 3), keys) if len(p)]
    if not parts:
        return {"symbol": sym, "funding_rows": {}}
    a = np.vstack(parts)
    t = _ms(a[:, 0])
    t = (t + HOUR // 2) // HOUR * HOUR  # เวลาจ่ายจริงคลาดไม่กี่วินาที ปัดเป็นชั่วโมงเต็ม
    _, idx = np.unique(t, return_index=True)
    counts = _split_save("funding", sym, t[idx], {"rate": a[idx, 2]})
    return {"symbol": sym, "funding_rows": counts}


def _worker(args) -> list[dict]:
    syms, last_day, threads = args
    out = []
    with ThreadPoolExecutor(threads) as pool:
        for s in syms:
            try:
                r = fetch_klines(s, pool, last_day)
                r.update(fetch_funding(s, pool))
            except Exception as e:  # เหรียญเดียวพังไม่ให้ล้มทั้งงาน แต่ต้องบันทึกไว้
                r = {"symbol": s, "error": f"{type(e).__name__}: {e}"}
            out.append(r)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", nargs="*", help="ระบุเหรียญ (ไม่ระบุ = ทุกเหรียญ USDT perpetual)")
    ap.add_argument("--last-day", default=(datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d"))
    ap.add_argument("--procs", type=int, default=4)
    ap.add_argument("--threads", type=int, default=8)
    a = ap.parse_args()

    syms = a.symbols
    if not syms:
        folders, _ = list_bucket("data/futures/um/monthly/klines/")
        syms = sorted(f.split("/")[-2] for f in folders if f.rstrip("/").endswith("USDT"))
    print(f"จะดาวน์โหลด {len(syms)} เหรียญ ถึงวันที่ {a.last_day}", flush=True)

    t0, chunks = time.time(), [syms[i:i + 6] for i in range(0, len(syms), 6)]
    rows, done = [], 0
    with ProcessPoolExecutor(a.procs) as ex:
        futs = [ex.submit(_worker, (c, a.last_day, a.threads)) for c in chunks]
        for f in as_completed(futs):
            rows += f.result()
            done += 1
            if done % 15 == 0 or done == len(chunks):
                print(f"  {len(rows)}/{len(syms)} เหรียญ  {time.time() - t0:.0f} วินาที", flush=True)

    errors = [r for r in rows if "error" in r]
    HIST.mkdir(parents=True, exist_ok=True)
    manifest = HIST / "manifest.json"
    old = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    old.update({r["symbol"]: r for r in rows if "error" not in r})
    manifest.write_text(json.dumps(old, indent=0, ensure_ascii=False), encoding="utf-8")
    tot = {z: sum(r.get("rows", {}).get(z, 0) for r in rows) for z in ("research", "hidden", "fresh")}
    print(f"เสร็จ: research {tot['research']:,} แท่ง | hidden {tot['hidden']:,} แท่ง (ล็อกไว้ ไม่แสดงราคา) | fresh {tot['fresh']:,} แท่ง")
    for r in errors:
        print("  ดึงไม่ได้:", r["symbol"], r["error"])


if __name__ == "__main__":
    main()
