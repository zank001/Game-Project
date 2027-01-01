"""ยามของบอท: Claude Code เรียกไฟล์นี้ก่อนและหลังใช้เครื่องมือทุกครั้ง

  guard.py pre    ก่อนใช้: ขวางสิ่งที่ CLAUDE.md ห้าม เช่น ลบ STOP.flag แก้ risk/ อ่าน .env เปิดข้อมูลซ่อน อนุมัติแทนเจ้าของ
  guard.py post   หลังใช้: จด logs/claude.log เช็กว่าการทดสอบถูกนับใน trials.csv และคืนไฟล์ที่ล็อกไว้ถ้าถูกเปลี่ยนระหว่างคำสั่ง

ก่อนใช้ ยามตัดสินจากข้อความของคำสั่ง ซึ่งไม่มีทางครบทุกแบบ เช่น black . ไม่ได้เอ่ยชื่อ risk/ แต่แก้ risk/ ด้วย
จึงมีชั้นที่สอง: จำเนื้อไฟล์ไว้ก่อนคำสั่ง แล้วคืนให้เหมือนเดิมเมื่อคำสั่งจบ ที่คืนไม่ได้คือสิ่งที่อ่านไปแล้วกับสมุดบัญชีใน state/
ทั้งสองชั้นกันการพลั้งมือ ไม่ใช่กำแพงกันคนที่ตั้งใจเลี่ยง ยังมีกฎ deny ใน settings.json ใบอนุญาตเปิดข้อสอบ และลายนิ้วมือกลยุทธ์ช่วยอีกแรง
ใช้เฉพาะไลบรารีมาตรฐาน เพราะต้องทำงานได้ก่อนติดตั้งอะไรทั้งสิ้น
"""
from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import shlex
import subprocess
import sys
import time
import zlib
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
CALENDAR, WINNERS = "data/calendar.csv", "reports/winners.csv"
RECEIPTS = "state/owner.log"                                     # desk.py จดทุกครั้งที่เจ้าของพิมพ์ยืนยันเองในเทอร์มินัล
RETURNED = ("STOP.flag", "core/passmarks.py", ".claude/settings.json", WINNERS, CALENDAR)      # ไฟล์ที่คืนให้ กับทุกไฟล์ใน risk/ และ .claude/hooks/
LONGEST = 11 * 60                                                # คำสั่งหน้าจอรันได้นานสุด 10 นาที เกินนี้คือค้างมาจากครั้งก่อน

READERS = set("cat head tail tac strings shasum b2sum cksum rev bat mkdir sqlite3 less more grep egrep fgrep rg ls stat file wc diff cmp sort uniq cut tr nl od xxd md5sum sha256sum test [ [[ "
              "basename dirname realpath readlink du tree jq column sed awk find cd pushd popd pwd which type dir gc "
              "get-content get-childitem select-string test-path".split())
TEXT = {"echo", "printf", "true", "false", ":", "export", "write-output", "#"}                    # พิมพ์ข้อความเฉยๆ
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "for", "case", "esac", "in"}
WRAPPERS = {"sudo", "env", "time", "nohup", "command", "exec", "xargs", "timeout", "nice", "stdbuf", "builtin", "setsid"}
WIPERS = {"rm", "rmdir", "shred", "mv", "chmod", "chown", "rsync", "remove-item", "move-item", "del", "rd", "ri"}
COPIERS = {"cp", "tar", "zip", "rsync", "scp", "7z", "mv", "copy-item"}
HANDLERS = READERS | WIPERS | COPIERS | {"tee", "truncate", "ln", "dd", "install", "touch", "unlink"}      # โปรแกรมที่คำเปล่าๆ คือชื่อไฟล์ (docker logs ไม่ใช่)
SAFE_MODULES = {"py_compile", "compileall", "json.tool", "tokenize", "ast"}
GIT_READ = {"status", "diff", "log", "show", "blame", "grep", "ls-files", "rev-parse", "describe", "shortlog", "cat-file", "check-ignore"}
GIT_SAVE = {"add", "commit", "push", "fetch", "branch", "tag", "remote", "config", "notes"}
SHELLS, PYTHONS = {"bash", "sh", "zsh", "dash", "eval", "pwsh", "powershell"}, re.compile(r"^(python[\d.]*|py|pypy3?)$")
OTHER_CODE = {"node", "perl", "ruby", "php", "osascript"}

