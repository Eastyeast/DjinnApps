"""Audio Denoiser - bulk speech noise reduction using DeepFilterNet.

Drop this file in the project's `tools` folder. It uses the free
`deep-filter` program (a neural-network speech enhancer) which is downloaded
automatically the first time you press Start (about 36 MB) into
Files/Audio Denoiser/DeepFilter next to the rest of the app.

Inputs are never modified. Results are always written as .wav files.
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
_job_queue = _bundled('job_queue', '"""Shared download queue for the link tools.\n\nEvery job runs as its own process and writes into its own hidden ".partial-" folder.\nFinished files are moved out; Stop kills the process tree and deletes the folder.\n"""\nimport glob, importlib, json, os, shutil, signal, subprocess, sys, tempfile, threading, time\nimport theme\n\nfrom aio_paths import AIO_ROOT as _HUB\nAIO_ROOT = str(_HUB)\n\n\ndef kill_tree(proc):\n    """Kill a process and everything it started (FFmpeg, Chromium...), right now."""\n    if os.name == "nt":\n        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)\n        return\n    children = {}\n    for stat in glob.glob("/proc/[0-9]*/stat"):\n        try:\n            with open(stat) as f:\n                ppid = int(f.read().rsplit(")", 1)[1].split()[1])\n            children.setdefault(ppid, []).append(int(stat.split("/")[2]))\n        except (OSError, ValueError, IndexError):\n            pass\n    pids = [proc.pid]\n    for pid in pids:  # grows as descendants are found\n        pids += children.get(pid, [])\n    for pid in pids:\n        try:\n            os.kill(pid, signal.SIGKILL)\n        except OSError:\n            pass\n\n\ndef child_command(tool, **params):\n    """Command that runs Tools/<tool>.py\'s run_job(**params) in a separate process."""\n    return [sys.executable, "-u", "-m", "job_queue", tool, json.dumps(params)]\n\n\ndef _unique(path):\n    base, ext = os.path.splitext(path)\n    n = 2\n    while os.path.exists(path):\n        path, n = f"{base} ({n}){ext}", n + 1\n    return path\n\n\ndef move_file(path, root, out_dir):\n    dest = _unique(os.path.join(out_dir, os.path.relpath(path, root)))\n    os.makedirs(os.path.dirname(dest), exist_ok=True)\n    shutil.move(path, dest)\n    return dest\n\n\ndef _remux(path):\n    """Tidy up a recording that was cut off, if FFmpeg can. Otherwise leave it as is."""\n    try:\n        ffmpeg = ffmpeg_locate.get_ffmpeg()\n    except Exception:\n        ffmpeg = shutil.which("ffmpeg")\n    if not ffmpeg or not path.lower().endswith(".mp4"):\n        return\n    fixed = path[:-4] + ".fixing.mp4"\n    run = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", path, "-c", "copy", fixed],\n                         capture_output=True)\n    if run.returncode == 0:\n        os.replace(fixed, path)\n    elif os.path.exists(fixed):\n        os.remove(fixed)\n\n\ndef collect(staging, out_dir, salvage=False):\n    saved = []\n    for folder, _dirs, names in os.walk(staging):\n        for name in names:\n            path = os.path.join(folder, name)\n            if name.endswith(".ytdl") or "-Frag" in name or not os.path.getsize(path):\n                continue\n            if name.endswith(".part"):\n                if not salvage:\n                    continue\n                os.replace(path, path[:-5])\n                path = path[:-5]\n            if salvage:\n                _remux(path)\n            saved.append(move_file(path, staging, out_dir))\n    return saved\n\n\nclass Job:\n    def __init__(self, label, out_dir, prepare, direct=False):\n        self.label, self.out_dir, self.prepare, self.direct = label, out_dir, prepare, direct\n        self.state, self.info, self.pct = "waiting", "", None\n        self.stop, self.proc, self.live, self.staging = None, None, False, None\n        self.saved, self.note = [], ""\n\n    def popen(self, cmd, **kw):\n        if os.name == "nt":\n            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW\n        kw.setdefault("env", dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p)))\n        self.proc = subprocess.Popen(cmd, cwd=AIO_ROOT, stdout=subprocess.PIPE, text=True,\n                                     errors="replace", start_new_session=os.name != "nt", **kw)\n        if self.stop:\n            kill_tree(self.proc)\n        return self.proc\n\n    def run(self, cmd, timeout=90):\n        """A quick lookup that Stop can still interrupt. Returns (code, out, err)."""\n        proc = self.popen(cmd, stderr=subprocess.PIPE)\n        try:\n            out, err = proc.communicate(timeout=timeout)\n        except subprocess.TimeoutExpired:\n            kill_tree(proc)\n            raise RuntimeError("the site took too long to answer")\n        return proc.returncode, out, err\n\n    def work(self, explain):\n        tail = []\n        try:\n            os.makedirs(self.out_dir, exist_ok=True)\n            self.staging = tempfile.mkdtemp(prefix=".partial-", dir=None if self.direct else self.out_dir)\n            cmd, self.note, self.live = self.prepare(self)\n            if self.stop:\n                return\n            proc = self.popen(cmd, stderr=subprocess.STDOUT)\n            for line in proc.stdout:\n                line = line.strip()\n                if line.startswith("PCT "):\n                    try:\n                        self.pct = float(line[4:].strip().rstrip("%"))\n                    except ValueError:\n                        pass\n                elif line.startswith("STATUS "):\n                    self.info = line[7:]\n                elif line.startswith("NOTE "):\n                    self.note = line[5:]\n                elif line.startswith("SAVED "):\n                    if not line[6:].startswith(self.staging):\n                        self.saved.append(line[6:])\n                elif line:\n                    tail = (tail + [line])[-30:]\n            proc.wait()\n            keep = self.stop == "keep"\n            if keep or (not self.stop and proc.returncode == 0):\n                self.saved += collect(self.staging, self.out_dir, salvage=keep)\n            if not self.stop and (proc.returncode or not self.saved):\n                raise RuntimeError("\\n".join(tail) or "nothing was saved")\n            self.state = "done" if self.saved else "stopped"\n        except Exception as exc:\n            if not self.stop:\n                self.state, self.info = "failed", explain(str(exc))\n        finally:\n            if self.staging:\n                shutil.rmtree(self.staging, ignore_errors=True)\n            if self.stop:\n                self.state = "done" if self.saved else "stopped"\n\n    def line(self):\n        if self.state == "done":\n            if len(self.saved) > 6:\n                return f"✓ {len(self.saved)} files: {self.label[:60]}{self.note}"\n            names = ", ".join(os.path.basename(p) for p in self.saved)\n            return f"✓ {names}{self.note}"\n        if self.state == "failed":\n            return f"✗ {self.label[:50]} — {self.info}"\n        if self.state == "running":\n            pct = f"  {self.pct:.0f}%" if self.pct is not None and not self.live else ""\n            return f"▶ {self.label}{pct}"\n        return ("■ stopped: " if self.state == "stopped" else "⏳ waiting: ") + self.label\n\n\nclass JobQueue:\n    def __init__(self, root, frame, listbox, status, progress, actions, add_text, on_add,\n                 explain=lambda text: (text.splitlines() or ["failed"])[-1][:200], keep=False,\n                 send_skip=None):\n        self.root, self.frame, self.list = root, frame, listbox\n        self.status, self.progress, self.explain = status, progress, explain\n        self.jobs, self.current, self.thread, self.paused, self.shown = [], None, None, False, []\n        theme.Button(actions, add_text, command=on_add, kind="primary").pack(side="right")\n        self.stop_btn = theme.Button(actions, "Stop", command=self.stop, kind="danger")\n        self.stop_btn.pack(side="right", padx=(0, 8))\n        self.keep_btn = None\n        if keep:\n            self.keep_btn = theme.Button(actions, "Stop & Keep", command=lambda: self.stop("keep"))\n            self.keep_btn.pack(side="right", padx=(0, 8))\n        self.resume_btn = theme.Button(actions, "Resume", command=self.resume)\n        self.resume_btn.pack(side="right", padx=(0, 8))\n        theme.Button(actions, "Remove", command=self.remove).pack(side="right", padx=(0, 8))\n        aio_sendto.send_button(actions, self._send_paths, text="Send to…",\n                               skip=send_skip).pack(side="right", padx=(0, 8))\n        self._tick()\n\n    def add(self, label, out_dir, prepare, direct=False):\n        self.jobs.append(Job(label, out_dir, prepare, direct))\n        self.paused = False\n\n    def stop(self, how="drop"):\n        job = self.current\n        if not job or job.state != "running" or job.stop:\n            return\n        self.paused = True  # waiting items stay put until Resume\n        job.stop = how\n        if job.proc and job.proc.poll() is None:\n            if how == "drop":\n                kill_tree(job.proc)\n            else:  # let yt-dlp and FFmpeg close the recording\n                job.proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)\n\n    def resume(self):\n        self.paused = False\n\n    def _send_paths(self):\n        """The files of the selected jobs, or of every finished job when none is selected."""\n        picked = [self.jobs[i] for i in self.list.curselection() if i < len(self.jobs)]\n        return [p for job in (picked or self.jobs) for p in job.saved]\n\n    def remove(self):\n        for i in sorted(self.list.curselection(), reverse=True):\n            if i < len(self.jobs) and self.jobs[i].state != "running":\n                del self.jobs[i]\n\n    def clear_finished(self):\n        self.jobs = [j for j in self.jobs if j.state == "running"]\n\n    def close(self):\n        """Leaving the tool: keep a live recording, otherwise stop and delete."""\n        self.paused = True\n        job = self.current\n        if job and job.state == "running":\n            self.stop("keep" if job.live is True else "drop")\n            self.thread.join(timeout=60)  # let it save or delete before the app goes\n\n    def _tick(self):\n        if not self.frame.winfo_exists():\n            return\n        busy = self.thread is not None and self.thread.is_alive()\n        if not busy and not self.paused:\n            job = next((j for j in self.jobs if j.state == "waiting"), None)\n            if job:\n                job.state, self.current = "running", job\n                self.thread = threading.Thread(target=job.work, args=(self.explain,), daemon=True)\n                self.thread.start()\n                busy = True\n        lines = [(j.line(), j.state == "failed") for j in self.jobs]\n        if lines != self.shown:\n            picked = self.list.curselection()\n            self.list.delete(0, "end")\n            for text, bad in lines:\n                self.list.insert("end", text)\n                self.list.itemconfig("end", fg=theme.DANGER if bad else theme.FG)\n            for i in picked:\n                self.list.selection_set(i)\n            self.shown = lines\n        job = self.current\n        waiting = sum(j.state == "waiting" for j in self.jobs)\n        self.progress.configure(value=(job.pct or 0) if busy else 0)\n        if busy:\n            text = "Stopping…" if job.stop else job.info or "Working…"\n            if job.live is True and not job.stop and job.staging:\n                size = sum(os.path.getsize(p) for p in glob.glob(\n                    os.path.join(glob.escape(job.staging), "*")) if os.path.isfile(p))\n                text = f"Recording: {size / 1e6:.1f} MB"\n            self.status.info(f"{text}  ({waiting} waiting)")\n        elif job:\n            self.current = None\n            if self.paused and waiting:\n                self.status.warning(f"Stopped. {waiting} waiting: press Resume.")\n            else:\n                self.status.info("Queue finished." if job.state != "stopped" else "Stopped.")\n        self.stop_btn.config(state="normal" if busy else "disabled")\n        self.resume_btn.config(state="normal" if self.paused and waiting else "disabled")\n        if self.keep_btn:\n            self.keep_btn.config(state="normal" if busy and job.live else "disabled")\n        self.root.after(300, self._tick)\n\n\ndef spawn(cmd, stdin=None):\n    """Start a helper process in its own group so kill_tree can end it and everything under it."""\n    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")\n    # the helper must find the same modules the hub does (theme.py, aio_paths, ...)\n    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)\n    kw = {}\n    if os.name == "nt":\n        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW\n    else:\n        kw["start_new_session"] = True\n    return subprocess.Popen(cmd, cwd=AIO_ROOT, stdin=stdin, stdout=subprocess.PIPE,\n                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",\n                            errors="replace", env=env, **kw)\n\n\ndef rmtree(path):\n    """Delete a folder, retrying briefly in case a just-killed process still holds a file."""\n    for _ in range(30):\n        shutil.rmtree(path, ignore_errors=True)\n        if not os.path.exists(path):\n            return\n        time.sleep(0.1)\n\n\nclass Worker:\n    """One helper process that handles file after file, so a model loads only once.\n\n    Stop kills it on the spot. The next file then starts a fresh one."""\n\n    def __init__(self, tool, setup, key):\n        self.key = key\n        self.proc = spawn([sys.executable, "-u", "-m", "job_queue", "--serve", tool,\n                           json.dumps(setup)], stdin=subprocess.PIPE)\n\n    def send(self, job):\n        self.proc.stdin.write(json.dumps(job) + "\\n")\n        self.proc.stdin.flush()\n\n    def kill(self):\n        kill_tree(self.proc)\n        for pipe in (self.proc.stdin, self.proc.stdout):\n            try:\n                pipe.close()\n            except Exception:\n                pass\n\n    def close(self):\n        """Nothing left to do: let it finish and exit by itself."""\n        try:\n            self.proc.stdin.close()\n        except Exception:\n            pass\n\n\nclass Item:\n    """One file in a FileBatch."""\n\n    def __init__(self, path, **extra):\n        self.path = path\n        self.opts = None          # this file\'s settings, fixed when it is started (or added during a run)\n        self.state = "queued"     # queued, running, done, failed, stopped\n        self.info, self.pct, self.saved, self.stopping, self.note = "", None, [], False, ""\n        self.__dict__.update(extra)\n\n\nclass FileBatch:\n    """A queue of files for the tools that process files one by one.\n\n    Files can be added at any time, even while it runs. Each file is handled by a helper\n    process (see Worker) that writes into a hidden ".partial-" folder; only finished files\n    are moved out. Stop kills the helper at once and deletes that folder, so a file that\n    was cut off never appears. Files that were already finished stay.\n\n    The tool module needs open_worker(**setup) -> process(**job), which runs in the helper\n    and prints PCT / STATUS / NOTE / SAVED lines, like the link tools\' run_job.\n    """\n\n    SYMBOLS = {"queued": "⏳", "running": "▶", "done": "✓", "failed": "✗", "stopped": "■"}\n\n    def __init__(self, tool, setup_of, job_of, out_dir_of, place=None, skip=None,\n                 on_line=None, after_kill=None, explain=None):\n        self.tool, self.setup_of, self.job_of, self.out_dir_of = tool, setup_of, job_of, out_dir_of\n        self.place, self.skip, self.on_line, self.after_kill = place, skip, on_line, after_kill\n        self.explain = explain or (lambda text: (text.splitlines() or ["failed"])[-1][:200])\n        self.items, self.current, self.thread, self.worker = [], None, None, None\n        self.paused, self.ran, self.shown = True, False, None\n\n    # -- controls (called from the Tk thread) -------------------------------------------\n    @property\n    def active(self):\n        return not self.paused\n\n    def busy(self):\n        return self.thread is not None and self.thread.is_alive()\n\n    def add(self, item):\n        self.items.append(item)\n\n    def start(self):\n        for item in self.items:\n            if item.state == "stopped":\n                item.state, item.info, item.pct, item.stopping = "queued", "", None, False\n        self.paused, self.ran = False, True\n\n    def stop(self):\n        """Kill the current file\'s helper right now and throw its unfinished output away."""\n        self.paused = True\n        item = self.current\n        if item is not None and item.state == "running" and not item.stopping:\n            item.stopping = True\n            if self.worker:\n                self.worker.kill()\n\n    def remove(self, indexes):\n        for i in sorted(indexes, reverse=True):\n            if i < len(self.items) and self.items[i].state != "running":\n                del self.items[i]\n\n    def clear(self):\n        self.items = [i for i in self.items if i.state == "running"]\n\n    def close(self):\n        """Leaving the tool or closing the hub: stop, delete the half-made file, free the helper."""\n        self.paused = True\n        self.stop()\n        if self.thread is not None:\n            self.thread.join(timeout=10)\n        if self.worker:\n            self.worker.kill()\n            self.worker = None\n\n    # -- the work, on its own thread ------------------------------------------------------\n    def _work(self, item):\n        staging, produced, result, tail, fatal, created, out_dir = None, [], None, [], False, False, None\n        try:\n            reason = self.skip(item) if self.skip else None\n            if reason:\n                item.info, result = reason, "SKIP"\n                return\n            out_dir = self.out_dir_of(item)\n            created = not os.path.isdir(out_dir)\n            os.makedirs(out_dir, exist_ok=True)\n            staging = tempfile.mkdtemp(prefix=".partial-", dir=out_dir)\n            setup = self.setup_of(item)\n            key = json.dumps(setup, sort_keys=True)\n            if self.worker and (self.worker.key != key or self.worker.proc.poll() is not None):\n                self.worker.kill()\n                self.worker = None\n            if item.stopping:\n                return\n            if self.worker is None:\n                item.info = "Loading…"\n                self.worker = Worker(self.tool, setup, key)\n                if item.stopping:\n                    self.worker.kill()\n            worker = self.worker\n            try:\n                worker.send(dict(self.job_of(item), staging=staging))\n            except OSError:\n                return\n            for line in worker.proc.stdout:\n                line = line.rstrip("\\r\\n")\n                if line == "READY":\n                    item.info = "Working…"\n                elif line.startswith("PCT "):\n                    try:\n                        item.pct = float(line[4:].strip().rstrip("%"))\n                    except ValueError:\n                        pass\n                elif line.startswith("STATUS "):\n                    item.info = line[7:]\n                elif line.startswith("NOTE "):\n                    item.note = line[5:]\n                elif line.startswith("SAVED "):\n                    produced.append(line[6:])\n                elif line == "DONE":\n                    result = "DONE"\n                    break\n                elif line.startswith("FAIL ") or line.startswith("FATAL "):\n                    result, fatal = "FAIL", line.startswith("FATAL ")\n                    tail = [line.split(" ", 1)[1]]\n                    break\n                elif not (self.on_line and self.on_line(item, line)) and line:\n                    tail = (tail + [line])[-30:]\n            if result == "DONE":\n                for path in produced:  # finished: keep it, even if Stop was pressed just now\n                    item.saved.append(self.place(item, path) if self.place else move_file(\n                        path, os.path.dirname(path), out_dir))\n            elif fatal:  # it could not even set itself up\n                self.worker.kill()\n                self.worker = None\n            elif result is None and not item.stopping:\n                self.worker.kill()   # it died on its own\n                self.worker = None\n                tail = tail or ["the helper process stopped unexpectedly"]\n        except Exception as exc:\n            if not item.stopping:\n                result, tail = "FAIL", [str(exc)]\n        finally:\n            if staging:\n                rmtree(staging)\n            if created and out_dir:\n                try:\n                    os.rmdir(out_dir)  # a folder we made just for this file, and nothing came of it\n                except OSError:\n                    pass\n            if item.stopping:\n                self.worker = None\n                if self.after_kill:\n                    try:\n                        self.after_kill()\n                    except Exception:\n                        pass\n                item.state = "done" if item.saved else "stopped"\n            elif result in ("DONE", "SKIP"):\n                item.state = "done"\n                if result == "DONE":\n                    item.info = item.note\n            else:\n                item.state = "failed"\n                item.info = self.explain("\\n".join(tail) or "nothing was saved")\n\n    # -- the Tk side ---------------------------------------------------------------------\n    def label(self, item):\n        name = os.path.basename(item.path)\n        if item.state == "done":\n            made = ", ".join(os.path.basename(p) for p in item.saved)\n            return f"✓ {name}" + (f" → {made}" if made else "") + (f"  ({item.info})" if item.info else "")\n        if item.state == "failed":\n            return f"✗ {name} — {item.info}"\n        if item.state == "running":\n            pct = f"  {item.pct:.0f}%" if item.pct is not None else ""\n            return f"▶ {name}{pct}" + (f"  {item.info}" if item.info else "")\n        if item.state == "stopped":\n            return f"■ stopped: {name}"\n        return f"⏳ {name}"\n\n    def counts(self):\n        n = {s: 0 for s in self.SYMBOLS}\n        for item in self.items:\n            n[item.state] += 1\n        return n\n\n    def status(self):\n        """(text, kind) for the tool\'s status line."""\n        n, item = self.counts(), self.current\n        waiting = n["queued"] + n["stopped"]\n        if self.busy() and item is not None:\n            if item.stopping:\n                return "Stopping…", "info"\n            where = n["done"] + n["failed"] + 1\n            text = f"File {where} of {where + n[\'queued\']}: {os.path.basename(item.path)}"\n            return text + (f" — {item.info}" if item.info else ""), "info"\n        if self.paused and waiting and self.ran:\n            return f"Stopped. {waiting} waiting: press Start to carry on.", "warning"\n        if self.ran and not waiting:\n            parts = [f"{n[\'done\']} done"] + ([f"{n[\'failed\']} failed"] if n["failed"] else [])\n            return "Finished: " + ", ".join(parts) + ".", "warning" if n["failed"] else "success"\n        return "", "muted"\n\n    def progress(self):\n        n = self.counts()\n        total = len(self.items) - n["stopped"]\n        if not total or not self.busy():\n            return 0\n        part = (self.current.pct or 0) / 100 if self.current else 0\n        return (n["done"] + n["failed"] + part) / total * 100\n\n    def attach(self, root, frame, listbox, set_status, set_progress, on_idle=None):\n        """Run the queue from the Tk loop: start the next file, redraw the list, update the status."""\n        theme_fg, theme_bad = theme.FG, theme.DANGER\n\n        def tick():\n            if not frame.winfo_exists():\n                return\n            if not self.busy() and not self.paused:\n                item = next((i for i in self.items if i.state == "queued" and i.opts is not None), None)\n                if item:\n                    item.state, self.current = "running", item\n                    self.thread = threading.Thread(target=self._work, args=(item,), daemon=True)\n                    self.thread.start()\n                else:  # nothing left to do\n                    self.paused = True\n                    if self.worker:\n                        self.worker.close()\n                        self.worker = None\n            lines = [(self.label(i), i.state == "failed") for i in self.items]\n            if lines != self.shown:\n                picked = listbox.curselection()\n                listbox.delete(0, "end")\n                for text, bad in lines:\n                    listbox.insert("end", text)\n                    listbox.itemconfig("end", fg=theme_bad if bad else theme_fg)\n                for i in picked:\n                    listbox.selection_set(i)\n                self.shown = lines\n            text, kind = self.status()\n            if text:\n                set_status(text, kind)\n            set_progress(self.progress())\n            if on_idle:\n                on_idle(self.busy())\n            root.after(200, tick)\n\n        tick()\n\n\ndef _serve(tool, setup):\n    """The helper process behind Worker: set up once, then handle one file per input line."""\n    module = importlib.import_module(f"tools.{tool}")\n    explain = getattr(module, "explain", str)\n    try:\n        process = module.open_worker(**setup)\n    except Exception as exc:\n        print("FATAL " + explain(exc), flush=True)\n        sys.exit(1)\n    print("READY", flush=True)\n    for line in sys.stdin:\n        if not line.strip():\n            continue\n        try:\n            process(**json.loads(line))\n            print("DONE", flush=True)\n        except Exception as exc:\n            print("FAIL " + " ".join(explain(exc).split()), flush=True)\n\n\nif __name__ == "__main__":  # the child process for one job\n    if sys.argv[1] == "--serve":\n        _serve(sys.argv[2], json.loads(sys.argv[3]))\n        sys.exit(0)\n    tool, params = sys.argv[1], json.loads(sys.argv[2])\n    module = importlib.import_module(f"tools.{tool}")\n    try:\n        module.run_job(**params)\n    except Exception as exc:\n        explain = getattr(module, "explain", str)\n        print(explain(exc), flush=True)\n        sys.exit(1)\n')

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import urllib.request
import wave
from tkinter import filedialog

