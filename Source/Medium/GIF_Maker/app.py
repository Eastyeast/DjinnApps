"""GIF Maker: from one video/GIF, or from a set of pictures."""
import json, os, re, threading, time, uuid
from pathlib import Path

import aio_djinn
import aio_paths
import theme
from tkinter import filedialog

NAME = "GIF Maker"
IMAGES = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
VIDEOS = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".gif")
WIDTH, SECONDS, MIN_LEN, MAX_FRAMES = 480, 0.5, 0.1, 600


def check(paths):
    """The ONE gate for Open, Add, drop, Send to and restore. Returns (files, problem)."""
    out = []
    for p in map(os.path.abspath, paths):
        ext, name = os.path.splitext(p)[1].lower(), os.path.basename(p)
        try:
            with open(p, "rb") as f:
                h = f.read(16)
        except OSError:
            return [], f"Could not read {name}."
        ok = {".png": h.startswith(b"\x89PNG"), ".jpg": h.startswith(b"\xff\xd8"),
              ".jpeg": h.startswith(b"\xff\xd8"), ".bmp": h.startswith(b"BM"),
              ".webp": h[:4] == b"RIFF" and h[8:12] == b"WEBP", ".gif": h.startswith(b"GIF8"),
              ".avi": h[:4] == b"RIFF" and h[8:11] == b"AVI",
              ".mkv": h.startswith(b"\x1aE\xdf\xa3"), ".webm": h.startswith(b"\x1aE\xdf\xa3"),
              ".mp4": h[4:8] == b"ftyp", ".m4v": h[4:8] == b"ftyp",
              ".mov": h[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")}.get(ext)
        if not ok:
            return [], f"{name} is not a picture or video this app can use."
        try:
            if ext in IMAGES:
                from PIL import Image
                with Image.open(p) as image:
                    expected = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG",
                                ".bmp": "BMP", ".webp": "WEBP"}[ext]
                    if image.format != expected:
                        raise ValueError("wrong image type")
                    image.verify()
                with Image.open(p) as image:
                    image.load()
            else:
                import cv2
                cap = cv2.VideoCapture(p)
                try:
                    if not cap.isOpened() or not cap.read()[0]:
                        raise ValueError("unreadable video")
                finally:
                    cap.release()
        except Exception:
            return [], f"{name} is damaged or cannot be opened."
        out.append(p)
    if len(out) > 1 and any(p.lower().endswith(VIDEOS) for p in out):
        return [], "Use one video or GIF on its own, or only pictures."
    return out, "" if out else "No files found."


def bad_mix(paths):
    """A video or GIF only works on its own."""
    return len(paths) > 1 and any(p.lower().endswith(VIDEOS) for p in paths)


def is_video(files):
    return len(files) == 1 and files[0].lower().endswith(VIDEOS)


def render(s, out, stop, progress=lambda n: None):
    """Write the GIF described by s to out. Returns False if stopped."""
    import cv2
    from PIL import Image, ImageOps
    colors = int(round(16 + (s["quality"] - 1) / 99 * 240))
    frames = []

    def add(img):
        frames.append(img.quantize(colors=colors))
        progress(len(frames))

    if is_video(s["files"]):
        cap = cv2.VideoCapture(s["files"][0])
        try:
            rate = cap.get(cv2.CAP_PROP_FPS) or 30.0
            index, when = 0, s["start"]
            wanted = max(1, round((s["end"] - s["start"]) * s["fps"]))
            if wanted > MAX_FRAMES:
                raise ValueError(f"Too long: {wanted} frames. Shorten it or lower the FPS.")
            while len(frames) < wanted and not stop.is_set():
                ok, data = cap.read()
                if not ok:
                    break
                at, index = index / rate, index + 1
                if at + 1e-6 < when:
                    continue
                img = Image.fromarray(cv2.cvtColor(data, cv2.COLOR_BGR2RGB))
                if s["crop"]:
                    x0, y0, x1, y1 = s["crop"]
                    img = img.crop((int(x0 * img.width), int(y0 * img.height),
                                    int(x1 * img.width), int(y1 * img.height)))
                img = img.resize((WIDTH, max(1, round(img.height * WIDTH / img.width))), Image.LANCZOS)
                while at + 1e-6 >= when and len(frames) < wanted:  # repeat if FPS beats the source
                    add(img)
                    when += 1 / s["fps"]
        finally:
            cap.release()
        ms = max(20, round(1000 / s["fps"]))
    else:
        size = None
        for path in s["files"]:
            if stop.is_set():
                break
            with Image.open(path) as src:
                img = ImageOps.exif_transpose(src).convert("RGB")
            size = size or (WIDTH, max(1, round(img.height * WIDTH / img.width)))
            add(ImageOps.pad(img, size))
        ms = int(SECONDS * 1000)
    if stop.is_set():
        return False
    if not frames:
        raise ValueError("No frames could be read.")
    frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:], duration=ms, loop=0)
    return not stop.is_set()


