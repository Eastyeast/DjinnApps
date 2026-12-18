"""Timer & Alarms: a countdown timer, a stopwatch with laps, and alarms.

The timer, stopwatch and alarms keep running while you use other tools in the
Hub. When one goes off, a reminder window pops up on top and a sound plays
until you dismiss it (or snooze it for 5 minutes). Alarms only ring while the
Hub is open. If the computer was asleep at the alarm time, the alarm rings as
soon as it wakes and says when it was due.

Alarms can repeat on chosen weekdays or fire once on a specific date, and a
dated alarm fires once.
"""

import datetime
import json
import os
import re
import sys
import threading
import time
import tkinter as tk
import uuid
from tkinter import ttk

import theme
from aio_paths import tool_dir

TOOL = "Timer & Alarms"
DATA_DIR = str(tool_dir(TOOL, "Alarms"))
DATA_PATH = os.path.join(DATA_DIR, "alarms.json")
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
SNOOZE_MIN = 5
RING_SECONDS = 90          # sound stops by itself after this long; the popup stays


# ----------------------------------------------------------------------------
# Pure helpers (no Tk) -- these are what the tests exercise
# ----------------------------------------------------------------------------
def fmt_hms(seconds, cs=False):
    seconds = max(0.0, seconds)
    total_cs = int(round(seconds * 100)) if cs else None
    if cs:
        h, rem = divmod(total_cs, 360000)
        m, rem = divmod(rem, 6000)
        s, c = divmod(rem, 100)
        return f"{h:02d}:{m:02d}:{s:02d}.{c:02d}" if h else f"{m:02d}:{s:02d}.{c:02d}"
    t = int(seconds + 0.999) if seconds else 0   # countdowns round up, so 0:00 means done
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}"


def parse_clock(text):
    """'7:30', '19:30', '7:30pm', '730 pm', '7pm' -> 'HH:MM' (24h), or None."""
    t = (text or "").strip().lower().replace(".", "")
    m = re.fullmatch(r"(\d{1,2})(?::?(\d{2}))?\s*(am|pm)?", t)
    if not m:
        return None
    hh, mm, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if mm > 59:
        return None
    if ap:
        if not 1 <= hh <= 12:
            return None
        hh = hh % 12 + (12 if ap == "pm" else 0)
    elif hh > 23:
        return None
    return f"{hh:02d}:{mm:02d}"


def describe_repeat(alarm):
    if alarm.get("date"):
        return alarm["date"]
    days = sorted(alarm.get("days") or [])
    if len(days) == 7:
        return "Every day"
    if days == [0, 1, 2, 3, 4]:
        return "Weekdays"
    if days == [5, 6]:
        return "Weekends"
    return ", ".join(DAY_NAMES[d] for d in days) or "Once"


def due_times(alarm, t0, t1):
    """Datetimes at which `alarm` should have rung in the window t0 < t <= t1."""
    if not alarm.get("enabled", True):
        return []
    try:
        hh, mm = (int(x) for x in alarm["time"].split(":"))
    except (KeyError, ValueError):
        return []
    out = []
    day = t0.date()
    while day <= t1.date():
        sched = datetime.datetime.combine(day, datetime.time(hh, mm))
        ok = (alarm["date"] == day.isoformat()) if alarm.get("date") else (day.weekday() in (alarm.get("days") or []))
        if ok and t0 < sched <= t1:
            out.append(sched)
        day += datetime.timedelta(days=1)
    return out


def next_once_date(hhmm, now=None):
    """Date for a one-off alarm with no date: today if the time is still ahead, else tomorrow."""
    now = now or datetime.datetime.now()
    hh, mm = (int(x) for x in hhmm.split(":"))
    today_at = datetime.datetime.combine(now.date(), datetime.time(hh, mm))
    return (now.date() if today_at > now else now.date() + datetime.timedelta(days=1)).isoformat()


# ----------------------------------------------------------------------------
# Shared state: lives for the whole Hub session, so everything keeps running
# when you switch to another tool and the Timer screen is closed.
# ----------------------------------------------------------------------------
class _Shared:
    def __init__(self):
        self.root = None
        self.started = False
        self.alarms = []
        self.last_check = None
        self.timer = {"total": 300.0, "left": 300.0, "end": None, "label": ""}   # end=None -> not running
        self.sw = {"start": None, "base": 0.0, "laps": []}                      # start=None -> stopped
        self.popups = []
        self.ring_until = 0.0
        self.ring_job = None
        self.on_change = None          # set by the open screen to refresh alarm list


