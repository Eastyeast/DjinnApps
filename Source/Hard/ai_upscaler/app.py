"""
AI Upscaler: Gigapixel-AI-style batch image upscaler/enhancer.

Drag & drop one or many images onto the window (or use Add Files…), pick
a scale factor (2x/3x/4x, or "Keep Original Size" to just AI-enhance
without resizing), tweak sharpen/denoise, and run the whole batch. Uses
OpenCV's dnn_superres module with small bundled FSRCNN/ESPCN models, so
there's nothing to download -- it works offline out of the box.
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
_aio_pick = _bundled('aio_pick', '"""Shared "pick a folder" helper for tools that take input files.\n\nEvery tool that already had an "Add Files…" button (one or many files) now also\ngets an "Add Folder…" button built on this module, so the user can give a tool\none file, several files, or a whole folder.\n\n    paths = aio_pick.pick_folder(root, exts=IMAGE_EXTS, what="images")\n    aio_pick.folder_button(parent, root, exts, on_paths, what="images")\n\nFolder rules:\n  * the files directly inside the folder are always taken;\n  * if the folder also has sub-folders holding matching files, the user is asked\n    once whether to include those too (no question when it makes no difference).\n"""\n\nimport os\nimport re\nimport tkinter as tk\nfrom tkinter import filedialog, messagebox\n\nimport theme\n\n\ndef _natural(name):\n    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\\d+)", name)]\n\n\ndef _count(folder, exts, skip_dirs):\n    top, deep = [], []\n    skip = {s.lower() for s in skip_dirs}\n    for r, dirs, names in os.walk(folder):\n        dirs[:] = sorted(d for d in dirs if d.lower() not in skip)\n        for n in sorted(names, key=_natural):\n            if n.lower().endswith(exts):\n                (top if r == folder else deep).append(os.path.join(r, n))\n    return top, deep\n\n\ndef pick_folder(root, exts, what="files", title=None, skip_dirs=(), initialdir=None):\n    """Ask for a folder and return the matching files in it ([] when cancelled/none)."""\n    exts = tuple(e.lower() for e in exts)\n    folder = filedialog.askdirectory(\n        parent=root, title=title or f"Choose a folder of {what}", initialdir=initialdir)\n    if not folder:\n        return []\n    folder = os.path.normpath(folder)\n    top, deep = _count(folder, exts, skip_dirs)\n    if not top and not deep:\n        messagebox.showinfo("Nothing to add", f"No {what} found in that folder.", parent=root)\n        return []\n    if top and deep:\n        n = len(deep)\n        if messagebox.askyesno(\n                "Include sub-folders?",\n                f"Found {len(top)} {what} in this folder and {n} more in its sub-folders.\\n\\n"\n                "Include the ones in the sub-folders too?", parent=root):\n            return top + deep\n        return top\n    return top or deep\n\n\ndef folder_button(parent, root, exts, on_paths, what="files", text="Add Folder…",\n                  skip_dirs=(), **pack):\n    """A button that picks a folder and hands the files in it to on_paths(list)."""\n\n    def go():\n        paths = pick_folder(root, exts, what=what, skip_dirs=skip_dirs)\n        if paths:\n            on_paths(paths)\n\n    btn = theme.Button(parent, text, command=go)\n    btn.pack(**(pack or {"side": "left", "padx": 3}))\n    return btn\n\n\ndef popup(root, entries):\n    """Pop a small menu at the mouse pointer. entries = [(label, command), ...]"""\n    menu = tk.Menu(root, tearoff=0, bg=theme.BG_RAISED, fg=theme.FG,\n                   activebackground=theme.SELECT_BG, activeforeground=theme.SELECT_FG,\n                   bd=0, relief="flat")\n    for label, command in entries:\n        menu.add_command(label=label, command=command)\n    x, y = root.winfo_pointerxy()\n    try:\n        menu.tk_popup(x, y)\n    finally:\n        menu.grab_release()\n\n\ndef confirm_many(root, n, what="files"):\n    """Ask before importing a very large number of files at once."""\n    if n <= 20:\n        return True\n    return messagebox.askyesno("Add many files?", f"This will add {n} {what}. Continue?", parent=root)\n')
_job_queue = _bundled('job_queue', '"""Shared download queue for the link tools.\n\nEvery job runs as its own process and writes into its own hidden ".partial-" folder.\nFinished files are moved out; Stop kills the process tree and deletes the folder.\n"""\nimport glob, importlib, json, os, shutil, signal, subprocess, sys, tempfile, threading, time\nimport theme\n\nfrom aio_paths import AIO_ROOT as _HUB\nAIO_ROOT = str(_HUB)\n\n\ndef kill_tree(proc):\n    """Kill a process and everything it started (FFmpeg, Chromium...), right now."""\n    if os.name == "nt":\n        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)\n        return\n    children = {}\n    for stat in glob.glob("/proc/[0-9]*/stat"):\n        try:\n            with open(stat) as f:\n                ppid = int(f.read().rsplit(")", 1)[1].split()[1])\n            children.setdefault(ppid, []).append(int(stat.split("/")[2]))\n        except (OSError, ValueError, IndexError):\n            pass\n    pids = [proc.pid]\n    for pid in pids:  # grows as descendants are found\n        pids += children.get(pid, [])\n    for pid in pids:\n        try:\n            os.kill(pid, signal.SIGKILL)\n        except OSError:\n            pass\n\n\ndef child_command(tool, **params):\n    """Command that runs Tools/<tool>.py\'s run_job(**params) in a separate process."""\n    return [sys.executable, "-u", "-m", "job_queue", tool, json.dumps(params)]\n\n\ndef _unique(path):\n    base, ext = os.path.splitext(path)\n    n = 2\n    while os.path.exists(path):\n        path, n = f"{base} ({n}){ext}", n + 1\n    return path\n\n\ndef move_file(path, root, out_dir):\n    dest = _unique(os.path.join(out_dir, os.path.relpath(path, root)))\n    os.makedirs(os.path.dirname(dest), exist_ok=True)\n    shutil.move(path, dest)\n    return dest\n\n\ndef _remux(path):\n    """Tidy up a recording that was cut off, if FFmpeg can. Otherwise leave it as is."""\n    try:\n        ffmpeg = ffmpeg_locate.get_ffmpeg()\n    except Exception:\n        ffmpeg = shutil.which("ffmpeg")\n    if not ffmpeg or not path.lower().endswith(".mp4"):\n        return\n    fixed = path[:-4] + ".fixing.mp4"\n    run = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", path, "-c", "copy", fixed],\n                         capture_output=True)\n    if run.returncode == 0:\n        os.replace(fixed, path)\n    elif os.path.exists(fixed):\n        os.remove(fixed)\n\n\ndef collect(staging, out_dir, salvage=False):\n    saved = []\n    for folder, _dirs, names in os.walk(staging):\n        for name in names:\n            path = os.path.join(folder, name)\n            if name.endswith(".ytdl") or "-Frag" in name or not os.path.getsize(path):\n                continue\n            if name.endswith(".part"):\n                if not salvage:\n                    continue\n                os.replace(path, path[:-5])\n                path = path[:-5]\n            if salvage:\n                _remux(path)\n            saved.append(move_file(path, staging, out_dir))\n    return saved\n\n\nclass Job:\n    def __init__(self, label, out_dir, prepare, direct=False):\n        self.label, self.out_dir, self.prepare, self.direct = label, out_dir, prepare, direct\n        self.state, self.info, self.pct = "waiting", "", None\n        self.stop, self.proc, self.live, self.staging = None, None, False, None\n        self.saved, self.note = [], ""\n\n    def popen(self, cmd, **kw):\n        if os.name == "nt":\n            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW\n        kw.setdefault("env", dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p)))\n        self.proc = subprocess.Popen(cmd, cwd=AIO_ROOT, stdout=subprocess.PIPE, text=True,\n                                     errors="replace", start_new_session=os.name != "nt", **kw)\n        if self.stop:\n            kill_tree(self.proc)\n        return self.proc\n\n    def run(self, cmd, timeout=90):\n        """A quick lookup that Stop can still interrupt. Returns (code, out, err)."""\n        proc = self.popen(cmd, stderr=subprocess.PIPE)\n        try:\n            out, err = proc.communicate(timeout=timeout)\n        except subprocess.TimeoutExpired:\n            kill_tree(proc)\n            raise RuntimeError("the site took too long to answer")\n        return proc.returncode, out, err\n\n    def work(self, explain):\n        tail = []\n        try:\n            os.makedirs(self.out_dir, exist_ok=True)\n            self.staging = tempfile.mkdtemp(prefix=".partial-", dir=None if self.direct else self.out_dir)\n            cmd, self.note, self.live = self.prepare(self)\n            if self.stop:\n                return\n            proc = self.popen(cmd, stderr=subprocess.STDOUT)\n            for line in proc.stdout:\n                line = line.strip()\n                if line.startswith("PCT "):\n                    try:\n                        self.pct = float(line[4:].strip().rstrip("%"))\n                    except ValueError:\n                        pass\n                elif line.startswith("STATUS "):\n                    self.info = line[7:]\n                elif line.startswith("NOTE "):\n                    self.note = line[5:]\n                elif line.startswith("SAVED "):\n                    if not line[6:].startswith(self.staging):\n                        self.saved.append(line[6:])\n                elif line:\n                    tail = (tail + [line])[-30:]\n            proc.wait()\n            keep = self.stop == "keep"\n            if keep or (not self.stop and proc.returncode == 0):\n                self.saved += collect(self.staging, self.out_dir, salvage=keep)\n            if not self.stop and (proc.returncode or not self.saved):\n                raise RuntimeError("\\n".join(tail) or "nothing was saved")\n            self.state = "done" if self.saved else "stopped"\n        except Exception as exc:\n            if not self.stop:\n                self.state, self.info = "failed", explain(str(exc))\n        finally:\n            if self.staging:\n                shutil.rmtree(self.staging, ignore_errors=True)\n            if self.stop:\n                self.state = "done" if self.saved else "stopped"\n\n    def line(self):\n        if self.state == "done":\n            if len(self.saved) > 6:\n                return f"✓ {len(self.saved)} files: {self.label[:60]}{self.note}"\n            names = ", ".join(os.path.basename(p) for p in self.saved)\n            return f"✓ {names}{self.note}"\n        if self.state == "failed":\n            return f"✗ {self.label[:50]} — {self.info}"\n        if self.state == "running":\n            pct = f"  {self.pct:.0f}%" if self.pct is not None and not self.live else ""\n            return f"▶ {self.label}{pct}"\n        return ("■ stopped: " if self.state == "stopped" else "⏳ waiting: ") + self.label\n\n\nclass JobQueue:\n    def __init__(self, root, frame, listbox, status, progress, actions, add_text, on_add,\n                 explain=lambda text: (text.splitlines() or ["failed"])[-1][:200], keep=False,\n                 send_skip=None):\n        self.root, self.frame, self.list = root, frame, listbox\n        self.status, self.progress, self.explain = status, progress, explain\n        self.jobs, self.current, self.thread, self.paused, self.shown = [], None, None, False, []\n        theme.Button(actions, add_text, command=on_add, kind="primary").pack(side="right")\n        self.stop_btn = theme.Button(actions, "Stop", command=self.stop, kind="danger")\n        self.stop_btn.pack(side="right", padx=(0, 8))\n        self.keep_btn = None\n        if keep:\n            self.keep_btn = theme.Button(actions, "Stop & Keep", command=lambda: self.stop("keep"))\n            self.keep_btn.pack(side="right", padx=(0, 8))\n        self.resume_btn = theme.Button(actions, "Resume", command=self.resume)\n        self.resume_btn.pack(side="right", padx=(0, 8))\n        theme.Button(actions, "Remove", command=self.remove).pack(side="right", padx=(0, 8))\n        aio_sendto.send_button(actions, self._send_paths, text="Send to…",\n                               skip=send_skip).pack(side="right", padx=(0, 8))\n        self._tick()\n\n    def add(self, label, out_dir, prepare, direct=False):\n        self.jobs.append(Job(label, out_dir, prepare, direct))\n        self.paused = False\n\n    def stop(self, how="drop"):\n        job = self.current\n        if not job or job.state != "running" or job.stop:\n            return\n        self.paused = True  # waiting items stay put until Resume\n        job.stop = how\n        if job.proc and job.proc.poll() is None:\n            if how == "drop":\n                kill_tree(job.proc)\n            else:  # let yt-dlp and FFmpeg close the recording\n                job.proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)\n\n    def resume(self):\n        self.paused = False\n\n    def _send_paths(self):\n        """The files of the selected jobs, or of every finished job when none is selected."""\n        picked = [self.jobs[i] for i in self.list.curselection() if i < len(self.jobs)]\n        return [p for job in (picked or self.jobs) for p in job.saved]\n\n    def remove(self):\n        for i in sorted(self.list.curselection(), reverse=True):\n            if i < len(self.jobs) and self.jobs[i].state != "running":\n                del self.jobs[i]\n\n    def clear_finished(self):\n        self.jobs = [j for j in self.jobs if j.state == "running"]\n\n    def close(self):\n        """Leaving the tool: keep a live recording, otherwise stop and delete."""\n        self.paused = True\n        job = self.current\n        if job and job.state == "running":\n            self.stop("keep" if job.live is True else "drop")\n            self.thread.join(timeout=60)  # let it save or delete before the app goes\n\n    def _tick(self):\n        if not self.frame.winfo_exists():\n            return\n        busy = self.thread is not None and self.thread.is_alive()\n        if not busy and not self.paused:\n            job = next((j for j in self.jobs if j.state == "waiting"), None)\n            if job:\n                job.state, self.current = "running", job\n                self.thread = threading.Thread(target=job.work, args=(self.explain,), daemon=True)\n                self.thread.start()\n                busy = True\n        lines = [(j.line(), j.state == "failed") for j in self.jobs]\n        if lines != self.shown:\n            picked = self.list.curselection()\n            self.list.delete(0, "end")\n            for text, bad in lines:\n                self.list.insert("end", text)\n                self.list.itemconfig("end", fg=theme.DANGER if bad else theme.FG)\n            for i in picked:\n                self.list.selection_set(i)\n            self.shown = lines\n        job = self.current\n        waiting = sum(j.state == "waiting" for j in self.jobs)\n        self.progress.configure(value=(job.pct or 0) if busy else 0)\n        if busy:\n            text = "Stopping…" if job.stop else job.info or "Working…"\n            if job.live is True and not job.stop and job.staging:\n                size = sum(os.path.getsize(p) for p in glob.glob(\n                    os.path.join(glob.escape(job.staging), "*")) if os.path.isfile(p))\n                text = f"Recording: {size / 1e6:.1f} MB"\n            self.status.info(f"{text}  ({waiting} waiting)")\n        elif job:\n            self.current = None\n            if self.paused and waiting:\n                self.status.warning(f"Stopped. {waiting} waiting: press Resume.")\n            else:\n                self.status.info("Queue finished." if job.state != "stopped" else "Stopped.")\n        self.stop_btn.config(state="normal" if busy else "disabled")\n        self.resume_btn.config(state="normal" if self.paused and waiting else "disabled")\n        if self.keep_btn:\n            self.keep_btn.config(state="normal" if busy and job.live else "disabled")\n        self.root.after(300, self._tick)\n\n\ndef spawn(cmd, stdin=None):\n    """Start a helper process in its own group so kill_tree can end it and everything under it."""\n    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")\n    # the helper must find the same modules the hub does (theme.py, aio_paths, ...)\n    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)\n    kw = {}\n    if os.name == "nt":\n        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW\n    else:\n        kw["start_new_session"] = True\n    return subprocess.Popen(cmd, cwd=AIO_ROOT, stdin=stdin, stdout=subprocess.PIPE,\n                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",\n                            errors="replace", env=env, **kw)\n\n\ndef rmtree(path):\n    """Delete a folder, retrying briefly in case a just-killed process still holds a file."""\n    for _ in range(30):\n        shutil.rmtree(path, ignore_errors=True)\n        if not os.path.exists(path):\n            return\n        time.sleep(0.1)\n\n\nclass Worker:\n    """One helper process that handles file after file, so a model loads only once.\n\n    Stop kills it on the spot. The next file then starts a fresh one."""\n\n    def __init__(self, tool, setup, key):\n        self.key = key\n        self.proc = spawn([sys.executable, "-u", "-m", "job_queue", "--serve", tool,\n                           json.dumps(setup)], stdin=subprocess.PIPE)\n\n    def send(self, job):\n        self.proc.stdin.write(json.dumps(job) + "\\n")\n        self.proc.stdin.flush()\n\n    def kill(self):\n        kill_tree(self.proc)\n        for pipe in (self.proc.stdin, self.proc.stdout):\n            try:\n                pipe.close()\n            except Exception:\n                pass\n\n    def close(self):\n        """Nothing left to do: let it finish and exit by itself."""\n        try:\n            self.proc.stdin.close()\n        except Exception:\n            pass\n\n\nclass Item:\n    """One file in a FileBatch."""\n\n    def __init__(self, path, **extra):\n        self.path = path\n        self.opts = None          # this file\'s settings, fixed when it is started (or added during a run)\n        self.state = "queued"     # queued, running, done, failed, stopped\n        self.info, self.pct, self.saved, self.stopping, self.note = "", None, [], False, ""\n        self.__dict__.update(extra)\n\n\nclass FileBatch:\n    """A queue of files for the tools that process files one by one.\n\n    Files can be added at any time, even while it runs. Each file is handled by a helper\n    process (see Worker) that writes into a hidden ".partial-" folder; only finished files\n    are moved out. Stop kills the helper at once and deletes that folder, so a file that\n    was cut off never appears. Files that were already finished stay.\n\n    The tool module needs open_worker(**setup) -> process(**job), which runs in the helper\n    and prints PCT / STATUS / NOTE / SAVED lines, like the link tools\' run_job.\n    """\n\n    SYMBOLS = {"queued": "⏳", "running": "▶", "done": "✓", "failed": "✗", "stopped": "■"}\n\n    def __init__(self, tool, setup_of, job_of, out_dir_of, place=None, skip=None,\n                 on_line=None, after_kill=None, explain=None):\n        self.tool, self.setup_of, self.job_of, self.out_dir_of = tool, setup_of, job_of, out_dir_of\n        self.place, self.skip, self.on_line, self.after_kill = place, skip, on_line, after_kill\n        self.explain = explain or (lambda text: (text.splitlines() or ["failed"])[-1][:200])\n        self.items, self.current, self.thread, self.worker = [], None, None, None\n        self.paused, self.ran, self.shown = True, False, None\n\n    # -- controls (called from the Tk thread) -------------------------------------------\n    @property\n    def active(self):\n        return not self.paused\n\n    def busy(self):\n        return self.thread is not None and self.thread.is_alive()\n\n    def add(self, item):\n        self.items.append(item)\n\n    def start(self):\n        for item in self.items:\n            if item.state == "stopped":\n                item.state, item.info, item.pct, item.stopping = "queued", "", None, False\n        self.paused, self.ran = False, True\n\n    def stop(self):\n        """Kill the current file\'s helper right now and throw its unfinished output away."""\n        self.paused = True\n        item = self.current\n        if item is not None and item.state == "running" and not item.stopping:\n            item.stopping = True\n            if self.worker:\n                self.worker.kill()\n\n    def remove(self, indexes):\n        for i in sorted(indexes, reverse=True):\n            if i < len(self.items) and self.items[i].state != "running":\n                del self.items[i]\n\n    def clear(self):\n        self.items = [i for i in self.items if i.state == "running"]\n\n    def close(self):\n        """Leaving the tool or closing the hub: stop, delete the half-made file, free the helper."""\n        self.paused = True\n        self.stop()\n        if self.thread is not None:\n            self.thread.join(timeout=10)\n        if self.worker:\n            self.worker.kill()\n            self.worker = None\n\n    # -- the work, on its own thread ------------------------------------------------------\n    def _work(self, item):\n        staging, produced, result, tail, fatal, created, out_dir = None, [], None, [], False, False, None\n        try:\n            reason = self.skip(item) if self.skip else None\n            if reason:\n                item.info, result = reason, "SKIP"\n                return\n            out_dir = self.out_dir_of(item)\n            created = not os.path.isdir(out_dir)\n            os.makedirs(out_dir, exist_ok=True)\n            staging = tempfile.mkdtemp(prefix=".partial-", dir=out_dir)\n            setup = self.setup_of(item)\n            key = json.dumps(setup, sort_keys=True)\n            if self.worker and (self.worker.key != key or self.worker.proc.poll() is not None):\n                self.worker.kill()\n                self.worker = None\n            if item.stopping:\n                return\n            if self.worker is None:\n                item.info = "Loading…"\n                self.worker = Worker(self.tool, setup, key)\n                if item.stopping:\n                    self.worker.kill()\n            worker = self.worker\n            try:\n                worker.send(dict(self.job_of(item), staging=staging))\n            except OSError:\n                return\n            for line in worker.proc.stdout:\n                line = line.rstrip("\\r\\n")\n                if line == "READY":\n                    item.info = "Working…"\n                elif line.startswith("PCT "):\n                    try:\n                        item.pct = float(line[4:].strip().rstrip("%"))\n                    except ValueError:\n                        pass\n                elif line.startswith("STATUS "):\n                    item.info = line[7:]\n                elif line.startswith("NOTE "):\n                    item.note = line[5:]\n                elif line.startswith("SAVED "):\n                    produced.append(line[6:])\n                elif line == "DONE":\n                    result = "DONE"\n                    break\n                elif line.startswith("FAIL ") or line.startswith("FATAL "):\n                    result, fatal = "FAIL", line.startswith("FATAL ")\n                    tail = [line.split(" ", 1)[1]]\n                    break\n                elif not (self.on_line and self.on_line(item, line)) and line:\n                    tail = (tail + [line])[-30:]\n            if result == "DONE":\n                for path in produced:  # finished: keep it, even if Stop was pressed just now\n                    item.saved.append(self.place(item, path) if self.place else move_file(\n                        path, os.path.dirname(path), out_dir))\n            elif fatal:  # it could not even set itself up\n                self.worker.kill()\n                self.worker = None\n            elif result is None and not item.stopping:\n                self.worker.kill()   # it died on its own\n                self.worker = None\n                tail = tail or ["the helper process stopped unexpectedly"]\n        except Exception as exc:\n            if not item.stopping:\n                result, tail = "FAIL", [str(exc)]\n        finally:\n            if staging:\n                rmtree(staging)\n            if created and out_dir:\n                try:\n                    os.rmdir(out_dir)  # a folder we made just for this file, and nothing came of it\n                except OSError:\n                    pass\n            if item.stopping:\n                self.worker = None\n                if self.after_kill:\n                    try:\n                        self.after_kill()\n                    except Exception:\n                        pass\n                item.state = "done" if item.saved else "stopped"\n            elif result in ("DONE", "SKIP"):\n                item.state = "done"\n                if result == "DONE":\n                    item.info = item.note\n            else:\n                item.state = "failed"\n                item.info = self.explain("\\n".join(tail) or "nothing was saved")\n\n    # -- the Tk side ---------------------------------------------------------------------\n    def label(self, item):\n        name = os.path.basename(item.path)\n        if item.state == "done":\n            made = ", ".join(os.path.basename(p) for p in item.saved)\n            return f"✓ {name}" + (f" → {made}" if made else "") + (f"  ({item.info})" if item.info else "")\n        if item.state == "failed":\n            return f"✗ {name} — {item.info}"\n        if item.state == "running":\n            pct = f"  {item.pct:.0f}%" if item.pct is not None else ""\n            return f"▶ {name}{pct}" + (f"  {item.info}" if item.info else "")\n        if item.state == "stopped":\n            return f"■ stopped: {name}"\n        return f"⏳ {name}"\n\n    def counts(self):\n        n = {s: 0 for s in self.SYMBOLS}\n        for item in self.items:\n            n[item.state] += 1\n        return n\n\n    def status(self):\n        """(text, kind) for the tool\'s status line."""\n        n, item = self.counts(), self.current\n        waiting = n["queued"] + n["stopped"]\n        if self.busy() and item is not None:\n            if item.stopping:\n                return "Stopping…", "info"\n            where = n["done"] + n["failed"] + 1\n            text = f"File {where} of {where + n[\'queued\']}: {os.path.basename(item.path)}"\n            return text + (f" — {item.info}" if item.info else ""), "info"\n        if self.paused and waiting and self.ran:\n            return f"Stopped. {waiting} waiting: press Start to carry on.", "warning"\n        if self.ran and not waiting:\n            parts = [f"{n[\'done\']} done"] + ([f"{n[\'failed\']} failed"] if n["failed"] else [])\n            return "Finished: " + ", ".join(parts) + ".", "warning" if n["failed"] else "success"\n        return "", "muted"\n\n    def progress(self):\n        n = self.counts()\n        total = len(self.items) - n["stopped"]\n        if not total or not self.busy():\n            return 0\n        part = (self.current.pct or 0) / 100 if self.current else 0\n        return (n["done"] + n["failed"] + part) / total * 100\n\n    def attach(self, root, frame, listbox, set_status, set_progress, on_idle=None):\n        """Run the queue from the Tk loop: start the next file, redraw the list, update the status."""\n        theme_fg, theme_bad = theme.FG, theme.DANGER\n\n        def tick():\n            if not frame.winfo_exists():\n                return\n            if not self.busy() and not self.paused:\n                item = next((i for i in self.items if i.state == "queued" and i.opts is not None), None)\n                if item:\n                    item.state, self.current = "running", item\n                    self.thread = threading.Thread(target=self._work, args=(item,), daemon=True)\n                    self.thread.start()\n                else:  # nothing left to do\n                    self.paused = True\n                    if self.worker:\n                        self.worker.close()\n                        self.worker = None\n            lines = [(self.label(i), i.state == "failed") for i in self.items]\n            if lines != self.shown:\n                picked = listbox.curselection()\n                listbox.delete(0, "end")\n                for text, bad in lines:\n                    listbox.insert("end", text)\n                    listbox.itemconfig("end", fg=theme_bad if bad else theme_fg)\n                for i in picked:\n                    listbox.selection_set(i)\n                self.shown = lines\n            text, kind = self.status()\n            if text:\n                set_status(text, kind)\n            set_progress(self.progress())\n            if on_idle:\n                on_idle(self.busy())\n            root.after(200, tick)\n\n        tick()\n\n\ndef _serve(tool, setup):\n    """The helper process behind Worker: set up once, then handle one file per input line."""\n    module = importlib.import_module(f"tools.{tool}")\n    explain = getattr(module, "explain", str)\n    try:\n        process = module.open_worker(**setup)\n    except Exception as exc:\n        print("FATAL " + explain(exc), flush=True)\n        sys.exit(1)\n    print("READY", flush=True)\n    for line in sys.stdin:\n        if not line.strip():\n            continue\n        try:\n            process(**json.loads(line))\n            print("DONE", flush=True)\n        except Exception as exc:\n            print("FAIL " + " ".join(explain(exc).split()), flush=True)\n\n\nif __name__ == "__main__":  # the child process for one job\n    if sys.argv[1] == "--serve":\n        _serve(sys.argv[2], json.loads(sys.argv[3]))\n        sys.exit(0)\n    tool, params = sys.argv[1], json.loads(sys.argv[2])\n    module = importlib.import_module(f"tools.{tool}")\n    try:\n        module.run_job(**params)\n    except Exception as exc:\n        explain = getattr(module, "explain", str)\n        print(explain(exc), flush=True)\n        sys.exit(1)\n')

