"""สร้าง data/universe.json: เหรียญไหนเทรดได้ ตั้งแต่วันไหน (ไม่มีราคาในไฟล์นี้)

กติกา "เทรดได้" ใช้ข้อมูล ณ เวลานั้นจริง ไม่เลือกย้อนหลัง
  - ต้องมีตลาด spot บน Binance แล้วในวันนั้น (ตัดหุ้นโทเคน ทองคำ และเหรียญที่มีแต่ perp)
  - ไม่ใช่ stablecoin / ทองคำ / ดัชนี
  - เหรียญที่ถูกถอดทีหลังยังอยู่ในรายการ เพราะตอนนั้นมันเทรดได้จริง
"""
from __future__ import annotations

import json
import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from data.download import BUCKET, _get, list_bucket  # noqa: E402

NOT_A_COIN = {
    "USDCUSDT": "stablecoin", "TUSDUSDT": "stablecoin", "FDUSDUSDT": "stablecoin",
    "USDPUSDT": "stablecoin", "USDEUSDT": "stablecoin", "USD1USDT": "stablecoin",
    "BUSDUSDT": "stablecoin", "DAIUSDT": "stablecoin", "EURUSDT": "เงินสกุลทั่วไป",
    "PAXGUSDT": "ทองคำ", "XAUTUSDT": "ทองคำ",
    "BTCDOMUSDT": "ดัชนี", "DEFIUSDT": "ดัชนี", "FOOTBALLUSDT": "ดัชนี", "BLUEBIRDUSDT": "ดัชนี",
}


def spot_name(perp: str) -> list[str]:
    """ชื่อฝั่ง spot ที่เป็นไปได้ (1000PEPEUSDT ฝั่ง spot คือ PEPEUSDT)"""
    names = [perp]
    base = perp[:-4]
    for pre in ("1000000", "1000", "1M"):
        if base.startswith(pre) and len(base) > len(pre):
            names.append(base[len(pre):] + "USDT")
    return names


def first_spot_day(perp: str, spot: set[str]) -> str | None:
    for s in spot_name(perp):
        if s in spot:
            q = urllib.parse.urlencode({"prefix": f"data/spot/daily/klines/{s}/1d/", "max-keys": "2"})
            m = re.search(r"-1d-(\d{4}-\d{2}-\d{2})\.zip", _get(f"{BUCKET}?{q}").decode())
            if m:
                return m.group(1)
    return None


def main() -> None:
    manifest = json.loads((ROOT / "data/history/manifest.json").read_text(encoding="utf-8"))
    spot = {f.split("/")[-2] for f in list_bucket("data/spot/daily/klines/")[0]}
    perps = sorted(s for s, r in manifest.items() if r.get("rows"))
    with ThreadPoolExecutor(16) as ex:
        days = list(ex.map(lambda p: first_spot_day(p, spot), perps))
    out, n_ok = {}, 0
    for p, d in zip(perps, days):
        row = {"perp_first_ms": manifest[p]["first"], "perp_last_ms": manifest[p]["last"], "spot_since": d}
        if p in NOT_A_COIN:
            row["excluded"] = NOT_A_COIN[p]
        elif d is None:
            row["excluded"] = "ไม่มีตลาด spot"
        else:
            n_ok += 1
        out[p] = row
    text = "{\n" + ",\n".join(f' {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}' for k, v in out.items()) + "\n}\n"
    (ROOT / "data/universe.json").write_text(text, encoding="utf-8")
    print(f"ทั้งหมด {len(out)} สัญญา | เทรดได้ {n_ok} เหรียญ | ตัดออก {len(out) - n_ok}")


if __name__ == "__main__":
    main()
