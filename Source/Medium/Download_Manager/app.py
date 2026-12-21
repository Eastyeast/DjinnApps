"""
Download Manager: JDownloader2-style link queue.

Paste one or more direct download links, queue them up, and download several
at once (configurable max simultaneous downloads). Supports pause/resume
(via HTTP Range requests, when the server allows it), cancel, retry, and
opening the destination folder. No speed limiting.
"""

import hashlib
import html.parser
import json
import os
import re
import shutil
import sys
import subprocess
import socket
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import tkinter as tk
from tkinter import filedialog, ttk

from aio_filedialog import folder_var
import aio_djinn
import aio_paths
import theme
from aio_paths import FILES_ROOT

SEND_TYPES = tuple(".mp4 .mkv .avi .mov .webm .m4v .mp3 .flac .wav .m4a .jpg .jpeg .png .gif .webp .pdf .txt .zip".split())
LIST_TYPES = (".txt", ".url", ".html", ".htm", ".csv", ".md", ".list")

DOWNLOAD_DIR = str(FILES_ROOT / "Download Manager" / "Downloads")
STATE_FILE = str(FILES_ROOT / "Download Manager" / "Logs" / "queue_state.json")
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AllInOneHub-DownloadManager"
CHUNK_SIZE = 65536
UI_THROTTLE_SEC = 0.15
CLIPBOARD_POLL_MS = 700
# Remembers (as a hash, never the text) the last clipboard content the
# watcher has already handled, across tab switches and restarts.
CLIP_SEEN_FILE = str(FILES_ROOT / "Download Manager" / "Logs" / "clipboard_seen.txt")
_CLIP_SEEN = {"hash": None, "loaded": False}


def _clip_log(msg):
    pass      # what you copy is never written to a log


def _clip_short(text):
    return ""


def _clip_hash(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest() if text else None


def _clip_seen_get():
    if not _CLIP_SEEN["loaded"]:
        _CLIP_SEEN["loaded"] = True
        try:
            with open(CLIP_SEEN_FILE, "r", encoding="utf-8") as fh:
                _CLIP_SEEN["hash"] = fh.read().strip() or None
        except OSError:
            pass
    return _CLIP_SEEN["hash"]


def _clip_seen_set(h, persist=True):
    if h == _CLIP_SEEN["hash"]:
        return
    _CLIP_SEEN["hash"] = h
    if not persist:  # ordinary copied text is only remembered while Djinn Bin is open
        return
    try:
        os.makedirs(os.path.dirname(CLIP_SEEN_FILE), exist_ok=True)
        with open(CLIP_SEEN_FILE, "w", encoding="utf-8") as fh:
            fh.write(h or "")
    except OSError:
        pass
PAGE_FETCH_TIMEOUT = 15

# Scheme-free links are deliberately limited to recognizable web addresses.
_WEB_HOST = (r"(?:www\.(?:[a-z0-9-]+\.)+[a-z]{2,63}|"
             r"(?:(?:m|music)\.)?youtube\.com|youtu\.be|youtube-nocookie\.com)")
_BARE = re.compile(_WEB_HOST + r"(?::[0-9]+)?(?:[/?#][^\s<>\"'\\]*)?", re.I)
_LINK = re.compile(r"""(?<![\w@./-])(?:https?://[^\s<>"'\\]+|""" + _BARE.pattern
                   + r""")(?![\w@.-])""", re.I)


def normalize_link(value):
    value = value.strip()
    if _BARE.fullmatch(value):
        value = "https://" + value
    if not re.fullmatch(r"https?://[^\s<>\"\\]+", value, re.I):
        return ""
    try:
        parts = urllib.parse.urlsplit(value)
        _ = parts.port  # reject malformed ports
        if not parts.hostname:
            return ""
    except ValueError:
        return ""
    return parts.scheme.lower() + "://" + value.split("://", 1)[1]


# ---------------------------------------------------------------------------
# Page media scanner -- pulls real <img>/<video>/<source> URLs out of a page's
# HTML and filters out ads, tracking pixels, and icon/thumbnail-sized junk.
# Cannot and will not touch DRM-streamed sites (YouTube etc.) -- those never
# expose a direct media file to grab in the first place.
# ---------------------------------------------------------------------------
MEDIA_EXT_IMAGE = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif")
MEDIA_EXT_VIDEO = (".mp4", ".webm", ".mov", ".m4v", ".avi", ".mkv")

# Copied links with one of these extensions are already a direct file --
# queue them straight up like before. Anything else (a normal webpage link,
# e.g. a YouTube watch page or a gallery/blog post) gets auto-scanned for
# embedded media instead of being downloaded as raw HTML.
DIRECT_FILE_EXTS = MEDIA_EXT_IMAGE + MEDIA_EXT_VIDEO + (
    ".zip", ".rar", ".7z", ".tar", ".gz", ".pdf", ".exe", ".msi", ".apk",
    ".mp3", ".wav", ".flac", ".m4a", ".docx", ".xlsx", ".pptx", ".iso", ".dmg",
)


def _looks_like_direct_file(url):
    path = urllib.parse.urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in DIRECT_FILE_EXTS)


def _is_video_page_url(url):
    """True for normal webpage URLs that should be handled as one video, not
    scraped for every media asset embedded in the page."""
    return bool(normalize_link(url)) and not _looks_like_direct_file(url)


def _env():
    env = dict(os.environ)
    packages = os.path.join(os.path.dirname(os.path.abspath(__file__)), "packages")
    env["PYTHONPATH"] = os.pathsep.join([packages, os.path.dirname(os.path.abspath(aio_paths.__file__))])
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _node_path():
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "packages", "nodejs_wheel")
    return os.path.join(base, "node.exe" if os.name == "nt" else "bin/node")


def spawn(cmd):
    env = _env()
    return subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", start_new_session=os.name != "nt",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def kill_tree(proc):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(proc.pid, 9)
    except OSError:
        proc.kill()


def rmtree(path):
    shutil.rmtree(path, ignore_errors=True)


_TITLE_SLOTS = threading.Semaphore(3)  # dropping a long list must not start hundreds of helpers


def _ytdlp_get_title(url):
    """Get the video's real title without downloading it."""
    cmd = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-cache-dir",
           "--js-runtimes", "node:" + _node_path(), "--no-playlist", "--skip-download", "--print", "%(title)s", url]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=30, env=_env(),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode == 0:
            title = (p.stdout or "").strip().splitlines()
            if title and title[-1].strip():
                return title[-1].strip()
    except Exception:
        pass
    return None