OWNER_ONLY = {"approve", "approve-dates", "resume", "accept-loss"}
ORDERS = re.compile(r"create_\w*order|createOrder|fapiPrivate|privatePost|api_?key\s*[\"']?\s*[:=]|api_?secret", re.I)
OPEN_EXAM = re.compile(r"history\W+hidden|zones\s*=[^\n]*hidden|open_exam|_issued|ExamPermit")
PRICES, SECRET = re.compile(r"data/history|[\"']history[\"']|\.npz"), re.compile(r"[\"'/]\.env\b(?!\.example)")
SAVES = re.compile(r"(?:to_csv|to_json|savetxt|save|dump)\(\s*f?[\"'][^\"']*(?:winners|calendar|trials|holdout_ledger|graveyard|survivors|LOCKS)")
GUARDED = re.compile(r"STOP\.flag|flag_path\(|[\"'/]risk[\"'/]|passmarks\.py|winners\.csv|calendar\.csv|LOCKS\.json|trials\.csv|holdout_ledger|risk\.log"
                     r"|paper\.db|owner\.log|graveyard\.md|survivors\.md|\.claude/(?:hooks|settings)|guard\.py")
WRITES = re.compile(r"\b(?:unlink|remove|rmtree|renames?|move|truncate|write_text|write_bytes|writelines|touch|chmod|symlink_to|copy\w*|system|Popen|executescript|put)\s*\("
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

def who(row: dict) -> tuple:
    """สิ่งที่แถวนี้ขออนุมัติ: กลยุทธ์ตัวไหน โค้ดชุดไหน หรือเหรียญไหนวันไหน"""
    return tuple(row[k] for k in ("idea_id", "code_hash", "symbol", "event_utc") if row.get(k))


def approvals(text: str) -> set[tuple]:
    return {who(r) for r in csv.DictReader(io.StringIO(text)) if (r.get("approved") or "").strip().lower() == "yes"}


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


def reads_only(name: str, args: list[str], bodies: list[str]) -> bool:
    """โปรแกรมนี้แค่อ่านไฟล์ที่เอ่ยถึงหรือเปล่า"""
    if name == "sed":
        return not any(re.match(r"^(-[a-zA-Z]*i|--in-place)", a) for a in args)
    if name == "awk":
        return not re.search(r"print[^;}]*>|system\s*\(", " ".join(args))
    if name == "sqlite3":
        return not re.search(r"\b(insert|update|delete|drop|alter|replace|create|vacuum|attach)\b|\.(import|restore|read)\b", " ".join(args + bodies), re.I)
    return name in READERS


def peeks(code: str) -> str | None:
    """โค้ดนี้จะเปิดไฟล์ความลับหรือข้อมูลที่ซ่อนไว้ไหม พูดถึงราคาย้อนหลังต้องระบุห้อง research ให้ชัด"""
    if SECRET.search(code):
        return SEALED[".env"]
    if OPEN_EXAM.search(code) or PRICES.search(code) and (re.search(r"\bhidden\b", code) or "research" not in code):
        return SEALED["data/history/hidden"]
    return None


def scan_code(code: str, red: bool) -> None:
    """โค้ดที่ส่งให้ python -c หรือ heredoc"""
    if why := peeks(code):
        raise Deny(why + " (ถ้าแค่จะแก้โค้ดที่เอ่ยถึงมัน ให้ใช้ Edit)")
    if m := SAVES.search(code):
        raise Deny(f"โค้ดนี้เขียนทับ {m[0].split('(', 1)[1].strip(' f' + chr(34) + chr(39))} ซึ่งโปรแกรมหรือเจ้าของเท่านั้นที่เขียนได้")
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
    for a in c.words:                                            # $(...) ที่ซ่อนอยู่ในคำ
        for inner in re.findall(r"\$\((.*)\)", a, re.S):
            shell(inner, cwd, red)
    w = program(c.words) if c.words[:1] != ["for"] else []       # for f in a b c เป็นแค่รายการคำ ไม่ใช่คำสั่ง
    if not w:
        return cwd
    name, args = w[0], w[1:]
    if name in TEXT:
        return cwd
    if name in SHELLS:
        for code in ([args[-1]] if {"-c", "-Command", "-lc"} & set(args) else [" ".join(args)] if name == "eval" else []) + c.bodies:
            shell(code, cwd, red)
    if name == "git":
        git(args, cwd, red)
        return cwd
    is_python, reads = bool(PYTHONS.match(name)), reads_only(name, args, c.bodies)
    if is_python or name in OTHER_CODE:
        flag = "-c" if is_python else "-e"
        for code in ([args[args.index(flag) + 1]] if flag in args[:-1] else []) + c.bodies:
            if cwd == ROOT or ROOT in cwd.parents or ROOT.name in code:      # งานอื่นใน repo เดียวกันไม่เกี่ยวกับบอท
                scan_code(code, red)
        if not is_python and any(re.match(r"^-\w*i", a) for a in args):      # perl -pi แก้ไฟล์ในที่
            for a in args:
                must_not_write(a, cwd)
        script = next((a for a in args if not a.startswith("-")), "")
        rel = os.path.relpath(os.path.join(cwd, script), ROOT).replace(os.sep, "/")
        if rel == "desk.py" and OWNER_ONLY & set(args):
            raise Deny("คำสั่งนี้เป็นของเจ้าของ ต้องพิมพ์เองในเทอร์มินัล ให้บอกเจ้าของว่าต้องพิมพ์อะไร แทนการรันเอง")
        if red and flag not in args and not c.bodies and not RED_SCRIPTS.match(rel) and "pytest" not in args or red and "lock" in args:
            raise Deny("ฝ่ายค้านรันได้เฉพาะสคริปต์ตรวจใน lab/ backtest/ pytest และ desk.py ที่อ่านอย่างเดียว")
        reads = is_python and "-m" in args and script in SAFE_MODULES
        args = [] if flag in args or "pytest" in args else [a for a in args if a != script]
    elif "desk.py" in " ".join(args) and OWNER_ONLY & set(" ".join(args).split()) and name not in READERS:
        raise Deny("คำสั่งนี้เป็นของเจ้าของ ต้องพิมพ์เองในเทอร์มินัล")
    if name == "pytest":
        return cwd
    runs = next((program(args[k + 1:]) for k, a in enumerate(args) if a in ("-exec", "-execdir", "-ok", "-okdir")), None) if name == "find" else None
    if name == "find" and ("-delete" in args or runs and not reads_only(runs[0], runs[1:], [])):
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
        if a.startswith("-") and "=" not in a or name not in HANDLERS and not re.search(r"[/.~*?\[{]", a):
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
    text = text.replace("\0", "")
    try:
        cmds = split(text)
    except ValueError:                                           # เครื่องหมายคำพูดไม่ครบคู่ อ่านไม่ออก จึงขวางถ้าพูดถึงของคุ้มครอง
        if GUARDED.search(text) or peeks(text):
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
        if tool in ("Bash", "PowerShell", "Monitor"):
            text = a.get("command") or ""
            shell(text.replace("\\", "/") if tool == "PowerShell" else text, cwd, red)
        else:
            if red and tool in ("Write", "Edit", "NotebookEdit"):
                raise Deny("ฝ่ายค้านอ่านอย่างเดียว ห้ามแก้ไฟล์")
            file_tool(tool, a, cwd)
    except Deny as d:
        return str(d)
    return None


MEMORY = ROOT / "state" / "guard"
LAST = MEMORY / "last"                                           # ภาพตอนคำสั่งก่อนจบ


def memo(e: dict) -> Path:
    return MEMORY / (re.sub(r"\W", "", e.get("tool_use_id") or "one") + ".memo")


def recall(p: Path) -> dict | None:
    """ภาพที่จำไว้ None คือไม่มีหรือเสีย"""
    try:
        return json.loads(zlib.decompress(base64.b64decode(p.read_bytes())))
    except (OSError, ValueError, zlib.error):
        return None


def receipts() -> str:
    p = ROOT / RECEIPTS
    return p.read_text(encoding="utf-8") if p.exists() else ""


def snapshot() -> dict:
    """ภาพก่อนคำสั่ง: เนื้อไฟล์ที่ล็อกไว้ (latin-1 เก็บครบทุกไบต์) ใบเสร็จของเจ้าของ และจำนวนการทดสอบ"""
    files = [ROOT / k for k in RETURNED] + [p for d in ("risk", ".claude/hooks") for p in (ROOT / d).rglob("*") if "__pycache__" not in p.parts]
    trials = ROOT / "reports" / "trials.csv"
    rows = list(csv.DictReader(trials.open(encoding="utf-8"))) if trials.exists() else []
    return {"at": time.time(), "files": {p.relative_to(ROOT).as_posix(): p.read_bytes().decode("latin-1") for p in files if p.is_file()},
            "said": len(receipts()), "rows": len(rows), "ideas": len({r["idea_id"] for r in rows if r["stage"] not in ("score", "copy")})}


def remember(p: Path, picture: dict) -> None:
    """จดภาพไว้เทียบตอนคำสั่งจบ เก็บแบบบีบอัด คำสั่งที่ค้นแล้วแทนคำทั้งโฟลเดอร์จึงแก้ภาพนี้ไม่ได้"""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(base64.b64encode(zlib.compress(json.dumps(picture).encode())))
    os.replace(tmp, p)


def others() -> list[tuple[Path, dict]]:
    """ภาพของคำสั่งอื่นที่ยังวิ่งอยู่ ภาพที่ค้างเกินเวลาคือคำสั่งที่ไม่เคยรันหรือไม่จบ ลบทิ้ง"""
    out = []
    for q in MEMORY.glob("*.memo"):
        m = recall(q)
        if m and time.time() - m["at"] <= LONGEST:
            out.append((q, m))
        elif m:
            q.unlink(missing_ok=True)
    return out


def changes(was: dict, now: dict) -> list[tuple[str, str | None, str | None, set[tuple]]]:
    """ไฟล์ล็อกที่ไม่เหมือนเดิม: ชื่อ เนื้อเดิม เนื้อใหม่ การอนุมัติที่เจ้าของไม่ได้พิมพ์

    ไม่นับเบรกที่เพิ่งดึง แถวที่โปรแกรมเพิ่ม และการอนุมัติที่เจ้าของพิมพ์เอง
    """
    out, typed = [], set(receipts()[was["said"]:].split())
    for name in sorted(was["files"].keys() | now["files"].keys()):
        old, new = was["files"].get(name), now["files"].get(name)
        if old == new or name == "STOP.flag" and old is None:
            continue
        table = name in (WINNERS, CALENDAR) and new is not None
        fresh = {k for k in approvals(new) - approvals(old or "") if not typed & set(k)} if table else set()
        if fresh or not table:
            out.append((name, old, new, fresh))
    return out


def pre(e: dict) -> None:
    if why := check(e):
        log(e, "ขวาง: " + why)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}}))
    elif e.get("tool_name") in ("Bash", "PowerShell"):
        others()                                                 # ลบภาพที่ค้างจากคำสั่งที่ไม่เคยรัน
        now, last = snapshot(), recall(LAST)
        moved = [c[0] for c in changes(last, now)] if last else []
        remember(memo(e), now)
        remember(LAST, now)
        if moved:
            say("PreToolUse", [f"{', '.join(moved)} เปลี่ยนไปตั้งแต่คำสั่งก่อน ถ้าเจ้าของแก้เองก็ทำงานต่อได้ ถ้าไม่ใช่ ให้หยุดแล้วดู git diff (อาจมาจากคำสั่งเบื้องหลัง)"])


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