import os
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image, ImageFilter

from aio_filedialog import folder_var
history = _aio_undo.history
import json
import aio_paths
import theme
from aio_paths import AIO_ROOT
import aio_djinn
aio_pick = _aio_pick
FileBatch = _job_queue.FileBatch
Item = _job_queue.Item
Worker = _job_queue.Worker
spawn = _job_queue.spawn

APP_ROOT = str(AIO_ROOT)
MODELS_DIR = os.path.join(APP_ROOT, "Files", "AI Upscaler", "Models")
DEFAULT_OUTPUT_DIR = os.path.join(APP_ROOT, "Files", "AI Upscaler", "Upscaled")

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff")

SCALE_LABELS = ["Keep Original Size (Enhance Only)", "2\u00d7 Upscale", "3\u00d7 Upscale", "4\u00d7 Upscale"]
SCALE_VALUES = {
    "Keep Original Size (Enhance Only)": 2,   # internally runs the 2x model, then resizes back down
    "2\u00d7 Upscale": 2,
    "3\u00d7 Upscale": 3,
    "4\u00d7 Upscale": 4,
}

MODEL_LABELS = ["Quality (FSRCNN)", "Fast (ESPCN)"]
MODEL_KEYS = {"Quality (FSRCNN)": ("fsrcnn", "FSRCNN"), "Fast (ESPCN)": ("espcn", "ESPCN")}

