"""
Background Remover: strips the background out of images, videos and GIFs using
the rembg/onnxruntime AI segmentation models.

Drag & drop one or many images, videos or GIFs onto the window (or use "Add
Files..."), pick a model and a background, and run the batch. Images are saved
as transparent PNGs. Videos and GIFs are done frame by frame: "Transparent"
gives a see-through WebM / GIF, and a colour gives an MP4 / GIF with that colour
behind the subject. A video keeps its original audio.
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
_aio_bgremove = _bundled('aio_bgremove', '"""Shared background removal for the Background Remover, GIF Maker, Video Trimmer and Video Editor.\n\nOne place that knows how to load the AI model once, cut the background out of a\nsingle frame, and turn a whole video or GIF into a result with no background.\n\nBackgrounds: "Transparent" keeps see-through pixels (GIF for GIFs, WebM for\nvideos, since MP4 can\'t be see-through); the colours fill the gap instead.\n"""\nimport os\nimport subprocess\nimport tempfile\nimport threading\n\nfrom aio_paths import FILES_ROOT\n\nBG_REMOVER_ROOT = os.path.join(str(FILES_ROOT), "Background_remover")\nMODEL_CACHE_DIR = os.path.join(BG_REMOVER_ROOT, "rembg")\n\nMODEL_LABELS = ["General (u2net)", "General - Fast (u2netp)", "People (u2net_human_seg)"]\nMODEL_KEYS = {\n    "General (u2net)": "u2net",\n    "General - Fast (u2netp)": "u2netp",\n    "People (u2net_human_seg)": "u2net_human_seg",\n}\n# Colours are RGB. None means see-through.\nBACKGROUNDS = {\n    "Transparent": None,\n    "Black": (0, 0, 0),\n    "White": (255, 255, 255),\n    "Green screen": (0, 177, 64),\n}\nBACKGROUND_LABELS = list(BACKGROUNDS)\n\n_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)\n\n\ndef available():\n    """True when the rembg package is installed."""\n    import importlib.util\n    return importlib.util.find_spec("rembg") is not None\n\n\nMISSING_MESSAGE = "Background removal needs the rembg package. Install it with: pip install rembg"\n\n\n# ---------------------------------------------------------------------------\n# The AI model: one session per model, kept for the life of the program.\n# ---------------------------------------------------------------------------\nclass _SessionCache:\n    """Creates and caches one rembg session per model, so hundreds of frames don\'t\n    reload the model each time. Prefers a GPU provider when one is installed\n    (DirectML on Windows, ROCm / MIGraphX on Linux) and falls back to the CPU."""\n\n    def __init__(self):\n        self._cache = {}\n        self._lock = threading.Lock()\n\n    @staticmethod\n    def _providers():\n        try:\n            import onnxruntime as ort\n            available_ = ort.get_available_providers()\n        except Exception:\n            return None\n        for name in ("DmlExecutionProvider", "MIGraphXExecutionProvider", "ROCMExecutionProvider"):\n            if name in available_:\n                return [name, "CPUExecutionProvider"]\n        return None\n\n    def ready(self, model_key):\n        return model_key in self._cache\n\n    def get(self, model_key):\n        with self._lock:\n            if model_key in self._cache:\n                return self._cache[model_key]\n            os.makedirs(MODEL_CACHE_DIR, exist_ok=True)\n            os.environ["U2NET_HOME"] = MODEL_CACHE_DIR\n            try:\n                from rembg import new_session\n            except SystemExit:  # rembg quits, instead of raising, when onnxruntime is missing\n                raise RuntimeError("Background removal needs onnxruntime. "\n                                   "Install it with: pip install onnxruntime") from None\n            providers = self._providers()\n            try:\n                session = new_session(model_key, providers=providers) if providers else new_session(model_key)\n            except Exception:\n                session = new_session(model_key, providers=["CPUExecutionProvider"])\n            self._cache[model_key] = session\n            return session\n\n\nsessions = _SessionCache()\n\n\ndef is_loaded(model_key):\n    return sessions.ready(model_key)\n\n\ndef warm_up(model_key, done=None):\n    """Load (and, the first time, download) the model on a background thread, so a\n    window doesn\'t freeze while that happens. done(error_or_None) runs on that thread."""\n    def work():\n        error = None\n        try:\n            sessions.get(model_key)\n        except Exception as exc:  # noqa: BLE001\n            error = exc\n        if done:\n            done(error)\n    threading.Thread(target=work, daemon=True).start()\n\n\n# ---------------------------------------------------------------------------\n# One frame\n# ---------------------------------------------------------------------------\ndef alpha_of(rgb_image, model_key):\n    """The cut-out mask of a PIL image: an \'L\' image, 255 = keep, 0 = background."""\n    from rembg import remove\n    return remove(rgb_image.convert("RGB"), session=sessions.get(model_key), only_mask=True)\n\n\ndef remove_pil(image, model_key, background=None):\n    """A PIL image with the background gone: RGBA when background is None, else RGB\n    filled with that colour."""\n    from PIL import Image\n    rgb = image.convert("RGB")\n    mask = alpha_of(rgb, model_key)\n    if background is None:\n        out = rgb.convert("RGBA")\n        out.putalpha(mask)\n        return out\n    fill = Image.new("RGB", rgb.size, tuple(background))\n    return Image.composite(rgb, fill, mask)\n\n\ndef alpha_of_bgr(frame_bgr, model_key):\n    """The mask of an OpenCV (BGR) frame as a uint8 array (H x W), 255 = keep."""\n    import cv2\n    import numpy as np\n    from PIL import Image\n    mask = alpha_of(Image.fromarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)), model_key)\n    return np.asarray(mask, dtype=np.uint8)\n\n\ndef paste_with_alpha(canvas_bgr, frame_bgr, alpha, x0, y0):\n    """Blend frame_bgr onto canvas_bgr at (x0, y0), more of the frame where alpha is high."""\n    import numpy as np\n    h, w = frame_bgr.shape[:2]\n    region = canvas_bgr[y0:y0 + h, x0:x0 + w]\n    a = (alpha.astype(np.float32) / 255.0)[:, :, None]\n    region[:] = (frame_bgr * a + region * (1.0 - a)).astype(np.uint8)\n\n\n# ---------------------------------------------------------------------------\n# A whole video\n# ---------------------------------------------------------------------------\ndef video_extension(background):\n    return ".webm" if background is None else ".mp4"\n\n\ndef _ffmpeg():\n    return ffmpeg_locate.get_ffmpeg()\n\n\ndef remove_video(src, out, model_key, background, progress=None, cancel=None,\n                 start=0.0, end=None, keep_audio=True):\n    """Remove the background from src (from `start` to `end` seconds) and save it to out.\n\n    The extension of `out` should come from video_extension(background): MP4 with the\n    colour filled in, or a WebM with see-through pixels. Frames are cut out one at a\n    time and streamed to FFmpeg, and the original audio is attached. Returns out, or\n    None if cancel() said to stop (the half-made file is deleted)."""\n    import cv2\n    import numpy as np\n\n    cap = cv2.VideoCapture(src)\n    if not cap.isOpened():\n        raise RuntimeError("Could not open the video.")\n    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0\n    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))\n    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))\n    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))\n    first = max(0, int(round(start * fps)))\n    last = total if end is None else min(total, int(round(end * fps)))\n    count = max(1, last - first)\n    if first:\n        cap.set(cv2.CAP_PROP_POS_FRAMES, first)\n    even_w, even_h = width // 2 * 2, height // 2 * 2  # the encoders want even sizes\n\n    ffmpeg = _ffmpeg()\n    cmd = [ffmpeg, "-y", "-f", "rawvideo", "-pix_fmt", "rgba" if background is None else "bgr24",\n           "-s", f"{even_w}x{even_h}", "-r", f"{fps:.6f}", "-i", "-"]\n    with_audio = keep_audio\n    if with_audio:\n        cmd += ["-ss", f"{start:.3f}"]\n        if end is not None:\n            cmd += ["-t", f"{max(0.0, end - start):.3f}"]\n        cmd += ["-i", src]\n    cmd += ["-map", "0:v:0"] + (["-map", "1:a:0?"] if with_audio else [])\n    if background is None:\n        cmd += ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "30",\n                "-auto-alt-ref", "0"]\n        audio_codec = "libopus"\n    else:\n        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]\n        audio_codec = "aac"\n    if with_audio:\n        cmd += ["-c:a", audio_codec, "-b:a", "192k", "-shortest"]\n    cmd.append(out)\n\n    log = tempfile.TemporaryFile()\n    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,\n                            creationflags=_NO_WINDOW)\n    stopped = False\n    failed = None\n    done = 0\n    try:\n        for _ in range(count):\n            if cancel and cancel():\n                stopped = True\n                break\n            ok, frame = cap.read()\n            if not ok:\n                break\n            frame = frame[:even_h, :even_w]\n            alpha = alpha_of_bgr(frame, model_key)\n            if background is None:\n                rgba = cv2.cvtColor(frame, cv2.COLOR_BGR2RGBA)\n                rgba[:, :, 3] = alpha\n                data = rgba\n            else:\n                bgr_fill = np.array(background[::-1], dtype=np.float32)\n                a = (alpha.astype(np.float32) / 255.0)[:, :, None]\n                data = (frame * a + bgr_fill * (1.0 - a)).astype(np.uint8)\n            try:\n                proc.stdin.write(np.ascontiguousarray(data).tobytes())\n            except (BrokenPipeError, OSError):\n                failed = True  # FFmpeg quit early; its log says why\n                break\n            done += 1\n            if progress:\n                progress(done, count)\n    finally:\n        cap.release()\n        try:\n            proc.stdin.close()\n        except OSError:\n            pass\n        if stopped:\n            proc.kill()\n        proc.wait()\n    if stopped:\n        log.close()\n        if os.path.exists(out):\n            os.remove(out)\n        return None\n    if proc.returncode or failed:\n        log.seek(0)\n        tail = log.read().decode("utf-8", "ignore").strip().splitlines()[-3:]\n        log.close()\n        raise RuntimeError(" ".join(tail) or "FFmpeg could not save the video.")\n    log.close()\n    return out\n\n\n# ---------------------------------------------------------------------------\n# A GIF\n# ---------------------------------------------------------------------------\ndef rgba_to_gif_frame(rgba, colors=255):\n    """An RGBA frame as a palette image whose see-through pixels use palette slot 255."""\n    from PIL import Image\n    alpha = rgba.getchannel("A")\n    frame = rgba.convert("RGB").quantize(colors=max(2, min(255, colors)), method=Image.Quantize.FASTOCTREE)\n    frame.paste(255, alpha.point(lambda a: 255 if a < 128 else 0))\n    frame.info["transparency"] = 255\n    return frame\n\n\ndef save_gif(frames, out, durations, loop=0, colors=256):\n    """Save PIL frames as a GIF. Frames may be RGBA (see-through) or RGB. `colors` caps the\n    palette (fewer colours: a smaller, rougher GIF)."""\n    if frames[0].mode == "RGBA":\n        frames = [rgba_to_gif_frame(f, min(colors, 255)) for f in frames]\n        frames[0].save(out, save_all=True, append_images=frames[1:], duration=durations,\n                       loop=loop, transparency=255, disposal=2)\n        return\n    if colors < 256:\n        frames = [f.quantize(colors=colors) for f in frames]\n    frames[0].save(out, save_all=True, append_images=frames[1:], duration=durations,\n                   loop=loop, disposal=2)\n\n\ndef remove_gif(src, out, model_key, background, progress=None, cancel=None):\n    """Remove the background from every frame of a GIF and save the result to out (a .gif).\n    Returns out, or None if cancel() said to stop."""\n    from PIL import Image, ImageSequence\n    gif = Image.open(src)\n    n = getattr(gif, "n_frames", 1)\n    frames, durations = [], []\n    for i, frame in enumerate(ImageSequence.Iterator(gif), 1):\n        if cancel and cancel():\n            return None\n        durations.append(frame.info.get("duration", gif.info.get("duration", 100)) or 100)\n        frames.append(remove_pil(_flatten(frame), model_key, background))\n        if progress:\n            progress(i, n)\n    save_gif(frames, out, durations, loop=gif.info.get("loop", 0))\n    return out\n\n\ndef _flatten(frame):\n    """A GIF frame with its own see-through bits put on white, since the AI model reads RGB."""\n    from PIL import Image\n    rgba = frame.convert("RGBA")\n    base = Image.new("RGBA", rgba.size, (255, 255, 255, 255))\n    return Image.alpha_composite(base, rgba).convert("RGB")\n')