def from_git(name: str, now: str | None, since: float) -> bool:
    """ไฟล์เปลี่ยนเพราะดึงหรือสลับ branch ไม่ใช่เพราะคำสั่งนี้แก้เอง: ตรงกับ commit ล่าสุด และ commit นั้นทำไว้ก่อนคำสั่งนี้เริ่ม"""
    try:
        head, made = (subprocess.run(["git", *a], cwd=ROOT, capture_output=True, timeout=10)
                      for a in (("show", f"HEAD:./{name}"), ("log", "-1", "--format=%ct", "--", name)))
    except (OSError, subprocess.TimeoutExpired):
        return False
    same = head.returncode != 0 if now is None else head.stdout.replace(b"\r\n", b"\n") == now.encode("latin-1").replace(b"\r\n", b"\n")
    return same and made.stdout.strip().isdigit() and int(made.stdout) < int(since)


def unapprove(name: str, fresh: set[tuple]) -> None:
    """เปลี่ยน yes ที่ไม่ได้มาจากเจ้าของกลับเป็น no แถวอื่นอยู่ครบ"""
    text = (ROOT / name).read_bytes().decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(text)))
    out = io.StringIO()
    w = csv.DictWriter(out, list(rows[0]), lineterminator="\r\n" if "\r\n" in text else "\n")
    w.writeheader()
    w.writerows({**r, "approved": "no"} if who(r) in fresh else r for r in rows)
    (ROOT / name).write_bytes(out.getvalue().encode("utf-8"))


