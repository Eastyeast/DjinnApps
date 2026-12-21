"""Reverse Image Search: search Google, Yandex and TinEye by image address or by a picture file.

A picture file has to be uploaded to a temporary public host (Litterbox, deleted after 1 hour)
because the search engines only take an address. Nothing is uploaded without asking first.
PimEyes and FaceCheck.id are only opened in the browser; you upload there yourself.
"""
import os
import subprocess
import sys
import time
import tkinter as tk
import urllib.parse
import webbrowser
from tkinter import filedialog, messagebox

from PIL import Image, ImageTk

import aio_paths
import theme

FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".bmp": "BMP",
           ".webp": "WEBP", ".gif": "GIF", ".tif": "TIFF", ".tiff": "TIFF"}
HOST_NAME = "litterbox.catbox.moe"
LINK_LIFE = 55 * 60  # the upload lives 1 hour; upload again a little before that

# Runs in its own process, so Stop can end it at once.
UPLOADER = r'''
import sys, uuid, urllib.request
path, ending = sys.argv[1], sys.argv[2]
mark = uuid.uuid4().hex
body = b""
for name, value in (("reqtype", "fileupload"), ("time", "1h")):
    body += f'--{mark}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
body += (f'--{mark}\r\nContent-Disposition: form-data; name="fileToUpload"; filename="image{ending}"\r\n'
         'Content-Type: application/octet-stream\r\n\r\n').encode()
with open(path, "rb") as f:
    body += f.read()
body += f"\r\n--{mark}--\r\n".encode()
request = urllib.request.Request(
    "https://litterbox.catbox.moe/resources/internals/api.php", data=body,
    headers={"Content-Type": f"multipart/form-data; boundary={mark}",
             "User-Agent": "Mozilla/5.0 (Djinn Bin reverse image search)"})
with urllib.request.urlopen(request, timeout=60) as reply:
    print(reply.read().decode("utf-8", "ignore").strip())
'''


def check_file(path):
    """The one check for Open, drop and Send to. Returns why not, or None if it is fine."""
    ending = os.path.splitext(path)[1].lower()
    if ending not in FORMATS:
        return "That is not a picture type this app takes (png, jpg, bmp, webp, gif, tiff)."
    try:
        with Image.open(path) as picture:
            found = picture.format
            picture.verify()
    except Exception:  # noqa: BLE001 - anything unreadable is refused
        return "That file is damaged or is not really a picture."
    if found == "MPO":  # many phone photos
        found = "JPEG"
    if found != FORMATS[ending]:
        return f"The name ends in {ending}, but the file is really {found}."
    return None


def engine_urls(image_url):
    q = urllib.parse.quote(image_url, safe="")
    return {"Google": f"https://lens.google.com/uploadbyurl?url={q}",
            "Yandex": f"https://yandex.com/images/search?rpt=imageview&url={q}",
            "TinEye": f"https://tineye.com/search?url={q}"}