import os
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image

from aio_filedialog import folder_var
history = _aio_undo.history
import json
import aio_paths
import theme
import aio_djinn
aio_pick = _aio_pick
FileBatch = _job_queue.FileBatch
Item = _job_queue.Item
Worker = _job_queue.Worker
spawn = _job_queue.spawn

bgr = _aio_bgremove
BACKGROUNDS = _aio_bgremove.BACKGROUNDS
BACKGROUND_LABELS = _aio_bgremove.BACKGROUND_LABELS
MODEL_CACHE_DIR = _aio_bgremove.MODEL_CACHE_DIR
MODEL_KEYS = _aio_bgremove.MODEL_KEYS
MODEL_LABELS = _aio_bgremove.MODEL_LABELS

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
GIF_EXTS = (".gif",)
VIDEO_EXTS = (".mp4", ".avi", ".mov", ".mkv", ".webm")
ALL_EXTS = IMAGE_EXTS + GIF_EXTS + VIDEO_EXTS
DEFAULT_OUTPUT_DIR = ""   # no default: the user must pick a folder
_SessionCache = bgr._SessionCache  # the Image Editor still creates its own sessions this way


def _unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def remove_image_bg(src_path, out_dir, model_key):
    name = os.path.splitext(os.path.basename(src_path))[0]
    out_path = _unique_path(os.path.join(out_dir, f"{name}_nobg.png"))
    bgr.remove_pil(Image.open(src_path), model_key).save(out_path)
    return out_path