def youtube_link(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        return (parsed.scheme in ("http", "https") and parsed.username is None
                and parsed.port in (None, 80, 443) and parsed.hostname in {
                    "youtube.com", "www.youtube.com", "music.youtube.com",
                    "m.youtube.com", "youtu.be", "www.youtu.be",
                    "youtube-nocookie.com", "www.youtube-nocookie.com"})
    except ValueError:
        return False


def sign_in_error(message):
    return any(word in (message or "").lower() for word in (
        "sign in to confirm", "sign-in verification", "sign in to verify",
        "youtube session", "youtube cookies"))


def run_job(url, stage):
    """Runs in a helper process: download one video into `stage`, printing progress lines."""
    import yt_dlp

    ffmpeg_location = None
    try:
        import imageio_ffmpeg
        ffmpeg_location = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass

    stream_state = {}
    last = {"t": 0.0}

    def hook(d):
        status = d.get("status")
        if status not in ("downloading", "finished"):
            return
        filename = d.get("filename") or d.get("tmpfilename") or "stream"
        key = (filename, d.get("info_dict", {}).get("format_id"))
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        stream_state[key] = {
            "downloaded": int(d.get("downloaded_bytes") or 0),
            "total": int(total) if total else None,
            "speed": float(d.get("speed") or 0),
            "eta": d.get("eta"),
        }
        now = time.time()
        if status == "downloading" and now - last["t"] < 0.15:
            return
        last["t"] = now
        totals = [v["total"] for v in stream_state.values() if v["total"]]
        etas = [v["eta"] for v in stream_state.values() if v["eta"] is not None]
        print("PROG {} {} {:.0f} {}".format(
            sum(v["downloaded"] for v in stream_state.values()),
            sum(totals) if totals else 0,
            sum(v["speed"] for v in stream_state.values()),
            max(etas) if etas else -1), flush=True)

    opts = {
        "noplaylist": True,
        "concurrent_fragment_downloads": 1,
        "format": "bv*+ba/b",
        "merge_output_format": "mp4",
        "js_runtimes": {"node": {"path": _node_path()}},
        "cachedir": False,
        "windowsfilenames": True,
        "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}],
        "outtmpl": os.path.join(stage, "%(title)s.%(ext)s"),
        "progress_hooks": [hook],
        "quiet": True,
        "no_warnings": False,
        "continuedl": True,
        "overwrites": False,
    }
    if ffmpeg_location:
        opts["ffmpeg_location"] = ffmpeg_location

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    paths = [d.get("filepath") for d in (info or {}).get("requested_downloads") or []]
    paths = [p for p in paths if p and os.path.isfile(p)]
    if not paths:  # fall back to the newest finished video in the folder
        found = [os.path.join(stage, n) for n in os.listdir(stage)
                 if os.path.splitext(n)[1].lower() in MEDIA_EXT_VIDEO]
        paths = [max(found, key=os.path.getmtime)] if found else []
    if not paths:
        raise RuntimeError("yt-dlp finished without producing a video file.")
    print("SAVED " + paths[0], flush=True)


def _staging(item, suffix):
    # Keep unfinished data in the same session as the paused queue.
    ident = item["id"]
    if not re.fullmatch("[0-9a-f]{32}", ident):
        raise ValueError("Invalid transfer ID")
    return str(aio_paths.session_dir("Download Manager") / (ident + suffix))


def _part_of(item):
    return _staging(item, ".part")


def _stage_dir(item):
    return _staging(item, ".video")


def _interrupt(item):
    """Stop whatever this item is doing on the network, right now."""
    proc = item.get("_proc")
    if proc is not None and proc.poll() is None:
        kill_tree(proc)
    resp = item.get("_resp")
    if resp is not None:
        try:
            resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)  # wakes a read that is waiting for data
        except Exception:
            pass
        try:
            resp.close()
        except Exception:
            pass


def _ytdlp_download(item, progress_callback):
    """Download one page video in a helper process that Pause and Cancel can kill at once.

    Returns (ok, file_in_stage, error). The error is "Paused" or "Canceled" when the user stopped it.
    """
    stage = _stage_dir(item)
    os.makedirs(stage, exist_ok=True)
    proc = spawn([sys.executable, os.path.abspath(__file__), item["url"], stage])
    item["_proc"] = proc
    if item.get("cancel_flag") or item.get("pause_flag"):
        kill_tree(proc)
    saved, tail = None, []
    try:
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            if line.startswith("PROG "):
                try:
                    done, total, speed, eta = line[5:].split()
                    progress_callback(100.0 * int(done) / int(total) if int(total) else 0.0,
                                      int(done), int(total) or None, float(speed),
                                      None if int(eta) < 0 else int(eta))
                except ValueError:
                    pass
            elif line.startswith("SAVED "):
                saved = line[6:]
            elif line:
                tail = (tail + [line])[-10:]
        proc.wait()
    finally:
        item["_proc"] = None
    if item.get("cancel_flag"):
        return False, None, "Canceled"
    if item.get("pause_flag"):
        return False, None, "Paused"
    if proc.returncode == 0 and saved and os.path.isfile(saved):
        return True, saved, ""
    if youtube_link(item["url"]) and any(sign_in_error(line) for line in tail):
        return False, None, "YouTube requires sign-in verification."
    return False, None, (tail[-1] if tail else "yt-dlp could not download this video.")


def _open_url(item, req):
    """Open a connection, but give up the moment Pause or Cancel is pressed. None = gave up."""
    box = {}

    def go():
        try:
            box["resp"] = urllib.request.urlopen(req, timeout=30)
        except Exception as exc:  # noqa: BLE001
            box["err"] = exc

    t = threading.Thread(target=go, daemon=True)
    t.start()
    while t.is_alive():
        t.join(0.05)
        if item.get("cancel_flag") or item.get("pause_flag"):
            def close_late():
                t.join()
                if box.get("resp") is not None:
                    box["resp"].close()
            threading.Thread(target=close_late, daemon=True).start()
            return None
    if "err" in box:
        raise box["err"]
    return box["resp"]


AD_HOST_HINTS = (
    "doubleclick.", "googlesyndication.", "googleadservices.", "adservice.",
    "google-analytics.", "googletagmanager.", "amazon-adsystem.", "adnxs.",
    "criteo.", "taboola.", "outbrain.", "scorecardresearch.", "adsafeprotected.",
    "moatads.", "pubmatic.", "rubiconproject.", "casalemedia.",
)
JUNK_NAME_HINTS = (
    "pixel", "spacer", "1x1", "sprite", "favicon", "logo", "avatar", "badge",
    "thumb", "thumbnail", "-icon", "icon-", "icon_", "_icon",
)
MIN_MEDIA_DIMENSION = 64  # px; below this (when width/height attrs are present) it's treated as an icon


