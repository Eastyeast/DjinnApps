"""
Folder Merger: combine the contents of multiple source folders into one
destination folder.

Add any number of source folders, pick a destination, choose how to handle
recursion, name collisions, and whether to copy or move -- then merge.
Nothing touches disk until you hit "Merge" and confirm.
"""

import os
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog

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

import uuid
import aio_paths
from aio_filedialog import folder_var
import theme

history = _aio_undo.history
START = str(aio_paths.tool_dir("Folder Merger"))
DEFAULT_DEST = str(aio_paths.tool_dir("Folder Merger", "Merged"))


def _format_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def _unique_dest_path(path):
    """path doesn't exist yet -- append ' (2)', ' (3)', ... to the base
    name (before the extension) until it doesn't collide."""
    if not os.path.exists(path):
        return path
    folder, name = os.path.split(path)
    base, ext = os.path.splitext(name)
    n = 2
    while True:
        candidate = os.path.join(folder, f"{base} ({n}){ext}")
        if not os.path.exists(candidate):
            return candidate
        n += 1


class _Stopped(Exception):
    pass


def _place(src, dest, move, stopped):
    """Put src at dest without ever leaving a half-written file there.
    Big files are copied in pieces, so Stop works in the middle of one."""
    if move:
        try:
            os.replace(src, dest)  # same drive: instant
            return
        except OSError:
            pass
    temp = f"{dest}.{uuid.uuid4().hex[:8]}.part"
    try:
        with open(src, "rb") as reader, open(temp, "wb") as writer:
            while True:
                piece = reader.read(1024 * 1024)
                if not piece:
                    break
                if stopped():
                    raise _Stopped()
                writer.write(piece)
        shutil.copystat(src, temp)
        os.replace(temp, dest)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    if move:
        os.remove(src)


def _iter_source_files(src_root, recursive):
    """Yield (abs_path, rel_path) for every file under src_root. Only the
    top level when recursive is False -- subfolders are skipped entirely,
    not flattened, so nothing from inside them silently vanishes."""
    if recursive:
        for dirpath, _dirs, files in os.walk(src_root):
            for name in files:
                abs_path = os.path.join(dirpath, name)
                rel_path = os.path.relpath(abs_path, src_root)
                yield abs_path, rel_path
    else:
        try:
            for name in os.listdir(src_root):
                abs_path = os.path.join(src_root, name)
                if os.path.isfile(abs_path):
                    yield abs_path, name
        except OSError:
            return


