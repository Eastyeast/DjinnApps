"""Batch Renamer: rename a bunch of files the easy way.

Add your files (or drop them in), then do any of these:
  * type a word to put at the FRONT of every name
  * type a word to put at the BACK of every name (before the .jpg / .mp4 / etc.)
  * tick "Add numbers" to count 1, 2, 3... at the end of the names

The table shows the old and new name side by side before anything changes.
If two files would end up with the same name it tells you and won't rename.
Made a mistake? "Undo Last Batch" puts the names back.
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

import json
import os
import re
import time
import tkinter as tk
from tkinter import filedialog, ttk

history = _aio_undo.history
import aio_paths
import theme
from aio_paths import tool_dir
import aio_djinn

TOOL = "Batch Renamer"
LOG_DIR = str(tool_dir(TOOL, "Logs"))
UNDO_FILE = os.path.join(LOG_DIR, "last_batch.json")
HISTORY_LOG = os.path.join(LOG_DIR, "rename_history.log")
tool_dir(TOOL, "Presets")

_BAD_CHARS = set('<>:"/\\|?*')


# ----------------------------------------------------------------------------
# Pure logic (kept free of Tk so it is easy to test)
# ----------------------------------------------------------------------------
def apply_rules(paths, opts):
    """Return a list of (old_path, new_name, error_or_None) for each path."""
    out = []
    n = opts.get("start", 1)
    for p in paths:
        folder, fname = os.path.split(p)
        stem, ext = os.path.splitext(fname)
        err = None
        new = stem

        # 1. Find & replace
        find = opts.get("find", "")
        if find:
            repl = opts.get("replace", "")
            try:
                if opts.get("regex"):
                    flags = 0 if opts.get("case_sensitive") else re.IGNORECASE
                    new = re.sub(find, repl, new, flags=flags)
                elif opts.get("case_sensitive"):
                    new = new.replace(find, repl)
                else:
                    new = re.sub(re.escape(find), repl.replace("\\", "\\\\"), new, flags=re.IGNORECASE)
            except re.error as exc:
                err = f"Bad pattern: {exc}"

        # 2. Case
        case = opts.get("case", "keep")
        if case == "lower":
            new = new.lower()
        elif case == "upper":
            new = new.upper()
        elif case == "title":
            new = new.title()
        elif case == "sentence":
            new = new[:1].upper() + new[1:].lower()

        # 3. Prefix / suffix
        new = opts.get("prefix", "") + new + opts.get("suffix", "")

        # 4. Numbering
        if opts.get("number"):
            num = str(n).zfill(opts.get("pad", 3))
            sep = opts.get("sep", "_")
            where = opts.get("number_pos", "end")
            if where == "start":
                new = f"{num}{sep}{new}"
            elif where == "replace":
                new = num
            else:
                new = f"{new}{sep}{num}"
            n += opts.get("step", 1)

        # 5. Date stamp
        if opts.get("date"):
            try:
                stamp = time.strftime(opts.get("date_fmt", "%Y-%m-%d"), time.localtime(os.path.getmtime(p)))
            except (OSError, ValueError):
                stamp = ""
            if stamp:
                new = f"{stamp}_{new}" if opts.get("date_pos", "start") == "start" else f"{new}_{stamp}"

        # Extension
        ext_mode = opts.get("ext_case", "keep")
        if ext_mode == "lower":
            ext = ext.lower()
        elif ext_mode == "upper":
            ext = ext.upper()

        new_name = (new + ext).strip()
        if not err:
            if not new:
                err = "Name would be empty"
            elif any(c in _BAD_CHARS for c in new_name):
                err = "Name has characters Windows doesn't allow"
            elif new_name.endswith(".") or new_name != new_name.rstrip():
                err = "Name can't end with a dot or space"
        out.append((p, new_name, err))
    return out


def find_conflicts(plan):
    """Return {index: message} for rows that can't be renamed safely."""
    problems = {}
    targets = {}
    for i, (old, new, err) in enumerate(plan):
        if err:
            problems[i] = err
            continue
        key = os.path.normcase(os.path.join(os.path.dirname(old), new))
        targets.setdefault(key, []).append(i)
    old_keys = {os.path.normcase(old) for old, _n, _e in plan}
    for key, idxs in targets.items():
        if len(idxs) > 1:
            for i in idxs:
                problems[i] = "Same new name as another file"
        else:
            i = idxs[0]
            old = plan[i][0]
            if os.path.normcase(old) != key and os.path.exists(key) and key not in old_keys:
                problems[i] = "A file with that name already exists"
    return problems