class _MediaHTMLParser(html.parser.HTMLParser):
    """Pulls candidate media URLs out of a page's HTML, tag by tag."""

    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.found = []

    def handle_starttag(self, tag, attrs):
        d = {k.lower(): v for k, v in attrs if v is not None}
        tag = tag.lower()
        if tag == "img":
            src = d.get("src") or d.get("data-src") or d.get("data-lazy-src") or d.get("data-original")
            if src:
                self._consider(src, "image", d.get("width"), d.get("height"))
        elif tag == "source":
            src = d.get("src") or d.get("data-src")
            if src:
                kind = "video" if self._ext_of(src) in MEDIA_EXT_VIDEO else "image"
                self._consider(src, kind, d.get("width"), d.get("height"))
        elif tag == "video":
            src = d.get("src")
            if src:
                self._consider(src, "video", d.get("width"), d.get("height"))
            poster = d.get("poster")
            # Poster frames are just cover images for the video, not real content -- skip them.

    @staticmethod
    def _ext_of(url):
        return os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()

    def _consider(self, src, kind, width, height):
        src = src.strip()
        if not src or src.startswith("data:"):
            return
        full = urllib.parse.urljoin(self.base_url, src)
        self.found.append({"url": full, "kind": kind, "width": width, "height": height})


def _is_junk_media(item):
    parsed = urllib.parse.urlparse(item["url"])
    host = parsed.netloc.lower()
    name = os.path.basename(parsed.path).lower()
    if any(h in host for h in AD_HOST_HINTS):
        return True
    if any(h in name for h in JUNK_NAME_HINTS):
        return True
    for dim in (item.get("width"), item.get("height")):
        try:
            if dim is not None and int(re.sub(r"[^0-9]", "", str(dim)) or 0) < MIN_MEDIA_DIMENSION:
                return True
        except ValueError:
            pass
    return False


def _scan_page_media(page_url):
    """Fetch a page and return deduped, filtered {url, kind} media items."""
    req = urllib.request.Request(page_url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=PAGE_FETCH_TIMEOUT) as resp:
        raw = resp.read(3_000_000)  # cap so a huge page can't hang the scan
        charset = resp.headers.get_content_charset() or "utf-8"
    html_text = raw.decode(charset, errors="replace")

    parser = _MediaHTMLParser(page_url)
    parser.feed(html_text)

    seen = set()
    results = []
    for item in parser.found:
        if item["url"] in seen:
            continue
        if _is_junk_media(item):
            continue
        ext = _MediaHTMLParser._ext_of(item["url"])
        # Require a real, recognized media extension -- no extension (or an
        # unrelated one) means it's excluded, not guessed at.
        if item["kind"] == "image" and ext not in MEDIA_EXT_IMAGE:
            continue
        if item["kind"] == "video" and ext not in MEDIA_EXT_VIDEO:
            continue
        seen.add(item["url"])
        results.append(item)
    return results

# Fields that get written to / read from the on-disk queue file. Anything not
# listed here (thread flags, UI throttling bookkeeping, etc.) is runtime-only.
PERSIST_FIELDS = (
    "id", "url", "filename", "dest_path", "part_path",
    "status", "total_bytes", "downloaded_bytes", "error", "method",
)


CD_FILENAME_RE = re.compile(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)\"?", re.IGNORECASE)


class _Canceled(Exception):
    pass


class _Paused(Exception):
    pass


def _format_size(n):
    if n is None:
        return "?"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


def _format_eta(seconds):
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def _guess_filename(url):
    parsed = urllib.parse.urlparse(url)
    name = os.path.basename(urllib.parse.unquote(parsed.path)).strip()
    name = name.split("?")[0]
    if not name:
        name = "download"
    return name


def _filename_from_headers(headers, fallback):
    cd = headers.get("Content-Disposition")
    if cd:
        m = CD_FILENAME_RE.search(cd)
        if m:
            candidate = os.path.basename(urllib.parse.unquote(m.group(1))).strip()
            if candidate:
                return candidate
    return fallback


def _open_folder(path):
    try:
        os.makedirs(path, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(path)  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


def _load_queue_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return []
    items = []
    for raw in saved if isinstance(saved, list) else []:
        if not isinstance(raw, dict):
            continue
        item = {field: raw.get(field) for field in PERSIST_FIELDS}
        if not re.fullmatch("[0-9a-f]{32}", str(item.get("id"))):
            continue
        item["part_path"] = _part_of(item)
        item.setdefault("total_bytes", None)
        item.setdefault("downloaded_bytes", 0)
        item.setdefault("error", "")
        item.setdefault("method", "direct")
        item.setdefault("speed", 0)
        item.setdefault("eta", None)
        # Anything that was actively moving when we last saved gets restored
        # as Paused -- never auto-resumes on its own, the user chooses when.
        if item["status"] in ("Downloading", "Connecting"):
            item["status"] = "Paused"
        item["cancel_flag"] = False
        item["pause_flag"] = False
        item["_last_ui"] = 0
        items.append(item)
    return items


def _save_queue_state(items):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        payload = [{field: it.get(field) for field in PERSIST_FIELDS} for it in items]
        tmp_path = STATE_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, STATE_FILE)
    except OSError:
        pass  # Best-effort -- losing the save is better than crashing on close.