OUTPUT_FORMATS = ["Same as source", "PNG", "JPEG"]


def _no_window_flags():
    import subprocess
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def _model_path(model_key, scale):
    name = MODEL_KEYS[model_key][1]
    return os.path.join(MODELS_DIR, f"{name}_x{scale}.pb")


class _SRCache:
    """Lazily creates and caches one dnn_superres instance per (engine, scale).

    Each instance is set up to run on the GPU via OpenCV's OpenCL backend --
    the path OpenCV uses to accelerate on AMD GPUs (there's no CUDA build for
    a Radeon card, but OpenCL runs on the RX 7800 XT through AMD's driver).
    If OpenCL isn't actually usable at run time (older opencv-contrib-python
    wheel built without OpenCL, or the driver rejects it), we silently fall
    back to the CPU backend the very first time a real upsample fails.
    """

    def __init__(self):
        self._cache = {}
        self._gpu_ok = None  # None = untested, True/False once probed

    def _use_gpu(self, sr):
        import cv2
        try:
            if not cv2.ocl.haveOpenCL():
                return False
        except Exception:
            return False
        sr.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        sr.setPreferableTarget(cv2.dnn.DNN_TARGET_OPENCL)
        return True

    def _use_cpu(self, sr):
        import cv2
        sr.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        sr.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)

    def get(self, model_key, scale):
        key = (model_key, scale)
        if key in self._cache:
            return self._cache[key]
        import cv2
        engine = MODEL_KEYS[model_key][0]
        path = _model_path(model_key, scale)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Missing bundled model: {os.path.basename(path)}")
        sr = cv2.dnn_superres.DnnSuperResImpl_create()
        sr.readModel(path)
        sr.setModel(engine, scale)
        if self._gpu_ok is not False:
            self._use_gpu(sr)
        else:
            self._use_cpu(sr)
        self._cache[key] = sr
        return sr

    def mark_gpu_failed(self, model_key, scale):
        """Called after a real upsample() throws with the GPU target set.
        Rebuilds that instance on the CPU target and remembers not to try
        GPU again for the rest of this run."""
        self._gpu_ok = False
        key = (model_key, scale)
        sr = self._cache.get(key)
        if sr is not None:
            self._use_cpu(sr)


