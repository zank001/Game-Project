"""โต๊ะควบคุมและกะกลางคืน: ปุ่มของเจ้าของ รายงานเช้า ตารางงาน กติการับไอเดียใหม่ และตัวกวาดตลาด"""
import csv
import sys
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import desk as d
from backtest import backtest as bt
from core import ideas, market, passmarks, trials
from core.settings import iso
from core.simulate import week_of
from data import scan
from engine import paper_engine as pe
from engine.feed import ReplayFeed
from engine.ledger import Ledger
from lab import strategy
from night import report, timetable
from risk import risk_wall
from tests.fake import DAY, HOUR, T0, World, result, strat, walk

BKK = ZoneInfo("Asia/Bangkok")


@pytest.fixture
def root(tmp_path, monkeypatch):
    """โฟลเดอร์บอทเปล่าๆ ที่ไม่แตะของจริง"""
    for sub in ("reports", "state", "ideas", "data"):
        (tmp_path / sub).mkdir()
    monkeypatch.setattr(d, "ROOT", tmp_path)
    monkeypatch.setattr(d, "WINNERS", tmp_path / "reports" / "winners.csv")
    monkeypatch.setattr(d, "CALENDAR", tmp_path / "data" / "calendar.csv")
    for k in ("INBOX", "SURVIVORS", "GRAVEYARD"):
        monkeypatch.setattr(ideas, k, tmp_path / "ideas" / f"{k.lower()}.md")
    return tmp_path


def owner(monkeypatch, types: str | None):
    """มีคนนั่งหน้าเครื่องและพิมพ์ `types` (None = ไม่มีคน เช่น Claude สั่งผ่านสคริปต์)"""
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: types is not None))
    monkeypatch.setattr("builtins.input", lambda _="": types)


def winner(root, id_="idea-a", approved="no", **kw):
    row = {"idea_id": id_, "behavior": "b", "code_hash": "h", "passed_utc": "2027-01-01 00:00", "research_pf": "1.30", "hidden_pf": "1.25",
           "trades": "200", "hidden_trades": "50", "evidence": "ข้อสอบซ่อน", "approved": approved, **kw}
    p = root / "reports" / "winners.csv"
    new = not p.exists()
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, bt.WIN_FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


def book(path):
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ---------- ปุ่มของเจ้าของ ----------

def test_only_a_person_at_the_keyboard_can_approve(root, monkeypatch):
    winner(root, "idea-a")
    winner(root, "idea-b")
    for typed in (None, "idea-b", ""):                                       # ไม่มีคน / พิมพ์ผิดตัว / กด Enter เฉยๆ
        owner(monkeypatch, typed)
        with pytest.raises(SystemExit):
            d.approve("idea-a")
    assert {r["approved"] for r in book(d.WINNERS)} == {"no"}
    owner(monkeypatch, "idea-a")
    d.approve("idea-a")
    assert {r["idea_id"]: r["approved"] for r in book(d.WINNERS)} == {"idea-a": "yes", "idea-b": "no"}
    assert (root / "state" / "owner.log").read_text(encoding="utf-8").split()[-1] == "idea-a"      # ใบเสร็จที่ยามใช้แยกเจ้าของออกจากสคริปต์


def test_cannot_approve_what_did_not_pass(root, monkeypatch):
    owner(monkeypatch, "idea-x")
    with pytest.raises(SystemExit, match="ยังไม่ผ่านด่าน"):
        d.approve("idea-x")


def test_approve_dates_touches_one_coin_and_skips_missing(root, monkeypatch):
    cols = ["kind", "symbol", "event_utc", "announced_utc", "status", "approved", "note", "source"]
    rows = [["token_unlock", s, "2027-01-05 00:00", "2024-01-01 00:00", st, "no", "", "https://x"] for s, st in (("ARB", "ok"), ("ARB", "missing"), ("APT", "ok"))]
    with d.CALENDAR.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows([cols, *rows])
    owner(monkeypatch, None)
    with pytest.raises(SystemExit):
        d.approve_dates("ARB")
    owner(monkeypatch, "ARB")
    d.approve_dates("ARB")
    assert [(r["symbol"], r["status"], r["approved"]) for r in book(d.CALENDAR)] == [("ARB", "ok", "yes"), ("ARB", "missing", "no"), ("APT", "ok", "no")]


