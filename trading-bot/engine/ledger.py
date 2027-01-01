"""สมุดบัญชีเงินจำลอง (SQLite) ความจริงมีที่เดียวคือที่นี่ ไฟล์ .csv ใน reports/ สร้างจากสมุดนี้ทุกครั้ง

เลขคำสั่งคำนวณจากสัญญาณ (กลยุทธ์ + เหรียญ + เวลาแท่งปิด) และเป็นกุญแจห้ามซ้ำ
บอทจะดับกลางคันหรือเปิดใหม่กี่ครั้ง สัญญาณเดียวกันก็เปิดได้ไม้เดียว ทุกการเติม (fill) บันทึกในธุรกรรมเดียวกับสถานะไม้
"""
from __future__ import annotations

import csv
import json
import os
import sqlite3
from pathlib import Path

from core.settings import DAY, iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, strategy TEXT NOT NULL, behavior TEXT NOT NULL, sym TEXT NOT NULL, d INTEGER NOT NULL,
  signal_t INTEGER NOT NULL, stop REAL NOT NULL, hold INTEGER NOT NULL, slip REAL NOT NULL, risk REAL NOT NULL, rank INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','open','closed','skipped')), reason TEXT NOT NULL DEFAULT '',
  entry_t INTEGER, entry_raw REAL, entry REAL, used_slip REAL, notional REAL, used_risk REAL, due_t INTEGER, checked_t INTEGER,
  exit_t INTEGER, exit REAL, why TEXT, move REAL, fees REAL, slip_cost REAL, funding REAL, net REAL, pnl REAL);
CREATE TABLE IF NOT EXISTS fills(
  id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), side TEXT NOT NULL, t INTEGER NOT NULL, price REAL NOT NULL, notional REAL NOT NULL);
CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS equity(t INTEGER PRIMARY KEY, equity REAL NOT NULL, cash REAL NOT NULL);
CREATE TABLE IF NOT EXISTS spreads(sym TEXT NOT NULL, t INTEGER NOT NULL, spread REAL NOT NULL, PRIMARY KEY(sym, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS reviews(strategy TEXT NOT NULL, n INTEGER NOT NULL, t INTEGER NOT NULL, right INTEGER NOT NULL,
  avg_net REAL NOT NULL, paused INTEGER NOT NULL, PRIMARY KEY(strategy, n));
CREATE INDEX IF NOT EXISTS by_status ON orders(status);
"""


def order_id(strategy: str, sym: str, signal_t: int) -> str:
    return f"{strategy}:{sym}:{iso(signal_t).replace(' ', 'T')}"


class Ledger:
    def __init__(self, path: Path, start_cash: float):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)      # เปิดธุรกรรมเองทุกครั้ง
        self.db.row_factory = sqlite3.Row
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;" + SCHEMA)
        if self.get("cash") is None:
            self.put(cash=start_cash, start_cash=start_cash, peak=start_cash)

    @classmethod
    def view(cls, path: Path) -> Ledger | None:
        """เปิดอ่านอย่างเดียว สำหรับหน้าจอสถานะและรายงาน (None = เครื่องเทรดยังไม่เคยเดิน)"""
        if not path.exists():
            return None
        led = cls.__new__(cls)
        led.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        led.db.row_factory = sqlite3.Row
        return led

    # ---------- สถานะ ----------

    def get(self, k: str, default=None):
        r = self.db.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def put(self, **kv) -> None:
        """เขียนทุกค่าในคำสั่งเดียว ดับกลางคันก็ไม่เหลือค่าครึ่งๆ กลางๆ"""
        self.db.execute(f"INSERT INTO state VALUES{','.join(['(?,?)'] * len(kv))} ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                        [x for k, v in kv.items() for x in (k, json.dumps(v))])

    def rows(self, where: str = "1", *args) -> list[sqlite3.Row]:
        return self.db.execute(f"SELECT * FROM orders WHERE {where} ORDER BY signal_t, rank, strategy, sym", args).fetchall()

    # ---------- คำสั่ง ----------

    def hear(self, s) -> bool:
        """จดสัญญาณใหม่ (คืน False ถ้าเคยจดแล้ว)"""
        cur = self.db.execute(
            "INSERT OR IGNORE INTO orders(id,strategy,behavior,sym,d,signal_t,stop,hold,slip,risk,rank,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending')",
            (order_id(s.strategy, s.sym, s.t), s.strategy, s.behavior, s.sym, s.d, s.t, s.stop, s.hold, s.slip, s.risk, s.rank))
        return cur.rowcount == 1

    def skip(self, oid: str, reason: str, used_slip: float | None = None) -> None:
        """ไม่เข้าไม้นี้ used_slip = ต้นทุนต่อขาถ้าเข้าตอนนั้น (None = ไม่เห็นราคาเสนอ)"""
        self.db.execute("UPDATE orders SET status='skipped', reason=?, used_slip=? WHERE id=? AND status='pending'", (reason, used_slip, oid))

    def open(self, oid: str, **f) -> bool:
        """เปิดไม้: สถานะกับ fill เขียนพร้อมกัน ถ้าเคยเปิดแล้วไม่ทำอะไร"""
        with self._tx():
            cur = self.db.execute(
                "UPDATE orders SET status='open', entry_t=:entry_t, entry_raw=:entry_raw, entry=:entry, used_slip=:used_slip, notional=:notional,"
                " used_risk=:used_risk, due_t=:due_t, checked_t=:checked_t WHERE id=:id AND status='pending'", {**f, "id": oid})
            if cur.rowcount != 1:
                return False
            self.db.execute("INSERT INTO fills VALUES(?,?,?,?,?,?)", (oid + "/in", oid, "in", f["entry_t"], f["entry"], f["notional"]))
        return True

    def close(self, oid: str, tr) -> bool:
        """ปิดไม้: สถานะ, fill และเงินสดเปลี่ยนพร้อมกันหรือไม่เปลี่ยนเลย"""
        with self._tx():
            cur = self.db.execute(
                "UPDATE orders SET status='closed', exit_t=?, exit=?, why=?, move=?, fees=?, slip_cost=?, funding=?, net=?, pnl=? WHERE id=? AND status='open'",
                (tr.exit_t, tr.exit, tr.why, tr.move, tr.fees, tr.slip, tr.funding, tr.net, tr.pnl, oid))
            if cur.rowcount != 1:
                return False
            self.db.execute("INSERT INTO fills VALUES(?,?,?,?,?,?)", (oid + "/out", oid, "out", tr.exit_t, tr.exit, tr.notional))
            self.put(cash=self.get("cash") + tr.pnl)
        return True

    def imagine(self, oid: str, tr, why: str = "เข้าไม่ได้") -> None:
        """ผลของไม้ที่ไม่ได้เข้า (ไม่มีเงินเกี่ยวข้อง) tr = None คือไม่มีผล เพราะ why"""
        v = (tr.exit_t, tr.entry, tr.exit, tr.why, tr.move, tr.net) if tr else (0, None, None, why, None, None)
        self.db.execute("UPDATE orders SET exit_t=?, entry=?, exit=?, why=?, move=?, net=? WHERE id=? AND status='skipped'", (*v, oid))

    def _tx(self):
        db = self.db

        class Tx:
            def __enter__(self):
                db.execute("BEGIN IMMEDIATE")

            def __exit__(self, et, *_):
                db.execute("ROLLBACK" if et else "COMMIT")
        return Tx()

    # ---------- สเปรด ----------

    def add_spreads(self, t: int, quotes: dict) -> None:
        with self._tx():
            self.db.executemany("INSERT OR REPLACE INTO spreads VALUES(?,?,?)", [(s, t, q.spread) for s, q in quotes.items()])
            self.db.execute("DELETE FROM spreads WHERE t < ?", (t - 7 * DAY,))

    def spread_median(self, sym: str, now: int, need: int) -> float | None:
        v = [r[0] for r in self.db.execute("SELECT spread FROM spreads WHERE sym=? AND t>=? ORDER BY spread", (sym, now - 7 * DAY))]
        if len(v) < need:
            return None
        k = len(v) // 2
        return v[k] if len(v) % 2 else (v[k - 1] + v[k]) / 2

    # ---------- รายงาน ----------

    def export(self, folder: Path, words) -> None:
        """สร้างไฟล์ .csv ใหม่ทั้งไฟล์จากสมุดบัญชี"""
        pct = lambda x: "" if x is None else f"{x * 100:.3f}"                     # noqa: E731
        when = lambda t: iso(t) if t else ""                                        # noqa: E731
        side = lambda d: "ขึ้น" if d > 0 else "ลง"                                   # noqa: E731
        num = lambda x: "" if x is None else f"{x:.8g}"                             # noqa: E731
        right = lambda m: "" if m is None else "ถูก" if m > 0 else "ผิด"              # noqa: E731
        trades = [{"เลขไม้": r["id"], "กลยุทธ์": r["strategy"], "เหรียญ": r["sym"], "ทำนาย": side(r["d"]), "เห็นสัญญาณ (UTC)": when(r["signal_t"]),
                   "เข้า (UTC)": when(r["entry_t"]), "ราคาเข้า": num(r["entry"]), "จุดตัดขาดทุน": num(r["stop"]), "ขนาดไม้ USDT": num(r["notional"]),
                   "ออก (UTC)": when(r["exit_t"]), "ราคาออก": num(r["exit"]), "ออกเพราะ": r["why"] or "", "ขยับตามทำนาย %": pct(r["move"]),
                   "ถูกทาง": right(r["move"]), "ต้นทุน %": pct(None if r["net"] is None else r["fees"] + r["slip_cost"] + r["funding"]),
                   "สุทธิ %": pct(r["net"]), "กำไร USDT": "" if r["pnl"] is None else f"{r['pnl']:.2f}", "สถานะ": r["status"]}
                  for r in self.rows("status IN ('open','closed')")]
        skipped = [{"เลขไม้": r["id"], "กลยุทธ์": r["strategy"], "เหรียญ": r["sym"], "ทำนาย": side(r["d"]), "เห็นสัญญาณ (UTC)": when(r["signal_t"]),
                    "ไม่เข้าเพราะ": words(r["reason"]), "ถ้าเข้า ออกเพราะ": r["why"] or "ยังไม่ครบเวลา", "ถ้าเข้า ขยับตามทำนาย %": pct(r["move"]),
                    "ถ้าเข้า ถูกทาง": right(r["move"]), "ถ้าเข้า สุทธิ %": pct(r["net"])} for r in self.rows("status='skipped'")]
        signals = [{"เวลา (UTC)": when(r["signal_t"]), "เลขไม้": r["id"], "ทำนาย": side(r["d"]), "สถานะ": r["status"], "เหตุผล": words(r["reason"])}
                   for r in self.rows()]
        for name, rows in (("paper_trades.csv", trades), ("skipped.csv", skipped), ("signals.csv", signals)):
            _write_csv(folder / name, rows)


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:            # utf-8-sig: เปิดใน Excel แล้วภาษาไทยไม่เพี้ยน
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)