def _pil_to_cv(img):
    import cv2
    import numpy as np
    arr = np.array(img.convert("RGB"))
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def _cv_to_pil(arr):
    import cv2
    from PIL import Image as PILImage
    rgb = cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)
    return PILImage.fromarray(rgb)


def _denoise_cv(bgr_arr):
    import cv2
    return cv2.fastNlMeansDenoisingColored(bgr_arr, None, 5, 5, 7, 21)


def enhance_image(src_path, sr_cache, model_key, scale_label, sharpen_pct, denoise):
    """Runs the AI super-resolution pipeline on one image, returns a PIL Image."""
    scale = SCALE_VALUES[scale_label]
    keep_size = scale_label == "Keep Original Size (Enhance Only)"

    im = Image.open(src_path)
    has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    im_rgba = im.convert("RGBA") if has_alpha else im.convert("RGB")
    orig_w, orig_h = im_rgba.size

    if has_alpha:
        rgb_part = im_rgba.convert("RGB")
        alpha_part = im_rgba.split()[3]
    else:
        rgb_part = im_rgba
        alpha_part = None

    bgr = _pil_to_cv(rgb_part)
    if denoise:
        bgr = _denoise_cv(bgr)

    sr = sr_cache.get(model_key, scale)
    try:
        upscaled_bgr = sr.upsample(bgr)
    except Exception:
        # OpenCL target compiled in but not actually usable on this machine
        # (driver issue, wheel without OpenCL support, etc). Drop to CPU for
        # this and all subsequent images in the run.
        sr_cache.mark_gpu_failed(model_key, scale)
        sr = sr_cache.get(model_key, scale)
        upscaled_bgr = sr.upsample(bgr)
    result = _cv_to_pil(upscaled_bgr)

    if keep_size:
        result = result.resize((orig_w, orig_h), Image.LANCZOS)

    if sharpen_pct > 0:
        # Map 0-100 to a modest unsharp-mask amount so it stays subtle.
        amount = int(30 + sharpen_pct * 1.7)  # ~30-200
        result = result.filter(ImageFilter.UnsharpMask(radius=1.6, percent=amount, threshold=2))

    if alpha_part is not None:
        target_size = result.size
        alpha_resized = alpha_part.resize(target_size, Image.LANCZOS)
        result = result.convert("RGBA")
        result.putalpha(alpha_resized)

    return result