def remove_gif_bg(src_path, out_dir, model_key, background, progress_cb, cancel_check):
    name = os.path.splitext(os.path.basename(src_path))[0]
    out_path = _unique_path(os.path.join(out_dir, f"{name}_nobg.gif"))
    return bgr.remove_gif(src_path, out_path, model_key, background, progress_cb, cancel_check)


def remove_video_bg(src_path, out_dir, model_key, background, progress_cb, cancel_check):
    name = os.path.splitext(os.path.basename(src_path))[0]
    out_path = _unique_path(os.path.join(out_dir, f"{name}_nobg{bgr.video_extension(background)}"))
    return bgr.remove_video(src_path, out_path, model_key, background, progress_cb, cancel_check)


def tidy_model_cache():
    """After a Stop in the middle of a model download: delete the half-downloaded file."""
    try:
        for name in os.listdir(MODEL_CACHE_DIR):
            path = os.path.join(MODEL_CACHE_DIR, name)
            if os.path.isfile(path) and not name.endswith(".onnx"):
                os.remove(path)
    except OSError:
        pass


def open_worker(model):
    """Runs in the helper process: load the model once, then handle file after file."""
    print("STATUS Loading the AI model (the first time it is downloaded)…", flush=True)
    bgr.sessions.get(model)

    def process(path, staging, background="Transparent"):
        ext = os.path.splitext(path)[1].lower()
        fill = BACKGROUNDS.get(background)
        last = {"pct": -1}

        def progress(frame, total):
            pct = int(frame * 100 / total) if total else 0
            if pct != last["pct"]:
                last["pct"] = pct
                print(f"PCT {pct}", flush=True)
                print(f"STATUS frame {frame}/{total or '?'}", flush=True)

        if ext in IMAGE_EXTS:
            print("STATUS Removing the background…", flush=True)
            print("SAVED " + remove_image_bg(path, staging, model), flush=True)
        elif ext in GIF_EXTS:
            result = remove_gif_bg(path, staging, model, fill, progress, lambda: False)
            print("SAVED " + result, flush=True)
        elif ext in VIDEO_EXTS:
            result = remove_video_bg(path, staging, model, fill, progress, lambda: False)
            print("SAVED " + result, flush=True)
        else:
            raise Exception("Unsupported file format.")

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
    state = {"last_out": ""}

    theme.Title(container, "Background Remover", size=13).pack(anchor="w", padx=12, pady=(10, 2))
    theme.Label(
        container,
        text="Drag & drop images, videos or GIFs onto this window, or Add Files, then strip the background with AI. "
             "You can keep adding files while it works.",
        muted=True,
    ).pack(anchor="w", padx=12, pady=(0, 8))

    model_status = theme.Label(
        container, text="Ready. The AI model loads when you start (the first time it is also downloaded).",
        bold=True)
    model_status.configure(fg=theme.ACCENT)
    model_status.pack(anchor="w", padx=12, pady=(0, 8))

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
        text="Drag & drop image(s), video(s) or GIF(s) here\n(or use \u201cAdd Files…\u201d)",
        muted=True, justify="center", bg=queue_list.cget("bg"),
    )

    queue_btns = theme.Frame(main_row)
    queue_btns.pack(fill="x", pady=(4, 0))

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    settings_row = theme.Frame(container)
    settings_row.pack(fill="x", padx=12, pady=(10, 4))

    model_var = tk.StringVar(value=MODEL_LABELS[0])
    theme.Label(settings_row, text="Model:").pack(side="left", padx=(0, 4))
    model_combo = ttk.Combobox(settings_row, textvariable=model_var, values=MODEL_LABELS, state="readonly", width=26)
    model_combo.pack(side="left", padx=(0, 16))

    background_var = tk.StringVar(value=BACKGROUND_LABELS[0])
    theme.Label(settings_row, text="Video / GIF background:").pack(side="left", padx=(0, 4))
    ttk.Combobox(settings_row, textvariable=background_var, values=BACKGROUND_LABELS,
                 state="readonly", width=14).pack(side="left", padx=(0, 6))
    theme.Label(settings_row, text="(Transparent: WebM for videos)", muted=True).pack(side="left")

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
        d = filedialog.askdirectory(title="Choose output folder", initialdir=out_dir_var.get() or os.path.expanduser("~"))
        if d:
            out_dir_var.set(d)

    def open_out_dir():
        d = out_dir_var.get().strip() or state["last_out"]
        if not d:
            status.config(text="Pick a save folder first.", fg=theme.DANGER)
            return
        try:
            if not os.path.isdir(d):
                return
            if os.name == "nt":
                os.startfile(d)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as e:
            status.config(text=str(e), fg=theme.DANGER)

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
    # The queue. Every file is handled by a helper process, so Stop can end it
    # on the spot and delete the half-made picture or video.
    # ------------------------------------------------------------------
    def settings():
        return {"model": MODEL_KEYS[model_var.get()],
                "background": background_var.get(),
                "out_dir": out_dir_var.get().strip() or state["last_out"]}

    batch = _AppBatch(
        "bg_remover",
        setup_of=lambda i: {"model": i.opts["model"]},
        job_of=lambda i: {"path": i.path, "background": i.opts.get("background", "Transparent")},
        out_dir_of=lambda i: i.opts["out_dir"],
        after_kill=tidy_model_cache,
    )

    def add_paths(paths):
        added = 0
        have = {os.path.normcase(i.path) for i in batch.items}
        for p in paths:
            if not p or not os.path.isfile(p) or not p.lower().endswith(ALL_EXTS):
                continue
            if os.path.normcase(p) in have:
                continue
            # While it is running, new files use the settings as they are right now.
            batch.add(Item(p, opts=settings() if batch.active else None))
            added += 1
        if added:
            note = " They will be done in turn." if batch.active else ""
            status.config(text=f"{added} file(s) added. {len(batch.items)} in queue.{note}", fg=theme.ACCENT)
        return added

    def add_files():
        paths = filedialog.askopenfilenames(
            title="Add image(s)/video(s)/GIF(s)",
            filetypes=[
                ("Media files", " ".join(f"*{e}" for e in ALL_EXTS)),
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
    aio_pick.folder_button(queue_btns, root, ALL_EXTS, add_paths, what="images, videos and GIFs")
    theme.Button(queue_btns, "Remove Selected", command=remove_selected).pack(side="left", padx=3)
    theme.Button(queue_btns, "Clear", command=clear_queue).pack(side="left", padx=3)

    def run_all():
        if not batch.items:
            status.config(text="Add at least one image, video or GIF to the queue first.", fg=theme.DANGER)
            return
        out_dir = out_dir_var.get().strip()
        if not out_dir:
            chosen = filedialog.askdirectory(title="Choose where to save the results", initialdir=os.path.expanduser("~"))
            if not chosen:
                status.config(text="Pick a save folder first - nothing was processed.", fg=theme.DANGER)
                return
            out_dir_var.set(chosen)
            out_dir = chosen
        if not os.path.isdir(out_dir):
            status.config(text=f"Folder does not exist: {out_dir}", fg=theme.DANGER)
            return
        if not bgr.available():
            status.config(
                text=bgr.MISSING_MESSAGE,
                fg=theme.DANGER,
            )
            return
        state["last_out"] = out_dir
        now = settings()
        for item in batch.items:
            if item.opts is None:
                item.opts = now
        batch.start()

    def stop_all():
        batch.stop()
        status.config(text="Stopped. The unfinished file was deleted.", fg=theme.FG_MUTED)

    run_btn = theme.Button(action_row, "Remove Background", command=run_all, kind="primary")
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

    # ------------------------------------------------------------------
    # Drag & drop, via the tkinterdnd2 package (same approach as the
    # AI Upscaler tool).
    # ------------------------------------------------------------------
    def _parse_dropped(data):
        try:
            return list(root.tk.splitlist(data))
        except Exception:
            return [p.strip("{}") for p in data.split()]

    def _on_drop(event):
        try:
            paths = _parse_dropped(event.data)
            if any(os.path.isfile(p) and not p.lower().endswith(tuple(ALL_EXTS)) for p in paths):
                from tkinter import messagebox
                messagebox.showinfo("Not added", "Some files are not a type this app opens.", parent=container)
            media, _ = theme.expand_drop(paths, exts=tuple(ALL_EXTS))
            if not add_paths(media):
                status.config(text="Nothing new to add \u2014 drop image, video or GIF files.", fg=theme.DANGER)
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
        except Exception as e:
            status.config(text=f"Drag & drop unavailable: {type(e).__name__}: {e}. \u201cAdd Files…\u201d still works.", fg=theme.DANGER)

    root.after(200, _enable_file_drop)

    # Files sent here from other tools ("Send to...").
    container.receive_paths = lambda paths: root.after(350, lambda: add_paths(paths))
    def put_items(items):
        batch.items[:] = items
        batch.shown = None

    history(queue_btns, lambda: list(batch.items), put_items)

    stop_page = aio_paths.watch_inputs("Background Remover", container,
                                       lambda: [i.path for i in batch.items],
                                       add_paths, batch.close)
    return container, stop_page


def receive(page, paths):
    accepted = ('.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif', '.mp4', '.avi', '.mov', '.mkv', '.webm')
    good = [p for p in paths if os.path.isfile(p) and p.lower().endswith(accepted)]
    if len(good) < len(paths):
        from tkinter import messagebox
        messagebox.showinfo("Not added", "Some files are not a type this app opens.", parent=page)
    if good:
        page.receive_paths(good)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--serve":
        _serve(json.loads(sys.argv[2]))
