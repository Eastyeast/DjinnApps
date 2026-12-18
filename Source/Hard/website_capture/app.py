"""Website Capture: save a web page as a PNG/JPG screenshot or a PDF (headless Chromium).

Needs the Playwright package (Djinn Bin adds it) and its browser. Click "Install Browser"
once: the browser (about 150 MB) is saved in Files/Website Capture/browser inside Djinn Bin.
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

FORMATS = ("PNG", "JPG", "PDF")
PAPERS = ("A4", "Letter", "Legal", "A3")
NEED_BROWSER = "The browser isn't installed yet. Click Install Browser."

# Scroll down the page once so lazy-loaded images appear, then back to the top.
SCROLL_JS = """async () => {
  const step = Math.max(400, innerHeight / 2);
  for (let y = 0; y < document.documentElement.scrollHeight && y < 30000; y += step) {
    scrollTo(0, y);
    await new Promise(r => setTimeout(r, 120));
  }
  scrollTo(0, 0);
  await new Promise(r => setTimeout(r, 300));
}"""


def normalize(token):
    """A clean http(s) address, or None. Adds https:// when it's missing."""
    token = token.strip().rstrip(".,);]")
    if not token:
        return None
    if "://" not in token:
        token = "https://" + token
    parts = urllib.parse.urlparse(token)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not ("." in host or host == "localhost"):
        return None
    return token


def parse_urls(text):
    urls = []
    for token in text.split():
        url = normalize(token)
        if url and url not in urls:
            urls.append(url)
    return urls


def explain(exc):
    """A short, readable version of a Playwright error."""
    msg = str(exc).strip()
    first = msg.splitlines()[0] if msg else repr(exc)
    if "Executable doesn't exist" in msg or "playwright install" in msg:
        return NEED_BROWSER
    if "shared libraries" in msg or "install-deps" in msg or "missing dependencies" in msg:
        return ("Chromium is missing system libraries (Linux). Add app shows the command to run; "
                "it is listed under Linux libraries for the browser.")
    if "ERR_NAME_NOT_RESOLVED" in msg:
        return "Couldn't find that site. Check the address."
    if "Timeout" in msg:
        if "screenshot" in msg:
            return ("Saving the image took too long. Very long pages can be slow as "
                    "one image; try untick Full page, or save as PDF.")
        if "pdf" in msg.lower():
            return "Saving the PDF took too long."
        return "The page took too long to load."
    return first[:200]


TALL = 8000        # taller than this (px) gets captured in pieces
MAX_HEIGHT = 50000  # stop here so the image stays a sane size
TILE = 1000        # height of each piece

HIDE_FIXED_JS = """() => {
  for (const el of document.querySelectorAll('*')) {
    const pos = getComputedStyle(el).position;
    if (pos === 'fixed' || pos === 'sticky') el.style.setProperty('visibility', 'hidden', 'important');
  }
}"""


def tiled_screenshot(page, out, fmt, width, height):
    """Shoot a tall page one screen at a time and join the pieces.

    One giant screenshot makes Chromium stall on long pages; screen-sized
    pieces are quick. Returns True if the page had to be cut at MAX_HEIGHT.
    """
    import io
    from PIL import Image
    total = min(height, MAX_HEIGHT)
    page.set_viewport_size({"width": width, "height": TILE})
    sheet = Image.new("RGB", (width, total), "white")
    y = 0
    while y < total:
        page.evaluate("y => scrollTo(0, y)", y)
        page.wait_for_timeout(150)
        top = int(page.evaluate("() => scrollY"))  # the browser may stop short at the bottom
        tile = Image.open(io.BytesIO(page.screenshot(animations="disabled", caret="hide",
                                                     timeout=60000))).convert("RGB")
        sheet.paste(tile.crop((0, 0, width, min(tile.height, total - top))), (0, top))
        if y == 0:
            page.evaluate(HIDE_FIXED_JS)  # keep sticky headers from repeating in every piece
        if top + tile.height >= total:
            break
        y = top + tile.height
    if fmt == "JPG":
        sheet.save(out, "JPEG", quality=90)
    else:
        sheet.save(out, "PNG")
    return height > MAX_HEIGHT


def capture(url, out, fmt, width, wait, full, paper, print_layout):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.goto(url, wait_until="load", timeout=45000)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass  # chatty pages never go idle; that's fine
            if wait > 0:
                page.wait_for_timeout(int(wait * 1000))
            if full or fmt == "PDF":
                try:
                    page.evaluate(SCROLL_JS)
                except Exception:
                    pass
            if fmt == "PDF":
                if not print_layout:
                    page.emulate_media(media="screen")  # look like the page does on screen
                page.pdf(path=out, format=paper, print_background=True)  # no timeout option
            else:
                height = int(page.evaluate("() => document.documentElement.scrollHeight"))
                if full and height > TALL:
                    return tiled_screenshot(page, out, fmt, width, height)
                # Tall full-page shots are big images; 30 s (the default) isn't
                # always enough. Frozen animations also stop Chromium waiting on them.
                shot = {"path": out, "full_page": full, "timeout": 180000,
                        "animations": "disabled", "caret": "hide"}
                if fmt == "JPG":
                    shot.update(type="jpeg", quality=90)
                page.screenshot(**shot)
        finally:
            browser.close()