def save_result(img, src_path, out_dir, out_format, jpeg_quality, scale_label):
    base = os.path.splitext(os.path.basename(src_path))[0]
    src_ext = os.path.splitext(src_path)[1].lower().lstrip(".") or "png"
    tag = "same" if scale_label == "Keep Original Size (Enhance Only)" else scale_label.split("\u00d7")[0].strip()
    if out_format == "PNG":
        ext, save_kwargs, save_img = "png", {}, img
    elif out_format == "JPEG":
        ext = "jpg"
        save_img = img.convert("RGB") if img.mode == "RGBA" else img
        save_kwargs = {"quality": jpeg_quality, "optimize": True}
    else:
        ext = "jpg" if src_ext in ("jpg", "jpeg") else src_ext
        save_img = img.convert("RGB") if (ext in ("jpg", "jpeg", "bmp") and img.mode == "RGBA") else img
        save_kwargs = {"quality": jpeg_quality, "optimize": True} if ext in ("jpg", "jpeg") else {}

    out_path = _unique_path(os.path.join(out_dir, f"{base}_AI{tag}.{ext}"))
    save_img.save(out_path, **save_kwargs)
    return out_path


def open_worker(model):
    """Runs in the helper process: load the model once, then upscale file after file."""
    cache = _SRCache()

    def process(path, scale, sharpen, denoise, out_format, jpeg_quality, staging):
        print("STATUS Upscaling…", flush=True)
        result = enhance_image(path, cache, model, scale, sharpen, denoise)
        print("SAVED " + save_result(result, path, staging, out_format, jpeg_quality, scale), flush=True)

    return process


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


