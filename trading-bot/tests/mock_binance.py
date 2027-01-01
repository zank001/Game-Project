"""Binance ปลอมในเครื่อง: ตอบ JSON รูปแบบเดียวกับ API สาธารณะของจริง ใช้ทดสอบ LiveFeed โดยไม่ต้องต่อเน็ต

รูปแบบอ้างอิงเอกสาร USDⓈ-M Futures: /fapi/v1/time exchangeInfo klines ticker/bookTicker fundingRate premiumIndex และ /api/v3/exchangeInfo
นาฬิกาของตลาดคือ `server.t` เทสต์เป็นคนหมุน
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlparse

from core.settings import DAY, HOUR

MINUTE = 60_000
REFUSED = {"code": 0, "msg": "Service unavailable from a restricted location according to 'b. Eligibility' in https://www.binance.com/en/terms. "
                             "Please contact customer service if you believe you received this message in error."}      # ข้อความจริงที่ Binance ตอบ 2027-01-01


class MockBinance(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, world, t):
        super().__init__(("127.0.0.1", 0), Handler)
        self.w, self.t, self.calls, self.fail = world, t, [], None
        self.halted: set[str] = set()                   # เหรียญที่ถูกถอดออกจากตลาด
        self.forgets = False                            # ตลาดไม่ให้แท่งของเหรียญที่ถูกถอดแล้วด้วย
        self.funding_lag = 0                            # ตลาดประกาศค่า funding หลังเวลาจ่ายกี่มิลลิวินาที
        self.refused = False                            # ตลาดไม่ให้บริการประเทศนี้
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def exchange(self):
        """ccxt ตัวจริงที่ชี้มาที่เซิร์ฟเวอร์นี้: (futures, spot)"""
        import ccxt
        base = f"http://127.0.0.1:{self.server_address[1]}"
        fut, spot = ccxt.binanceusdm({"enableRateLimit": False}), ccxt.binance({"enableRateLimit": False})
        fut.urls["api"] = {**fut.urls["api"], "fapiPublic": base + "/fapi/v1"}
        spot.urls["api"] = {**spot.urls["api"], "public": base + "/api/v3"}
        return fut, spot


def s(x) -> str:
    return repr(float(x))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        u, srv = urlparse(self.path), self.server
        srv.calls.append(u.path)
        if srv.refused:
            return self._send(REFUSED, 451)
        if srv.fail and srv.fail in u.path:
            return self._send({"code": -1003, "msg": "Too many requests"}, 503)
        if srv.forgets and dict(parse_qsl(u.query)).get("symbol") in srv.halted:
            return self._send({"code": -1121, "msg": "Invalid symbol."}, 400)
        fn = {"/fapi/v1/time": self.time, "/fapi/v1/exchangeInfo": self.info, "/api/v3/exchangeInfo": self.info,
              "/fapi/v1/klines": self.klines, "/fapi/v1/ticker/bookTicker": self.book,
              "/fapi/v1/fundingRate": self.funding, "/fapi/v1/premiumIndex": self.premium}.get(u.path)
        self._send(fn(srv, dict(parse_qsl(u.query))) if fn else {"code": -1, "msg": "unknown path"}, 200 if fn else 404)

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def time(self, srv, q):
        return {"serverTime": srv.t}

    def info(self, srv, q):
        row = lambda sym: {"symbol": sym, "status": "SETTLING" if sym in srv.halted else "TRADING", "contractType": "PERPETUAL",   # noqa: E731
                           "quoteAsset": "USDT", "baseAsset": sym.removesuffix("USDT"), "underlyingType": "COIN"}
        return {"symbols": [row(x) for x in srv.w.data] + [{**row("BTCUSDT_270326"), "contractType": "CURRENT_QUARTER"}, {**row("SPYUSDT"), "underlyingType": "EQUITY"}]}

    def klines(self, srv, q):
        """คืนแท่งตั้งแต่ startTime (หรือล่าสุด) รวมแท่งที่ยังไม่ปิด เหมือนของจริง"""
        c, n = srv.w.data[q["symbol"]], int(q.get("limit", 500))
        step = {"1m": MINUTE, "1h": HOUR, "1d": DAY}[q["interval"]]
        first, last = int(c.t[0]) // step * step, min(srv.t, int(c.t[-1]) + HOUR - 1) // step * step
        if "startTime" in q:
            a = max(first, -(-int(q["startTime"]) // step) * step)
            last = min(last, int(q.get("endTime", 1 << 62)) // step * step, a + (n - 1) * step)
        else:
            a = max(first, last - (n - 1) * step)
        out = []
        for t in range(a, last + 1, step):
            if step == MINUTE:                          # แท่งนาที: ทั้งชั่วโมงเดินตามแท่งชั่วโมง แตะจุดต่ำ/สูงในนาทีที่ 30
                k = c.index(t // HOUR * HOUR)
                m = t % HOUR // MINUTE
                o, x = (c.o[k], c.c[k])
                h, l = (c.h[k], c.l[k]) if m == 30 else (max(o, x) if m > 30 else o, min(o, x) if m > 30 else o)
                o2 = o if m <= 30 else x
                row, v = (o2, max(h, o2), min(l, o2), x if m >= 30 else o), c.qv[k] / 60
            else:
                i, j = max(0, (t - int(c.t[0])) // HOUR), min(len(c), (t + step - int(c.t[0])) // HOUR)
                row, v = (c.o[i], c.h[i:j].max(), c.l[i:j].min(), c.c[j - 1]), c.qv[i:j].sum()
            out.append([t, *(s(z) for z in row), "1", t + step - 1, s(v), 1, "1", "1", "0"])
        return out

    def book(self, srv, q):
        out = []
        for sym, c in srv.w.data.items():
            k = c.index(srv.t // HOUR * HOUR)
            if k >= 0 and sym not in srv.halted:
                out.append({"symbol": sym, "bidPrice": s(c.o[k] * (1 - 5e-7)), "bidQty": "1", "askPrice": s(c.o[k] * (1 + 5e-7)), "askQty": "1", "time": srv.t})
        return out

    def funding(self, srv, q):
        c, n = srv.w.data[q["symbol"]], int(q.get("limit", 100))
        b = min(int(q.get("endTime", srv.t)), srv.t - srv.funding_lag)
        return [{"symbol": c.sym, "fundingTime": int(t) + 3, "fundingRate": s(r), "markPrice": "1"}       # ของจริงเวลาเพี้ยนไม่กี่มิลลิวินาที
                for t, r in zip(c.ft, c.fr) if int(q.get("startTime", 0)) <= t + 3 <= b][:n]

    def premium(self, srv, q):
        nxt = (srv.t // (8 * HOUR) + 1) * 8 * HOUR
        return [{"symbol": sym, "markPrice": "1", "lastFundingRate": "0.00050000", "nextFundingTime": nxt, "time": srv.t} for sym in srv.w.data]