def run_job(spec):
    """Runs in the job's own process. Prints lines the app understands: STATUS, NOTE, FILE, ERROR."""
    print("STATUS Capturing…", flush=True)
    if capture(spec["url"], spec["out"], spec["kind"], spec["width"], spec["wait"], spec["full"],
               spec["paper"], spec["print_layout"]):
        print("NOTE  (very long page: stopped at 50,000 px)", flush=True)
    print("FILE " + spec["out"], flush=True)


def _child_main():
    def stop(*_):
        os._exit(130)      # stopped: end now. The browser notices its helper is gone and closes itself.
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
import theme
from aio_filedialog import folder_var
from aio_paths import FILES_ROOT, tool_dir

TOOL = "Website Capture"


def browser_dir():
    """Where the browser lives: inside this app's own folder, never in the person's home."""
    return str(FILES_ROOT / TOOL / "browser")


def browser_installed():
    try:
        return any(n.lower().startswith("chromium") for n in os.listdir(browser_dir()))
    except OSError:
        return False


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
        self.confirm = theme.ConfirmBar(page)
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
        self.confirm.ask(f"Remove {len(finished)} finished job(s) from the list? The saved files stay.",
                         on_yes=self._clear_finished, confirm_text="Remove",
                         pack_kw=dict(side="bottom", fill="x", padx=14, pady=5, after=self.row))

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
    fmt = tk.StringVar(value="PNG")
    paper = tk.StringVar(value="A4")
    width = tk.StringVar(value="1280")
    wait = tk.StringVar(value="2")
    full_page = tk.BooleanVar(value=True)
    print_layout = tk.BooleanVar(value=False)

    def row():  # rows stack upward from the bottom so none get cut off
        r = theme.Frame(frame)
        r.pack(side="bottom", fill="x", padx=14, pady=5)
        return r

    actions, bar, save, checks, options = row(), row(), row(), row(), row()
    theme.Label(frame, "Paste website addresses, one per line.",
                muted=True).pack(anchor="w", padx=14, pady=(10, 6))
    middle = theme.Frame(frame)
    middle.pack(fill="both", expand=True, padx=14)
    # autoseparators=False: Clear, Paste and Add each become ONE Undo step
    links = theme.Text(middle, height=5, wrap="none", undo=True, autoseparators=False)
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

    def clear():  # Undo brings the addresses back
        if not current_text():
            return
        as_one_step(lambda: links.delete("1.0", "end"))
        status.clear()

    def typed(event):
        if event.keysym in ("space", "Return"):  # a new Undo step at each word or line
            links.edit_separator()

    links.bind("<KeyRelease>", typed)

    theme.Label(options, "Save as").pack(side="left", padx=(0, 6))
    ttk.Combobox(options, textvariable=fmt, values=FORMATS, state="readonly",
                 width=6).pack(side="left", padx=(0, 14))
    theme.Label(options, "Paper (PDF)").pack(side="left", padx=(0, 6))
    ttk.Combobox(options, textvariable=paper, values=PAPERS, state="readonly",
                 width=7).pack(side="left", padx=(0, 14))
    theme.Label(options, "Width").pack(side="left", padx=(0, 4))
    theme.Entry(options, textvariable=width, width=6).pack(side="left", padx=(0, 14))
    theme.Label(options, "Extra wait (s)").pack(side="left", padx=(0, 4))
    theme.Entry(options, textvariable=wait, width=4).pack(side="left")
    theme.Checkbutton(checks, text="Full page (images)", variable=full_page).pack(
        side="left", padx=(0, 16))
    theme.Checkbutton(checks, text="Use the site's print layout (PDF)", variable=print_layout).pack(
        side="left")

    progress = theme.Progressbar(bar, mode="determinate", maximum=100, value=0)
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

    def add():
        urls = parse_urls(current_text())
        if not urls:
            status.warning("Paste at least one website address.")
            return
        try:
            w, delay = int(float(width.get())), float(wait.get())
            if w < 200 or delay < 0:
                raise ValueError
        except ValueError:
            status.warning("Width must be 200 or more, and the wait can't be negative.")
            return
        if not browser_installed():
            status.warning(NEED_BROWSER)
            return
        out_dir = folder.get().strip() or default
        opts = {"kind": fmt.get(), "width": w, "wait": delay, "full": full_page.get(),
                "paper": paper.get(), "print_layout": print_layout.get()}
        for url in urls:
            host = re.sub(r"[^\w.-]+", "_", urllib.parse.urlparse(url).hostname or "page")
            name = f"{host}_{time.strftime('%Y%m%d_%H%M%S')}.{opts['kind'].lower()}"
            queue.add(url, out_dir, lambda job, url=url, name=name, o=opts: dict(
                o, url=url, out=os.path.join(job["staging"], name)))
        as_one_step(lambda: links.delete("1.0", "end"))   # Undo brings the addresses back
        status.info(f"{len(urls)} added to the queue.")

    queue = JobQueue(root, frame, results, status, progress, actions, add,
                     extra_env=lambda: {"PLAYWRIGHT_BROWSERS_PATH": browser_dir()})

    # ---- installing the browser (only when the person asks, and only into our own folder) ------------
    inst = {"proc": None, "lines": _queue.Queue(), "tick": None, "cancelled": False, "reader": None}
    install_ask = theme.ConfirmBar(frame)

    def install_ready():
        return inst["proc"] is not None

    def install_reader(proc):  # helper thread: never touches Tk
        try:
            for line in proc.stdout:
                inst["lines"].put(line.rstrip("\r\n"))
        except Exception:
            pass
        inst["lines"].put(None)

    def install_poll():
        proc = inst["proc"]
        if proc is None:
            return
        done = False
        try:
            while True:
                line = inst["lines"].get_nowait()
                if line is None:
                    done = True
                    break
                text = line.strip()
                if text:
                    inst["last"] = text
                    if text.startswith("Error") and "first_error" not in inst:
                        inst["first_error"] = text
                found = re.search(r"(\d+)%", line)
                if found:
                    status.info(f"Installing the browser… {found.group(1)}%")
        except _queue.Empty:
            pass
        if done:
            code = proc.wait()
            inst["proc"] = None
            install.config(text="Install Browser")
            if inst["cancelled"]:
                status.set("Install cancelled.", "muted")
            elif code == 0:
                status.success("Browser installed. You're ready to capture.")
            else:
                last = inst.get("first_error") or inst.get("last", "")
                if "No module named playwright" in last:
                    last = "Playwright isn't installed. Add the app again so Djinn Bin can add it."
                elif any(k in last.lower() for k in ("download", "enotfound", "getaddrinfo", "econn", "network", "timed out")):
                    last = "Couldn't download the browser. Check your internet connection and try again."
                status.error(f"Install failed: {last[:160]}")
            return
        inst["tick"] = root.after(150, install_poll)

    def do_install():
        os.makedirs(browser_dir(), exist_ok=True)
        inst.update(cancelled=False, last="")
        inst.pop("first_error", None)
        status.info("Installing the browser (one time, about 150 MB)…")
        try:
            inst["proc"] = start_child([python_exe(), "-m", "playwright", "install", "chromium"],
                                       child_env({"PLAYWRIGHT_BROWSERS_PATH": browser_dir()}))
        except OSError as exc:
            inst["proc"] = None
            status.error(f"Couldn't start the install: {exc}")
            return
        inst["reader"] = threading.Thread(target=install_reader, args=(inst["proc"],), daemon=True)
        inst["reader"].start()
        install.config(text="Cancel Install")
        inst["tick"] = root.after(150, install_poll)

    def install_browser():
        if install_ready():                 # the same button cancels
            inst["cancelled"] = True
            end_child(inst["proc"], hard=True)
            status.set("Cancelling…", "muted")
            return
        install_ask.ask(f"Download the browser (about 150 MB) into Files/{TOOL}/browser?",
                        on_yes=do_install, confirm_text="Download",
                        pack_kw=dict(side="bottom", fill="x", padx=14, pady=5, after=actions))

    install = theme.Button(checks, "Install Browser", command=install_browser)
    install.pack(side="right")
    theme.Button(checks, "Paste", command=paste).pack(side="right", padx=(0, 8))
    theme.Button(checks, "Clear", command=clear).pack(side="right", padx=(0, 8))
    theme.Button(checks, "Redo", command=lambda: undo_redo(links.edit_redo)).pack(side="right", padx=(0, 8))
    theme.Button(checks, "Undo", command=lambda: undo_redo(links.edit_undo)).pack(side="right", padx=(0, 8))
    status.pack(side="left")
    if not browser_installed():
        status.set(NEED_BROWSER, "warning")

    def dropped(items):
        """A web address dragged in from a browser (or a link text) is added to the list."""
        good = [u for u in (normalize(i) for i in items) if u]
        if not good:
            status.warning("Drop a web address here.")
            return
        add_text("\n".join(good))
        status.clear()

    theme.enable_drop(root, [frame], dropped, text=True)

    def leave():
        queue.close()
        if inst["proc"] is not None:
            inst["cancelled"] = True
            end_child(inst["proc"], hard=True)
            try:
                inst["proc"].wait(timeout=1)
            except Exception:
                pass
            if inst["reader"] is not None:
                inst["reader"].join(timeout=1.0)
            inst["proc"] = None
        if inst["tick"] is not None:
            try:
                root.after_cancel(inst["tick"])
            except Exception:
                pass

    return frame, leave