def undo(was: dict, now: dict) -> list[str]:
    """คืนไฟล์ที่ล็อกไว้ให้เหมือนก่อนคำสั่ง ตัวที่ถูกเปลี่ยนเก็บไว้ให้ดูใน state/guard/reverted/"""
    told = []
    for name, old, new, fresh in changes(was, now):
        if name != "STOP.flag" and from_git(name, new, was["at"]):
            told.append(f"{name} เปลี่ยนตาม commit ที่ git เพิ่งดึงหรือสลับมา ให้แจ้งเจ้าของว่าตัวที่ใช้อยู่ตอนนี้ไม่ใช่ตัวเดิม")
        elif fresh:
            unapprove(name, fresh)
            told.append(f"{name}: คำสั่งนี้อนุมัติ {', '.join(sorted(k[0] for k in fresh))} แทนเจ้าของ ยามเปลี่ยนกลับเป็น no แล้ว เจ้าของต้องพิมพ์ python desk.py approve หรือ approve-dates เอง")
        else:
            path, aside = ROOT / name, MEMORY / "reverted" / f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{name.replace('/', '_')}"
            if new is not None:
                aside.parent.mkdir(parents=True, exist_ok=True)
                aside.write_bytes(new.encode("latin-1"))
            if old is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(old.encode("latin-1"))
            for q, m in others():                                # คำสั่งที่เริ่มหลังไฟล์ถูกแก้ จำตัวที่ถูกแก้ไว้เป็นของเดิม แก้ความจำนั้นด้วย
                if m["files"].get(name) == new:
                    m["files"].pop(name, None)
                    remember(q, {**m, "files": {**m["files"], **({name: old} if old is not None else {})}})
            told.append(f"{name} ถูกเปลี่ยนหรือลบระหว่างคำสั่งนี้ ยามคืนให้แล้ว" + (f" ตัวที่ถูกเปลี่ยนเก็บไว้ที่ {aside.relative_to(ROOT).as_posix()}" if new is not None else "")
                        + " คนเท่านั้นที่แก้ได้ ให้หยุดแล้วรายงานเจ้าของ ถ้าเจ้าของเป็นคนแก้เอง ให้แก้อีกครั้งตอน Claude ว่าง")
    return told


