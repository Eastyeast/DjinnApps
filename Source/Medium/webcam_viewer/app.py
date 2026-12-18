"""Webcam Viewer: live preview, snapshots, video recording, camera choice.

* Pick which camera to use (Find cameras looks for them) and the resolution.
* Mirror / flip the picture; the setting applies to the preview, snapshots
  and recordings alike.
* Snapshot saves a PNG straight into Files/Webcam Viewer/Snapshots.
* Record saves video (no sound) into Files/Webcam Viewer/Recordings at a
  steady 30 fps so the clip's length matches real time.
* "Save to:" lets you pick a different folder for both.
* Snapshots and finished recordings can be sent on to other apps.
"""

import os
import random
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk

import cv2
from PIL import Image, ImageTk

import aio_djinn
import theme
from aio_filedialog import folder_var
from aio_paths import tool_dir

TOOL = "Webcam Viewer"

RESOLUTIONS = {"Auto": None, "640 × 480": (640, 480), "1280 × 720": (1280, 720), "1920 × 1080": (1920, 1080)}
REC_FPS = 30.0
PREVIEW_MS = 33
LOST_AFTER = 3.0      # seconds without a picture before we say so


def root_folder():
    return str(tool_dir(TOOL))


def snap_folder():
    return str(tool_dir(TOOL, "Snapshots"))


def rec_folder():
    return str(tool_dir(TOOL, "Recordings"))


def open_camera(index, size=None):
    """Open a camera; returns a cv2.VideoCapture (check .isOpened()).

    A separate function so it can be replaced in tests.
    """
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW) if sys.platform.startswith("win") else cv2.VideoCapture(index)
    if cap is not None and cap.isOpened() and size:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
    return cap


def find_cameras(max_index=6):
    found = []
    for i in range(max_index):
        cap = open_camera(i)
        try:
            if cap is not None and cap.isOpened():
                ok, _ = cap.read()
                if ok:
                    found.append(i)
        finally:
            if cap is not None:
                cap.release()
    return found


def apply_flips(frame, mirror, flip):
    if mirror and flip:
        return cv2.flip(frame, -1)
    if mirror:
        return cv2.flip(frame, 1)
    if flip:
        return cv2.flip(frame, 0)
    return frame


def unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def temp_name(folder, ext):
    """A hidden working name of its own, so one recording can never touch another's file."""
    return os.path.join(folder, f".webcam_{os.getpid()}_{random.randrange(10**8):08d}{ext}")