def run_rename(plan, problems):
    """Rename safely through temporary names so swaps and chains work.

    Returns (done_pairs, failures) where done_pairs is [(old, new)].
    """
    moves = []
    for i, (old, new, err) in enumerate(plan):
        if i in problems or err:
            continue
        dest = os.path.join(os.path.dirname(old), new)
        if os.path.normcase(old) == os.path.normcase(dest) and old == dest:
            continue
        moves.append((old, dest))

    stamp = f"__aio_tmp_{int(time.time() * 1000)}_"
    staged = []
    failures = []
    for k, (old, dest) in enumerate(moves):
        tmp = os.path.join(os.path.dirname(old), f"{stamp}{k}")
        try:
            os.rename(old, tmp)
            staged.append((tmp, old, dest))
        except OSError as exc:
            failures.append((old, str(exc)))
    done = []
    for tmp, old, dest in staged:
        try:
            os.rename(tmp, dest)
            done.append((old, dest))
        except OSError as exc:
            failures.append((old, str(exc)))
            try:
                os.rename(tmp, old)  # put it back
            except OSError:
                pass
    return done, failures


def undo_rename(pairs):
    """Reverse a list of (old, new) renames. Returns (restored, failures)."""
    stamp = f"__aio_undo_{int(time.time() * 1000)}_"
    staged, failures = [], []
    for k, (old, new) in enumerate(pairs):
        tmp = os.path.join(os.path.dirname(new), f"{stamp}{k}")
        try:
            os.rename(new, tmp)
            staged.append((tmp, old))
        except OSError as exc:
            failures.append((new, str(exc)))
    restored = 0
    for tmp, old in staged:
        try:
            os.rename(tmp, old)
            restored += 1
        except OSError as exc:
            failures.append((old, str(exc)))
    return restored, failures


# ----------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------
def _send_list(value):
    if not value:
        return []
    if isinstance(value, str):
        value = [value]
    return [p for p in value if os.path.isfile(p)]


def _send_button(parent, get_paths, text="Send to…"):
    button = aio_djinn.send_button(parent, lambda: _send_list(get_paths()))
    button.config(text=text)
    return button