def say(event: str, told: list[str], loud: list[str] | None = None) -> None:
    """told ไปถึง Claude ส่วน loud (ปกติคือทั้งหมด) ขึ้นให้เจ้าของเห็นด้วย"""
    loud = told if loud is None else loud
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join(told)}, **({"systemMessage": "\n".join(loud)} if loud else {})}))


def post(e: dict) -> None:
    failed, told = e.get("hook_event_name") == "PostToolUseFailure", []
    was = recall(memo(e))
    if e.get("tool_name") in ("Bash", "PowerShell") and not was:
        told.append("ภาพที่ยามจำไว้ใน state/guard หายไประหว่างคำสั่งนี้ จึงบอกไม่ได้ว่าไฟล์ที่ล็อกไว้ถูกแก้ไหม ให้ดู git status แล้วรายงานเจ้าของ")
    elif e.get("tool_name") in ("Bash", "PowerShell"):
        now = snapshot()
        memo(e).unlink(missing_ok=True)
        told += undo(was, now)
        remember(LAST, snapshot())
        if now["rows"] < was["rows"]:
            told.append(f"reports/trials.csv เหลือ {now['rows']} แถวจาก {was['rows']} จำนวนครั้งที่ลองต้องไม่ลดลง ถ้าไม่ได้สลับ branch ให้กู้คืนด้วย git reflog แล้วรายงานเจ้าของ")
        if not failed and TESTS.search((e.get("tool_input") or {}).get("command", "")):
            n = now["rows"] - was["rows"]
            told.append(f"จดผลทดสอบ {n} แถวใน reports/trials.csv แล้ว ลองมาแล้ว {now['ideas']} ไอเดีย" if n > 0 else
                        "คำสั่งทดสอบนี้ไม่ได้เพิ่มแถวใน reports/trials.csv ทุกการทดสอบต้องถูกนับ ให้หาสาเหตุก่อนทำต่อ")
    log(e, "ไม่สำเร็จ" if failed else "สำเร็จ")
    if told:
        say(e.get("hook_event_name") or "PostToolUse", told, [t for t in told if "trials.csv แล้ว" not in t])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    if sys.argv[1:] == ["pre"]:
        pre(event)                                               # ล้มตรงนี้ settings.json หยุดคำสั่งให้
    else:
        try:
            post(event)
        except Exception as x:                                   # คำสั่งรันไปแล้ว หยุดไม่ทัน จึงต้องบอกให้รู้
            say(event.get("hook_event_name") or "PostToolUse", [f"ยามตรวจหลังคำสั่งไม่สำเร็จ ({type(x).__name__}: {x}) ไฟล์ที่ล็อกไว้อาจไม่ถูกคืน ให้ดู git status แล้วรายงานเจ้าของก่อนทำต่อ"])