def build(parent, root):
    import cv2
    from PIL import Image, ImageOps, ImageTk

    home = aio_paths.tool_dir(NAME)
    draft, opened = home / "draft.json", home / "originals.json"
    send_dir = aio_paths.tool_dir(NAME, "send")
    session = uuid.uuid4().hex
    empty = {"files": [], "fps": 12.0, "quality": 100, "start": 0.0, "end": 0.0, "crop": None}
    s = dict(empty)
    undo, redo = [], []
    try:
        protected_paths = set(json.loads(opened.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        protected_paths = set()
    v = {"cap": None, "length": 0.0, "fps": 30.0, "at": 0.0, "image": None, "play": None,
         "crop_on": False, "drag": None, "box": (0, 0, 1, 1), "job": None, "send": None,
         "ready": None, "wait": None, "typing": None, "n": 0, "alive": True}

    page = theme.Frame(parent)
    rows = []
    for _ in range(4):
        r = theme.Frame(page)
        r.pack(side="bottom", fill="x", padx=14, pady=3)
        rows.append(r)
    actions, options, clipbar, files_bar = rows
    confirm = theme.ConfirmBar(page)
    status = theme.StatusLine(page)
    status.pack(side="bottom", anchor="w", padx=14)
    info = theme.Label(page, "", muted=True)
    info.pack(side="bottom", anchor="w", padx=14)
    marks = theme.Canvas(page, height=14, bg=theme.BG_RAISED)
    marks.pack(side="bottom", fill="x", padx=14)
    position = theme.Scale(page, from_=0, to=1, resolution=0.05, orient="horizontal", showvalue=False)
    position.pack(side="bottom", fill="x", padx=14)
    names = theme.Listbox(page, height=4)
    names.pack(side="bottom", fill="x", padx=14)
    screen = theme.Canvas(page, height=120)
    screen.pack(fill="both", expand=True, padx=14, pady=8)

    # ---- drawing ----
    def paint():
        screen.delete("all")
        w, h = max(screen.winfo_width(), 2), max(screen.winfo_height(), 2)
        if v["image"] is None:
            screen.create_text(w // 2, h // 2, fill=theme.FG_MUTED,
                               text="Open a video, GIF or pictures, or drop them here")
            return
        img = v["image"]
        if s["crop"] and not v["crop_on"]:
            x0, y0, x1, y1 = s["crop"]
            img = img.crop((int(x0 * img.width), int(y0 * img.height),
                            int(x1 * img.width), int(y1 * img.height)))
        if s["quality"] < 100:
            img = img.quantize(colors=int(16 + (s["quality"] - 1) / 99 * 240)).convert("RGB")
        img = ImageOps.contain(img, (w, h))
        screen.photo = ImageTk.PhotoImage(img)
        screen.create_image(w // 2, h // 2, image=screen.photo)
        v["box"] = ((w - img.width) // 2, (h - img.height) // 2, img.width, img.height)

    def labels():
        marks.delete("all")
        if v["cap"] is None:
            info.config(text=f"{len(s['files'])} picture(s)" if s["files"] else "Nothing open")
            return
        w = max(marks.winfo_width(), 2)
        marks.create_rectangle(s["start"] / v["length"] * w, 0, s["end"] / v["length"] * w, 14,
                               fill=theme.ACCENT, outline="")
        x = v["at"] / v["length"] * w
        marks.create_line(x, 0, x, 14, fill=theme.FG)
        info.config(text=f"At {v['at']:.1f} s    GIF: {s['start']:.1f} to {s['end']:.1f} s"
                         + ("    (cropped)" if s["crop"] else ""))

    def read():
        ok, data = v["cap"].read()
        if ok:
            v["image"] = Image.fromarray(cv2.cvtColor(data, cv2.COLOR_BGR2RGB))
            paint()
        return ok

    def seek(t):
        v["at"] = max(0.0, min(float(t), v["length"]))
        v["cap"].set(cv2.CAP_PROP_POS_FRAMES, int(v["at"] * v["fps"]))
        read()
        labels()

    def pause():
        if v["play"]:
            page.after_cancel(v["play"])
            v["play"] = None
        play.config(text="Play")

    def tick():
        v["at"] += 1 / v["fps"]
        if v["at"] >= s["end"] or not read():
            seek(s["start"])
        position.set(v["at"])
        labels()
        v["play"] = page.after(max(15, int(1000 / v["fps"])), tick)

    def toggle():
        if v["play"]:
            pause()
        elif v["cap"] is not None:
            seek(v["at"] if s["start"] <= v["at"] < s["end"] - 0.1 else s["start"])
            play.config(text="Pause")
            tick()

    def preview_picture(_e=None):
        picked = names.curselection()
        if v["cap"] is None and s["files"]:
            try:
                with Image.open(s["files"][picked[0] if picked else 0]) as src:
                    v["image"] = ImageOps.exif_transpose(src).convert("RGB")
            except Exception as exc:  # noqa: BLE001
                status.error(f"Could not open that picture: {exc}")
        paint()

    def release_video():
        pause()
        if v["cap"] is not None:
            v["cap"].release()
        v.update(cap=None, image=None, crop_on=False, length=0.0, at=0.0)
        crop_btn.config(text="Crop")

    def show():
        """Make the screen match s. Never writes the draft."""
        release_video()
        names.delete(0, "end")
        for p in s["files"]:
            names.insert("end", os.path.basename(p))
        if is_video(s["files"]):
            cap = cv2.VideoCapture(s["files"][0])
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            length = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
            if cap.isOpened() and length > 0:
                v.update(cap=cap, fps=fps, length=length)
                if not 0 <= s["start"] < s["end"] <= length:
                    s.update(start=0.0, end=length)
                position.config(to=length)
                position.set(s["start"])
                seek(s["start"])
            else:
                cap.release()
                status.error("Could not open that video.")
        else:
            position.config(to=1)
            preview_picture()
        fps_var.set(f"{s['fps']:g}")
        quality.set(s["quality"])
        labels()
        paint()
        plan_send()

    # ---- history and saving ----
    def write_draft():
        try:
            temp = draft.with_suffix(".tmp")
            temp.write_text(json.dumps(s), encoding="utf-8")
            temp.replace(draft)
            opened.write_text(json.dumps(sorted(protected_paths)), encoding="utf-8")
        except OSError:
            status.warning("Could not save your work.")

    def change(new, real=True, reload=False):
        """One Undo step. real=True is an edit by the person, the only thing that saves."""
        new = {**s, **new}
        if new == s:
            return
        undo.append(dict(s))
        redo.clear()
        s.update(new)
        if real and s["files"]:
            write_draft()
        if reload:
            show()
        else:
            labels()
            paint()
            plan_send()

    def step(a, b):
        commit_fps()
        if a:
            b.append(dict(s))
            old_files = s["files"]
            s.update(a.pop())
            if s["files"] != old_files:
                show()
            else:
                fps_var.set(f"{s['fps']:g}")
                quality.set(s["quality"])
                labels()
                paint()
                plan_send()

    def originals():
        return list(protected_paths)

    def take(paths, add=False):
        if not paths:
            return
        commit_fps()
        files, problem = check(paths)
        if problem:
            status.error(problem)
            return
        append = add and s["files"] and not is_video(s["files"]) and not is_video(files)
        confirm.hide()
        if s["files"] and not append and files != s["files"]:
            confirm.ask("Replace the current project?", lambda: load(files, False), confirm_text="Replace",
                        pack_kw=dict(side="bottom", fill="x", padx=14, pady=3, before=actions))
        else:
            load(files, append)

    def load(files, append):
        protected_paths.update(files)
        status.clear()
        if append:
            change({"files": s["files"] + files}, real=True, reload=True)
        else:
            change({"files": files, "start": 0.0, "end": 0.0, "crop": None}, real=False, reload=True)

    def natural(p):
        return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p)]

    def pick(add):
        kinds = " ".join("*" + e for e in IMAGES + VIDEOS)
        take(list(filedialog.askopenfilenames(parent=root, filetypes=[("Video or pictures", kinds)])), add)

    def pick_folder():
        folder = filedialog.askdirectory(parent=root)
        if folder:
            found = sorted((str(p) for p in Path(folder).iterdir() if p.suffix.lower() in IMAGES), key=natural)
            if not found:
                status.warning("No pictures in that folder.")
            take(found, True)

    def clear():
        commit_fps()
        confirm.hide()
        change(dict(empty), real=False, reload=True)
        status.info("Cleared. Undo brings it back.")

    # ---- making the GIF ----
    def current_key():
        return json.dumps(s, sort_keys=True)

    def run(out, done):
        """Render a snapshot on a worker thread; done(ok, error) runs on the screen's thread."""
        job = {"stop": threading.Event(), "n": 0, "ok": False, "error": None, "end": False}
        snap = dict(s)

        def work():
            try:
                job["ok"] = render(snap, out, job["stop"], lambda n: job.update(n=n))
            except Exception as exc:  # noqa: BLE001
                job["error"] = str(exc)
            if not job["ok"] or job["stop"].is_set():
                Path(out).unlink(missing_ok=True)  # only this job's own name
            job["end"] = True
            if not v["alive"]:
                Path(out).unlink(missing_ok=True)

        def watch():
            if not v["alive"]:
                return
            if job["end"]:
                done(job["ok"] and not job["stop"].is_set(), job["error"])
            else:
                if job is v["job"]:
                    status.info(f"Making your GIF… frame {job['n']}")
                page.after(200, watch)

        threading.Thread(target=work, daemon=True).start()
        watch()
        return job

    def plan_send():
        if v["wait"]:
            page.after_cancel(v["wait"])
        if v["send"]:
            v["send"]["stop"].set()
        v["wait"] = page.after(800, make_send)

    def make_send():
        v["wait"] = None
        if not s["files"] or v["send"] or v["ready"] and v["ready"][0] == current_key():
            if v["send"]:
                v["wait"] = page.after(200, make_send)
            return
        key = current_key()
        v["n"] += 1
        final = send_dir / f"GIF Maker {session} {v['n'] % 2}.gif"
        temp = send_dir / f"{uuid.uuid4().hex}.part"

        def done(ok, error):
            v["send"] = None
            if ok and key == current_key():
                try:
                    os.replace(temp, final)
                    v["ready"] = (key, str(final))
                    return
                except OSError:
                    pass
            temp.unlink(missing_ok=True)
            why = error or "it was stopped"
            v["failed"] = (key, why)

        v["send_temp"] = temp
        v["send"] = run(temp, done)

    def get_send():
        if not s["files"]:
            return []
        if v["ready"] and v["ready"][0] == current_key():
            return [v["ready"][1]]
        if v.get("failed", ("",))[0] == current_key() and not v["send"] and not v["wait"]:
            status.warning(f"No copy to send: {v['failed'][1]}. Change something to make it again.")
        else:
            status.info("Getting it ready to send, try again in a moment")
        return []

    def protected(dest):
        for p in originals() + s["files"]:
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(str(dest)):
                return True
            if dest.exists() and os.path.exists(p) and os.path.samefile(p, dest):
                return True
        return (dest.resolve() in (draft.resolve(), opened.resolve())
                or send_dir.resolve() in dest.resolve().parents)

    def save_as():
        commit_fps()
        if v["job"] or not s["files"]:
            status.warning("Already making a GIF." if v["job"] else "Open something first.")
            return
        path = filedialog.asksaveasfilename(parent=root, defaultextension=".gif",
                                            initialfile=time.strftime("gif_%Y%m%d_%H%M%S.gif"),
                                            initialdir=str(aio_paths.tool_dir(NAME, "Output")),
                                            filetypes=[("GIF", "*.gif")])
        if not path:
            return
        dest = Path(os.path.abspath(path if os.path.splitext(path)[1] else path + ".gif"))
        if dest.suffix.lower() != ".gif":
            status.error("This app only saves .gif files.")
            return
        if protected(dest):
            status.error("That is a file you opened, or one the app is using. Pick another name.")
            return
        temp = dest.parent / f".gifmaker-{uuid.uuid4().hex}.part"
        pause()

        def done(ok, error):
            v["job"] = None
            try:
                if ok:
                    os.replace(temp, dest)
                    status.success(f"Saved {dest.name}")
                else:
                    status.error(f"Failed: {error}") if error else status.info("Stopped.")
            except OSError as exc:
                status.error(f"Could not save: {exc}")
            temp.unlink(missing_ok=True)

        v["temp"] = temp
        v["job"] = run(temp, done)

    def stop_jobs():
        if v["wait"]:
            page.after_cancel(v["wait"])
            v["wait"] = None
            v["failed"] = (current_key(), "it was stopped")
        for job in (v["job"], v["send"]):
            if job:
                job["stop"].set()

    # ---- controls ----
    def button(bar, label, command, kind="default"):
        b = theme.Button(bar, label, command, kind=kind)
        b.pack(side="left", padx=(0, 6))
        return b

    def mark(which):
        if v["cap"] is None:
            return
        a, b = s["start"], s["end"]
        if which == "start":
            a = min(v["at"], v["length"] - MIN_LEN)
            b = max(b, a + MIN_LEN)
        else:
            b = max(v["at"], MIN_LEN)
            a = min(a, b - MIN_LEN)
        change({"start": max(0.0, a), "end": min(v["length"], b)})

    def toggle_crop():
        if v["cap"] is None:
            status.warning("Crop works on a video or GIF.")
            return
        pause()
        v["crop_on"] = not v["crop_on"]
        crop_btn.config(text="Cancel Crop" if v["crop_on"] else "Crop")
        paint()

    def frac(e):
        ox, oy, w, h = v["box"]
        return min(1, max(0, (e.x - ox) / w)), min(1, max(0, (e.y - oy) / h))

    def press(e):
        v["drag"] = frac(e) if v["crop_on"] else None

    def drag(e):
        if v["drag"]:
            paint()
            ox, oy, w, h = v["box"]
            (ax, ay), (bx, by) = v["drag"], frac(e)
            screen.create_rectangle(ox + ax * w, oy + ay * h, ox + bx * w, oy + by * h,
                                    outline="#ffffff", width=2)

    def let_go(e):
        if not v["drag"]:
            return
        (ax, ay), (bx, by) = v["drag"], frac(e)
        v["drag"] = None
        if abs(bx - ax) > 0.02 and abs(by - ay) > 0.02:
            v["crop_on"] = False
            crop_btn.config(text="Crop")
            change({"crop": [min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)]})
            paint()

    button(files_bar, "Open…", lambda: pick(False), "primary")
    button(files_bar, "Add files…", lambda: pick(True))
    button(files_bar, "Add folder…", pick_folder)
    button(files_bar, "Undo", lambda: step(undo, redo))
    button(files_bar, "Redo", lambda: step(redo, undo))
    button(files_bar, "Clear", clear, "danger")
    play = button(clipbar, "Play", toggle)
    button(clipbar, "Start Point", lambda: mark("start"))
    button(clipbar, "End Point", lambda: mark("end"))
    crop_btn = button(clipbar, "Crop", toggle_crop)
    button(clipbar, "Reset Crop", lambda: change({"crop": None}))
    theme.Label(options, "Video FPS").pack(side="left", padx=(0, 6))
    fps_var = theme.tk.StringVar(master=page, value="12")
    fps_box = theme.Entry(options, textvariable=fps_var, width=5)
    fps_box.pack(side="left", padx=(0, 16))
    theme.Label(options, "Quality").pack(side="left", padx=(0, 6))
    quality = theme.Scale(options, from_=1, to=100, orient="horizontal", length=180)
    quality.set(100)
    quality.pack(side="left")

    def commit_fps():
        if v["typing"]:
            page.after_cancel(v["typing"])
            v["typing"] = None
            try:
                fps = float(fps_var.get())
                if not 0 < fps <= 50:
                    raise ValueError
                change({"fps": fps})
            except ValueError:
                status.warning("FPS must be a number from above 0 up to 50.")

    def typed(e):
        if e.keysym in ("Tab", "Shift_L", "Shift_R", "Left", "Right"):
            return
        if v["typing"]:
            page.after_cancel(v["typing"])
        v["typing"] = page.after(800, commit_fps)

    fps_box.bind("<KeyRelease>", typed)
    for event in ("<ButtonRelease-1>", "<KeyRelease>"):
        quality.bind(event, lambda _e: change({"quality": int(quality.get())}))

    def scrub(value):
        if v["cap"] is not None and abs(float(value) - v["at"]) > 0.06:
            pause()
            seek(value)

    position.config(command=scrub)
    button(actions, "Save as…", save_as, "primary")
    button(actions, "Stop", lambda: (pause(), stop_jobs()))
    aio_djinn.send_button(actions, get_send).pack(side="left")
    screen.bind("<ButtonPress-1>", press)
    screen.bind("<B1-Motion>", drag)
    screen.bind("<ButtonRelease-1>", let_go)
    screen.bind("<Configure>", lambda _e: paint())
    marks.bind("<Configure>", lambda _e: labels())
    names.bind("<<ListboxSelect>>", preview_picture)
    theme.enable_drop(root, [page], lambda p: take(theme.expand_drop(p)[0], True))

    try:  # restore the last real work, through the same checks
        saved = {**empty, **json.loads(draft.read_text(encoding="utf-8"))}
        files, problem = check(saved["files"])
        if files:
            s.update(saved, files=files)
            protected_paths.update(files)
        elif saved["files"]:
            status.warning("Your last work's files have moved or changed: " + problem)
    except (OSError, ValueError, TypeError):
        pass
    show()

    def leave():
        commit_fps()
        v["alive"] = False
        stop_jobs()
        release_video()
        if v["job"] and v["job"]["end"]:
            v["temp"].unlink(missing_ok=True)
        if v["send"] and v["send"]["end"]:
            v["send_temp"].unlink(missing_ok=True)
        for f in send_dir.glob(f"GIF Maker {session} *.gif"):
            try:
                f.unlink()
            except OSError:
                pass

    page.take = take
    return page, leave


def receive(page, paths):
    if not bad_mix(paths):  # Send to: a mix the app can't use is simply not taken
        page.take(paths)
