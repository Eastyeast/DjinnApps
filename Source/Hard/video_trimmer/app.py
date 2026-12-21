"""
Video Trimmer: LosslessCut-style trimming.

Load a video, scrub to find in/out points, build up a colour-coded list of
named segments, then export. By default the export re-encodes for precise cuts.
Fast stream copy is optional and can include earlier keyframes.

The UI deliberately mirrors LosslessCut's layout: a colour-coded segment
bar under the seek bar, a "Segments to export" list on the right with one
card per segment (name, time range, duration, ms/frames), Keep-audio and
Separate-files/Merge toggles up top, and a big Export button bottom right.
"""

import importlib
import json
import os
import queue as _queue
import random
import shutil
import signal
import subprocess
import sys
import threading
import time
import tkinter as tk
import types
from tkinter import filedialog, ttk


def _ffmpeg_fallback():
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
    """A helper carried inside this app, so it needs nothing else from Djinn Bin."""
    module = types.ModuleType(__name__ + "_" + name)
    sys.modules[module.__name__] = module
    module.ffmpeg_locate = ffmpeg_locate
    exec(compile(source, name, "exec"), module.__dict__)
    return module


_aio_undo = _bundled('aio_undo', '"""Undo / Redo buttons for any editable text box."""\nimport tkinter as tk\n\nimport theme\n\n\ndef undo_bar(widget):\n    """Turn on undo for a Text widget and put Undo / Redo buttons just above it."""\n    widget.configure(undo=True)\n    delete = widget.delete\n\n    def replace_aware_delete(start, end=None):\n        delete(start, end)\n        if str(start) == "1.0" and str(end).startswith("end"):\n            # the app loaded something else: undo must not bring the old text into it\n            widget.after_idle(widget.edit_reset)\n\n    widget.delete = replace_aware_delete\n\n    def step(action):\n        try:\n            action()\n        except tk.TclError:\n            pass  # nothing left to undo or redo\n\n    def attach():\n        if not widget.winfo_exists():\n            return\n        bar = theme.Frame(widget.master)\n        theme.Button(bar, "Undo", lambda: step(widget.edit_undo), size=9, padx=8, pady=1).pack(side="left")\n        theme.Button(bar, "Redo", lambda: step(widget.edit_redo), size=9, padx=8, pady=1).pack(side="left", padx=(4, 0))\n        if widget.winfo_manager() == "pack":\n            bar.pack(side="top", anchor="e", pady=(0, 2), before=widget)\n        else:\n            bar.place(in_=widget, relx=1.0, rely=0.0, anchor="ne")\n            bar.lift()\n        widget.edit_reset()\n\n    widget.after_idle(attach)\n\n\ndef history(parent, get, put, key=None, **pack):\n    """Undo / Redo buttons for anything that isn\'t typing.\n\n    get() returns a copy of the current state and put(state) applies one. The state is\n    checked a few times a second, so every way of changing it is picked up.\n    key() names what the state belongs to; history starts again when it changes."""\n    key = key or (lambda: None)\n    past, future = [], []\n    mem = {"now": get(), "seen": get(), "key": key()}\n\n    def commit():\n        state = get()\n        if key() != mem["key"]:\n            past.clear()\n            future.clear()\n            mem.update(now=state, key=key())\n        elif state != mem["now"]:\n            past.append(mem["now"])\n            del past[:-50]\n            future.clear()\n            mem["now"] = state\n\n    def watch():\n        if not parent.winfo_exists():\n            return\n        state = get()\n        if state == mem["seen"]:  # settled, so one drag is one step\n            commit()\n        mem["seen"] = state\n        parent.after(300, watch)\n\n    def move(source, other):\n        commit()\n        if source:\n            other.append(mem["now"])\n            put(source.pop())\n            mem["now"] = mem["seen"] = get()\n\n    bar = theme.Frame(parent)\n    theme.Button(bar, "Undo", lambda: move(past, future), size=9).pack(side="left")\n    theme.Button(bar, "Redo", lambda: move(future, past), size=9).pack(side="left", padx=(4, 0))\n    bar.pack(**(pack or {"side": "left", "padx": 3}))\n    parent.after(300, watch)\n')
_aio_pick = _bundled('aio_pick', '"""Shared "pick a folder" helper for tools that take input files.\n\nEvery tool that already had an "Add Files…" button (one or many files) now also\ngets an "Add Folder…" button built on this module, so the user can give a tool\none file, several files, or a whole folder.\n\n    paths = aio_pick.pick_folder(root, exts=IMAGE_EXTS, what="images")\n    aio_pick.folder_button(parent, root, exts, on_paths, what="images")\n\nFolder rules:\n  * the files directly inside the folder are always taken;\n  * if the folder also has sub-folders holding matching files, the user is asked\n    once whether to include those too (no question when it makes no difference).\n"""\n\nimport os\nimport re\nimport tkinter as tk\nfrom tkinter import filedialog, messagebox\n\nimport theme\n\n\ndef _natural(name):\n    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\\d+)", name)]\n\n\ndef _count(folder, exts, skip_dirs):\n    top, deep = [], []\n    skip = {s.lower() for s in skip_dirs}\n    for r, dirs, names in os.walk(folder):\n        dirs[:] = sorted(d for d in dirs if d.lower() not in skip)\n        for n in sorted(names, key=_natural):\n            if n.lower().endswith(exts):\n                (top if r == folder else deep).append(os.path.join(r, n))\n    return top, deep\n\n\ndef pick_folder(root, exts, what="files", title=None, skip_dirs=(), initialdir=None):\n    """Ask for a folder and return the matching files in it ([] when cancelled/none)."""\n    exts = tuple(e.lower() for e in exts)\n    folder = filedialog.askdirectory(\n        parent=root, title=title or f"Choose a folder of {what}", initialdir=initialdir)\n    if not folder:\n        return []\n    folder = os.path.normpath(folder)\n    top, deep = _count(folder, exts, skip_dirs)\n    if not top and not deep:\n        messagebox.showinfo("Nothing to add", f"No {what} found in that folder.", parent=root)\n        return []\n    if top and deep:\n        n = len(deep)\n        if messagebox.askyesno(\n                "Include sub-folders?",\n                f"Found {len(top)} {what} in this folder and {n} more in its sub-folders.\\n\\n"\n                "Include the ones in the sub-folders too?", parent=root):\n            return top + deep\n        return top\n    return top or deep\n\n\ndef folder_button(parent, root, exts, on_paths, what="files", text="Add Folder…",\n                  skip_dirs=(), **pack):\n    """A button that picks a folder and hands the files in it to on_paths(list)."""\n\n    def go():\n        paths = pick_folder(root, exts, what=what, skip_dirs=skip_dirs)\n        if paths:\n            on_paths(paths)\n\n    btn = theme.Button(parent, text, command=go)\n    btn.pack(**(pack or {"side": "left", "padx": 3}))\n    return btn\n\n\ndef popup(root, entries):\n    """Pop a small menu at the mouse pointer. entries = [(label, command), ...]"""\n    menu = tk.Menu(root, tearoff=0, bg=theme.BG_RAISED, fg=theme.FG,\n                   activebackground=theme.SELECT_BG, activeforeground=theme.SELECT_FG,\n                   bd=0, relief="flat")\n    for label, command in entries:\n        menu.add_command(label=label, command=command)\n    x, y = root.winfo_pointerxy()\n    try:\n        menu.tk_popup(x, y)\n    finally:\n        menu.grab_release()\n\n\ndef confirm_many(root, n, what="files"):\n    """Ask before importing a very large number of files at once."""\n    if n <= 20:\n        return True\n    return messagebox.askyesno("Add many files?", f"This will add {n} {what}. Continue?", parent=root)\n')
_aio_bgremove = _bundled('aio_bgremove', '"""Background removal for the Video Trimmer.\n\nOne place that knows how to load the AI model once, cut the background out of a\nsingle frame, and turn a whole video or GIF into a result with no background.\n\nBackgrounds: "Transparent" keeps see-through pixels (GIF for GIFs, WebM for\nvideos, since MP4 can\'t be see-through); the colours fill the gap instead.\n"""\nimport os\nimport subprocess\nimport tempfile\nimport threading\n\nimport aio_djinn\n\nMODEL_LABELS = ["General (u2net)", "General - Fast (u2netp)", "People (u2net_human_seg)"]\nMODEL_KEYS = {\n    "General (u2net)": "u2net",\n    "General - Fast (u2netp)": "u2netp",\n    "People (u2net_human_seg)": "u2net_human_seg",\n}\n# Colours are RGB. None means see-through.\nBACKGROUNDS = {\n    "Transparent": None,\n    "Black": (0, 0, 0),\n    "White": (255, 255, 255),\n    "Green screen": (0, 177, 64),\n}\nBACKGROUND_LABELS = list(BACKGROUNDS)\n\n_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)\n\n\ndef available():\n    """True when the rembg package is installed."""\n    import importlib.util\n    return importlib.util.find_spec("rembg") is not None\n\n\nMISSING_MESSAGE = "Background removal needs the rembg package. Add this app again in Djinn Bin so it can install it."\n\n\n# ---------------------------------------------------------------------------\n# The AI model: one session per model, kept for the life of the program.\n# ---------------------------------------------------------------------------\nclass _SessionCache:\n    """Creates and caches one rembg session per model, so hundreds of frames don\'t\n    reload the model each time. Prefers a GPU provider when one is installed\n    (DirectML on Windows, ROCm / MIGraphX on Linux) and falls back to the CPU."""\n\n    def __init__(self):\n        self._cache = {}\n        self._lock = threading.Lock()\n\n    @staticmethod\n    def _providers():\n        try:\n            import onnxruntime as ort\n            available_ = ort.get_available_providers()\n        except Exception:\n            return None\n        for name in ("DmlExecutionProvider", "MIGraphXExecutionProvider", "ROCMExecutionProvider"):\n            if name in available_:\n                return [name, "CPUExecutionProvider"]\n        return None\n\n    def ready(self, model_key):\n        return model_key in self._cache\n\n    def get(self, model_key):\n        with self._lock:\n            if model_key in self._cache:\n                return self._cache[model_key]\n            path = aio_djinn.model_path("Video Trimmer", model_key + ".onnx")\n            path.parent.mkdir(parents=True, exist_ok=True)\n            import onnxruntime as ort\n            from rembg.sessions import sessions_class\n            base = next(cls for cls in sessions_class if cls.name() == model_key)\n\n            # Keep rembg\'s own checksummed download, scoped to Djinn\'s chosen folder.\n            class LocalSession(base):\n                @classmethod\n                def model_dir(cls, *args, **kwargs):\n                    return str(path.parent)\n\n                @classmethod\n                def resolve_existing(cls, fname, *args, **kwargs):\n                    return str(path) if path.is_file() else None\n\n            providers = self._providers()\n            try:\n                session = LocalSession(model_key, ort.SessionOptions(),\n                                       **({"providers": providers} if providers else {}))\n            except Exception:\n                if not providers or not path.is_file():\n                    raise\n                session = LocalSession(model_key, ort.SessionOptions(), providers=["CPUExecutionProvider"])\n            self._cache[model_key] = session\n            return session\n\n\nsessions = _SessionCache()\n\n\ndef is_loaded(model_key):\n    return sessions.ready(model_key)\n\n\ndef warm_up(model_key, done=None):\n    """Load (and, the first time, download) the model on a background thread, so a\n    window doesn\'t freeze while that happens. done(error_or_None) runs on that thread."""\n    def work():\n        error = None\n        try:\n            sessions.get(model_key)\n        except Exception as exc:  # noqa: BLE001\n            error = exc\n        if done:\n            done(error)\n    threading.Thread(target=work, daemon=True).start()\n\n\n# ---------------------------------------------------------------------------\n# One frame\n# ---------------------------------------------------------------------------\ndef alpha_of(rgb_image, model_key):\n    """The cut-out mask of a PIL image: an \'L\' image, 255 = keep, 0 = background."""\n    from rembg import remove\n    return remove(rgb_image.convert("RGB"), session=sessions.get(model_key), only_mask=True)\n\n\ndef remove_pil(image, model_key, background=None):\n    """A PIL image with the background gone: RGBA when background is None, else RGB\n    filled with that colour."""\n    from PIL import Image\n    rgb = image.convert("RGB")\n    mask = alpha_of(rgb, model_key)\n    if background is None:\n        out = rgb.convert("RGBA")\n        out.putalpha(mask)\n        return out\n    fill = Image.new("RGB", rgb.size, tuple(background))\n    return Image.composite(rgb, fill, mask)\n\n\ndef alpha_of_bgr(frame_bgr, model_key):\n    """The mask of an OpenCV (BGR) frame as a uint8 array (H x W), 255 = keep."""\n    import cv2\n    import numpy as np\n    from PIL import Image\n    mask = alpha_of(Image.fromarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)), model_key)\n    return np.asarray(mask, dtype=np.uint8)\n\n\ndef paste_with_alpha(canvas_bgr, frame_bgr, alpha, x0, y0):\n    """Blend frame_bgr onto canvas_bgr at (x0, y0), more of the frame where alpha is high."""\n    import numpy as np\n    h, w = frame_bgr.shape[:2]\n    region = canvas_bgr[y0:y0 + h, x0:x0 + w]\n    a = (alpha.astype(np.float32) / 255.0)[:, :, None]\n    region[:] = (frame_bgr * a + region * (1.0 - a)).astype(np.uint8)\n\n\n# ---------------------------------------------------------------------------\n# A whole video\n# ---------------------------------------------------------------------------\ndef video_extension(background):\n    return ".webm" if background is None else ".mp4"\n\n\ndef _ffmpeg():\n    return ffmpeg_locate.get_ffmpeg()\n\n\ndef remove_video(src, out, model_key, background, progress=None, cancel=None,\n                 start=0.0, end=None, keep_audio=True):\n    """Remove the background from src (from `start` to `end` seconds) and save it to out.\n\n    The extension of `out` should come from video_extension(background): MP4 with the\n    colour filled in, or a WebM with see-through pixels. Frames are cut out one at a\n    time and streamed to FFmpeg, and the original audio is attached. Returns out, or\n    None if cancel() said to stop (the half-made file is deleted)."""\n    import cv2\n    import numpy as np\n\n    cap = cv2.VideoCapture(src)\n    if not cap.isOpened():\n        raise RuntimeError("Could not open the video.")\n    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0\n    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))\n    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))\n    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))\n    first = max(0, int(round(start * fps)))\n    last = total if end is None else min(total, int(round(end * fps)))\n    count = max(1, last - first)\n    if first:\n        cap.set(cv2.CAP_PROP_POS_FRAMES, first)\n    even_w, even_h = width // 2 * 2, height // 2 * 2  # the encoders want even sizes\n\n    ffmpeg = _ffmpeg()\n    cmd = [ffmpeg, "-y", "-f", "rawvideo", "-pix_fmt", "rgba" if background is None else "bgr24",\n           "-s", f"{even_w}x{even_h}", "-r", f"{fps:.6f}", "-i", "-"]\n    with_audio = keep_audio\n    if with_audio:\n        cmd += ["-ss", f"{start:.3f}"]\n        if end is not None:\n            cmd += ["-t", f"{max(0.0, end - start):.3f}"]\n        cmd += ["-i", src]\n    cmd += ["-map", "0:v:0"] + (["-map", "1:a:0?"] if with_audio else [])\n    if background is None:\n        cmd += ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "30",\n                "-auto-alt-ref", "0"]\n        audio_codec = "libopus"\n    else:\n        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]\n        audio_codec = "aac"\n    if with_audio:\n        cmd += ["-c:a", audio_codec, "-b:a", "192k", "-shortest"]\n    cmd.append(out)\n\n    log = tempfile.TemporaryFile()\n    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,\n                            creationflags=_NO_WINDOW)\n    stopped = False\n    failed = None\n    done = 0\n    try:\n        for _ in range(count):\n            if cancel and cancel():\n                stopped = True\n                break\n            ok, frame = cap.read()\n            if not ok:\n                break\n            frame = frame[:even_h, :even_w]\n            alpha = alpha_of_bgr(frame, model_key)\n            if background is None:\n                rgba = cv2.cvtColor(frame, cv2.COLOR_BGR2RGBA)\n                rgba[:, :, 3] = alpha\n                data = rgba\n            else:\n                bgr_fill = np.array(background[::-1], dtype=np.float32)\n                a = (alpha.astype(np.float32) / 255.0)[:, :, None]\n                data = (frame * a + bgr_fill * (1.0 - a)).astype(np.uint8)\n            try:\n                proc.stdin.write(np.ascontiguousarray(data).tobytes())\n            except (BrokenPipeError, OSError):\n                failed = True  # FFmpeg quit early; its log says why\n                break\n            done += 1\n            if progress:\n                progress(done, count)\n    finally:\n        cap.release()\n        try:\n            proc.stdin.close()\n        except OSError:\n            pass\n        if stopped:\n            proc.kill()\n        proc.wait()\n    if stopped:\n        log.close()\n        if os.path.exists(out):\n            os.remove(out)\n        return None\n    if proc.returncode or failed:\n        log.seek(0)\n        tail = log.read().decode("utf-8", "ignore").strip().splitlines()[-3:]\n        log.close()\n        raise RuntimeError(" ".join(tail) or "FFmpeg could not save the video.")\n    log.close()\n    return out\n\n\n# ---------------------------------------------------------------------------\n# A GIF\n# ---------------------------------------------------------------------------\ndef rgba_to_gif_frame(rgba, colors=255):\n    """An RGBA frame as a palette image whose see-through pixels use palette slot 255."""\n    from PIL import Image\n    alpha = rgba.getchannel("A")\n    frame = rgba.convert("RGB").quantize(colors=max(2, min(255, colors)), method=Image.Quantize.FASTOCTREE)\n    frame.paste(255, alpha.point(lambda a: 255 if a < 128 else 0))\n    frame.info["transparency"] = 255\n    return frame\n\n\ndef save_gif(frames, out, durations, loop=0, colors=256):\n    """Save PIL frames as a GIF. Frames may be RGBA (see-through) or RGB. `colors` caps the\n    palette (fewer colours: a smaller, rougher GIF)."""\n    if frames[0].mode == "RGBA":\n        frames = [rgba_to_gif_frame(f, min(colors, 255)) for f in frames]\n        frames[0].save(out, save_all=True, append_images=frames[1:], duration=durations,\n                       loop=loop, transparency=255, disposal=2)\n        return\n    if colors < 256:\n        frames = [f.quantize(colors=colors) for f in frames]\n    frames[0].save(out, save_all=True, append_images=frames[1:], duration=durations,\n                   loop=loop, disposal=2)\n\n\ndef remove_gif(src, out, model_key, background, progress=None, cancel=None):\n    """Remove the background from every frame of a GIF and save the result to out (a .gif).\n    Returns out, or None if cancel() said to stop."""\n    from PIL import Image, ImageSequence\n    gif = Image.open(src)\n    n = getattr(gif, "n_frames", 1)\n    frames, durations = [], []\n    for i, frame in enumerate(ImageSequence.Iterator(gif), 1):\n        if cancel and cancel():\n            return None\n        durations.append(frame.info.get("duration", gif.info.get("duration", 100)) or 100)\n        frames.append(remove_pil(_flatten(frame), model_key, background))\n        if progress:\n            progress(i, n)\n    save_gif(frames, out, durations, loop=gif.info.get("loop", 0))\n    return out\n\n\ndef _flatten(frame):\n    """A GIF frame with its own see-through bits put on white, since the AI model reads RGB."""\n    from PIL import Image\n    rgba = frame.convert("RGBA")\n    base = Image.new("RGBA", rgba.size, (255, 255, 255, 255))\n    return Image.alpha_composite(base, rgba).convert("RGB")\n')

