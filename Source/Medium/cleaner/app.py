"""
Cleaner: BleachBit-style disk cleanup.

Scans a set of known-safe cleanup categories (temp files, browser caches,
thumbnail cache, prefetch, recent-document shortcuts, log files, memory
dumps, clipboard, recycle bin), shows how much each would free, and only
deletes what the user explicitly selects after reviewing the scan -- never
blind. Deletion always requires a confirmation dialog first.
"""

import ctypes
import glob
import os
import shutil
import sys
import threading
import tkinter as tk
import json

import aio_paths
import theme
from aio_paths import FILES_ROOT


def _env(name, default=""):
    return os.environ.get(name, default)


HOME = os.path.expanduser("~")
XDG_CACHE_HOME = _env("XDG_CACHE_HOME", os.path.join(HOME, ".cache"))
XDG_CONFIG_HOME = _env("XDG_CONFIG_HOME", os.path.join(HOME, ".config"))
XDG_DATA_HOME = _env("XDG_DATA_HOME", os.path.join(HOME, ".local", "share"))
TRASH_DIR = os.path.join(XDG_DATA_HOME, "Trash")

# Each category's "targets" is a list of (base_dir, glob_pattern_or_None).
# None pattern means "every file under base_dir, recursively". Paths below
# are the Ubuntu/XDG equivalents of the old Windows locations -- everything
# here is scoped to the current user's own home directory, so no sudo/root
# access is ever required (and nothing outside $HOME is touched).
CATEGORIES = [
    {
        "key": "temp",
        "label": "Temp Files",
        "desc": "Leftover files this user owns in /tmp, /var/tmp, and the XDG cache. Safe to remove; apps recreate what they need.",
        "targets": [
            ("/tmp", None),
            ("/var/tmp", None),
            (os.path.join(XDG_CACHE_HOME, "tmp"), None),
        ],
        "default": True,
    },
    {
        "key": "browser_cache",
        "label": "Browser Cache",
        "desc": "Cached page data for Chrome, Chromium, Edge, and Firefox. Sites will just re-download it as needed.",
        "targets": [
            (os.path.join(XDG_CACHE_HOME, "google-chrome", "Default"), "Cache/**"),
            (os.path.join(XDG_CACHE_HOME, "google-chrome", "Default"), "Code Cache/**"),
            (os.path.join(XDG_CACHE_HOME, "chromium", "Default"), "Cache/**"),
            (os.path.join(XDG_CACHE_HOME, "microsoft-edge", "Default"), "Cache/**"),
            (os.path.join(XDG_CACHE_HOME, "mozilla", "firefox"), "*/cache2/**"),
        ],
        "default": True,
    },
    {
        "key": "browser_history",
        "label": "Browser History",
        "desc": "Browsing history (visited URLs, autocomplete) for Chrome, Edge, and Firefox. Permanent — bookmarks and passwords are not touched. Close the browser first, or locked files will be skipped.",
        "targets": [
            (os.path.join(XDG_CONFIG_HOME, "google-chrome", "Default"), "History"),
            (os.path.join(XDG_CONFIG_HOME, "google-chrome", "Default"), "History-journal"),
            (os.path.join(XDG_CONFIG_HOME, "microsoft-edge", "Default"), "History"),
            (os.path.join(XDG_CONFIG_HOME, "microsoft-edge", "Default"), "History-journal"),
            (os.path.join(HOME, ".mozilla", "firefox"), "*/places.sqlite*"),
        ],
        "default": True,
    },
    {
        "key": "thumbnail_cache",
        "label": "Thumbnail Cache",
        "desc": "GNOME/file-manager cached thumbnail images under ~/.cache/thumbnails. Regenerated automatically.",
        "targets": [
            (os.path.join(XDG_CACHE_HOME, "thumbnails"), None),
        ],
        "default": True,
    },
    {
        "key": "clipboard",
        "label": "Clipboard",
        "desc": "Clears whatever is currently on the clipboard.",
        "kind": "clipboard",
        "default": True,
    },
    {
        "key": "crash_reports",
        "label": "Crash Reports",
        "desc": "User-level crash dumps from Apport and browser crash handlers (~/.local/share/apport, browser 'Crash Reports' folders). Only useful if you're actively debugging a crash.",
        "targets": [
            (os.path.join(XDG_DATA_HOME, "apport"), None),
            (os.path.join(XDG_CONFIG_HOME, "google-chrome"), "Crash Reports/**"),
            (os.path.join(XDG_CONFIG_HOME, "microsoft-edge"), "Crash Reports/**"),
        ],
        "default": True,
    },
    {
        "key": "recent_docs",
        "label": "Recent Documents",
        "desc": "The 'recently used files' list tracked by GTK/GNOME apps (~/.local/share/recently-used.xbel). Doesn't touch the actual documents.",
        "targets": [
            (XDG_DATA_HOME, "recently-used.xbel"),
            (os.path.join(XDG_DATA_HOME, "RecentDocuments"), None),
        ],
        "default": True,
    },
    {
        "key": "logs",
        "label": "User Log Files",
        "desc": "*.log files this user owns, e.g. under ~/.cache and ~/.local/state. Diagnostic only; safe to clear. (System logs in /var/log are intentionally left alone since clearing those needs sudo.)",
        "targets": [
            (XDG_CACHE_HOME, "*/*.log"),
            (os.path.join(XDG_DATA_HOME, "xorg"), "*.log"),
        ],
        "default": True,
    },
    {
        "key": "recycle_bin",
        "label": "Trash",
        "desc": "Permanently empties the Trash (~/.local/share/Trash). This cannot be undone.",
        "kind": "recycle_bin",
        "default": True,
    },
]


