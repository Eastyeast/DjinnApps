"""YouTube to MP3: save the audio of YouTube videos or playlists as MP3 (yt-dlp + FFmpeg).

Only YouTube links are accepted. The audio is downloaded from the internet when you click
Add to Queue, and saved as MP3 in the folder you choose.
"""
import json
import os
import queue as _queue
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse

APP_FILE = os.path.abspath(__file__)

QUALITIES = ("128 kbps", "192 kbps", "256 kbps", "320 kbps")
BROWSERS = ("None", "Firefox")


def is_youtube(url):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in ("youtube.com", "youtu.be"))


def parse_urls(text):
    """Every http(s) link in the box, in order, without duplicates."""
    seen, urls = set(), []
    for url in re.findall(r"https?://[^\s<>\"']+", text):
        url = url.rstrip(".,);]")
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def _files_from(info):
    """Final file paths out of yt-dlp's result (playlists included)."""
    if not info:
        return []
    if info.get("entries"):
        return [f for e in info["entries"] if e for f in _files_from(e)]
    paths = [d.get("filepath") for d in info.get("requested_downloads") or []] or [info.get("filepath")]
    return [p for p in paths if p and os.path.exists(p)]


def explain(exc):
    """A short, readable version of a yt-dlp error."""
    text = str(exc).strip()
    msg = text.splitlines()[-1] if text else repr(exc)
    msg = re.sub(r"^(ERROR:\s*)?(\[[^\]]+\]\s*[\w-]*:?\s*)?", "", msg) or msg
    low = msg.lower()
    if "sign in" in low or "not a bot" in low:
        msg += " (try Login cookies: Firefox, while logged into YouTube there)"
    elif "ffmpeg" in low or "ffprobe" in low:
        msg += " (FFmpeg wasn't found)"
    return msg