def build(parent, root):
    container = theme.Frame(parent)
    callbacks = queue.SimpleQueue()

    def post_ui(fn, *args):
        callbacks.put((fn, args))

    def drain_ui():
        if not state["alive"]:
            return
        state["ui_poll"] = root.after(25, drain_ui)
        for _ in range(100):
            try:
                fn, args = callbacks.get_nowait()
            except queue.Empty:
                break
            fn(*args)


    state = {"items": [], "rows": {}, "active_count": 0, "alive": True, "next_num": 1,
              "clipboard_after_id": None, "last_clipboard": None, "scanner_win": None}

    theme.Title(container, "Download Manager", size=13).pack(anchor="w", padx=12, pady=(8, 2))
    notice = theme.Label(
        container, text="YouTube downloads aren’t working right now. YouTube thinks we’re a robot. Rude.",
        fg=theme.WARNING, wraplength=760, justify="left",
    )
    notice.pack(anchor="w", padx=12, pady=(0, 3))
    container.bind("<Configure>", lambda event: notice.config(wraplength=max(100, event.width - 32)), add="+")
    theme.Label(
        container,
        text="Paste download links (one per line). Pause/resume works when the server supports it.",
        muted=True,
        wraplength=760,
        justify="left",
    ).pack(anchor="w", padx=12, pady=(0, 6))

    # Pin bottom bars first so they never get squeezed away
    action_row = theme.Frame(container)
    action_row.pack(side="bottom", fill="x", padx=12, pady=(2, 8))

    totals_row = theme.Frame(container)
    totals_row.pack(side="bottom", fill="x", padx=12, pady=(2, 2))
    totals_label = theme.Label(totals_row, text="0 queued", muted=True)
    totals_label.pack(side="left")
    overall_bar = theme.Progressbar(totals_row, mode="determinate", maximum=100, value=0)
    overall_bar.pack(side="right", fill="x", expand=True, padx=(12, 0))
    overall_label = theme.Label(totals_row, text="Overall: 0%", muted=True)
    overall_label.pack(side="right")

    # ------------------------------------------------------------------
    # Add links
    # ------------------------------------------------------------------
    input_frame = theme.Frame(container)
    input_frame.pack(fill="x", padx=12, pady=(0, 4))
    url_box = theme.Text(input_frame, height=2, wrap="word", undo=False)
    aio_paths.remember_text("Download Manager", "url_box", url_box)
    url_box.pack(fill="x")

    def wipe_box():
        url_box.delete("1.0", "end")

    dest_row = theme.Frame(container)
    dest_row.pack(fill="x", padx=12, pady=(0, 4))
    theme.Label(dest_row, text="Save to:").pack(side="left")
    dest_var = folder_var(DOWNLOAD_DIR)
    dest_entry = theme.Entry(dest_row, textvariable=dest_var, width=60)
    dest_entry.pack(side="left", padx=(6, 6), fill="x", expand=True)

    def browse_dest():
        chosen = filedialog.askdirectory(initialdir=dest_var.get() or DOWNLOAD_DIR)
        if chosen:
            dest_var.set(chosen)

    theme.Button(dest_row, "Browse…", command=browse_dest).pack(side="left", padx=2)
    theme.Button(dest_row, "Open Folder",
                 command=lambda: _open_folder(dest_var.get().strip() or DOWNLOAD_DIR)).pack(side="left", padx=2)

    add_row = theme.Frame(container)
    add_row.pack(fill="x", padx=12, pady=(0, 4))

    concurrent_var = tk.IntVar(value=10)
    theme.Label(add_row, text="Max simultaneous:").pack(side="left")
    theme.Spinbox(add_row, from_=1, to=10, width=4, textvariable=concurrent_var).pack(side="left", padx=(6, 16))

    clipboard_var = tk.BooleanVar(value=False)
    theme.Checkbutton(
        add_row, text="Auto-add links from clipboard", variable=clipboard_var
    ).pack(side="left", padx=(0, 6))

    status = theme.StatusLine(container)
    status.pack(fill="x", padx=12, pady=(0, 4))

    # ------------------------------------------------------------------
    # Queue list (fills remaining space)
    # ------------------------------------------------------------------
    list_wrap = theme.Frame(container)
    list_wrap.pack(fill="both", expand=True, padx=12, pady=(0, 4))

    list_canvas = theme.Canvas(list_wrap, bg=theme.BG, highlightthickness=0)
    list_scroll = ttk.Scrollbar(
        list_wrap, orient="vertical", command=list_canvas.yview,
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
        delta = -1 if event.num == 5 or event.delta < 0 else 1
        list_canvas.yview_scroll(-delta, "units")
        return "break"

    def bind_wheel(widget):  # only this list's own widgets, so nothing else in Djinn Bin is touched
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(seq, _list_wheel)
        for child in widget.winfo_children():
            bind_wheel(child)

    bind_wheel(list_canvas)
    bind_wheel(list_outer)

    empty_label = theme.Label(list_outer, text="No downloads queued yet.", muted=True)
    empty_label.pack(anchor="w", pady=8)

    def update_totals():
        items = state["items"]
        counts = {}
        for it in items:
            counts[it["status"]] = counts.get(it["status"], 0) + 1
        parts = [f"{v} {k.lower()}" for k, v in counts.items()]
        totals_label.config(text=(", ".join(parts) if parts else "No downloads queued."))
        active = [it for it in items if it.get("status") in ("Queued", "Connecting", "Downloading", "Paused", "Completed")]
        known = [it for it in active if it.get("total_bytes")]
        if known:
            done = sum(min(it.get("downloaded_bytes") or 0, it.get("total_bytes") or 0) for it in known)
            total = sum(it.get("total_bytes") or 0 for it in known)
            pct = int(done / total * 100) if total else 0
            overall_bar.config(value=pct)
            overall_speed = sum(float(it.get("speed") or 0) for it in items if it.get("status") == "Downloading")
            speed_txt = f"{_format_size(overall_speed)}/s" if overall_speed > 0 else "0 B/s"
            overall_label.config(text=f"Overall: {pct}% — {speed_txt}")
        else:
            overall_bar.config(value=0)
            overall_label.config(text="Overall: calculating..." if items else "")

    def save_queue():
        if state["items"] or os.path.exists(STATE_FILE):
            _save_queue_state(state["items"])

    # ------------------------------------------------------------------
    # Row widgets
    # ------------------------------------------------------------------
    def open_youtube(item):
        import webbrowser
        if youtube_link(item["url"]):
            webbrowser.open_new_tab(item["url"])

    def build_row(item):
        row = theme.Panel(list_outer)
        row.pack(fill="x", pady=3)

        top = theme.Frame(row)
        top.configure(bg=theme.BG_PANEL)
        top.pack(fill="x", padx=8, pady=(6, 0))
        name_label = theme.Label(top, text=item["filename"], bold=True)
        name_label.configure(bg=theme.BG_PANEL)
        name_label.pack(side="left", anchor="w")
        status_label = theme.Label(top, text="Queued", muted=True)
        status_label.configure(bg=theme.BG_PANEL)
        status_label.pack(side="right", anchor="e")

        bar = theme.Progressbar(row, mode="determinate", maximum=100, value=0)
        bar.pack(fill="x", padx=8, pady=(4, 2))

        btn_row = theme.Frame(row)
        btn_row.configure(bg=theme.BG_PANEL)
        btn_row.pack(fill="x", padx=8, pady=(0, 6))

        pause_btn = theme.Button(btn_row, "Pause", size=9, command=lambda: toggle_pause(item))
        pause_btn.pack(side="left", padx=(0, 4))
        cancel_btn = theme.Button(btn_row, "Cancel", size=9, kind="danger", command=lambda: cancel_or_remove(item))
        cancel_btn.pack(side="left", padx=4)
        folder_btn = theme.Button(btn_row, "Open Folder", size=9, command=lambda: _open_folder(os.path.dirname(item["dest_path"])))
        folder_btn.pack(side="left", padx=4)
        send_btn = aio_djinn.send_button(
            btn_row, lambda: [item["dest_path"]] if item["status"] == "Completed"
            and item["dest_path"].lower().endswith(SEND_TYPES) else [])
        send_btn.pack(side="left", padx=4)

        auth = theme.Frame(row)
        theme.Button(auth, "Open YouTube", size=9,
                     command=lambda: open_youtube(item)).pack(side="left", padx=4)
        theme.Label(auth, "YouTube requires verification before it will provide this video.",
                    muted=True, size=9).pack(side="left", padx=4)
        empty_label.pack_forget()
        bind_wheel(row)
        state["rows"][item["id"]] = {
            "row": row, "auth": auth, "name_label": name_label, "status_label": status_label,
            "bar": bar, "pause_btn": pause_btn, "cancel_btn": cancel_btn, "folder_btn": folder_btn, "send_btn": send_btn,
        }
        refresh_row(item)

    def refresh_row(item):
        widgets = state["rows"].get(item["id"])
        if not widgets:
            return
        status = item["status"]
        downloaded = item["downloaded_bytes"]
        total = item["total_bytes"]
        widgets["name_label"].config(text=item["filename"])
        if total:
            pct = max(0, min(100, int(downloaded / total * 100)))
            widgets["bar"].config(value=pct)
            size_txt = f"{_format_size(downloaded)} / {_format_size(total)} ({pct}%)"
        else:
            widgets["bar"].config(value=0 if status in ("Queued", "Error", "Canceled") else widgets["bar"]["value"])
            size_txt = _format_size(downloaded) if downloaded else ""

        speed = item.get("speed") or 0
        eta = item.get("eta")
        speed_txt = f"{_format_size(speed)}/s" if speed > 0 else "0 B/s"
        eta_txt = ""
        if eta is not None:
            try:
                eta_i = max(0, int(eta))
                eta_txt = f" — ETA {_format_eta(eta_i)}"
            except (TypeError, ValueError):
                pass
        if status == "Error":
            status_txt = f"Error: {item.get('error', '')}"
        elif status == "Downloading":
            status_txt = f"Downloading — {size_txt} — {speed_txt}{eta_txt}"
        elif status in ("Paused", "Connecting"):
            status_txt = f"{status} — {size_txt}"
        elif status == "Completed":
            status_txt = f"Completed — {_format_size(total or downloaded)}"
            widgets["bar"].config(value=100)
        else:
            status_txt = status
        if status == "Error" and youtube_link(item["url"]) and sign_in_error(item.get("error")):
            status_txt = "YouTube requires sign-in verification."
            widgets["auth"].pack(fill="x", padx=8, pady=(0, 6))
        else:
            widgets["auth"].pack_forget()
        widgets["status_label"].config(text=status_txt)

        # Buttons reflect current state.
        if status == "Downloading":
            widgets["pause_btn"].config(text="Pause", state="normal")
            widgets["cancel_btn"].config(text="Cancel")
        elif status == "Paused":
            widgets["pause_btn"].config(text="Resume", state="normal")
            widgets["cancel_btn"].config(text="Cancel")
        elif status == "Queued":
            widgets["pause_btn"].config(text="Pause", state="disabled")
            widgets["cancel_btn"].config(text="Remove")
        elif status in ("Completed",):
            widgets["pause_btn"].config(text="Pause", state="disabled")
            widgets["cancel_btn"].config(text="Remove")
        elif status in ("Error", "Canceled"):
            widgets["pause_btn"].config(text="Retry", state="normal")
            widgets["cancel_btn"].config(text="Remove")
        else:  # Connecting
            widgets["pause_btn"].config(text="Pause", state="disabled")
            widgets["cancel_btn"].config(text="Cancel")

        widgets["folder_btn"].config(state="normal" if status == "Completed" else "disabled")
        widgets["send_btn"].config(state="normal" if status == "Completed" else "disabled")
        update_totals()

    def push_update(item, force=False):
        now = time.time()
        if not force and now - item.get("_last_ui", 0) < UI_THROTTLE_SEC:
            return
        item["_last_ui"] = now
        if state["alive"]:
            post_ui(refresh_row, item)

    # ------------------------------------------------------------------
    # Download worker
    # ------------------------------------------------------------------
    def finish_direct(item, job, part_path):
        """Runs on the screen's thread, and only for the run that is still current."""
        if not state["alive"] or item.get("_job") is not job or item not in state["items"]:
            return
        if item["cancel_flag"]:  # Cancel was pressed at the last moment
            try:
                os.remove(part_path)
            except OSError:
                pass
            item["status"] = "Canceled"
            refresh_row(item)
            return
        final_path = _unique_path(item["dest_path"])
        try:
            shutil.move(part_path, final_path)
        except OSError as exc:
            item["status"], item["error"] = "Error", str(exc)
            refresh_row(item)
            return
        item["dest_path"] = final_path
        item["status"] = "Completed"
        refresh_row(item)
        save_queue()

    def finish_video(item, job, staged):
        if not state["alive"] or item.get("_job") is not job or item not in state["items"]:
            return
        if item["cancel_flag"]:
            rmtree(_stage_dir(item))
            item["status"] = "Canceled"
            refresh_row(item)
            return
        final_path = _unique_path(os.path.join(os.path.dirname(item["dest_path"]), os.path.basename(staged)))
        try:
            shutil.move(staged, final_path)
        except OSError as exc:
            item["status"], item["error"] = "Error", str(exc)
            refresh_row(item)
            return
        rmtree(_stage_dir(item))
        item["dest_path"] = final_path
        item["filename"] = os.path.basename(final_path)
        try:
            item["total_bytes"] = os.path.getsize(final_path)
            item["downloaded_bytes"] = item["total_bytes"]
        except OSError:
            pass
        item["status"] = "Completed"
        refresh_row(item)
        save_queue()

    def download_item(item):
        part_path = _part_of(item)
        item["part_path"] = part_path
        job = object()           # tells this run apart from a newer run of the same item
        item["_job"] = job
        try:
            item["status"] = "Connecting"
            push_update(item, force=True)

            # Normal video-page links are deliberately handled by yt-dlp as a
            # single video. The old code scraped every <video>/<source> on the
            # page, which is why one pasted link could turn into dozens of files.
            if item.get("method") == "yt_dlp":
                item["status"] = "Downloading"
                push_update(item, force=True)
                def ytdlp_progress(pct, downloaded, total, speed, eta):
                    item["total_bytes"] = total
                    item["downloaded_bytes"] = downloaded
                    item["speed"] = speed or 0
                    item["eta"] = eta
                    push_update(item)

                ok, staged, err = _ytdlp_download(item, ytdlp_progress)
                if err == "Paused":
                    item["status"] = "Paused"
                    item["speed"] = 0
                    item["eta"] = None
                    push_update(item, force=True)
                    post_ui(save_queue)
                    return
                if err == "Canceled" or item["cancel_flag"]:
                    raise _Canceled()
                if not ok or not staged:
                    raise RuntimeError(err or "yt-dlp could not download this video.")
                if state["alive"]:
                    post_ui(finish_video, item, job, staged)
                return

            resume_from = os.path.getsize(part_path) if os.path.exists(part_path) else 0
            req = urllib.request.Request(item["url"], headers={"User-Agent": USER_AGENT})
            if resume_from:
                req.add_header("Range", f"bytes={resume_from}-")

            resp = _open_url(item, req)
            if resp is None:  # Pause or Cancel was pressed while connecting
                if item["cancel_flag"]:
                    raise _Canceled()
                item["status"] = "Paused"
                push_update(item, force=True)
                post_ui(save_queue)
                return
            item["_resp"] = resp
            try:
                # Short socket waits make Pause/Cancel responsive even when
                # the server temporarily stops sending bytes. A timeout during
                # the read loop is treated as a chance to re-check the flags.
                try:
                    raw_sock = resp.fp.raw._sock
                    raw_sock.settimeout(1.0)
                except (AttributeError, OSError):
                    pass
                status_code = getattr(resp, "status", 200)
                headers = resp.headers
                content_len = headers.get("Content-Length")
                if (headers.get_content_type() in ("text/html", "application/xhtml+xml")
                        and not item["filename"].lower().endswith((".html", ".htm", ".xhtml"))):
                    raise RuntimeError("The link gave a web page, not the file. "
                                       "It may need a login, or the link may be wrong.")

                if resume_from and status_code == 206 and content_len:
                    total = resume_from + int(content_len)
                elif resume_from and status_code != 206:
                    # Server ignored the Range request -- start over.
                    resume_from = 0
                    total = int(content_len) if content_len else None
                else:
                    total = int(content_len) if content_len else None

                if resume_from == 0:
                    refined = _filename_from_headers(headers, item["filename"])
                    if refined != item["filename"]:
                        # Server told us the real filename -- rename the target
                        # (and any stale .part from an old guess) before writing.
                        new_dest = _unique_path(os.path.join(os.path.dirname(item["dest_path"]), refined))
                        old_part = part_path
                        item["filename"] = refined
                        item["dest_path"] = new_dest
                        part_path = _part_of(item)
                        item["part_path"] = part_path
                        if old_part != part_path and os.path.exists(old_part):
                            try:
                                os.remove(old_part)
                            except OSError:
                                pass

                item["total_bytes"] = total
                item["downloaded_bytes"] = resume_from
                item["status"] = "Downloading"
                push_update(item, force=True)

                mode = "ab" if resume_from else "wb"
                download_started = time.time()
                with open(part_path, mode) as f:
                    while True:
                        if item["cancel_flag"]:
                            raise _Canceled()
                        if item["pause_flag"]:
                            item["status"] = "Paused"
                            push_update(item, force=True)
                            post_ui(save_queue)
                            return
                        try:
                            chunk = resp.read(CHUNK_SIZE)
                        except (socket.timeout, TimeoutError):
                            continue
                        except (OSError, ValueError):
                            if item["cancel_flag"] or item["pause_flag"]:
                                continue  # we cut the connection ourselves: the checks above handle it
                            raise
                        if not chunk:
                            if item["cancel_flag"] or item["pause_flag"]:
                                continue  # same: not a real end of file
                            break
                        f.write(chunk)
                        item["downloaded_bytes"] += len(chunk)
                        elapsed = max(0.001, time.time() - download_started)
                        item["speed"] = max(0, (item["downloaded_bytes"] - resume_from) / elapsed)
                        if total:
                            remaining = max(0, total - item["downloaded_bytes"])
                            item["eta"] = int(remaining / item["speed"]) if item["speed"] > 0 else None
                        push_update(item)
            finally:
                item["_resp"] = None
                resp.close()

            if total and item["downloaded_bytes"] < total:  # the server hung up early: not a whole file
                raise RuntimeError("The download stopped early. Press Retry to carry on.")
            if state["alive"]:
                post_ui(finish_direct, item, job, part_path)

        except _Canceled:
            try:
                os.remove(part_path)
            except OSError:
                pass
            rmtree(_stage_dir(item))
            item["status"] = "Canceled"
            push_update(item, force=True)
        except Exception as e:
            item["status"] = "Error"
            item["error"] = str(e)
            push_update(item, force=True)
        finally:
            state["active_count"] -= 1
            if state["alive"]:
                post_ui(scheduler_tick)
                post_ui(save_queue)

    def scheduler_tick():
        if not state["alive"]:
            return
        try:
            max_c = max(1, int(concurrent_var.get()))
        except (tk.TclError, ValueError):
            max_c = 10
        while state["active_count"] < max_c:
            # Keep one YouTube request active, without blocking other sites.
            busy = any(it["status"] in ("Connecting", "Downloading") and youtube_link(it["url"])
                       for it in state["items"])
            nxt = next((it for it in state["items"] if it["status"] == "Queued"
                        and not (busy and youtube_link(it["url"]))), None)
            if nxt is None:
                break
            nxt["status"] = "Connecting"
            nxt["cancel_flag"] = False
            nxt["pause_flag"] = False
            state["active_count"] += 1
            threading.Thread(target=download_item, args=(nxt,), daemon=True).start()

    # ------------------------------------------------------------------
    # Row actions
    # ------------------------------------------------------------------
    def toggle_pause(item):
        if item["status"] == "Downloading":
            # Set the flag immediately so the worker stops at its next read or
            # yt-dlp progress hook. Save now as well; the worker saves again
            # once it has actually reached the paused state.
            item["pause_flag"] = True
            item["speed"] = 0
            item["eta"] = None
            _interrupt(item)
            push_update(item, force=True)
            save_queue()
        elif item["status"] == "Paused":
            item["status"] = "Queued"
            refresh_row(item)
            scheduler_tick()
        elif item["status"] in ("Error", "Canceled"):
            item["status"] = "Queued"
            item["error"] = ""
            refresh_row(item)
            scheduler_tick()

    confirm = theme.ConfirmBar(container, confirm_text="Yes")

    def ask(message, action):
        confirm.ask(message, on_yes=action, pack_kw=dict(side="bottom", fill="x", padx=12, pady=4, before=list_wrap))

    def cancel_or_remove(item):
        if item["status"] != "Completed" and item.get("downloaded_bytes"):
            ask("Stop this download and delete the part already saved?", lambda: do_remove(item))
        else:
            do_remove(item)

    def do_remove(item):
        if item["status"] in ("Downloading", "Connecting"):
            item["cancel_flag"] = True
            item["speed"] = 0
            item["eta"] = None
            _interrupt(item)
            push_update(item, force=True)
            save_queue()
            return
        if item["status"] != "Completed":
            # Not actively running -- clean up the partial file ourselves.
            try:
                if item.get("part_path") and os.path.exists(item["part_path"]):
                    os.remove(item["part_path"])
            except OSError:
                pass
            rmtree(_stage_dir(item))
        widgets = state["rows"].pop(item["id"], None)
        if widgets:
            widgets["row"].destroy()
        state["items"] = [it for it in state["items"] if it["id"] != item["id"]]
        if not state["items"]:
            empty_label.pack(anchor="w", pady=8)
        update_totals()
        save_queue()

    # ------------------------------------------------------------------
    # Add / bulk actions
    # ------------------------------------------------------------------
    def parse_urls():
        raw = url_box.get("1.0", tk.END)
        urls = []
        for line in raw.splitlines():
            line = normalize_link(line)
            if line:
                urls.append(line)
        return urls

    def _existing_urls():
        return {it["url"] for it in state["items"]}

    def _enqueue_urls(urls, start=False):
        """Create queue items for URLs not already present. Returns count added."""
        requested = dict.fromkeys(urls)
        existing = _existing_urls()
        urls = [u for u in requested if u not in existing]
        restarted = 0
        if start:
            for item in state["items"]:
                if item["url"] in requested and item["status"] in ("Error", "Canceled", "Paused", "Queued"):
                    item.update(status="Queued", error="")
                    refresh_row(item)
                    restarted += 1
        if not urls:
            if restarted:
                save_queue()
                scheduler_tick()
            return restarted
        dest = dest_var.get().strip() or DOWNLOAD_DIR
        try:
            os.makedirs(dest, exist_ok=True)
        except Exception as e:
            status.error(f"Can't use that destination folder: {e}")
            return 0
        for url in urls:
            method = "direct" if _looks_like_direct_file(url) else "yt_dlp"
            # The download resolves the title. Don't request YouTube twice.
            if youtube_link(url):
                filename = "YouTube video"
            elif method == "direct":
                filename = _guess_filename(url)
            else:
                filename = "Video" if start else "Video (getting title...)"
            item = {
                "id": uuid.uuid4().hex,
                "url": url,
                "filename": filename,
                "dest_path": os.path.join(dest, filename),
                "part_path": None,
                "status": "Queued",
                "total_bytes": None,
                "downloaded_bytes": 0,
                "error": "",
                "method": method,
                "speed": 0,
                "eta": None,
                "cancel_flag": False,
                "pause_flag": False,
                "_last_ui": 0,
            }
            state["items"].append(item)
            build_row(item)
            if method == "yt_dlp" and not start and not youtube_link(url):
                threading.Thread(target=_resolve_video_title, args=(item,), daemon=True).start()
        update_totals()
        save_queue()
        if start:
            scheduler_tick()
        return len(urls) + restarted

    def _resolve_video_title(item):
        with _TITLE_SLOTS:
            if not state["alive"]:
                return
            title = _ytdlp_get_title(item["url"])
        if state["alive"] and item in state["items"] and item["filename"] == "Video (getting title...)":
            item["filename"] = title or "Video"
            # The display title can contain slashes. Only finish_video sets the final path.
            push_update(item, force=True)
            if state["alive"]:
                post_ui(save_queue)

    def add_urls(start=False):
        urls = parse_urls()
        if not urls:
            status.warning("Paste a link such as www.youtube.com/watch?v=… or https://example.com/file.")
            return
        added = _enqueue_urls(urls, start=start)
        wipe_box()
        if added == 0:
            status.info("Those link(s) are already in the queue.")
        else:
            status.success(f"Queued {added} item(s).")

    # ------------------------------------------------------------------
    # Clipboard watcher -- while this tab is open, any http(s) link the
    # user copies gets queued automatically (not auto-started).
    # ------------------------------------------------------------------
    clip_dbg = {"last_read": object()}
    _clip_log("---- download manager opened ----")

    def poll_clipboard():
        if not state["alive"]:
            return
        if clipboard_var.get():
            try:
                content = root.clipboard_get()
            except tk.TclError as e:
                content = None
                if clip_dbg["last_read"] != ("ERR", str(e)):
                    clip_dbg["last_read"] = ("ERR", str(e))
                    _clip_log(f"read error: {e}")
            fresh_read = content is not None and content != clip_dbg["last_read"]
            if fresh_read:
                clip_dbg["last_read"] = content
            h = _clip_hash(content)
            if content and h != _clip_seen_get():
                candidate = normalize_link(content)
                _clip_seen_set(h, persist=bool(candidate))
                if not candidate:
                    _clip_log(f"read <non-link text, {len(content)} chars> -> ignored, not a link")
                elif candidate in _existing_urls():
                    _clip_log(f"read {_clip_short(content)} -> ignored, already in the queue")
                else:
                    # Direct files and video pages are both one queue item;
                    # yt-dlp resolves the actual video for page URLs.
                    added = _enqueue_urls([candidate], start=False)
                    _clip_log(f"read {_clip_short(content)} -> {'ADDED' if added else 'NOT added (enqueue refused)'}")
                    if added:
                        update_totals()
            elif fresh_read and content:
                shown = _clip_short(content) if normalize_link(content) else f"<non-link text, {len(content)} chars>"
                _clip_log(f"read {shown} -> skipped, already handled earlier")
        state["clipboard_after_id"] = root.after(CLIPBOARD_POLL_MS, poll_clipboard)

    def start_all():
        for it in state["items"]:
            if it["status"] in ("Paused", "Error", "Canceled"):
                it["status"] = "Queued"
                it["error"] = ""
                refresh_row(it)
        scheduler_tick()
        save_queue()

    def pause_all():
        for it in state["items"]:
            if it["status"] in ("Downloading", "Connecting"):
                it["pause_flag"] = True
                _interrupt(it)  # the download marks itself Paused the moment it has stopped
            elif it["status"] == "Queued":
                it["status"] = "Paused"
                refresh_row(it)
        save_queue()

    def clear_all():
        """Stop transfers and forget the queue without deleting any files."""
        confirm.hide()
        wipe_box()
        status.clear()
        if clipboard_var.get():
            try:
                content = root.clipboard_get()
            except tk.TclError:
                content = ""
            if normalize_link(content):
                _clip_seen_set(_clip_hash(content))
        previous, state["items"] = state["items"], []
        for item in previous:
            if item["status"] in ("Downloading", "Connecting"):
                item["pause_flag"] = True
                _interrupt(item)
        for widgets in state["rows"].values():
            widgets["row"].destroy()
        state["rows"].clear()
        empty_label.pack(anchor="w", pady=8)
        list_canvas.yview_moveto(0)
        update_totals()
        save_queue()
        url_box.focus_set()

    def add_from_clipboard():
        """Queue whatever link(s) are on the clipboard right now.

        The automatic clipboard watcher can't see a re-copy of the same text,
        so this is the way to re-add a link you just removed.
        """
        try:
            text = root.clipboard_get()
        except tk.TclError:
            text = ""
        links = _links_from_text(text)
        if not links:
            status.warning("No link found on the clipboard.")
            return
        added = _enqueue_urls(links, start=False)
        if added:
            status.success(f"Added {added} item(s) from the clipboard.")
        else:
            status.info("That link is already in the queue.")

    theme.Button(add_row, "Paste from Clipboard", command=add_from_clipboard).pack(side="left", padx=3)
    theme.Button(add_row, "Add to Queue", command=lambda: add_urls(start=False)).pack(side="left", padx=3)
    theme.Button(add_row, "Add & Start", command=lambda: add_urls(start=True), kind="primary").pack(side="left", padx=3)

    theme.Button(action_row, "Start All", command=start_all, kind="info").pack(side="left", padx=3)
    theme.Button(action_row, "Stop All", command=pause_all, kind="danger").pack(side="left", padx=3)
    theme.Button(action_row, "Clear", command=clear_all).pack(side="left", padx=3)

    # ------------------------------------------------------------------
    # Restore whatever was queued/paused last time this tool was open.
    # ------------------------------------------------------------------
    for restored in _load_queue_state():
        state["items"].append(restored)
        build_row(restored)
    update_totals()

    # Start watching the clipboard. Anything copied since the watcher last
    # ran (while this tab was closed, or before opening the Hub) is picked up
    # now. Content it has already handled is remembered, so a link you
    # removed doesn't come back just because it's still on the clipboard.
    poll_clipboard()

    # ------------------------------------------------------------------
    # Drag & drop: links dragged from a browser, dropped text, or text /
    # .url / .html / .csv files containing links (one or many).
    # ------------------------------------------------------------------
    def _links_from_text(text):
        found = {}
        for match in _LINK.finditer(text or ""):
            url = normalize_link(match.group().rstrip(".,;:)]}>"))
            if url:
                found[url] = None
        return list(found)

    def _is_binary(path):
        try:
            with open(path, "rb") as fh:
                return b"\0" in fh.read(2_000_000)
        except OSError:
            return True

    def open_lists():
        paths = filedialog.askopenfilenames(title="Open a list of links", filetypes=[
            ("Link lists", " ".join("*" + t for t in LIST_TYPES))])
        if paths:
            on_drop(list(paths), files_only=True)

    def on_drop(items, files_only=False):
        links, bad_files = [], 0
        for it in items:
            if os.path.isfile(it):
                if it.lower().endswith(LIST_TYPES) and not _is_binary(it):
                    try:
                        with open(it, "r", encoding="utf-8", errors="ignore") as fh:
                            links += _links_from_text(fh.read(2_000_000))
                    except OSError:
                        bad_files += 1
                else:
                    bad_files += 1
            elif not files_only and normalize_link(it):
                links += _links_from_text(it)
            else:
                bad_files += 1
        links = list(dict.fromkeys(links))
        if not links:
            status.warning("No links found in what was dropped." if not bad_files
                           else "Drop links, or a .txt file that contains them.")
            return
        added = _enqueue_urls(links, start=False)
        skipped = len(links) - added
        msg = f"Queued {added} link{'s' if added != 1 else ''} from drop."
        if skipped:
            msg += f" {skipped} already in the list."
        if bad_files:
            msg += f" {bad_files} file{'s' if bad_files != 1 else ''} skipped: not a text list of links."
        status.info(msg)

    theme.enable_drop(root, [container], on_drop, highlight=container, text=True)
    theme.Button(action_row, "Open list", command=open_lists).pack(side="left", padx=3)
    container.load = lambda paths: on_drop(paths, files_only=True)

    drain_ui()

    def cleanup():
        state["alive"] = False
        root.after_cancel(state["ui_poll"])
        if state["clipboard_after_id"] is not None:
            root.after_cancel(state["clipboard_after_id"])
            state["clipboard_after_id"] = None
        changed = False
        for it in state["items"]:
            it["cancel_flag"] = False  # let in-flight downloads pause rather than delete on tab switch
            if it["status"] in ("Downloading", "Connecting"):
                it["pause_flag"] = True
                _interrupt(it)
                # The background thread may not get a chance to flip this
                # itself before the process exits, so reflect it now for
                # the on-disk save -- it truly is a paused item, not lost.
                it["status"] = "Paused"
                changed = True
        if changed:
            save_queue()

    return container, cleanup


def receive(page, paths):
    page.load(list(paths))


if __name__ == "__main__":      # the helper process that downloads one page video
    try:
        run_job(sys.argv[1], sys.argv[2])
    except Exception as exc:  # noqa: BLE001
        print(exc, flush=True)
        sys.exit(1)
