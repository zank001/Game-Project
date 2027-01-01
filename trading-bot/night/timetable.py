"""ตารางงานที่ไม่ต้องใช้ AI และตัวเฝ้าเครื่องเทรด: เปิดคำสั่งเดียว เดินได้ทั้งวันทั้งคืน

  python desk.py run

เครื่องเทรดเป็นโปรแกรมแยก ถ้าล้มจะเปิดให้ใหม่เอง งานตามเวลาทำครั้งเดียวต่อรอบ ถ้าเครื่องดับตอนถึงเวลา จะทำให้ทันทีที่เปิด
STOP.flag หยุดงานหาไอเดีย แต่เครื่องเทรดยังเดินเพื่อดูแลไม้ที่เปิดอยู่ และรายงานยังออกเพื่อบอกสาเหตุ
"""
from __future__ import annotations

import json
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from core.settings import ROOT, zone
from risk.risk_wall import stop_flag_on

JOB_LIMIT = 15 * 60                # งานหนึ่งใช้เวลาได้ไม่เกินนี้ (วินาที)
WARM_UP = 90                       # ให้เครื่องเทรดเดินรอบแรกก่อน รายงานจะได้ไม่บอกผิดว่าเครื่องหยุดอยู่ (วินาที)


@dataclass(frozen=True)
class Job:
    name: str
    cmd: tuple[str, ...]
    every_h: int = 0               # ทุกกี่ชั่วโมง นับจากเที่ยงคืน (0 = วันละครั้ง)
    at: tuple[int, int] = (0, 0)   # (ชั่วโมง, นาที) ถ้าทุกกี่ชั่วโมง ใช้แค่นาที
    research: bool = False         # งานหาไอเดีย: หยุดเมื่อมี STOP.flag

    def slot(self, now: datetime) -> datetime:
        """รอบล่าสุดที่ถึงเวลาแล้ว"""
        h, m = self.at
        t = now.replace(hour=now.hour // self.every_h * self.every_h if self.every_h else h, minute=m, second=0, microsecond=0)
        return t if t <= now else t - timedelta(hours=self.every_h or 24)


JOBS = (
    Job("กวาดตลาด", ("data/scan.py",), every_h=2, at=(0, 7), research=True),
    Job("ตรวจเครื่อง", ("desk.py", "review"), every_h=1, at=(0, 12)),
    Job("สรุปเมื่อวาน", ("desk.py", "summary"), at=(1, 0)),
    Job("เรื่องรอตัดสินใจ", ("desk.py", "brief"), at=(7, 0)),
)


def due(now: datetime, done: dict[str, str], stopped: bool, jobs: tuple[Job, ...] = JOBS) -> list[Job]:
    """งานที่ถึงเวลาแต่ยังไม่ได้ทำในรอบนี้"""
    return [j for j in jobs if done.get(j.name) != j.slot(now).isoformat() and not (j.research and stopped)]


def first_day(now: datetime) -> dict[str, str]:
    """เปิดครั้งแรกยังไม่มีเมื่อวานให้สรุป จึงถือว่ารายงานรายวันของวันนี้ทำแล้ว"""
    return {j.name: j.slot(now).isoformat() for j in JOBS if not j.every_h}


class Engine:
    """เครื่องเทรดที่รันอยู่ข้างๆ ล้มเมื่อไรเปิดใหม่ รอนานขึ้นถ้าล้มติดกัน"""

    def __init__(self, cmd: list[str]):
        self.cmd, self.p, self.fails, self.again, self.born = cmd, None, 0, 0.0, 0.0

    def watch(self, now: float) -> None:
        if self.p is not None and self.p.poll() is None:
            return
        if self.p is not None:
            self.fails = 0 if now - self.born > 600 else self.fails + 1
            self.again = now + min(300, 5 * 2 ** self.fails)
            print(f"เครื่องเทรดหยุด (รหัส {self.p.returncode}) เปิดใหม่ใน {self.again - now:.0f} วินาที", flush=True)
            self.p = None
        if now >= self.again:
            self.p, self.born = subprocess.Popen(self.cmd, cwd=ROOT), now

    def close(self) -> None:
        if self.p is not None and self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(20)
            except subprocess.TimeoutExpired:
                self.p.kill()


def run(root: Path = ROOT) -> None:
    from engine.paper_engine import only_one
    key = only_one(root / "state", "desk.lock", "เปิด desk.py run ไว้แล้วหนึ่งหน้าจอ")                 # noqa: F841
    book = root / "state" / "timetable.json"
    done = json.loads(book.read_text(encoding="utf-8")) if book.exists() else first_day(datetime.now(zone()))
    (root / "logs").mkdir(exist_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    engine = Engine([sys.executable, str(root / "engine" / "paper_engine.py")])
    busy: dict[str, tuple[subprocess.Popen, float]] = {}
    ready = time.monotonic() + WARM_UP
    print("เปิดโต๊ะแล้ว กด Ctrl+C เพื่อปิด", flush=True)
    try:
        with (root / "logs" / "jobs.log").open("a", encoding="utf-8") as out:
            while True:
                engine.watch(time.monotonic())
                for name, (p, t) in list(busy.items()):
                    if p.poll() is None and time.monotonic() - t > JOB_LIMIT:
                        p.kill()
                        print(f"{name}: เกิน {JOB_LIMIT // 60} นาที หยุดไว้ก่อน รอบหน้าทำใหม่", flush=True)
                    if p.poll() is not None:
                        if p.returncode:
                            print(f"{name}: ไม่สำเร็จ ดู logs/jobs.log", flush=True)
                        del busy[name]
                now = datetime.now(zone())
                for j in due(now, done, stop_flag_on(root)) if time.monotonic() > ready else ():
                    if j.name not in busy:
                        print(f"{now:%H:%M} {j.name}", flush=True)
                        busy[j.name] = (subprocess.Popen([sys.executable, *j.cmd], cwd=root, stdout=out, stderr=subprocess.STDOUT), time.monotonic())
                        done[j.name] = j.slot(now).isoformat()
                        book.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
                time.sleep(2)
    except KeyboardInterrupt:
        print("ปิดโต๊ะ", flush=True)
    finally:
        engine.close()
        for p, _ in busy.values():
            p.terminate()