def crash(root):
    """พอร์ตที่โดนเบรก 5% ไปแล้ว"""
    coins = []
    for k in range(4):
        c = walk(f"C{k}", seed=k, vol=0.002)
        for x in (c.o, c.h, c.l, c.c):
            x[240:] *= 0.55
        coins.append(c)
    feed = ReplayFeed(World(*coins), T0 + 200 * HOUR)
    mods = {f"s{k}": strat(f"s{k}", f"b{k}", every=238, hold=24, stop_pct=0.02, side=1) for k in range(4)}
    for m in mods.values():
        m.RISK = 0.0035
    eng = pe.Engine(feed, Ledger(root / "state" / "paper.db", 10_000), lambda: {}, root)
    while feed.t <= T0 + 300 * HOUR:
        if feed.t == T0 + 230 * HOUR:
            eng.strategies, eng.mods = (lambda: mods), mods
        eng.step()
        feed.t += HOUR
    return feed, eng


def test_after_the_brake_only_accept_loss_lets_the_bot_go_on(root, monkeypatch):
    feed, eng = crash(root)
    flag = risk_wall.flag_path(root)
    assert "accept-loss" in flag.read_text(encoding="utf-8")
    flag.unlink()                                                            # เจ้าของลบไฟล์อย่างเดียว
    eng.step()
    assert flag.exists()                                                     # ยังต่ำกว่าจุดสูงสุดเกิน 5% เบรกจึงกลับมา
    owner(monkeypatch, "accept")
    d.accept_loss()
    assert flag.exists()                                                     # คำสั่งนี้ไม่ลบเบรกให้ เจ้าของต้องลบเอง
    flag.unlink()
    feed.t += HOUR
    eng.step()
    assert not flag.exists() and eng.led.get("peak") == pytest.approx(eng.led.get("equity"))


def test_resume_needs_owner_and_leaves_a_trace(root, monkeypatch):
    led = Ledger(root / "state" / "paper.db", 10_000)
    led.put(**{"paused:toy": True})
    owner(monkeypatch, None)
    with pytest.raises(SystemExit):
        d.resume("toy")
    assert led.get("paused:toy") is True
    owner(monkeypatch, "toy")
    d.resume("toy")
    assert led.get("paused:toy") is False and "เจ้าของให้เดินต่อ" in (root / "reports" / "reviews.md").read_text(encoding="utf-8")


def test_stop_command_raises_the_flag(root):
    d.main(["stop", "จะไปต่างจังหวัด"])
    assert "จะไปต่างจังหวัด" in risk_wall.flag_path(root).read_text(encoding="utf-8")


# ---------- รายงาน ----------

def traded(root, hours):
    feed = ReplayFeed(World(walk("AAA", seed=5), walk("BBB", seed=6)), T0 + 170 * HOUR)
    eng = pe.Engine(feed, Ledger(root / "state" / "paper.db", 10_000), lambda: {"toy": strat()}, root)
    while feed.t <= T0 + (170 + hours) * HOUR:
        eng.step()
        feed.t += HOUR
    return feed, eng


def test_yesterday_is_the_owners_day_not_utc():
    now = int(datetime(2027, 1, 2, 1, 0, tzinfo=BKK).timestamp() * 1000)        # ตีหนึ่งกรุงเทพ = 18:00 UTC ของวันก่อน
    a, b, name = report.yesterday(now)
    assert name == "2027-01-01" and b - a == DAY and iso(a) == "2026-12-31 17:00" and b <= now


def test_summary_adds_up(root):
    feed, _ = traded(root, 100)
    led = report.ledger(root)
    a, b, _ = report.yesterday(feed.t)
    done, skip = led.rows("status='closed' AND exit_t>=? AND exit_t<?", a, b), led.rows("status='skipped' AND signal_t>=? AND signal_t<?", a, b)
    text = report.summary(feed.t, root, led)
    assert done and f"ปิด {len(done)} ไม้ ถูกทาง {sum(r['move'] > 0 for r in done)} ผลรวม {sum(r['pnl'] for r in done):+,.2f} USDT" in text
    assert f"ไม้ที่ไม่ได้เข้า: {len(skip)}" in text


def test_reports_say_missing_when_the_engine_never_ran(root):
    assert "ขาดข้อมูล" in report.summary(T0 + 40 * DAY, root, None) and "ขาดข้อมูล" in report.brief(T0 + 40 * DAY, root, None)