def build(parent, root):
    container = theme.Frame(parent)
    default_root = root_folder()
    state = {
        "cap": None, "running": False, "alive": True, "gen": 0, "thread": None,
        "frame": None,            # newest processed (flipped) BGR frame
        "frame_id": 0, "shown_id": 0, "last_ok": 0.0,
        "mirror": True, "flip": False,
        "writer": None, "rec_tmp": None, "rec_final": None, "rec_frames": 0, "rec_start": 0.0,
        "last_out": None,
        "fps": 0.0, "tick": None, "find_thread": None,
    }
    lock = threading.Lock()         # guards the newest picture
    wlock = threading.Lock()        # guards the video writer, so it is never closed mid-write

    status = theme.StatusLine(container)
    status.pack(side="bottom", anchor="w", padx=12, pady=(0, 6))

    # Controls are packed before the video so they can never be pushed off screen.
    controls = theme.Frame(container)
    controls.pack(side="bottom", fill="x", pady=(2, 2), padx=8)
    out_var = folder_var(default_root)
    out_row = theme.Frame(container)
    out_row.pack(side="bottom", fill="x", pady=(2, 2), padx=8)
    theme.Label(out_row, text="Save to:").pack(side="left", padx=(0, 4))
    theme.Entry(out_row, textvariable=out_var).pack(side="left", fill="x", expand=True, padx=(0, 6))
    theme.Button(out_row, "Browse…", command=lambda: choose_folder()).pack(side="left", padx=2)
    theme.Button(out_row, "Open Folder", command=lambda: open_folder()).pack(side="left", padx=2)
    settings = theme.Frame(container)
    settings.pack(side="bottom", fill="x", pady=(2, 2), padx=8)

    video_label = theme.Label(container, bg="black")
    video_label.pack(fill="both", expand=True)

    # ---- settings row --------------------------------------------------------------
    v_cam = tk.StringVar(value="Camera 0")
    v_res = tk.StringVar(value="Auto")
    v_mirror = tk.BooleanVar(value=True)
    v_flip = tk.BooleanVar(value=False)

    theme.Label(settings, text="Camera:").pack(side="left", padx=(0, 4))
    cam_combo = ttk.Combobox(settings, textvariable=v_cam, values=["Camera 0"], width=11, state="readonly")
    cam_combo.pack(side="left", padx=(0, 4))
    refresh_btn = theme.Button(settings, "Find cameras", size=9)
    refresh_btn.pack(side="left", padx=(0, 10))
    theme.Label(settings, text="Resolution:").pack(side="left", padx=(0, 4))
    res_combo = ttk.Combobox(settings, textvariable=v_res, values=list(RESOLUTIONS), width=12, state="readonly")
    res_combo.pack(side="left", padx=(0, 10))

    def sync_flips():
        state["mirror"], state["flip"] = v_mirror.get(), v_flip.get()

    theme.Checkbutton(settings, text="Mirror", variable=v_mirror, command=sync_flips).pack(side="left", padx=4)
    theme.Checkbutton(settings, text="Flip upside-down", variable=v_flip, command=sync_flips).pack(side="left", padx=4)
    sync_flips()

    def camera_index():
        try:
            return int(v_cam.get().split()[-1])
        except ValueError:
            return 0

    # ---- camera thread (never touches Tk) -------------------------------------------
    def camera_loop(cap, gen):
        count, t0 = 0, time.time()
        next_write = None
        while state["running"] and state["alive"] and state["gen"] == gen:
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.05)
                continue
            frame = apply_flips(frame, state["mirror"], state["flip"])
            now = time.time()
            with lock:
                state["frame"] = frame
                state["frame_id"] += 1
                state["last_ok"] = now
            count += 1
            if now - t0 >= 1.0:
                state["fps"] = count / (now - t0)
                count, t0 = 0, now

            with wlock:
                writer = state["writer"]
                if writer is not None:
                    # Write at a steady REC_FPS: repeat the frame if we're behind,
                    # skip it if we're ahead, so clip length == wall-clock time.
                    if next_write is None:
                        next_write = now
                    step = 1.0 / REC_FPS
                    while next_write <= now:
                        try:
                            writer.write(frame)
                            state["rec_frames"] += 1
                        except Exception:
                            break
                        next_write += step
                else:
                    next_write = None
            time.sleep(0.005)
        try:
            cap.release()
        except Exception:
            pass

    # ---- UI refresh (main thread only: Tk isn't thread-safe) ------------------------------
    def refresh_preview():
        if not state["alive"]:
            return
        if state["frame_id"] != state["shown_id"]:
            with lock:
                frame, state["shown_id"] = state["frame"], state["frame_id"]
            if frame is not None:
                img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                w = max(video_label.winfo_width(), 160)
                h = max(video_label.winfo_height(), 120)
                img.thumbnail((w, h))
                tk_img = ImageTk.PhotoImage(img)
                video_label.imgtk = tk_img
                video_label.config(image=tk_img)
        if state["running"]:
            if state["last_ok"] and time.time() - state["last_ok"] > LOST_AFTER:
                status.warning("No picture from the camera. Is it still plugged in?")
            elif state["writer"] is not None:
                status.warning(f"●  REC {time.time() - state['rec_start']:.0f}s   •   {state['fps']:.0f} fps")
            else:
                status.info(f"Camera on  •  {state['fps']:.0f} fps")
        state["tick"] = root.after(PREVIEW_MS, refresh_preview)

    # ---- actions ------------------------------------------------------------------------------
    def start_camera():
        if state["running"]:
            return
        size = RESOLUTIONS.get(v_res.get())
        cap = open_camera(camera_index(), size)
        if cap is None or not cap.isOpened():
            status.error(f"Couldn't open camera {camera_index()}. Is another program using it?")
            return
        state["cap"], state["running"] = cap, True
        state["gen"] += 1
        with lock:
            state["frame"], state["frame_id"], state["shown_id"] = None, 0, 0
            state["last_ok"] = time.time()
        start_btn.config(state="disabled")
        stop_btn.config(state="normal")
        state["thread"] = threading.Thread(target=camera_loop, args=(cap, state["gen"]), daemon=True)
        state["thread"].start()

    def stop_camera():
        if state["writer"] is not None:
            finish_recording()
        state["running"] = False
        state["gen"] += 1
        state["cap"] = None
        start_btn.config(state="normal")
        stop_btn.config(state="disabled")
        status.set("Camera off", "muted")

    def stamp():
        return time.strftime("%Y%m%d_%H%M%S")

    # While "Save to:" shows the default, snapshots and recordings keep their own sub-folders;
    # any other folder gets both.
    def custom_folder():
        d = out_var.get().strip().strip('"')
        if not d or os.path.normpath(d) == os.path.normpath(default_root):
            return None
        return d

    def snap_dir():
        return custom_folder() or snap_folder()

    def rec_dir():
        return custom_folder() or rec_folder()

    def choose_folder():
        start = custom_folder() or default_root
        chosen = filedialog.askdirectory(title="Choose where to save snapshots and recordings",
                                         initialdir=start if os.path.isdir(start) else None)
        if chosen:
            out_var.set(chosen)

    def snapshot():
        with lock:
            frame = None if state["frame"] is None else state["frame"].copy()
        if frame is None:
            status.warning("Start the camera first.")
            return
        folder = snap_dir()
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            status.error(f"Can't use that folder: {exc}")
            return
        tmp = temp_name(folder, ".png")
        path = unique_path(os.path.join(folder, f"snapshot_{stamp()}.png"))
        try:
            ok = cv2.imwrite(tmp, frame)
            if ok:
                os.replace(tmp, path)
        except (OSError, cv2.error):
            ok = False
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        if ok:
            state["last_out"] = path
            status.success(f"Snapshot saved: {path}")
            video_label.config(bg="white")      # brief flash so it feels like a photo
            root.after(90, lambda: video_label.config(bg="black") if state["alive"] else None)
        else:
            status.error("Couldn't save the snapshot.")

    def finish_recording(quiet=False):
        """Close the video, then give it its real name. Always runs on the screen's thread."""
        with wlock:
            writer, state["writer"] = state["writer"], None
        if writer is None:
            return
        try:
            writer.release()
        except Exception:
            pass
        tmp, final, frames = state["rec_tmp"], state["rec_final"], state["rec_frames"]
        state["rec_tmp"] = state["rec_final"] = None
        if state["alive"]:
            rec_btn.config(text="Start Recording")
        if frames <= 0 or not tmp or not os.path.isfile(tmp):
            if tmp and os.path.isfile(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            if not quiet:
                status.warning("Nothing was recorded.")
            return
        try:
            path = unique_path(final)
            os.replace(tmp, path)
        except OSError as exc:
            if not quiet:
                status.error(f"Couldn't save the recording: {exc}")
            return
        state["last_out"] = path
        if not quiet:
            status.success(f"Saved {frames / REC_FPS:.1f}s recording: {path}")

    def toggle_record():
        if state["writer"] is not None:
            finish_recording()
            return
        with lock:
            frame = state["frame"]
        if not state["running"] or frame is None:
            status.warning("Start the camera first.")
            return
        h, w = frame.shape[:2]
        folder = rec_dir()
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            status.error(f"Can't use that folder: {exc}")
            return
        tmp = temp_name(folder, ".mp4")      # written under a name of its own, renamed when done
        writer = cv2.VideoWriter(tmp, cv2.VideoWriter_fourcc(*"mp4v"), REC_FPS, (w, h))
        if not writer.isOpened():
            status.error("Couldn't start the video writer.")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return
        state["rec_tmp"] = tmp
        state["rec_final"] = os.path.join(folder, f"recording_{stamp()}.mp4")
        state["rec_frames"], state["rec_start"] = 0, time.time()
        with wlock:
            state["writer"] = writer
        rec_btn.config(text="■ Stop Recording")

    def open_folder():
        folder = custom_folder() or default_root
        if not os.path.isdir(folder):
            status.warning("That folder doesn't exist yet.")
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(folder)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception as exc:  # noqa: BLE001
            status.error(f"Couldn't open the folder: {exc}")

    def do_find():
        if state["running"]:
            status.warning("Stop the camera first, then search for cameras.")
            return
        if state["find_thread"] is not None and state["find_thread"].is_alive():
            return
        refresh_btn.config(state="disabled")
        status.set("Looking for cameras…", "muted")
        result = {}
        t = threading.Thread(target=lambda: result.update(cams=find_cameras()), daemon=True)
        state["find_thread"] = t
        t.start()

        def check():
            if not state["alive"]:
                return
            if t.is_alive():
                root.after(100, check)
                return
            cams = result.get("cams") or []
            refresh_btn.config(state="normal")
            if cams:
                cam_combo.config(values=[f"Camera {i}" for i in cams])
                if camera_index() not in cams:
                    v_cam.set(f"Camera {cams[0]}")
                status.success(f"Found {len(cams)} camera{'s' if len(cams) != 1 else ''}.")
            else:
                status.warning("No working cameras found.")

        root.after(100, check)

    refresh_btn.config(command=do_find)

    start_btn = theme.Button(controls, "Start Camera", command=start_camera, kind="primary")
    start_btn.pack(side="left", padx=3)
    stop_btn = theme.Button(controls, "Stop Camera", command=stop_camera, kind="danger")
    stop_btn.pack(side="left", padx=3)
    stop_btn.config(state="disabled")
    theme.Button(controls, "Take Snapshot", command=snapshot).pack(side="left", padx=3)
    rec_btn = theme.Button(controls, "Start Recording", command=toggle_record)
    rec_btn.pack(side="left", padx=3)

    def files_to_send():
        path = state["last_out"]
        return [path] if path and os.path.isfile(path) else []

    aio_djinn.send_button(controls, files_to_send, text="Send to…").pack(side="right", padx=3)

    status.set("Camera off", "muted")
    state["tick"] = root.after(PREVIEW_MS, refresh_preview)

    def cleanup():
        """Leaving: save any recording in progress, stop the camera, and wait a moment for its thread."""
        if state["running"] or state["writer"] is not None:
            finish_recording(quiet=True)
        state["alive"] = False
        state["running"] = False
        state["gen"] += 1
        if state["tick"] is not None:
            try:
                root.after_cancel(state["tick"])
            except Exception:
                pass
        t = state["thread"]
        if t is not None and t.is_alive():
            t.join(timeout=1.0)       # the thread never touches Tk, so this cannot deadlock

    return container, cleanup