S = _Shared()


def load_alarms():
    try:
        with open(DATA_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return [a for a in data if isinstance(a, dict) and "time" in a]
    except Exception:  # noqa: BLE001
        return []


def save_alarms():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = DATA_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(S.alarms, fh, indent=2)
        os.replace(tmp, DATA_PATH)
    except OSError as exc:
        print(f"[timer] couldn't save alarms: {exc}")


def start_background(root):
    """Start the clock that fires timers and alarms. Safe to call more than once.

    main.py calls this when the Hub starts so alarms work before the tool is
    ever opened; the tool also calls it, in case it's launched some other way.
    """
    if S.started:
        return
    S.root = root
    S.started = True
    root._timer_app = S
    S.alarms = load_alarms()
    S.last_check = datetime.datetime.now()
    _tick()


def _tick():
    root = S.root
    if getattr(root, "_timer_app", S) is not S or not os.path.exists(__file__):   # the app was deleted: leave nothing running
        return
    try:
        if root is None or not root.winfo_exists():
            return
    except Exception:  # noqa: BLE001
        return
    try:
        now = datetime.datetime.now()
        # Countdown timer
        t = S.timer
        if t["end"] is not None and time.time() >= t["end"]:
            t["end"], t["left"] = None, 0.0
            label = t["label"] or "Timer"
            ring("⏱ Time's up", f"{label} finished.", snooze_label=label)
        # Alarms
        changed = False
        for a in list(S.alarms):
            for when in due_times(a, S.last_check, now):
                late = (now - when).total_seconds()
                msg = a.get("label") or "Alarm"
                if late > 90:
                    msg += f"\n(was due at {when.strftime('%H:%M')})"
                ring("⏰ " + a["time"], msg, snooze_label=a.get("label") or "Alarm")
                if a.get("date"):
                    a["enabled"] = False
                changed = True
            if a.get("temp") and not a.get("enabled", True):
                S.alarms.remove(a)
        S.last_check = now
        if changed:
            save_alarms()
            if S.on_change:
                S.on_change()
    except Exception as exc:  # noqa: BLE001
        print(f"[timer] tick failed: {type(exc).__name__}: {exc}")
    root.after(500, _tick)


# ----------------------------------------------------------------------------
# Ringing
# ----------------------------------------------------------------------------
def _beep_once():
    if sys.platform.startswith("win"):
        def run():
            try:
                import winsound
                for _ in range(3):
                    winsound.Beep(988, 160)
                    time.sleep(0.05)
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=run, daemon=True).start()
    else:
        try:
            S.root.bell()
        except Exception:  # noqa: BLE001
            pass


def _ring_loop():
    S.ring_job = None
    S.popups = [p for p in S.popups if _alive(p)]
    if not S.popups or time.time() > S.ring_until:
        return
    _beep_once()
    S.ring_job = S.root.after(1400, _ring_loop)


def _alive(w):
    try:
        return bool(w.winfo_exists())
    except Exception:  # noqa: BLE001
        return False