def test_report_screens_cannot_write_to_the_ledger(root):
    traded(root, 40)
    with pytest.raises(Exception, match="readonly"):
        report.ledger(root).put(cash=1)


def test_review_points_at_trouble(root):
    feed, eng = traded(root, 60)
    eng.led.put(beat=feed.t - 3 * HOUR)
    eng.led.db.execute("UPDATE orders SET status='open', due_t=? WHERE id=(SELECT id FROM orders WHERE status='closed' LIMIT 1)", (feed.t - 2 * HOUR,))
    text = report.review(feed.t, root, report.ledger(root))
    assert "หยุดเดินตั้งแต่" in text and "แต่ยังเปิดอยู่" in text


def test_approved_strategy_that_cannot_run_says_why(root, capsys):
    """เจ้าของอนุมัติแล้วแต่บอทไม่เดินให้ ต้องเห็นเหตุผลในสถานะ ไม่ใช่รอไม้ที่ไม่มีวันมา"""
    winner(root, "idea-a", approved="yes")
    d.status()
    assert "idea-a อนุมัติแล้วแต่ไม่เดิน: ไม่มีไฟล์ idea_a.py" in capsys.readouterr().out


def test_changing_the_paper_balance_later_is_pointed_out(root, capsys, monkeypatch):
    """สมุดบัญชีเริ่มไปแล้วด้วยเงินก้อนหนึ่ง แก้ config ทีหลังไม่มีผล ต้องบอก ไม่ใช่เงียบ"""
    feed, eng = traded(root, 60)
    monkeypatch.setattr(d, "now_ms", lambda: feed.t)
    d.status()
    assert "config.toml" not in capsys.readouterr().out
    monkeypatch.setattr(d, "config", lambda: {"account": {"timezone": "Asia/Bangkok", "paper_balance": 50_000}, "market": {"universe_size": 30}})
    d.status()
    assert "50,000" in (out := capsys.readouterr().out) and "config.toml" in out


