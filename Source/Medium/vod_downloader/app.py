"""Kick & Twitch Downloader: save Kick and Twitch VODs and clips, and record a Kick stream
from its very beginning while it's still live (yt-dlp + FFmpeg)."""
import importlib.util, json, os, queue, re, shutil, signal, subprocess, sys, tempfile, threading, time, uuid
import tkinter as tk
import urllib.parse
from tkinter import filedialog, ttk
import aio_djinn
import aio_paths
import theme
from aio_filedialog import folder_var

TOOL = "VOD Downloader"
_WINDOWS = os.name == "nt"

QUALITIES = {
    "Best": "bv*+ba/b",
    "1080p": "bv*[height<=1080]+ba/b[height<=1080]/b",
    "720p": "bv*[height<=720]+ba/b[height<=720]/b",
    "480p": "bv*[height<=480]+ba/b[height<=480]/b",
    "360p": "bv*[height<=360]+ba/b[height<=360]/b",
    "Audio only (MP3)": "ba/b",
}
BROWSERS = ("None", "Firefox")
UUID = r"[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}"
NEEDS_CURL = ("Kick needs a package that comes with this app. Remove the app in Djinn Bin "
              "and add it again.")


def parse_urls(text):
    seen, urls = set(), []
    for url in re.findall(r"https?://[^\s<>\"']+|(?:www\.)?(?:kick\.com|twitch\.tv)/\S+", text):
        url = url.rstrip(".,);]")
        if not url.startswith("http"):
            url = "https://" + url
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def classify(url):
    """('kick'|'twitch', 'channel'|'vod'|'clip', channel slug or None), or None."""
    parts = urllib.parse.urlparse(url)
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    path = [p for p in parts.path.split("/") if p]
    if host == "kick.com" and path:
        if "clip=" in parts.query or (len(path) >= 3 and path[1] == "clips"):
            return "kick", "clip", path[0]
        if len(path) >= 3 and path[1] == "videos" and re.fullmatch(UUID, path[2]):
            return "kick", "vod", path[0]
        if len(path) == 1:
            return "kick", "channel", path[0].lower()
    if host == "clips.twitch.tv" and path:
        return "twitch", "clip", None
    if host == "twitch.tv" and path:
        if path[0] == "videos" and len(path) > 1:
            return "twitch", "vod", None
        if len(path) >= 3 and path[1] == "clip":
            return "twitch", "clip", path[0]
        if len(path) == 1:
            return "twitch", "channel", path[0].lower()
    return None


def parse_time(text):
    """'1:02:03', '62:03' or '3723' -> seconds; '' -> None. Raises ValueError."""
    text = text.strip()
    if not text:
        return None
    parts = [float(p) for p in text.split(":")]
    if len(parts) > 3 or any(p < 0 for p in parts):
        raise ValueError(text)
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds


def explain(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    errors = [l for l in lines if l.startswith("ERROR")] or lines or ["yt-dlp failed"]
    msg = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*[\w-]*:?\s*)?", "", errors[-1])
    low = msg.lower()
    if "impersonat" in low:
        return NEEDS_CURL
    if "subscription" in low:
        return msg + " (only works if you're subscribed: choose Firefox under Login cookies)"
    if "not live" in low or "offline" in low:
        return "The channel isn't live right now. Paste a VOD link to download a past stream."
    if "ffmpeg" in low:
        return msg + " (FFmpeg wasn't found)"
    return msg[:220]


