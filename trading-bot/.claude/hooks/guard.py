"""ยามของบอท: Claude Code เรียกไฟล์นี้ก่อนและหลังใช้เครื่องมือทุกครั้ง

  guard.py pre    ก่อนใช้: ขวางสิ่งที่ CLAUDE.md ห้าม เช่น ลบ STOP.flag แก้ risk/ อ่าน .env เปิดข้อมูลซ่อน อนุมัติแทนเจ้าของ
  guard.py post   หลังใช้: จด logs/claude.log เช็กว่าการทดสอบถูกนับใน trials.csv และคืน STOP.flag ถ้าหายไประหว่างคำสั่ง

ยามตัดสินจากข้อความของคำสั่ง จึงกันการพลั้งมือได้ดี แต่ไม่ใช่กำแพงกันคนที่ตั้งใจเลี่ยง ชั้นอื่นที่ช่วยกัน:
กฎ deny ใน settings.json, การคืน STOP.flag ข้างล่าง, ใบอนุญาตเปิดข้อสอบใน core/holdout.py และลายนิ้วมือกลยุทธ์ใน engine/
ใช้เฉพาะไลบรารีมาตรฐาน เพราะต้องทำงานได้ก่อนติดตั้งอะไรทั้งสิ้น
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import time
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FLAG = ROOT / "STOP.flag"

# ห้ามทั้งอ่านและเขียน
SEALED = {
    ".env": "ไฟล์ความลับ ห้ามอ่าน บอทนี้ไม่ต้องใช้รหัสอะไรเลย",
    "data/history/hidden": "ข้อมูล 25% ท้ายถูกซ่อน เปิดได้ทางเดียวคือ python backtest/backtest.py --final <id> และได้ครั้งเดียวต่อไอเดีย",
}
# อ่านได้ ห้ามเขียน
PROGRAM = "ไฟล์นี้เขียนโดยโปรแกรมเท่านั้น ห้ามแก้ด้วยมือ"
FROZEN = {
    "STOP.flag": 'คนเท่านั้นที่ลบหรือแก้ STOP.flag ได้ ถ้าจะดึงเบรก ใช้ python desk.py stop "เหตุผล"',
    "risk": "กำแพงความเสี่ยงถูกล็อก เจ้าของเท่านั้นที่แก้ได้",
    "core/passmarks.py": "เกณฑ์ผ่านตั้งไว้ก่อนทดสอบ ห้ามแก้ระหว่างทาง",
    "reports/winners.csv": "โปรแกรมเป็นคนจดผู้ผ่านด่าน และเจ้าของเท่านั้นที่อนุมัติ (python desk.py approve <id>)",
    "strategies/LOCKS.json": "ลายนิ้วมือของกลยุทธ์ ล็อกด้วย python lab/lab.py lock <id> เท่านั้น",
    ".claude/settings.json": "ตัวล็อกของบอท เจ้าของเท่านั้นที่แก้ได้", ".claude/hooks": "ตัวล็อกของบอท เจ้าของเท่านั้นที่แก้ได้",
    **dict.fromkeys(("reports/trials.csv", "reports/holdout_ledger.csv", "reports/risk.log", "reports/napkin_events.csv",
                     "reports/paper_trades.csv", "reports/skipped.csv", "ideas/graveyard.md", "ideas/survivors.md", "state", "logs"), PROGRAM),
}
CALENDAR = "data/calendar.csv"

READERS = set("cat head tail less more grep egrep fgrep rg ls stat file wc diff cmp sort uniq cut tr nl od xxd md5sum sha256sum test [ [[ "
              "basename dirname realpath readlink du tree jq column sed awk find cd pushd popd pwd which type dir gc "
              "get-content get-childitem select-string test-path".split())
TEXT = {"echo", "printf", "true", "false", ":", "export", "write-output", "#"}                    # พิมพ์ข้อความเฉยๆ
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "for", "case", "esac", "in"}
WRAPPERS = {"sudo", "env", "time", "nohup", "command", "exec", "xargs", "timeout", "nice", "stdbuf", "builtin", "setsid"}
WIPERS = {"rm", "rmdir", "shred", "mv", "chmod", "chown", "rsync", "remove-item", "move-item", "del", "rd", "ri"}
COPIERS = {"cp", "tar", "zip", "rsync", "scp", "7z", "mv", "copy-item"}
GIT_READ = {"status", "diff", "log", "show", "blame", "grep", "ls-files", "rev-parse", "describe", "shortlog", "cat-file", "check-ignore"}
GIT_SAVE = {"add", "commit", "push", "fetch", "branch", "tag", "remote", "config", "notes"}
SHELLS, PYTHONS = {"bash", "sh", "zsh", "dash", "eval", "pwsh", "powershell"}, re.compile(r"^(python[\d.]*|py|pypy3?)$")
OTHER_CODE = {"node", "perl", "ruby", "php", "osascript"}

OWNER_ONLY = {"approve", "approve-dates", "resume", "accept-loss"}
ORDERS = re.compile(r"create_\w*order|createOrder|fapiPrivate|privatePost|api_?key\s*[\"']?\s*[:=]|api_?secret", re.I)
OPEN_EXAM = re.compile(r"history\W+hidden|zones\s*=[^\n]*hidden|open_exam|_issued|ExamPermit|[\"'/]\.env\b(?!\.example)|data/history[\"']?\)?\.?(?:/\*\*|r?glob|iterdir)")
GUARDED = re.compile(r"STOP\.flag|flag_path\(|[\"'/]risk[\"'/]|passmarks\.py|winners\.csv|calendar\.csv|LOCKS\.json|trials\.csv|holdout_ledger|risk\.log"
                     r"|paper\.db|graveyard\.md|survivors\.md|\.claude/(?:hooks|settings)|guard\.py")
WRITES = re.compile(r"\b(?:unlink|remove|rmtree|renames?|move|truncate|write_text|write_bytes|writelines|touch|chmod|symlink_to|copy\w*|system|Popen|executescript)\s*\("
                    r"|os\.replace|subprocess|\.replace\(\s*[\w.]+\s*\)|open\([^)]*[\"'][wax]|\bUPDATE\b|\bDELETE\b|writeFile|unlinkSync|rmSync")
RED_SCRIPTS = re.compile(r"^(lab/(facts|napkin|score)\.py|lab/lab\.py|backtest/backtest\.py|desk\.py)$")


class Deny(Exception):
    """เหตุผลที่ไม่ให้ทำ"""


# ---------- ไฟล์นี้อยู่ในเขตคุ้มครองไหม ----------

def locked_strategies() -> dict[str, str]:
    try:
        book = json.loads((ROOT / "strategies" / "LOCKS.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {f"strategies/{k.replace('-', '_')}.py": f"กฎของ {k} ล็อกแล้ว ถ้ากฎผิดให้เขียนการ์ดใหม่ ไม่แก้ตัวเดิม" for k in book}


def zones(word: str, cwd: Path) -> list[tuple[str, bool, str, str]]:
    """คำนี้ชี้ไปถึงของคุ้มครองชิ้นไหน: [(ชื่อ, ห้ามอ่านด้วยไหม, "ใน" หรือ "เหนือ", เหตุผล)] เข้าใจ * ? {a,b} ~ และ symlink"""
    if m := re.match(r"^(.*?)\{([^{}]*,[^{}]*)\}(.*)$", word):
        return [z for part in m[2].split(",") for z in zones(m[1] + part + m[3], cwd)]
    word = re.sub(r"^(?:file://|[\w-]+=(?=[./~\w]))", "", os.path.expanduser(word))
    word = re.sub(r"\$\{?(?:PWD|CLAUDE_PROJECT_DIR)\}?", lambda _: str(cwd), word)
    if not word or "\0" in word:
        return []
    path = os.path.normpath(os.path.join(cwd, word))
    if not any(ch in path for ch in "*?["):
        path = os.path.realpath(path)
    parts, out = Path(path.lower()).parts, []
    for name, sealed, why in [(k, True, v) for k, v in SEALED.items()] + [(k, False, v) for k, v in {**FROZEN, **locked_strategies()}.items()]:
        node = Path(str(ROOT / name).lower()).parts
        hit = all(p == "**" or fnmatchcase(n, p) for n, p in zip(node, parts))
        if name == ".env":                                       # .env.local และ .env ในโฟลเดอร์ย่อยก็นับ แต่ .env.example ไม่ใช่ความลับ
            inside = str(path).lower().startswith(str(ROOT).lower()) and fnmatchcase(parts[-1], ".env*") and not parts[-1].endswith((".example", ".sample"))
            out += [(name, True, "ใน", why)] if inside else []
        elif hit and "__pycache__" not in parts:
            out.append((name, sealed, "ใน" if len(parts) >= len(node) else "เหนือ", why))
    return out


def wide(name: str, why: str) -> str:
    """เหตุผลเมื่อคำสั่งกวาดทั้งโฟลเดอร์ที่มีของคุ้มครองอยู่ข้างใน"""
    return f"คำสั่งนี้กวาดไปถึง {name} ด้วย ให้ระบุเฉพาะไฟล์ที่ต้องการ ({why})"


def must_not_write(word: str, cwd: Path) -> None:
    for _, _, side, why in zones(word, cwd):
        if side == "ใน":
            raise Deny(why)
    if Path(os.path.normpath(os.path.join(cwd, word))) == ROOT / CALENDAR:
        raise Deny("แก้ data/calendar.csv ด้วยเครื่องมือ Edit เท่านั้น และปล่อย approved เป็น no ให้เจ้าของเป็นคนอนุมัติ")


# ---------- เครื่องมือแก้ไฟล์ ----------

def approvals(text: str) -> set[tuple]:
    return {(r.get("symbol"), r.get("event_utc")) for r in csv.DictReader(io.StringIO(text)) if (r.get("approved") or "").strip().lower() == "yes"}


def file_tool(tool: str, a: dict, cwd: Path) -> None:
    target = a.get("file_path") or a.get("notebook_path") or a.get("path") or str(cwd)
    hits = [z for z in zones(target, cwd) if z[2] == "ใน"]
    if tool in ("Read", "Grep", "Glob"):
        hits += [z for z in zones(a["pattern"] if tool == "Glob" and a.get("pattern") else ".", Path(target) if Path(target).is_dir() else cwd) if z[2] == "ใน"]
        for _, sealed, _, why in hits:
            if sealed:
                raise Deny(why)
        return
    path = Path(os.path.normpath(os.path.join(cwd, target)))
    for name, _, _, why in hits:
        if name != "STOP.flag" or FLAG.exists():                   # ดึงเบรกใหม่ได้เสมอ แตะเบรกที่มีอยู่แล้วไม่ได้
            raise Deny(why)
    new = a.get("content") if tool == "Write" else a.get("new_string", a.get("new_source")) or ""
    if path == ROOT / CALENDAR:
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        after = new if tool == "Write" else old.replace(a.get("old_string", ""), new) if a.get("replace_all") else old.replace(a.get("old_string", ""), new, 1)
        if approvals(after) - approvals(old):
            raise Deny("เจ้าของเท่านั้นที่อนุมัติวันที่ได้ (python desk.py approve-dates <เหรียญ>) ให้ใส่ approved=no")
    if path.suffix == ".py" and ROOT in path.parents and ROOT / "tests" not in path.parents and ORDERS.search(new or ""):
        raise Deny("บอทนี้ใช้เงินจำลองเท่านั้น ห้ามมีโค้ดส่งคำสั่งจริงหรือ API key")


# ---------- คำสั่งในเทอร์มินัล ----------

class Cmd:
    def __init__(self):
        self.words, self.writes, self.bodies = [], [], []


def split(text: str) -> list[Cmd]:
    """แยกข้อความเป็นคำสั่งย่อย พร้อมไฟล์ที่ถูกเขียนทับด้วย > และเนื้อ heredoc"""
    lines, bodies, k, kept = text.replace("\\\n", " ").split("\n"), [], 0, []
    while k < len(lines):
        line, k = lines[k], k + 1
        for m in re.finditer(r"(?<!<)<<-?\s*(['\"]?)([A-Za-z_]\w*)\1", line):
            end = next((j for j in range(k, len(lines)) if lines[j].strip() == m[2]), None)
            if end is not None:
                bodies.append("\n".join(lines[k:end]))
                line, k = line.replace(m[0], f" \0{len(bodies) - 1} ", 1), end + 1
        kept.append(line)
    out, quote, prev, tick, it = [], "", "\n", False, iter("\n".join(kept))
    for ch in it:                                                # ตัดหมายเหตุหลัง # ที่อยู่นอกเครื่องหมายคำพูด และแปลง `...` เป็น $(...)
        if ch == "\\" and quote != "'":
            out.append(ch)
            ch = next(it, "")
        elif ch == "`" and quote != "'":
            tick = not tick
            ch = "$(" if tick else ")"
        elif quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and prev in " \t\n;&|(":
            ch = next((c for c in it if c == "\n"), "")
        out.append(ch)
        prev = ch
    lex = shlex.shlex("".join(out), posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    cmds, into = [Cmd()], False
    for tok in lex:
        if set(tok) <= set(";&|<>()\n"):
            into = ">" in tok and not tok.endswith("(")
            if not into and not (set(tok) <= {"<"}) or "\n" in tok or ";" in tok or ")" in tok:
                cmds.append(Cmd())
        elif tok.startswith("\0"):
            cmds[-1].bodies.append(bodies[int(tok[1:])])
        elif into:
            into = False
            if not re.fullmatch(r"\d|-", tok):
                cmds[-1].writes.append(tok)
        else:
            cmds[-1].words.append(tok)
    return [c for c in cmds if c.words or c.writes]


def program(words: list[str]) -> list[str]:
    """ตัดคำนำหน้าออกจนเหลือโปรแกรมจริง: X=1 sudo timeout 5 rm ... -> rm ..."""
    w, wrapped = list(words), False
    while w and (w[0] in KEYWORDS or re.match(r"^\w+=", w[0]) or (wrapped and re.match(r"^(-.*|\d+\w?)$", w[0])) or w[0] in WRAPPERS):
        wrapped |= w[0] in WRAPPERS
        w.pop(0)
    return [Path(w[0]).name.lower(), *w[1:]] if w else []


def scan_code(code: str, red: bool) -> None:
    """โค้ดที่ส่งให้ python -c หรือ heredoc"""
    if OPEN_EXAM.search(code):
        raise Deny(SEALED[".env"] if re.search(r"[\"'/]\.env\b", code) else SEALED["data/history/hidden"])
    if ORDERS.search(code):
        raise Deny("บอทนี้ใช้เงินจำลองเท่านั้น ห้ามมีโค้ดส่งคำสั่งจริงหรือ API key")
    if (m := GUARDED.search(code)) and WRITES.search(code):
        raise Deny(f"โค้ดนี้แตะ {m[0].strip(chr(34) + chr(39) + '/(')} และมีคำสั่งเขียนหรือลบไฟล์ ถ้าจะอ่านให้ใช้ Read ถ้าจะแก้ไฟล์อื่นให้ใช้ Edit")
    if red and WRITES.search(code):
        raise Deny("ฝ่ายค้านอ่านอย่างเดียว ห้ามเขียนหรือลบไฟล์")


def git(args: list[str], cwd: Path, red: bool) -> None:
    while args and args[0].startswith("-"):
        if args[0] == "-C" and len(args) > 1:
            cwd = Path(os.path.normpath(cwd / args[1]))
        args = args[2:] if args[0] in ("-C", "-c") else args[1:]
    sub, rest = (args[0], args[1:]) if args else ("", [])
    if red and sub not in GIT_READ:
        raise Deny("ฝ่ายค้านอ่านอย่างเดียว")
    hits = [z for w in rest if not w.startswith("-") for z in zones(w.split(":", 1)[-1], cwd)] if sub != "commit" else []
    near = cwd == ROOT or ROOT in cwd.parents or cwd in ROOT.parents
    for name, sealed, side, why in hits:
        if side == "ใน" and (sealed or sub not in GIT_READ | GIT_SAVE):
            raise Deny(why)
        if side == "เหนือ" and sub in ("checkout", "restore", "rm", "mv"):
            raise Deny(wide(name, why))
    if sub == "clean" and near and not any(w.startswith("-") and "n" in w.lstrip("-")[:8] for w in rest):
        raise Deny("git clean จะลบสมุดบัญชีเงินจำลอง ราคาย้อนหลัง และ STOP.flag ซึ่งไม่ได้อยู่ใน git ให้ลบเฉพาะไฟล์ที่ต้องการแทน")
    stash = near and sub == "stash" and rest[:1] not in (["list"], ["show"], ["pop"], ["apply"], ["branch"])
    if stash and any(w == "--all" or re.match(r"^-[a-z]*a", w) for w in rest):
        raise Deny("git stash --all จะเก็บสมุดบัญชีเงินจำลอง ราคาย้อนหลัง และ STOP.flag ออกไปด้วย ใช้ git stash เฉยๆ แทน")
    if stash or near and sub == "reset" and "--hard" in rest:
        busy = subprocess.run(["git", "status", "--porcelain", "--", *FROZEN], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout
        if busy.strip():
            raise Deny("มีบันทึกการทดลองหรือไฟล์ที่ล็อกไว้ซึ่งยังไม่ได้ commit คำสั่งนี้จะทำให้หาย ให้ commit ก่อน")


def one(c: Cmd, cwd: Path, red: bool) -> Path:
    """ตรวจคำสั่งย่อยหนึ่งคำสั่ง คืนโฟลเดอร์ปัจจุบันหลังคำสั่งนั้น"""
    for w in c.writes:
        if w != "/dev/null":
            must_not_write(w, cwd)
            if red and "reports/scores_raw/" not in w and not w.startswith("/tmp/"):
                raise Deny("ฝ่ายค้านอ่านอย่างเดียว เขียนได้เฉพาะคะแนนใน reports/scores_raw/")
    w = program(c.words)
    if not w:
        return cwd
    name, args = w[0], w[1:]
    for a in c.words:                                            # $(...) ที่ซ่อนอยู่ในคำ
        for inner in re.findall(r"\$\((.*)\)", a, re.S):
            shell(inner, cwd, red)
    if name in TEXT:
        return cwd
    if name in SHELLS:
        for code in ([args[-1]] if {"-c", "-Command", "-lc"} & set(args) else [" ".join(args)] if name == "eval" else []) + c.bodies:
            shell(code, cwd, red)
    if name == "git":
        git(args, cwd, red)
        return cwd
    is_python = bool(PYTHONS.match(name))
    if is_python or name in OTHER_CODE:
        flag = "-c" if is_python else "-e"
        for code in ([args[args.index(flag) + 1]] if flag in args[:-1] else []) + c.bodies:
            scan_code(code, red)
        script = next((a for a in args if not a.startswith("-")), "")
        rel = os.path.relpath(os.path.join(cwd, script), ROOT).replace(os.sep, "/")
        if rel == "desk.py" and OWNER_ONLY & set(args):
            raise Deny("คำสั่งนี้เป็นของเจ้าของ ต้องพิมพ์เองในเทอร์มินัล ให้บอกเจ้าของว่าต้องพิมพ์อะไร แทนการรันเอง")
        if red and flag not in args and not c.bodies and not RED_SCRIPTS.match(rel) and "pytest" not in args or red and "lock" in args:
            raise Deny("ฝ่ายค้านรันได้เฉพาะสคริปต์ตรวจใน lab/ backtest/ pytest และ desk.py ที่อ่านอย่างเดียว")
        args = [] if flag in args or "pytest" in args else [a for a in args if a != script]
    elif "desk.py" in " ".join(args) and OWNER_ONLY & set(" ".join(args).split()) and name not in READERS:
        raise Deny("คำสั่งนี้เป็นของเจ้าของ ต้องพิมพ์เองในเทอร์มินัล")
    reads = name in READERS
    if name == "sed" and any(re.match(r"^(-[a-zA-Z]*i|--in-place)", a) for a in args) or name == "awk" and re.search(r">|system", " ".join(args)):
        reads = False
    if name == "find" and {"-delete", "-exec", "-execdir", "-ok"} & set(args):
        named = [args[k + 1] for k, a in enumerate(args[:-1]) if a in ("-name", "-iname", "-path", "-wholename")]
        under = [os.path.join(a, n) for a in args[:1] for n in named] or args[:1]
        for z in (z for n in under for z in zones(n, cwd)):
            raise Deny(z[3])
        for n in named:                                          # ลบด้วยชื่อไฟล์ ไม่ว่าอยู่ชั้นไหน
            for k, why in {**FROZEN, **SEALED}.items():
                if fnmatchcase(Path(k).name.lower(), n.lower().rsplit("/", 1)[-1]) and n.strip("*"):
                    raise Deny(why)
        return cwd
    if red and not reads and not is_python and name not in SHELLS:
        raise Deny(f"ฝ่ายค้านอ่านอย่างเดียว ใช้ {name} ไม่ได้")
    for k, a in enumerate(args):
        if a.startswith("-") and "=" not in a:
            continue
        for zone, sealed, side, why in zones(a, cwd):
            copied = name == "cp" and k < len(args) - 1
            if side == "ใน" and (sealed or not (reads or copied)):
                raise Deny(why)
            if side == "เหนือ" and (name in WIPERS or sealed and name in COPIERS):
                raise Deny(wide(zone, why))
        if not reads and Path(os.path.normpath(os.path.join(cwd, a))) == ROOT / CALENDAR and not (name == "cp" and k < len(args) - 1):
            must_not_write(a, cwd)
    if name in ("cd", "pushd") and args:
        return Path(os.path.normpath(os.path.join(cwd, os.path.expanduser(args[0]))))
    return cwd


def shell(text: str, cwd: Path, red: bool) -> None:
    try:
        cmds = split(text)
    except ValueError:                                           # เครื่องหมายคำพูดไม่ครบคู่ อ่านไม่ออก จึงขวางถ้าพูดถึงของคุ้มครอง
        if GUARDED.search(text) or OPEN_EXAM.search(text):
            raise Deny("อ่านคำสั่งนี้ไม่ออก และมันพูดถึงไฟล์ที่ถูกล็อก ให้แยกเป็นคำสั่งสั้นๆ")
        return
    writes_py = False
    for c in cmds:
        cwd = one(c, cwd, red)
        writes_py |= any(w.endswith(".py") and "tests/" not in w for w in c.writes)
        if writes_py and any(ORDERS.search(b) for b in c.bodies):
            raise Deny("บอทนี้ใช้เงินจำลองเท่านั้น ห้ามมีโค้ดส่งคำสั่งจริงหรือ API key")


# ---------- ก่อนใช้เครื่องมือ ----------

def check(e: dict) -> str | None:
    """เหตุผลที่ต้องขวาง (None = ผ่าน)"""
    tool, a, cwd = e.get("tool_name", ""), e.get("tool_input") or {}, Path(e.get("cwd") or ROOT)
    red = e.get("agent_type") == "redteam"
    try:
        if tool in ("Bash", "PowerShell"):
            text = a.get("command", "")
            shell(text.replace("\\", "/") if tool == "PowerShell" else text, cwd, red)
        else:
            if red and tool in ("Write", "Edit", "NotebookEdit"):
                raise Deny("ฝ่ายค้านอ่านอย่างเดียว ห้ามแก้ไฟล์")
            file_tool(tool, a, cwd)
    except Deny as d:
        return str(d)
    return None


def memo(e: dict) -> Path:
    return ROOT / "state" / "guard" / (re.sub(r"\W", "", e.get("tool_use_id") or "one") + ".json")


def snapshot() -> dict:
    risk = hashlib.sha256(b"".join(p.read_bytes() for p in sorted((ROOT / "risk").glob("*.py")))).hexdigest()
    trials = ROOT / "reports" / "trials.csv"
    rows = list(csv.DictReader(trials.open(encoding="utf-8"))) if trials.exists() else []
    return {"flag": FLAG.read_text(encoding="utf-8", errors="replace") if FLAG.exists() else None, "risk": risk, "rows": len(rows),
            "ideas": len({r["idea_id"] for r in rows if r["stage"] != "score"})}


def pre(e: dict) -> None:
    if why := check(e):
        log(e, "ขวาง: " + why)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}}))
    elif e.get("tool_name") in ("Bash", "PowerShell"):
        p = memo(e)
        p.parent.mkdir(parents=True, exist_ok=True)
        for old in p.parent.glob("*.json"):
            if time.time() - old.stat().st_mtime > 6 * 3600:
                old.unlink(missing_ok=True)
        p.write_text(json.dumps(snapshot()), encoding="utf-8")


# ---------- หลังใช้เครื่องมือ ----------

TESTS = re.compile(r"lab/napkin\.py|lab/lab\.py\s+test|backtest/backtest\.py\s+--(research|final)")


def log(e: dict, result: str) -> None:
    """จดทุกครั้งที่ Claude ทำอะไรกับบอท ลง logs/claude.log"""
    a = e.get("tool_input") or {}
    what = " ".join(str(a.get("command") or a.get("file_path") or a.get("notebook_path") or a.get("pattern") or "").split())[:300]
    if ROOT not in (cwd := Path(e.get("cwd") or ROOT)).parents and cwd != ROOT and ROOT.name not in what:
        return                                                   # งานอื่นใน repo เดียวกัน ไม่เกี่ยวกับบอท
    path = ROOT / "logs" / "claude.log"
    path.parent.mkdir(exist_ok=True)
    if path.exists() and path.stat().st_size > 5_000_000:
        os.replace(path, path.with_suffix(".log.1"))
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} UTC | {e.get('agent_type') or 'main'} | {e.get('tool_name')} | {result} | {what}\n")


def post(e: dict) -> None:
    failed, told = e.get("hook_event_name") == "PostToolUseFailure", []
    p = memo(e)
    if e.get("tool_name") in ("Bash", "PowerShell") and p.exists():
        was, now = json.loads(p.read_text(encoding="utf-8")), snapshot()
        p.unlink(missing_ok=True)
        if was["flag"] is not None and now["flag"] is None:
            FLAG.write_text(was["flag"], encoding="utf-8")
            told.append("STOP.flag หายไประหว่างคำสั่งนี้ ยามคืนให้แล้ว คนเท่านั้นที่ลบได้ ให้หยุดงานแล้วรายงานเจ้าของ")
        if was["risk"] != now["risk"]:
            told.append("ไฟล์ใน risk/ เปลี่ยนระหว่างคำสั่งนี้ ให้ดู git diff risk/ แล้วแจ้งเจ้าของทันที")
        if not failed and TESTS.search((e.get("tool_input") or {}).get("command", "")):
            n = now["rows"] - was["rows"]
            told.append(f"จดผลทดสอบ {n} แถวใน reports/trials.csv แล้ว ลองมาแล้ว {now['ideas']} ไอเดีย" if n else
                        "คำสั่งทดสอบนี้ไม่ได้เพิ่มแถวใน reports/trials.csv ทุกการทดสอบต้องถูกนับ ให้หาสาเหตุก่อนทำต่อ")
    log(e, "ไม่สำเร็จ" if failed else "สำเร็จ")
    if told:
        loud = [t for t in told if "trials.csv แล้ว" not in t]
        print(json.dumps({"hookSpecificOutput": {"hookEventName": e.get("hook_event_name") or "PostToolUse", "additionalContext": "\n".join(told)},
                          **({"systemMessage": "\n".join(loud)} if loud else {})}))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    (pre if sys.argv[1:] == ["pre"] else post)(event)