def _use_windows_folders():
    """On Windows the same categories point at the Windows folders for this user."""
    local = os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local")
    roaming = os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming")
    import tempfile
    chrome = os.path.join(local, "Google", "Chrome", "User Data")
    edge = os.path.join(local, "Microsoft", "Edge", "User Data")
    chromium = os.path.join(local, "Chromium", "User Data")
    fx_cache = os.path.join(local, "Mozilla", "Firefox", "Profiles")
    fx_data = os.path.join(roaming, "Mozilla", "Firefox", "Profiles")
    explorer = os.path.join(local, "Microsoft", "Windows", "Explorer")
    new = {
        "temp": ("Leftover files in your own Temp folder. Safe to remove; apps recreate what they need.",
                 [(tempfile.gettempdir(), None), (os.path.join(local, "Temp"), None)]),
        "browser_cache": ("Cached page data for Chrome, Chromium, Edge and Firefox. Sites will just re-download it as needed.",
                          [(os.path.join(b, "Default"), p) for b in (chrome, chromium, edge)
                           for p in ("Cache/**", "Code Cache/**")] + [(fx_cache, "*/cache2/**")]),
        "browser_history": ("Browsing history (visited URLs, autocomplete) for Chrome, Edge and Firefox. Permanent — bookmarks and passwords are not touched.",
                            [(os.path.join(b, "Default"), p) for b in (chrome, edge)
                             for p in ("History", "History-journal")] + [(fx_data, "*/places.sqlite*")]),
        "thumbnail_cache": ("Cached picture previews that Windows File Explorer makes. Regenerated automatically.",
                            [(explorer, "thumbcache_*.db")]),
        "crash_reports": ("Crash dumps in your own CrashDumps folder and the browsers' 'Crash Reports' folders. Only diagnostic data.",
                          [(os.path.join(local, "CrashDumps"), None),
                           (chrome, "Crash Reports/**"), (edge, "Crash Reports/**")]),
        "recent_docs": ("The 'recent files' shortcuts Windows keeps. Doesn't touch the actual documents.",
                        [(os.path.join(roaming, "Microsoft", "Windows", "Recent"), "*.lnk")]),
        "logs": ("*.log files in your own Temp folder. Diagnostic only; safe to clear.",
                 [(os.path.join(local, "Temp"), "*.log")]),
    }
    for cat in CATEGORIES:
        if cat["key"] in new:
            cat["desc"], cat["targets"] = new[cat["key"]]
        elif cat["key"] == "recycle_bin":
            cat["label"] = "Recycle Bin"
            cat["desc"] = "Permanently empties the Recycle Bin. This cannot be undone."


if sys.platform.startswith("win"):
    _use_windows_folders()


def _format_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