def ffmpeg_location():
    try:
        import imageio_ffmpeg  # in this app's own packages folder
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def ytdlp(*args):
    # --ignore-config: a yt-dlp settings file elsewhere on the computer must not change anything
    return [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-cache-dir", "--no-warnings", *args]


def child_env():
    """A new Python doesn't know about the app's packages folder, so tell it."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    spec = importlib.util.find_spec("yt_dlp")
    if spec and spec.origin:
        folder = os.path.dirname(os.path.dirname(spec.origin))
        env["PYTHONPATH"] = os.pathsep.join(p for p in (folder, env.get("PYTHONPATH")) if p)
    return env


def popen_kwargs():
    """Each download gets its own process group, so Stop ends FFmpeg too."""
    if _WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {"start_new_session": True}


def kill_tree(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        if _WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()


class Stopped(Exception):
    pass


class Job:
    """One link. It has its own temporary folder and only ever cleans up that one."""

    def __init__(self, url, folder, prepare):
        self.url, self.folder, self.prepare = url, folder, prepare
        self.state, self.info, self.note, self.live = "waiting", "Waiting…", "", False
        self.staging, self.proc, self.files, self.ready = None, None, [], []
        self.stop = threading.Event()

    def _start(self, cmd, stderr):
        if self.stop.is_set():
            raise Stopped
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
                                     text=True, encoding="utf-8", errors="replace", env=child_env(),
                                     **popen_kwargs())
        if self.stop.is_set():
            kill_tree(self.proc)
        return self.proc

    def run(self, cmd):
        out, err = self._start(cmd, subprocess.PIPE).communicate()
        if self.stop.is_set():
            raise Stopped
        return self.proc.returncode, out, err

    def stream(self, cmd):
        """Run a download, following its progress."""
        tail = []
        with self._start(cmd, subprocess.STDOUT) as proc:
            for line in proc.stdout:
                if line.startswith("PCT "):
                    self.info = f"{'Recording' if self.live else 'Downloading'}… {line[4:].strip()}"
                elif line.strip():
                    tail = (tail + [line])[-20:]
        return proc.returncode, "".join(tail)

    def halt(self):
        self.stop.set()
        kill_tree(self.proc)

    def work(self, events):
        """Runs off the screen's thread. The screen's thread does the final rename."""
        error = None
        try:
            os.makedirs(self.folder, exist_ok=True)
            self.staging = tempfile.mkdtemp(prefix=".vod-", dir=self.folder)
            cmd, self.note, self.live = self.prepare(self)
            code, output = self.stream(cmd)
            if code != 0 and not self.stop.is_set():
                error = output
            elif not self.stop.is_set():
                self.ready = [e.path for e in os.scandir(self.staging) if e.is_file()
                              and not e.name.endswith((".part", ".ytdl", ".json"))]
                if not self.ready:
                    error = "yt-dlp saved no file"
        except Stopped:
            pass
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
        if self.live and not self.ready:  # stopped, or the connection dropped: keep what arrived
            self.ready = self.salvage()
        events.put((self, error))

    def salvage(self):
        """A stopped live recording is kept: turn what arrived into a normal file."""
        kept = []
        ff = ffmpeg_location()
        for entry in list(os.scandir(self.staging)) if self.staging else []:
            if not entry.name.endswith(".part") or not entry.stat().st_size or not ff:
                continue
            stem = os.path.splitext(entry.name[:-5])[0]
            out = os.path.join(self.staging, stem + (".mp3" if self.audio else ".mp4"))
            codec = ["-vn", "-q:a", "0"] if self.audio else ["-c", "copy", "-movflags", "+faststart"]
            done = subprocess.run([ff, "-y", "-loglevel", "error", "-i", entry.path, *codec, out],
                                  stdin=subprocess.DEVNULL, capture_output=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if done.returncode == 0 and os.path.isfile(out):
                kept.append(out)
        return kept

    audio = False

    def finish(self, error):
        """Screen's thread: move finished files out under names that don't exist yet."""
        stopped = self.stop.is_set()
        for path in self.ready:
            stem, ext = os.path.splitext(os.path.basename(path))
            target, n = os.path.join(self.folder, stem + ext), 2
            while os.path.exists(target):
                target, n = os.path.join(self.folder, f"{stem} ({n}){ext}"), n + 1
            try:
                os.replace(path, target)
                self.files.append(target)
            except OSError as exc:
                error = str(exc)
        # never delete a recording that couldn't be converted or moved
        unsaved = len(self.files) < len(self.ready) or (self.live and not self.files and any(
            e.name.endswith(".part") and e.stat().st_size for e in os.scandir(self.staging or self.folder)))
        if self.staging and not unsaved:
            shutil.rmtree(self.staging, ignore_errors=True)
        if self.files:
            self.state = "done"
            self.info = ("Stopped, saved: " if stopped else "Saved: ") + \
                os.path.basename(self.files[0]) + ("" if stopped else self.note)
        elif stopped:
            self.state, self.info = "stopped", "Stopped."
        else:
            self.state, self.info = "failed", "Failed: " + explain(error or "")
        if unsaved and self.staging:
            self.info += f"  (unfinished recording kept in {os.path.basename(self.staging)})"

    def row(self):
        return f"{self.url}  —  {self.info}"


def find_live_vod(slug, cookies, job):
    """The in-progress VOD of a live Kick channel, or None."""
    args = ytdlp("-J", "--flat-playlist", "--playlist-items", "1:5")
    if cookies:
        args += ["--cookies-from-browser", cookies.lower()]
    code, out, err = job.run(args + [f"https://kick.com/{slug}/videos"])
    if code != 0:
        raise RuntimeError(err)
    for entry in json.loads(out or "{}").get("entries") or []:
        if entry.get("is_live") and entry.get("url"):
            # yt-dlp tucks extra data after a "#"; with it there, the VOD isn't looked
            # up as live and only the part streamed so far would be saved.
            return entry["url"].split("#", 1)[0], entry.get("title") or ""
    return None, ""


def snapshot_info(url, cookies, job):
    """If this VOD's stream is still live, save its details marked as finished and
    return that file's path (else None). yt-dlp then downloads from the start up to
    now and stops, instead of recording from the live point."""
    args = ytdlp("-J", "--no-playlist")
    if cookies:
        args += ["--cookies-from-browser", cookies.lower()]
    code, out, err = job.run(args + [url])
    if code != 0:
        raise RuntimeError(err)
    info = json.loads(out)
    if not info.get("is_live"):
        return None
    info.update(is_live=False, live_status="not_live")
    info.pop("webpage_url", None)  # stops a retry from switching to live recording
    path = os.path.join(tempfile.mkdtemp(dir=job.staging), "job.ytdl")  # cleaned up with the job
    with open(path, "w", encoding="utf-8") as f:
        json.dump(info, f)
    return path


def prepare_job(job, url, quality, cookies, section):
    """(yt-dlp command, note for the finished line, is it a live recording)"""
    site, kind, slug = classify(url)
    target, live, note, info_file = url, False, "", None
    job.audio = quality.startswith("Audio")
    if kind == "channel":
        live, note = True, " (live stream, from when you pressed Download)"
        if site == "kick":
            job.info = f"Looking for {slug}'s live stream…"
            vod, _title = find_live_vod(slug, cookies, job)
            if vod:
                target, note = vod, " (live stream, from the start)"
    elif kind == "vod":
        job.info = "Checking the VOD…"
        info_file = snapshot_info(url, cookies, job)
        if info_file:
            note = " (still live: saved up to when you added it)"
    args = ytdlp("--newline", "--progress", "--no-simulate", "--no-playlist",
                 "--progress-template", "download:PCT %(progress._percent_str)s",
                 "-o", os.path.join(job.staging, "%(uploader,channel|Stream)s - %(title).120B "
                                    "[%(id).12s].%(ext)s"),
                 "-f", QUALITIES[quality])
    if quality.startswith("Audio"):
        args += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
    else:
        args += ["--merge-output-format", "mp4", "--remux-video", "mp4"]  # .mp4 really is MP4
    if live:  # start at the stream's first segment, not the newest one
        # MPEG-TS stays playable even if Stop cuts it off
        args += ["--hls-use-mpegts", "--downloader-args", "ffmpeg_i:-live_start_index 0"]
    elif section and not info_file:
        args += ["--download-sections", section]
    if cookies:
        args += ["--cookies-from-browser", cookies.lower()]
    ff = ffmpeg_location()
    if ff:
        args += ["--ffmpeg-location", ff]
    job.info = "Recording…" if live else "Downloading…"
    return args + (["--load-info-json", info_file] if info_file else [target]), note, live


def build(parent, root):
    frame = theme.Frame(parent)
    default = str(aio_paths.tool_dir(TOOL, "Output"))
    folder = folder_var(default)
    quality = tk.StringVar(value="Best")
    browser = tk.StringVar(value="None")
    trim_from, trim_to = tk.StringVar(), tk.StringVar()

    def row():  # rows stack upward from the bottom so none get cut off
        r = theme.Frame(frame)
        r.pack(side="bottom", fill="x", padx=14, pady=5)
        return r

    actions, bar, save, trim, options = row(), row(), row(), row(), row()
    theme.Label(frame, "Paste Kick or Twitch links, one per line:\n"
                       "•  VODs and clips from Kick or Twitch\n"
                       "•  A VOD that's still live: saves from the start up to now\n"
                       "•  Kick channel link (kick.com/name): records the live stream from the "
                       "start until it ends\n"
                       "•  Twitch channel link (twitch.tv/name): records the live stream from "
                       "now until it ends",
                muted=True, wraplength=760, justify="left").pack(anchor="w", padx=14, pady=(10, 6))
    middle = theme.Frame(frame)
    middle.pack(fill="both", expand=True, padx=14)
    links = theme.Text(middle, height=5, wrap="none")
    links.pack(fill="both", expand=True)
    results = theme.Listbox(middle, height=5)
    results.pack(fill="both", expand=True, pady=(8, 0))

    jobs, events = [], queue.Queue()
    state = {"alive": True, "typing": None}
    hidden = set()  # finished rows removed by Clear
    past, future = [], []

    def snapshot():
        return links.get("1.0", "end-1c"), frozenset(hidden)

    last = {"snap": ("", frozenset())}

    # ---- the link box is kept when you leave ----
    draft = str(aio_paths.tool_dir(TOOL) / "links.txt")
    seen = {"text": "", "save": None}

    def save_draft():
        """Only after a real edit, and an emptied box never replaces saved links."""
        if seen["save"] is None:
            return
        root.after_cancel(seen["save"])
        seen["save"] = None
        text = links.get("1.0", "end-1c")
        if not text.strip():
            return
        temp = f"{draft}.{uuid.uuid4().hex}.tmp"
        try:
            with open(temp, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(temp, draft)
        except OSError as exc:
            status.error(f"Could not keep the links: {exc}")

    def edited(_event=None):
        """Typing, pasting, dropping, cutting: any change the person made."""
        links.edit_modified(False)
        text = links.get("1.0", "end-1c")
        if text == seen["text"]:
            return
        seen["text"] = text
        for timer, box, action in (("typing", state, record), ("save", seen, save_draft)):
            if box[timer] is not None:
                root.after_cancel(box[timer])
            box[timer] = root.after(600, action)

    def set_links(text):  # by the program: not an edit, nothing is written
        links.delete("1.0", "end")
        links.insert("1.0", text)
        seen["text"] = links.get("1.0", "end-1c")

    def record():
        """Close the current Undo step, if anything changed."""
        if state["typing"] is not None:
            root.after_cancel(state["typing"])
            state["typing"] = None
        now = snapshot()
        if now != last["snap"]:
            past.append(last["snap"])
            del past[:-200]
            future.clear()
            last["snap"] = now

    def restore(snap):
        last["snap"] = snap
        set_links(snap[0])
        hidden.clear()
        hidden.update(snap[1])
        redraw()

    def undo(_e=None):
        record()
        save_draft()
        if past:
            future.append(last["snap"])
            restore(past.pop())
        return "break"

    def redo(_e=None):
        record()
        save_draft()
        if future:
            past.append(last["snap"])
            restore(future.pop())
        return "break"

    def typed(event):
        if event.keysym in ("space", "Return"):
            record()

    links.bind("<KeyRelease>", typed)
    links.bind("<<Modified>>", edited)
    links.bind("<<Paste>>", lambda e: record())
    links.bind("<Control-z>", undo)
    links.bind("<Control-y>", redo)

    def shown():
        return [job for job in jobs if job not in hidden]

    def redraw():
        rows = [job.row() for job in shown()]
        if list(results.get(0, "end")) != rows:
            selected = results.curselection()
            results.delete(0, "end")
            for text in rows:
                results.insert("end", text)
            for i in selected:
                results.selection_set(i)

    def add_text(text):
        record()
        links.insert("end", ("" if not links.get("1.0", "end").strip() else "\n") + text.strip())
        edited()
        record()
        status.clear()

    def paste():
        try:
            text = root.clipboard_get()
        except tk.TclError:
            status.warning("The clipboard has no text.")
            return
        add_text(text)

    def clear():
        record()
        save_draft()
        set_links("")
        hidden.update(job for job in jobs if job.state not in ("waiting", "running"))
        record()
        redraw()
        status.clear()

    theme.Button(options, "Paste", command=paste).pack(side="left", padx=(0, 8))
    theme.Button(options, "Clear", command=clear).pack(side="left", padx=(0, 16))
    theme.Label(options, "Quality").pack(side="left", padx=(0, 6))
    ttk.Combobox(options, textvariable=quality, values=list(QUALITIES), state="readonly",
                 width=16).pack(side="left", padx=(0, 16))
    theme.Label(options, "Login cookies from").pack(side="left", padx=(0, 6))
    ttk.Combobox(options, textvariable=browser, values=BROWSERS, state="readonly",
                 width=9).pack(side="left")

    theme.Label(trim, "Trim VOD from").pack(side="left", padx=(0, 6))
    theme.Entry(trim, textvariable=trim_from, width=10).pack(side="left", padx=(0, 6))
    theme.Label(trim, "to").pack(side="left", padx=(0, 6))
    theme.Entry(trim, textvariable=trim_to, width=10).pack(side="left", padx=(0, 10))
    theme.Label(trim, "h:mm:ss, both optional. Not used for live recordings.",
                muted=True).pack(side="left")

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
    status = theme.StatusLine(actions)

    def add():
        urls = parse_urls(links.get("1.0", "end"))
        if not urls:
            status.warning("Paste at least one Kick or Twitch link.")
            return
        bad = [u for u in urls if not classify(u)]
        if bad:
            status.warning(f"Only Kick and Twitch VOD, clip or channel links work here: {bad[0][:60]}")
            return
        try:
            start_s, end_s = parse_time(trim_from.get()), parse_time(trim_to.get())
        except ValueError:
            status.warning("Write trim times like 1:02:03, 62:03 or 3723.")
            return
        if start_s is not None and end_s is not None and end_s <= start_s:
            status.warning("The trim end has to be after the start.")
            return
        section = None
        if start_s is not None or end_s is not None:
            section = f"*{start_s or 0}-{end_s if end_s is not None else 'inf'}"
        cookies = browser.get() if browser.get() != "None" else None
        record()
        save_draft()
        for url in urls:
            jobs.append(Job(url, folder.get(), lambda job, a=(url, quality.get(), cookies, section):
                            prepare_job(job, *a)))
        set_links("")
        record()
        status.clear()
        pump()
        redraw()

    def pump():
        """Downloads go one at a time. Live streams start at once so none of the stream is missed."""
        busy = any(j.state == "running" and classify(j.url)[1] != "channel" for j in jobs)
        for job in jobs:
            if job.state != "waiting":
                continue
            channel = classify(job.url)[1] == "channel"
            if channel or not busy:
                job.state, job.info = "running", "Starting…"
                busy = busy or not channel
                threading.Thread(target=job.work, args=(events,)).start()

    def stop():
        picked = [shown()[i] for i in results.curselection()]
        for job in picked or jobs:
            if job.state == "waiting":
                job.state, job.info = "stopped", "Stopped."
                job.stop.set()
            elif job.state == "running":
                job.info = "Stopping…"
                job.halt()
        pump()
        redraw()

    def sendable():
        picked = [shown()[i] for i in results.curselection()] or shown()
        return [p for job in picked for p in job.files if os.path.isfile(p)]

    def poll():
        while not events.empty():
            job, error = events.get()
            job.finish(error)
            if state["alive"] and job.state == "failed":
                status.error(job.info)
            if state["alive"]:
                pump()
        running = [j for j in jobs if j.state == "running"]
        if state["alive"]:
            percent = 0.0
            for job in running:
                m = re.search(r"([\d.]+)%", job.info)
                if m:
                    percent = float(m.group(1))
            progress["value"] = percent
            redraw()
        if state["alive"] or running:  # after leaving, only until stopped recordings are saved
            root.after(200, poll)

    theme.Button(actions, "Add to Queue", kind="primary", command=add).pack(side="left", padx=(0, 8))
    theme.Button(actions, "Stop", command=stop).pack(side="left", padx=(0, 8))
    aio_djinn.send_button(actions, sendable).pack(side="left", padx=(0, 8))
    theme.Button(actions, "Undo", command=undo).pack(side="left", padx=(0, 8))
    theme.Button(actions, "Redo", command=redo).pack(side="left", padx=(0, 10))
    status.pack(side="left")

    def dropped(items):
        text = " ".join(items)
        if parse_urls(text):
            add_text("\n".join(parse_urls(text)))
        else:
            status.warning("Drop Kick or Twitch links here, not files.")

    theme.enable_drop(root, [frame], dropped, text=True)
    try:
        with open(draft, encoding="utf-8") as fh:
            set_links(fh.read())
        last["snap"] = snapshot()
    except (OSError, UnicodeDecodeError):
        pass
    root.after(200, poll)

    def close():
        save_draft()  # does nothing unless a real edit is still waiting
        state["alive"] = False
        if state["typing"] is not None:
            root.after_cancel(state["typing"])
        for job in jobs:
            if job.state == "waiting":
                job.state = "stopped"
                job.stop.set()
            elif job.state == "running":
                job.halt()

    return frame, close
