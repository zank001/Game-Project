"""ด่าน 4 และ 5: ทดสอบย้อนหลัง แล้วสอบกับข้อมูลที่ไม่เคยเห็น

  python backtest/backtest.py --research <id>   75% แรกของประวัติ แบ่ง 3 ช่วงเวลา
  python backtest/backtest.py --final <id>      25% ท้ายที่ซ่อนไว้ เปิดได้ครั้งเดียวในชีวิตของไอเดียนั้น

กติกาเหมือนกันทั้งสองห้อง: เห็นสัญญาณตอนแท่งปิด เข้าราคาเปิดแท่งถัดไป หักค่าธรรมเนียม funding จริง และ slippage 3 เท่า
ทุกไม้ผ่านกำแพงความเสี่ยงตัวเดียวกับบอทตัวจริง ผ่านแล้วยังไม่เทรด ต้องรอเจ้าของอนุมัติใน reports/winners.csv
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import events, holdout, ideas, passmarks as pm, trials  # noqa: E402
from core.market import universe_info  # noqa: E402
from core.settings import DAY, FRESH_START, HISTORY_START, HOLDOUT_START, iso, now_ms  # noqa: E402
from core.simulate import Result, portfolio, stats  # noqa: E402
from lab import napkin, strategy  # noqa: E402
from lab.world import World  # noqa: E402
from risk.risk_wall import stop_flag_on  # noqa: E402

REPORT = ROOT / "reports" / "backtest.md"
WINNERS = ROOT / "reports" / "winners.csv"
WIN_FIELDS = ["idea_id", "behavior", "code_hash", "passed_utc", "research_pf", "hidden_pf", "trades", "hidden_trades", "evidence", "approved"]


def three_periods(r: Result, start: int = HISTORY_START, end: int = HOLDOUT_START) -> list[dict]:
    """แบ่งเวลาเป็น 3 ช่วงต่อกัน แล้วรวมกำไรของไม้ที่เข้าในแต่ละช่วง"""
    edge = np.linspace(start, end, pm.PERIODS + 1).astype(np.int64)
    out = []
    for a, b in zip(edge[:-1], edge[1:]):
        p = [t.pnl for t in r.trades if a <= t.entry_t < b]
        out.append({"from": iso(int(a))[:10], "to": iso(int(b))[:10], "trades": len(p), "pnl": float(sum(p))})
    return out


def quality_fails(s: dict, where: str) -> list[str]:
    fails = []
    if s["trades"] == 0:
        return [f"{where}: ไม่มีไม้เลย"]
    if s["net_pct"] <= 0:
        fails.append(f"{where}: รวมแล้วขาดทุน {s['net_pct']:+.2%}")
    if s["pf"] < pm.PROFIT_FACTOR:
        fails.append(f"{where}: profit factor {s['pf']:.2f} ต้อง {pm.PROFIT_FACTOR}")
    if s["mdd"] > pm.MAX_DRAWDOWN:
        fails.append(f"{where}: เคยขาดทุนจากจุดสูงสุด {s['mdd']:.1%} เกิน {pm.MAX_DRAWDOWN:.0%}")
    return fails


def research_gate(r: Result) -> tuple[list[str], dict]:
    s, periods = stats(r), three_periods(r)
    fails = quality_fails(s, "ห้องวิจัย")
    good = sum(p["pnl"] > 0 for p in periods)
    if good < pm.GOOD_PERIODS:
        fails.append(f"กำไรแค่ {good} จาก {pm.PERIODS} ช่วง ต้อง {pm.GOOD_PERIODS}")
    return fails, {**s, "periods": periods, "good_periods": good}


def sturdy(r: Result, delayed: Result, trades: int) -> tuple[list[str], dict]:
    """ข้อที่เหลือของด่านสุดท้าย: จำนวนไม้พอ เข้าช้าหนึ่งแท่งยังกำไร ตัดไม้ที่ดีที่สุดออกยังกำไร"""
    late = stats(delayed)["net_pct"]
    without_best = float(sum(sorted((t.pnl for t in r.trades), reverse=True)[pm.DROP_BEST:]))
    fails = []
    if trades < pm.TRADES_TOTAL:
        fails.append(f"รวม {trades} ไม้ ต้อง {pm.TRADES_TOTAL}")
    if late <= 0:
        fails.append(f"เข้าช้าไป 1 แท่งแล้วขาดทุน {late:+.2%}")
    if without_best <= 0:
        fails.append(f"ตัด {pm.DROP_BEST} ไม้ที่ดีที่สุดออกแล้วขาดทุน {without_best:+,.0f} USDT")
    return fails, {"delayed_net_pct": late, "without_best_3": without_best}


def final_gate(hidden: Result, delayed: Result, research_trades: int) -> tuple[list[str], dict]:
    s = stats(hidden)
    fails = quality_fails(s, "ข้อสอบซ่อน")
    if s["trades"] < pm.TRADES_HIDDEN:
        fails.append(f"ข้อสอบซ่อนมี {s['trades']} ไม้ ต้อง {pm.TRADES_HIDDEN}")
    more, extra = sturdy(hidden, delayed, s["trades"] + research_trades)
    return fails + more, {**s, **extra}


def night_gate(r: Result, delayed: Result) -> tuple[list[str], dict]:
    """ไอเดียกะกลางคืนห้ามใช้ข้อสอบซ่อน จึงต้องผ่านข้ออื่นของด่านสุดท้ายให้ครบในห้องวิจัย ก่อนไปพิสูจน์ด้วยเงินจำลอง"""
    fails, s = research_gate(r)
    more, extra = sturdy(r, delayed, s["trades"])
    return fails + more, {**s, **extra}


def delisted(w: World) -> set[str]:
    """เหรียญที่เลิกซื้อขายแล้ว ดูจากวันสุดท้ายที่มีคนซื้อขายจริง เพราะคลังราคาเติมแท่งเปล่าต่อให้บางเหรียญหลังถูกถอด"""
    info, end = universe_info(), max(int(c.t[-1]) for c in w.data.values())
    return {s for s, c in w.data.items() if info[s]["perp_last_ms"] < FRESH_START - DAY
            or end - c.t[np.flatnonzero(c.qv > 0)[-1]] > 7 * DAY}


def audit(r: Result, mod, w: World) -> dict:
    """เรื่องที่ Red team ต้องเช็ก: เหรียญที่ถูกถอด วันประกาศ และไม้ที่กระจุกวันเดียวกัน"""
    dead = delisted(w) & {t.sym for t in r.trades}
    lead = []
    if "unlock" in mod.BEHAVIOR:
        for t in r.trades:
            lead += [(t.signal_t - a) / DAY for u, a in events.unlock_times(t.sym) if 0 <= u - t.signal_t <= 2 * DAY]
    days = {}
    for t in r.trades:
        days[t.entry_t // DAY] = days.get(t.entry_t // DAY, 0) + 1
    return {"coins": len({t.sym for t in r.trades}), "delisted_coins": len(dead),
            "delisted_trades": sum(t.sym in dead for t in r.trades),
            "min_days_announced_before": round(min(lead), 1) if lead else None,
            "days_with_trades": len(days), "max_trades_same_day": max(days.values(), default=0),
            "ideas_tried_so_far": trials.ideas_tried()}


def day_block_range(r: Result, n: int = 4000) -> tuple[float, float]:
    """ช่วงที่ค่าเฉลี่ยจริงน่าจะอยู่ (90%) สุ่มทีละ "วัน" ไม่ใช่ทีละไม้ เพราะไม้วันเดียวกันมักชนะแพ้พร้อมกัน"""
    by: dict[int, list[float]] = {}
    for t in r.trades:
        by.setdefault(t.entry_t // DAY, []).append(t.net)
    if len(by) < 5:
        return float("nan"), float("nan")
    total, count = np.array([sum(v) for v in by.values()]), np.array([len(v) for v in by.values()])
    k = np.random.default_rng(11).integers(0, len(total), (n, len(total)))
    means = total[k].sum(1) / count[k].sum(1)
    return tuple(float(x) for x in np.percentile(means, [5, 95]))


def describe(title: str, fails: list[str], s: dict, r: Result, extra: dict, mod) -> str:
    lo, hi = day_block_range(r)
    rows = [f"\n## {title}: {'ผ่าน' if not fails else 'ตก'} ({iso(now_ms())} UTC)\n"]
    if fails:
        rows.append("ตกเพราะ: " + "; ".join(fails) + "\n")
    rows += ["| วัด | ค่า |", "|---|---|",
             f"| จำนวนไม้ | {s['trades']:,} |", f"| ผลรวม | {s['net_pct']:+.2%} ของพอร์ต |",
             f"| profit factor | {s['pf']:.2f} |", f"| ขาดทุนจากจุดสูงสุด | {s['mdd']:.2%} |",
             f"| ชนะ | {s['win']:.0%} |", f"| เฉลี่ยต่อไม้ | {s['avg_net']:+.3%} (ช่วง 90%: {lo:+.3%} ถึง {hi:+.3%}) |"]
    for p in s.get("periods", []):
        rows.append(f"| {p['from']} ถึง {p['to']} | {p['trades']} ไม้ {p['pnl']:+,.0f} USDT |")
    if "delayed_net_pct" in s:
        rows += [f"| เข้าช้า 1 แท่ง | {s['delayed_net_pct']:+.2%} |", f"| ตัด 3 ไม้ดีสุด | {s['without_best_3']:+,.0f} USDT |"]
    if r.brake_date:
        rows.append(f"| ถ้าเป็นบัญชีจริง เบรก 5% จะทำงาน | {iso(r.brake_date)[:10]} |")
    a = extra
    rows.append(f"| ตรวจสอบ | {a['coins']} เหรียญ (ตายแล้ว {a['delisted_coins']} ตัว {a['delisted_trades']} ไม้), "
                f"{a['days_with_trades']} วันที่มีไม้, มากสุดวันละ {a['max_trades_same_day']}, ลองมาแล้ว {a['ideas_tried_so_far']} ไอเดีย |")
    if r.refused:
        rows.append(f"| สัญญาณที่ไม่ได้เข้า | {', '.join(f'{k} {v:,}' for k, v in sorted(r.refused.items(), key=lambda x: -x[1]))} |")
    return "\n".join(rows) + "\n"


def save(text: str) -> None:
    head = "" if REPORT.exists() else "# ผลทดสอบย้อนหลัง\n"
    REPORT.parent.mkdir(exist_ok=True)
    with REPORT.open("a", encoding="utf-8") as f:
        f.write(head + text)
    print(text)


def by_night(card) -> bool:
    return card is not None and "night" in card["written_by"]


def win(idea_id: str, mod, research_pf: float, trades: int, evidence: str, hidden_pf: str = "", hidden_trades: int | str = "") -> None:
    """จดผู้ผ่านลง winners.csv โดย approved=no เสมอ เจ้าของเท่านั้นที่เปลี่ยนเป็น yes"""
    new = not WINNERS.exists()
    with WINNERS.open("a", newline="", encoding="utf-8") as f:
        out = csv.DictWriter(f, WIN_FIELDS)
        if new:
            out.writeheader()
        out.writerow({"idea_id": idea_id, "behavior": mod.BEHAVIOR, "code_hash": strategy.fingerprint(idea_id), "passed_utc": iso(now_ms()),
                      "research_pf": f"{research_pf:.2f}", "hidden_pf": hidden_pf, "trades": trades, "hidden_trades": hidden_trades,
                      "evidence": evidence, "approved": "no"})


def run_research(idea_id: str, w: World | None = None) -> bool:
    lab = trials.last(idea_id, "twins")
    if not lab or lab["verdict"] != "ผ่าน":
        raise SystemExit(f"{idea_id} ยังไม่ผ่านห้องแล็บ")
    if trials.last(idea_id, "backtest-research"):
        raise SystemExit(f"{idea_id} ทดสอบห้องวิจัยไปแล้ว")
    mod, card = strategy.verify(idea_id), ideas.find(idea_id, ideas.SURVIVORS)
    w = w or World()
    sig = strategy.all_signals(w, mod)
    r = portfolio(sig, w.data)
    fails, s = night_gate(r, portfolio(sig, w.data, delay=pm.EXTRA_DELAY_H)) if by_night(card) else research_gate(r)
    extra = audit(r, mod, w)
    trials.log(idea_id, mod.BEHAVIOR, "backtest-research", "research", "ผ่าน" if not fails else "ตก", s["trades"],
               {**{k: round(v, 6) if isinstance(v, float) else v for k, v in s.items()}, "audit": extra}, mod.SETTINGS, strategy.fingerprint(idea_id))
    save(describe(f"{idea_id} ห้องวิจัย", fails, s, r, extra, mod))
    if fails:
        ideas.bury(card, "backtest ห้องวิจัย", "; ".join(fails), ideas.SURVIVORS)
        return False
    if by_night(card):
        win(idea_id, mod, s["pf"], s["trades"], "ผ่านห้องวิจัย รอพิสูจน์ด้วยเงินจำลองบนข้อมูลใหม่")
    card.fields["status"] = "ผ่านห้องวิจัย รอเจ้าของอนุมัติ" if by_night(card) else "ผ่านห้องวิจัย รอสอบ"
    ideas.add(ideas.SURVIVORS, card)
    return True


def run_final(idea_id: str) -> bool:
    got = trials.last(idea_id, "backtest-research")
    if not got or got["verdict"] != "ผ่าน":
        raise SystemExit(f"{idea_id} ยังไม่ผ่านห้องวิจัย เปิดข้อสอบไม่ได้")
    mod, card = strategy.verify(idea_id), ideas.find(idea_id, ideas.SURVIVORS)
    fp = strategy.fingerprint(idea_id)
    if got["code_hash"] != fp:
        raise SystemExit("กลยุทธ์ไม่ใช่ตัวเดียวกับที่ผ่านห้องวิจัย")
    if by_night(card):
        raise SystemExit("ไอเดียจากกะกลางคืนห้ามใช้ข้อสอบซ่อน ให้พิสูจน์ด้วยเงินจำลองบนข้อมูลใหม่")
    research = json.loads(got["detail"])
    if old := napkin.same_events(World(), idea_id, [k for k in holdout.sat() if k != idea_id]):
        raise SystemExit(f"{idea_id} ซ้ำกับ {old[0]} ที่เคยสอบไปแล้ว (เหตุการณ์ {old[1]:.0%} เกิดที่เดียวกัน) ข้อสอบซ่อนเปิดไม่ได้อีก")
    permit = holdout.open_exam(idea_id, mod.BEHAVIOR, fp, int(got["n"]), research["pf"])
    w = World(permit, ("research", "hidden"))
    sig = [s for s in strategy.all_signals(w, mod, since=HOLDOUT_START) if s.t < FRESH_START]
    r, late = portfolio(sig, w.data), portfolio(sig, w.data, delay=pm.EXTRA_DELAY_H)
    fails, s = final_gate(r, late, int(got["n"]))
    extra = audit(r, mod, w)
    trials.log(idea_id, mod.BEHAVIOR, "backtest-final", "hidden", "ผ่าน" if not fails else "ตก", s["trades"],
               {**{k: round(v, 6) if isinstance(v, float) else v for k, v in s.items()}, "audit": extra}, mod.SETTINGS, fp)
    save(describe(f"{idea_id} ข้อสอบซ่อน", fails, s, r, extra, mod))
    if fails:
        ideas.bury(card, "ข้อสอบซ่อน", "; ".join(fails), ideas.SURVIVORS)
        return False
    win(idea_id, mod, research["pf"], int(got["n"]) + s["trades"], "ข้อสอบซ่อน", f"{s['pf']:.2f}", s["trades"])
    card.fields["status"] = "ผ่านทุกด่าน รอเจ้าของอนุมัติ"
    ideas.add(ideas.SURVIVORS, card)
    return True


if __name__ == "__main__":
    if stop_flag_on(ROOT):
        raise SystemExit("มี STOP.flag หยุดงานวิจัยทั้งหมด")
    if len(sys.argv) < 3 or sys.argv[1] not in ("--research", "--final"):
        raise SystemExit(__doc__)
    if sys.argv[1] == "--research":
        world = World()
        for k in sys.argv[2:]:
            run_research(k, world)
    else:
        for k in sys.argv[2:]:
            run_final(k)
