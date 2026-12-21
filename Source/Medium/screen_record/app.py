"""Screen Recorder: record the whole screen or an area, with desktop sound, to MP4.

Every recording gets its own folder in the session until saved or discarded on exit.
If saving is stopped, fails, or you leave the app, the recording stays there and is offered again.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox

from PIL import Image, ImageGrab, ImageTk

import aio_djinn
import aio_paths
import theme

NAME = "Screen Record"
WINDOWS = sys.platform.startswith("win")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def ffmpeg_path():
    import imageio_ffmpeg  # downloaded by Djinn Bin with the app
    return imageio_ffmpeg.get_ffmpeg_exe()


def virtual_origin():
    if WINDOWS:
        import ctypes
        metric = ctypes.windll.user32.GetSystemMetrics
        return metric(76), metric(77)
    return 0, 0


def free_name(folder):
    path, number = Path(folder) / "Recording.mp4", 1
    while path.exists():
        path, number = Path(folder) / f"Recording ({number}).mp4", number + 1
    return path


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, data):
    try:
        Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


def capture_command(video, fps, region):
    command = [ffmpeg_path(), "-y", "-loglevel", "info", "-f", "gdigrab" if WINDOWS else "x11grab",
               "-framerate", str(fps), "-draw_mouse", "1"]
    if WINDOWS:
        if region:
            x, y, w, h = region
            command += ["-offset_x", str(x), "-offset_y", str(y), "-video_size", f"{w}x{h}"]
        command += ["-i", "desktop"]
    else:
        display = os.environ.get("DISPLAY", ":0")
        if region:
            x, y, w, h = region
            command += ["-video_size", f"{w}x{h}", "-i", f"{display}+{x},{y}"]
        else:
            command += ["-i", display]
    return command + ["-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264",
                      "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video)]


def watch_ffmpeg(job):
    """Keep a log, and note when the first frame is grabbed (for sound sync)."""
    with open(job["dir"] / "ffmpeg.log", "ab") as log:
        for line in iter(job["proc"].stderr.readline, b""):
            if "video_t0" not in job and (b"Press [q]" in line or line.startswith(b"frame=")):
                job["video_t0"] = time.monotonic()
            log.write(line)


def record_audio(job):
    com = False
    try:
        if WINDOWS:
            import ctypes
            com = ctypes.windll.ole32.CoInitialize(None) in (0, 1)
        import numpy as np
        import soundcard
        import soundfile
        speaker = soundcard.default_speaker()
        loopback = soundcard.get_microphone(speaker.name, include_loopback=True)
        rate = 48000
        with loopback.recorder(samplerate=rate, channels=2, blocksize=4096) as recorder:
            with soundfile.SoundFile(job["dir"] / "audio.wav", "w", rate, 2, "PCM_16") as wav:
                start, written = time.monotonic(), 0
                job["audio_t0"] = start
                job["ready"].set()
                while not job["stop"].is_set():
                    data = recorder.record(numframes=2048)
                    # nothing playing can stall the stream: fill the gap with silence
                    gap = int((time.monotonic() - start) * rate) - written - len(data)
                    if gap > rate // 10:
                        wav.write(np.zeros((gap, 2), dtype="float32"))
                        written += gap
                    wav.write(data)
                    written += len(data)
    except Exception as exc:  # noqa: BLE001 - the video is still recorded
        job["audio_error"] = str(exc) or "no sound device could be opened"
    finally:
        job["ready"].set()
        if com:
            import ctypes
            ctypes.windll.ole32.CoUninitialize()


def end_capture(job, wait=10):
    """Ask FFmpeg and the sound thread to finish. Safe to call twice."""
    job["stop"].set()
    proc = job.get("proc")
    if proc and proc.poll() is None:
        try:
            proc.stdin.write(b"q\n")
            proc.stdin.flush()
            proc.wait(timeout=wait)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait()
    for thread in (job.get("audio_thread"), job.get("log_thread")):
        if thread:
            thread.join(timeout=3)
    if job.get("audio_t0") and job.get("video_t0"):
        job["offset"] = max(-10.0, min(10.0, job["audio_t0"] - job["video_t0"]))
    write_json(job["dir"] / "job.json", {"out": job["out"], "offset": job.get("offset", 0.0)})


def mux_command(job, part, with_audio):
    command = [ffmpeg_path(), "-y", "-loglevel", "error", "-i", str(job["dir"] / "video.mkv")]
    audio = job["dir"] / "audio.wav"
    if with_audio and audio.is_file() and audio.stat().st_size > 44:
        offset = job.get("offset", 0.0)
        if offset > 0.02:
            command += ["-itsoffset", f"{offset:.3f}"]
        elif offset < -0.02:
            command += ["-ss", f"{-offset:.3f}"]
        command += ["-i", str(audio), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "192k"]
    return command + ["-c:v", "copy", "-movflags", "+faststart", str(part)]


def build(parent, root):
    page = theme.Frame(parent)
    if not (WINDOWS or sys.platform.startswith("linux")):
        theme.Label(page, "The screen recorder works on Windows and Linux.").pack(pady=40)
        return page
    folder = aio_paths.tool_dir(NAME)
    recordings = aio_paths.tool_dir(NAME, "Recordings")
    temp = aio_paths.session_dir(NAME)
    legacy = aio_paths.tool_dir(NAME, "temp")
    settings_file = folder / "settings.json"
    settings = read_json(settings_file)
    state = {"job": None, "phase": "idle", "region": None, "overlay": None, "grab_after": None,
             "after": None, "preview": None, "frame": None, "photo": None, "alive": True}

    theme.Title(page, "Screen Recorder", size=16).pack(anchor="w", padx=16, pady=(10, 4))
    bottom = theme.Frame(page)
    bottom.pack(side="bottom", fill="x", padx=16, pady=(4, 12))
    view = theme.Frame(page)
    view.pack(fill="both", expand=True, padx=16, pady=4)
    view.pack_propagate(False)
    preview = theme.Label(view, "A live preview appears here while recording.", muted=True)
    preview.pack(fill="both", expand=True)

    status = theme.Label(bottom, "Ready", bold=True, wraplength=760, justify="left")
    status.pack(anchor="w", pady=4)

    def say(text, color=None):
        status.config(text=text, fg=color or theme.FG)

    def row():
        frame = theme.Frame(bottom)
        frame.pack(fill="x", pady=3)
        return frame

    recovery = row()
    options, saving_to, buttons = row(), row(), row()

    theme.Label(options, "Frames per second").pack(side="left")
    fps = theme.Scale(options, from_=5, to=60, orient="horizontal", length=180)
    fps.set(settings.get("fps", 30))
    fps.pack(side="left", padx=(8, 16))
    audio_var = tk.BooleanVar(master=page, value=settings.get("audio", True))
    audio_check = theme.Checkbutton(options, text="Record desktop sound", variable=audio_var)
    audio_check.pack(side="left")
    region_label = theme.Label(options, "Full screen", muted=True)
    region_label.pack(side="left", padx=16)

    out_var = tk.StringVar(master=page, value=settings.get("save_dir") or str(recordings))
    theme.Label(saving_to, "Save to").pack(side="left", padx=(0, 6))
    out_entry = theme.Entry(saving_to, textvariable=out_var)
    out_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

    def save_settings(**extra):
        settings.update(save_dir=out_var.get().strip(), fps=int(fps.get()),
                        audio=bool(audio_var.get()), **extra)
        write_json(settings_file, settings)

    def browse():
        chosen = filedialog.askdirectory(parent=root, title="Choose recording folder",
                                         initialdir=out_var.get() or str(recordings))
        if chosen:
            out_var.set(chosen)
            save_settings()

    def open_folder():
        path = out_var.get().strip() or str(recordings)
        try:
            os.makedirs(path, exist_ok=True)
            if WINDOWS:
                os.startfile(path)  # noqa: S606
            else:
                subprocess.Popen(["xdg-open", path])
        except OSError as exc:
            say(f"Could not open the folder: {exc}", theme.DANGER)

    browse_button = theme.Button(saving_to, "Browse", browse)
    browse_button.pack(side="left", padx=(0, 6))
    theme.Button(saving_to, "Open folder", open_folder).pack(side="left")

    # ---------------- area selection ----------------
    def close_overlay():
        if state["grab_after"]:
            root.after_cancel(state["grab_after"])
            state["grab_after"] = None
        overlay, state["overlay"] = state["overlay"], None
        if overlay is not None:
            try:
                overlay.destroy()
            except tk.TclError:
                pass
        if root.state() == "withdrawn":
            root.deiconify()
            root.lift()

    def select_on(frozen):
        overlay = tk.Toplevel(root)  # Djinn Bin has no full-screen widget of its own
        state["overlay"] = overlay
        width, height = frozen.size
        left, top = virtual_origin()
        overlay.overrideredirect(True)
        overlay.attributes("-topmost", True)
        overlay.geometry(f"{width}x{height}+{left}+{top}")
        canvas = theme.Canvas(overlay, width=width, height=height, cursor="crosshair")
        canvas.pack(fill="both", expand=True)
        overlay.photo = ImageTk.PhotoImage(frozen, master=overlay)
        canvas.create_image(0, 0, image=overlay.photo, anchor="nw")
        box = canvas.create_rectangle(0, 0, 0, 0, outline="white", width=2)
        start = []

        def area_to(event):
            x0, x1 = sorted((start[0], max(0, min(width, event.x))))
            y0, y1 = sorted((start[1], max(0, min(height, event.y))))
            return x0, y0, x1, y1

        def press(event):
            start[:] = [max(0, min(width, event.x)), max(0, min(height, event.y))]

        def release(event):
            if not start:
                return
            x0, y0, x1, y1 = area_to(event)
            close_overlay()
            w, h = (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2  # encoders want even sizes
            if w >= 20 and h >= 20:
                state["region"] = (left + x0, top + y0, w, h)
                region_label.config(text=f"Area: {w} × {h}")

        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", lambda e: start and canvas.coords(box, *area_to(e)))
        canvas.bind("<ButtonRelease-1>", release)
        overlay.bind("<Escape>", lambda _e: close_overlay())
        overlay.focus_force()
        canvas.focus_set()

    def grab():
        state["grab_after"] = None
        try:
            select_on(ImageGrab.grab(all_screens=True))
        except Exception as exc:  # noqa: BLE001
            close_overlay()
            say(f"Could not freeze the screen: {exc}", theme.DANGER)

    def select_area():
        if state["overlay"] or state["grab_after"]:
            return
        root.withdraw()
        state["grab_after"] = root.after(250, grab)

    def clear():  # resets what is on screen; never deletes a file
        state["region"] = None
        region_label.config(text="Full screen")
        save_settings(last="")
        say("Ready")

    # ---------------- preview ----------------
    def capture_preview(stop_event, region):
        try:
            import mss
            with mss.mss() as screen:
                area = screen.monitors[0]
                if region:
                    area = dict(zip(("left", "top", "width", "height"), region))
                while not stop_event.is_set():
                    shot = screen.grab(area)
                    picture = Image.frombytes("RGB", shot.size, shot.rgb)
                    picture.thumbnail((640, 360))
                    state["frame"] = picture
                    stop_event.wait(0.1)
        except Exception:  # noqa: BLE001 - recording goes on without a preview
            pass

    def stop_preview():
        if state["preview"]:
            state["preview"].set()
            state["preview"] = None
        state["frame"] = state["photo"] = None
        preview.config(image="", text="A live preview appears here while recording.")

    # ---------------- recording ----------------
    def set_phase(phase):
        state["phase"] = phase
        idle = "normal" if phase == "idle" else "disabled"
        for widget in (select_button, clear_button, start_button, browse_button, out_entry,
                       audio_check, fps):
            widget.config(state=idle)
        stop_button.config(state="normal" if phase in ("starting", "recording") else "disabled")
        stop_save_button.config(state="normal" if phase == "saving" else "disabled")
        show_recovery()

    def schedule(ms, action):
        state["after"] = root.after(ms, action)

    def start():
        if state["phase"] != "idle":
            return
        out = out_var.get().strip() or str(recordings)
        try:
            os.makedirs(out, exist_ok=True)
            ffmpeg_path()
        except Exception as exc:  # noqa: BLE001
            say(f"Cannot start: {exc}", theme.DANGER)
            return
        save_settings()
        work = temp / uuid.uuid4().hex  # this job's own folder
        work.mkdir()
        job = {"dir": work, "out": out, "stop": threading.Event(), "ready": threading.Event(),
               "began": time.monotonic()}
        state["job"] = job
        set_phase("starting")
        say("Starting...")
        if audio_var.get():
            job["audio_thread"] = threading.Thread(target=record_audio, args=(job,), daemon=True)
            job["audio_thread"].start()
        else:
            job["ready"].set()
        rate, region = int(fps.get()), state["region"]

        def launch():  # sound is running first, so the start of the clip is not silent
            if state["job"] is not job:
                return
            if not job["ready"].is_set() and time.monotonic() - job["began"] < 8:
                schedule(100, launch)
                return
            try:
                job["proc"] = subprocess.Popen(
                    capture_command(work / "video.mkv", rate, region), stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            except OSError as exc:
                discard(job)
                say(f"FFmpeg could not be started: {exc}", theme.DANGER)
                return
            job["log_thread"] = threading.Thread(target=watch_ffmpeg, args=(job,), daemon=True)
            job["log_thread"].start()
            write_json(work / "job.json", {"out": out, "offset": 0.0})
            set_phase("recording")
            say("Recording...", theme.DANGER)
            state["preview"] = threading.Event()
            threading.Thread(target=capture_preview, args=(state["preview"], region), daemon=True).start()
            tick()

        def tick():
            if state["job"] is not job or state["phase"] != "recording":
                return
            if job["proc"].poll() is not None:
                stop()  # FFmpeg ended by itself
                return
            if state["frame"] is not None:
                picture = state["frame"].copy()
                picture.thumbnail((max(view.winfo_width() - 8, 64), max(view.winfo_height() - 8, 64)))
                state["photo"] = ImageTk.PhotoImage(picture, master=page)
                preview.config(image=state["photo"], text="")
            schedule(100, tick)

        launch()

    def discard(job):
        job["stop"].set()
        thread = job.get("audio_thread")
        if thread:
            thread.join(timeout=3)
        shutil.rmtree(job["dir"], ignore_errors=True)  # only this job's folder
        state["job"] = None
        stop_preview()
        set_phase("idle")

    def stop():
        job = state["job"]
        if state["phase"] == "starting":
            discard(job)
            say("Stopped before recording started.")
            return
        if state["phase"] != "recording":
            return
        stop_preview()
        set_phase("saving")
        say("Finishing the recording...")
        worker = threading.Thread(target=end_capture, args=(job,), daemon=True)
        worker.start()

        def wait():
            if state["job"] is not job:
                return
            if worker.is_alive():
                schedule(100, wait)
            else:
                save(job)

        schedule(100, wait)

    def save(job, with_audio=True):
        video = job["dir"] / "video.mkv"
        state["job"] = job
        if not video.is_file() or video.stat().st_size < 1024:
            shutil.rmtree(job["dir"], ignore_errors=True)
            state["job"] = None
            set_phase("idle")
            say("Nothing was recorded. On Linux, recording needs an Xorg session.", theme.DANGER)
            return
        out = Path(job["out"])
        part = out / f".{uuid.uuid4().hex}.part.mp4"
        try:
            out.mkdir(parents=True, exist_ok=True)
            log = open(job["dir"] / "ffmpeg.log", "ab")
            proc = subprocess.Popen(mux_command(job, part, with_audio), stdout=subprocess.DEVNULL,
                                    stderr=log, creationflags=NO_WINDOW)
            log.close()
        except OSError as exc:
            state["job"] = None
            set_phase("idle")
            say(f"Could not save. The recording is kept: {exc}", theme.DANGER)
            return
        job.update(mux=proc, part=part)
        set_phase("saving")
        say("Saving...")

        def check():
            if state["job"] is not job:
                return
            if proc.poll() is None:
                schedule(150, check)
                return
            ok = proc.returncode == 0 and part.is_file() and part.stat().st_size > 1024
            if not ok:
                part.unlink(missing_ok=True)
                if with_audio and (job["dir"] / "audio.wav").is_file():
                    save(job, with_audio=False)  # a damaged sound file must not lose the video
                    job["audio_error"] = "the sound file could not be added"
                    return
            state["job"] = None
            if not ok:
                set_phase("idle")
                say("Could not save. The recording is kept, see below.", theme.DANGER)
                return
            try:
                final = free_name(out)  # never writes over a file
                os.rename(part, final)
            except OSError as exc:
                part.unlink(missing_ok=True)
                set_phase("idle")
                say(f"Could not save. The recording is kept: {exc}", theme.DANGER)
                return
            shutil.rmtree(job["dir"], ignore_errors=True)
            save_settings(last=str(final))
            set_phase("idle")
            if job.get("audio_error"):
                say(f"Saved {final.name}, without sound: {job['audio_error']}", theme.WARNING)
            else:
                say(f"Saved {final.name}", theme.ACCENT)

        schedule(150, check)

    def kill_mux(job):
        proc = job.get("mux")
        if proc and proc.poll() is None:
            proc.kill()
            proc.wait()
        if job.get("part"):
            job["part"].unlink(missing_ok=True)

    def stop_saving():
        job = state["job"]
        if state["phase"] != "saving" or not job or "mux" not in job:
            return
        kill_mux(job)
        state["job"] = None
        set_phase("idle")
        say("Saving stopped. The recording is kept, see below.")

    # ---------------- recordings that were kept ----------------
    def kept():
        current = state["job"]["dir"] if state["job"] else None
        return sorted(d for parent in (temp, legacy) for d in parent.iterdir()
                      if d.is_dir() and d != current and (d / "video.mkv").is_file())

    def show_recovery():
        for child in recovery.winfo_children():
            child.destroy()
        found = kept()
        if state["phase"] != "idle" or not found:
            recovery.config(height=1)
            return
        work = found[0]
        theme.Label(recovery, f"Unsaved recordings kept: {len(found)}").pack(side="left", padx=(0, 8))

        def finish():
            info = read_json(work / "job.json")
            save({"dir": work, "out": info.get("out") or str(recordings),
                  "offset": info.get("offset", 0.0), "stop": threading.Event()})

        def delete():
            if messagebox.askyesno("Delete this recording?", "It cannot be brought back.", parent=root):
                shutil.rmtree(work, ignore_errors=True)
                show_recovery()

        theme.Button(recovery, "Save it", finish, kind="primary").pack(side="left", padx=(0, 6))
        theme.Button(recovery, "Delete it", delete, kind="danger").pack(side="left")

    select_button = theme.Button(buttons, "Select area", select_area)
    clear_button = theme.Button(buttons, "Clear", clear)
    start_button = theme.Button(buttons, "Start recording", start, kind="primary")
    stop_button = theme.Button(buttons, "Stop recording", stop, kind="danger")
    stop_save_button = theme.Button(buttons, "Stop saving", stop_saving, kind="danger")
    for button in (select_button, clear_button, start_button, stop_button, stop_save_button):
        button.pack(side="left", padx=(0, 6))

    def to_send():
        last = settings.get("last")
        return [last] if last and os.path.isfile(last) else []

    aio_djinn.send_button(buttons, to_send, text="Send to…").pack(side="left")

    if not WINDOWS and os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        say("This is a Wayland session. For recording, log in with an Xorg session.", theme.WARNING)
    set_phase("idle")

    def leave():
        """Stop everything. An unfinished recording is kept and offered next time."""
        if not state["alive"]:
            return
        state["alive"] = False
        close_overlay()
        if state["after"]:
            root.after_cancel(state["after"])
        stop_preview()
        job, state["job"] = state["job"], None
        if job:
            if "proc" not in job:
                job["stop"].set()
                shutil.rmtree(job["dir"], ignore_errors=True)
            elif "mux" in job:
                kill_mux(job)
            else:
                end_capture(job, wait=3)

    return page, leave