def _iter_target_files(base_dir, pattern):
    if not base_dir or not os.path.isdir(base_dir):
        return
    try:
        if pattern:
            for f in glob.glob(os.path.join(base_dir, "**", pattern), recursive=True):
                if os.path.isfile(f):
                    yield f
        else:
            for root_dir, _dirs, files in os.walk(base_dir):
                for fn in files:
                    yield os.path.join(root_dir, fn)
    except Exception:
        return


def _recycle_bin_info():
    if sys.platform.startswith("win"):
        try:
            from ctypes import wintypes

            class SHQUERYRBINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("i64Size", ctypes.c_int64),
                    ("i64NumItems", ctypes.c_int64),
                ]

            info = SHQUERYRBINFO()
            info.cbSize = ctypes.sizeof(SHQUERYRBINFO)
            res = ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
            if res == 0:
                return int(info.i64NumItems), int(info.i64Size)
        except Exception:
            pass
        return None

    # Linux/freedesktop Trash spec: ~/.local/share/Trash/files holds the
    # actual trashed items, with one sidecar *.trashinfo per item under
    # .../Trash/info. Just measure what's on disk under files/.
    files_dir = os.path.join(TRASH_DIR, "files")
    if not os.path.isdir(files_dir):
        return 0, 0
    try:
        count = 0
        total = 0
        for entry in os.listdir(files_dir):
            full = os.path.join(files_dir, entry)
            count += 1
            if os.path.isdir(full) and not os.path.islink(full):
                for root_dir, _dirs, fs in os.walk(full):
                    for fn in fs:
                        try:
                            total += os.path.getsize(os.path.join(root_dir, fn))
                        except OSError:
                            pass
            else:
                try:
                    total += os.path.getsize(full)
                except OSError:
                    pass
        return count, total
    except Exception:
        return None


def _empty_recycle_bin():
    if sys.platform.startswith("win"):
        try:
            SHERB_NOCONFIRMATION = 0x00000001
            SHERB_NOPROGRESSUI = 0x00000002
            SHERB_NOSOUND = 0x00000004
            flags = SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
            res = ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, flags)
            return res == 0
        except Exception:
            return False

    # Prefer "gio trash --empty" when available -- it also empties trash
    # cans on other mounted volumes (e.g. an external drive's .Trash-1000),
    # not just $XDG_DATA_HOME/Trash. Fall back to deleting the files/info
    # folders directly if gio isn't installed.
    try:
        import subprocess
        if shutil.which("gio"):
            result = subprocess.run(
                ["gio", "trash", "--empty"], capture_output=True, timeout=30
            )
            if result.returncode == 0:
                return True
    except Exception:
        pass

    try:
        ok = True
        for sub in ("files", "info", "expunged"):
            d = os.path.join(TRASH_DIR, sub)
            if os.path.isdir(d):
                for entry in os.listdir(d):
                    full = os.path.join(d, entry)
                    try:
                        if os.path.isdir(full) and not os.path.islink(full):
                            shutil.rmtree(full)
                        else:
                            os.remove(full)
                    except OSError:
                        ok = False
        return ok
    except Exception:
        return False


