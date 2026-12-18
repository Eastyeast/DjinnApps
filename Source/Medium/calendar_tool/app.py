"""
Calendar tool: month view with the ability to add / view / delete simple
text notes ("events") on any date. All notes live together in one JSON
file inside CALENDAR_DIR. Clearing a date's note removes that entry from
the JSON entirely (it isn't just left blank).
"""

import importlib, sys, types


def _ffmpeg_fallback():
    import shutil
    def get_ffmpeg():
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return shutil.which("ffmpeg")
    return types.SimpleNamespace(get_ffmpeg=get_ffmpeg, get_ffprobe=lambda: shutil.which("ffprobe"))


def _cpu_video():
    return types.SimpleNamespace(
        video_encode_args=lambda f, crf, preset="medium", want=None:
            (["-c:v", "libx264", "-preset", preset, "-crf", str(crf)], False),
        hw_device_args=lambda f, want=None: [],
        upload_filter_parts=lambda f, want=None: [])


def _optional(name, fallback):
    try:
        return importlib.import_module(name)
    except ImportError:
        return fallback()


ffmpeg_locate = _optional("ffmpeg_locate", _ffmpeg_fallback)
gpu_video = _optional("gpu_video", _cpu_video)


def _bundled(name, source):
    """A helper carried inside this app, so it needs nothing else from the Hub."""
    module = types.ModuleType(__name__ + "_" + name)
    sys.modules[module.__name__] = module
    module.ffmpeg_locate = ffmpeg_locate
    exec(compile(source, name, "exec"), module.__dict__)
    return module

_aio_undo = _bundled('aio_undo', '"""Undo / Redo buttons for any editable text box."""\nimport tkinter as tk\n\nimport theme\n\n\ndef undo_bar(widget):\n    """Turn on undo for a Text widget and put Undo / Redo buttons just above it."""\n    widget.configure(undo=True)\n    delete = widget.delete\n\n    def replace_aware_delete(start, end=None):\n        delete(start, end)\n        if str(start) == "1.0" and str(end).startswith("end"):\n            # the app loaded something else: undo must not bring the old text into it\n            widget.after_idle(widget.edit_reset)\n\n    widget.delete = replace_aware_delete\n\n    def step(action):\n        try:\n            action()\n        except tk.TclError:\n            pass  # nothing left to undo or redo\n\n    def attach():\n        if not widget.winfo_exists():\n            return\n        bar = theme.Frame(widget.master)\n        theme.Button(bar, "Undo", lambda: step(widget.edit_undo), size=9, padx=8, pady=1).pack(side="left")\n        theme.Button(bar, "Redo", lambda: step(widget.edit_redo), size=9, padx=8, pady=1).pack(side="left", padx=(4, 0))\n        if widget.winfo_manager() == "pack":\n            bar.pack(side="top", anchor="e", pady=(0, 2), before=widget)\n        else:\n            bar.place(in_=widget, relx=1.0, rely=0.0, anchor="ne")\n            bar.lift()\n        widget.edit_reset()\n\n    widget.after_idle(attach)\n\n\ndef history(parent, get, put, key=None, **pack):\n    """Undo / Redo buttons for anything that isn\'t typing.\n\n    get() returns a copy of the current state and put(state) applies one. The state is\n    checked a few times a second, so every way of changing it is picked up.\n    key() names what the state belongs to; history starts again when it changes."""\n    key = key or (lambda: None)\n    past, future = [], []\n    mem = {"now": get(), "seen": get(), "key": key()}\n\n    def commit():\n        state = get()\n        if key() != mem["key"]:\n            past.clear()\n            future.clear()\n            mem.update(now=state, key=key())\n        elif state != mem["now"]:\n            past.append(mem["now"])\n            del past[:-50]\n            future.clear()\n            mem["now"] = state\n\n    def watch():\n        if not parent.winfo_exists():\n            return\n        state = get()\n        if state == mem["seen"]:  # settled, so one drag is one step\n            commit()\n        mem["seen"] = state\n        parent.after(300, watch)\n\n    def move(source, other):\n        commit()\n        if source:\n            other.append(mem["now"])\n            put(source.pop())\n            mem["now"] = mem["seen"] = get()\n\n    bar = theme.Frame(parent)\n    theme.Button(bar, "Undo", lambda: move(past, future), size=9).pack(side="left")\n    theme.Button(bar, "Redo", lambda: move(future, past), size=9).pack(side="left", padx=(4, 0))\n    bar.pack(**(pack or {"side": "left", "padx": 3}))\n    parent.after(300, watch)\n')