import cv2
from PIL import Image, ImageTk

import aio_djinn
import theme
from aio_filedialog import folder_var
from aio_paths import FILES_ROOT, tool_dir

history = _aio_undo.history
aio_pick = _aio_pick
bgr = _aio_bgremove

TOOL = "Video Trimmer"
VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv", ".wmv", ".m4v", ".ts", ".mts"}
TRIM_DIR = str(FILES_ROOT / TOOL / "Trimmed")

# Segment colour palette -- cycled through as segments are created, same
# spirit as LosslessCut's distinct per-segment colours.
PALETTE = [
    "#8a6d3f", "#2f8f8f", "#7c56a8", "#4f9a52", "#a8467c",
    "#c98b2c", "#3f74ae", "#af4b4b", "#5c8a3c", "#8a5c8a",
]

# Shortest a segment is ever allowed to be. Used both to refuse splitting
# something too thin already, and to stop Mark In/Out from squeezing a
# touching neighbor down to zero length (a zero-length segment can never
# be edited again -- its own start/end clamp to each other).


def _ffmpeg_path():
    return ffmpeg_locate.get_ffmpeg()


def _no_window_flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


class _Cancelled(Exception):
    pass


def out_ext(src, lossless, cut):
    """The ending of what an export makes. Always a container that really holds what is written."""
    if cut:
        return bgr.video_extension(cut[1])
    ext = os.path.splitext(src)[1].lower() or ".mp4"
    if not lossless and ext == ".wmv":     # re-encoding makes H.264, which WMV can't properly hold
        return ".mp4"
    return ext


