"""Social Downloader: save videos and images from Instagram and X (Twitter) links.

Uses yt-dlp first (videos, reels, carousels). If it can't find anything, falls back to the
post's public image/video links (X via the fxtwitter API, Instagram via the page's Open Graph
embed), then to gallery-dl. Instagram often needs a login: choose Firefox under "Login cookies"
and the app borrows that browser's session. This is OFF until you choose it.

Paste an account page (instagram.com/name or x.com/name) and it scrapes the whole account
with gallery-dl into a folder named after the account.

How a job runs (rule 13): every link is downloaded by a helper process (this same file started
with --djinn-worker), never on the screen's thread. Stop kills the helper and everything it
started. A post is first saved into its own hidden, uniquely named folder next to the output
folder and moved in by the screen's thread only if that job is still the current one.
"""
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import tkinter as tk
import urllib.parse
import urllib.request
from pathlib import Path
from tkinter import filedialog, ttk

import aio_djinn
import aio_paths
import theme
from aio_filedialog import folder_var

NAME = "Social Downloader"          # same as "name" in info.json
APP_FILE = globals().get("__file__")
HOSTS = {"instagram.com": "instagram", "x.com": "x", "twitter.com": "x",
         "mobile.twitter.com": "x", "fxtwitter.com": "x", "vxtwitter.com": "x"}
BROWSERS = ("None", "Firefox")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
# The only file types this app saves (must match "makes" in info.json; jpeg counts as jpg).
ALLOWED = ("mp4", "mkv", "webm", "mov", "jpg", "jpeg", "png", "gif", "webp")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RESERVED = {"home", "explore", "i", "search", "notifications", "messages", "settings",
            "compose", "hashtag", "intent", "share", "login", "accounts", "direct", "about",
            "web", "p", "reel", "reels", "tv", "stories", "tos", "privacy"}
IG_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


# ----------------------------------------------------------------------------
# Link helpers (pure)
# ----------------------------------------------------------------------------
def site_of(url):
    """'instagram', 'x', or None for anything else."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    return HOSTS.get(host)


def is_post(url):
    """True for a link to one post (not an account page or the home feed)."""
    path = urllib.parse.urlparse(url).path
    if site_of(url) == "x":
        return bool(re.search(r"/status/\d+", path))
    return bool(re.search(r"/(?:p|reel|reels|tv|stories)/", path))


def parse_urls(text):
    """Every http(s) link in the text, in order, without duplicates."""
    seen, urls = set(), []
    for url in re.findall(r"https?://[^\s<>\"']+", text):
        url = url.rstrip(".,);]")
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def account_of(url):
    """The account name if the link is an account page (not a post or the home feed)."""
    if not site_of(url) or is_post(url):
        return None
    parts = [p for p in urllib.parse.urlparse(url).path.split("/") if p]
    if parts and parts[0].lower() not in RESERVED and re.fullmatch(r"[\w.]+", parts[0]):
        return parts[0]
    return None


def short(exc):
    text = str(exc).strip().splitlines()
    return (text[-1] if text else repr(exc))[:300]


# ----------------------------------------------------------------------------
# What a file really is (rule 1: a file's ending must match its contents)
# ----------------------------------------------------------------------------
def sniff(path):
    """The real type of a picture or video, read from its first bytes, or None."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError:
        return None
    if head[:3] == b"\xff\xd8\xff":
        return "jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp":
        return "mov" if head[8:12] == b"qt  " else "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm" if b"webm" in head else "mkv"
    return None


def unique_path(folder, name):
    """folder/name, or folder/name (2).ext if that exists. Nothing is ever overwritten."""
    stem, ext = os.path.splitext(name)
    path = os.path.join(folder, name)
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{stem} ({n}){ext}")
        n += 1
    return path


def settle(path):
    """Make a saved file honest. Returns (final path or None, note).
    A file that isn't really a picture or video is removed; a wrong ending is corrected."""
    real = sniff(path)
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    ext = "jpg" if ext == "jpeg" else ext
    if real is None or real not in ALLOWED:
        try:
            os.remove(path)
        except OSError:
            pass
        return None, f"{os.path.basename(path)} was not a real picture or video, so it was removed"
    if real == ext:
        return path, ""
    fixed = unique_path(os.path.dirname(path), os.path.splitext(os.path.basename(path))[0] + "." + real)
    os.replace(path, fixed)
    return fixed, ""