import numpy as np

from aio_filedialog import folder_var
history = _aio_undo.history
import json
import aio_paths
import theme
from aio_paths import AIO_ROOT
import aio_djinn
FileBatch = _job_queue.FileBatch
Item = _job_queue.Item
Worker = _job_queue.Worker
spawn = _job_queue.spawn

APP_ROOT = str(AIO_ROOT)
TOOL_DIR = os.path.join(APP_ROOT, "Files", "Audio Denoiser")  # everything this tool stores lives here
DF_DIR = os.path.join(TOOL_DIR, "DeepFilter")
OUT_DIR = os.path.join(TOOL_DIR, "Denoised Audio")  # default output folder
_OLD_DF_DIR = os.path.join(APP_ROOT, "Files", "DeepFilter")  # earlier location
FFMPEG_DIRS = [
    os.path.join(APP_ROOT, "Files", "FFmpeg"),
    os.path.join(APP_ROOT, "Files", "FFmpeg", "bin"),
]

_REL = "https://github.com/Rikorose/DeepFilterNet/releases/download/v0.5.6/"
_BINARIES = {
    ("linux", "x86_64"): ("deep-filter", "deep-filter-0.5.6-x86_64-unknown-linux-musl"),
    ("linux", "amd64"): ("deep-filter", "deep-filter-0.5.6-x86_64-unknown-linux-musl"),
    ("windows", "amd64"): ("deep-filter.exe", "deep-filter-0.5.6-x86_64-pc-windows-msvc.exe"),
    ("windows", "x86_64"): ("deep-filter.exe", "deep-filter-0.5.6-x86_64-pc-windows-msvc.exe"),
    ("darwin", "arm64"): ("deep-filter", "deep-filter-0.5.6-aarch64-apple-darwin"),
    ("darwin", "x86_64"): ("deep-filter", "deep-filter-0.5.6-x86_64-apple-darwin"),
}