def video_problem(path):
    """THE check every way of getting a video in uses (Open, drop, Send to).
    Returns None if the file is a video this app can open, else a sentence saying why not."""
    name = os.path.basename(path)
    if os.path.splitext(path)[1].lower() not in VIDEO_EXTS:
        return f"{name} isn't a video type this app opens."
    if not os.path.isfile(path):
        return f"{name} couldn't be found."
    cap = None
    try:
        cap = cv2.VideoCapture(path)
        ok = cap.isOpened() and cap.read()[0]
    except Exception:
        ok = False
    finally:
        if cap is not None:
            cap.release()
    return None if ok else f"{name} isn't a real video (it can't be read)."


def _fmt_tc(seconds):
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def _fmt_dur_short(seconds):
    seconds = max(0.0, seconds)
    m = int(seconds // 60)
    s = seconds % 60
    return f"{m}:{s:06.3f}"


def _parse_tc(text):
    text = text.strip()
    if not text:
        return None
    parts = text.split(":")
    try:
        if len(parts) == 3:
            h, m, s = parts
            return int(h) * 3600 + int(m) * 60 + float(s)
        if len(parts) == 2:
            m, s = parts
            return int(m) * 60 + float(s)
        return float(parts[0])
    except ValueError:
        return None


def _unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def build(parent, root):
    container = theme.Frame(parent)

    state = {
        "cap": None, "path": None, "fps": 30.0, "total_frames": 1,
        "duration": 0.0, "current_frame": 0, "playing": False,
        "alive": True, "lock": threading.RLock(), "generation": 0,
        "segments": [], "active": None, "out_dir": TRIM_DIR,
        "color_i": 0, "last_frame": None,
        "scrub_target": None, "scrub_event": threading.Event(),
        "_resume_pending": False,
        "playlist": [], "memory": {},   # several videos: Prev/Next, with each one's segments remembered
        "edited": set(),                # videos whose segments the person has changed
        "tick": None, "play_thread": None, "scrub_thread": None,
        "exports": [], "job": None, "job_counter": 0,
    }
    # What the helper threads hand to the screen. The threads never touch Tk themselves:
    # the screen's own timer (ui_tick) picks the newest picture up.
    box = {"frame": None, "no": 0, "fields": False, "ended": False, "scrub_done": False}
    box_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Top bar: Open / Keep audio / working dir / format / separate-files
    # ------------------------------------------------------------------
    topbar = theme.Panel(container)
    topbar.pack(fill="x", padx=8, pady=(8, 0))
    # Shown only while more than one video is open.
    playlist_row = theme.Frame(container)
    playlist_label = theme.Label(playlist_row, text="", muted=True, size=9)
    topbar_inner = theme.Frame(topbar, bg=theme.BG_PANEL)
    topbar_inner.pack(fill="x", padx=8, pady=8)

    cutout_row = theme.Frame(topbar, bg=theme.BG_PANEL)  # the Remove background options
    cutout_row.pack(fill="x", padx=8, pady=(0, 8))

    keep_audio_var = tk.BooleanVar(value=True)
    fast_copy_var = tk.BooleanVar(value=False)
    separate_var = tk.BooleanVar(value=False)  # True = separate files, False = merged file

    def toggle_separate():
        separate_var.set(not separate_var.get())
        refresh_mode_btn()

    def refresh_mode_btn():
        mode_btn.config(text="Separate files" if separate_var.get() else "Merge into one file")

    # ------------------------------------------------------------------
    # Main split: preview/timeline on the left, segment list on the right
    # ------------------------------------------------------------------
    main_area = theme.Frame(container)
    main_area.pack(fill="both", expand=True, padx=8, pady=6)

    # right_col (the fixed-width sidebar) is packed BEFORE left_col on
    # purpose. Tk's packer carves space out of the cavity in the order
    # widgets are packed. If the expanding left_col claimed its slice
    # first, shrinking the window would squeeze right_col's reserved
    # width down toward zero -- which is what made the "Segments to
    # export" panel disappear when the window was resized. Reserving
    # right_col's fixed 270px first guarantees it always gets that
    # space, and left_col (packed after, with expand=True) just fills
    # whatever is left.
    right_col = theme.Panel(main_area, width=270)
    right_col.pack(side="right", fill="y", padx=(8, 0))
    right_col.pack_propagate(False)

    left_col = theme.Frame(main_area)
    left_col.pack(side="left", fill="both", expand=True)

    # Outer wrapper carries the drag-and-drop hover border. Toggling its
    # highlightthickness must never change preview_host's own allocated
    # size (that's what previously let the video image and the hover
    # border disagree about where the frame's edges were), so the video
    # size calc below always measures preview_host itself, never this
    # wrapper.
    preview_outer = theme.Frame(left_col, bg="black", highlightthickness=0)
    preview_outer.pack(fill="both", expand=True)

    # Fixed-size preview host: its size is driven purely by the pack layout
    # (window size), never by the image it contains. The label is placed
    # (not packed) inside it so the label's own content can never feed back
    # into its parent's requested size -- that feedback loop was what made
    # the preview grow a little on every seek.
    preview_host = theme.Frame(preview_outer, bg="black")
    preview_host.pack(fill="both", expand=True, padx=2, pady=2)
    preview_host.pack_propagate(False)

    # video_label starts unplaced (not just imageless) -- an empty Label
    # still claims a small nonzero rect for its own padding/font metrics,
    # and that used to sit lifted above drop_hint from the very start, so
    # its edge sliced a visible black notch out of the hint text before any
    # video was ever opened. It only gets placed in show_frame(), once
    # there's an actual frame to show, so before that it takes up no space
    # at all and can't interfere with the hint.
    video_label = theme.Label(preview_host, bg="black")

    drop_hint = theme.Label(
        preview_host, text="Drag & drop a video here, or use Add Files…",
        bg="black", fg=theme.FG_MUTED,
    )
    drop_hint.place(relx=0.5, rely=0.5, anchor="center")

    timeline = theme.Scale(left_col, from_=0, to=1, orient="horizontal", showvalue=False)
    timeline.pack(fill="x", pady=(6, 0))

    seg_bar = theme.Canvas(left_col, height=28, bg=theme.BG_RAISED)
    seg_bar.pack(fill="x", pady=(4, 0))

    status = theme.Label(left_col, text="No video loaded", anchor="w", muted=True)
    status.pack(fill="x", pady=(4, 4))

    # Bottom transport bar: frame step / segment jump / play / timecodes
    transport = theme.Frame(left_col)
    transport.pack(fill="x", pady=(0, 4))

    # Segments header + scrollable card list + footer controls
    seg_header = theme.Frame(right_col, bg=theme.BG_PANEL)
    seg_header.pack(fill="x", padx=8, pady=(8, 4))
    theme.Label(seg_header, text="Segments to export:", bold=True, bg=theme.BG_PANEL).pack(side="left")

    seg_scroll_wrap = theme.Frame(right_col, bg=theme.BG_PANEL)
    seg_scroll_wrap.pack(fill="both", expand=True, padx=8)
    seg_canvas = theme.Canvas(seg_scroll_wrap, bg=theme.BG_PANEL, highlightthickness=0)
    seg_vscroll = ttk.Scrollbar(seg_scroll_wrap, orient="vertical", command=seg_canvas.yview)
    seg_inner = theme.Frame(seg_canvas, bg=theme.BG_PANEL)
    seg_inner_id = seg_canvas.create_window((0, 0), window=seg_inner, anchor="nw")
    seg_canvas.configure(yscrollcommand=seg_vscroll.set)
    seg_canvas.pack(side="left", fill="both", expand=True)
    seg_vscroll.pack(side="right", fill="y")

    def _on_seg_inner_configure(_e=None):
        seg_canvas.configure(scrollregion=seg_canvas.bbox("all"))

    def _on_seg_canvas_configure(e):
        seg_canvas.itemconfig(seg_inner_id, width=e.width)

    seg_inner.bind("<Configure>", _on_seg_inner_configure)
    seg_canvas.bind("<Configure>", _on_seg_canvas_configure)

    seg_controls_row = theme.Frame(right_col, bg=theme.BG_PANEL)
    seg_controls_row.pack(fill="x", padx=8, pady=(4, 2))

    seg_total_label = theme.Label(right_col, text="Segments total: 0:00.000", muted=True, bg=theme.BG_PANEL)
    seg_total_label.pack(fill="x", padx=8, pady=(0, 8))

    # Output folder: same "Save to:" row as the other tools.
    out_row = theme.Frame(container)
    out_row.pack(fill="x", padx=8, pady=(2, 2))
    out_dir_var = folder_var(TRIM_DIR)
    theme.Label(out_row, text="Save to:").pack(side="left", padx=(0, 4))
    theme.Entry(out_row, textvariable=out_dir_var).pack(side="left", fill="x", expand=True, padx=(0, 6))

    def browse_out_dir():
        start = out_dir_var.get().strip()
        if not os.path.isdir(start):
            start = TRIM_DIR if os.path.isdir(TRIM_DIR) else None
        chosen = filedialog.askdirectory(title="Choose where to save trimmed videos", initialdir=start)
        if chosen:
            out_dir_var.set(chosen)

    def open_out_dir():
        d = out_dir_var.get().strip() or TRIM_DIR
        try:
            os.makedirs(d, exist_ok=True)
            if sys.platform.startswith("win"):
                os.startfile(d)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as exc:  # noqa: BLE001
            status.config(text=f"Could not open the folder: {exc}", fg=theme.DANGER)

    theme.Button(out_row, "Browse…", command=browse_out_dir).pack(side="left", padx=2)
    theme.Button(out_row, "Open Folder", command=open_out_dir).pack(side="left", padx=2)

    export_row = theme.Frame(container)
    export_row.pack(fill="x", padx=8, pady=(2, 8))

    # ------------------------------------------------------------------
    # Preview / playback (mirrors the Video Player tool's approach)
    # ------------------------------------------------------------------
    def show_frame(frame):
        if not state["alive"]:
            return
        try:
            state["last_frame"] = frame
            drop_hint.place_forget()
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            img = Image.fromarray(rgb)
            w = max(1, preview_host.winfo_width() or 780)
            h = max(1, preview_host.winfo_height() or 420)
            img.thumbnail((w, h))
            photo = ImageTk.PhotoImage(img)
            video_label.imgtk = photo
            video_label.config(image=photo)
            video_label.place(relx=0.5, rely=0.5, anchor="center")
            video_label.lift()
        except Exception:
            pass

    def on_preview_resize(_event=None):
        # The very first Configure firing is the layout manager settling
        # from its initial 1x1 placeholder into the real, window-driven
        # size -- redraw whatever's on screen at that accurate size so the
        # frame never gets stuck rendered against a stale guessed size
        # (that mismatch was what let the video spill past its own box).
        if state["last_frame"] is not None:
            show_frame(state["last_frame"])

    preview_host.bind("<Configure>", on_preview_resize)

    def close_cap():
        cap = state["cap"]
        state["cap"] = None
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Segments: data + colour bar + card list
    # ------------------------------------------------------------------
    def next_color():
        c = PALETTE[state["color_i"] % len(PALETTE)]
        state["color_i"] += 1
        return c

    def make_segment(start, end, name=None):
        idx = len(state["segments"]) + 1
        return {
            "start": start, "end": end,
            "name": name or f"Segment {idx}",
            "color": next_color(),
        }

    def active_segment():
        return state["active"]

    def sort_segments():
        segs = state["segments"]
        segs.sort(key=lambda s: s["start"])

    def frame_duration():
        return 1.0 / state["fps"]

    def current_time():
        return state["current_frame"] / state["fps"]

    def redraw_seg_bar():
        if not state["alive"]:
            return
        seg_bar.delete("all")
        w = max(1, seg_bar.winfo_width())
        h = max(1, seg_bar.winfo_height())
        dur = max(0.0001, state["duration"])
        for seg in state["segments"]:
            x0 = (seg["start"] / dur) * w
            x1 = (seg["end"] / dur) * w
            outline = theme.FG if seg is state["active"] else seg["color"]
            width = 2 if seg is state["active"] else 1
            seg_bar.create_rectangle(x0, 2, x1, h - 2, fill=seg["color"], outline=outline, width=width)
        # playhead marker
        if dur > 0:
            px = (current_time() / dur) * w
            seg_bar.create_line(px, 0, px, h, fill=theme.FG, width=1)

    def select_segment(seg, seek=True):
        state["active"] = seg
        if seek and seg is not None:
            seek_to(seg["start"] * state["fps"])
        redraw_seg_bar()
        redraw_segment_panel()

    def on_seg_bar_click(event):
        w = max(1, seg_bar.winfo_width())
        dur = max(0.0001, state["duration"])
        t = max(0.0, min(dur, (event.x / w) * dur))
        for seg in state["segments"]:
            if seg["start"] <= t <= seg["end"]:
                select_segment(seg, seek=False)
                seek_to(t * state["fps"])
                return
        # Click landed in a gap -- between segments, or before/after all of
        # them -- rather than inside any segment's rectangle. That used to
        # just do nothing, since the loop above only ever fires seek_to()
        # when the click hits a segment. Still move the playhead there; we
        # just leave the active segment selection as it was.
        seek_to(t * state["fps"])

    seg_bar.bind("<Button-1>", on_seg_bar_click)
    seg_bar.bind("<Configure>", lambda e: redraw_seg_bar())

    def refresh_segment_stats():
        # Updates the per-card info line in place without a full rebuild --
        # cheap enough to call on every playhead move.
        for seg in state["segments"]:
            widgets = seg.get("_widgets")
            if not widgets:
                continue
            dur = max(0.0, seg["end"] - seg["start"])
            frames = int(round(dur * state["fps"]))
            text = f"{_fmt_dur_short(seg['start'])} \u2013 {_fmt_dur_short(seg['end'])}  \u2022  {_fmt_dur_short(dur)}  \u2022  {frames}f"
            if widgets["info"].cget("text") != text:
                widgets["info"].config(text=text)

    def refresh_total_label():
        total = sum(max(0.0, s["end"] - s["start"]) for s in state["segments"])
        seg_total_label.config(text=f"Segments total: {_fmt_dur_short(total)}")

    built_cards = []  # the segments the cards on screen were made for, in order

    def restyle_segment_cards():
        """Move the highlight without rebuilding the cards (rebuilding flickers)."""
        for seg in state["segments"]:
            widgets = seg["_widgets"]
            is_active = seg is state["active"]
            bg = theme.BG_HOVER if is_active else theme.BG_PANEL
            edge = theme.FG if is_active else theme.BORDER
            card = widgets["card"]
            if card.cget("bg") == bg:
                continue
            card.config(bg=bg, highlightthickness=2 if is_active else 1,
                        highlightbackground=edge, highlightcolor=edge)
            for widget in widgets["painted"]:
                widget.config(bg=bg)

    def redraw_segment_panel():
        segs = state["segments"]
        if len(segs) == len(built_cards) and all(a is b for a, b in zip(segs, built_cards)):
            restyle_segment_cards()
            refresh_segment_stats()
            refresh_total_label()
            refresh_timecode_fields()
            return
        built_cards[:] = segs
        for child in seg_inner.winfo_children():
            child.destroy()
        for i, seg in enumerate(state["segments"]):
            is_active = seg is state["active"]
            card = theme.Frame(
                seg_inner, bg=theme.BG_HOVER if is_active else theme.BG_PANEL,
                highlightthickness=2 if is_active else 1,
                highlightbackground=theme.FG if is_active else theme.BORDER,
                highlightcolor=theme.FG if is_active else theme.BORDER,
            )
            card.pack(fill="x", pady=(0, 3))

            head = theme.Frame(card, bg=card["bg"])
            head.pack(fill="x", padx=4, pady=(3, 0))

            swatch = theme.Canvas(head, width=8, height=8, bg=card["bg"], highlightthickness=0)
            swatch.pack(side="left", padx=(0, 4))
            swatch.create_oval(1, 1, 7, 7, fill=seg["color"], outline=seg["color"])
            number = theme.Label(head, text=f"{i + 1}", bg=card["bg"], muted=True, size=8)
            number.pack(side="left", padx=(0, 4))

            name_var = tk.StringVar(value=seg["name"])

            def commit_name(_e=None, seg=seg, var=name_var):
                new_name = var.get().strip() or seg["name"]
                if new_name != seg["name"]:
                    seg["name"] = new_name
                    mark_edit()

            name_entry = theme.Entry(
                head, textvariable=name_var, bg=card["bg"], fg=seg["color"],
                bd=0, highlightthickness=0, font=(theme.FONT_FAMILY, 9, "bold"),
                # width=1 drops the 20-character minimum, so fill="x" sizes the box and the
                # delete button always keeps its own space in this narrow sidebar.
                width=1,
            )
            name_entry.pack(side="left", fill="x", expand=True)
            name_entry.bind("<Return>", commit_name)
            name_entry.bind("<FocusOut>", commit_name)

            del_btn = theme.Button(head, "\u2715", command=lambda seg=seg: remove_segment(seg),
                                   size=8, padx=4, pady=0)
            del_btn.pack(side="right")

            info_lbl = theme.Label(card, text="", bg=card["bg"], muted=True, size=8)
            info_lbl.pack(fill="x", padx=4, pady=(0, 3), anchor="w")

            seg["_widgets"] = {"info": info_lbl, "card": card, "delete": del_btn,
                               "painted": (head, swatch, number, name_entry, info_lbl)}

            def select_this(_e=None, seg=seg):
                select_segment(seg)

            for w in (card, head, info_lbl):
                w.bind("<Button-1>", select_this)

        refresh_segment_stats()
        refresh_total_label()
        refresh_timecode_fields()  # the In/Out boxes follow the selected segment

    def remove_segment(seg):
        segs = state["segments"]
        if seg not in segs:
            return
        if len(segs) <= 1:  # the only segment is the whole job: deleting it deletes the video
            remove_video()
            return
        idx = segs.index(seg)
        # Removing a segment used to just drop it from the list, leaving
        # whatever range it covered as a dead gap -- most visibly after a
        # split, where deleting the piece you just cut off left the
        # original segment permanently smaller instead of restoring it.
        # Give that reclaimed range back to whichever touching neighbor
        # it was split from (previous segment first, then next), so
        # deleting a segment un-does the space it was taking up.
        EPS = 0.02
        prev_seg = segs[idx - 1] if idx > 0 else None
        next_seg = segs[idx + 1] if idx + 1 < len(segs) else None
        if prev_seg is not None and abs(prev_seg["end"] - seg["start"]) < EPS:
            prev_seg["end"] = seg["end"]
        elif next_seg is not None and abs(next_seg["start"] - seg["end"]) < EPS:
            next_seg["start"] = seg["start"]
        segs.remove(seg)
        state["active"] = segs[max(0, idx - 1)]
        redraw_seg_bar()
        redraw_segment_panel()
        mark_edit()
        # The In/Out boxes still showed the deleted segment's times until
        # the next timeline click; point them at the new active segment.
        refresh_timecode_fields()

    # Default length for a brand-new segment created by "+ Add", when
    # there's enough free space to fit one this long.
    DEFAULT_NEW_SEG_LEN = 3.0

    def find_gaps():
        """Free (uncovered) ranges of the timeline, sorted left to right,
        each at least frame_duration() long."""
        segs = sorted(state["segments"], key=lambda s: s["start"])
        gaps = []
        prev_end = 0.0
        for s in segs:
            if s["start"] - prev_end > frame_duration():
                gaps.append((prev_end, s["start"]))
            prev_end = max(prev_end, s["end"])
        if state["duration"] - prev_end > frame_duration():
            gaps.append((prev_end, state["duration"]))
        return gaps

    def add_segment_split():
        """Adds a new segment. Prefers free (uncovered) space -- the gap
        the playhead is sitting in, otherwise the nearest gap after it,
        otherwise the first gap anywhere -- so it never shrinks or moves
        an existing segment when there's room to avoid that.

        Right after opening a video, though, there's exactly one segment
        and it spans the entire clip -- zero free space anywhere. That's
        the most common moment someone reaches for "+ Add", so refusing
        outright there would make the button useless on first use. In
        that no-gap case, fall back to splitting the active segment (or
        the first one) in two, the same way this button used to always
        behave.
        """
        if state["path"] is None:
            return
        segs = state["segments"]
        if not segs:
            seg = make_segment(0.0, min(state["duration"], DEFAULT_NEW_SEG_LEN))
            segs.append(seg)
            state["active"] = seg
            redraw_seg_bar()
            redraw_segment_panel()
            mark_edit()
            return
        gaps = find_gaps()
        if gaps:
            t = current_time()
            gap = next((g for g in gaps if g[0] <= t <= g[1]), None)
            if gap is None:
                gap = next((g for g in gaps if g[0] >= t), gaps[0])
            gap_start, gap_end = gap
            length = min(DEFAULT_NEW_SEG_LEN, gap_end - gap_start)
            start = max(gap_start, min(t, gap_end - length))
            new_seg = make_segment(start, start + length)
            idx = 0
            while idx < len(segs) and segs[idx]["start"] < start:
                idx += 1
            segs.insert(idx, new_seg)
            state["active"] = new_seg
            redraw_seg_bar()
            redraw_segment_panel()
            mark_edit()
            return

        # No free space anywhere -- fall back to splitting.
        target = state["active"] if state["active"] in segs else segs[0]
        t = current_time()
        if t - target["start"] < frame_duration() - 1e-9 or target["end"] - t < frame_duration() - 1e-9 or not (target["start"] <= t <= target["end"]):
            # Playhead is right at (or outside) this segment's edge --
            # fall back to its midpoint instead of refusing.
            t = round((target["start"] + target["end"]) * state["fps"] / 2) / state["fps"]
        if target["end"] - target["start"] < 2 * frame_duration():
            status.config(text="This segment is too short to split further.", fg=theme.DANGER)
            return
        new_seg = make_segment(t, target["end"])
        target["end"] = t
        idx = segs.index(target)
        segs.insert(idx + 1, new_seg)
        state["active"] = new_seg
        redraw_seg_bar()
        redraw_segment_panel()
        mark_edit()

    def move_active(delta):
        segs = state["segments"]
        seg = state["active"]
        if seg is None or seg not in segs:
            return
        idx = segs.index(seg)
        new_idx = max(0, min(len(segs) - 1, idx + delta))
        if new_idx == idx:
            return
        segs.pop(idx)
        segs.insert(new_idx, seg)
        redraw_segment_panel()
        mark_edit()

    def jump_segment(delta):
        segs = state["segments"]
        if not segs:
            return
        seg = state["active"] or segs[0]
        idx = segs.index(seg) if seg in segs else 0
        idx = max(0, min(len(segs) - 1, idx + delta))
        select_segment(segs[idx])

    theme.Button(seg_controls_row, "+ Add", command=add_segment_split, kind="info", size=9).pack(side="left", padx=(0, 3))
    theme.Button(seg_controls_row, "− Remove", command=lambda: remove_segment(state["active"]), size=9).pack(side="left", padx=3)
    theme.Button(seg_controls_row, "↑", command=lambda: move_active(-1), size=9).pack(side="left", padx=3)
    theme.Button(seg_controls_row, "↓", command=lambda: move_active(1), size=9).pack(side="left", padx=3)

    # ------------------------------------------------------------------
    # Loading / seeking / playback
    # ------------------------------------------------------------------
    confirm = theme.ConfirmBar(container)
    confirm_kw = dict(fill="x", padx=8, pady=(0, 4), before=export_row)

    # ---- the saved draft: only a real edit by the person writes it --------------------------------
    def draft_file():
        return os.path.join(str(tool_dir(TOOL)), "draft.json")

    def plain(seg):
        return {k: seg[k] for k in ("name", "start", "end", "color")}

    def write_draft():
        remember_current()
        data = {"version": 1, "playlist": list(state["playlist"]), "current": state["path"],
                "videos": {p: {"segments": [plain(s) for s in segs], "active": idx, "color_i": ci}
                           for p, (segs, idx, ci) in state["memory"].items() if p in state["playlist"]}}
        try:
            tmp = draft_file() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, draft_file())
        except OSError:
            pass

    def mark_edit():
        """Called only by the handlers of a real edit (never by Undo, Redo, Open, Clear or leaving)."""
        if state["path"] is None:
            return
        state["edited"].add(state["path"])
        write_draft()

    def apply_saved(path):
        """Put back the segments saved for this video, kept inside the video's real length."""
        saved = state["memory"].get(path)
        if not saved:
            return
        segs, idx, color_i = saved
        dur = state["duration"]
        fixed = []
        for s in segs:
            try:
                a = max(0.0, min(float(s["start"]), dur))
                b = max(0.0, min(float(s["end"]), dur))
                color = s["color"] if isinstance(s.get("color"), str) else PALETTE[0]
                if b > a:
                    fixed.append({"name": str(s["name"]), "start": a, "end": b, "color": color})
            except (KeyError, TypeError, ValueError):
                continue
        if not fixed:
            return
        state["segments"] = fixed
        state["active"] = fixed[min(max(0, int(idx)), len(fixed) - 1)]
        state["color_i"] = int(color_i)
        redraw_seg_bar()
        redraw_segment_panel()
        refresh_timecode_fields()

    # ---- opening ----------------------------------------------------------------------------------
    def open_path(path):
        """Opens the video; if it can't be opened, nothing on screen changes."""
        cap = cv2.VideoCapture(path)
        ret, frame = (False, None)
        if cap.isOpened():
            ret, frame = cap.read()
        if not ret:
            cap.release()
            status.config(text=f"{os.path.basename(path)} couldn't be opened. Your work is unchanged.",
                          fg=theme.DANGER)
            return False
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
        pause()
        with state["lock"]:
            close_cap()
            state["cap"] = cap
            state["path"] = path
            state["fps"] = fps
            state["total_frames"] = total
            state["duration"] = total / fps
            state["current_frame"] = 0
            state["color_i"] = 0
            seg = make_segment(0.0, state["duration"], name="Segment 1")
            state["segments"] = [seg]
            state["active"] = seg
            state["generation"] += 1
            timeline.config(to=max(1, total - 1))
            _set_timeline_silently(0)
            status.config(
                text=f"{os.path.basename(path)}   \u2022   {_fmt_tc(state['duration'])}   \u2022   {fps:.2f} fps",
                fg=theme.FG_MUTED,
            )
        show_frame(frame)
        redraw_seg_bar()
        redraw_segment_panel()
        refresh_timecode_fields()
        return True

    def refresh_playlist():
        pl = state["playlist"]
        if len(pl) < 2 or state["path"] not in pl:
            playlist_row.pack_forget()
            return
        playlist_row.pack(fill="x", padx=8, pady=(4, 0), after=topbar)
        playlist_label.config(
            text=f"Video {pl.index(state['path']) + 1} of {len(pl)}:  {os.path.basename(state['path'])}")

    def remember_current():
        if state["path"] and state["segments"]:
            idx = state["segments"].index(state["active"]) if state["active"] in state["segments"] else 0
            state["memory"][state["path"]] = (list(state["segments"]), idx, state["color_i"])

    def switch_to(path):
        remember_current()
        if not open_path(path):
            return
        apply_saved(path)
        refresh_playlist()

    def step_video(delta):
        pl = state["playlist"]
        if len(pl) < 2 or state["path"] not in pl:
            return
        switch_to(pl[(pl.index(state["path"]) + delta) % len(pl)])

    def show_empty():
        """The screen with no video on it."""
        pause()
        with state["lock"]:
            close_cap()
            state.update(path=None, segments=[], active=None, duration=0.0, total_frames=1,
                         current_frame=0, last_frame=None, color_i=0)
            state["generation"] += 1
        timeline.config(to=1)
        _set_timeline_silently(0)
        video_label.place_forget()
        video_label.config(image="")
        video_label.imgtk = None
        drop_hint.config(text="Drag & drop a video here, or use Add Files\u2026")
        drop_hint.place(relx=0.5, rely=0.5, anchor="center")
        in_var.set(_fmt_tc(0))
        out_var.set(_fmt_tc(0))
        redraw_seg_bar()
        redraw_segment_panel()
        refresh_playlist()

    def remove_video():
        """Take the video on screen out of the trimmer. The file itself stays on disk."""
        path = state["path"]
        if path is None:
            return
        playlist = state["playlist"]
        index = playlist.index(path) if path in playlist else 0
        if path in playlist:
            playlist.remove(path)
        state["memory"].pop(path, None)
        state["edited"].discard(path)
        name = os.path.basename(path)
        if playlist:
            state["path"] = None  # so the removed video's segments aren't remembered again
            switch_to(playlist[min(index, len(playlist) - 1)])
        else:
            show_empty()
        status.config(text=f"Removed {name}. The file is still on your computer.", fg=theme.FG_MUTED)

    def clear_all():
        """Clear: every video and segment off the screen. Files are never touched."""
        if state["path"] is None:
            return
        state["playlist"] = []
        state["memory"].clear()
        state["edited"].clear()
        show_empty()
        status.config(text="Cleared. The video files are still on your computer.", fg=theme.FG_MUTED)

    def delete_key(event):
        if not state["alive"] or event.widget.winfo_class() in ("Entry", "TEntry", "TCombobox"):
            return  # Delete is editing some text
        remove_segment(state["active"])

    delete_binding = root.bind("<Delete>", delete_key, add="+")

    theme.Button(playlist_row, "\u25c0 Previous video", command=lambda: step_video(-1), size=9).pack(side="left", padx=(0, 6))
    theme.Button(playlist_row, "Next video \u25b6", command=lambda: step_video(1), size=9).pack(side="left", padx=(0, 10))
    playlist_label.pack(side="left")

    def add_videos(paths):
        """The ONE way a video gets in: Add Files, Add Folder, drag and drop, Send to and the saved draft.
        Videos are checked first; a refused file never replaces what is on screen."""
        paths = [os.path.normpath(str(p)) for p in paths]
        found, _ = theme.expand_drop(paths, exts=tuple(VIDEO_EXTS), recursive=False)
        wrong_ending = len([p for p in paths if os.path.isfile(p)]) - len(found)
        new, problems = [], []
        for p in found:
            if p in state["playlist"] or p in new:
                continue
            problem = video_problem(p)
            if problem:
                problems.append(problem)
            else:
                new.append(p)
        if wrong_ending > 0:
            problems.append(f"{wrong_ending} file(s) aren't a video type this app opens.")
        if not new:
            if problems:
                status.config(text=problems[0] + " Nothing was added.", fg=theme.DANGER)
            elif found:
                status.config(text="Already added.", fg=theme.FG_MUTED)
            else:
                status.config(text="No supported video files there.", fg=theme.DANGER)
            return False
        note = f" ({len(problems)} not added)" if problems else ""
        if state["path"] is None:             # opening into an empty trimmer: not an edit, no draft
            state["memory"].clear()
            state["edited"].clear()
            state["playlist"] = new
            if not open_path(new[0]):
                state["playlist"] = []
                return False
            refresh_playlist()
            if len(new) > 1:
                status.config(text=f"{len(new)} videos opened. Trim each one, then use Next video.{note}",
                              fg=theme.ACCENT)
            elif problems:
                status.config(text=f"{os.path.basename(new[0])} opened.{note}", fg=theme.FG_MUTED)
        else:                                 # adding to work in progress: an Insert, so the draft is written
            state["playlist"].extend(new)
            refresh_playlist()
            write_draft()
            status.config(text=f"Added {len(new)} video(s). Use Next video to reach them.{note}", fg=theme.ACCENT)
        return True

    def open_video():
        path_list = filedialog.askopenfilenames(
            title="Open video(s)",
            filetypes=[("Video files", "*.mp4 *.avi *.mov *.mkv *.webm *.flv *.wmv *.m4v *.ts *.mts")],
        )
        if path_list:
            add_videos(path_list)

    def open_video_folder():
        paths = aio_pick.pick_folder(root, tuple(sorted(VIDEO_EXTS)), what="videos")
        if paths:
            add_videos(paths)

    def restore_draft():
        """Bring back the work saved the last time. Writes nothing."""
        if not state["alive"] or state["path"] is not None:
            return
        try:
            with open(draft_file(), encoding="utf-8") as f:
                data = json.load(f)
            paths = [p for p in data.get("playlist", []) if isinstance(p, str)]
            have = [p for p in paths if os.path.isfile(p) and os.path.splitext(p)[1].lower() in VIDEO_EXTS]
            if not have:
                return
            current = data.get("current") if data.get("current") in have else have[0]
            videos = data.get("videos", {})
            for p in have:
                v = videos.get(p)
                if isinstance(v, dict) and isinstance(v.get("segments"), list):
                    state["memory"][p] = (v["segments"], v.get("active", 0), v.get("color_i", 0))
                    state["edited"].add(p)
        except (OSError, ValueError, AttributeError, TypeError):
            return
        state["playlist"] = have
        if not open_path(current):
            state["playlist"] = []
            state["memory"].clear()
            state["edited"].clear()
            return
        apply_saved(current)
        refresh_playlist()
        lost = len(paths) - len(have)
        status.config(text="Your work from last time is back."
                      + (f" {lost} video(s) couldn't be found." if lost else ""), fg=theme.FG_MUTED)

    def seek_to(frame_no):
        with state["lock"]:
            cap = state["cap"]
            if cap is None:
                return
            was_playing = state["playing"]
            state["playing"] = False
            frame_no = max(0, min(round(frame_no), state["total_frames"] - 1))
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_no)
            ret, frame = cap.read()
            if ret:
                state["current_frame"] = frame_no
                _set_timeline_silently(frame_no)
        if ret:
            root.after(0, show_frame, frame)
        redraw_seg_bar()
        refresh_timecode_fields()
        if was_playing:
            play()

    def _set_timeline_silently(value):
        """Move the slider to reflect a playhead change that already
        happened (from seek_to, play_loop, or opening a video).
        """
        timeline.set(value)

    def _kb_seek(delta):
        def handler(_event):
            seek_to(state["current_frame"] + delta)
            return "break"
        return handler

    # Mouse-driven scrubbing is fully owned by our own Button-1/B1-Motion/
    # ButtonRelease-1 handlers above (each returns "break", so Tk's own
    # drag-to-set-value handling for this widget never runs). That used
    # to leave a real problem for the Scale's -command hook (on_seek):
    # every root.after(0, _set_timeline_silently, ...) call from
    # play_loop -- one per played frame -- also feeds this same "did the
    # value change" mechanism, and Tk defers that command to the next
    # idle tick rather than firing it inline. If the main thread ever
    # falls a beat behind (redrawing several colored segment rectangles
    # on the seg bar is pricier than a plain empty one, so this got
    # worse specifically while playing over a segment), a queued, by-now-
    # stale playhead value would fire after state["current_frame"] had
    # already moved further ahead -- and there was no reliable way to
    # tell that stale echo apart from a real seek request. It looked
    # like one, so it triggered a full blocking seek_to() rewind on the
    # main thread mid-playback, which also spawned a brand-new play_loop
    # thread on top of the one already running -- freezing the app.
    # Since mouse scrubbing no longer depends on this channel at all,
    # the fix is to stop using it rather than trying to patch the race:
    # drop the -command hook entirely, and wire the one thing that
    # legitimately still needs it -- keyboard arrow-key nudging while
    # the slider has focus -- straight to our own controlled seek calls
    # instead.
    timeline.bind("<Left>", _kb_seek(-1))
    timeline.bind("<Right>", _kb_seek(1))

    # Tk's stock Scale only nudges the handle by one small step when you
    # click the trough (not the handle itself) -- it doesn't jump to the
    # click position. On a video scrubber that reads as "I clicked and
    # nothing happened", since a one-frame nudge is invisible. Compute the
    # clicked position ourselves and seek there.
    #
    # The real cost here isn't thread spawning -- it's that seek_to()'s
    # cap.set()/cap.read() runs directly on the Tk callback, i.e. the
    # SAME thread that drives the whole UI. Seeking to an arbitrary frame
    # can be slow (the codec may have to decode forward from the nearest
    # keyframe), so every seek call freezes the entire app -- menus,
    # redraws, the video image itself -- for however long that decode
    # takes. A drag fires <B1-Motion> dozens of times a second, so a
    # pause-per-event, throttle-by-time approach still leaves each
    # individual seek blocking the UI thread; spacing slow freezes out
    # doesn't make them not-freezes, and a plain click without any drag
    # was actually made worse that way (paying for two full blocking
    # seeks -- one on press, one on release -- for what used to be one).
    #
    # The actual fix is to get the decode off the UI thread. A single
    # long-lived worker thread owns the "where do we want to be" target:
    # every press/drag/release just overwrites that target and pings the
    # worker, which is instant and never blocks. The worker always reads
    # the latest target when it wakes up, so a fast drag naturally
    # collapses to "seek to wherever the mouse ended up" instead of
    # working through a queue of now-stale in-between positions. The
    # worker does the actual cap.set()/cap.read() on its own thread and
    # hands the resulting frame back to the UI thread via root.after(),
    # exactly like play_loop already does -- so the UI stays responsive
    # and keeps redrawing the whole time a seek is in flight.
    def post_frame(frame, no, fields):
        with box_lock:
            box.update(frame=frame, no=no, fields=fields)

    def _scrub_worker():
        while state["alive"]:
            state["scrub_event"].wait()
            state["scrub_event"].clear()
            target = state["scrub_target"]
            state["scrub_target"] = None
            if target is None or not state["alive"]:
                continue
            with state["lock"]:
                cap = state["cap"]
                if cap is None:
                    continue
                frame_no = max(0, min(round(target), state["total_frames"] - 1))
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_no)
                ret, frame = cap.read()
                if ret:
                    state["current_frame"] = frame_no
            if ret:
                post_frame(frame, frame_no, True)
                with box_lock:
                    box["scrub_done"] = True

    def ui_tick():
        """The screen's own timer: shows what the helper threads posted and checks on the export."""
        if not state["alive"]:
            return
        with box_lock:
            frame, no, fields = box["frame"], box["no"], box["fields"]
            ended, scrub_done = box["ended"], box["scrub_done"]
            box.update(frame=None, ended=False, scrub_done=False)
        if frame is not None:
            show_frame(frame)
            _set_timeline_silently(no)
            redraw_seg_bar()
            if fields:
                refresh_timecode_fields()
        if ended:
            play_btn.config(text="Play")
            _set_timeline_silently(max(0, state["total_frames"] - 1))
        if scrub_done and state.get("_resume_pending"):
            state["_resume_pending"] = False
            play()
        poll_export()
        state["tick"] = root.after(15, ui_tick)

    def _request_scrub(event):
        # Use the slider's actual travel, excluding the knob's margins.
        hi = max(1, state["total_frames"] - 1)
        left, right = timeline.coords(0)[0], timeline.coords(hi)[0]
        frac = max(0.0, min(1.0, (event.x - left) / max(1, right - left)))
        state["scrub_target"] = round(frac * hi)
        state["scrub_event"].set()

    def _timeline_press(event):
        if state["playing"]:
            state["_resume_pending"] = True
            pause()
        _request_scrub(event)
        return "break"

    def _timeline_drag(event):
        _request_scrub(event)
        return "break"

    def _timeline_release(event):
        _request_scrub(event)
        return "break"

    state["scrub_thread"] = threading.Thread(target=_scrub_worker, daemon=True)
    state["scrub_thread"].start()
    timeline.bind("<Button-1>", _timeline_press)
    timeline.bind("<B1-Motion>", _timeline_drag)
    timeline.bind("<ButtonRelease-1>", _timeline_release)

    def play_loop(generation):
        while state["alive"] and state["playing"] and generation == state["generation"]:
            started = time.monotonic()
            with state["lock"]:
                cap = state["cap"]
                if cap is None:
                    break
                ret, frame = cap.read()
                if not ret:
                    state["playing"] = False
                    with box_lock:
                        box["ended"] = True
                    break
                state["current_frame"] = int(cap.get(cv2.CAP_PROP_POS_FRAMES)) - 1
                current = state["current_frame"]
            post_frame(frame, current, False)
            delay = max(0.001, (1.0 / max(1.0, state["fps"])) - (time.monotonic() - started))
            time.sleep(delay)

    def play():
        if state["cap"] is None or state["playing"]:
            return
        if state["current_frame"] >= state["total_frames"] - 1:
            seek_to(0)
        # Every Play starts a new playback generation. This invalidates any
        # previous play_loop thread that may still be unwinding after Pause/Seek.
        state["generation"] += 1
        state["playing"] = True
        play_btn.config(text="Pause")
        generation = state["generation"]
        state["play_thread"] = threading.Thread(target=play_loop, args=(generation,), daemon=True)
        state["play_thread"].start()

    def pause():
        state["playing"] = False
        # Invalidate the current playback loop immediately. The old thread may
        # still be inside cap.read(), but it will not be eligible to continue
        # once that blocking call returns.
        state["generation"] += 1
        play_btn.config(text="Play")

    def toggle_play():
        if state["playing"]:
            pause()
        else:
            play()

    def step_frames(delta):
        pause()
        seek_to(state["current_frame"] + delta)

    # ------------------------------------------------------------------
    # In / out fields for the active segment
    # ------------------------------------------------------------------
    in_var = tk.StringVar(value=_fmt_tc(0))
    out_var = tk.StringVar(value=_fmt_tc(0))

    def refresh_timecode_fields():
        seg = state["active"]
        if seg is None:
            return
        in_var.set(_fmt_tc(seg["start"]))
        out_var.set(_fmt_tc(seg["end"]))
        refresh_segment_stats()

    def prev_neighbor(seg):
        """The segment immediately to the left of seg on the timeline (the
        one with the greatest start at or before seg's own start), or None.
        """
        segs = state["segments"]
        candidates = [s for s in segs if s is not seg and s["start"] <= seg["start"]]
        return max(candidates, key=lambda s: s["start"]) if candidates else None

    def next_neighbor(seg):
        """The segment immediately to the right of seg on the timeline (the
        one with the smallest start at or after seg's own end), or None.
        """
        segs = state["segments"]
        candidates = [s for s in segs if s is not seg and s["start"] >= seg["end"]]
        return min(candidates, key=lambda s: s["start"]) if candidates else None

    def set_start(seg, desired):
        """Move seg's start to `desired`. A segment that shares its edge
        with seg (touching, no gap -- the normal case right after a split)
        used to be a hard wall: neighbor_bounds() clamped seg["start"] to
        that shared point in both directions, so once two segments were
        touching, that boundary could never move again -- Mark In / typing
        a new in-point would silently snap back to where it already was.
        Now moving past a touching neighbor's edge shrinks that neighbor
        to match, like dragging the shared cut point between two clips.
        The floor leaves the neighbor at least frame_duration() long -- letting
        it go all the way to the neighbor's own start would collapse the
        neighbor to zero length, and a zero-length segment can never be
        edited again afterwards (its own start/end clamp to each other,
        so its Mark In/Out silently stop responding no matter where the
        playhead is). 0 if there's no left neighbor at all.

        The ceiling used to be seg["end"] - frame_duration() -- i.e. the start
        could never move past the segment's OWN current end, no matter how
        much free timeline sat beyond it. That's not a wall you'd notice
        as an error: the playhead could be seconds past the segment's end,
        Mark In would silently clamp back to just inside the unchanged
        end, and it looked exactly like the click did nothing. The real
        ceiling should be the next neighbor's territory (or the clip's
        full duration with no next neighbor) -- same as set_end already
        uses -- and if that drags the start past the current end, the end
        comes along with it (eating into a touching next neighbor, same
        as remove_segment already does when reclaiming space).
        """
        prev = prev_neighbor(seg)
        nxt = next_neighbor(seg)
        lo = (prev["start"] + frame_duration()) if prev is not None else 0.0
        hi = (nxt["end"] - frame_duration()) if nxt is not None else state["duration"]
        new_start = max(lo, min(desired, hi - frame_duration()))
        seg["start"] = new_start
        if prev is not None and new_start < prev["end"]:
            prev["end"] = new_start
        if seg["end"] < new_start + frame_duration():
            seg["end"] = min(hi, new_start + frame_duration())
            if nxt is not None and seg["end"] > nxt["start"]:
                nxt["start"] = seg["end"]

    def set_end(seg, desired):
        """Mirror of set_start for the right edge -- same fix applies:
        the floor used to be seg["start"] + frame_duration(), so Mark Out
        could never move before the segment's own current start even
        with free space to the left. Now the floor is the previous
        neighbor's territory (or 0), and moving the end there drags the
        start along with it if needed.
        """
        prev = prev_neighbor(seg)
        nxt = next_neighbor(seg)
        hi = (nxt["end"] - frame_duration()) if nxt is not None else state["duration"]
        lo = (prev["start"] + frame_duration()) if prev is not None else 0.0
        new_end = min(hi, max(desired, lo + frame_duration()))
        seg["end"] = new_end
        if nxt is not None and new_end > nxt["start"]:
            nxt["start"] = new_end
        if seg["start"] > new_end - frame_duration():
            seg["start"] = max(lo, new_end - frame_duration())
            if prev is not None and seg["start"] < prev["end"]:
                prev["end"] = seg["start"]

    def mark_in_from_playhead():
        seg = state["active"]
        if seg is None:
            return
        before = (seg["start"], seg["end"])
        set_start(seg, current_time())
        refresh_timecode_fields()
        redraw_seg_bar()
        if before != (seg["start"], seg["end"]):
            mark_edit()

    def mark_out_from_playhead():
        seg = state["active"]
        if seg is None:
            return
        before = (seg["start"], seg["end"])
        set_end(seg, current_time())
        refresh_timecode_fields()
        redraw_seg_bar()
        if before != (seg["start"], seg["end"]):
            mark_edit()

    def commit_in_entry(_event=None):
        seg = state["active"]
        if seg is None:
            return
        value = _parse_tc(in_var.get())
        before = (seg["start"], seg["end"])
        if value is not None:
            set_start(seg, value)
        refresh_timecode_fields()
        redraw_seg_bar()
        if before != (seg["start"], seg["end"]):
            mark_edit()

    def commit_out_entry(_event=None):
        seg = state["active"]
        if seg is None:
            return
        value = _parse_tc(out_var.get())
        before = (seg["start"], seg["end"])
        if value is not None:
            set_end(seg, value)
        refresh_timecode_fields()
        redraw_seg_bar()
        if before != (seg["start"], seg["end"]):
            mark_edit()

    # ------------------------------------------------------------------
    # Bottom transport bar (LosslessCut-style: jump / step / play / marks)
    # ------------------------------------------------------------------
    # Same style as the GIF Maker: plain text buttons, Play first, then Start Point and End Point;
    # Add Files and Add Folder on the right. (Arrow keys on the slider still step one frame.)
    # The right-hand buttons are packed first: when the window is narrow, the widgets packed
    # last are the ones that get squeezed, and this used to cut "Add Files" in half.
    # Packed from the right so they read Add Files, Add Folder, left to right.
    theme.Button(transport, "Add Folder…", command=open_video_folder).pack(side="right", padx=(8, 0))
    theme.Button(transport, "Add Files…", command=open_video).pack(side="right", padx=(8, 0))
    theme.Button(transport, "Clear", command=clear_all).pack(side="right", padx=(8, 0))

    seg_count_label = theme.Label(transport, text="0 / 0", muted=True)
    seg_count_label.pack(side="right", padx=(10, 8))

    play_btn = theme.Button(transport, "Play", command=toggle_play)
    play_btn.pack(side="left", padx=(0, 8))
    theme.Button(transport, "Start Point", command=mark_in_from_playhead).pack(side="left", padx=(0, 8))
    theme.Button(transport, "End Point", command=mark_out_from_playhead).pack(side="left", padx=(0, 8))
    theme.Button(transport, "Prev Segment", command=lambda: jump_segment(-1)).pack(side="left", padx=(0, 8))
    theme.Button(transport, "Next Segment", command=lambda: jump_segment(1)).pack(side="left", padx=(0, 8))

    def _refresh_seg_count(*_a):
        if not state["alive"]:
            return
        try:
            segs = state["segments"]
            seg = state["active"]
            idx = (segs.index(seg) + 1) if seg in segs else 0
            seg_count_label.config(text=f"{idx} / {len(segs)}")
        except tk.TclError:
            return
        root.after(200, _refresh_seg_count)

    root.after(200, _refresh_seg_count)

    # ------------------------------------------------------------------
    # Top bar widgets (built after the callbacks above exist)
    # ------------------------------------------------------------------
    theme.Checkbutton(
        topbar_inner, text="🔊 Keep audio", variable=keep_audio_var, bg=theme.BG_PANEL,
    ).pack(side="left", padx=(0, 16))
    theme.Checkbutton(
        topbar_inner, text="Fast copy (cuts at keyframes)", variable=fast_copy_var, bg=theme.BG_PANEL,
    ).pack(side="left", padx=(0, 16))
    remove_bg_var = tk.BooleanVar(value=False)
    theme.Checkbutton(
        cutout_row, text="Remove background", variable=remove_bg_var, bg=theme.BG_PANEL,
    ).pack(side="left", padx=(0, 12))
    theme.Label(cutout_row, text="Model", bg=theme.BG_PANEL).pack(side="left", padx=(0, 4))
    bg_model_var = tk.StringVar(value=bgr.MODEL_LABELS[0])
    ttk.Combobox(cutout_row, textvariable=bg_model_var, values=bgr.MODEL_LABELS,
                 state="readonly", width=24).pack(side="left", padx=(0, 12))
    theme.Label(cutout_row, text="Background", bg=theme.BG_PANEL).pack(side="left", padx=(0, 4))
    bg_fill_var = tk.StringVar(value=bgr.BACKGROUND_LABELS[0])
    ttk.Combobox(cutout_row, textvariable=bg_fill_var, values=bgr.BACKGROUND_LABELS,
                 state="readonly", width=14).pack(side="left", padx=(0, 8))
    theme.Label(cutout_row, text="Re-encodes the video. Transparent saves a WebM.", muted=True,
                size=9, bg=theme.BG_PANEL).pack(side="left")
    mode_btn = theme.Button(topbar_inner, "Separate files", command=toggle_separate, size=9)
    mode_btn.pack(side="right")
    refresh_mode_btn()

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def build_cut_cmd(ffmpeg, src, start, end, out_path, lossless, keep_audio, force_cpu=False):
        duration = max(0.0, end - start)
        audio_flags = [] if keep_audio else ["-an"]
        if lossless:
            # Input-side seek is fast and avoids re-encoding, but (like
            # LosslessCut's default) it snaps to the nearest keyframe.
            return [
                ffmpeg, "-y", "-ss", f"{start:.3f}", "-i", src, "-t", f"{duration:.3f}",
                "-c", "copy", *audio_flags, "-avoid_negative_ts", "make_zero", out_path,
            ], False
        # Output-side seek forces a re-encode but lands on the exact frame.
        device_args = []
        vf_parts = []
        audio_codec = ["-c:a", "aac", "-b:a", "192k"]
        if out_path.lower().endswith(".webm"):      # WebM can only hold VP8/VP9 and Vorbis/Opus
            encode_args = ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-pix_fmt", "yuv420p"]
            audio_codec = ["-c:a", "libopus", "-b:a", "128k"]
            used_gpu = False
        elif force_cpu:
            encode_args = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
            used_gpu = False
        else:
            encode_args, used_gpu = gpu_video.video_encode_args(ffmpeg, 18, preset="medium", want="h264")
            if used_gpu:
                device_args = gpu_video.hw_device_args(ffmpeg, want="h264")
                vf_parts = gpu_video.upload_filter_parts(ffmpeg, want="h264")
        cmd = [
            ffmpeg, "-y", *device_args, "-i", src, "-ss", f"{start:.6f}", "-t", f"{duration:.6f}",
        ]
        if vf_parts:
            cmd += ["-vf", ",".join(vf_parts)]
        cmd += encode_args
        if keep_audio:
            cmd += audio_codec
        else:
            cmd += ["-an"]
        cmd.append(out_path)
        return cmd, used_gpu

    # ---- exporting (rule: stoppable at once, working files under a name of its own) -------------------
    # The export runs on a helper thread that never touches Tk. It reports to job["q"], which the
    # screen's timer reads, so leaving or pressing Stop can never make the two wait on each other.
    def kill_proc(proc):
        if proc is None:
            return
        try:
            if os.name == "nt":
                proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass

    def run_ffmpeg(job, cmd):
        if job["cancel"].is_set():
            raise _Cancelled()
        cmd = [cmd[0], "-nostdin", "-loglevel", "error"] + cmd[1:]
        kw = {"start_new_session": True} if os.name != "nt" else {"creationflags": _no_window_flags()}
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, **kw)
        job["proc"] = proc
        if job["cancel"].is_set():
            kill_proc(proc)
        err = proc.communicate()[1]
        job["proc"] = None
        if job["cancel"].is_set():
            raise _Cancelled()
        if proc.returncode != 0:
            raise RuntimeError(err.decode("utf-8", "ignore")[-800:])

    def run_cut(job, ffmpeg, src, start, end, out_path, lossless, keep_audio):
        """Build + run a cut, retrying once on the CPU encoder if the GPU
        (AMF) encoder was used but ffmpeg rejected it at run time."""
        cmd, used_gpu = build_cut_cmd(ffmpeg, src, start, end, out_path, lossless, keep_audio)
        try:
            run_ffmpeg(job, cmd)
        except _Cancelled:
            raise
        except Exception:
            if not used_gpu:
                raise
            cpu_cmd, _ = build_cut_cmd(
                ffmpeg, src, start, end, out_path, lossless, keep_audio, force_cpu=True,
            )
            run_ffmpeg(job, cpu_cmd)

    def export_worker(job, src, segments, lossless, merge, keep_audio, cut=None):
        """cut is (model key, fill colour or None) when the background should be removed."""
        q, stage = job["q"], job["stage"]
        ffmpeg = _ffmpeg_path()
        base = os.path.splitext(os.path.basename(src))[0]
        ext = out_ext(src, lossless, cut)

        def make_piece(seg, out_path, number):
            if not cut:
                run_cut(job, ffmpeg, src, seg["start"], seg["end"], out_path, lossless, keep_audio)
                return

            def progress(done, total):
                q.put(("status", f"Removing the background\u2026 part {number}/{len(segments)}, frame {done}/{total}"))
            made = bgr.remove_video(src, out_path, cut[0], cut[1], progress, job["cancel"].is_set,
                                    start=seg["start"], end=seg["end"], keep_audio=keep_audio)
            if made is None or job["cancel"].is_set():
                raise _Cancelled()

        try:
            results = []
            if merge and len(segments) > 1:
                tmp_files = []
                for i, seg in enumerate(segments):
                    tmp_path = os.path.join(stage, f"part{i}{ext}")
                    make_piece(seg, tmp_path, i + 1)
                    tmp_files.append(tmp_path)
                list_path = os.path.join(stage, "concat.txt")
                with open(list_path, "w", encoding="utf-8") as f:
                    for tp in tmp_files:
                        escaped = tp.replace("'", "'\\''")
                        f.write(f"file '{escaped}'\n")
                merged = os.path.join(stage, f"merged{ext}")
                run_ffmpeg(job, [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", list_path, "-c", "copy", merged])
                results.append((merged, f"{base}_merged{ext}"))
            else:
                for number, seg in enumerate(segments, 1):
                    safe_name = "".join(c for c in seg["name"] if c.isalnum() or c in " _-").strip() or "segment"
                    tmp_path = os.path.join(stage, f"piece{number}{ext}")
                    make_piece(seg, tmp_path, number)
                    results.append((tmp_path, f"{base}_{safe_name}{ext}"))
            job["results"] = results
            q.put(("done", ""))
        except _Cancelled:
            q.put(("cancelled", ""))
        except Exception as e:  # noqa: BLE001
            q.put(("error", str(e)))

    def poll_export():
        job = state["job"]
        if job is None:
            return
        try:
            while True:
                kind, text = job["q"].get_nowait()
                if kind == "status":
                    status.config(text=text, fg=theme.FG_MUTED)
                else:
                    finish_export(job, kind, text)
                    return
        except _queue.Empty:
            pass

    def finish_export(job, kind, text):
        """Screen's thread: only the current job gives its files their real names, and only if not stopped."""
        state["job"] = None
        export_btn.config(state="normal")
        stop_btn.config(state="disabled")
        outputs = []
        if kind == "done" and not job["cancel"].is_set():
            try:
                for tmp, final in job["results"]:
                    dest = _unique_path(os.path.join(job["out_dir"], final))
                    os.replace(tmp, dest)
                    outputs.append(dest)
            except OSError as exc:
                kind, text = "error", f"Couldn't save the file: {exc}"
        shutil.rmtree(job["stage"], ignore_errors=True)   # this job's own folder, and nothing else
        if kind == "done" and outputs:
            state["exports"] = list(outputs)
            names = ", ".join(os.path.basename(p) for p in outputs)
            status.config(text=f"Saved {len(outputs)} file(s) to {job['out_dir']}: {names}", fg=theme.ACCENT)
        elif kind == "cancelled" or job["cancel"].is_set():
            status.config(text="Export stopped. Nothing was saved.", fg=theme.FG_MUTED)
        else:
            status.config(text=text or "Export failed. Is imageio-ffmpeg installed?", fg=theme.DANGER)

    def stop_export():
        job = state["job"]
        if job is None:
            return
        job["cancel"].set()
        kill_proc(job["proc"])
        status.config(text="Stopping\u2026", fg=theme.FG_MUTED)

    def start_export(segments, out_dir, cut):
        state["job_counter"] += 1
        stage = os.path.join(out_dir, f".trim_{os.getpid()}_{state['job_counter']}_{random.randrange(10**8):08d}")
        try:
            os.makedirs(stage)
        except OSError as e:
            status.config(text=f"Can't use that save folder: {e}", fg=theme.DANGER)
            return
        job = {"cancel": threading.Event(), "proc": None, "stage": stage, "out_dir": out_dir,
               "q": _queue.Queue(), "results": [], "thread": None}
        state["job"] = job
        state["out_dir"] = out_dir
        export_btn.config(state="disabled")
        stop_btn.config(state="normal")
        status.config(text="Removing the background\u2026" if cut else "Exporting...", fg=theme.FG_MUTED)
        job["thread"] = threading.Thread(
            target=export_worker,
            args=(job, state["path"], segments, fast_copy_var.get(), not separate_var.get(),
                  keep_audio_var.get(), cut),
            daemon=True)
        job["thread"].start()

    def do_export():
        if state["job"] is not None:
            return
        if state["path"] is None:
            status.config(text="Open a video first.", fg=theme.DANGER)
            return
        segments = [s for s in state["segments"] if s["end"] > s["start"]]
        if not segments:
            status.config(text="Add at least one segment before exporting.", fg=theme.DANGER)
            return
        out_dir = out_dir_var.get().strip() or TRIM_DIR
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as e:
            status.config(text=f"Can't use that save folder: {e}", fg=theme.DANGER)
            return
        cut = None
        if remove_bg_var.get():
            if not bgr.available():
                status.config(text=bgr.MISSING_MESSAGE, fg=theme.DANGER)
                return
            cut = (bgr.MODEL_KEYS[bg_model_var.get()], bgr.BACKGROUNDS[bg_fill_var.get()])
        # hand the export thread copies; the cards on screen keep their widgets
        segments = [{k: v for k, v in seg.items() if k != "_widgets"} for seg in segments]
        try:
            missing = cut and not aio_djinn.model_path(TOOL, cut[0] + ".onnx").is_file()
        except aio_djinn.DjinnError as exc:
            status.config(text=str(exc), fg=theme.DANGER)
            return
        if missing:
            confirm.ask("The first time, this downloads a model (up to about 180 MB) into Files/Video Trimmer/models. Download it?",
                        on_yes=lambda: start_export(segments, out_dir, cut), confirm_text="Download",
                        pack_kw=confirm_kw)
            return
        start_export(segments, out_dir, cut)

    export_btn = theme.Button(export_row, "\u2702  Export", command=do_export, kind="info", size=12)
    export_btn.pack(side="right", padx=3)
    stop_btn = theme.Button(export_row, "Stop", command=stop_export, kind="danger", size=12, state="disabled")
    stop_btn.pack(side="right", padx=3)
    aio_djinn.send_button(export_row, lambda: [p for p in state["exports"] if os.path.isfile(p)],
                          text="Send to…").pack(side="right", padx=3)

    theme.enable_drop(root, [container], add_videos, highlight=preview_outer)

    def cleanup():
        """Leaving: stop everything at once. None of the helper threads touches Tk, so nothing can deadlock."""
        state["alive"] = False
        state["playing"] = False
        try:
            root.unbind("<Delete>", delete_binding)
        except tk.TclError:
            pass
        state["generation"] += 1
        state["scrub_event"].set()  # wake the scrub worker so it can exit
        if state["tick"] is not None:
            try:
                root.after_cancel(state["tick"])
            except Exception:
                pass
        job = state["job"]
        if job is not None:         # an export in progress: end ffmpeg and remove only this job's folder
            job["cancel"].set()
            kill_proc(job["proc"])
            if job["thread"] is not None:
                job["thread"].join(timeout=0.5)
            shutil.rmtree(job["stage"], ignore_errors=True)
            state["job"] = None
        for key in ("play_thread", "scrub_thread"):
            t = state[key]
            if t is not None and t.is_alive():
                t.join(timeout=0.5)
        with state["lock"]:
            close_cap()

    def get_segments():
        return ([{k: v for k, v in s.items() if k != "_widgets"} for s in state["segments"]],)

    def put_segments(saved):
        at = state["segments"].index(state["active"]) if state["active"] in state["segments"] else 0
        state["segments"] = [dict(s) for s in saved[0]]
        state["active"] = state["segments"][min(at, len(state["segments"]) - 1)] if state["segments"] else None
        redraw_seg_bar()
        redraw_segment_panel()

    history(right_col, get_segments, put_segments, key=lambda: state["path"],
            after=seg_controls_row, anchor="w", padx=8)

    container.receive_paths = add_videos
    state["tick"] = root.after(15, ui_tick)
    root.after(250, restore_draft)
    return container, cleanup


def receive(page, paths):
    """Files sent from another app go through the same checks as Add Files and drag and drop."""
    page.receive_paths(paths)