class _AppWorker(Worker):
    """job_queue's helper process, started from this file instead of tools/<name>.py."""

    def __init__(self, setup, key):
        self.key = key
        self.proc = spawn([sys.executable, "-u", os.path.abspath(__file__), "--serve",
                           json.dumps(setup)], stdin=subprocess.PIPE)


class _AppBatch(FileBatch):
    def _work(self, item):
        try:
            if not (self.skip and self.skip(item)):
                setup = self.setup_of(item)
                key = json.dumps(setup, sort_keys=True)
                if self.worker and (self.worker.key != key or self.worker.proc.poll() is not None):
                    self.worker.kill()
                    self.worker = None
                if self.worker is None and not item.stopping:
                    self.worker = _AppWorker(setup, key)
        except Exception:
            pass  # the normal run below reports the problem
        if item.stopping and self.worker:
            self.worker.kill()
        super()._work(item)


def _serve(setup):
    explain_error = globals().get("explain", str)
    try:
        process = open_worker(**setup)
    except Exception as exc:
        print("FATAL " + explain_error(exc), flush=True)
        sys.exit(1)
    print("READY", flush=True)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            process(**json.loads(line))
            print("DONE", flush=True)
        except Exception as exc:
            print("FAIL " + " ".join(explain_error(exc).split()), flush=True)


