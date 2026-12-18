"""Clipboard History: everything you copy as text, searchable, with pinning.

Once this tool has been opened, a small background watcher keeps recording
text you copy for as long as the Hub is running -- even while you're in other
tools -- so you can come back and grab something from ten copies ago.

Privacy notes:
  * Only text is recorded. Items over 100,000 characters are skipped.
  * Passwords copied from the Hub's Password Manager are never recorded
    (it calls clipboard_history.suppress() when it copies one).
  * "Pause recording" stops capture instantly, and "Save to disk" can be
    switched off so history only lives in memory.
  * Pinned items survive "Clear unpinned" and the item limit.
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

import hashlib
import json
import os
import time
import tkinter as tk

undo_bar = _aio_undo.undo_bar
import theme
from aio_paths import tool_dir

TOOL = "Clipboard History"
DATA_DIR = str(tool_dir(TOOL, "History"))
LOG_DIR = str(tool_dir(TOOL, "Logs"))
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
MAX_ITEMS = 200
MAX_CHARS = 100_000
POLL_MS = 600
SEEN_FILE = os.path.join(DATA_DIR, "last_seen.txt")     # a hash, never the text
DEBUG_LOG = os.path.join(LOG_DIR, "clipboard_debug.log")


def _hash(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest() if text else ""


def _short(text):
    t = (text or "").replace("\n", " ")
    return t[:60] + ("..." if len(t) > 60 else "")


def _log(msg):
    """Debug log for tracking down missed copies. Only the first 60
    characters of each copy are written, and only while recording."""
    try:
        with open(DEBUG_LOG, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%H:%M:%S ") + msg + "\n")
    except OSError:
        pass


class _Store:
    """Shared, module-level state so recording continues after the tool closes."""

    def __init__(self):
        self.items = []          # newest first: {"t": text, "ts": float, "pin": bool}
        self.pause = False
        self.save = True
        self.last_seen = None
        self.ignore = set()      # texts we must not record (e.g. copied passwords)
        self.watching = False
        self.listeners = []      # callables to run when items change
        self._load()

    # -- persistence ---------------------------------------------------------
    def _load(self):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
                s = json.load(fh)
            self.save = bool(s.get("save", True))
            self.pause = bool(s.get("pause", False))
        except (OSError, ValueError):
            pass
        if self.save:
            try:
                with open(HISTORY_FILE, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                self.items = [i for i in data if isinstance(i, dict) and isinstance(i.get("t"), str)]
            except (OSError, ValueError):
                self.items = []

    def load_seen_hash(self):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            return ""

    def mark_seen(self, text):
        """Remember `text` as handled, in memory and on disk, so it isn't
        re-recorded after a restart just because it's still on the clipboard
        (that is how deleted items were coming back)."""
        self.last_seen = text
        try:
            with open(SEEN_FILE, "w", encoding="utf-8") as fh:
                fh.write(_hash(text))
        except OSError:
            pass

    def persist(self):
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
                json.dump({"save": self.save, "pause": self.pause}, fh)
            if self.save:
                with open(HISTORY_FILE, "w", encoding="utf-8") as fh:
                    json.dump(self.items, fh)
            elif os.path.isfile(HISTORY_FILE):
                os.remove(HISTORY_FILE)   # turning saving off also removes the file
        except OSError:
            pass

    # -- items ---------------------------------------------------------------
    def add(self, text):
        for i, it in enumerate(self.items):
            if it["t"] == text:           # re-copied: bring it to the top
                it["ts"] = time.time()
                self.items.insert(0, self.items.pop(i))
                break
        else:
            self.items.insert(0, {"t": text, "ts": time.time(), "pin": False})
        # Trim, but never drop pinned items.
        unpinned = [i for i in self.items if not i["pin"]]
        if len(unpinned) > MAX_ITEMS:
            drop = {id(i) for i in unpinned[MAX_ITEMS:]}
            self.items = [i for i in self.items if id(i) not in drop]
        self.persist()
        self.notify()

    def notify(self):
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:
                pass


STORE = _Store()


def suppress(text):
    """Tell the history not to record `text` (used for copied passwords)."""
    if text:
        STORE.ignore.add(text)
        STORE.mark_seen(text)


def _start_watcher(root):
    if STORE.watching:
        return
    STORE.watching = True

    last_read = {"v": object()}
    _log("---- watcher started ----")

    def tick():
        try:
            if not STORE.pause:
                try:
                    text = root.clipboard_get()
                except tk.TclError as e:
                    text = None           # empty, or not text (an image, files...)
                    if last_read["v"] != ("ERR", str(e)):
                        last_read["v"] = ("ERR", str(e))
                        _log(f"read error: {e}")
                if text is not None and text != last_read["v"]:
                    last_read["v"] = text
                    if text == STORE.last_seen:
                        shown = "<hidden>" if text in STORE.ignore else repr(_short(text))
                        _log(f"read {shown} -> skipped, same as last seen")
                if text and text != STORE.last_seen:
                    STORE.mark_seen(text)
                    if text in STORE.ignore:
                        _log("read <hidden> -> skipped, suppressed (password)")
                    elif len(text) <= MAX_CHARS and text.strip():
                        STORE.add(text)
                        _log(f"read {_short(text)!r} -> RECORDED")
                    else:
                        _log(f"read {_short(text)!r} -> skipped, blank or too long")
        except Exception as e:
            _log(f"watcher exception: {e!r}")
        try:
            root.after(POLL_MS, tick)
        except Exception:
            STORE.watching = False

    root.after(POLL_MS, tick)


def _one_line(text, limit=110):
    s = " ⏎ ".join(line.strip() for line in text.strip().splitlines() if line.strip()) or text.strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def build(parent, root):
    container = theme.Frame(parent)
    ui = {"alive": True, "shown": []}   # shown: list of items matching the search

    # First time the tool is opened this session: record what's on the
    # clipboard only if it's new since the watcher last ran (compared by a
    # saved hash). Something you already handled, or deleted, stays gone.
    if STORE.last_seen is None:
        try:
            cur = root.clipboard_get()
        except tk.TclError:
            cur = None
        if cur:
            if _hash(cur) == STORE.load_seen_hash():
                STORE.last_seen = cur
                _log(f"open: {_short(cur)!r} already handled before, not re-added")
            else:
                STORE.mark_seen(cur)
                if (not STORE.pause and cur not in STORE.ignore and cur.strip()
                        and len(cur) <= MAX_CHARS):
                    STORE.add(cur)
                    _log(f"open: {_short(cur)!r} -> RECORDED")
    _start_watcher(root)

    theme.Label(
        container,
        text="Recording text you copy while Djinn Bin is open. Double-click an item to copy it back.",
        muted=True, wraplength=900, justify="left",
    ).pack(anchor="w", padx=12, pady=(10, 4))

    status = theme.StatusLine(container)
    status.pack(side="bottom", anchor="w", padx=12, pady=(0, 6))

    actions = theme.Frame(container)
    actions.pack(side="bottom", fill="x", padx=12, pady=(4, 4))

    top = theme.Frame(container)
    top.pack(fill="x", padx=12, pady=(0, 4))
    theme.Label(top, text="Search:").pack(side="left", padx=(0, 6))
    q = tk.StringVar()
    theme.Entry(top, textvariable=q).pack(side="left", fill="x", expand=True, padx=(0, 10))
    v_pause = tk.BooleanVar(value=STORE.pause)
    v_save = tk.BooleanVar(value=STORE.save)

    def on_pause():
        STORE.pause = v_pause.get()
        STORE.persist()
        status.set("Recording paused." if STORE.pause else "Recording.", "warning" if STORE.pause else "muted")

    def on_save():
        STORE.save = v_save.get()
        STORE.persist()
        status.set("History is saved to disk." if STORE.save else "History is memory-only; saved file removed.", "muted")

    theme.Checkbutton(top, text="Pause recording", variable=v_pause, command=on_pause).pack(side="left", padx=4)
    theme.Checkbutton(top, text="Save to disk", variable=v_save, command=on_save).pack(side="left", padx=4)

    body = theme.Frame(container)
    body.pack(fill="both", expand=True, padx=12, pady=(0, 2))
    left = theme.Frame(body)
    left.pack(side="left", fill="both", expand=True)
    lb = theme.Listbox(left, selectmode="browse", activestyle="none")
    lb.pack(side="left", fill="both", expand=True)
    sb = tk.Scrollbar(left, orient="vertical", command=lb.yview)
    sb.pack(side="right", fill="y")
    lb.config(yscrollcommand=sb.set)

    right = theme.Frame(body)
    right.pack(side="left", fill="both", expand=True, padx=(8, 0))
    theme.Label(right, text="Full text", muted=True, size=9).pack(anchor="w")
    full = theme.Text(right, wrap="word", height=8)
    undo_bar(full)
    full.pack(fill="both", expand=True)
    full.config(state="disabled")

    def refresh(*_):
        if not ui["alive"]:
            return
        needle = q.get().strip().lower()
        sel_text = None
        cur = lb.curselection()
        if cur and cur[0] < len(ui["shown"]):
            sel_text = ui["shown"][cur[0]]["t"]
        items = [i for i in STORE.items if not needle or needle in i["t"].lower()]
        # pinned first, then by time
        items.sort(key=lambda i: (not i["pin"], -i["ts"]))
        ui["shown"] = items
        lb.delete(0, "end")
        for it in items:
            when = time.strftime("%H:%M", time.localtime(it["ts"])) if time.time() - it["ts"] < 86400 \
                else time.strftime("%b %d", time.localtime(it["ts"]))
            lb.insert("end", f"{'📌 ' if it['pin'] else '   '}{when}  {_one_line(it['t'])}")
        if sel_text is not None:
            for i, it in enumerate(items):
                if it["t"] == sel_text:
                    lb.selection_set(i)
                    break
        show_full()
        if not STORE.pause:
            n = len(STORE.items)
            status.set(f"{n} item{'s' if n != 1 else ''} recorded." if n else "Nothing recorded yet — copy some text.", "muted")

    def selected():
        cur = lb.curselection()
        if cur and cur[0] < len(ui["shown"]):
            return ui["shown"][cur[0]]
        return None

    def show_full(_e=None):
        it = selected()
        full.config(state="normal")
        full.delete("1.0", "end")
        if it:
            full.insert("1.0", it["t"])
        full.config(state="disabled")

    def copy_back(_e=None):
        it = selected()
        if not it:
            return
        # Mark it as already seen so the watcher doesn't treat our own copy as
        # new. (This used to call suppress(), which blocked that text for the
        # rest of the session, so copying it again from a browser did nothing.)
        STORE.mark_seen(it["t"])
        root.clipboard_clear()
        root.clipboard_append(it["t"])
        root.update_idletasks()
        STORE.add(it["t"])              # moves it to the top
        status.success("Copied back to the clipboard.")

    def toggle_pin():
        it = selected()
        if it:
            do(("pin", it))

    undo_stack, redo_stack = [], []  # forgotten when you leave

    def apply(change, back):
        kind, data = change
        if kind == "pin":
            data["pin"] = not data["pin"]
        elif (kind == "remove") != back:
            gone = {id(i) for _, i in data}
            STORE.items = [i for i in STORE.items if id(i) not in gone]
        else:  # put items back where they were; newer copies are kept
            for pos, item in data:
                STORE.items.insert(min(pos, len(STORE.items)), item)
        STORE.persist()
        refresh()

    def do(change):
        apply(change, False)
        undo_stack.append(change)
        redo_stack.clear()

    def undo(_=None):
        if not undo_stack:
            status.success("Nothing to undo.")
            return
        redo_stack.append(undo_stack.pop())
        apply(redo_stack[-1], True)

    def redo(_=None):
        if not redo_stack:
            status.success("Nothing to redo.")
            return
        undo_stack.append(redo_stack.pop())
        apply(undo_stack[-1], False)

    def delete_item():
        it = selected()
        if it:
            do(("remove", [(n, i) for n, i in enumerate(STORE.items) if i is it]))

    def clear_unpinned():
        from tkinter import messagebox
        gone = [(n, i) for n, i in enumerate(STORE.items) if not i["pin"]]
        if not gone or not messagebox.askyesno("Clear", "Clear everything except pinned items?", parent=container):
            return
        do(("remove", gone))
        status.success("Cleared everything except pinned items. Undo brings them back.")

    theme.Button(actions, "Copy", kind="primary", command=copy_back).pack(side="left", padx=3)
    theme.Button(actions, "Pin / Unpin", command=toggle_pin).pack(side="left", padx=3)
    theme.Button(actions, "Delete", command=delete_item).pack(side="left", padx=3)
    theme.Button(actions, "Undo", command=undo).pack(side="left", padx=3)
    theme.Button(actions, "Redo", command=redo).pack(side="left", padx=3)
    theme.Button(actions, "Clear Unpinned", kind="danger", command=clear_unpinned).pack(side="right", padx=3)

    lb.bind("<<ListboxSelect>>", show_full)
    lb.bind("<Double-1>", copy_back)
    lb.bind("<Return>", copy_back)
    lb.bind("<Delete>", lambda e: delete_item())
    lb.bind("<Control-z>", undo)
    lb.bind("<Control-y>", redo)
    q.trace_add("write", refresh)
    STORE.listeners.append(refresh)
    refresh()

    def cleanup():
        ui["alive"] = False
        try:
            STORE.listeners.remove(refresh)
        except ValueError:
            pass

    return container, cleanup