def ring(title, message, snooze_label=None):
    root = S.root
    win = tk.Toplevel(root)
    win.title("Reminder")
    win.configure(bg=theme.BG)
    win.resizable(False, False)
    try:
        win.attributes("-topmost", True)
    except Exception:  # noqa: BLE001
        pass
    box = theme.Card(win)
    box.pack(padx=14, pady=14)
    theme.Label(box, text=title, size=18, bold=True, bg=theme.BG_CARD, fg=theme.INFO).pack(padx=30, pady=(18, 4))
    theme.Label(box, text=message, size=12, bg=theme.BG_CARD, wraplength=360, justify="center").pack(padx=30, pady=(0, 14))
    row = theme.Frame(box, bg=theme.BG_CARD)
    row.pack(pady=(0, 16))

    def close():
        try:
            win.destroy()
        except Exception:  # noqa: BLE001
            pass

    def snooze():
        due = datetime.datetime.now() + datetime.timedelta(minutes=SNOOZE_MIN)
        snoozed = {
            "id": uuid.uuid4().hex, "time": due.strftime("%H:%M"), "label": f"{snooze_label} (snoozed)",
            "days": [], "date": due.date().isoformat(), "enabled": True, "temp": True,
        }
        shown = S.alarms + [snoozed]
        S.alarms = load_alarms() + [snoozed]
        save_alarms()
        S.alarms = shown
        if S.on_change:
            S.on_change()
        close()

    if snooze_label is not None:
        theme.Button(row, f"Snooze {SNOOZE_MIN} min", command=snooze).pack(side="left", padx=6)
    theme.Button(row, "Dismiss", kind="primary", command=close).pack(side="left", padx=6)
    win.protocol("WM_DELETE_WINDOW", close)
    win.update_idletasks()
    try:
        x = root.winfo_rootx() + (root.winfo_width() - win.winfo_width()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
    except Exception:  # noqa: BLE001
        pass
    try:
        win.lift()
        win.focus_force()
    except Exception:  # noqa: BLE001
        pass
    S.popups.append(win)
    S.ring_until = time.time() + RING_SECONDS
    if S.ring_job is None:
        _ring_loop()


# ----------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------
def build(parent, root):
    start_background(root)
    container = theme.Frame(parent)
    ui = {"alive": True, "job": None}

    status = theme.StatusLine(container)
    status.pack(side="bottom", anchor="w", padx=12, pady=(0, 6))
    nb = theme.notebook(container)
    nb.pack(fill="both", expand=True, padx=12, pady=(10, 4))
    pg_timer, pg_sw, pg_alarm = theme.Frame(nb), theme.Frame(nb), theme.Frame(nb)
    nb.add(pg_timer, text="  Timer  ")
    nb.add(pg_sw, text="  Stopwatch  ")
    nb.add(pg_alarm, text="  Alarms  ")

    BIG = (theme.FONT_MONO, 54, "bold")

    # ------------------------------------------------------------------ timer
    t_display = theme.Label(pg_timer, text="0:05:00", bg=theme.BG, fg=theme.FG, font=BIG)
    t_display.pack(pady=(24, 6))
    t_bar = theme.Progressbar(pg_timer, maximum=100, length=520)
    t_bar.pack(pady=(0, 14))

    set_row = theme.Frame(pg_timer)
    set_row.pack(pady=4)
    v_h, v_m, v_s = tk.StringVar(value="0"), tk.StringVar(value="5"), tk.StringVar(value="0")
    for var, hi, lab in ((v_h, 99, "h"), (v_m, 59, "min"), (v_s, 59, "s")):
        theme.Spinbox(set_row, from_=0, to=hi, width=4, textvariable=var, justify="center",
                      font=(theme.FONT_FAMILY, 14)).pack(side="left", padx=(8, 2))
        theme.Label(set_row, text=lab, muted=True).pack(side="left", padx=(0, 6))
    lab_row = theme.Frame(pg_timer)
    lab_row.pack(pady=6)
    theme.Label(lab_row, text="Label:", muted=True).pack(side="left", padx=(0, 6))
    v_label = tk.StringVar(value=S.timer["label"])
    theme.Entry(lab_row, textvariable=v_label, width=28).pack(side="left")

    def read_fields():
        def n(v):
            try:
                return max(0, int(float(v.get() or 0)))
            except ValueError:
                return 0
        return n(v_h) * 3600 + n(v_m) * 60 + n(v_s)

    def set_fields(secs):
        h, rem = divmod(int(secs), 3600)
        m, s = divmod(rem, 60)
        v_h.set(str(h))
        v_m.set(str(m))
        v_s.set(str(s))

    def preset(secs):
        if S.timer["end"] is None:
            S.timer.update(total=float(secs), left=float(secs))
            set_fields(secs)
            refresh_timer()

    pre = theme.Frame(pg_timer)
    pre.pack(pady=8)
    for text, secs in (("1 min", 60), ("5 min", 300), ("10 min", 600), ("15 min", 900), ("25 min", 1500), ("1 hour", 3600)):
        theme.Button(pre, text, size=9, command=lambda s=secs: preset(s)).pack(side="left", padx=3)

    def timer_start_pause():
        t = S.timer
        if t["end"] is not None:                     # running -> pause
            t["left"] = max(0.0, t["end"] - time.time())
            t["end"] = None
        else:
            if t["left"] <= 0 or t["left"] == t["total"]:
                secs = read_fields()
                if secs <= 0:
                    status.warning("Set a time above zero first.")
                    return
                t["total"] = t["left"] = float(secs)
            t["label"] = v_label.get().strip()
            t["end"] = time.time() + t["left"]
            status.clear()
        refresh_timer()

    confirm = theme.ConfirmBar(container, confirm_text="Reset")

    def ask_reset(message, action):
        confirm.ask(message, on_yes=action, pack_kw=dict(side="bottom", fill="x", padx=12, pady=4, before=nb))

    def timer_reset():
        t = S.timer
        if t["end"] is None and t["left"] in (0, t["total"]):
            do_timer_reset()
        else:
            ask_reset("Reset the timer? Its progress is lost.", do_timer_reset)

    def do_timer_reset():
        t = S.timer
        t["end"] = None
        secs = read_fields()
        t["total"] = t["left"] = float(secs if secs > 0 else 300)
        refresh_timer()

    btn_row = theme.Frame(pg_timer)
    btn_row.pack(pady=14)
    t_go = theme.Button(btn_row, "Start", kind="primary", command=timer_start_pause, size=12)
    t_go.pack(side="left", padx=6)
    theme.Button(btn_row, "Reset", command=timer_reset, size=12).pack(side="left", padx=6)

    def refresh_timer():
        t = S.timer
        left = max(0.0, t["end"] - time.time()) if t["end"] is not None else t["left"]
        t_display.config(text=fmt_hms(left), fg=theme.INFO if t["end"] is not None else theme.FG)
        t_bar["value"] = (100.0 * (1 - left / t["total"])) if t["total"] else 0
        running = t["end"] is not None
        t_go.config(text="Pause" if running else ("Resume" if 0 < t["left"] < t["total"] else "Start"))

    if S.timer["end"] is None and S.timer["left"] == S.timer["total"]:
        set_fields(S.timer["total"])

    # -------------------------------------------------------------- stopwatch
    sw_display = theme.Label(pg_sw, text="00:00.00", bg=theme.BG, fg=theme.FG, font=BIG)
    sw_display.pack(pady=(24, 10))

    def sw_elapsed():
        sw = S.sw
        return sw["base"] + ((time.time() - sw["start"]) if sw["start"] is not None else 0.0)

    def sw_start_stop():
        sw = S.sw
        if sw["start"] is None:
            sw["start"] = time.time()
        else:
            sw["base"] = sw_elapsed()
            sw["start"] = None
        refresh_sw()

    def sw_lap():
        sw = S.sw
        if sw["start"] is None:
            return
        total = sw_elapsed()
        prev = sw["laps"][-1][1] if sw["laps"] else 0.0
        sw["laps"].append((total - prev, total))
        redraw_laps()

    def sw_reset():
        if S.sw["laps"] or sw_elapsed():
            ask_reset("Reset the stopwatch? The time and laps are lost.", do_sw_reset)

    def do_sw_reset():
        S.sw.update(start=None, base=0.0, laps=[])
        refresh_sw()
        redraw_laps()

    sw_row = theme.Frame(pg_sw)
    sw_row.pack(pady=6)
    sw_go = theme.Button(sw_row, "Start", kind="primary", command=sw_start_stop, size=12)
    sw_go.pack(side="left", padx=6)
    theme.Button(sw_row, "Lap", command=sw_lap, size=12).pack(side="left", padx=6)
    theme.Button(sw_row, "Reset", command=sw_reset, size=12).pack(side="left", padx=6)

    lap_wrap = theme.Frame(pg_sw)
    lap_wrap.pack(fill="both", expand=True, padx=60, pady=(10, 8))
    lap_tv = ttk.Treeview(lap_wrap, columns=("Lap", "Time", "Total"), show="headings", selectmode="browse", height=6)
    for col, w in (("Lap", 70), ("Time", 140), ("Total", 140)):
        lap_tv.heading(col, text=col)
        lap_tv.column(col, width=w, anchor="center")
    lap_sb = ttk.Scrollbar(lap_wrap, orient="vertical", command=lap_tv.yview)
    lap_tv.configure(yscrollcommand=lap_sb.set)
    lap_tv.pack(side="left", fill="both", expand=True)
    lap_sb.pack(side="right", fill="y")

    def redraw_laps():
        lap_tv.delete(*lap_tv.get_children())
        for i, (lap, total) in reversed(list(enumerate(S.sw["laps"], 1))):
            lap_tv.insert("", "end", values=(i, fmt_hms(lap, cs=True), fmt_hms(total, cs=True)))

    def refresh_sw():
        running = S.sw["start"] is not None
        sw_display.config(text=fmt_hms(sw_elapsed(), cs=True), fg=theme.INFO if running else theme.FG)
        sw_go.config(text="Stop" if running else ("Resume" if S.sw["base"] > 0 else "Start"))

    redraw_laps()

    # ----------------------------------------------------------------- alarms
    theme.Label(
        pg_alarm,
        text="Alarms ring while Djinn Bin is open, even when you're in another tool.",
        muted=True, size=9,
    ).pack(anchor="w", padx=6, pady=(8, 4))

    form = theme.Card(pg_alarm)
    form.pack(fill="x", padx=4, pady=(0, 6))
    r1 = theme.Frame(form, bg=theme.BG_CARD)
    r1.pack(fill="x", padx=10, pady=(8, 2))
    theme.Label(r1, text="Time", bg=theme.BG_CARD, fg=theme.FG_MUTED, font=(theme.FONT_FAMILY, 9)).pack(side="left")
    v_time = tk.StringVar(value=(datetime.datetime.now() + datetime.timedelta(minutes=1)).strftime("%H:%M"))
    theme.Entry(r1, textvariable=v_time, width=9).pack(side="left", padx=(6, 14))
    theme.Label(r1, text="Label", bg=theme.BG_CARD, fg=theme.FG_MUTED, font=(theme.FONT_FAMILY, 9)).pack(side="left")
    v_alabel = tk.StringVar()
    theme.Entry(r1, textvariable=v_alabel, width=30).pack(side="left", padx=(6, 0), fill="x", expand=True)

    r2 = theme.Frame(form, bg=theme.BG_CARD)
    r2.pack(fill="x", padx=10, pady=2)
    theme.Label(r2, text="Repeat", bg=theme.BG_CARD, fg=theme.FG_MUTED, font=(theme.FONT_FAMILY, 9)).pack(side="left", padx=(0, 6))
    day_vars = []
    for i, name in enumerate(DAY_NAMES):
        v = tk.BooleanVar(value=False)
        day_vars.append(v)
        theme.Checkbutton(r2, text=name, variable=v, bg=theme.BG_CARD, activebackground=theme.BG_CARD).pack(side="left")

    r3 = theme.Frame(form, bg=theme.BG_CARD)
    r3.pack(fill="x", padx=10, pady=(2, 8))
    theme.Label(r3, text="or on date", bg=theme.BG_CARD, fg=theme.FG_MUTED, font=(theme.FONT_FAMILY, 9)).pack(side="left", padx=(0, 6))
    v_date = tk.StringVar()
    theme.Entry(r3, textvariable=v_date, width=12).pack(side="left")
    theme.Label(r3, text="(YYYY-MM-DD, leave blank for next time it's that time)", bg=theme.BG_CARD,
             fg=theme.FG_MUTED, font=(theme.FONT_FAMILY, 8)).pack(side="left", padx=6)
    list_wrap = theme.Frame(pg_alarm)
    list_wrap.pack(fill="both", expand=True, padx=4)
    a_tv = ttk.Treeview(list_wrap, columns=("On", "Time", "Repeat", "Label"), show="headings", selectmode="browse", height=6)
    for col, w, anc in (("On", 50, "center"), ("Time", 80, "center"), ("Repeat", 170, "w"), ("Label", 320, "w")):
        a_tv.heading(col, text=col)
        a_tv.column(col, width=w, anchor=anc, stretch=(col == "Label"))
    a_sb = ttk.Scrollbar(list_wrap, orient="vertical", command=a_tv.yview)
    a_tv.configure(yscrollcommand=a_sb.set)
    a_tv.pack(side="left", fill="both", expand=True)
    a_sb.pack(side="right", fill="y")

    def redraw_alarms():
        if not ui["alive"]:
            return
        a_tv.delete(*a_tv.get_children())
        for a in sorted(S.alarms, key=lambda x: (x.get("date") or "", x["time"])):
            a_tv.insert("", "end", iid=a["id"],
                        values=("✔" if a.get("enabled", True) else "—", a["time"], describe_repeat(a), a.get("label", "")))

    hist = {"undo": [], "redo": [], "pending": None}

    def snap():
        return [dict(a) for a in S.alarms]

    def remember(by_person=True):
        hist["undo"].append((snap(), by_person))
        hist["redo"].clear()

    def saved():
        hist["pending"] = None
        save_alarms()

    def move(source, target):
        if not hist[source]:
            return
        state, by_person = hist[source].pop()
        hist[target].append((snap(), by_person))
        S.alarms[:] = state
        if by_person:              # written when the app is left, never straight away
            hist["pending"] = snap()
        redraw_alarms()

    def clear_alarms():
        if S.alarms:
            remember(by_person=False)
            S.alarms[:] = []
            redraw_alarms()
            status.warning("Cleared. Undo brings them back. Saved alarms also return when you come back.")

    def add_alarm():
        hhmm = parse_clock(v_time.get())
        if not hhmm:
            status.warning("Enter a time like 7:30, 19:30 or 7:30pm.")
            return
        days = [i for i, v in enumerate(day_vars) if v.get()]
        date = v_date.get().strip()
        if date:
            try:
                datetime.date.fromisoformat(date)
            except ValueError:
                status.warning("Dates look like 2026-12-31.")
                return
            days = []
        elif not days:
            date = next_once_date(hhmm)
        alarm = {"id": uuid.uuid4().hex, "time": hhmm, "label": v_alabel.get().strip(),
                 "days": days, "date": date, "enabled": True}
        remember()
        S.alarms.append(alarm)
        S.last_check = max(S.last_check or datetime.datetime.now(), datetime.datetime.now())
        saved()
        status.success(f"Alarm set for {hhmm} ({describe_repeat(alarm)}).")
        v_alabel.set("")
        redraw_alarms()

    def selected():
        sel = a_tv.selection()
        return next((a for a in S.alarms if a["id"] == sel[0]), None) if sel else None

    def toggle_alarm():
        a = selected()
        if not a:
            status.warning("Select an alarm first.")
            return
        remember()
        a["enabled"] = not a.get("enabled", True)
        if a["enabled"] and a.get("date") and a["date"] < datetime.date.today().isoformat():
            a["date"] = next_once_date(a["time"])      # a finished one-off: re-arm for next time
        saved()
        redraw_alarms()

    def delete_alarm():
        a = selected()
        if not a:
            status.warning("Select an alarm first.")
            return
        remember()
        S.alarms.remove(a)
        saved()
        redraw_alarms()

    btns = theme.Frame(pg_alarm)
    btns.pack(fill="x", padx=4, pady=6)
    theme.Button(btns, "Add alarm", kind="primary", command=add_alarm).pack(side="left", padx=3)
    theme.Button(btns, "Turn on / off", command=toggle_alarm).pack(side="left", padx=3)
    theme.Button(btns, "Delete", kind="danger", command=delete_alarm).pack(side="left", padx=3)
    theme.Button(btns, "Undo", command=lambda: move("undo", "redo")).pack(side="left", padx=3)
    theme.Button(btns, "Redo", command=lambda: move("redo", "undo")).pack(side="left", padx=3)
    theme.Button(btns, "Clear", command=clear_alarms).pack(side="left", padx=3)
    theme.Button(btns, "Test sound", command=lambda: ring("🔔 Test", "This is what an alarm looks like.")).pack(side="right", padx=3)

    S.alarms = load_alarms()      # coming back shows what was last saved
    S.on_change = redraw_alarms
    redraw_alarms()

    # ------------------------------------------------------------ live refresh
    def refresh():
        if not ui["alive"]:
            return
        refresh_timer()
        refresh_sw()
        ui["job"] = root.after(100, refresh)

    refresh()

    def cleanup():
        ui["alive"] = False
        if hist["pending"] is not None:
            S.alarms[:] = hist["pending"]
            save_alarms()
        S.alarms = load_alarms()
        hist.update(undo=[], redo=[], pending=None)   # Undo is forgotten on leaving
        if S.on_change is redraw_alarms:
            S.on_change = None
        if ui["job"] is not None:
            try:
                root.after_cancel(ui["job"])
            except Exception:  # noqa: BLE001
                pass
        # Timer, stopwatch and alarms deliberately keep running in the background.

    return container, cleanup