def build(parent, root):
    container = theme.Frame(parent)
    state = {"drop_enabled": False}

    theme.Title(container, "AI Upscaler", size=13).pack(anchor="w", padx=12, pady=(10, 2))
    theme.Label(
        container,
        text="Drag & drop images onto this window, or Add Files, then batch-enhance with AI super-resolution. "
             "You can keep adding images while it works.",
        muted=True,
    ).pack(anchor="w", padx=12, pady=(0, 8))

    main_row = theme.Frame(container)
    main_row.pack(fill="both", expand=True, padx=12)

    # ------------------------------------------------------------------
    # Queue list + buttons
    # ------------------------------------------------------------------
    queue_row = theme.Frame(main_row)
    queue_row.pack(fill="both", expand=True)

    list_frame = theme.Frame(queue_row)
    list_frame.pack(side="left", fill="both", expand=True)
    scroll = tk.Scrollbar(list_frame, orient="vertical")
    queue_list = theme.Listbox(list_frame, height=10, selectmode="extended", yscrollcommand=scroll.set)
    scroll.config(command=queue_list.yview)
    queue_list.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    drop_hint = theme.Label(
        list_frame,
        text="Drag & drop image(s) here\n(or use \u201cAdd Files…\u201d)",
        muted=True, justify="center", bg=queue_list.cget("bg"),
    )

    queue_btns = theme.Frame(main_row)
    queue_btns.pack(fill="x", pady=(4, 0))

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    settings_row1 = theme.Frame(container)
    settings_row1.pack(fill="x", padx=12, pady=(10, 4))
    settings_row2 = theme.Frame(container)
    settings_row2.pack(fill="x", padx=12, pady=(0, 4))
    settings_row3 = theme.Frame(container)
    settings_row3.pack(fill="x", padx=12, pady=(0, 4))

    scale_var = tk.StringVar(value=SCALE_LABELS[1])
    model_var = tk.StringVar(value=MODEL_LABELS[0])
    format_var = tk.StringVar(value=OUTPUT_FORMATS[0])
    sharpen_var = tk.IntVar(value=25)
    denoise_var = tk.BooleanVar(value=False)
    jpeg_quality_var = tk.IntVar(value=92)

    theme.Label(settings_row1, text="Scale:").pack(side="left", padx=(0, 4))
    scale_combo = ttk.Combobox(settings_row1, textvariable=scale_var, values=SCALE_LABELS, state="readonly", width=28)
    scale_combo.pack(side="left", padx=(0, 16))

    theme.Label(settings_row1, text="Model:").pack(side="left", padx=(0, 4))
    model_combo = ttk.Combobox(settings_row1, textvariable=model_var, values=MODEL_LABELS, state="readonly", width=16)
    model_combo.pack(side="left", padx=(0, 16))

    theme.Label(settings_row2, text="Sharpen:").pack(side="left", padx=(0, 4))
    theme.Scale(
        settings_row2, from_=0, to=100, orient="horizontal", length=160,
        variable=sharpen_var, showvalue=True,
    ).pack(side="left", padx=(0, 16))

    theme.Checkbutton(settings_row2, text="Denoise (slower, best for noisy/grainy photos)", variable=denoise_var).pack(side="left")

    theme.Label(settings_row3, text="Save as:").pack(side="left", padx=(0, 4))
    format_combo = ttk.Combobox(settings_row3, textvariable=format_var, values=OUTPUT_FORMATS, state="readonly", width=14)
    format_combo.pack(side="left", padx=(0, 16))

    jpeg_label = theme.Label(settings_row3, text="JPEG quality:")
    jpeg_scale = theme.Scale(settings_row3, from_=50, to=100, orient="horizontal", length=140, variable=jpeg_quality_var)

    def on_format_change(_event=None):
        if format_var.get() == "JPEG":
            jpeg_label.pack(side="left", padx=(0, 4))
            jpeg_scale.pack(side="left")
        else:
            jpeg_label.pack_forget()
            jpeg_scale.pack_forget()

    format_combo.bind("<<ComboboxSelected>>", on_format_change)

    # ------------------------------------------------------------------
    # Output folder
    # ------------------------------------------------------------------
    out_row = theme.Frame(container)
    out_row.pack(fill="x", padx=12, pady=(4, 4))
    theme.Label(out_row, text="Save to:").pack(side="left", padx=(0, 4))
    out_dir_var = folder_var(DEFAULT_OUTPUT_DIR)
    out_entry = theme.Entry(out_row, textvariable=out_dir_var)
    out_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

    def browse_out_dir():
        d = filedialog.askdirectory(title="Choose output folder", initialdir=out_dir_var.get() or APP_ROOT)
        if d:
            out_dir_var.set(d)

    def open_out_dir():
        d = out_dir_var.get()
        try:
            os.makedirs(d, exist_ok=True)
            if os.name == "nt":
                os.startfile(d)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as e:
            status.config(text=f"Could not open output folder: {e}", fg=theme.DANGER)

    theme.Button(out_row, "Browse…", command=browse_out_dir).pack(side="left", padx=2)
    theme.Button(out_row, "Open Folder", command=open_out_dir).pack(side="left", padx=2)

    # ------------------------------------------------------------------
    # Progress + actions (pinned to bottom so they stay visible)
    # ------------------------------------------------------------------
    action_row = theme.Frame(container)
    action_row.pack(side="bottom", fill="x", padx=12, pady=(2, 10))

    status = theme.Label(container, text="Queue is empty.", anchor="w", muted=True)
    status.pack(side="bottom", fill="x", padx=12, pady=(0, 4))

    progress_row = theme.Frame(container)
    progress_row.pack(side="bottom", fill="x", padx=12, pady=(6, 2))
    progress_bar = ttk.Progressbar(progress_row, mode="determinate", maximum=100)
    progress_bar.pack(fill="x", side="left", expand=True)

    # ------------------------------------------------------------------
    # The queue. Every image is upscaled by a helper process, so Stop can end it
    # on the spot and throw away the half-made picture.
    # ------------------------------------------------------------------
    def settings():
        return {"model": model_var.get(), "scale": scale_var.get(), "sharpen": sharpen_var.get(),
                "denoise": denoise_var.get(), "out_dir": out_dir_var.get().strip() or DEFAULT_OUTPUT_DIR,
                "fmt": format_var.get(), "quality": jpeg_quality_var.get()}

    batch = _AppBatch(
        "ai_upscaler",
        setup_of=lambda i: {"model": i.opts["model"]},
        job_of=lambda i: {"path": i.path, "scale": i.opts["scale"], "sharpen": i.opts["sharpen"],
                          "denoise": i.opts["denoise"], "out_format": i.opts["fmt"],
                          "jpeg_quality": i.opts["quality"]},
        out_dir_of=lambda i: i.opts["out_dir"],
    )

    def add_paths(paths):
        added = 0
        for p in paths:
            if not p or not os.path.isfile(p) or not p.lower().endswith(IMAGE_EXTS):
                continue
            # While it is running, new images use the settings as they are right now.
            batch.add(Item(p, opts=settings() if batch.active else None))
            added += 1
        if added:
            note = " They will be done in turn." if batch.active else ""
            status.config(text=f"{added} image(s) added. {len(batch.items)} in queue.{note}", fg=theme.ACCENT)

    def add_files():
        paths = filedialog.askopenfilenames(
            title="Add image(s)",
            filetypes=[
                ("Image files", " ".join(f"*{e}" for e in IMAGE_EXTS)),
            ],
        )
        add_paths(paths)

    def remove_selected():
        batch.remove(queue_list.curselection())
        batch.shown = None

    def clear_queue():
        batch.clear()
        batch.shown = None

    theme.Button(queue_btns, "Add Files…", command=add_files).pack(side="left", padx=3)
    aio_pick.folder_button(queue_btns, root, IMAGE_EXTS, add_paths, what="images")
    theme.Button(queue_btns, "Remove Selected", command=remove_selected).pack(side="left", padx=3)
    theme.Button(queue_btns, "Clear", command=clear_queue).pack(side="left", padx=3)

    def run_all():
        if not batch.items:
            status.config(text="Add at least one image to the queue first.", fg=theme.DANGER)
            return
        try:
            import cv2  # noqa: F401
        except ImportError:
            status.config(
                text="This tool needs OpenCV with the contrib modules. Install it with: pip install opencv-contrib-python",
                fg=theme.DANGER,
            )
            return
        now = settings()
        for item in batch.items:
            if item.opts is None:
                item.opts = now
        batch.start()

    def stop_all():
        batch.stop()
        status.config(text="Stopped. The unfinished image was deleted.", fg=theme.FG_MUTED)

    run_btn = theme.Button(action_row, "Upscale All", command=run_all, kind="primary")
    run_btn.pack(side="right", padx=3)
    _send_button(action_row, lambda: [p for i in batch.items for p in i.saved],
                           text="Send to…").pack(side="right", padx=3)
    stop_btn = theme.Button(action_row, "Stop", command=stop_all, kind="danger")
    stop_btn.pack(side="right", padx=3)
    stop_btn.config(state="disabled")

    def show_status(text, kind):
        status.config(text=text, fg={"success": theme.ACCENT, "warning": theme.DANGER}.get(kind, theme.FG_MUTED))

    def on_tick(busy):
        run_btn.config(state="disabled" if busy else "normal")
        stop_btn.config(state="normal" if busy else "disabled")
        if batch.items:
            drop_hint.place_forget()
        else:
            drop_hint.place(relx=0.5, rely=0.5, anchor="center")

    batch.attach(root, container, queue_list, show_status,
                 lambda v: progress_bar.config(value=v), on_tick)

    on_format_change()

    # ------------------------------------------------------------------
    # Drag & drop, via the tkinterdnd2 package. This is a well-tested,
    # cross-platform Tk extension rather than a hand-rolled low-level
    # Windows API hook, so a bad drop can't take the whole app down with
    # it -- worst case, drag & drop just doesn't work and "Add Files…"
    # still does.
    # ------------------------------------------------------------------
    def _parse_dropped(data):
        # tkinterdnd2 gives back a Tcl list string; paths with spaces come
        # wrapped in {curly braces}. root.tk.splitlist() parses that safely.
        try:
            return list(root.tk.splitlist(data))
        except Exception:
            return [p.strip("{}") for p in data.split()]

    def _on_drop(event):
        try:
            paths = _parse_dropped(event.data)
            if any(os.path.isfile(p) and not p.lower().endswith(tuple(IMAGE_EXTS)) for p in paths):
                from tkinter import messagebox
                messagebox.showinfo("Not added", "Some files are not a type this app opens.", parent=container)
            add_paths(paths)
        except Exception as e:
            status.config(text=f"Drop failed: {e}", fg=theme.DANGER)

    def _enable_file_drop():
        if not container.winfo_exists():
            return
        try:
            from tkinterdnd2 import DND_FILES
        except ImportError:
            status.config(text="Drag & drop is not available right now. \u201cAdd Files…\u201d still works.", fg=theme.DANGER)
            return
        try:
            for widget in (container, list_frame, queue_list, drop_hint):
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", _on_drop)
            state["drop_enabled"] = True
        except Exception as e:
            status.config(text=f"Drag & drop unavailable: {type(e).__name__}: {e}. \u201cAdd Files…\u201d still works.", fg=theme.DANGER)

    root.after(200, _enable_file_drop)

    # Files sent here from other tools ("Send to...").
    container.receive_paths = lambda paths: root.after(350, lambda: add_paths(paths))
    def put_items(items):
        batch.items[:] = items
        batch.shown = None

    history(queue_btns, lambda: list(batch.items), put_items)

    stop_page = aio_paths.watch_inputs("AI Upscaler", container,
                                       lambda: [i.path for i in batch.items],
                                       add_paths, batch.close)
    return container, stop_page


def receive(page, paths):
    accepted = ('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff')
    good = [p for p in paths if os.path.isfile(p) and p.lower().endswith(accepted)]
    if len(good) < len(paths):
        from tkinter import messagebox
        messagebox.showinfo("Not added", "Some files are not a type this app opens.", parent=page)
    if good:
        page.receive_paths(good)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--serve":
        _serve(json.loads(sys.argv[2]))