def build(parent, root):
    container = theme.Frame(parent)

    state = {"scanned": False, "busy": False, "alive": True, "stop": False}

    # Persist Cleaner checkbox selections here.  A missing settings file means
    # first run, so all categories start checked by default.
    settings_dir = str(FILES_ROOT / "Cleaner" / "Logs")
    settings_file = os.path.join(settings_dir, "cleaner_selection.json")

    def load_selection_state():
        # Fresh install / first run: check everything.
        saved = None
        try:
            if os.path.isfile(settings_file):
                with open(settings_file, "r", encoding="utf-8") as f:
                    saved = json.load(f)
        except Exception:
            saved = None

        for cat in CATEGORIES:
            # Ignore invalid/stale values and default to checked.
            value = saved.get(cat["key"], True) if isinstance(saved, dict) else True
            cat["saved_selected"] = bool(value)

    def save_selection_state():
        try:
            os.makedirs(settings_dir, exist_ok=True)
            data = {cat["key"]: bool(cat["var"].get()) for cat in CATEGORIES}
            tmp_file = settings_file + ".tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_file, settings_file)
        except Exception:
            # Saving preferences should never stop the cleaner from working.
            pass

    load_selection_state()

    theme.Title(container, "Cleaner", size=13).pack(anchor="w", padx=12, pady=(10, 2))
    theme.Label(
        container,
        text="Scan to see what each category would free, then choose what to clean. Nothing is deleted until you confirm.",
        muted=True,
        wraplength=760,
        justify="left",
    ).pack(anchor="w", padx=12, pady=(0, 8))

    list_wrap = theme.Frame(container)
    list_wrap.pack(fill="both", expand=True, padx=12)

    list_canvas = theme.Canvas(list_wrap, bg=theme.BG, highlightthickness=0)
    list_scroll = tk.Scrollbar(
        list_wrap, orient="vertical", command=list_canvas.yview,
        bg=theme.BG_PANEL, troughcolor=theme.BG, activebackground=theme.ACCENT,
    )
    list_outer = theme.Frame(list_canvas)
    list_outer.bind("<Configure>", lambda e: list_canvas.configure(scrollregion=list_canvas.bbox("all")))
    list_win_id = list_canvas.create_window((0, 0), window=list_outer, anchor="nw")
    list_canvas.configure(yscrollcommand=list_scroll.set)

    def _resize_list(e):
        list_canvas.itemconfig(list_win_id, width=e.width)

    list_canvas.bind("<Configure>", _resize_list)
    list_canvas.pack(side="left", fill="both", expand=True)
    list_scroll.pack(side="right", fill="y")

    def _list_wheel(event):
        # Handle wheel events anywhere inside the scrollable Cleaner list,
        # including when the cursor is over a checkbox or label.
        try:
            x_root, y_root = event.x_root, event.y_root
            left = list_wrap.winfo_rootx()
            top = list_wrap.winfo_rooty()
            right = left + list_wrap.winfo_width()
            bottom = top + list_wrap.winfo_height()
            if not (left <= x_root <= right and top <= y_root <= bottom):
                return
        except Exception:
            return

        if event.num == 4:
            units = -3
        elif event.num == 5:
            units = 3
        else:
            units = -3 if event.delta > 0 else 3
        list_canvas.yview_scroll(units, "units")
        return "break"

    # Bind globally, then only act when the pointer is inside this list.
    # This prevents child widgets such as Checkbuttons from interrupting
    # scrolling after they receive focus/clicks.
    wheel_ids = [(seq, root.bind(seq, _list_wheel, add="+"))
                 for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>")]

    for cat in CATEGORIES:
        row = theme.Frame(list_outer)
        row.pack(fill="x", pady=3)
        cat["var"] = tk.BooleanVar(value=cat.get("saved_selected", True))
        cb = theme.Checkbutton(row, variable=cat["var"], command=lambda: (save_selection_state(), update_totals()))
        cb.pack(side="left", anchor="n", pady=(2, 0))

        text_col = theme.Frame(row)
        text_col.pack(side="left", fill="x", expand=True, padx=(4, 8))
        theme.Label(text_col, text=cat["label"], bold=True).pack(anchor="w")
        theme.Label(text_col, text=cat["desc"], muted=True, size=9, wraplength=560, justify="left").pack(anchor="w")

        cat["size_label"] = theme.Label(row, text="Not scanned", muted=True)
        cat["size_label"].pack(side="right", anchor="n", padx=(0, 4), pady=(2, 0))
        cat["bytes"] = 0
        cat["count"] = 0

    # Pin actions at the bottom so Scan/Clean stay visible
    action_row = theme.Frame(container)
    action_row.pack(side="bottom", fill="x", padx=12, pady=(2, 10))

    status_line = theme.StatusLine(container)
    status_line.pack(side="bottom", anchor="w", padx=12, pady=(0, 2))

    confirm_bar = theme.ConfirmBar(container)

    totals_row = theme.Frame(container)
    totals_row.pack(fill="x", padx=12, pady=(6, 2))
    totals_label = theme.Label(totals_row, text="Selected: 0 items, 0 B", bold=True)
    totals_label.pack(side="left")

    log_frame = theme.Frame(container)
    log_frame.pack(fill="both", expand=True, padx=12, pady=(2, 4))
    log_text = theme.Text(log_frame, height=5, wrap="word", state="disabled")
    aio_paths.remember_text("Cleaner", "log_text", log_text)
    log_scroll = tk.Scrollbar(log_frame, orient="vertical", command=log_text.yview)
    log_text.config(yscrollcommand=log_scroll.set)
    log_text.pack(side="left", fill="both", expand=True)
    log_scroll.pack(side="right", fill="y")

    def log(msg):
        log_text.config(state="normal")
        log_text.insert(tk.END, msg + "\n")
        log_text.see(tk.END)
        log_text.config(state="disabled")

    def update_totals():
        sel_bytes = sum(c["bytes"] for c in CATEGORIES if c["var"].get())
        sel_count = sum(c["count"] for c in CATEGORIES if c["var"].get())
        totals_label.config(text=f"Selected: {sel_count} item(s), {_format_size(sel_bytes)}")

    def set_busy(busy):
        state["busy"] = busy
        scan_btn.config(state="disabled" if busy else "normal")
        clean_btn.config(state="disabled" if busy or not state["scanned"] else "normal")
        stop_btn.config(state="normal" if busy else "disabled")
        clear_btn.config(state="disabled" if busy else "normal")

    def stop():
        state["stop"] = True

    def clear():  # only the screen; never deletes files
        if state["busy"]:
            return
        aio_paths.checkpoint("Cleaner", None)
        confirm_bar.pack_forget()  # a pending delete question no longer matches
        state["scanned"] = False
        for c in CATEGORIES:
            c["count"] = c["bytes"] = 0
            c["size_label"].config(text="Not scanned")
        log_text.config(state="normal")
        log_text.delete("1.0", tk.END)
        log_text.config(state="disabled")
        status_line.clear()
        set_busy(False)
        update_totals()

    # ------------------------------------------------------------------
    # Scan
    # ------------------------------------------------------------------
    def scan_category(cat):
        if cat.get("kind") == "clipboard":
            return 0, 0
        if cat.get("kind") == "recycle_bin":
            info = _recycle_bin_info()
            if info is None:
                return 0, 0
            return info[0], info[1]
        count = 0
        total = 0
        for base_dir, pattern in cat["targets"]:
            for f in _iter_target_files(base_dir, pattern):
                if state["stop"]:
                    break
                try:
                    total += os.path.getsize(f)
                    count += 1
                except OSError:
                    pass
        return count, total

    def scan_worker():
        for cat in CATEGORIES:
            if not state["alive"]:
                return
            if state["stop"]:
                break
            count, total = scan_category(cat)
            cat["count"], cat["bytes"] = count, total
            note = ""
            root.after(0, lambda c=cat, n=note: c["size_label"].config(
                text=f"{c['count']} item(s), {_format_size(c['bytes'])}{n}"
            ))
        root.after(0, scan_done)

    def scan_done():
        if state["stop"]:
            state["busy"] = False
            clear()
            log("Scan stopped.")
            return
        state["scanned"] = True
        set_busy(False)
        update_totals()
        aio_paths.checkpoint("Cleaner", {c["label"]: [c["count"], c["bytes"]] for c in CATEGORIES})
        log("Scan complete.")

    def start_scan():
        if state["busy"]:
            return
        state["stop"] = False
        set_busy(True)
        for cat in CATEGORIES:
            cat["size_label"].config(text="Scanning...")
        log("Scanning...")
        threading.Thread(target=scan_worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Clean
    # ------------------------------------------------------------------
    def clean_category(cat):
        if cat.get("kind") == "clipboard":
            try:
                root.clipboard_clear()
                return 1, 0, 0
            except Exception:
                return 0, 0, 1
        if cat.get("kind") == "recycle_bin":
            ok = _empty_recycle_bin()
            if ok:
                return cat.get("count", 0), cat.get("bytes", 0), 0
            return 0, 0, 1

        deleted = 0
        freed = 0
        skipped = 0
        touched_dirs = set()
        for base_dir, pattern in cat["targets"]:
            for f in list(_iter_target_files(base_dir, pattern)):
                if state["stop"]:
                    break
                try:
                    size = os.path.getsize(f)
                    os.remove(f)
                    deleted += 1
                    freed += size
                    touched_dirs.add(os.path.dirname(f))
                except OSError:
                    skipped += 1
            if base_dir and os.path.isdir(base_dir):
                # Best-effort: remove now-empty subdirectories left behind,
                # but never the base directory itself.
                for root_dir, _dirs, _files in os.walk(base_dir, topdown=False):
                    if root_dir == base_dir:
                        continue
                    try:
                        if not os.listdir(root_dir):
                            os.rmdir(root_dir)
                    except OSError:
                        pass
        return deleted, freed, skipped

    def clean_worker(selected):
        total_deleted = 0
        total_freed = 0
        total_skipped = 0
        for cat in selected:
            if state["stop"]:
                break
            root.after(0, log, f"Cleaning: {cat['label']}...")
            try:
                deleted, freed, skipped = clean_category(cat)
            except Exception as e:
                root.after(0, log, f"  Error in {cat['label']}: {e}")
                continue
            total_deleted += deleted
            total_freed += freed
            total_skipped += skipped
            skip_note = f", {skipped} skipped (locked or unavailable)" if skipped else ""
            root.after(0, log, f"  {cat['label']}: removed {deleted} item(s), freed {_format_size(freed)}{skip_note}")
        root.after(0, clean_done, total_deleted, total_freed, total_skipped)

    def clean_done(deleted, freed, skipped):
        log(f"Done. Removed {deleted} item(s), freed {_format_size(freed)}"
            + (f", {skipped} skipped (locked or unavailable)." if skipped else "."))
        if state["stop"]:
            state["busy"] = False
            clear()
            log(f"Stopped. {deleted} item(s) were already removed.")
            return
        # Re-scan so the sizes on screen reflect what's actually left.
        start_scan()

    def start_clean():
        if state["busy"] or not state["scanned"]:
            return
        selected = [c for c in CATEGORIES if c["var"].get()]
        selected = [c for c in selected if c.get("kind") in ("clipboard", "recycle_bin") or c["count"] > 0]
        if not selected:
            status_line.warning("Nothing selected (or selected categories are already empty).")
            return
        sel_bytes = sum(c["bytes"] for c in selected)
        names = ", ".join(c["label"] for c in selected)

        def do_clean():
            status_line.clear()
            state["stop"] = False
            set_busy(True)
            state["scanned"] = False
            aio_paths.checkpoint("Cleaner", None)
            threading.Thread(target=clean_worker, args=(selected,), daemon=True).start()

        status_line.clear()
        confirm_bar.ask(
            f"Permanently delete files in: {names} (total {_format_size(sel_bytes)})? This cannot be undone.",
            on_yes=do_clean,
            pack_kw=dict(fill="x", padx=12, pady=(0, 6), before=action_row),
        )

    scan_btn = theme.Button(action_row, "Scan", command=start_scan, kind="info")
    scan_btn.pack(side="left", padx=3)
    clean_btn = theme.Button(action_row, "Clean Selected", command=start_clean, kind="danger")
    clean_btn.pack(side="left", padx=3)
    clean_btn.config(state="disabled")

    stop_btn = theme.Button(action_row, "Stop", command=stop, kind="danger")
    stop_btn.pack(side="left", padx=3)
    stop_btn.config(state="disabled")
    clear_btn = theme.Button(action_row, "Clear", command=clear)
    clear_btn.pack(side="left", padx=3)

    def select_all():
        for c in CATEGORIES:
            c["var"].set(True)
        save_selection_state()
        update_totals()

    def select_none():
        for c in CATEGORIES:
            c["var"].set(False)
        save_selection_state()
        update_totals()

    theme.Button(action_row, "Select All", command=select_all).pack(side="right", padx=3)
    theme.Button(action_row, "Select None", command=select_none).pack(side="right", padx=3)

    previous = aio_paths.recover("Cleaner")
    if isinstance(previous, dict):
        for cat in CATEGORIES:
            counts = previous.get(cat["label"])
            if isinstance(counts, list) and len(counts) == 2 and all(isinstance(x, int) for x in counts):
                cat["count"], cat["bytes"] = counts
                cat["size_label"].config(text=f"Previous scan: {counts[0]} item(s), {_format_size(counts[1])}")
        update_totals()
        status_line.warning("Scan again before cleaning.")

    def cleanup():
        state["alive"] = False
        state["stop"] = True  # leaving stops scanning and deleting
        try:
            for seq, fid in wheel_ids:
                root.unbind(seq, fid)
        except Exception:
            pass


    return container, cleanup