import calendar
import datetime
import json
import os
import re
import tkinter as tk

import holidays

history = _aio_undo.history
import theme
from aio_paths import FILES_ROOT

CALENDAR_DIR = str(FILES_ROOT / "Calender" / "Notes")
DATA_PATH = os.path.join(CALENDAR_DIR, "calendar_events.json")

# Earlier versions of this tool stored notes differently: a single JSON
# blob at the project root, and (briefly) one .txt file per date inside
# CALENDAR_DIR. Both get folded into DATA_PATH automatically so nothing
# from either version gets lost in the switch.
_OLD_ROOT_JSON_PATH = os.path.join(str(FILES_ROOT.parent), "calendar_events.json")
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.txt$")


def _ensure_dir():
    os.makedirs(CALENDAR_DIR, exist_ok=True)


def _migrate_if_needed(events):
    changed = False

    if os.path.isfile(_OLD_ROOT_JSON_PATH):
        try:
            with open(_OLD_ROOT_JSON_PATH, "r", encoding="utf-8") as f:
                old = json.load(f)
            for key, text in old.items():
                if text and text.strip() and key not in events:
                    events[key] = text.strip()
                    changed = True
            os.remove(_OLD_ROOT_JSON_PATH)
        except Exception:
            pass

    try:
        for fname in os.listdir(CALENDAR_DIR):
            m = _DATE_RE.match(fname)
            if not m:
                continue
            path = os.path.join(CALENDAR_DIR, fname)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    text = f.read()
            except Exception:
                continue
            key = m.group(1)
            if text.strip() and key not in events:
                events[key] = text.strip()
                changed = True
            try:
                os.remove(path)
            except Exception:
                pass
    except Exception:
        pass

    return changed


def load_events():
    _ensure_dir()
    events = {}
    if os.path.isfile(DATA_PATH):
        try:
            with open(DATA_PATH, "r", encoding="utf-8") as f:
                events = json.load(f)
        except Exception:
            events = {}
            try:  # keep the unreadable file, so a new note can't overwrite it
                os.replace(DATA_PATH, DATA_PATH + ".bad")
            except OSError:
                pass
    if _migrate_if_needed(events):
        save_events(events)
    return events


def save_events(events):
    _ensure_dir()
    with open(DATA_PATH + ".tmp", "w", encoding="utf-8") as f:
        json.dump(events, f, indent=2)
    os.replace(DATA_PATH + ".tmp", DATA_PATH)