def test_loss_lock_is_shown_until_the_day_or_week_ends(root, capsys, monkeypatch):
    feed, eng = traded(root, 60)
    eng.led.put(day_start=float("inf"), day=feed.t // DAY)
    for now, on in ((feed.t, True), (feed.t + DAY, False)):
        monkeypatch.setattr(d, "now_ms", lambda: now)
        d.status()
        assert (risk_wall.WHY["DAY_LOCK"] in capsys.readouterr().out) == on == (risk_wall.WHY["DAY_LOCK"] in report.review(now, root, report.ledger(root)))
    eng.led.put(week_start=float("inf"), week=week_of(feed.t))
    assert risk_wall.WHY["WEEK_LOCK"] in report.review(feed.t, root, report.ledger(root)) and not report.resting(report.ledger(root), feed.t + 7 * DAY)


def test_brief_has_at_most_three_decisions_most_urgent_first(root):
    feed, eng = traded(root, 60)
    eng.led.put(beat=feed.t - 3 * HOUR, **{"paused:toy": True})
    risk_wall.raise_stop_flag(root, "ทดสอบ", iso(feed.t))
    winner(root, "toy", "yes")
    winner(root, "idea-b")
    found = report.decisions(feed.t, root, report.ledger(root))
    assert len(found) == 5 and "STOP.flag" in found[0].title and "ไม่ได้เดิน" in found[1].title and "ถูกพัก" in found[2].title
    text = report.brief(feed.t, root, report.ledger(root))
    assert text.count("- หลักฐาน:") == 3 and "ยังมีอีก 2 เรื่อง" in text


def test_empty_stop_flag_made_by_hand_does_not_break_reports(root):
    risk_wall.flag_path(root).touch()
    assert "ไม่ได้ระบุเหตุผล" in report.brief(T0, root, None) and "ไม่ได้ระบุเหตุผล" in report.review(T0, root, None)


def test_brief_asks_for_approval_with_the_exact_command(root):
    winner(root, "idea-a")
    text = report.brief(T0 + 40 * DAY, root, None)
    assert "python desk.py approve idea-a" in text and "ถ้าไม่ทำอะไร: ยังไม่เทรด" in text


# ---------- ตารางงาน ----------

def names(now, done=None, stopped=False):
    return [j.name for j in timetable.due(now, done or {}, stopped)]


def test_first_start_has_no_yesterday_to_report():
    now = datetime(2027, 1, 8, 9, 30, tzinfo=ZoneInfo("Asia/Bangkok"))
    assert [j.name for j in timetable.due(now, timetable.first_day(now), False)] == ["กวาดตลาด", "ตรวจเครื่อง"]
    later = now.replace(day=9, hour=7, minute=5)
    assert {"สรุปเมื่อวาน", "เรื่องรอตัดสินใจ"} <= {j.name for j in timetable.due(later, timetable.first_day(now), False)}


def test_timetable_runs_each_slot_once_and_catches_up():
    now = datetime(2027, 1, 2, 7, 30, tzinfo=BKK)
    done = {j.name: j.slot(now).isoformat() for j in timetable.due(now, {}, False)}
    assert names(now) == ["กวาดตลาด", "ตรวจเครื่อง", "สรุปเมื่อวาน", "เรื่องรอตัดสินใจ"] and names(now, done) == []
    assert names(now.replace(hour=8, minute=13), done) == ["กวาดตลาด", "ตรวจเครื่อง"]
    assert names(datetime(2027, 1, 3, 0, 59, tzinfo=BKK), done) == ["กวาดตลาด", "ตรวจเครื่อง"]
    assert "สรุปเมื่อวาน" in names(datetime(2027, 1, 3, 1, 0, tzinfo=BKK), done)
    assert "สรุปเมื่อวาน" in names(datetime(2027, 1, 5, 23, 0, tzinfo=BKK), done)      # เครื่องดับไปสามวัน เปิดมาทำให้ทันที


def test_stop_flag_pauses_research_jobs_but_reports_still_come():
    now = datetime(2027, 1, 2, 7, 30, tzinfo=BKK)
    assert names(now, stopped=True) == ["ตรวจเครื่อง", "สรุปเมื่อวาน", "เรื่องรอตัดสินใจ"]


def test_supervisor_restarts_a_dead_engine_and_waits_longer_each_time():
    e, t, waits = timetable.Engine([sys.executable, "-c", "raise SystemExit(3)"]), 0.0, []
    for _ in range(4):
        e.watch(t)
        assert e.p is not None
        e.p.wait(20)
        e.watch(t)                                                           # เห็นว่าล้ม นัดเปิดใหม่
        assert e.p is None
        waits.append(e.again - t)
        e.watch(t + waits[-1] / 2)
        assert e.p is None                                                   # ยังไม่ถึงเวลา
        t = e.again
    assert waits == [10, 20, 40, 80]
    e.close()


# ---------- กติการับไอเดียใหม่ ----------

def card(id_="new-idea", **kw):
    f = {"behavior": "listing", "direction": "long", "พฤติกรรม": "x", "ทำไมเกิดซ้ำ": "x", "trigger": "x", "time_window": "ถือ 8 ชม.",
         "ผิดเมื่อ": "x", "signature": "listing|long|a+b", "ต่อยอดจาก": "ไม่มี", "source": "x", "score": "2+2+3+2 เหตุผล", **kw}
    return ideas.Card(id_, "ทดสอบ", f)


NIGHT = {"เกิดจากบันทึก": "skipped.csv 12 แถว", "ไม่ใช่ตัวเดิมเพราะ": "คนละสาเหตุ"}
NOW = T0 + 400 * DAY


@pytest.mark.parametrize("change, night, word", [
    ({"ผิดเมื่อ": ""}, False, "ช่องว่าง"), ({"signature": "แค่คำเดียว"}, False, "signature"),
    ({"score": "2+2+2+2 เหตุผล"}, False, "ต่ำกว่า 9"), ({"score": "เก้าเต็มสิบสอง"}, False, "score"),
    ({"behavior": "trend", "signature": "trend|both|m+n"}, False, "ตายแล้ว"),
    ({"behavior": "weekend", "signature": "weekend|short|z"}, False, "มีใบที่รออยู่แล้ว"), ({}, True, "เกิดจากบันทึก"),
    ({"behavior": "listings", "signature": "listings|long|a+b"}, False, "ไม่รู้จักพฤติกรรม"),
    ({"signature": "trend|long|a+b"}, False, "คำแรกของ signature"), ({"ต่อยอดจาก": ""}, False, "ต่อยอดจาก"),
    ({"ต่อยอดจาก": "no-such-idea"}, False, "ไม่มีไอเดียชื่อ no-such-idea"),
], ids=["ช่องว่าง", "signature ผิดแบบ", "คะแนนไม่ถึง", "ไม่มีคะแนน", "ลอกไอเดียตาย", "พฤติกรรมซ้ำ", "กะคืนไม่อ้างหลักฐาน",
        "สะกดพฤติกรรมเอง", "signature ไม่ตรงกับ behavior", "ไม่บอกว่าต่อยอดจากไหน", "อ้างไอเดียที่ไม่มี"])
def test_bad_cards_are_refused(root, change, night, word):
    ideas.add(ideas.GRAVEYARD, card("dead", behavior="trend", signature="trend|long|m+k"))
    ideas.add(ideas.INBOX, card("waiting", behavior="weekend", signature="weekend|long|q"))
    assert any(word in r for r in ideas.refuse(card(**change), night, NOW)), ideas.refuse(card(**change), night, NOW)
    assert ideas.refuse(card(**(NIGHT if night else {})), night, NOW) == []


@pytest.mark.parametrize("night, limit, by", [(False, passmarks.CARDS_PER_DAY, "scanner"), (True, passmarks.NIGHT_CARDS, "night shift")], ids=["วันละ 4", "คืนละ 3"])
def test_daily_quota(root, night, limit, by):
    for k in range(limit):
        assert ideas.refuse(card(**NIGHT), night, NOW) == []
        b = ("trend", "weekend", "funding", "attention")[k]
        ideas.add(ideas.INBOX, card(f"c{k}", behavior=b, signature=f"{b}|long|{'pqrs'[k]}", written_utc=iso(NOW), written_by=by))
    assert any("โควตา" in r for r in ideas.refuse(card(**NIGHT), night, NOW))


def test_card_command_stamps_who_and_when(root):
    f = root / "draft.md"
    ideas.write(f, [card(**NIGHT)])
    d.main(["card", str(f), "--night"])
    got = ideas.read(ideas.INBOX)[0]
    assert got["written_by"] == "night shift" and got["written_utc"]
    risk_wall.raise_stop_flag(root, "ทดสอบ", "2027-01-01 00:00")
    with pytest.raises(SystemExit, match="STOP.flag"):
        d.main(["card", str(f)])


def test_red_team_scores_without_seeing_the_lead(root, capsys):
    ideas.write(ideas.INBOX, [card(score="3+2+3+2 Lead ชอบข้อนี้มาก")])
    d.main(["blind"])
    out = capsys.readouterr().out
    assert "listing|long|a+b" in out and "Lead" not in out and "3+2+3+2" not in out


def test_night_idea_goes_to_fresh_paper_data_never_to_the_hidden_exam(root, monkeypatch):
    """ไอเดียกะคืนผ่านห้องวิจัยแล้ว: รอเจ้าของอนุมัติ และเปิดข้อสอบซ่อนไม่ได้"""
    monkeypatch.setattr(bt, "WINNERS", root / "reports" / "winners.csv")
    monkeypatch.setattr(bt, "REPORT", root / "reports" / "backtest.md")
    ideas.add(ideas.SURVIVORS, card(written_by="night shift"))
    log = {"twins": {"verdict": "ผ่าน"}}
    monkeypatch.setattr(trials, "last", lambda _id, stage: log.get(stage))
    monkeypatch.setattr(trials, "log", lambda _id, _b, stage, zone, verdict, n, *a, **k: log.update({stage: {"verdict": verdict, "code_hash": "h", "n": n, "detail": '{"pf": 1.4}'}}))
    monkeypatch.setattr(strategy, "verify", lambda _id: strat("new-idea", "new-behavior"))
    monkeypatch.setattr(strategy, "fingerprint", lambda _id: "h")
    monkeypatch.setattr(strategy, "all_signals", lambda *a, **k: [])
    monkeypatch.setattr(bt, "portfolio", lambda *a, **k: result([30, -20] * 100, step=9 * DAY))
    monkeypatch.setattr(bt, "audit", lambda *a: {})
    monkeypatch.setattr(bt, "describe", lambda *a: "")
    assert bt.run_research("new-idea", SimpleNamespace(data={}))
    row = book(bt.WINNERS)[0]
    assert (row["approved"], row["hidden_pf"]) == ("no", "") and "เงินจำลองบนข้อมูลใหม่" in row["evidence"]
    with pytest.raises(SystemExit, match="กะกลางคืนห้าม"):
        bt.run_final("new-idea")


def test_lucky_night_idea_never_reaches_the_owner(root, monkeypatch):
    """สามไม้ที่กำไรไม่ใช่หลักฐาน: ลงสุสาน ไม่ขึ้นโต๊ะเจ้าของ"""
    monkeypatch.setattr(bt, "WINNERS", root / "reports" / "winners.csv")
    monkeypatch.setattr(bt, "REPORT", root / "reports" / "backtest.md")
    ideas.add(ideas.SURVIVORS, card(written_by="night shift"))
    monkeypatch.setattr(trials, "last", lambda _id, stage: {"verdict": "ผ่าน"} if stage == "twins" else None)
    monkeypatch.setattr(trials, "log", lambda *a, **k: None)
    monkeypatch.setattr(strategy, "verify", lambda _id: strat("new-idea", "new-behavior"))
    monkeypatch.setattr(strategy, "fingerprint", lambda _id: "h")
    monkeypatch.setattr(strategy, "all_signals", lambda *a, **k: [])
    monkeypatch.setattr(bt, "portfolio", lambda *a, **k: result([30, -20, 30], step=600 * DAY))
    monkeypatch.setattr(bt, "audit", lambda *a: {})
    monkeypatch.setattr(bt, "describe", lambda *a: "")
    assert not bt.run_research("new-idea", SimpleNamespace(data={})) and not bt.WINNERS.exists()
    assert "รวม 3 ไม้ ต้อง 120" in ideas.find("new-idea", ideas.GRAVEYARD)["หลักฐาน"]


# ---------- ตัวกวาดตลาด ----------

def test_scanner_skips_old_prices_and_names_missing_sources(monkeypatch):
    coins = [walk(s, seed=k) for k, s in enumerate(("BTCUSDT", "ETHUSDT", "AAA"))]
    feed = ReplayFeed(World(*coins), T0 + 300 * HOUR)
    real = feed.quotes
    feed.quotes = lambda: {s: (q if s != "AAA" else type(q)(q.t - 11 * 60_000, q.bid, q.ask)) for s, q in real().items()}
    r = scan.scan(feed)
    assert r["coins"] == 2 and any("AAA" in m and "10 นาที" in m for m in r["missing"])
    assert any("ยอดบังคับปิดไม้: ขาด" in m for m in r["missing"]) and any("ปรับน้ำหนักดัชนี: ขาด" in m for m in r["missing"])


def test_scanner_uses_only_dates_the_owner_approved(monkeypatch):
    now = T0 + 300 * HOUR
    row = {"kind": "token_unlock", "symbol": "ARB", "t": now + 5 * HOUR, "note": "1%", "approved": "no"}
    monkeypatch.setattr(scan.events, "read_calendar", lambda *a: (row,))
    assert "ยังไม่ได้อนุมัติ" in scan.unlocks(now)
    row["approved"] = "yes"
    assert [x.symbol for x in scan.unlocks(now)] == ["ARB"]


def test_scanner_survives_one_dead_source():
    feed = ReplayFeed(World(walk("BTCUSDT"), walk("ETHUSDT", seed=1)), T0 + 300 * HOUR)
    feed.next_funding = lambda: (_ for _ in ()).throw(ConnectionError("ล่ม"))
    r = scan.scan(feed)
    assert any("จ่าย funding: ขาด ต่อแหล่งข้อมูลไม่ได้" in m for m in r["missing"]) and "ข้ามเลขกลม" in r["found"]


# ---------- ราคา BTC ข้างแท่งของเหรียญ ----------

def test_btc_beside_lines_up_hour_by_hour():
    btc, late = walk("BTCUSDT", n=100, seed=1), walk("AAA", n=60, seed=2, t0=T0 + 50 * HOUR)
    c = market.beside(late, btc)
    assert (c.btc[:50] == btc.c[50:]).all() and (c.btc[50:] != c.btc[50:]).all()
    assert (c.upto(10).btc == c.btc[:11]).all() and len(c.upto(10)) == 11