def build(parent, root):
    page = theme.Frame(parent)
    state = {"path": None, "link": None, "link_time": 0.0, "photo": None,
             "job": None, "after": None}

    theme.Title(page, "Reverse Image Search", size=14).pack(anchor="w", padx=16, pady=(10, 4))
    theme.Label(page, "Search Google, Yandex and TinEye by address or by picture file. "
                      "PimEyes and FaceCheck.id open in the browser for face searches.",
                muted=True, wraplength=760, justify="left").pack(anchor="w", padx=16, pady=(0, 10))
    status = theme.Label(page, "", muted=True, wraplength=760, justify="left")
    status.pack(side="bottom", anchor="w", padx=16, pady=(0, 10))

    def say(text, color=None):
        status.config(text=text, fg=color or theme.FG_MUTED)

    def open_web(url):
        try:
            webbrowser.open(url, new=2)
        except Exception as exc:  # noqa: BLE001
            say(f"Could not open the browser: {exc}", theme.DANGER)

    def open_engines(name, image_url):
        urls = engine_urls(image_url)
        for key in (urls if name == "All" else [name]):
            open_web(urls[key])

    # ---- by address ----
    theme.Label(page, "Search by image address", bold=True).pack(anchor="w", padx=16)
    url_row = theme.Frame(page)
    url_row.pack(fill="x", padx=16, pady=4)
    url_var = tk.StringVar(master=page)
    aio_paths.remember_text("Reverse Image Search", "url_var", url_var)
    theme.Entry(url_row, textvariable=url_var).pack(side="left", fill="x", expand=True, padx=(0, 8))

    def by_address(name):
        target = url_var.get().strip()
        if not target:
            say("Paste an image address first.", theme.WARNING)
            return
        if not target.startswith(("http://", "https://")):
            target = "https://" + target
        open_engines(name, target)

    url_buttons = theme.Frame(page)
    url_buttons.pack(fill="x", padx=16, pady=(0, 10))
    for name in ("All", "Google", "Yandex", "TinEye"):
        theme.Button(url_buttons, "All engines" if name == "All" else name,
                     lambda n=name: by_address(n),
                     kind="primary" if name == "All" else "default").pack(side="left", padx=(0, 6))

    # ---- by file ----
    theme.Label(page, "Search by picture file", bold=True).pack(anchor="w", padx=16)
    file_row = theme.Frame(page)
    file_row.pack(fill="x", padx=16, pady=4)
    file_label = theme.Label(file_row, "No picture chosen. Open one or drop it here.", muted=True)

    buttons = theme.Frame(page)
    buttons.pack(fill="x", padx=16, pady=(0, 6))
    engine_buttons = []
    preview = theme.Label(page, "")
    preview.pack(anchor="w", padx=16, pady=6)

    def set_busy(busy):
        for button in engine_buttons:
            button.config(state="disabled" if busy else "normal")
        stop_button.config(state="normal" if busy else "disabled")

    def cancel_job():
        job, state["job"] = state["job"], None
        if state["after"]:
            root.after_cancel(state["after"])
            state["after"] = None
        if job and job.poll() is None:
            job.kill()
            job.wait()

    def stop():
        if state["job"]:
            cancel_job()
            set_busy(False)
            say("Stopped. The search was not opened.")

    def load(path):
        problem = check_file(path)
        if problem:
            say(problem, theme.DANGER)
            return
        stop()
        state.update(path=path, link=None)
        with Image.open(path) as picture:
            picture.thumbnail((240, 240))
            state["photo"] = ImageTk.PhotoImage(picture.convert("RGBA"), master=page)
        preview.config(image=state["photo"])
        file_label.config(text=os.path.basename(path), fg=theme.FG)
        say("")

    def browse():
        path = filedialog.askopenfilename(
            parent=root, title="Choose a picture",
            filetypes=[("Pictures", "*.png *.jpg *.jpeg *.bmp *.webp *.gif *.tif *.tiff")])
        if path:
            load(path)

    def clear():  # forgets what is on screen; never touches files
        stop()
        state.update(path=None, link=None, photo=None)
        url_var.set("")
        preview.config(image="")
        file_label.config(text="No picture chosen. Open one or drop it here.", fg=theme.FG_MUTED)
        say("")

    def by_file(name):
        if state["job"]:
            return
        path = state["path"]
        if not path:
            say("Choose a picture first.", theme.WARNING)
            return
        problem = check_file(path)
        if problem:
            say(problem, theme.DANGER)
            return
        if state["link"] and time.time() - state["link_time"] < LINK_LIFE:
            open_engines(name, state["link"])
            return
        if not messagebox.askyesno(
                "Upload this picture?",
                f"The search engines need a web address, so the picture is uploaded to {HOST_NAME}. "
                "Anyone who has the link can see it. It is deleted after 1 hour. Upload it?",
                parent=root):
            return
        ending = os.path.splitext(path)[1].lower()
        try:
            job = subprocess.Popen(
                [sys.executable, "-c", UPLOADER, path, ending], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            say(f"Could not start the upload: {exc}", theme.DANGER)
            return
        state["job"] = job
        set_busy(True)
        say("Uploading...")

        def check():
            if state["job"] is not job:
                return
            if job.poll() is None:
                state["after"] = root.after(150, check)
                return
            out, err = job.communicate()
            state["job"], state["after"] = None, None
            set_busy(False)
            link = out.strip()
            if job.returncode or not link.startswith("https://"):
                why = (err.strip().splitlines() or [link[:150] or "no answer"])[-1]
                say(f"The upload failed: {why}", theme.DANGER)
                return
            state.update(link=link, link_time=time.time())
            say("Uploaded. Opening the search...", theme.ACCENT)
            open_engines(name, link)

        state["after"] = root.after(150, check)

    theme.Button(file_row, "Open", browse, kind="primary").pack(side="left")
    theme.Button(file_row, "Clear", clear).pack(side="left", padx=6)
    file_label.pack(side="left", padx=6)
    for name in ("All", "Google", "Yandex", "TinEye"):
        button = theme.Button(buttons, "All engines" if name == "All" else name,
                              lambda n=name: by_file(n),
                              kind="primary" if name == "All" else "default")
        button.pack(side="left", padx=(0, 6))
        engine_buttons.append(button)
    stop_button = theme.Button(buttons, "Stop", stop, kind="danger", state="disabled")
    stop_button.pack(side="left", padx=(0, 6))
    for label, site in (("PimEyes", "https://pimeyes.com/en"), ("FaceCheck.id", "https://facecheck.id/")):
        theme.Button(buttons, label, lambda s=site: open_web(s)).pack(side="left", padx=(0, 6))

    theme.enable_drop(root, [page], lambda paths: paths and load(paths[0]))
    page.load = load
    return page, cancel_job


def receive(page, paths):
    page.load(paths[0])