def build(parent, root):
    container = theme.Frame(parent)

    today = datetime.date.today()
    state = {"year": today.year, "month": today.month, "events": load_events()}

    header = theme.Frame(container)
    header.pack(fill="x", pady=8)
    month_label = theme.Title(header, "", size=16)
    month_label.pack(side="left", expand=True)

    # The note box lives in a fixed-height slot that is always reserved, so
    # opening/closing it never changes the calendar's size or moves the dates.
    note_slot = theme.Frame(container, height=46)
    note_slot.pack(fill="x", padx=10, pady=(0, 6))
    note_slot.pack_propagate(False)

    grid_frame = theme.Frame(container)
    grid_frame.pack(fill="both", expand=True, padx=10)

    input_bar = theme.InputBar(note_slot, width=36)

    def key_for(y, m, d):
        return f"{y:04d}-{m:02d}-{d:02d}"

    def day_clicked(y, m, d):
        key = key_for(y, m, d)
        existing = state["events"].get(key, "")

        def apply(text):
            if text.strip() == "":
                state["events"].pop(key, None)
            else:
                state["events"][key] = text.strip()
            save_events(state["events"])
            draw_month()

        input_bar.ask(
            f"Note for {y}-{m:02d}-{d:02d} (leave blank to remove):",
            on_submit=apply,
            initial=existing,
            pack_kw=dict(expand=True),  # no fill: centered in the slot,
        )

    def draw_month():
        for widget in grid_frame.winfo_children():
            widget.destroy()

        y, m = state["year"], state["month"]
        month_label.config(text=f"{calendar.month_name[m]} {y}")

        days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        for c, d in enumerate(days):
            theme.Label(grid_frame, text=d, bold=True).grid(
                row=0, column=c, sticky="nsew", padx=2, pady=2
            )

        holiday_data = holidays.country_holidays("US", years=y, observed=False)

        def short_holiday_name(name):
            # Prefer compact names so the label remains readable even when the
            # calendar is resized very small.
            replacements = {
                "Juneteenth National Independence Day": "Juneteenth",
                "Independence Day": "Independence Day",
                "Martin Luther King Jr. Day": "MLK Day",
                "Washington's Birthday": "Presidents' Day",
                "Memorial Day": "Memorial Day",
                "Labor Day": "Labor Day",
                "Columbus Day": "Columbus Day",
                "Veterans Day": "Veterans Day",
                "Thanksgiving Day": "Thanksgiving",
                "Christmas Day": "Christmas",
                "New Year's Day": "New Year's",
            }
            compact = replacements.get(name, name)
            compact = re.sub(r"\s*\([^)]*\)", "", compact).strip()
            return compact


        holiday_by_day = {
            day: short_holiday_name(name)
            for day, name in holiday_data.items()
            if day.year == y and day.month == m
        }

        cal = calendar.Calendar(firstweekday=0)
        week_rows = list(cal.monthdayscalendar(y, m))

        for r, week in enumerate(week_rows, start=1):
            for c, day in enumerate(week):
                if day == 0:
                    theme.Frame(grid_frame, bg=theme.BG, bd=0, highlightthickness=0).grid(row=r, column=c, sticky="nsew", padx=1, pady=1)
                    continue
                key = key_for(y, m, day)
                has_event = key in state["events"]
                holiday_name = holiday_by_day.get(datetime.date(y, m, day))
                is_today = (y, m, day) == (today.year, today.month, today.day)
                if has_event:
                    bg = theme.ACCENT
                    fg = theme.FG_ON_ACCENT
                elif is_today:
                    bg = theme.INFO
                    fg = theme.FG_ON_ACCENT
                else:
                    bg = theme.BG_RAISED
                    fg = theme.FG
                cell = theme.Frame(grid_frame, bg=bg, cursor="hand2", bd=0, highlightthickness=0)
                cell.grid(row=r, column=c, sticky="nsew", padx=1, pady=1)
                cell.grid_propagate(False)

                click_cmd = lambda d=day: day_clicked(y, m, d)

                # Build the cell in two responsive regions: date number on top,
                # holiday name underneath.  Using grid here instead of a fixed
                # wraplength/placed height keeps the holiday label from being
                # clipped when the main window is resized.
                cell.grid_rowconfigure(0, weight=0, minsize=0)
                cell.grid_rowconfigure(1, weight=1, minsize=0)
                cell.grid_columnconfigure(0, weight=1)

                date_text = str(day) + (" \U0001F4DD" if has_event else "")
                date_label = theme.Label(
                    cell,
                    text=date_text,
                    bg=bg,
                    fg=fg,
                    anchor="n",
                    justify="center",
                    cursor="hand2",
                 font="TkDefaultFont")
                date_label.grid(row=0, column=0, sticky="nsew", padx=2, pady=(2, 0))
                # Keep the date row at its natural height. This makes the holiday
                # region start immediately after the actual date number rather
                # than after a fixed-height spacer that changes the visual center
                # when the window is resized.

                if holiday_name:
                    holiday_label = theme.Label(
                        cell,
                        text=holiday_name,
                        bg=bg,
                        fg=fg,
                        anchor="center",
                        justify="center",
                        cursor="hand2",
                        bd=0,
                        padx=0,
                        pady=0,
                     font="TkDefaultFont")
                    holiday_label.grid(row=1, column=0, sticky="nsew", padx=3, pady=(1, 2))

                    def _resize_holiday(event, label=holiday_label, original=holiday_name):
                        # The holiday region is whatever space remains below the
                        # date number.  Pick the largest font that fits both the
                        # width and the available height, and only wrap when there
                        # is enough vertical room for multiple lines.
                        width = max(1, event.width - 6)
                        height = max(1, event.height - 3)

                        import tkinter.font as tkfont

                        for size in (9, 8, 7, 6, 5):
                            font = tkfont.Font(root=label, family="TkDefaultFont", size=size)
                            single_line_w = font.measure(original)
                            line_h = font.metrics("linespace")
                            if single_line_w <= width and line_h <= height:
                                label.configure(font=("TkDefaultFont", size), wraplength=0)
                                label.configure(text=original)
                                return

                        # If the full name cannot fit on one line, allow a wrap
                        # only when two lines can physically fit.
                        for size in (8, 7, 6, 5):
                            font = tkfont.Font(root=label, family="TkDefaultFont", size=size)
                            line_h = font.metrics("linespace")
                            if line_h * 2 <= height:
                                label.configure(font=("TkDefaultFont", size), wraplength=width, text=original)
                                return

                        # Extremely small cells: use a compact version and never
                        # let a long holiday push into the date-number area.
                        compact = {
                            "Independence Day": "4th of July",
                            "Presidents' Day": "Presidents Day",
                            "Columbus Day": "Columbus",
                            "Veterans Day": "Veterans",
                            "Thanksgiving": "Thanksgiving",
                            "Memorial Day": "Memorial",
                            "Labor Day": "Labor",
                            "New Year's": "New Year's",
                        }.get(original, original)
                        label.configure(font=("TkDefaultFont", 5), wraplength=width, text=compact)

                    holiday_label.bind("<Configure>", _resize_holiday, add="+")

                # Clicking anywhere in the cell still opens the date.
                cell.bind("<Button-1>", lambda _e, d=day: day_clicked(y, m, d))

        # Every column and every week row is in a "uniform" group, so all day
        # blocks are exactly the same size whether or not they hold a holiday
        # or note, and whether the month has 4, 5 or 6 weeks. The weekday
        # header row stays its natural height.
        for c in range(7):
            grid_frame.columnconfigure(c, weight=1, uniform="day_col")
        grid_frame.rowconfigure(0, weight=0, uniform="")
        for r in range(1, len(week_rows) + 1):
            grid_frame.rowconfigure(r, weight=1, uniform="day_row")
        # Clear leftover settings when a previous month had more weeks.
        for r in range(len(week_rows) + 1, 8):
            grid_frame.rowconfigure(r, weight=0, uniform="", minsize=0)

    def change_month(delta):
        input_bar.hide()
        m = state["month"] + delta
        y = state["year"]
        if m < 1:
            m = 12
            y -= 1
        elif m > 12:
            m = 1
            y += 1
        state["month"], state["year"] = m, y
        draw_month()

    nav = theme.Frame(container)
    nav.pack(fill="x", pady=6)
    theme.Button(nav, "< Prev", command=lambda: change_month(-1)).pack(side="left", padx=10)
    theme.Button(
        nav, "Today", command=lambda: (input_bar.hide(), state.update(year=today.year, month=today.month), draw_month())
    ).pack(side="left")
    theme.Button(nav, "Next >", command=lambda: change_month(1)).pack(side="right", padx=10)

    draw_month()
    def put_events(events):
        state["events"].clear()
        state["events"].update(events)
        save_events(state["events"])
        draw_month()

    history(nav, lambda: dict(state["events"]), put_events)

    return container