# ----------------------------------------------------------------------------
# The helper process: everything slow happens here
# ----------------------------------------------------------------------------
def emit(kind, text=""):
    print(f"{kind} {text}".rstrip(), flush=True)


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def gallery_command(workdir, dest, cookies):
    """gallery-dl with its own settings only: it ignores the person's config files and keeps no cache."""
    conf = os.path.join(workdir, "gallery-dl.json")
    with open(conf, "w", encoding="utf-8") as fh:
        json.dump({"cache": {"file": None}}, fh)
    cmd = [sys.executable, "-m", "gallery_dl", "--config-ignore", "-c", conf, "-D", dest,
           "--filter", "extension in (" + ", ".join(repr(e) for e in ALLOWED) + ")"]
    if cookies:
        cmd += ["--cookies-from-browser", cookies.lower()]
    return cmd


def scrape_account(url, out_dir, workdir, cookies, limit):
    """Whole-account download with gallery-dl straight into out_dir/<account> (site). Files already
    there are skipped. Prints SAVED for each new file."""
    name, site = account_of(url), site_of(url)
    dest = os.path.join(out_dir, f"{name} ({site})")
    os.makedirs(dest, exist_ok=True)
    target = f"https://x.com/{name}/media" if site == "x" else f"https://www.instagram.com/{name}/"
    cmd = gallery_command(workdir, dest, cookies) + ["--sleep", "1-3"]
    if site == "instagram":
        cmd += ["-o", "include=posts,reels"]
    proc = subprocess.Popen(cmd + [target], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    new, old, tail = 0, 0, []
    for line in proc.stdout:
        line = line.strip()
        skipped = line.startswith("# ")  # gallery-dl marks files it already had
        path = line[2:] if skipped else line
        if path and os.path.isfile(path):
            if skipped:
                old += 1
            else:
                final, note = settle(path)
                if final:
                    new += 1
                    emit("SAVED", final)
                elif note:
                    emit("NOTE", note)
            emit("STATUS", f"{name}: {new} new, {old} already downloaded")
            if limit and new + old >= limit:  # reached the limit: stop gallery-dl
                proc.terminate()
                break
        elif line:
            tail = (tail + [line])[-10:]
    proc.wait()
    if any("No module named" in t and "gallery_dl" in t for t in tail):
        raise RuntimeError("gallery-dl is missing. Remove this app and add it again.")
    if not (new + old):
        msg = tail[-1][:200] if tail else "it saved nothing"
        if not cookies:
            msg += " | Tip: choose your browser under Login cookies (and be logged in there)."
        raise RuntimeError(msg)
    emit("NOTE", f"{new} new, {old} already downloaded")


def _files_from(info):
    """Final file paths out of yt-dlp's result (handles carousels/playlists)."""
    if not info:
        return []
    if info.get("entries"):
        return [f for e in info["entries"] for f in _files_from(e)]
    done = [d.get("filepath") for d in info.get("requested_downloads") or []]
    return [f for f in done if f and os.path.exists(f)]


def _with_ytdlp(url, out_dir, cookies):
    import yt_dlp
    opts = {"format": "bv*+ba/b", "merge_output_format": "mp4", "quiet": True,
            "no_warnings": True, "overwrites": False, "noprogress": True,
            "cachedir": False,  # keep everything inside the app's own folders
            "outtmpl": os.path.join(out_dir, "%(uploader|post)s - %(id)s.%(ext)s")}
    if ffmpeg_exe():
        opts["ffmpeg_location"] = ffmpeg_exe()
    if cookies:
        opts["cookiesfrombrowser"] = (cookies.lower(),)

    def hook(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                emit("PCT", f"{min(1.0, (d.get('downloaded_bytes') or 0) / total) * 100:.1f}")

    opts["progress_hooks"] = [hook]
    with yt_dlp.YoutubeDL(opts) as ydl:
        return _files_from(ydl.extract_info(url, download=True))


def _get(url, as_json=False):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read()
    return json.loads(data) if as_json else data.decode("utf-8", "replace")


def _save(url, dest, progress):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while chunk := r.read(64 * 1024):
            f.write(chunk)
            got += len(chunk)
            if total:
                progress(got / total)


def _shortcode(url):
    m = re.search(r"/(?:p|reel|reels|tv)/([\w-]+)", url)
    return m.group(1) if m else None


def _unescape(text):
    """Undo JSON-style escaping (\\u0026, \\/) however many layers deep it is."""
    for _ in range(3):
        if "\\" not in text:
            break
        try:
            text = json.loads('"' + text + '"')
        except ValueError:
            break
    return text


def _ig_embed(code):
    """Public images from the post's embed page (works logged out, public posts only)."""
    import html as htmllib
    page = _get(f"https://www.instagram.com/p/{code}/embed/captioned/")
    urls = [_unescape(raw) for raw in re.findall(r'display_url\\*"\s*:\s*\\*"(.*?)\\*"', page)]
    if not urls:
        for raw in re.findall(r'class="[^"]*EmbeddedMediaImage[^"]*"[^>]*\ssrc="([^"]+)"', page):
            urls.append(htmllib.unescape(raw))
    if not urls:  # last resort: any Instagram-hosted picture that isn't a profile photo
        for raw in re.findall(r'<img[^>]+src="(https://[^"]*(?:cdninstagram|fbcdn)[^"]*)"', page):
            u = htmllib.unescape(raw)
            if "t51.2885-19" not in u and "s150x150" not in u:
                urls.append(u)
    seen = []
    for u in urls:
        if u not in seen:
            seen.append(u)
    if not seen:
        raise RuntimeError("the embed page had no image (private post, or Instagram wants a login)")
    return seen


def _ig_api(code, browser):
    """Every image/video in the post (carousels included) using your browser's login."""
    from yt_dlp.cookies import extract_cookies_from_browser
    jar = extract_cookies_from_browser(browser.lower())
    cookie = "; ".join(f"{c.name}={c.value}" for c in jar if "instagram.com" in (c.domain or ""))
    if "sessionid" not in cookie:
        raise RuntimeError(f"no Instagram login found in {browser} (log in there first)")
    media_id = 0
    for ch in code[:11]:
        media_id = media_id * 64 + IG_ALPHABET.index(ch)
    req = urllib.request.Request(
        f"https://www.instagram.com/api/v1/media/{media_id}/info/",
        headers={"User-Agent": UA, "X-IG-App-ID": "936619743392459", "Cookie": cookie,
                 "X-Requested-With": "XMLHttpRequest"})
    with urllib.request.urlopen(req, timeout=20) as r:
        item = json.loads(r.read())["items"][0]
    out = []
    for m in item.get("carousel_media") or [item]:
        videos = m.get("video_versions") or []
        images = (m.get("image_versions2") or {}).get("candidates") or []
        pick = (videos or images or [{}])[0].get("url")
        if pick:
            out.append(pick)
    if not out:
        raise RuntimeError("Instagram returned no media for this post")
    return out


def _media_urls(url, cookies):
    """(name, direct media URL) pairs found without yt-dlp. Raises with the reason on failure."""
    if site_of(url) == "x":
        m = re.search(r"/status/(\d+)", url)
        if not m:
            raise RuntimeError("not a post link")
        data = _get(f"https://api.fxtwitter.com/i/status/{m.group(1)}", as_json=True)
        media = ((data.get("tweet") or {}).get("media") or {}).get("all") or []
        if not media:
            raise RuntimeError("that post has no photos or videos")
        return [(f"x - {m.group(1)}", item["url"]) for item in media if item.get("url")]
    code = _shortcode(url)
    if not code:
        raise RuntimeError("not a post link")
    reasons, found = [], []
    if cookies:
        try:
            found = _ig_api(code, cookies)
        except Exception as exc:  # noqa: BLE001
            reasons.append(f"login method: {exc}")
    if not found:
        try:
            found = _ig_embed(code)
        except Exception as exc:  # noqa: BLE001
            reasons.append(f"embed method: {exc}")
    if not found:
        raise RuntimeError("; ".join(reasons))
    return [(f"instagram - {code}", u) for u in found]


def _fallback(url, out_dir, cookies):
    files = []
    pairs = _media_urls(url, cookies)
    for i, (name, media) in enumerate(pairs, 1):
        ext = os.path.splitext(urllib.parse.urlparse(media).path)[1].lower()
        if not ext or len(ext) > 5:
            ext = ".jpg"   # a guess: settle() corrects it from the file's real contents
        dest = os.path.join(out_dir, f"{name}_{i}{ext}")
        _save(media, dest, lambda f, i=i: emit("PCT", f"{(i - 1 + f) / len(pairs) * 100:.1f}"))
        files.append(dest)
    return files


def _with_gallery_dl(url, out_dir, workdir, cookies):
    """Last resort: gallery-dl is good at Instagram photo posts."""
    proc = subprocess.run(gallery_command(workdir, out_dir, cookies) + [url], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    out, err = proc.stdout, proc.stderr
    if "No module named" in err and "gallery_dl" in err:
        raise RuntimeError("gallery-dl is missing. Remove this app and add it again.")
    files = []
    for line in out.splitlines():  # it prints each saved path ("# " marks ones already there)
        path = line.strip()[2:] if line.startswith("# ") else line.strip()
        if path and os.path.isfile(path) and path not in files:
            files.append(path)
    if not files:
        lines = [l for l in (err or out).strip().splitlines() if l.strip()]
        raise RuntimeError(lines[-1][:200] if lines else "it saved nothing")
    return files


def fetch_post(url, out_dir, workdir, cookies):
    """Download everything in one post into out_dir. Returns the saved file paths."""
    try:
        files = _with_ytdlp(url, out_dir, cookies)
        if files:
            return files
        error = "yt-dlp found nothing to download."
    except ImportError:
        raise RuntimeError("yt-dlp is missing. Remove this app and add it again.") from None
    except Exception as exc:  # noqa: BLE001
        error = short(exc)
        error = re.sub(r"^(ERROR:\s*)?(\[[^\]]+\]\s*[\w-]*:?\s*)?", "", error) or error
    problems = []
    for name, attempt in (("direct", lambda: _fallback(url, out_dir, cookies)),
                          ("gallery-dl", lambda: _with_gallery_dl(url, out_dir, workdir, cookies))):
        try:  # images, and anything yt-dlp refused
            files = attempt()
            if files:
                return files
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{name}: {short(exc)}")
    error += " | Image fallbacks failed: " + " ; ".join(problems)
    if site_of(url) == "instagram" and not cookies:
        error += " | Tip: choose your browser under Login cookies and try again."
    raise RuntimeError(error)


def worker_main(job):
    """Runs in the helper process. Talks to the screen through lines on stdout."""
    try:
        if job["kind"] == "account":
            scrape_account(job["url"], job["out_dir"], job["workdir"], job["cookies"], job["limit"])
        else:
            files = fetch_post(job["url"], job["staging"], job["workdir"], job["cookies"])
            kept = 0
            for path in files:
                final, note = settle(path)
                if final:
                    kept += 1
                    emit("SAVED", final)
                elif note:
                    emit("NOTE", note)
            if not kept:
                raise RuntimeError("nothing that was downloaded is a picture or video this app can keep")
        emit("DONE")
    except Exception as exc:  # noqa: BLE001
        emit("ERR", short(exc))
        sys.exit(1)


# ----------------------------------------------------------------------------
# Stopping a job and everything it started (rule 13)
# ----------------------------------------------------------------------------
def kill_tree(proc):
    """End the helper and every program it started (ffmpeg, gallery-dl...), at once."""
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=NO_WINDOW, timeout=10)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def child_env():
    env = dict(os.environ)
    # The helper needs the same places to import from, including this app's own packages folder.
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def unsafe_folder(folder):
    """Folders the app must not save into: Djinn Bin's own code, packages and system files."""
    try:
        target = Path(folder).resolve()
        root = aio_paths.AIO_ROOT.resolve()
    except OSError:
        return False
    for bad in (root / "apps", root / "venv", root / "venvs", root / "Files" / "AIO"):
        if target == bad or bad in target.parents:
            return True
    return False


# ----------------------------------------------------------------------------
# Screen
# ----------------------------------------------------------------------------
class Job:
    def __init__(self, number, url, kind):
        self.id, self.url, self.kind = number, url, kind
        self.state = "waiting"      # waiting, running, done, failed, stopped
        self.pct, self.note, self.error = 0.0, "", ""
        self.files, self.tail = [], []
        self.workdir = self.staging = self.dest = None
        self.cookies = self.limit = None
        self.proc = None
        self.parts_before = set()
        self.finished = False       # the helper said DONE


def build(parent, root):
    frame = theme.Frame(parent)
    default = str(aio_paths.tool_dir(NAME, "Output"))
    folder = folder_var(default)
    browser = tk.StringVar(value="None")    # off until the person chooses it
    limit = tk.StringVar(value="")
    jobs, events = [], queue.Queue()
    st = {"current": None, "cleaning": 0, "counter": 0, "after": None, "alive": True}

    def row():  # rows stack upward from the bottom so none get cut off
        r = theme.Frame(frame)
        r.pack(side="bottom", fill="x", padx=14, pady=5)
        return r

    actions, bar, save, options = row(), row(), row(), row()
    theme.Label(frame, "Paste Instagram or X links, one per line (posts, reels, videos, images), "
                       "or an account page to download everything on it. You can also drag a link here.",
                muted=True, wraplength=860, justify="left").pack(anchor="w", padx=14, pady=(10, 6))
    middle = theme.Frame(frame)
    middle.pack(fill="both", expand=True, padx=14)
    links = theme.Text(middle, height=5, wrap="none", undo=True)  # Ctrl+Z works inside the box
    links.pack(fill="both", expand=True)
    results = theme.Listbox(middle, height=6, selectmode="extended")
    results.pack(fill="both", expand=True, pady=(8, 0))
    status = theme.StatusLine(actions)
    confirm = theme.ConfirmBar(frame)

    progress = theme.Progressbar(bar, maximum=100)
    progress.pack(fill="x")

    # ---- the list of jobs on screen -----------------------------------------------------------
    def label(job):
        if job.state == "waiting":
            head = "…   waiting"
        elif job.state == "running":
            head = f"▶   {job.pct:.0f}%"
        elif job.state == "done":
            head = "✓   done"
        elif job.state == "stopped":
            head = "■   stopped"
        else:
            head = "✗   failed"
        tail = job.error if job.state == "failed" else job.note
        return f"  {head}    {job.url[:70]}" + (f"   —   {tail}" if tail else "")

    def redraw():
        picked = {jobs[i].id for i in results.curselection() if i < len(jobs)}
        results.delete(0, "end")
        for index, job in enumerate(jobs):
            results.insert("end", label(job))
            if job.id in picked:
                results.selection_set(index)
        busy = st["current"] is not None
        stop_btn.config(state="normal" if busy else "disabled")
        progress.config(value=st["current"].pct if busy else 0)

    # ---- starting, polling and finishing jobs --------------------------------------------------
    def out_folder():
        path = folder.get().strip().strip('"')
        if not path or not os.path.isabs(path):
            raise OSError("Choose a full folder path to save into.")
        if unsafe_folder(path):
            raise OSError("Pick a folder outside Djinn Bin's own folders.")
        os.makedirs(path, exist_ok=True)
        return path

    def start_next():
        if st["current"] is not None or st["cleaning"] or not st["alive"]:
            return
        job = next((j for j in jobs if j.state == "waiting"), None)
        if job is None:
            redraw()
            return
        try:
            out = out_folder()
            # Every job has its own hidden folder, named with a counter and a random number.
            job.workdir = os.path.join(out, f".djinn-social-{job.id}-{secrets.token_hex(4)}")
            os.makedirs(job.workdir)
            job.staging = job.workdir if job.kind == "post" else None
            if job.kind == "account":
                job.dest = os.path.join(out, f"{account_of(job.url)} ({site_of(job.url)})")
                job.parts_before = ({str(p) for p in Path(job.dest).glob("*.part")}
                                    if os.path.isdir(job.dest) else set())
            payload = {"kind": job.kind, "url": job.url, "out_dir": out, "workdir": job.workdir,
                       "staging": job.staging, "cookies": job.cookies, "limit": job.limit}
            kw = {"start_new_session": True} if os.name != "nt" else {}
            job.proc = subprocess.Popen(
                [sys.executable, APP_FILE, "--djinn-worker", json.dumps(payload)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", env=child_env(), creationflags=NO_WINDOW, **kw)
        except (OSError, TypeError) as exc:
            job.state, job.error = "failed", short(exc)
            if job.workdir:
                shutil.rmtree(job.workdir, ignore_errors=True)
            status.error(f"Could not start: {short(exc)}")
            root.after(0, start_next)
            redraw()
            return
        job.state = "running"
        st["current"] = job
        threading.Thread(target=reader, args=(job,), daemon=True).start()
        schedule()
        status.info(f"Downloading {job.url[:60]}")
        redraw()

    def reader(job):  # background thread: only reads the helper's output, never touches the screen
        for line in job.proc.stdout:
            events.put((job.id, "line", line.rstrip("\r\n")))
        events.put((job.id, "end", job.proc.wait()))

    def schedule():
        if st["after"] is None and st["alive"]:
            st["after"] = root.after(150, poll)

    def poll():
        st["after"] = None
        if not st["alive"] or not frame.winfo_exists():
            return
        try:
            while True:
                number, kind, data = events.get_nowait()
                if kind == "cleaned":   # a stopped job has been cleaned up: the queue may go on
                    st["cleaning"] -= 1
                    start_next()
                    continue
                job = st["current"]
                if job is None or job.id != number or job.state != "running":
                    continue            # something from a job that was stopped: ignore it
                if kind == "line":
                    handle_line(job, data)
                else:
                    finish(job, data)
        except queue.Empty:
            pass
        if st["current"] is not None or st["cleaning"]:
            redraw()
            schedule()

    def handle_line(job, line):
        word, _, rest = line.partition(" ")
        if word == "PCT":
            try:
                job.pct = float(rest)
            except ValueError:
                pass
        elif word == "STATUS":
            job.note = rest
        elif word == "SAVED":
            job.files.append(rest)
        elif word == "NOTE":
            job.note = rest
        elif word == "ERR":
            job.error = rest
        elif word == "DONE":
            job.finished = True
        elif line.strip():
            job.tail = (job.tail + [line.strip()])[-6:]

    def finish(job, code):
        """On the screen's thread, and only for the current job: put the files in their place."""
        st["current"] = None
        placed = []
        try:
            if code == 0 and job.finished:
                if job.kind == "post":
                    out = out_folder()
                    for path in job.files:
                        inside = os.path.normcase(os.path.abspath(os.path.dirname(path)))
                        if os.path.isfile(path) and inside == os.path.normcase(os.path.abspath(job.staging)):
                            target = unique_path(out, os.path.basename(path))
                            os.replace(path, target)    # same drive: instant, and never overwrites
                            placed.append(target)
                    job.files = placed
                    if not placed:
                        raise OSError("nothing was saved")
                job.state = "done"
                count = len(job.files)
                job.note = (f"{count} file(s) saved" if job.kind == "post" else job.note) or "done"
            else:
                job.state = "failed"
                job.error = job.error or (job.tail[-1][:200] if job.tail else "the download stopped unexpectedly")
        except OSError as exc:
            job.state, job.error = "failed", short(exc)
        shutil.rmtree(job.workdir, ignore_errors=True)   # only this job's own folder
        progress.config(value=0)
        if job.state == "done":
            status.success(f"Finished: {job.note}")
        else:
            status.error(f"Failed: {job.error[:120]}")
        redraw()
        start_next()

    # ---- buttons -------------------------------------------------------------------------------
    def add():
        urls = parse_urls(links.get("1.0", "end"))
        if not urls:
            status.warning("Paste at least one Instagram or X link.")
            return
        bad = [u for u in urls if not site_of(u)]
        if bad:
            status.warning(f"Only Instagram and X links work here: {bad[0][:60]}")
            return
        other = [u for u in urls if not account_of(u) and not is_post(u)]
        if other:
            status.warning("That link isn't a post or an account page: " + other[0][:50])
            return
        n = limit.get().strip()
        if n and not n.isdigit():
            status.warning("The file limit must be a number (or blank for all).")
            return
        try:
            out_folder()
        except OSError as exc:
            status.warning(str(exc))
            return
        queued = {j.url for j in jobs if j.state in ("waiting", "running")}
        fresh = [u for u in urls if u not in queued]
        for url in fresh:
            st["counter"] += 1
            job = Job(st["counter"], url, "account" if account_of(url) else "post")
            job.cookies = browser.get() if browser.get() != "None" else None
            job.limit = int(n) if (n and job.kind == "account") else None
            jobs.append(job)
        links.delete("1.0", "end")
        if len(fresh) < len(urls):
            status.info(f"{len(urls) - len(fresh)} link(s) were already in the list.")
        redraw()
        start_next()

    def cleanup_after_kill(job):
        """Background thread: wait for the killed helper, then remove only what this job made."""
        try:
            job.proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            kill_tree(job.proc)
        if job.workdir:
            shutil.rmtree(job.workdir, ignore_errors=True)
        if job.dest and os.path.isdir(job.dest):
            for part in Path(job.dest).glob("*.part"):   # half-finished files this job started
                if str(part) not in job.parts_before:
                    try:
                        part.unlink()
                    except OSError:
                        pass

    def stop():
        job = st["current"]
        if job is None:
            status.set("Nothing is running.", "muted")
            return
        st["current"] = None
        job.state = "stopped"
        job.note = (f"{len(job.files)} file(s) already saved were kept" if job.kind == "account"
                    else "stopped, nothing half-finished left behind")
        for other in jobs:
            if other.state == "waiting":
                other.state, other.note = "stopped", "cancelled"
        kill_tree(job.proc)
        st["cleaning"] += 1

        def worker():  # background thread: it never touches the screen, it only leaves a note
            cleanup_after_kill(job)
            events.put((0, "cleaned", None))

        threading.Thread(target=worker, daemon=True).start()
        schedule()
        progress.config(value=0)
        status.warning("Stopped.")
        redraw()

    def clear():
        """Clear the links box and the finished lines. Files on disk are never touched."""
        def do():
            links.delete("1.0", "end")
            jobs[:] = [j for j in jobs if j.state in ("waiting", "running")]
            status.clear()
            redraw()
        finished = [j for j in jobs if j.state in ("done", "failed", "stopped")]
        if not links.get("1.0", "end").strip() and not finished:
            status.set("Nothing to clear.", "muted")
            return
        confirm.ask("Clear the links and the results list? Saved files are not touched, "
                    "but the typed links and this list can't be brought back.", on_yes=do,
                    pack_kw=dict(side="bottom", fill="x", padx=14, pady=(0, 6)))

    def browse():
        chosen = filedialog.askdirectory(initialdir=folder.get())
        if chosen:
            folder.set(chosen)

    def open_folder():
        try:
            path = out_folder()
            if os.name == "nt":
                os.startfile(path)  # noqa: S606
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
        except OSError as exc:
            status.error(str(exc))

    def sendable():
        picked = [jobs[i] for i in results.curselection() if i < len(jobs)]
        chosen = picked or [j for j in jobs if j.state == "done"]
        return [p for j in chosen if j.state == "done" for p in j.files if os.path.isfile(p)]

    # ---- layout --------------------------------------------------------------------------------
    theme.Button(options, "Clear", command=clear).pack(side="left", padx=(0, 16))
    theme.Label(options, "Login cookies from").pack(side="left", padx=(0, 6))
    ttk.Combobox(options, textvariable=browser, values=BROWSERS, state="readonly",
                 width=9).pack(side="left")
    theme.Label(options, "Account pages: newest").pack(side="left", padx=(16, 6))
    theme.Entry(options, textvariable=limit, width=6).pack(side="left")
    theme.Label(options, "files (blank = all)", muted=True).pack(side="left", padx=(6, 0))

    theme.Label(save, "Save to:").pack(side="left", padx=(0, 8))
    for text, command in (("Open Folder", open_folder), ("Browse…", browse)):
        theme.Button(save, text, command=command).pack(side="right", padx=(8, 0))
    theme.Entry(save, textvariable=folder).pack(side="left", fill="x", expand=True)

    go_btn = theme.Button(actions, "Download", kind="primary", command=add)
    go_btn.pack(side="right", padx=(8, 0))
    stop_btn = theme.Button(actions, "Stop", kind="danger", command=stop, state="disabled")
    stop_btn.pack(side="right", padx=(8, 0))
    aio_djinn.send_button(actions, sendable).pack(side="right", padx=(8, 0))
    status.pack(side="left")

    def dropped(items):  # a link dragged from a browser arrives as text
        urls = parse_urls("\n".join(items))
        if not urls:
            status.warning("Drop an Instagram or X link here.")
            return
        links.insert("end", "\n".join(urls) + "\n")
        status.info(f"Added {len(urls)} link(s). Press Download.")

    theme.enable_drop(root, [frame], dropped, text=True)

    def stop_function():
        """Called when the person leaves: end the job and remove only its own folder."""
        st["alive"] = False
        if st["after"] is not None:
            try:
                root.after_cancel(st["after"])
            except Exception:  # noqa: BLE001
                pass
        job = st["current"]
        st["current"] = None
        if job is not None:
            kill_tree(job.proc)
            cleanup_after_kill(job)

    return frame, stop_function


if __name__ == "__main__" and len(sys.argv) > 2 and sys.argv[1] == "--djinn-worker":
    worker_main(json.loads(sys.argv[2]))