def download(url, out_dir, kbps, playlist, cover, cookies, on_progress, on_stage, on_file=None, cache=None):
    """Save one link as MP3(s). Returns the saved file paths."""
    import yt_dlp
    name = "%(title)s.%(ext)s"
    template = os.path.join(out_dir, "%(playlist_title|)s", name) if playlist \
        else os.path.join(out_dir, name)
    post = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": str(kbps)},
            {"key": "FFmpegMetadata", "add_metadata": True}]
    if cover:
        post.insert(0, {"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})
        post.append({"key": "EmbedThumbnail"})

    def hook(d):
        if d.get("status") != "downloading":
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if not total:
            return
        info = d.get("info_dict") or {}
        count = info.get("n_entries") or 1
        index = (info.get("playlist_index") or 1) - 1
        on_progress((index + min(1.0, (d.get("downloaded_bytes") or 0) / total)) / count,
                    index + 1, count)

    def stage(d):
        if d.get("postprocessor") == "MoveFiles":
            path = (d.get("info_dict") or {}).get("filepath")
            if d.get("status") == "finished" and on_file and path and os.path.exists(path):
                on_file(path)
            return
        if d.get("status") == "started":
            on_stage({"FFmpegExtractAudio": "Converting to MP3…",
                      "EmbedThumbnail": "Adding cover art…"}.get(d.get("postprocessor"), "Finishing…"))

    opts = {"format": "bestaudio/best", "outtmpl": template, "noplaylist": not playlist, "noprogress": True,
            "quiet": True, "no_warnings": True, "overwrites": False, "writethumbnail": cover,
            "postprocessors": post, "progress_hooks": [hook], "postprocessor_hooks": [stage],
            "no_color": True}
    if cache:
        opts["cachedir"] = cache          # yt-dlp's small cache stays inside this app's own folder
    try:
        import ffmpeg_locate
        opts["ffmpeg_location"] = ffmpeg_locate.get_ffmpeg()
    except Exception:
        try:
            import imageio_ffmpeg
            opts["ffmpeg_location"] = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            pass
    if cookies:
        opts["cookiesfrombrowser"] = (cookies.lower(),)
    with yt_dlp.YoutubeDL(opts) as ydl:
        return _files_from(ydl.extract_info(url, download=True))


def run_job(spec):
    """Runs in the job's own process. Prints lines the app understands: PCT, STATUS, FILE, ERROR."""
    download(spec["url"], spec["staging"], spec["kbps"], spec["playlist"], spec["cover"], spec["cookies"],
             lambda f, i, c: print(f"PCT {f * 100:.1f}", flush=True),
             lambda text: print("STATUS " + text, flush=True),
             lambda path: print("FILE " + path, flush=True),
             cache=spec.get("cache"))


def _child_main():
    def stop(*_):
        os._exit(130)      # stopped: end now. Finished tracks were already handed over.
    signal.signal(signal.SIGTERM, stop)
    try:
        run_job(json.loads(sys.argv[2]))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        print("ERROR " + explain(exc).replace("\n", " "), flush=True)
        return 1
    return 0


# Jobs run as `python app.py --job ...`. This must come before anything from Djinn Bin is imported.
if __name__ == "__main__":
    sys.exit(_child_main() if sys.argv[1:2] == ["--job"] and len(sys.argv) > 2 else 2)


import tkinter as tk
from tkinter import filedialog, ttk

import aio_djinn
import aio_paths
import theme
from aio_filedialog import folder_var
from aio_paths import FILES_ROOT, tool_dir

TOOL = "YouTube to MP3"


# ---------------------------------------------------------------------------
# The job queue. Every job runs in a child process of its own, so Stop is
# instant and nothing keeps running when the app is left. The screen never
# waits for a job: the job's output is read by a helper thread (which never
# touches Tk) and picked up by the screen's own timer.
# ---------------------------------------------------------------------------
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
GRACE = 1.0   # seconds a stopped job gets to close itself before it is ended for good


def unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def python_exe():
    """The Python that runs jobs. On Windows, python.exe (not pythonw.exe) so output can be read."""
    exe = sys.executable
    if os.name == "nt" and exe.lower().endswith("pythonw.exe"):
        alt = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.isfile(alt):
            return alt
    return exe


def child_env(extra=None):
    """The job gets the same packages this app sees, including the ones Djinn Bin added for it."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env.update(extra or {})
    return env


def start_child(args, env):
    kw = {"start_new_session": True} if os.name != "nt" else {"creationflags": NO_WINDOW}
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", bufsize=1, env=env, **kw)


def end_child(proc, hard=False):
    """Ask a child (and everything it started) to stop; hard=True ends it for good. Never waits."""
    if proc is None:
        return
    try:
        if os.name == "nt":
            if proc.poll() is None:   # taskkill /T takes the helpers it started along
                subprocess.Popen(["taskkill", "/F", "/T", "/PID", str(proc.pid)], creationflags=NO_WINDOW,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.killpg(proc.pid, signal.SIGKILL if hard else signal.SIGTERM)
    except OSError:
        pass


class JobQueue:
    """Runs jobs one at a time. Buttons: Add to Queue, Stop, Clear List, Send to."""

    def __init__(self, root, page, box, status, bar, row, on_add, extra_env=None):
        self.root, self.page, self.box, self.status, self.bar = root, page, box, status, bar
        self.row, self.extra_env = row, extra_env or (lambda: {})
        self.jobs, self.current, self.counter = [], None, 0
        self.inbox = _queue.Queue()
        self.alive, self.dirty, self.saved = True, True, []
        self.send = aio_djinn.send_button(row, self.files)
        self.send.pack(side="right", padx=(8, 0))
        self.clear_btn = theme.Button(row, "Clear List", self.ask_clear)
        self.clear_btn.pack(side="right", padx=(8, 0))
        self.stop_btn = theme.Button(row, "Stop", self.stop, kind="danger", state="disabled")
        self.stop_btn.pack(side="right", padx=(8, 0))
        self.add_btn = theme.Button(row, "Add to Queue", on_add, kind="primary")
        self.add_btn.pack(side="right", padx=(8, 0))
        self.tick = root.after(100, self._poll)

    # ---- adding and starting --------------------------------------------------------------
    def add(self, label, out_dir, make_spec):
        self.counter += 1
        job = {"id": self.counter, "label": label, "out": out_dir, "make": make_spec, "state": "waiting",
               "pct": 0.0, "text": "", "note": "", "error": "", "files": [], "staging": None,
               "proc": None, "stopped": False, "kill_at": None, "reader": None}
        self.jobs.append(job)
        self.dirty = True
        self._next()

    def _next(self):
        if self.current is not None or not self.alive:
            return
        job = next((j for j in self.jobs if j["state"] == "waiting"), None)
        if job is None:
            return
        try:
            os.makedirs(job["out"], exist_ok=True)
            # a folder of its own for this job, in the same place the files will end up
            job["staging"] = os.path.join(job["out"], f".djinn_{os.getpid()}_{job['id']}_{random.randrange(10**8):08d}")
            os.makedirs(job["staging"])
            spec = job["make"](job)
            job["proc"] = start_child([python_exe(), APP_FILE, "--job", json.dumps(spec)], child_env(self.extra_env()))
        except Exception as exc:  # noqa: BLE001
            job["state"], job["error"] = "failed", f"Can't start: {exc}"
            self._drop_staging(job)
            self.dirty = True
            self._next()
            return
        job["state"] = "running"
        self.current = job
        job["reader"] = threading.Thread(target=self._read, args=(job, job["proc"]), daemon=True)
        job["reader"].start()
        self.bar.config(value=0)
        self.dirty = True

    def _read(self, job, proc):  # helper thread: never touches Tk
        try:
            for line in proc.stdout:
                self.inbox.put((job["id"], line.rstrip("\r\n")))
        except Exception:
            pass
        self.inbox.put((job["id"], None))

    # ---- what the jobs tell us (screen's thread) ---------------------------------------------
    def _poll(self):
        if not self.alive:
            return
        try:
            while True:
                jid, line = self.inbox.get_nowait()
                job = self.current
                if job is None or job["id"] != jid:
                    continue                     # a job that is no longer current: ignore it
                if line is None:
                    self._finish(job)
                else:
                    self._line(job, line)
        except _queue.Empty:
            pass
        job = self.current
        if job is not None and job["kill_at"] and time.time() >= job["kill_at"]:
            job["kill_at"] = None
            end_child(job["proc"], hard=True)
        if self.dirty:
            self._draw()
        self.tick = self.root.after(100, self._poll)

    def _line(self, job, line):
        word, _, rest = line.partition(" ")
        if word == "PCT":
            try:
                job["pct"] = max(0.0, min(100.0, float(rest)))
                self.bar.config(value=job["pct"])
            except ValueError:
                pass
        elif word == "STATUS":
            job["text"] = rest
        elif word == "NOTE":
            job["note"] = rest.strip()
        elif word == "ERROR":
            job["error"] = rest
        elif word == "FILE":
            self._keep_file(job, rest)
        else:
            job["tail"] = (job.get("tail", []) + [line])[-4:]
        self.dirty = True

    def _keep_file(self, job, path):
        """A finished file: give it its real name, in the folder the person chose."""
        try:
            real, stage = os.path.realpath(path), os.path.realpath(job["staging"])
            if os.path.commonpath([real, stage]) != stage or not os.path.isfile(real):
                return
            dest = unique_path(os.path.join(job["out"], os.path.relpath(real, stage)))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                os.replace(real, dest)
            except OSError:
                shutil.move(real, dest)
            job["files"].append(dest)
            self.saved.append(dest)
        except OSError as exc:
            job["error"] = f"Couldn't save the file: {exc}"

    def _finish(self, job):
        proc = job["proc"]
        code = proc.poll()
        if code is None:
            end_child(proc, hard=True)
            try:
                code = proc.wait(timeout=2)
            except Exception:
                code = -9
        if job["stopped"] or code != 0:
            end_child(proc, hard=True)        # anything it left behind
        if job["stopped"]:
            job["state"] = "stopped"
        elif code == 0 and job["files"]:
            job["state"] = "done"
        else:
            job["state"] = "failed"
            if not job["error"]:
                tail = [t for t in job.get("tail", []) if t.strip()]
                job["error"] = tail[-1][:160] if tail else (
                    "Nothing was saved." if code == 0 else f"The job stopped unexpectedly (code {code}).")
        self._drop_staging(job)
        self.current = None
        self.bar.config(value=0)
        if job["state"] == "done":
            self.status.success(f"Saved {len(job['files'])} file(s) to {job['out']}")
        elif job["state"] == "failed":
            self.status.error(job["error"])
        else:
            self.status.set("Stopped.", "muted")
        self.dirty = True
        self._next()

    @staticmethod
    def _drop_staging(job):
        """Remove this job's own working folder, and nothing else."""
        if job.get("staging"):
            shutil.rmtree(job["staging"], ignore_errors=True)

    # ---- Stop, Clear, Send ----------------------------------------------------------------------
    def stop(self):
        """Stops the running job and takes everything still waiting out of the queue."""
        for job in self.jobs:
            if job["state"] == "waiting":
                job["state"] = "stopped"
        job = self.current
        if job is not None and not job["stopped"]:
            job["stopped"] = True
            job["kill_at"] = time.time() + GRACE
            end_child(job["proc"])
            self.status.set("Stopping…", "muted")
        self.dirty = True
        self._draw()

    def ask_clear(self):
        finished = [j for j in self.jobs if j["state"] in ("done", "failed", "stopped")]
        if not finished:
            self.status.set("Nothing to clear. Finished jobs show here.", "muted")
            return
        self._clear_finished()

    def _clear_finished(self):
        self.jobs = [j for j in self.jobs if j["state"] in ("waiting", "running")]
        self.dirty = True
        self._draw()

    def files(self):
        return [p for p in self.saved if os.path.isfile(p)]

    def busy(self):
        return self.current is not None or any(j["state"] == "waiting" for j in self.jobs)

    # ---- the list on screen -------------------------------------------------------------------
    def _line_text(self, job):
        s, name = job["state"], job["label"]
        if s == "waiting":
            return f"…   waiting   {name}"
        if s == "running":
            extra = f"  {job['text']}" if job["text"] else ""
            return f"▶   {job['pct']:.0f}%   {name}{extra}"
        if s == "done":
            saved = ", ".join(os.path.basename(f) for f in job["files"][:3])
            more = f" (+{len(job['files']) - 3} more)" if len(job["files"]) > 3 else ""
            note = f"   {job['note']}" if job["note"] else ""
            return f"✔   saved   {name}  →  {saved}{more}{note}"
        if s == "failed":
            return f"✖   failed   {name}: {job['error']}"
        return f"■   stopped   {name}" + (f"  (kept {len(job['files'])} finished)" if job["files"] else "")

    def _draw(self):
        self.dirty = False
        top = self.box.yview()[0]
        self.box.delete(0, "end")
        for job in self.jobs:
            self.box.insert("end", self._line_text(job))
        self.box.yview_moveto(top)
        self.stop_btn.config(state="normal" if self.busy() else "disabled")

    # ---- leaving ------------------------------------------------------------------------------------
    def close(self):
        """Leaving the app: end the running job, remove its working folder, leave nothing running."""
        self.alive = False
        try:
            self.root.after_cancel(self.tick)
        except Exception:
            pass
        job = self.current
        if job is not None:
            proc = job["proc"]
            end_child(proc)
            try:
                proc.wait(timeout=GRACE)
            except Exception:
                pass
            end_child(proc, hard=True)
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
            if job["reader"] is not None:
                job["reader"].join(timeout=1.0)
            self._drop_staging(job)
            self.current = None



def build(parent, root):
    frame = theme.Frame(parent)
    default = str(tool_dir(TOOL, "Output"))
    folder = folder_var(default)
    quality = tk.StringVar(value="320 kbps")
    browser = tk.StringVar(value="None")
    whole_playlist = tk.BooleanVar(value=False)
    cover_art = tk.BooleanVar(value=True)

    def row():  # rows stack upward from the bottom so none get cut off
        r = theme.Frame(frame)
        r.pack(side="bottom", fill="x", padx=14, pady=5)
        return r

    actions, bar, save, checks, options = row(), row(), row(), row(), row()
    notice = theme.Label(
        frame, text="YouTube downloads aren’t working right now. YouTube thinks we’re a robot. Rude.",
        fg=theme.WARNING, wraplength=760, justify="left",
    )
    notice.pack(anchor="w", padx=14, pady=(10, 3))
    frame.bind("<Configure>", lambda event: notice.config(wraplength=max(100, event.width - 32)), add="+")
    theme.Label(frame, "Paste YouTube links, one per line (videos, music, or playlists).",
                muted=True).pack(anchor="w", padx=14, pady=(0, 6))
    middle = theme.Frame(frame)
    middle.pack(fill="both", expand=True, padx=14)
    # autoseparators=False: Clear, Paste and Add each become ONE Undo step
    links = theme.Text(middle, height=5, wrap="none", undo=True, autoseparators=False)
    aio_paths.remember_text("YouTube to MP3", "links", links)
    links.pack(fill="both", expand=True)
    results = theme.Listbox(middle, height=5)
    results.pack(fill="both", expand=True, pady=(8, 0))
    status = theme.StatusLine(actions)

    def current_text():
        return links.get("1.0", "end-1c")

    def as_one_step(change):
        links.edit_separator()
        change()
        links.edit_separator()

    def undo_redo(action):
        try:
            action()
        except tk.TclError:
            pass  # nothing left to undo or redo

    def add_text(text):
        lead = "" if not current_text().strip() else "\n"
        as_one_step(lambda: links.insert("end", lead + text.strip()))

    def paste():
        try:
            text = root.clipboard_get()
        except tk.TclError:
            status.warning("The clipboard has no text.")
            return
        add_text(text)
        status.clear()

    def clear():  # Undo brings the links back
        if not current_text():
            return
        as_one_step(lambda: links.delete("1.0", "end"))
        status.clear()

    def typed(event):
        if event.keysym in ("space", "Return"):  # a new Undo step at each word or line
            links.edit_separator()

    links.bind("<KeyRelease>", typed)

    theme.Button(options, "Paste", command=paste).pack(side="left", padx=(0, 8))
    theme.Button(options, "Clear", command=clear).pack(side="left", padx=(0, 8))
    theme.Button(options, "Undo", command=lambda: undo_redo(links.edit_undo)).pack(side="left", padx=(0, 8))
    theme.Button(options, "Redo", command=lambda: undo_redo(links.edit_redo)).pack(side="left", padx=(0, 16))
    theme.Label(options, "Quality").pack(side="left", padx=(0, 6))
    ttk.Combobox(options, textvariable=quality, values=QUALITIES, state="readonly",
                 width=9).pack(side="left", padx=(0, 16))
    theme.Label(options, "Login cookies from").pack(side="left", padx=(0, 6))
    ttk.Combobox(options, textvariable=browser, values=BROWSERS, state="readonly",
                 width=9).pack(side="left")
    theme.Checkbutton(checks, text="Download whole playlist", variable=whole_playlist).pack(
        side="left", padx=(0, 16))
    theme.Checkbutton(checks, text="Embed cover art", variable=cover_art).pack(side="left")

    progress = theme.Progressbar(bar, maximum=100, value=0)
    progress.pack(fill="x")

    def browse():
        folder.set(filedialog.askdirectory(initialdir=folder.get()) or folder.get())

    def open_folder():
        try:
            os.makedirs(folder.get(), exist_ok=True)
            if os.name == "nt":
                os.startfile(folder.get())
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", folder.get()])
        except OSError as exc:
            status.error(str(exc))

    theme.Label(save, "Save to:").pack(side="left", padx=(0, 8))
    for label, command in (("Open Folder", open_folder),
                           ("Browse…", browse)):
        theme.Button(save, label, command=command).pack(side="right", padx=(8, 0))
    theme.Entry(save, textvariable=folder).pack(side="left", fill="x", expand=True)

    cache_dir = str(aio_paths.temp_dir(TOOL))

    def add():
        urls = parse_urls(current_text())
        bad = [u for u in urls if not is_youtube(u)]
        if bad:
            status.warning(f"Only YouTube links work here: {bad[0][:60]}")
            return
        if not urls:
            status.warning("Paste at least one YouTube link.")
            return
        out_dir = folder.get().strip() or default
        opts = {"kbps": int(quality.get().split()[0]), "playlist": whole_playlist.get(),
                "cover": cover_art.get(),
                "cookies": browser.get() if browser.get() != "None" else None, "cache": cache_dir}
        for url in urls:
            queue.add(url, out_dir, lambda job, url=url, o=opts: dict(o, url=url, staging=job["staging"]))
        as_one_step(lambda: links.delete("1.0", "end"))   # Undo brings the links back
        status.info(f"{len(urls)} added to the queue.")

    queue = JobQueue(root, frame, results, status, progress, actions, add)
    status.pack(side="left")

    def dropped(items):
        """A YouTube link dragged in from a browser is added to the list."""
        good = [u for i in items for u in parse_urls(i) if is_youtube(u)]
        if not good:
            status.warning("Drop a YouTube link here.")
            return
        add_text("\n".join(good))
        status.clear()

    theme.enable_drop(root, [frame], dropped, text=True)
    return frame, queue.close