def build(parent, root):
    container = theme.Frame(parent)
    state = {
        "alive": True,
        "busy": False,
        "cancel": False,
        "sources": [],  # list of absolute folder paths
    }

    theme.Title(container, "Folder Merger", size=13).pack(anchor="w", padx=12, pady=(10, 2))
    theme.Label(
        container,
        text="Combine the contents of multiple folders into one destination. "
             "Nothing is copied or moved until you hit Merge and confirm.",
        muted=True, wraplength=760, justify="left",
    ).pack(anchor="w", padx=12, pady=(0, 10))

    # ---- sources -------------------------------------------------------
    src_header = theme.Frame(container)
    src_header.pack(fill="x", padx=12)
    theme.Label(src_header, text="Source folders", bold=True).pack(side="left")
    theme.Button(src_header, "Clear", command=lambda: clear_sources()).pack(side="right", padx=3)
    theme.Button(src_header, "Add Folder…", command=lambda: add_source()).pack(side="right", padx=3)

    src_wrap = theme.Frame(container)
    src_wrap.pack(fill="both", expand=True, padx=12, pady=(4, 8))

    src_canvas = theme.Canvas(src_wrap, bg=theme.BG, highlightthickness=0, height=140)
    src_scroll = tk.Scrollbar(
        src_wrap, orient="vertical", command=src_canvas.yview,
        bg=theme.BG_PANEL, troughcolor=theme.BG, activebackground=theme.ACCENT,
    )
    src_list_frame = theme.Frame(src_canvas)
    src_list_frame.bind("<Configure>", lambda e: src_canvas.configure(scrollregion=src_canvas.bbox("all")))
    src_win_id = src_canvas.create_window((0, 0), window=src_list_frame, anchor="nw")
    src_canvas.configure(yscrollcommand=src_scroll.set)
    src_canvas.bind("<Configure>", lambda e: src_canvas.itemconfig(src_win_id, width=e.width))
    src_canvas.pack(side="left", fill="both", expand=True)
    src_scroll.pack(side="right", fill="y")

    def _src_wheel(event):
        # Tk sends wheel events to the root for some widgets/platforms.
        # Scroll only if the pointer is over this list or one of its children.
        try:
            widget = root.winfo_containing(event.x_root, event.y_root)
            while widget is not None:
                if widget is src_wrap:
                    delta = -1 if event.num == 5 or event.delta < 0 else 1
                    src_canvas.yview_scroll(-delta, "units")
                    return
                widget = getattr(widget, "master", None)
        except (tk.TclError, AttributeError):
            pass

    wheel_ids = []

    def wheel_off(_event=None):
        if _event is not None and _event.widget is not container:
            return
        for seq, fid in wheel_ids:
            try:
                root.unbind(seq, fid)
            except tk.TclError:
                pass
        wheel_ids.clear()

    empty_label = theme.Label(
        src_list_frame, text="No folders added yet.", muted=True, size=9
    )
    empty_label.pack(anchor="w", pady=6)

    def refresh_sources():
        for w in src_list_frame.winfo_children():
            w.destroy()
        if not state["sources"]:
            theme.Label(
                src_list_frame, text="No folders added yet.", muted=True, size=9
            ).pack(anchor="w", pady=6)
            return
        for path in state["sources"]:
            row = theme.Frame(src_list_frame)
            row.pack(fill="x", pady=2)
            theme.Label(row, text=path, size=9).pack(side="left", anchor="w", padx=(0, 8))
            theme.Button(
                row, "Remove", size=8, command=lambda p=path: remove_source(p)
            ).pack(side="right")

    def add_source():
        d = filedialog.askdirectory(title="Select a source folder", initialdir=START)
        if not d:
            return
        d = os.path.normpath(d)
        if d in state["sources"]:
            return
        state["sources"].append(d)
        refresh_sources()

    def remove_source(path):
        state["sources"] = [p for p in state["sources"] if p != path]
        refresh_sources()

    def clear_sources():
        if state["busy"]:
            return
        state["sources"] = []
        refresh_sources()
        log_text.config(state="normal")
        log_text.delete("1.0", tk.END)
        log_text.config(state="disabled")
        progress_bar.config(value=0)
        progress_label.config(text="")

    # ---- destination -----------------------------------------------------
    dest_row = theme.Frame(container)
    dest_row.pack(fill="x", padx=12, pady=(0, 8))
    theme.Label(dest_row, text="Save to:").pack(side="left")
    dest_var = folder_var(DEFAULT_DEST)
    dest_entry = theme.Entry(dest_row, textvariable=dest_var)
    dest_entry.pack(side="left", fill="x", expand=True, padx=(8, 8))

    def browse_dest():
        d = filedialog.askdirectory(title="Select destination folder", initialdir=dest_var.get() or START)
        if d:
            dest_var.set(os.path.normpath(d))

    def open_dest():
        d = dest_var.get().strip() or DEFAULT_DEST
        try:
            os.makedirs(d, exist_ok=True)
            if sys.platform.startswith("win"):
                os.startfile(d)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as exc:  # noqa: BLE001
            status_line.error(f"Couldn't open the folder: {exc}")

    theme.Button(dest_row, "Browse…", command=browse_dest).pack(side="left", padx=2)
    theme.Button(dest_row, "Open Folder", command=open_dest).pack(side="left", padx=2)

    # ---- options -----------------------------------------------------
    opts_row = theme.Frame(container)
    opts_row.pack(fill="x", padx=12, pady=(0, 4))

    recursive_var = tk.BooleanVar(value=True)
    theme.Checkbutton(
        opts_row, text="Include subfolders", variable=recursive_var
    ).pack(side="left", padx=(0, 16))

    move_var = tk.BooleanVar(value=True)
    theme.Checkbutton(
        opts_row, text="Move instead of copy (removes from source)", variable=move_var
    ).pack(side="left")

    conflict_row = theme.Frame(container)
    conflict_row.pack(fill="x", padx=12, pady=(2, 8))
    theme.Label(conflict_row, text="If a file already exists at the destination:", bold=True).pack(
        anchor="w"
    )
    conflict_var = tk.StringVar(value="skip")
    for val, label in (
        ("skip", "Skip it (keep what's already there)"),
        ("overwrite", "Overwrite it"),
        ("rename", "Keep both (rename the incoming file)"),
    ):
        theme.Radiobutton(
            conflict_row, text=label, variable=conflict_var, value=val
        ).pack(anchor="w", padx=(12, 0))

    # ---- actions pinned to bottom so they never get cut off --------------
    action_row = theme.Frame(container)
    action_row.pack(side="bottom", fill="x", padx=12, pady=(2, 10))

    status_line = theme.StatusLine(container)
    status_line.pack(side="bottom", anchor="w", padx=12, pady=(0, 2))

    confirm_bar = theme.ConfirmBar(container)

    # ---- progress + log (fills remaining space above the buttons) --------
    progress_row = theme.Frame(container)
    progress_row.pack(fill="x", padx=12, pady=(4, 2))
    progress_bar = theme.Progressbar(progress_row, mode="determinate", maximum=100, value=0)
    progress_bar.pack(fill="x", side="left", expand=True)
    progress_label = theme.Label(progress_row, text="", size=9, muted=True)
    progress_label.pack(side="left", padx=(8, 0))

    log_frame = theme.Frame(container)
    log_frame.pack(fill="both", expand=True, padx=12, pady=(4, 4))
    log_text = theme.Text(log_frame, height=6, wrap="word", state="disabled")
    log_scroll = tk.Scrollbar(log_frame, orient="vertical", command=log_text.yview)
    log_text.config(yscrollcommand=log_scroll.set)
    log_text.pack(side="left", fill="both", expand=True)
    log_scroll.pack(side="right", fill="y")

    def ui(fn, *args):  # a background job may only touch the screen while the app is open
        if state["alive"]:
            try:
                ui(fn, *args)
            except Exception:
                pass

    def log(msg):
        log_text.config(state="normal")
        log_text.insert(tk.END, msg + "\n")
        log_text.see(tk.END)
        log_text.config(state="disabled")

    def set_busy(busy):
        state["busy"] = busy
        merge_btn.config(state="disabled" if busy else "normal")
        cancel_btn.config(state="normal" if busy else "disabled")

    def merge_worker(sources, dest, recursive, move, conflict_mode):
        # Phase 1: gather everything up front so the progress bar is
        # meaningful and conflicts can be reported without guessing at a
        # total mid-run.
        jobs = []  # (abs_src_path, dest_path)
        for src in sources:
            if not state["alive"] or state["cancel"]:
                break
            for abs_path, rel_path in _iter_source_files(src, recursive):
                dest_path = os.path.join(dest, rel_path)
                jobs.append((abs_path, dest_path))

        total = len(jobs)
        ui(log, f"Found {total} file(s) to process.")
        if total == 0:
            ui(merge_done, 0, 0, 0)
            return

        copied = skipped = errors = 0
        for i, (src_path, dest_path) in enumerate(jobs, start=1):
            if state["cancel"] or not state["alive"]:
                ui(log, "Cancelled.")
                break
            try:
                out_path = dest_path
                if os.path.exists(dest_path):
                    if conflict_mode == "skip":
                        skipped += 1
                        ui(log, f"  Skipped (exists): {dest_path}")
                        ui(_update_progress, i, total)
                        continue
                    elif conflict_mode == "rename":
                        out_path = _unique_dest_path(dest_path)
                    # "overwrite" falls through and just writes over it
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                _place(src_path, out_path, move, lambda: state["cancel"] or not state["alive"])
                copied += 1
            except _Stopped:
                ui(log, "Cancelled.")
                break
            except Exception as e:
                errors += 1
                ui(log, f"  Error on {src_path}: {e}")
            ui(_update_progress, i, total)

        ui(merge_done, copied, skipped, errors)

    def _update_progress(i, total):
        pct = (i / total) * 100 if total else 100
        progress_bar.config(value=pct)
        progress_label.config(text=f"{i}/{total}")

    def merge_done(copied, skipped, errors):
        set_busy(False)
        state["cancel"] = False
        log(f"Done. {copied} file(s) merged, {skipped} skipped, {errors} error(s).")
        status_line.success(
            f"Merge complete: {copied} file(s) merged, {skipped} skipped, {errors} error(s)."
        )

    def start_merge():
        if state["busy"]:
            return
        status_line.clear()
        if not state["sources"]:
            status_line.warning("Add at least one source folder first.")
            return
        dest = dest_var.get().strip()
        if not dest:
            status_line.warning("Choose a destination folder first.")
            return
        dest = os.path.normpath(dest)

        for src in state["sources"]:
            src_norm = os.path.normpath(src)
            if os.path.normcase(dest) == os.path.normcase(src_norm) or os.path.normcase(
                dest
            ).startswith(os.path.normcase(src_norm) + os.sep):
                status_line.warning(
                    f"The destination can't be inside (or the same as) a source folder: {src_norm}"
                )
                return

        move = move_var.get()
        conflict_mode = conflict_var.get()
        verb = "move" if move else "copy"
        overwrite_note = " Existing files with the same name WILL BE OVERWRITTEN." if conflict_mode == "overwrite" else ""

        def do_merge():
            try:
                os.makedirs(dest, exist_ok=True)
            except Exception as e:
                status_line.error(f"Couldn't create destination folder: {e}")
                return

            status_line.clear()
            log_text.config(state="normal")
            log_text.delete("1.0", tk.END)
            log_text.config(state="disabled")
            progress_bar.config(value=0)
            progress_label.config(text="")
            set_busy(True)
            state["cancel"] = False
            threading.Thread(
                target=merge_worker,
                args=(list(state["sources"]), dest, recursive_var.get(), move, conflict_mode),
                daemon=True,
            ).start()

        if not move and conflict_mode != "overwrite":
            confirm_bar.hide()
            do_merge()
            return
        confirm_bar.ask(
            f"{verb.capitalize()} the contents of {len(state['sources'])} folder(s) into "
            f"{dest}?{overwrite_note}",
            on_yes=do_merge,
            pack_kw=dict(fill="x", padx=12, pady=(0, 6), before=action_row),
        )

    def cancel_merge():
        state["cancel"] = True

    merge_btn = theme.Button(action_row, "Merge", kind="primary", command=start_merge)
    merge_btn.pack(side="left", padx=3)
    cancel_btn = theme.Button(action_row, "Stop", kind="danger", command=cancel_merge)
    cancel_btn.pack(side="left", padx=3)
    cancel_btn.config(state="disabled")

    refresh_sources()

    def _dropped_dirs(paths):
        _, dirs = theme.expand_drop(paths, folders="keep")
        if not dirs:
            dirs = sorted({os.path.dirname(os.path.normpath(p)) for p in paths if os.path.isfile(p)})
        return dirs

    def on_drop_sources(paths):
        dirs = _dropped_dirs(paths)
        added = 0
        for d in dirs:
            if d and d not in state["sources"]:
                state["sources"].append(d)
                added += 1
        refresh_sources()
        if added:
            status_line.info(f"Added {added} source folder{'s' if added != 1 else ''} from drop.")
        else:
            status_line.warning("Drop a folder to add it as a source.")

    def on_drop_dest(paths):
        dirs = _dropped_dirs(paths)
        if dirs:
            dest_var.set(dirs[0])
            status_line.info("Destination set from drop.")
        else:
            status_line.warning("Drop a folder to use it as the destination.")

    # Whole window adds sources; registering the destination row afterwards
    # overrides it there so a drop on that row sets the destination instead.
    _rescan_sources = theme.enable_drop(root, [container], on_drop_sources, highlight=container)
    theme.enable_drop(root, [dest_row], on_drop_dest, highlight=dest_row)
    _orig_refresh_sources = refresh_sources

    def refresh_sources():  # keep new source rows drop-enabled
        _orig_refresh_sources()
        if _rescan_sources:
            _rescan_sources()
            theme.enable_drop(root, [dest_row], on_drop_dest, highlight=dest_row)

    def cleanup():
        wheel_off()
        state["cancel"] = True
        state["alive"] = False

    def put_list(items):
        state["sources"][:] = items
        refresh_sources()

    history(src_header, lambda: list(state["sources"]), put_list, side="right", padx=3)

    # The root binding is additive and removed on leave (or widget destruction).
    container.bind("<Destroy>", wheel_off, add="+")
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        wheel_ids.append((seq, root.bind(seq, _src_wheel, add="+")))
    stop_page = aio_paths.watch_inputs("Folder Merger", container,
                                       lambda: state["sources"],
                                       put_list, cleanup, folders=True)
    return container, stop_page