def build(parent, root):
    container = theme.Frame(parent)
    state = {"files": [], "plan": [], "problems": {}}

    theme.Label(
        container,
        text="1) Add your files (or drop them here).  2) Fill in what you want.  3) Check the new names, then press Rename.",
        muted=True, wraplength=900, justify="left",
    ).pack(anchor="w", padx=12, pady=(10, 4))

    status = theme.StatusLine(container)
    status.pack(side="bottom", anchor="w", padx=12, pady=(0, 6))

    # ---- bottom action bar ---------------------------------------------------
    actions = theme.Frame(container)
    actions.pack(side="bottom", fill="x", padx=12, pady=(4, 4))

    # ---- the three simple options ------------------------------------------
    rules = theme.Frame(container)
    rules.pack(fill="x", padx=12, pady=(2, 6))

    v_front = tk.StringVar()
    aio_paths.remember_text("Batch Renamer", "v_front", v_front)
    v_back = tk.StringVar()
    aio_paths.remember_text("Batch Renamer", "v_back", v_back)
    v_num = tk.BooleanVar(value=False)
    v_start = tk.StringVar(value="1")
    aio_paths.remember_text("Batch Renamer", "v_start", v_start)

    def line(label_text, hint):
        f = theme.Frame(rules)
        f.pack(fill="x", pady=3)
        theme.Label(f, text=label_text, bold=True, width=18, anchor="w").pack(side="left")
        return f

    f1 = line("Word at the front:", "")
    theme.Entry(f1, textvariable=v_front, width=28).pack(side="left", padx=(0, 10))
    theme.Label(f1, text="Trip_  →  Trip_photo.jpg", muted=True, size=9).pack(side="left")

    f2 = line("Word at the back:", "")
    theme.Entry(f2, textvariable=v_back, width=28).pack(side="left", padx=(0, 10))
    theme.Label(f2, text="_final  →  photo_final.jpg", muted=True, size=9).pack(side="left")

    f3 = line("Numbers:", "")
    theme.Checkbutton(f3, text="Add numbers at the end, starting at", variable=v_num).pack(side="left")
    theme.Entry(f3, textvariable=v_start, width=5).pack(side="left", padx=(6, 10))
    theme.Label(f3, text="photo 1.jpg, photo 2.jpg, photo 3.jpg …", muted=True, size=9).pack(side="left")

    # ---- preview table -------------------------------------------------------
    wrap = theme.Frame(container)
    wrap.pack(fill="both", expand=True, padx=12, pady=(4, 2))
    tv = ttk.Treeview(wrap, columns=("old", "new", "note"), show="headings", selectmode="extended")
    for col, text, w in (("old", "Current name", 330), ("new", "New name", 330), ("note", "Note", 230)):
        tv.heading(col, text=text)
        tv.column(col, width=w, anchor="w")
    sb = ttk.Scrollbar(wrap, orient="vertical", command=tv.yview)
    tv.configure(yscrollcommand=sb.set)
    tv.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")
    tv.tag_configure("bad", foreground=theme.DANGER)
    tv.tag_configure("same", foreground=theme.FG_MUTED)

    def to_int(var, default):
        try:
            return int(var.get().strip())
        except ValueError:
            return default

    def options():
        return {
            "prefix": v_front.get(), "suffix": v_back.get(),
            "number": v_num.get(), "start": to_int(v_start, 1), "step": 1,
            "pad": 0, "number_pos": "end", "sep": " ",
        }

    def refresh(*_):
        files = state["files"]
        plan = apply_rules(files, options())
        problems = find_conflicts(plan)
        state["plan"], state["problems"] = plan, problems
        tv.delete(*tv.get_children())
        changed = 0
        for i, (old, new, err) in enumerate(plan):
            oldname = os.path.basename(old)
            note, tag = "", ()
            if i in problems:
                note, tag = problems[i], ("bad",)
            elif new == oldname:
                note, tag = "unchanged", ("same",)
            else:
                changed += 1
            tv.insert("", "end", iid=str(i), values=(oldname, new, note), tags=tag)
        if not files:
            status.set("No files yet.", "muted")
        elif problems:
            status.warning(f"{len(problems)} problem(s) — fix them (shown in red) before renaming.")
        elif not (v_front.get() or v_back.get() or v_num.get()):
            status.set("Type a word for the front or back, or tick “Add numbers”, to see the new names.", "muted")
        else:
            status.set(f"{len(files)} file(s), {changed} will be renamed.", "muted")
        rename_btn.config(state="normal" if (changed and not problems) else "disabled")

    for var in (v_front, v_back, v_num, v_start):
        var.trace_add("write", refresh)

    def add_paths(paths, folders_too=True):
        have = {os.path.normcase(p) for p in state["files"]}
        added = 0
        for p in paths:
            p = os.path.normpath(p)
            if os.path.isdir(p) and folders_too:
                found, _ = theme.expand_drop([p], recursive=False)
                for f in found:
                    if os.path.normcase(f) not in have:
                        state["files"].append(f)
                        have.add(os.path.normcase(f))
                        added += 1
            elif os.path.isfile(p) and os.path.normcase(p) not in have:
                state["files"].append(p)
                have.add(os.path.normcase(p))
                added += 1
        state["files"].sort(key=lambda s: (os.path.dirname(s).lower(), _natural(os.path.basename(s))))
        refresh()
        return added

    def _natural(s):
        return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]

    def add_files():
        paths = filedialog.askopenfilenames(title="Choose files to rename")
        if paths:
            add_paths(paths)

    def add_folder():
        d = filedialog.askdirectory(title="Choose a folder — its files will be added")
        if d:
            add_paths([d])

    def remove_selected():
        sel = sorted((int(i) for i in tv.selection()), reverse=True)
        for i in sel:
            del state["files"][i]
        refresh()

    def clear():
        state["files"].clear()
        refresh()

    def rename():
        plan, problems = state["plan"], state["problems"]
        if problems:
            status.warning("Fix the problems first.")
            return
        done, failures = run_rename(plan, problems)
        if done:
            try:
                with open(UNDO_FILE, "w", encoding="utf-8") as fh:
                    json.dump({"time": time.time(), "pairs": done}, fh)
                with open(HISTORY_LOG, "a", encoding="utf-8") as fh:
                    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                    for old, new in done:
                        fh.write(f"{stamp}\t{old}\t->\t{new}\n")
            except OSError:
                pass
            state.pop("redo", None)
            renamed = {os.path.normcase(o): n for o, n in done}
            state["files"] = [renamed.get(os.path.normcase(p), p) for p in state["files"]]
        refresh()
        undo_btn.config(state="normal" if done else undo_btn.cget("state"))
        if failures:
            status.error(f"Renamed {len(done)}; {len(failures)} failed (first: {failures[0][1]}).")
        else:
            status.success(f"Renamed {len(done)} file(s). Use Undo if that wasn't right.")

    def redo():
        pairs, done = state.pop("redo", []), []
        for old, new in pairs:
            try:
                if os.path.exists(old) and not os.path.exists(new):
                    os.rename(old, new)
                    done.append((old, new))
            except OSError:
                pass
        if not done:
            status.warning("Nothing to redo.")
            return
        with open(UNDO_FILE, "w", encoding="utf-8") as fh:
            json.dump({"time": time.time(), "pairs": done}, fh)
        mapping = {os.path.normcase(o): n for o, n in done}
        state["files"] = [mapping.get(os.path.normcase(p), p) for p in state["files"]]
        undo_btn.config(state="normal")
        refresh()
        status.success(f"Renamed {len(done)} file(s) again.")

    def undo():
        try:
            with open(UNDO_FILE, "r", encoding="utf-8") as fh:
                pairs = [tuple(p) for p in json.load(fh)["pairs"]]
        except (OSError, ValueError, KeyError):
            status.warning("Nothing to undo.")
            undo_btn.config(state="disabled")
            return
        restored, failures = undo_rename(pairs)
        mapping = {os.path.normcase(n): o for o, n in pairs}
        state["files"] = [mapping.get(os.path.normcase(p), p) for p in state["files"]]
        try:
            os.remove(UNDO_FILE)
        except OSError:
            pass
        undo_btn.config(state="disabled")
        state["redo"] = [(o, n) for o, n in pairs if os.path.exists(o)]
        refresh()
        if failures:
            status.error(f"Restored {restored}; {len(failures)} couldn't be restored.")
        else:
            status.success(f"Restored {restored} file(s) to their old names.")

    theme.Button(actions, "Add Files…", command=add_files).pack(side="left", padx=3)
    theme.Button(actions, "Add Folder…", command=add_folder).pack(side="left", padx=3)
    theme.Button(actions, "Remove Selected", command=remove_selected).pack(side="left", padx=3)
    theme.Button(actions, "Clear", command=clear).pack(side="left", padx=3)
    rename_btn = theme.Button(actions, "Rename", kind="primary", command=rename)
    rename_btn.pack(side="right", padx=3)
    rename_btn.config(state="disabled")
    undo_btn = theme.Button(actions, "Undo Last Batch", command=undo)
    undo_btn.pack(side="right", padx=3)
    theme.Button(actions, "Redo Batch", command=redo).pack(side="left", padx=3)
    undo_btn.config(state="normal" if os.path.isfile(UNDO_FILE) else "disabled")

    def on_drop(paths):
        n = add_paths(paths)
        status.info(f"Added {n} file(s) from drop.") if n else status.warning("Nothing new to add.")

    theme.enable_drop(root, [container], on_drop, highlight=container)
    refresh()

    def put_list(items):
        state["files"][:] = items
        refresh()

    history(actions, lambda: list(state["files"]), put_list)

    stop_page = aio_paths.watch_inputs("Batch Renamer", container,
                                       lambda: state["files"],
                                       add_paths, None)
    return container, stop_page