AUDIO_EXTS = (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wma")
TAIL_PAD_S = 0.4  # silence appended while processing (model lags a little), trimmed afterwards
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------------------
# Audio helpers
# ---------------------------------------------------------------------------
def _find_ffmpeg():
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for d in FFMPEG_DIRS:
        p = os.path.join(d, exe)
        if os.path.isfile(p):
            return p
    return shutil.which("ffmpeg") or ffmpeg_locate.get_ffmpeg()


def read_wav(path):
    """Read a 16-bit PCM wav as mono int16. Raises wave.Error / ValueError otherwise."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("not 16-bit PCM")
        rate, ch = w.getframerate(), w.getnchannels()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").copy()
    if ch > 1:
        data = data.reshape(-1, ch).astype(np.float32).mean(axis=1).astype(np.int16)
    return data, rate


def write_wav(path, data, rate):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.astype("<i2").tobytes())


def load_audio(path, tmp):
    """Return (mono int16 samples, rate) for any supported file."""
    if path.lower().endswith(".wav"):
        try:
            return read_wav(path)
        except Exception:
            pass  # 24-bit / float / odd wav -> fall through to ffmpeg
    ff = _find_ffmpeg()
    if not ff:
        raise RuntimeError("Needs ffmpeg to read this file (only 16-bit .wav works without it)")
    conv = os.path.join(tmp, "converted.wav")
    r = subprocess.run(
        [ff, "-y", "-i", path, "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", conv],
        capture_output=True, text=True, creationflags=NO_WINDOW,
    )
    if r.returncode != 0 or not os.path.exists(conv):
        raise RuntimeError("ffmpeg could not read this file")
    return read_wav(conv)


# ---------------------------------------------------------------------------
# deep-filter binary
# ---------------------------------------------------------------------------
def _binary_spec():
    return _BINARIES.get((platform.system().lower(), platform.machine().lower()))


def binary_path():
    _migrate_old_dirs()
    spec = _binary_spec()
    return os.path.join(DF_DIR, spec[0]) if spec else None


def _migrate_old_dirs():
    """Move the old Files/DeepFilter and Files/Denoised Audio folders into the new layout."""
    for old, new in ((_OLD_DF_DIR, DF_DIR),
                     (os.path.join(APP_ROOT, "Files", "Denoised Audio"), OUT_DIR)):
        try:
            if os.path.isdir(old) and not os.path.exists(new):
                os.makedirs(os.path.dirname(new), exist_ok=True)
                shutil.move(old, new)
        except Exception:
            pass


def ensure_binary(progress=None):
    _migrate_old_dirs()
    spec = _binary_spec()
    if not spec:
        raise RuntimeError(
            f"No automatic deep-filter build for {platform.system()} {platform.machine()}. "
            f"Download one from github.com/Rikorose/DeepFilterNet/releases/tag/v0.5.6 "
            f"and save it in {DF_DIR}"
        )
    dest = os.path.join(DF_DIR, spec[0])
    if os.path.isfile(dest):
        return dest
    os.makedirs(DF_DIR, exist_ok=True)
    tmp_dest = dest + ".part"
    req = urllib.request.Request(_REL + spec[1], headers={"User-Agent": "AIO-Hub"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(tmp_dest, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            out.write(chunk)
            got += len(chunk)
            if progress and total:
                progress(got / total)
    os.replace(tmp_dest, dest)
    if os.name != "nt":
        os.chmod(dest, 0o755)
    return dest


class Cancelled(Exception):
    pass


def denoise_samples(binary, data, rate, atten, post_filter, passes, tmp, proc_holder, cancel):
    pad = np.zeros(int(rate * TAIL_PAD_S), dtype=np.int16)
    cur = np.concatenate([data, pad])
    for k in range(passes):
        if cancel.is_set():
            raise Cancelled()
        inp = os.path.join(tmp, f"in{k}.wav")
        outdir = os.path.join(tmp, f"out{k}")
        write_wav(inp, cur, rate)
        cmd = [binary, "-D", "-a", str(atten), "-o", outdir, inp]
        if post_filter:
            cmd.insert(1, "--pf")
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=NO_WINDOW,
        )
        proc_holder[0] = proc
        _, err = proc.communicate()
        proc_holder[0] = None
        if cancel.is_set():
            raise Cancelled()
        res = os.path.join(outdir, f"in{k}.wav")
        if proc.returncode != 0 or not os.path.exists(res):
            raise RuntimeError((err or "").strip()[-300:] or "deep-filter failed")
        cur, _ = read_wav(res)
    out = cur[: len(data)]
    if len(out) < len(data):
        out = np.concatenate([out, np.zeros(len(data) - len(out), dtype=np.int16)])
    return out


# ---------------------------------------------------------------------------
# The helper process: one per run, so the program loads once and Stop can kill it
# ---------------------------------------------------------------------------
def tidy_download():
    """After a Stop in the middle of the deep-filter download: delete the half-downloaded file."""
    try:
        for name in os.listdir(DF_DIR):
            if name.endswith(".part"):
                os.remove(os.path.join(DF_DIR, name))
    except OSError:
        pass


def open_worker():
    binary = binary_path() if (binary_path() and os.path.isfile(binary_path())) else None
    if binary is None:
        print("STATUS Downloading deep-filter (about 36 MB)…", flush=True)
        binary = ensure_binary(lambda f: print(f"PCT {f * 100:.0f}", flush=True))

    def process(src, atten, pf, passes, staging):
        print("PCT 0", flush=True)
        print("STATUS Denoising…", flush=True)
        with tempfile.TemporaryDirectory(dir=staging) as tmp:
            data, rate = load_audio(src, tmp)
            out = denoise_samples(binary, data, rate, atten, pf, passes, tmp, [None], threading.Event())
        dest = os.path.join(staging, os.path.splitext(os.path.basename(src))[0] + ".wav")
        write_wav(dest, out, rate)
        print("SAVED " + dest, flush=True)

    return process


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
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
    try:
        import sounddevice as sd
    except Exception:
        sd = None

    frame = theme.Frame(parent)

    state = {"alive": True}

    outdir_var = folder_var(OUT_DIR)
    atten_var = tk.IntVar(value=100)
    pf_var = tk.BooleanVar(value=True)
    passes_var = tk.IntVar(value=1)
    redo_var = tk.BooleanVar(value=False)

    # ---- header -----------------------------------------------------------
    head = theme.Frame(frame)
    head.pack(fill="x", padx=20, pady=(12, 4))
    theme.Title(head, "◆ AUDIO DENOISER", size=14, neon=True).pack(anchor="w")
    theme.Label(
        head,
        text="Removes background noise from speech with a neural network (DeepFilterNet). "
             "Originals are never changed. You can keep adding files while it works.",
        muted=True, size=9, wraplength=820, justify="left",
    ).pack(anchor="w", pady=(2, 0))

    # ---- bottom bar (pinned first so it is never cut off) -------------------
    bottom = theme.Panel(frame)
    bottom.pack(side="bottom", fill="x")
    status = theme.StatusLine(bottom)
    status.pack(anchor="w", padx=14, pady=(8, 2))
    progress = theme.Progressbar(bottom, maximum=100)
    progress.pack(fill="x", padx=14, pady=(0, 6))
    btn_row = theme.Panel(bottom)
    btn_row.pack(fill="x", padx=14, pady=(0, 10))
    start_btn = theme.Button(btn_row, "Start", kind="info")
    start_btn.pack(side="left")
    cancel_btn = theme.Button(btn_row, "Stop", kind="danger", state="disabled")
    cancel_btn.pack(side="left", padx=8)
    stop_audio_btn = theme.Button(btn_row, "■ Stop sound")
    play_b_btn = theme.Button(btn_row, "▶ Denoised")
    play_a_btn = theme.Button(btn_row, "▶ Original")
    send_btn = _send_button(
        btn_row, lambda: [r for r in (result_of(i.path) for i in batch.items) if r], text="Send to…")
    send_btn.pack(side="right", padx=6)
    if sd is not None:
        stop_audio_btn.pack(side="right")
        play_b_btn.pack(side="right", padx=6)
        play_a_btn.pack(side="right")

    # ---- options ----------------------------------------------------------
    opts = theme.Frame(frame)
    opts.pack(side="bottom", fill="x", padx=20, pady=(6, 8))

    row1 = theme.Frame(opts)
    row1.pack(fill="x", pady=(0, 6))
    theme.Label(row1, text="Save to:").pack(side="left")
    theme.Entry(row1, textvariable=outdir_var).pack(side="left", fill="x", expand=True, padx=8)
    theme.Button(
        row1, "Browse…",
        command=lambda: outdir_var.set(filedialog.askdirectory(parent=root) or outdir_var.get()),
    ).pack(side="left", padx=2)

    def open_out():
        d = outdir_var.get().strip() or OUT_DIR
        os.makedirs(d, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(d)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as e:
            status.error(f"Could not open folder: {e}")

    theme.Button(row1, "Open Folder", command=open_out).pack(side="left", padx=2)
    theme.Label(
        opts, size=8, muted=True,
        text="Default is Files/Audio Denoiser/Denoised Audio inside the app. "
             "Leave blank to save into a \"denoised\" folder next to each original.",
    ).pack(anchor="w", pady=(0, 6))

    row2 = theme.Frame(opts)
    row2.pack(fill="x")
    atten_label = theme.Label(row2, text="Max reduction: 100 dB (no limit)", size=9)
    atten_label.pack(side="left")

    def _atten_changed(_v=None):
        v = atten_var.get()
        atten_label.config(text=f"Max reduction: {v} dB" + (" (no limit)" if v >= 100 else ""))

    theme.Scale(
        row2, from_=10, to=100, orient="horizontal", variable=atten_var,
        showvalue=False, length=180, command=_atten_changed,
    ).pack(side="left", padx=(8, 18))
    theme.Checkbutton(row2, text="Post-filter", variable=pf_var).pack(side="left", padx=(0, 14))
    theme.Label(row2, text="Passes:", size=9).pack(side="left")
    theme.Spinbox(row2, from_=1, to=3, width=3, textvariable=passes_var).pack(side="left", padx=(6, 14))
    theme.Checkbutton(row2, text="Overwrite existing", variable=redo_var).pack(side="left")
    theme.Label(
        opts, size=8, muted=True,
        text="Voice sounds thin or robotic? Lower the max reduction to 20-30 dB. "
             "More than 1 pass can remove stubborn chatter but may sound processed.",
        wraplength=820, justify="left",
    ).pack(anchor="w", pady=(4, 0))

    # ---- file list --------------------------------------------------------
    mid = theme.Frame(frame)
    mid.pack(fill="both", expand=True, padx=20, pady=(8, 0))
    list_btns = theme.Frame(mid)
    list_btns.pack(fill="x", pady=(0, 6))
    listbox_wrap = theme.Frame(mid)
    listbox_wrap.pack(fill="both", expand=True)
    lb = theme.Listbox(listbox_wrap, selectmode="extended", activestyle="none",
                       exportselection=False, font=(theme.FONT_FAMILY, 10))
    sb = tk.Scrollbar(listbox_wrap, orient="vertical", command=lb.yview,
                      bg=theme.BG_PANEL, troughcolor=theme.BG, activebackground=theme.ACCENT)
    lb.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    lb.pack(side="left", fill="both", expand=True)

    # ---- the queue. Every file is denoised by a helper process, so Stop can end it
    #      on the spot and delete the half-made .wav. -------------------------
    def settings():
        try:
            passes = max(1, min(3, int(passes_var.get())))
        except Exception:
            passes = 1
        return {"atten": atten_var.get(), "pf": pf_var.get(), "passes": passes,
                "redo": redo_var.get(), "out": outdir_var.get().strip() or None}

    def plan_dest(item):
        """Choose this file's unique destination .wav, from the settings it was started with."""
        stem = os.path.splitext(os.path.basename(item.path))[0]
        folder = item.opts["out"] or os.path.join(os.path.dirname(item.path), "denoised")
        dest = os.path.join(folder, stem + ".wav")
        if os.path.abspath(dest) == os.path.abspath(item.path):
            dest = os.path.join(folder, stem + "_denoised.wav")
        used = {os.path.normcase(i.dest) for i in batch.items if i is not item and getattr(i, "dest", None)}
        used |= {os.path.normcase(i.path) for i in batch.items}  # never write over an input
        base, n = dest[:-4], 2
        while os.path.normcase(dest) in used or (item.opts["out"] and item.opts["redo"] and os.path.exists(dest)):
            dest = f"{base}_{n}.wav"
            n += 1
        item.dest = dest

    def assign(item, opts):
        item.opts = opts
        plan_dest(item)

    def skip(item):
        if os.path.exists(item.dest) and not item.opts["redo"]:
            return "skipped, already done"
        return None

    def place(item, staged):
        os.makedirs(os.path.dirname(item.dest), exist_ok=True)
        os.replace(staged, item.dest)
        return item.dest

    batch = _AppBatch(
        "audio_denoiser",
        setup_of=lambda i: {},
        job_of=lambda i: {"src": i.path, "atten": i.opts["atten"], "pf": i.opts["pf"],
                          "passes": i.opts["passes"]},
        out_dir_of=lambda i: os.path.dirname(i.dest),
        place=place, skip=skip, after_kill=tidy_download,
    )

    def result_of(path):
        for item in batch.items:
            if item.path == path and item.state == "done":
                dest = item.saved[0] if item.saved else item.dest
                return dest if os.path.exists(dest) else None
        return None

    def last_result():
        for item in reversed(batch.items):
            r = result_of(item.path)
            if r:
                return r
        return None

    def count_text():
        n = len(batch.items)
        status.set(f"{n} file{'s' if n != 1 else ''} queued." if n else "Add some audio files to begin.", "muted")

    def add_paths_list(paths):
        added = 0
        have = {i.path for i in batch.items}
        for p in paths:
            p = os.path.abspath(p)
            if p in have or not p.lower().endswith(('.wav', '.mp3', '.flac', '.ogg', '.m4a', '.aac', '.opus', '.wma')):
                continue
            item = Item(p)
            if batch.active:  # while it runs, new files use the settings as they are right now
                assign(item, settings())
            batch.add(item)
            have.add(p)
            added += 1
        return added

    def add_files():
        paths = filedialog.askopenfilenames(
            parent=root, title="Choose audio files",
            filetypes=[("Audio", " ".join("*" + e for e in AUDIO_EXTS)),],
        )
        add_paths_list(paths)
        count_text()

    def add_folder():
        d = filedialog.askdirectory(parent=root, title="Choose a folder of audio files")
        if not d:
            return
        found = []
        for r, dirs, names in os.walk(d):
            dirs[:] = [x for x in dirs if x.lower() != "denoised"]
            for n in sorted(names):
                if n.lower().endswith(AUDIO_EXTS):
                    found.append(os.path.abspath(os.path.join(r, n)))
        add_paths_list(sorted(found))
        if not found:
            status.warning("No audio files found in that folder.")
        else:
            count_text()

    def remove_selected():
        batch.remove(lb.curselection())
        batch.shown = None
        count_text()

    def clear_all():
        batch.clear()
        batch.shown = None
        count_text()

    theme.Button(list_btns, "Add Files…", command=add_files).pack(side="left", padx=3)
    theme.Button(list_btns, "Add Folder…", command=add_folder).pack(side="left", padx=3)
    theme.Button(list_btns, "Remove Selected", command=remove_selected).pack(side="left", padx=3)
    theme.Button(list_btns, "Clear", command=clear_all).pack(side="left", padx=3)

    def start():
        if not batch.items:
            status.warning("Add some audio files first.")
            return
        out_override = outdir_var.get().strip() or None
        if out_override:
            try:
                os.makedirs(out_override, exist_ok=True)
            except Exception as e:
                status.error(f"Can't use that output folder: {e}")
                return
        now = settings()
        for item in batch.items:
            if item.opts is None:
                assign(item, now)
        batch.start()

    def do_stop():
        batch.stop()
        status.warning("Stopped. The unfinished file was deleted.")

    def on_tick(busy):
        start_btn.config(state="disabled" if busy else "normal")
        cancel_btn.config(state="normal" if busy else "disabled")

    batch.attach(root, frame, lb, lambda text, kind: status.set(text, kind),
                 lambda v: progress.configure(value=v), on_tick)

    # ---- A/B playback -----------------------------------------------------
    def selected_source():
        s = lb.curselection()
        if s and s[0] < len(batch.items):
            return batch.items[s[0]].path
        # Nothing highlighted: use the only file, else the most recently denoised one.
        if len(batch.items) == 1:
            return batch.items[0].path
        done = [i.path for i in batch.items if result_of(i.path)]
        return done[-1] if done else None

    def play(which):
        src = selected_source()
        if not src:
            status.warning("Select a file in the list first.")
            return
        try:
            with tempfile.TemporaryDirectory() as tmp:
                if which == "A":
                    data, rate = load_audio(src, tmp)
                else:
                    dest = result_of(src)
                    if not dest:
                        status.warning("That file hasn't been denoised yet.")
                        return
                    data, rate = read_wav(dest)
            sd.stop()
            sd.play(data, rate)
            status.info(("Original: " if which == "A" else "Denoised: ") + os.path.basename(src))
        except Exception as e:
            status.error(f"Playback failed: {e}")

    def stop_audio():
        try:
            sd.stop()
        except Exception:
            pass

    start_btn.config(command=start)
    cancel_btn.config(command=do_stop)
    play_a_btn.config(command=lambda: play("A"))
    play_b_btn.config(command=lambda: play("B"))
    stop_audio_btn.config(command=stop_audio)

    def cleanup():
        state["alive"] = False
        batch.close()
        if sd is not None:
            stop_audio()

    def on_drop(paths):
        if any(os.path.isfile(p) and not p.lower().endswith(tuple(AUDIO_EXTS)) for p in paths):
            from tkinter import messagebox
            messagebox.showinfo("Not added", "Some files are not a type this app opens.", parent=frame)
        found, _ = theme.expand_drop(paths, exts=AUDIO_EXTS, skip_dirs=("denoised",))
        if not found:
            status.warning("Nothing dropped was an audio file.")
            return
        added = add_paths_list(found)
        status.info(f"Added {added} file{'s' if added != 1 else ''} from drop.")

    theme.enable_drop(root, [frame], on_drop, highlight=frame)

    count_text()
    # Files sent here from other tools ("Send to...").
    frame.receive_paths = lambda paths: root.after(350, lambda: on_drop(paths))
    def put_items(items):
        batch.items[:] = items
        batch.shown = None
        count_text()

    history(list_btns, lambda: list(batch.items), put_items)

    stop_page = aio_paths.watch_inputs("Audio Denoiser", frame,
                                       lambda: [i.path for i in batch.items],
                                       add_paths_list, cleanup)
    return frame, stop_page


def receive(page, paths):
    accepted = ('.wav', '.mp3', '.flac', '.ogg', '.m4a', '.aac', '.opus', '.wma')
    good = [p for p in paths if os.path.isfile(p) and p.lower().endswith(accepted)]
    if len(good) < len(paths):
        from tkinter import messagebox
        messagebox.showinfo("Not added", "Some files are not a type this app opens.", parent=page)
    if good:
        page.receive_paths(good)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--serve":
        _serve(json.loads(sys.argv[2]))
