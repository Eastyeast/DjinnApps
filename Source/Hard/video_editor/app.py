"""
Video Editor – multi-track timeline editor for the All-In-One Hub.

Features
--------
• Project settings dialog (resolution, FPS, audio rate/channels, background)
• Drag-and-drop video + audio files
• First video auto-sets project resolution & FPS; later clips keep current settings
• Video tracks + audio tracks on a shared timeline
• Tools (all driven by sliders, not typed numbers):
    Mute · Reverse · Rotate · Flip (H/V) · Speed · Crop
• Preview pane with playhead scrubbing
• Export dialog similar to Video Trimmer (codec / quality / container)
"""

from __future__ import annotations

import importlib, sys, types


def _ffmpeg_fallback():
    import shutil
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
    """A helper carried inside this app, so it needs nothing else from the Hub."""
    module = types.ModuleType(__name__ + "_" + name)
    sys.modules[module.__name__] = module
    module.ffmpeg_locate = ffmpeg_locate
    exec(compile(source, name, "exec"), module.__dict__)
    return module

_aio_pick = _bundled('aio_pick', '"""Shared "pick a folder" helper for tools that take input files.\n\nEvery tool that already had an "Add Files…" button (one or many files) now also\ngets an "Add Folder…" button built on this module, so the user can give a tool\none file, several files, or a whole folder.\n\n    paths = aio_pick.pick_folder(root, exts=IMAGE_EXTS, what="images")\n    aio_pick.folder_button(parent, root, exts, on_paths, what="images")\n\nFolder rules:\n  * the files directly inside the folder are always taken;\n  * if the folder also has sub-folders holding matching files, the user is asked\n    once whether to include those too (no question when it makes no difference).\n"""\n\nimport os\nimport re\nimport tkinter as tk\nfrom tkinter import filedialog, messagebox\n\nimport theme\n\n\ndef _natural(name):\n    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\\d+)", name)]\n\n\ndef _count(folder, exts, skip_dirs):\n    top, deep = [], []\n    skip = {s.lower() for s in skip_dirs}\n    for r, dirs, names in os.walk(folder):\n        dirs[:] = sorted(d for d in dirs if d.lower() not in skip)\n        for n in sorted(names, key=_natural):\n            if n.lower().endswith(exts):\n                (top if r == folder else deep).append(os.path.join(r, n))\n    return top, deep\n\n\ndef pick_folder(root, exts, what="files", title=None, skip_dirs=(), initialdir=None):\n    """Ask for a folder and return the matching files in it ([] when cancelled/none)."""\n    exts = tuple(e.lower() for e in exts)\n    folder = filedialog.askdirectory(\n        parent=root, title=title or f"Choose a folder of {what}", initialdir=initialdir)\n    if not folder:\n        return []\n    folder = os.path.normpath(folder)\n    top, deep = _count(folder, exts, skip_dirs)\n    if not top and not deep:\n        messagebox.showinfo("Nothing to add", f"No {what} found in that folder.", parent=root)\n        return []\n    if top and deep:\n        n = len(deep)\n        if messagebox.askyesno(\n                "Include sub-folders?",\n                f"Found {len(top)} {what} in this folder and {n} more in its sub-folders.\\n\\n"\n                "Include the ones in the sub-folders too?", parent=root):\n            return top + deep\n        return top\n    return top or deep\n\n\ndef folder_button(parent, root, exts, on_paths, what="files", text="Add Folder…",\n                  skip_dirs=(), **pack):\n    """A button that picks a folder and hands the files in it to on_paths(list)."""\n\n    def go():\n        paths = pick_folder(root, exts, what=what, skip_dirs=skip_dirs)\n        if paths:\n            on_paths(paths)\n\n    btn = theme.Button(parent, text, command=go)\n    btn.pack(**(pack or {"side": "left", "padx": 3}))\n    return btn\n\n\ndef popup(root, entries):\n    """Pop a small menu at the mouse pointer. entries = [(label, command), ...]"""\n    menu = tk.Menu(root, tearoff=0, bg=theme.BG_RAISED, fg=theme.FG,\n                   activebackground=theme.SELECT_BG, activeforeground=theme.SELECT_FG,\n                   bd=0, relief="flat")\n    for label, command in entries:\n        menu.add_command(label=label, command=command)\n    x, y = root.winfo_pointerxy()\n    try:\n        menu.tk_popup(x, y)\n    finally:\n        menu.grab_release()\n\n\ndef confirm_many(root, n, what="files"):\n    """Ask before importing a very large number of files at once."""\n    if n <= 20:\n        return True\n    return messagebox.askyesno("Add many files?", f"This will add {n} {what}. Continue?", parent=root)\n')
_aio_bgremove = _bundled('aio_bgremove', '"""Shared background removal for the Background Remover, GIF Maker, Video Trimmer and Video Editor.\n\nOne place that knows how to load the AI model once, cut the background out of a\nsingle frame, and turn a whole video or GIF into a result with no background.\n\nBackgrounds: "Transparent" keeps see-through pixels (GIF for GIFs, WebM for\nvideos, since MP4 can\'t be see-through); the colours fill the gap instead.\n"""\nimport os\nimport subprocess\nimport tempfile\nimport threading\n\nfrom aio_paths import FILES_ROOT\n\nBG_REMOVER_ROOT = os.path.join(str(FILES_ROOT), "Video Editor")\nMODEL_CACHE_DIR = os.path.join(BG_REMOVER_ROOT, "rembg")\n\nMODEL_LABELS = ["General (u2net)", "General - Fast (u2netp)", "People (u2net_human_seg)"]\nMODEL_KEYS = {\n    "General (u2net)": "u2net",\n    "General - Fast (u2netp)": "u2netp",\n    "People (u2net_human_seg)": "u2net_human_seg",\n}\n# Colours are RGB. None means see-through.\nBACKGROUNDS = {\n    "Transparent": None,\n    "Black": (0, 0, 0),\n    "White": (255, 255, 255),\n    "Green screen": (0, 177, 64),\n}\nBACKGROUND_LABELS = list(BACKGROUNDS)\n\n_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)\n\n\ndef available():\n    """True when the rembg package is installed."""\n    import importlib.util\n    return importlib.util.find_spec("rembg") is not None\n\n\nMISSING_MESSAGE = "Background removal needs the rembg package. Install it with: pip install rembg"\n\n\n# ---------------------------------------------------------------------------\n# The AI model: one session per model, kept for the life of the program.\n# ---------------------------------------------------------------------------\nclass _SessionCache:\n    """Creates and caches one rembg session per model, so hundreds of frames don\'t\n    reload the model each time. Prefers a GPU provider when one is installed\n    (DirectML on Windows, ROCm / MIGraphX on Linux) and falls back to the CPU."""\n\n    def __init__(self):\n        self._cache = {}\n        self._lock = threading.Lock()\n\n    @staticmethod\n    def _providers():\n        try:\n            import onnxruntime as ort\n            available_ = ort.get_available_providers()\n        except Exception:\n            return None\n        for name in ("DmlExecutionProvider", "MIGraphXExecutionProvider", "ROCMExecutionProvider"):\n            if name in available_:\n                return [name, "CPUExecutionProvider"]\n        return None\n\n    def ready(self, model_key):\n        return model_key in self._cache\n\n    def get(self, model_key):\n        with self._lock:\n            if model_key in self._cache:\n                return self._cache[model_key]\n            os.makedirs(MODEL_CACHE_DIR, exist_ok=True)\n            os.environ["U2NET_HOME"] = MODEL_CACHE_DIR\n            try:\n                from rembg import new_session\n            except SystemExit:  # rembg quits, instead of raising, when onnxruntime is missing\n                raise RuntimeError("Background removal needs onnxruntime. "\n                                   "Install it with: pip install onnxruntime") from None\n            providers = self._providers()\n            try:\n                session = new_session(model_key, providers=providers) if providers else new_session(model_key)\n            except Exception:\n                session = new_session(model_key, providers=["CPUExecutionProvider"])\n            self._cache[model_key] = session\n            return session\n\n\nsessions = _SessionCache()\n\n\ndef is_loaded(model_key):\n    return sessions.ready(model_key)\n\n\ndef warm_up(model_key, done=None):\n    """Load (and, the first time, download) the model on a background thread, so a\n    window doesn\'t freeze while that happens. done(error_or_None) runs on that thread."""\n    def work():\n        error = None\n        try:\n            sessions.get(model_key)\n        except Exception as exc:  # noqa: BLE001\n            error = exc\n        if done:\n            done(error)\n    threading.Thread(target=work, daemon=True).start()\n\n\n# ---------------------------------------------------------------------------\n# One frame\n# ---------------------------------------------------------------------------\ndef alpha_of(rgb_image, model_key):\n    """The cut-out mask of a PIL image: an \'L\' image, 255 = keep, 0 = background."""\n    from rembg import remove\n    return remove(rgb_image.convert("RGB"), session=sessions.get(model_key), only_mask=True)\n\n\ndef remove_pil(image, model_key, background=None):\n    """A PIL image with the background gone: RGBA when background is None, else RGB\n    filled with that colour."""\n    from PIL import Image\n    rgb = image.convert("RGB")\n    mask = alpha_of(rgb, model_key)\n    if background is None:\n        out = rgb.convert("RGBA")\n        out.putalpha(mask)\n        return out\n    fill = Image.new("RGB", rgb.size, tuple(background))\n    return Image.composite(rgb, fill, mask)\n\n\ndef alpha_of_bgr(frame_bgr, model_key):\n    """The mask of an OpenCV (BGR) frame as a uint8 array (H x W), 255 = keep."""\n    import cv2\n    import numpy as np\n    from PIL import Image\n    mask = alpha_of(Image.fromarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)), model_key)\n    return np.asarray(mask, dtype=np.uint8)\n\n\ndef paste_with_alpha(canvas_bgr, frame_bgr, alpha, x0, y0):\n    """Blend frame_bgr onto canvas_bgr at (x0, y0), more of the frame where alpha is high."""\n    import numpy as np\n    h, w = frame_bgr.shape[:2]\n    region = canvas_bgr[y0:y0 + h, x0:x0 + w]\n    a = (alpha.astype(np.float32) / 255.0)[:, :, None]\n    region[:] = (frame_bgr * a + region * (1.0 - a)).astype(np.uint8)\n\n\n# ---------------------------------------------------------------------------\n# A whole video\n# ---------------------------------------------------------------------------\ndef video_extension(background):\n    return ".webm" if background is None else ".mp4"\n\n\ndef _ffmpeg():\n    return ffmpeg_locate.get_ffmpeg()\n\n\ndef remove_video(src, out, model_key, background, progress=None, cancel=None,\n                 start=0.0, end=None, keep_audio=True):\n    """Remove the background from src (from `start` to `end` seconds) and save it to out.\n\n    The extension of `out` should come from video_extension(background): MP4 with the\n    colour filled in, or a WebM with see-through pixels. Frames are cut out one at a\n    time and streamed to FFmpeg, and the original audio is attached. Returns out, or\n    None if cancel() said to stop (the half-made file is deleted)."""\n    import cv2\n    import numpy as np\n\n    cap = cv2.VideoCapture(src)\n    if not cap.isOpened():\n        raise RuntimeError("Could not open the video.")\n    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0\n    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))\n    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))\n    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))\n    first = max(0, int(round(start * fps)))\n    last = total if end is None else min(total, int(round(end * fps)))\n    count = max(1, last - first)\n    if first:\n        cap.set(cv2.CAP_PROP_POS_FRAMES, first)\n    even_w, even_h = width // 2 * 2, height // 2 * 2  # the encoders want even sizes\n\n    ffmpeg = _ffmpeg()\n    cmd = [ffmpeg, "-y", "-f", "rawvideo", "-pix_fmt", "rgba" if background is None else "bgr24",\n           "-s", f"{even_w}x{even_h}", "-r", f"{fps:.6f}", "-i", "-"]\n    with_audio = keep_audio\n    if with_audio:\n        cmd += ["-ss", f"{start:.3f}"]\n        if end is not None:\n            cmd += ["-t", f"{max(0.0, end - start):.3f}"]\n        cmd += ["-i", src]\n    cmd += ["-map", "0:v:0"] + (["-map", "1:a:0?"] if with_audio else [])\n    if background is None:\n        cmd += ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "30",\n                "-auto-alt-ref", "0"]\n        audio_codec = "libopus"\n    else:\n        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]\n        audio_codec = "aac"\n    if with_audio:\n        cmd += ["-c:a", audio_codec, "-b:a", "192k", "-shortest"]\n    cmd.append(out)\n\n    log = tempfile.TemporaryFile()\n    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,\n                            creationflags=_NO_WINDOW)\n    stopped = False\n    failed = None\n    done = 0\n    try:\n        for _ in range(count):\n            if cancel and cancel():\n                stopped = True\n                break\n            ok, frame = cap.read()\n            if not ok:\n                break\n            frame = frame[:even_h, :even_w]\n            alpha = alpha_of_bgr(frame, model_key)\n            if background is None:\n                rgba = cv2.cvtColor(frame, cv2.COLOR_BGR2RGBA)\n                rgba[:, :, 3] = alpha\n                data = rgba\n            else:\n                bgr_fill = np.array(background[::-1], dtype=np.float32)\n                a = (alpha.astype(np.float32) / 255.0)[:, :, None]\n                data = (frame * a + bgr_fill * (1.0 - a)).astype(np.uint8)\n            try:\n                proc.stdin.write(np.ascontiguousarray(data).tobytes())\n            except (BrokenPipeError, OSError):\n                failed = True  # FFmpeg quit early; its log says why\n                break\n            done += 1\n            if progress:\n                progress(done, count)\n    finally:\n        cap.release()\n        try:\n            proc.stdin.close()\n        except OSError:\n            pass\n        if stopped:\n            proc.kill()\n        proc.wait()\n    if stopped:\n        log.close()\n        if os.path.exists(out):\n            os.remove(out)\n        return None\n    if proc.returncode or failed:\n        log.seek(0)\n        tail = log.read().decode("utf-8", "ignore").strip().splitlines()[-3:]\n        log.close()\n        raise RuntimeError(" ".join(tail) or "FFmpeg could not save the video.")\n    log.close()\n    return out\n\n\n# ---------------------------------------------------------------------------\n# A GIF\n# ---------------------------------------------------------------------------\ndef rgba_to_gif_frame(rgba, colors=255):\n    """An RGBA frame as a palette image whose see-through pixels use palette slot 255."""\n    from PIL import Image\n    alpha = rgba.getchannel("A")\n    frame = rgba.convert("RGB").quantize(colors=max(2, min(255, colors)), method=Image.Quantize.FASTOCTREE)\n    frame.paste(255, alpha.point(lambda a: 255 if a < 128 else 0))\n    frame.info["transparency"] = 255\n    return frame\n\n\ndef save_gif(frames, out, durations, loop=0, colors=256):\n    """Save PIL frames as a GIF. Frames may be RGBA (see-through) or RGB. `colors` caps the\n    palette (fewer colours: a smaller, rougher GIF)."""\n    if frames[0].mode == "RGBA":\n        frames = [rgba_to_gif_frame(f, min(colors, 255)) for f in frames]\n        frames[0].save(out, save_all=True, append_images=frames[1:], duration=durations,\n                       loop=loop, transparency=255, disposal=2)\n        return\n    if colors < 256:\n        frames = [f.quantize(colors=colors) for f in frames]\n    frames[0].save(out, save_all=True, append_images=frames[1:], duration=durations,\n                   loop=loop, disposal=2)\n\n\ndef remove_gif(src, out, model_key, background, progress=None, cancel=None):\n    """Remove the background from every frame of a GIF and save the result to out (a .gif).\n    Returns out, or None if cancel() said to stop."""\n    from PIL import Image, ImageSequence\n    gif = Image.open(src)\n    n = getattr(gif, "n_frames", 1)\n    frames, durations = [], []\n    for i, frame in enumerate(ImageSequence.Iterator(gif), 1):\n        if cancel and cancel():\n            return None\n        durations.append(frame.info.get("duration", gif.info.get("duration", 100)) or 100)\n        frames.append(remove_pil(_flatten(frame), model_key, background))\n        if progress:\n            progress(i, n)\n    save_gif(frames, out, durations, loop=gif.info.get("loop", 0))\n    return out\n\n\ndef _flatten(frame):\n    """A GIF frame with its own see-through bits put on white, since the AI model reads RGB."""\n    from PIL import Image\n    rgba = frame.convert("RGBA")\n    base = Image.new("RGBA", rgba.size, (255, 255, 255, 255))\n    return Image.alpha_composite(base, rgba).convert("RGB")\n')

import os
import tempfile
import shutil
import subprocess
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, ttk
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image, ImageTk, ImageOps

import theme
from aio_filedialog import Sheet, remember, remembered
import aio_djinn
aio_pick = _aio_pick
bgr = _aio_bgremove
from aio_paths import FILES_ROOT

VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv", ".wmv", ".m4v", ".ts", ".mts", ".mpg", ".mpeg"}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".wma"}
EXPORT_DIR = str(FILES_ROOT / "Video Editor" / "Exports")

# Common resolution presets (name → (w, h))
RES_PRESETS = {
    "Free configuration": (0, 0),
    "Full HD 1920x1080 pixels (16:9)": (1920, 1080),
    "HD 1280x720 pixels (16:9)": (1280, 720),
    "4K UHD 3840x2160 pixels (16:9)": (3840, 2160),
    "SD 720x480 pixels (4:3)": (720, 480),
    "Square 1080x1080": (1080, 1080),
    "Vertical 1080x1920 (9:16)": (1080, 1920),
}

FPS_PRESETS = [23.976, 24.0, 25.0, 29.97, 30.0, 50.0, 59.94, 60.0]
AUDIO_RATES = [22050, 44100, 48000]
AUDIO_CHANNELS = ["Mono", "Stereo"]

HEADER_W = 280
TRACK_H = 32          # visual thickness of the clip bar itself
ROW_MIN_H = 58         # min row height so the header (title+mute+dB) never clips
TIMELINE_H = 34
FX_W = 340            # width of the docked effects panel
PREVIEW_MAX_W = 640   # the preview is composed at most this wide (export always uses the full project size)

# Video effects: key -> (name, slider label, min, max, default, step). A slider label of None
# means the effect has no strength setting. Listed in the same order as the menus show them.
FX = {
    # Color & light
    "brightness": ("Brightness", "Amount", -100, 100, 30, 1),
    "contrast": ("Contrast", "Amount", -100, 100, 30, 1),
    "saturation": ("Saturation", "Amount", -100, 100, 50, 1),
    "gamma": ("Exposure (midtones)", "Amount", -100, 100, 30, 1),
    "temperature": ("Warm / cool", "Amount", -100, 100, 40, 1),
    "hue": ("Hue shift", "Degrees", -180, 180, 60, 1),
    "grayscale": ("Black & white", None, 0, 0, 0, 1),
    "sepia": ("Sepia", "Strength", 0, 100, 100, 1),
    "invert": ("Invert colors", None, 0, 0, 0, 1),
    "posterize": ("Posterize", "Levels", 2, 16, 5, 1),
    "threshold": ("Threshold (pure black/white)", "Level", 1, 254, 128, 1),
    "solarize": ("Solarize", "Level", 0, 255, 128, 1),
    "cinematic": ("Cinematic teal & orange", "Strength", 1, 100, 60, 1),
    # Blur & detail
    "blur": ("Blur", "Strength", 1, 60, 10, 1),
    "sharpen": ("Sharpen", "Strength", 1, 100, 50, 1),
    "pixelate": ("Pixelate", "Block size", 2, 80, 14, 1),
    "glow": ("Glow", "Strength", 1, 100, 50, 1),
    # Stylize
    "vignette": ("Vignette", "Strength", 1, 100, 60, 1),
    "vintage": ("Vintage film", "Strength", 1, 100, 70, 1),
    "grain": ("Film grain", "Strength", 1, 100, 30, 1),
    "scanlines": ("Scanlines (retro TV)", "Strength", 1, 100, 50, 1),
    "glitch": ("RGB split (glitch)", "Offset", 1, 60, 12, 1),
    "emboss": ("Emboss", "Strength", 1, 100, 50, 1),
    "edges": ("Edge outline", "Strength", 1, 100, 60, 1),
    "sketch": ("Pencil sketch", "Detail", 1, 100, 50, 1),
    "cartoon": ("Cartoon", "Strength", 1, 100, 50, 1),
    # Shape & motion
    "zoom_in": ("Slow zoom in", "Final zoom %", 101, 400, 150, 1),
    "zoom_out": ("Slow zoom out", "Starting zoom %", 101, 400, 150, 1),
    "shake": ("Camera shake", "Strength", 1, 100, 30, 1),
    "bulge": ("Bulge / pinch", "Strength", -100, 100, 50, 1),
    "mirror_h": ("Mirror (left to right)", None, 0, 0, 0, 1),
    "mirror_v": ("Mirror (top to bottom)", None, 0, 0, 0, 1),
    "bars": ("Cinematic black bars", "Bar size %", 1, 40, 12, 1),
    # Fades
    "fade_in": ("Fade in from black", None, 0, 0, 0, 1),
    "fade_out": ("Fade out to black", None, 0, 0, 0, 1),
    "fade_in_white": ("Fade in from white", None, 0, 0, 0, 1),
    "fade_out_white": ("Fade out to white", None, 0, 0, 0, 1),
}

# How the right-click "Add effect" menu groups them.
FX_GROUPS = [
    ("Color & light", ["brightness", "contrast", "saturation", "gamma", "temperature", "hue", "grayscale",
                       "sepia", "invert", "posterize", "threshold", "solarize", "cinematic"]),
    ("Blur & detail", ["blur", "sharpen", "pixelate", "glow"]),
    ("Stylize", ["vignette", "vintage", "grain", "scanlines", "glitch", "emboss", "edges", "sketch", "cartoon"]),
    ("Shape & motion", ["zoom_in", "zoom_out", "shake", "bulge", "mirror_h", "mirror_v", "bars"]),
    ("Fades", ["fade_in", "fade_out", "fade_in_white", "fade_out_white"]),
]
FADES = ("fade_in", "fade_out", "fade_in_white", "fade_out_white")

_vignette_masks: Dict[Any, np.ndarray] = {}


_bulge_maps: Dict[Any, Any] = {}


def _lut(table: np.ndarray, frame: np.ndarray) -> np.ndarray:
    return cv2.LUT(frame, table.astype(np.uint8))


def _small(frame: np.ndarray, limit: float = 640.0):
    """Shrink big frames for the slow filters. Returns (small frame, scale)."""
    h, w = frame.shape[:2]
    scale = min(1.0, limit / max(w, h))
    if scale < 1:
        return cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), scale
    return frame, 1.0


def _zoom(frame: np.ndarray, factor: float) -> np.ndarray:
    """Zoom into the centre of the frame by factor (>= 1), keeping the frame size."""
    h, w = frame.shape[:2]
    factor = max(1.0, factor)
    cw, ch = max(2, int(round(w / factor))), max(2, int(round(h / factor)))
    x0, y0 = (w - cw) // 2, (h - ch) // 2
    return cv2.resize(frame[y0:y0 + ch, x0:x0 + cw], (w, h), interpolation=cv2.INTER_LINEAR)


def _fx_apply(frame: np.ndarray, effect: Dict[str, Any], p: float, t: float = 0.0, px: float = 1.0) -> np.ndarray:
    """Apply one effect to a BGR frame. p is how far through the effect's range the frame is (0-1);
    t is the frame's time in the source video, used by effects that move (shake, grain). px is how much
    smaller than the original this frame is (1 = full size; less in the low-res preview) so settings
    measured in pixels (blur, pixelate, sharpen, sketch) look the same in the preview as in the export."""
    kind = effect.get("type")
    amount = float(effect.get("amount", FX[kind][4] if kind in FX else 0))
    h, w = frame.shape[:2]
    if kind == "brightness":
        return cv2.convertScaleAbs(frame, alpha=1.0, beta=amount * 2.55)
    if kind == "contrast":
        a = max(0.0, 1.0 + amount / 100.0)
        return cv2.convertScaleAbs(frame, alpha=a, beta=128 * (1 - a))
    if kind == "saturation":
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV).astype(np.float32)
        hsv[..., 1] = np.clip(hsv[..., 1] * max(0.0, 1.0 + amount / 100.0), 0, 255)
        return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    if kind == "grayscale":
        return cv2.cvtColor(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    if kind == "sepia":
        m = np.array([[0.131, 0.534, 0.272], [0.168, 0.686, 0.349], [0.189, 0.769, 0.393]], np.float32)
        toned = cv2.transform(frame, m)
        k = min(1.0, max(0.0, amount / 100.0))
        return cv2.addWeighted(toned, k, frame, 1 - k, 0)
    if kind == "invert":
        return cv2.bitwise_not(frame)
    if kind == "blur":
        scale = min(1.0, 640.0 / max(w, h))
        small = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else frame
        small = cv2.GaussianBlur(small, (0, 0), sigmaX=max(0.5, amount * px * scale))
        return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR) if scale < 1 else small
    if kind == "sharpen":
        soft = cv2.GaussianBlur(frame, (0, 0), max(0.6, 2.0 * px))
        k = amount / 50.0
        return cv2.addWeighted(frame, 1 + k, soft, -k, 0)
    if kind == "vignette":
        key = (w, h, int(amount))
        mask = _vignette_masks.get(key)
        if mask is None:
            if len(_vignette_masks) > 6:
                _vignette_masks.clear()
            fall = cv2.getGaussianKernel(h, h * 0.55) @ cv2.getGaussianKernel(w, w * 0.55).T
            fall = fall / fall.max()
            strength = amount / 100.0
            mask = ((1 - strength) + strength * fall).astype(np.float32)[..., None]
            _vignette_masks[key] = mask
        return np.clip(frame.astype(np.float32) * mask, 0, 255).astype(np.uint8)
    if kind == "pixelate":
        b = max(2, int(round(amount * px)))
        small = cv2.resize(frame, (max(1, w // b), max(1, h // b)), interpolation=cv2.INTER_LINEAR)
        return cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
    if kind in ("fade_in", "fade_out", "fade_in_white", "fade_out_white"):
        k = max(0.0, min(1.0, p if kind.startswith("fade_in") else 1.0 - p))
        if kind.endswith("white"):
            return cv2.addWeighted(frame, k, np.full_like(frame, 255), 1.0 - k, 0)
        return cv2.convertScaleAbs(frame, alpha=k, beta=0)
    if kind == "gamma":
        g = 2.0 ** (amount / 50.0)
        return _lut(255.0 * (np.arange(256) / 255.0) ** (1.0 / g), frame)
    if kind == "temperature":
        k = amount * 0.6
        out = frame.astype(np.int16)
        out[..., 2] += int(k)
        out[..., 0] -= int(k)
        return np.clip(out, 0, 255).astype(np.uint8)
    if kind == "hue":
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        hsv[..., 0] = ((hsv[..., 0].astype(np.int16) + int(amount / 2)) % 180).astype(np.uint8)
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    if kind == "posterize":
        n = max(2, int(amount))
        return _lut(np.round(np.arange(256) / 255.0 * (n - 1)) * (255.0 / (n - 1)), frame)
    if kind == "threshold":
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        _, bw = cv2.threshold(gray, int(amount), 255, cv2.THRESH_BINARY)
        return cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)
    if kind == "solarize":
        x = np.arange(256)
        return _lut(np.where(x >= int(amount), 255 - x, x), frame)
    if kind == "cinematic":
        k = amount / 100.0
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        lum = np.arange(256) / 255.0
        teal, orange = (0.55, 0.50, 0.15), (0.10, 0.45, 0.60)  # BGR: shadows lean teal, highlights orange
        tone = cv2.merge([cv2.LUT(gray, (255.0 * (teal[c] * (1 - lum) + orange[c] * lum)).astype(np.uint8))
                          for c in range(3)])
        return cv2.addWeighted(frame, 1.0 - 0.055 * k, tone, 0.175 * k, -15.0 * k)
    if kind == "glow":
        small, _s = _small(frame, 480.0)
        bright = cv2.subtract(small, np.full_like(small, 150))
        bloom = cv2.GaussianBlur(bright, (0, 0), sigmaX=10)
        bloom = cv2.resize(bloom, (w, h), interpolation=cv2.INTER_LINEAR) if _s < 1 else bloom
        return cv2.addWeighted(frame, 1.0, bloom, 0.8 + amount / 50.0, 0)
    if kind == "grain":
        rng = np.random.default_rng(int(t * 30) + 1)
        noise = rng.normal(0, amount * 0.9, (max(1, h // 2), max(1, w // 2))).astype(np.float32)
        noise = cv2.resize(noise, (w, h), interpolation=cv2.INTER_LINEAR)[..., None]
        return np.clip(frame.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    if kind == "scanlines":
        step = max(1, h // 240)
        dark = (np.arange(h) // step) % 2 == 1
        mask = np.where(dark, 1.0 - 0.7 * amount / 100.0, 1.0).astype(np.float32)[:, None, None]
        return np.clip(frame.astype(np.float32) * mask, 0, 255).astype(np.uint8)
    if kind == "glitch":
        d = max(1, int(round(amount * w / 1280.0)))
        out = frame.copy()
        out[..., 2] = np.roll(frame[..., 2], d, axis=1)
        out[..., 0] = np.roll(frame[..., 0], -d, axis=1)
        return out
    if kind == "vintage":
        k = amount / 100.0
        m = np.array([[0.131, 0.534, 0.272], [0.168, 0.686, 0.349], [0.189, 0.769, 0.393]], np.float32)
        toned = cv2.addWeighted(cv2.transform(frame, m), 0.75, frame, 0.25, 0)
        toned = cv2.convertScaleAbs(toned, alpha=0.9, beta=12)
        toned = _fx_apply(toned, {"type": "vignette", "amount": 55 * k + 10}, p, t, px)
        toned = _fx_apply(toned, {"type": "grain", "amount": 22 * k + 4}, p, t, px)
        return cv2.addWeighted(toned, k, frame, 1 - k, 0)
    if kind == "emboss":
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
        kern = np.array([[-2, -1, 0], [-1, 1, 1], [0, 1, 2]], np.float32) * (amount / 50.0)
        emb = np.clip(cv2.filter2D(gray, -1, kern) + 128, 0, 255).astype(np.uint8)
        return cv2.cvtColor(emb, cv2.COLOR_GRAY2BGR)
    if kind == "edges":
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (3, 3), 0)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        mag = np.clip(cv2.magnitude(gx, gy) * (amount / 25.0), 0, 255).astype(np.uint8)
        return cv2.cvtColor(mag, cv2.COLOR_GRAY2BGR)
    if kind == "sketch":
        small, sc = _small(frame, 960.0)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(255 - gray, (0, 0), sigmaX=max(1.0, (4 + amount * 0.25) * px))
        sk = cv2.divide(gray, 255 - blur, scale=256)
        if sc < 1:
            sk = cv2.resize(sk, (w, h), interpolation=cv2.INTER_LINEAR)
        return cv2.cvtColor(sk, cv2.COLOR_GRAY2BGR)
    if kind == "cartoon":
        small, s = _small(frame, 640.0)
        color = cv2.bilateralFilter(small, 7, 40, 7)
        levels = max(4, int(14 - amount / 10))
        color = (color // (256 // levels)) * (256 // levels) + (128 // levels)
        gray = cv2.medianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 5)
        edge = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 9, 7)
        out = cv2.bitwise_and(color, cv2.cvtColor(edge, cv2.COLOR_GRAY2BGR))
        return cv2.resize(out, (w, h), interpolation=cv2.INTER_LINEAR) if s < 1 else out
    if kind in ("zoom_in", "zoom_out"):
        end = max(1.0, amount / 100.0)
        factor = 1.0 + (end - 1.0) * (p if kind == "zoom_in" else 1.0 - p)
        return _zoom(frame, factor)
    if kind == "shake":
        mag = amount / 100.0 * 0.04 * max(w, h)
        dx = mag * (np.sin(t * 37.0) + 0.5 * np.sin(t * 91.0 + 1.3))
        dy = mag * (np.sin(t * 43.0 + 0.7) + 0.5 * np.sin(t * 77.0 + 2.1))
        zoomed = _zoom(frame, 1.04 + 0.08 * amount / 100.0)  # crop in a little so edges never show
        M = np.float32([[1, 0, dx], [0, 1, dy]])
        return cv2.warpAffine(zoomed, M, (w, h), borderMode=cv2.BORDER_REFLECT)
    if kind == "bulge":
        key = (w, h, int(amount))
        maps = _bulge_maps.get(key)
        if maps is None:
            if len(_bulge_maps) > 4:
                _bulge_maps.clear()
            ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
            nx, ny = (xs - w / 2) / (w / 2), (ys - h / 2) / (h / 2)
            r = np.sqrt(nx * nx + ny * ny)
            k = amount / 100.0 * 0.6
            scale = 1.0 - k * (1.0 - r * r) * (r < 1.0)
            maps = ((nx * scale * (w / 2) + w / 2).astype(np.float32),
                    (ny * scale * (h / 2) + h / 2).astype(np.float32))
            _bulge_maps[key] = maps
        return cv2.remap(frame, maps[0], maps[1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    if kind == "mirror_h":
        out = frame.copy()
        out[:, w - w // 2:] = frame[:, :w // 2][:, ::-1]
        return out
    if kind == "mirror_v":
        out = frame.copy()
        out[h - h // 2:] = frame[:h // 2][::-1]
        return out
    if kind == "bars":
        out = frame.copy()
        b = int(h * amount / 100.0)
        if b > 0:
            out[:b] = 0
            out[h - b:] = 0
        return out
    return frame


def _ffmpeg():
    return ffmpeg_locate.get_ffmpeg()


def _no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _fmt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    m = int(seconds // 60)
    s = seconds - m * 60
    return f"{m:02d}:{s:06.3f}"


def _unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def _probe_video(path: str) -> Dict[str, Any]:
    """Return width, height, fps, duration, has_audio for a media file."""
    info = {"width": 1280, "height": 720, "fps": 30.0, "duration": 0.0, "has_audio": False}
    try:
        cap = cv2.VideoCapture(path)
        if cap.isOpened():
            info["width"] = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1280)
            info["height"] = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 720)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps < 1 or fps > 240:
                fps = 30.0
            info["fps"] = fps
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            info["duration"] = total / max(fps, 1e-6)
            cap.release()
    except Exception:
        pass
    # Cheap audio presence check via ffprobe if available
    try:
        ffprobe = ffmpeg_locate.get_ffprobe()
        if ffprobe:
            r = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "a",
                 "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=_no_window(), timeout=8,
            )
            info["has_audio"] = bool(r.stdout.strip())
    except Exception:
        pass
    return info


# ---------------------------------------------------------------------------
# Video Editor
# ---------------------------------------------------------------------------
class VideoEditor:
    def __init__(self, parent, root):
        self.root = root
        self._own_binds = []
        self.frame = theme.Frame(parent)
        self.frame.pack(fill="both", expand=True)

        # Project settings
        self.project_title = "Project 1"
        self.width = 1920
        self.height = 1080
        self.fps = 29.97
        self.audio_rate = 44100
        self.audio_channels = 2
        self.bg_color = (0, 0, 0)
        self._cut_cache: Dict[Any, np.ndarray] = {}   # recent cut-out masks, so the preview redraws fast
        self._cut_busy = False
        self.settings_locked = False          # True after first video imported

        # Timeline state
        self.tracks: List[Dict[str, Any]] = []   # each: kind, name, clips[], muted, ...
        self._cap_cache: Dict[str, Any] = {}     # path -> open cv2.VideoCapture, reused across frames
        self._frame_cache: Dict[str, Any] = {}   # path -> (frame number, frame) so a repeated frame isn't decoded twice
        self._tick_pending = False               # a playback redraw is queued; don't queue another until it ran
        self.active_track = 0
        self.cursor_time = 0.0                   # seconds
        self.is_playing = False
        self.play_stop = threading.Event()
        self.play_thread = None
        self._seek_to = None                 # set while playing to jump playhead
        self._scrubbing = False
        self.sel_a = None                    # selection start (seconds) or None
        self.sel_b = None                    # selection end (seconds) or None
        self._selecting = False              # dragging a selection on a track
        self.clipboard = None                # cut/copy payload
        self.clip_dragging = False
        self.clip_drag_track = None
        self.clip_drag_clip = None
        self.clip_drag_start_x = 0
        self.clip_drag_orig_start = 0.0
        self.clip_drag_target_track = None
        # Tool modes: "pointer" (move), "ibeam" (select), "razor" (split)
        self.tool_mode = "pointer"
        self.clip_snap_threshold_px = 14
        self.clip_snap_time = None
        self._tool_btns = {}
        self.view_start = 0.0
        self.view_duration = 30.0
        self.row_canvases: List[tk.Canvas] = []
        self.row_frames: List[tk.Frame] = []
        self.sel_clip = None                 # the highlighted clip
        self.fx_clip = None                  # clip shown in the effects panel
        self.fx_panel = None
        self._fx_job = None

        # Preview
        self.preview_photo = None
        self._preview_job = None
        self._settings_overlay = None

        self._build_ui()
        self._history, self._last, self._future = [], [], []
        self.root.after(200, self._load_draft)
        self.frame.bind("<Destroy>", self._unbind_own, add="+")
        # Root-scoped mouse handlers keep clip drags moving across track rows.
        self._bind_own("<B1-Motion>", self._global_mouse_drag)
        self._bind_own("<ButtonRelease-1>", self._global_mouse_up)
        for keys, action in (
                (("<space>",), self._toggle_play),
                (("<s>", "<S>"), self._split_at_playhead),
                (("<Left>",), lambda: self._step(-1)),
                (("<Right>",), lambda: self._step(1)),
                (("<Delete>", "<BackSpace>"), self._delete_key),
                (("<Control-z>", "<Control-Z>"), self._undo),
                (("<Control-y>", "<Control-Y>"), self._redo),
                (("<Control-x>", "<Control-X>"), lambda: self._edit_cut(self._key_target())),
                (("<Control-c>", "<Control-C>"), lambda: self._edit_copy(self._key_target())),
                (("<Control-v>", "<Control-V>"), self._edit_paste)):
            for key in keys:
                self._bind_own(key, lambda e, a=action: self._shortcut(e, a))

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        # Single toolbar — equal-width buttons spanning the full window
        bar = theme.Panel(self.frame)
        bar.pack(fill="x", padx=6, pady=(6, 2))

        self._tool_btns = {}
        def add(text, cmd, side="left", gap=0, **kw):
            btn = theme.Button(bar, text, cmd, size=10, padx=12, pady=5, **kw)
            btn.pack(side=side, padx=(2 + gap, 2), pady=3)
            return btn

        add("+ Add media", self._open_menu, kind="primary")
        for i, (text, tag, tip) in enumerate((
                ("Move", "pointer", "Drag clips around"),
                ("Select", "ibeam", "Drag to select a time range"))):
            btn = add(text, lambda m=tag: self._set_tool(m), gap=14 if i == 0 else 0, tip=tip)
            btn._persistent_active = False
            self._tool_btns[tag] = btn
        add("Split", self._split_at_playhead, gap=14, tip="Cut at the red line (S)")
        add("Undo", self._undo, gap=14, tip="Ctrl+Z")
        add("Redo", self._redo, tip="Ctrl+Y")
        add("Effects ▾", lambda: self._menu([
            ("Video effects…", self._fx_open), ("Mute / unmute clip", self._tool_mute), ("Speed…", self._tool_speed),
            ("Crop…", self._tool_crop), ("Rotate", self._tool_rotate),
            ("Flip horizontal", lambda: self._tool_flip("h")),
            ("Flip vertical", lambda: self._tool_flip("v")),
            ("Reverse", self._tool_reverse)]))
        add("More ▾", lambda: self._menu([
            ("New project", self._new_project),
            ("Project settings…", lambda: self._show_new_project_dialog(edit=True)),
            ("Add empty video track", lambda: self._add_track("video")),
            ("Add empty audio track", lambda: self._add_track("audio"))]))
        add("Export", self._export_dialog, side="right", kind="primary")

        self._update_tool_buttons()

        # Layout with a vertical split: large preview on top, tracks below
        body = self._fx_host = theme.Frame(self.frame)
        body.pack(fill="both", expand=True, padx=6, pady=4)

        self.vpaned = tk.PanedWindow(body, orient=tk.VERTICAL, bg=theme.BG,
                                     sashwidth=6, sashrelief=tk.RAISED,
                                     bd=0, opaqueresize=True)
        self.vpaned.pack(fill="both", expand=True)

        # --- top: preview ---
        top = theme.Frame(self.vpaned)
        prev_wrap = theme.Panel(top)
        prev_wrap.pack(fill="both", expand=True)
        self.preview_host = theme.Frame(prev_wrap, bg=theme.BG_CANVAS, height=380)
        self.preview_host.pack(fill="both", expand=True, padx=4, pady=4)
        self.preview_host.pack_propagate(False)
        self.preview_label = theme.Label(self.preview_host, bg=theme.BG_CANVAS, text="Drop videos or music here, or press + Add media")
        self.preview_label.place(relx=0.5, rely=0.5, anchor="center")
        self.preview_host.bind("<Configure>", lambda e: self._render_preview() if self.tracks else None)
        self.vpaned.add(top, stretch="always", minsize=280)

        # --- bottom: transport + timeline + tracks ---
        bottom = theme.Frame(self.vpaned)

        transport = theme.Frame(bottom)
        transport.pack(fill="x", pady=(4, 2))
        self.play_btn = theme.Button(transport, "▶ Play", self._toggle_play)
        self.play_btn.pack(side="left", padx=2)
        theme.Button(transport, "⏮ Start", self._stop).pack(side="left", padx=2)
        self.time_var = tk.StringVar(value="00:00.000")
        theme.Label(transport, textvariable=self.time_var, size=11, bold=True).pack(side="left", padx=12)
        self.status_line = theme.StatusLine(transport)
        self.status_line.set("Space play/pause  •  S split  •  Delete  •  Ctrl+Z undo")
        self.status_line.pack(side="right", padx=8)

        timeline_wrap = theme.Panel(bottom)
        timeline_wrap.pack(fill="x", pady=(4, 0))
        self.timeline = theme.Canvas(
            timeline_wrap, height=TIMELINE_H, bg=theme.BG,
            highlightthickness=1, highlightbackground=theme.BORDER,
        )
        self.timeline.pack(fill="x", padx=(HEADER_W, 0))
        self._bind_zoom(self.timeline)
        self.timeline.bind("<Button-1>", self._timeline_seek)
        self.timeline.bind("<B1-Motion>", self._timeline_drag)
        self.timeline.bind("<ButtonRelease-1>", self._timeline_release)
        self.timeline.bind("<Configure>", lambda e: self._redraw_all())

        outer = theme.Frame(bottom)
        outer.pack(fill="both", expand=True, pady=(2, 6))
        self.track_scroll = tk.Scrollbar(outer, orient="vertical", command=self._yview)
        self.track_scroll.pack(side="right", fill="y")
        self.timeline.pack_configure(padx=(HEADER_W, self.track_scroll.winfo_reqwidth()))
        self.track_canvas = theme.Canvas(outer, bg=theme.BG, highlightthickness=0)
        self.track_canvas.pack(side="left", fill="both", expand=True)
        self.track_canvas.configure(yscrollcommand=self.track_scroll.set)
        self.tracks_inner = theme.Frame(self.track_canvas)
        self.track_canvas.bind("<Button-3>", self._show_paste_menu)
        self.tracks_inner.bind("<Button-3>", self._show_paste_menu)
        self.tracks_win = self.track_canvas.create_window((0, 0), window=self.tracks_inner, anchor="nw")
        self.tracks_inner.bind("<Configure>", lambda e: self.track_canvas.configure(scrollregion=self.track_canvas.bbox("all")))
        self.track_canvas.bind("<Configure>", lambda e: self.track_canvas.itemconfig(self.tracks_win, width=e.width))

        self.vpaned.add(bottom, stretch="always", minsize=220)

        # Give the preview a healthy default share, but grow the bottom pane
        # to fit however many tracks are currently loaded (up to 3 rows)
        # so 1-2 tracks are visible without needing to scroll.
        def _set_sash():
            self._fit_sash_to_tracks()
        self.root.after(80, _set_sash)
        self.root.after(200, _set_sash)

        # Drag-and-drop files into the editor
        self._setup_dnd()

    def _yview(self, *args):
        self.track_canvas.yview(*args)

    def _fit_sash_to_tracks(self):
        """Grow the bottom (tracks) pane so up to 3 track rows are visible
        without scrolling, instead of a fixed preview/tracks split ratio."""
        try:
            h = self.vpaned.winfo_height()
            if h < 150:
                return
            n = min(max(len(self.tracks), 1), 3)
            chrome = 90  # transport bar + ruler + paddings, approx
            bottom_needed = chrome + n * (ROW_MIN_H + 2)
            bottom_needed = max(220, min(bottom_needed, int(h * 0.55)))
            top_h = max(240, h - bottom_needed)
            self.vpaned.sash_place(0, 0, top_h)
        except Exception:
            pass

    def _setup_dnd(self):
        def _handle(paths):
            class _E:  # reuse the existing handler's path loop
                data = ""
            files, _ = theme.expand_drop(paths, folders="ignore")
            for p in files:
                if os.path.isfile(p):
                    try:
                        self._import_media(p)
                    except Exception as exc:
                        print(f"[video_editor] could not import {p}: {exc}")
        self._rescan_drop = theme.enable_drop(self.root, [self.frame], _handle, highlight=self.frame)
        self._dnd = self._rescan_drop is not None

    def _on_drop(self, event):
        # Tcl list parsing handles spaces and mixed braced/unbraced paths.
        for p in theme.parse_drop(self.root, event.data):
            if os.path.isfile(p):
                self._import_media(p)

    # ------------------------------------------------------- project dialog (in-window)
    def _show_new_project_dialog(self, first=False, edit=False):
        """Show project settings as an in-window overlay panel (not a separate OS window)."""
        # Remove any existing overlay
        if getattr(self, "_settings_overlay", None) is not None:
            try:
                self._settings_overlay.destroy()
            except Exception:
                pass
            self._settings_overlay = None

        # Dimmed overlay covering the whole editor
        overlay = theme.Frame(self.frame, bg="#000000")
        overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._settings_overlay = overlay

        # Centered card — large enough for all fields
        card = theme.Frame(overlay, bg=theme.BG_PANEL, highlightthickness=1,
                        highlightbackground=theme.BORDER)
        card.place(relx=0.5, rely=0.5, anchor="center", width=600,
                   height=376 if not self.settings_locked else 340)

        inner = theme.Frame(card, bg=theme.BG_PANEL)
        inner.pack(fill="both", expand=True, padx=22, pady=18)

        theme.Title(inner, "Project's settings", 14).pack(anchor="w", pady=(0, 4 if not self.settings_locked else 14))
        if not self.settings_locked:
            theme.Label(
                inner,
                text="Set these yourself and press Finish, or just drag a video in and the "
                     "project will use that video's resolution and frame rate.",
                muted=True, wraplength=550, justify="left",
            ).pack(anchor="w", pady=(0, 12))

        # Title
        row = theme.Frame(inner, bg=theme.BG_PANEL)
        row.pack(fill="x", pady=5)
        theme.Label(row, text="Project title", width=14).pack(side="left")
        title_var = tk.StringVar(value=self.project_title)
        theme.Entry(row, textvariable=title_var).pack(side="left", fill="x", expand=True, padx=4)

        # Resolution preset
        row = theme.Frame(inner, bg=theme.BG_PANEL)
        row.pack(fill="x", pady=5)
        theme.Label(row, text="Resolution", width=14).pack(side="left")
        res_var = tk.StringVar(value="Free configuration")
        for name, (w, h) in RES_PRESETS.items():
            if w == self.width and h == self.height and w > 0:
                res_var.set(name)
                break
        res_menu = ttk.Combobox(row, textvariable=res_var, values=list(RES_PRESETS.keys()),
                                state="readonly", width=max(len(k) for k in RES_PRESETS) + 2)
        res_menu.pack(side="left", padx=4)

        # Custom Width / Height (always editable) — clearly labeled
        row = theme.Frame(inner, bg=theme.BG_PANEL)
        row.pack(fill="x", pady=8)
        theme.Label(row, text="Custom size", width=14, bold=True).pack(side="left")
        theme.Label(row, text="Width").pack(side="left", padx=(0, 4))
        w_var = tk.IntVar(value=self.width)
        theme.Spinbox(row, from_=16, to=7680, textvariable=w_var, width=8,
                   bg=theme.BG_HOVER, fg=theme.FG, insertbackground=theme.FG,
                   buttonbackground=theme.BG_RAISED, highlightthickness=0).pack(side="left", padx=2)
        theme.Label(row, text="px").pack(side="left", padx=(2, 12))
        theme.Label(row, text="Height").pack(side="left", padx=(0, 4))
        h_var = tk.IntVar(value=self.height)
        theme.Spinbox(row, from_=16, to=4320, textvariable=h_var, width=8,
                   bg=theme.BG_HOVER, fg=theme.FG, insertbackground=theme.FG,
                   buttonbackground=theme.BG_RAISED, highlightthickness=0).pack(side="left", padx=2)
        theme.Label(row, text="px").pack(side="left", padx=(2, 0))

        # Framerate: preset dropdown + custom entry
        row = theme.Frame(inner, bg=theme.BG_PANEL)
        row.pack(fill="x", pady=8)
        theme.Label(row, text="Framerate", width=14, bold=True).pack(side="left")
        fps_preset_var = tk.StringVar(value=str(self.fps))
        choices = [str(f) for f in FPS_PRESETS]
        if str(self.fps) not in choices:
            choices = [str(self.fps)] + choices
        fps_menu = ttk.Combobox(row, textvariable=fps_preset_var, values=choices,
                                state="readonly", width=10)
        fps_menu.pack(side="left", padx=4)
        theme.Label(row, text="  or type custom:").pack(side="left", padx=(8, 4))
        fps_custom_var = tk.StringVar(value="")
        theme.Entry(row, textvariable=fps_custom_var, width=8).pack(side="left", padx=2)
        theme.Label(row, text="fps", muted=True).pack(side="left")

        def on_res_change(*_):
            name = res_var.get()
            w, h = RES_PRESETS.get(name, (0, 0))
            if w > 0:
                w_var.set(w)
                h_var.set(h)

        res_var.trace_add("write", on_res_change)

        def close_overlay():
            try:
                overlay.destroy()
            except Exception:
                pass
            self._settings_overlay = None

        def apply():
            self.project_title = title_var.get().strip() or "Project 1"
            try:
                self.width = max(16, int(w_var.get()))
            except (ValueError, tk.TclError):
                self.width = 1920
            try:
                self.height = max(16, int(h_var.get()))
            except (ValueError, tk.TclError):
                self.height = 1080
            # FPS: custom entry wins if filled, otherwise preset
            custom = fps_custom_var.get().strip()
            if custom:
                try:
                    self.fps = max(1.0, min(240.0, float(custom)))
                except ValueError:
                    self.fps = 30.0
            else:
                try:
                    self.fps = float(fps_preset_var.get())
                except ValueError:
                    self.fps = 30.0
            close_overlay()
            # You chose the settings, so imported videos won't override them.
            self.settings_locked = True
            self.status_line.set(
                f"Project “{self.project_title}”  •  {self.width}×{self.height} @ {self.fps:g} fps"
            )
            self._redraw_all()
            self._render_preview()

        def cancel():
            close_overlay()
            if first and not self.tracks:
                self.status_line.set("No project – open Project Settings or drop a video.")

        btns = theme.Frame(inner, bg=theme.BG_PANEL)
        btns.pack(fill="x", pady=(24, 0))
        theme.Button(btns, "Cancel", cancel).pack(side="right", padx=3)
        theme.Button(btns, "Finish", apply, kind="primary").pack(side="right", padx=3)

        # The overlay is built after drag & drop was set up, so register it
        # too -- otherwise a video dropped onto this panel is ignored.
        if getattr(self, "_rescan_drop", None):
            try:
                self._rescan_drop()
            except Exception:
                pass

    # ------------------------------------------------------- media import
    def _open_menu(self):
        """Open one file, several files, or every video/audio file in a folder."""
        aio_pick.popup(self.root, [("Files…", self._open_media), ("Folder…", self._open_media_folder)])

    def _open_media_folder(self):
        paths = aio_pick.pick_folder(self.root, tuple(sorted(VIDEO_EXTS | AUDIO_EXTS)),
                                     what="video or audio files")
        if paths and aio_pick.confirm_many(self.root, len(paths), "files"):
            for p in paths:
                self._import_media(p)

    def _open_media(self):
        paths = filedialog.askopenfilenames(
            title="Open video or audio",
            filetypes=[
                ("Media", " ".join(f"*{e}" for e in sorted(VIDEO_EXTS | AUDIO_EXTS))),
                ("Video", " ".join(f"*{e}" for e in sorted(VIDEO_EXTS))),
                ("Audio", " ".join(f"*{e}" for e in sorted(AUDIO_EXTS))),
            ],
        )
        for p in paths:
            self._import_media(p)

    def _track_end_time(self, track) -> float:
        """End time of the last clip on a track (seconds)."""
        end = 0.0
        for c in track.get("clips", []):
            speed = max(0.05, float(c.get("speed", 1.0)))
            end = max(end, float(c.get("start", 0.0)) + (c["out_point"] - c["in_point"]) / speed)
        return end

    def _new_track(self, kind: str) -> int:
        """Always create a fresh track line and return its index."""
        self._add_track(kind, silent=True)
        return len(self.tracks) - 1

    def _import_media(self, path: str):
        path = os.path.abspath(path)
        ext = os.path.splitext(path)[1].lower()
        name = os.path.basename(path)

        if ext not in VIDEO_EXTS | AUDIO_EXTS:
            from tkinter import messagebox
            messagebox.showinfo("Not added", name + " is not a type this app opens.", parent=self.frame)
            return

        if ext in VIDEO_EXTS:
            info = _probe_video(path)
            auto_set = False
            if not self.settings_locked:
                self.width = info["width"]
                self.height = info["height"]
                self.fps = info["fps"]
                self.settings_locked = True
                auto_set = True
                # The video decides the settings, so close the settings panel.
                if self._settings_overlay is not None:
                    try:
                        self._settings_overlay.destroy()
                    except Exception:
                        pass
                    self._settings_overlay = None
            vclip = {
                "path": path,
                "name": name,
                "start": 0.0,
                "duration": info["duration"],
                "in_point": 0.0,
                "out_point": info["duration"],
                "speed": 1.0,
                "rotate": 0,
                "flip_h": False,
                "flip_v": False,
                "muted": False,
                "crop": None,
                "reverse": False,
                "kind": "video",
            }
            # Each imported video gets its own track line (audio stays on the video track)
            v_idx = self._new_track("video")
            self.tracks[v_idx]["clips"].append(vclip)
            self.tracks[v_idx]["has_audio"] = bool(info.get("has_audio"))
            self.active_track = v_idx

            self.view_duration = max(self.view_duration, info["duration"] + 2)
            self._rebuild_tracks()
            self._render_preview()
            if auto_set:
                self.status_line.set(
                    f"Added “{name}”. Project set to match it: "
                    f"{self.width}×{self.height} @ {self.fps:g} fps"
                )
            else:
                self.status_line.set(f"Added “{name}” on a new video track")

        elif ext in AUDIO_EXTS:
            duration = 0.0
            try:
                import soundfile as sf
                duration = float(sf.info(path).duration)
            except Exception:
                try:
                    info = _probe_video(path)
                    duration = info["duration"]
                except Exception:
                    duration = 30.0
            clip = {
                "path": path,
                "name": name,
                "start": 0.0,
                "duration": duration,
                "in_point": 0.0,
                "out_point": duration,
                "speed": 1.0,
                "muted": False,
                "reverse": False,
                "kind": "audio",
                "volume": 0.0,
            }
            # Each imported audio file gets its own track line
            a_idx = self._new_track("audio")
            self.tracks[a_idx]["clips"].append(clip)
            self.active_track = a_idx
            self.view_duration = max(self.view_duration, duration + 2)
            self._rebuild_tracks()
            self.status_line.set(f"Added audio “{name}” on a new audio track")
        else:
            self.status_line.warning(f"Unsupported file type: {ext}")

    def _add_track(self, kind: str = "video", silent: bool = False):
        label = "Video" if kind == "video" else "Audio"
        used = {t["name"] for t in self.tracks}
        n = 1
        while f"{label} {n}" in used:
            n += 1
        self.tracks.append({
            "kind": kind,
            "name": f"{label} {n}",
            "keep": not silent,  # a track added by hand stays even while empty
            "clips": [],
            "muted": False,
            "solo": False,
            "locked": False,
            "volume": 0.0,   # dB, like audio editor
            "has_audio": kind == "audio",
        })
        if not silent:
            self._rebuild_tracks()
            self.status_line.set(f"Added {kind} track")

    # ------------------------------------------------------- track UI
    # ------------------------------------------------------- undo and shortcuts
    # ---- draft: written only after a real edit (Undo, Redo and Clear never write)
    _draft_after = None
    _DRAFT_KEYS = ("width", "height", "fps", "project_title", "settings_locked", "view_duration")

    def _draft_path(self):
        from aio_paths import tool_dir
        return str(tool_dir("Video Editor", "Draft") / "draft.json")

    def _touch(self):
        if self._draft_after:
            self.root.after_cancel(self._draft_after)
        self._draft_after = self.root.after(1500, self._save_draft)

    def _save_draft(self):
        import json
        self._draft_after = None
        tracks = self._snapshot()
        if not any(t["clips"] for t in tracks):
            return  # never replace saved work with an empty project
        try:
            data = {k: getattr(self, k) for k in self._DRAFT_KEYS}
            text = json.dumps(dict(data, tracks=tracks))
            path = self._draft_path()
            with open(path + ".tmp", "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(path + ".tmp", path)
        except Exception as exc:
            self.status_line.set(f"Could not save your draft: {exc}")

    def _load_draft(self):
        import json
        path = self._draft_path()
        if not os.path.exists(path):
            return
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            missing = 0
            for track in data["tracks"]:
                kept = [c for c in track["clips"] if not c.get("path") or os.path.isfile(c["path"])]
                missing += len(track["clips"]) - len(kept)
                track["clips"] = kept
            for key in self._DRAFT_KEYS:
                setattr(self, key, data[key])
            self.tracks[:] = data["tracks"]
            self._last = self._snapshot()  # restoring is not an edit
            self._rebuild_tracks()
            if self._settings_overlay is not None:
                self._settings_overlay.destroy()
                self._settings_overlay = None
            if missing:
                self.status_line.set(f"{missing} clip(s) left out: their files have moved.")
        except Exception as exc:
            os.replace(path, path + ".bad")  # keep it, don't write over it
            self.status_line.set(f"Could not restore your draft: {exc}")

    def _snapshot(self):
        return [{**{k: v for k, v in t.items() if k != "db_var"},
                 "clips": [self._copy_clip(c) for c in t["clips"]]} for t in self.tracks]

    @staticmethod
    def _copy_clip(c):
        copy = dict(c)
        if "effects" in copy:
            copy["effects"] = [dict(e) for e in copy["effects"]]
        return copy

    def _undo(self):
        if not self._history:
            self.status_line.set("Nothing to undo")
            return
        self._pause()
        self._future.append(self._last)
        self._restore(self._history.pop(), "Undone")

    def _redo(self):
        if not self._future:
            self.status_line.set("Nothing to redo")
            return
        self._pause()
        self._history.append(self._last)
        self._restore(self._future.pop(), "Redone")

    def _restore(self, state, message):
        self._last = state
        self.tracks[:] = [{**t, "clips": [self._copy_clip(c) for c in t["clips"]]} for t in self._last]
        self.active_track = min(self.active_track, max(0, len(self.tracks) - 1))
        self.sel_a = self.sel_b = None
        self._rebuild_tracks()
        self._render_preview()
        if not self.tracks:
            self.preview_label.config(image="", text="Drop videos or music here, or press + Add media")
            self.preview_photo = None
        self.status_line.set(message)

    def _menu(self, items):
        menu = tk.Menu(self.root, tearoff=False, bg=theme.BG_PANEL, fg=theme.FG,
                       activebackground=theme.ACCENT, activeforeground=theme.FG_ON_ACCENT)
        for label, cmd in items:
            menu.add_command(label=label, command=cmd)
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _shortcut(self, event, action):
        # Only while the editor is on screen, with no panel open and nobody typing
        try:
            if not self.frame.winfo_viewable() \
                    or event.widget.winfo_toplevel() != self.frame.winfo_toplevel() \
                    or event.widget.winfo_class() in ("Entry", "TEntry", "Text") \
                    or any(w.winfo_manager() == "place" for w in self.frame.winfo_children()):
                return
        except (tk.TclError, AttributeError):
            return
        action()

    def _time_to_x(self, t, canvas):
        return (t - self.view_start) / max(0.001, self.view_duration) * max(1, canvas.winfo_width())

    def _split_at_playhead(self):
        t = self.cursor_time
        inside = [i for i, tr in enumerate(self.tracks)
                  if any(c["start"] + 0.02 < t < c["start"] + self._clip_duration(c) - 0.02
                         for c in tr["clips"])]
        if not inside:
            self.status_line.set("Click the time ruler to put the red line on a clip, then Split")
            return
        self._edit_split(self.active_track if self.active_track in inside else inside[0])

    def _step(self, frames):
        self._pause()
        self.cursor_time = max(0.0, self.cursor_time + frames / max(1.0, self.fps))
        self.time_var.set(_fmt_time(self.cursor_time))
        self._render_preview()
        self._move_playheads()

    def _bind_zoom(self, canvas):
        for button, way in (("4", -1), ("5", 1)):
            canvas.bind(f"<Control-Button-{button}>", lambda e, w=way: self._zoom(e, w))
            canvas.bind(f"<Shift-Button-{button}>", lambda e, w=way: self._pan(w))

    def _zoom(self, event, way):
        width = max(1, event.widget.winfo_width())
        t = self._x_to_time(event.x, width)
        self.view_duration = min(3600.0, max(2.0, self.view_duration * (1.25 if way > 0 else 0.8)))
        self.view_start = max(0.0, t - event.x / width * self.view_duration)
        self._redraw_all()
        return "break"

    def _pan(self, way):
        self.view_start = max(0.0, self.view_start + way * self.view_duration * 0.1)
        self._redraw_all()
        return "break"

    def _toggle_play(self):
        self._pause() if self.is_playing else self._play()

    def _delete_key(self):
        if self._has_selection():
            self._edit_delete()
        elif self._clip_location(self.sel_clip):
            self._delete_clip(self.sel_clip)
        else:
            self._edit_delete_clip_at_playhead(self.active_track)

    def _delete_clip(self, clip):
        """Take one clip off the timeline. The file itself stays on disk."""
        where = self._clip_location(clip)
        if not where:
            return
        track = self.tracks[where[0]]
        track["clips"] = [c for c in track["clips"] if c is not clip]
        self.sel_clip = None
        self.status_line.set("Deleted clip")
        self._prune_empty_tracks()
        self._rebuild_tracks()
        self._render_preview()

    def _rebuild_tracks(self):
        state = self._snapshot()
        if state != self._last:  # every edit ends up here, so this records undo steps
            self._history = (self._history + [self._last])[-50:]
            self._future = []
            if any(t["clips"] for t in self._last):  # opening into an empty project is not an edit
                self._touch()
            self._last = state
        self._tidy_clips()
        # Splits, moves and trims don't change the track rows themselves, so just redraw them;
        # tearing the rows down and rebuilding them is what made the timeline blank and flicker.
        sig = tuple((id(t), t.get("name"), bool(t.get("muted")), t.get("kind")) for t in self.tracks)
        old = getattr(self, "_rows_sig", None)
        alive = (old is not None and len(self.row_canvases) == len(self.row_frames) == len(old)
                 and all(c.winfo_exists() for c in self.row_canvases))
        zone = getattr(self, "_drop_zone", None)
        if zone is not None:
            try:
                zone.destroy()
            except tk.TclError:
                pass
            self._drop_zone = None
        if alive and sig == old:
            self._redraw_all()
            return
        if alive and self._update_rows(old, sig):
            self._rows_sig = sig
            self._redraw_all()
            return
        self._rows_sig = sig
        for w in self.tracks_inner.winfo_children():
            w.destroy()
        self.row_canvases.clear()
        self.row_frames.clear()

        for track in self.tracks:
            self._build_row(track)

        self._redraw_all()
        self._fit_sash_to_tracks()
        self.root.after(40, self._redraw_all)
        self.root.after(150, self._redraw_all)
        self.root.after(150, self._fit_sash_to_tracks)

    def _update_rows(self, old, new):
        """Remove the rows of tracks that went away and add rows for new ones at the end,
        leaving every other row untouched. Returns False when a full rebuild is needed."""
        old_by_id = {entry[0]: entry for entry in old}
        kept = [entry for entry in new if entry[0] in old_by_id]
        if any(entry != old_by_id[entry[0]] for entry in kept):
            return False  # a name, mute or kind changed
        if [e[0] for e in kept] != [e[0] for e in old if e[0] in {n[0] for n in new}]:
            return False  # reordered
        if [e[0] for e in new][:len(kept)] != [e[0] for e in kept]:
            return False  # a new track in the middle
        gone = [i for i, entry in enumerate(old) if entry[0] not in {n[0] for n in new}]
        for i in reversed(gone):
            self.row_frames.pop(i).destroy()
            self.row_canvases.pop(i)
        for track in self.tracks[len(kept):]:
            self._build_row(track)
        if min(len(old), 3) != min(len(new), 3):
            self._fit_sash_to_tracks()
        return True

    def _ti(self, track):
        """A track's current index (rows outlive edits that renumber the tracks)."""
        for i, t in enumerate(self.tracks):
            if t is track:
                return i
        return -1

    def _build_row(self, track):
        ti = self._ti
        row = theme.Frame(self.tracks_inner)
        row.pack(fill="x", pady=1)
        self.row_frames.append(row)

        header = theme.Frame(row, width=HEADER_W, height=ROW_MIN_H, bg=theme.BG_PANEL)
        header.pack(side="left", fill="y")
        header.pack_propagate(False)
        header.configure(width=HEADER_W, height=ROW_MIN_H)

        title_row = theme.Frame(header, bg=theme.BG_PANEL)
        title_row.pack(fill="x", padx=8, pady=(4, 2))
        theme.Button(title_row, "×", lambda tr=track: self._remove_track(ti(tr)),
                     kind="danger", size=8, padx=6, pady=1).pack(side="left")
        display = track["name"][:18] + ("…" if len(track["name"]) > 18 else "")
        theme.Label(title_row, text=display, bold=True, size=9).pack(side="left", padx=(6, 0))

        # Mute + dB compacted into a single row so two tracks fit without scrolling
        controls = theme.Frame(header, bg=theme.BG_PANEL)
        controls.pack(fill="x", padx=8, pady=(0, 4))
        is_muted = bool(track.get("muted"))
        theme.Button(
            controls, "Mute",
            lambda tr=track: self._toggle_mute_track(ti(tr)),
            kind="danger" if is_muted else "default",
            size=8, padx=8, pady=1,
        ).pack(side="left")

        db_var = tk.DoubleVar(value=float(track.get("volume", 0.0)))
        track["db_var"] = db_var
        db_label = theme.Label(controls, text=f"{db_var.get():+.1f}dB", muted=True, size=8, width=6)
        db_label.pack(side="right", padx=(4, 0))
        db_scale = theme.Scale(
            controls, from_=-24, to=24, resolution=0.5, orient="horizontal",
            length=100, showvalue=False, variable=db_var,
            command=lambda value, tr=track, lab=db_label: self._set_track_db(ti(tr), value, lab),
        )
        db_scale.pack(side="left", fill="x", expand=True, padx=6)

        wave = theme.Canvas(row, height=ROW_MIN_H, bg=theme.BG_PANEL, highlightthickness=0)
        wave.pack(side="left", fill="both", expand=True)
        wave.bind("<Configure>", lambda e, c=wave: self._wave_resized(c))
        wave.bind("<Button-1>", lambda e, tr=track: self._track_click(ti(tr), e))
        wave.bind("<B1-Motion>", lambda e, tr=track: self._track_drag(ti(tr), e))
        wave.bind("<ButtonRelease-1>", lambda e, tr=track: self._track_release(ti(tr), e))
        wave.bind("<Button-3>", lambda e, tr=track: self._show_track_context_menu(ti(tr), e))
        wave.bind("<Double-Button-1>", lambda e, tr=track: self._fx_double_click(ti(tr), e))
        self._bind_zoom(wave)
        self.row_canvases.append(wave)

    # ------------------------------------------------------- clip selection and effects
    def _clip_location(self, clip):
        """(track index, clip index) of a clip, or None if it isn't on the timeline any more."""
        if clip is None:
            return None
        for ti, tr in enumerate(self.tracks):
            for ci, c in enumerate(tr["clips"]):
                if c is clip:
                    return ti, ci
        return None

    def _tidy_clips(self):
        """Run after every edit: forget clips that are gone and stop split halves sharing one effects list."""
        seen = set()
        for tr in self.tracks:
            for c in tr["clips"]:
                fx = c.get("effects")
                if fx is None:
                    continue
                if id(fx) in seen:
                    c["effects"] = [dict(e) for e in fx]
                seen.add(id(c["effects"]))
        if self.sel_clip is not None and not self._clip_location(self.sel_clip):
            self.sel_clip = None
        if self.fx_clip is not None and not self._clip_location(self.fx_clip):
            self._fx_close()

    def _tl_to_src(self, clip, t):
        speed = max(0.05, float(clip.get("speed", 1.0)))
        local = (t - clip["start"]) * speed
        if clip.get("reverse"):
            local = (clip["out_point"] - clip["in_point"]) - local
        return clip["in_point"] + local

    def _src_to_tl(self, clip, s):
        speed = max(0.05, float(clip.get("speed", 1.0)))
        local = s - clip["in_point"]
        if clip.get("reverse"):
            local = (clip["out_point"] - clip["in_point"]) - local
        return clip["start"] + local / speed

    def _apply_clip_effects(self, frame, clip, src_t, px=1.0):
        for effect in clip.get("effects") or ():
            lo, hi = effect.get("from"), effect.get("to")
            if lo is None:
                lo, hi = clip["in_point"], clip["out_point"]
            elif not (lo <= src_t <= hi):
                continue
            p = min(1.0, max(0.0, (src_t - lo) / max(1e-6, hi - lo)))
            if clip.get("reverse"):
                p = 1.0 - p
            try:
                frame = _fx_apply(frame, effect, p, src_t, px)
            except Exception:
                pass
        return frame

    def _fx_new(self, clip, kind):
        spec = FX[kind]
        effect = {"type": kind, "amount": spec[4], "from": None, "to": None}
        if kind in FADES:  # a fade only makes sense over part of the clip
            dur = (clip["out_point"] - clip["in_point"]) / max(0.05, float(clip.get("speed", 1.0)))
            length = min(1.0, dur / 2)
            a, b = ((clip["start"], clip["start"] + length) if kind.startswith("fade_in")
                    else (clip["start"] + dur - length, clip["start"] + dur))
            effect["from"], effect["to"] = sorted((self._tl_to_src(clip, a), self._tl_to_src(clip, b)))
        return effect

    def _add_effect(self, clip, kind):
        """Add an effect to a whole clip (the panel can narrow it down afterwards)."""
        if clip is None or clip.get("kind") != "video":
            self.status_line.set("Effects work on video clips")
            return
        clip.setdefault("effects", []).append(self._fx_new(clip, kind))
        self.sel_clip = clip
        self.status_line.set(f"Added {FX[kind][0]} to “{clip.get('name', 'clip')}” — open Effects to choose which part")
        self._rebuild_tracks()
        self._render_preview()
        if self.fx_clip is not None:
            self._fx_open(clip)

    # ------------------------------------------------------- remove background (per clip)
    # clip["remove_bg"] is a model key such as "u2net", or missing when it is off. The subject
    # is cut out of every frame of that clip and laid over whatever is behind it (other tracks,
    # then the project's background colour).
    def _set_remove_bg(self, clip, model):
        if clip is None or clip.get("kind") != "video":
            return
        if model and not bgr.available():
            self.status_line.set(bgr.MISSING_MESSAGE)
            return
        if model:
            clip["remove_bg"] = model
        else:
            clip.pop("remove_bg", None)
        self._cut_cache.clear()
        self.sel_clip = clip
        name = clip.get("name", "clip")
        self.status_line.set(
            f"Removing the background of “{name}” (shown when paused; the export does every frame)"
            if model else f"Background kept for “{name}”")
        self._rebuild_tracks()
        self._render_preview()

    def _clip_alpha(self, frame, clip, src_t, model, preview):
        """The cut-out mask (uint8, same size as frame) for one clip frame. In the preview this
        never makes the window wait: it returns None (show the plain frame) until the AI has
        finished that frame in the background, then redraws. Playing always shows plain frames."""
        if not preview:
            return bgr.alpha_of_bgr(frame, model)
        if self.is_playing:
            return None
        key = (id(clip), round(src_t, 3), frame.shape, model, clip.get("crop"), clip.get("rotate"),
               bool(clip.get("flip_h")), bool(clip.get("flip_v")))
        alpha = self._cut_cache.get(key)
        if alpha is not None:
            return alpha
        if self._cut_busy:
            return None
        self._cut_busy = True
        if not bgr.is_loaded(model):
            self.status_line.set("Loading the AI model (the first time it is downloaded)…")
        small = frame.copy()

        def job():
            result = None
            try:
                result = bgr.alpha_of_bgr(small, model)
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
                self.root.after(0, lambda: self.status_line.set(f"Background removal failed: {err}"))

            def finish():
                self._cut_busy = False
                if result is None:
                    return
                if len(self._cut_cache) >= 6:
                    self._cut_cache.pop(next(iter(self._cut_cache)))
                self._cut_cache[key] = result
                self.status_line.set("Background removed in the preview.")
                self._render_preview()
            try:
                self.root.after(0, finish)
            except Exception:
                pass
        threading.Thread(target=job, daemon=True).start()
        return None

    def _fx_double_click(self, index, event):
        canvas = self.row_canvases[index]
        clip = self._hit_clip(index, self._x_to_time(event.x, max(1, canvas.winfo_width())))
        if clip is not None and clip.get("kind") == "video":
            self._fx_open(clip)

    def _fx_remove(self, effect):
        fx = self.fx_clip.get("effects", [])
        self.fx_clip["effects"] = [e for e in fx if e is not effect]
        self._fx_commit()
        self._fx_build(keep_scroll=True)

    def _fx_commit(self):
        """Record one undo step and refresh the timeline and preview."""
        self._rebuild_tracks()
        self._render_preview()

    def _fx_changed(self):
        if self._fx_job is None:
            self._fx_job = self.root.after(30, self._fx_refresh)

    def _fx_refresh(self):
        self._fx_job = None
        if not self.is_playing:
            self._render_preview()
        self._redraw_all()

    # ------------------------------------------------------- effects panel (docked, not a popup)
    def _fx_open(self, clip=None):
        if clip is None:
            where = self._clip_location(self.sel_clip)
            if where:
                clip = self.sel_clip
            else:
                info = self._active_clip()
                clip = info[2] if info else None
        if clip is None:
            self.status_line.set("Click a video clip first")
            return
        if clip.get("kind") != "video":
            self.status_line.set("Effects work on video clips")
            return
        self.sel_clip = self.fx_clip = clip
        self._fx_build()
        self._redraw_all()

    def _fx_close(self):
        self.fx_clip = None
        if self.fx_panel is not None:
            try:
                self.fx_panel.destroy()
            except tk.TclError:
                pass
            self.fx_panel = None
        try:
            self._redraw_all()
        except tk.TclError:
            pass

    def _fx_build(self, keep_scroll=False):
        clip = self.fx_clip
        if clip is None:
            return
        if self.fx_panel is None or not self.fx_panel.winfo_exists():
            self.fx_panel = theme.Panel(self._fx_host, width=FX_W)
            self.fx_panel.pack(side="right", fill="y", padx=(6, 0), before=self.vpaned)
            self.fx_panel.pack_propagate(False)
        panel = self.fx_panel
        top = 0.0
        if keep_scroll:
            for w in panel.winfo_children():
                if isinstance(w, tk.Frame) and getattr(w, "_fx_canvas", None) is not None:
                    top = w._fx_canvas.yview()[0]
        for w in panel.winfo_children():
            w.destroy()

        head = theme.Frame(panel, bg=theme.BG_PANEL)
        head.pack(fill="x", padx=10, pady=(10, 2))
        theme.Label(head, text="Effects", size=13, bold=True, bg=theme.BG_PANEL).pack(side="left")
        theme.Button(head, "✕", self._fx_close, size=9, padx=8, pady=2).pack(side="right")
        name = clip.get("name", "clip")
        theme.Label(panel, text=name if len(name) < 40 else name[:38] + "…", muted=True, size=9,
                    bg=theme.BG_PANEL, anchor="w").pack(fill="x", padx=10)

        add = theme.Frame(panel, bg=theme.BG_PANEL)
        add.pack(fill="x", padx=10, pady=8)
        names = [spec[0] for spec in FX.values()]
        picker = ttk.Combobox(add, state="readonly", values=names)
        picker.current(0)
        picker.pack(side="left", fill="x", expand=True)
        theme.Button(add, "Add", lambda: self._fx_add_from_panel(picker.current()),
                     kind="primary", size=9, padx=10, pady=2).pack(side="left", padx=(6, 0))

        holder = theme.Frame(panel, bg=theme.BG_PANEL)
        holder.pack(fill="both", expand=True, padx=(6, 0), pady=(0, 6))
        canvas = theme.Canvas(holder, bg=theme.BG_PANEL, highlightthickness=0)
        bar = tk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        inner = theme.Frame(canvas, bg=theme.BG_PANEL)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(window, width=e.width))
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        holder._fx_canvas = canvas

        effects = clip.get("effects") or []
        if not effects:
            theme.Label(inner, text="No effects yet.\nPick one above and press Add.\n\nIt starts on the whole clip; "
                        "untick “Whole clip” to choose which part it covers.",
                        muted=True, size=9, bg=theme.BG_PANEL, justify="left", wraplength=FX_W - 50
                        ).pack(anchor="w", padx=10, pady=10)
        for effect in effects:
            self._fx_card(inner, effect)

        def wheel(event):
            canvas.yview_scroll(-1 if (getattr(event, "num", 0) == 4 or getattr(event, "delta", 0) > 0) else 1, "units")
            return "break"

        todo = [canvas, inner]
        while todo:
            w = todo.pop()
            for seq in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
                w.bind(seq, wheel)
            todo += w.winfo_children()
        panel.update_idletasks()
        canvas.yview_moveto(top)

    def _fx_add_from_panel(self, index):
        kind = list(FX)[max(0, index)]
        clip = self.fx_clip
        clip.setdefault("effects", []).append(self._fx_new(clip, kind))
        self._fx_commit()
        self._fx_build()
        try:
            canvas = next(w._fx_canvas for w in self.fx_panel.winfo_children() if hasattr(w, "_fx_canvas"))
            canvas.update_idletasks()
            canvas.yview_moveto(1.0)
        except (StopIteration, tk.TclError):
            pass

    def _fx_card(self, parent, effect):
        clip = self.fx_clip
        spec = FX[effect["type"]]
        bg = theme.BG_RAISED
        card = theme.Frame(parent, bg=bg, highlightthickness=1, highlightbackground=theme.BORDER)
        card.pack(fill="x", padx=(2, 8), pady=4)
        head = theme.Frame(card, bg=bg)
        head.pack(fill="x", padx=8, pady=(6, 2))
        theme.Label(head, text=spec[0], bold=True, size=10, bg=bg).pack(side="left")
        theme.Button(head, "✕", lambda e=effect: self._fx_remove(e), kind="danger",
                     size=8, padx=6, pady=1).pack(side="right")

        if spec[1]:
            row = theme.Frame(card, bg=bg)
            row.pack(fill="x", padx=8)
            theme.Label(row, text=spec[1], muted=True, size=9, bg=bg, width=9, anchor="w").pack(side="left")
            shown = theme.Label(row, text=str(int(effect.get("amount", spec[4]))), size=9, bg=bg, width=4)
            shown.pack(side="right")
            var = tk.DoubleVar(value=float(effect.get("amount", spec[4])))

            def on_amount(_v, e=effect, v=var, lab=shown):
                e["amount"] = v.get()
                lab.config(text=str(int(v.get())))
                self._fx_changed()
            scale = theme.Scale(row, from_=spec[2], to=spec[3], resolution=spec[5], orient="horizontal",
                                variable=var, showvalue=0, command=on_amount, bg=bg, troughcolor=theme.BG_HOVER)
            scale.pack(side="left", fill="x", expand=True)
            scale.bind("<ButtonRelease-1>", lambda ev: self._fx_commit())

        speed = max(0.05, float(clip.get("speed", 1.0)))
        length = (clip["out_point"] - clip["in_point"]) / speed
        whole = tk.BooleanVar(master=card, value=effect.get("from") is None)
        rng = theme.Frame(card, bg=bg)

        def positions():
            a, b = sorted((self._src_to_tl(clip, effect["from"]) - clip["start"],
                           self._src_to_tl(clip, effect["to"]) - clip["start"]))
            return max(0.0, min(length, a)), max(0.0, min(length, b))

        start0, end0 = positions() if effect.get("from") is not None else (0.0, length)
        a_var, b_var = tk.DoubleVar(master=card, value=start0), tk.DoubleVar(master=card, value=end0)
        labels = {}

        def store(scrub=None):
            a, b = a_var.get(), b_var.get()
            effect["from"], effect["to"] = sorted((self._tl_to_src(clip, clip["start"] + a),
                                                   self._tl_to_src(clip, clip["start"] + b)))
            for key, v in (("a", a), ("b", b)):
                labels[key].config(text=f"{v:.2f}s")
            if scrub is not None:  # move the red line so the change can be seen
                self.cursor_time = clip["start"] + scrub
                self.time_var.set(_fmt_time(self.cursor_time))
                if self.is_playing:
                    self._seek_to = self.cursor_time
            self._fx_changed()

        def on_a(_v):
            if a_var.get() > b_var.get():
                b_var.set(a_var.get())
            store(a_var.get())

        def on_b(_v):
            if b_var.get() < a_var.get():
                a_var.set(b_var.get())
            store(b_var.get())

        def here(var, other, is_start):
            t = min(length, max(0.0, self.cursor_time - clip["start"]))
            var.set(t)
            if is_start and t > other.get():
                other.set(t)
            if not is_start and t < other.get():
                other.set(t)
            store()
            self._fx_commit()

        for key, text, var, cmd, is_start in (("a", "From", a_var, on_a, True), ("b", "To", b_var, on_b, False)):
            line = theme.Frame(rng, bg=bg)
            line.pack(fill="x", pady=1)
            theme.Label(line, text=text, muted=True, size=9, bg=bg, width=5, anchor="w").pack(side="left")
            labels[key] = theme.Label(line, text=f"{var.get():.2f}s", size=9, bg=bg, width=6)
            labels[key].pack(side="right")
            theme.Button(line, "Here", lambda v=var, o=(b_var if is_start else a_var), s=is_start: here(v, o, s),
                         size=8, padx=6, pady=0, tip="Use the red line's position").pack(side="right", padx=4)
            sc = theme.Scale(line, from_=0, to=max(0.05, length), resolution=0.01, orient="horizontal",
                             variable=var, showvalue=0, command=cmd, bg=bg, troughcolor=theme.BG_HOVER)
            sc.pack(side="left", fill="x", expand=True)
            sc.bind("<ButtonRelease-1>", lambda ev: self._fx_commit())
        hint = theme.Label(rng, text="Seconds from the start of the clip", muted=True, size=8, bg=bg, anchor="w")
        hint.pack(fill="x")

        def toggled():
            if whole.get():
                effect["from"] = effect["to"] = None
                rng.pack_forget()
            else:
                a_var.set(0.0)
                b_var.set(length)
                store()
                rng.pack(fill="x", padx=8, pady=(0, 6), after=check)
            self._fx_commit()

        check = theme.Checkbutton(card, text="Whole clip", variable=whole, command=toggled,
                                  bg=bg, activebackground=bg)
        check.pack(anchor="w", padx=6, pady=(4, 4))
        if not whole.get():
            rng.pack(fill="x", padx=8, pady=(0, 6))

    def _prune_empty_tracks(self):
        """Tracks with no clips left go away (unless the person added the empty track themselves)."""
        active = self.tracks[self.active_track] if 0 <= self.active_track < len(self.tracks) else None
        kept = [t for t in self.tracks if t["clips"] or t.get("keep")]
        if len(kept) == len(self.tracks):
            return
        self.tracks[:] = kept
        index = next((i for i, t in enumerate(kept) if t is active), None)
        self.active_track = index if index is not None else max(0, min(self.active_track, len(kept) - 1))

    def _wave_resized(self, canvas):
        """A new row only gets its real width after layout, so draw it again then."""
        if getattr(self, "_wave_job", None) is None:
            self._wave_job = self.root.after_idle(self._wave_redraw)

    def _wave_redraw(self):
        self._wave_job = None
        if self.clip_dragging:
            return
        try:
            self._redraw_all()
        except tk.TclError:
            pass

    def _set_track_db(self, idx, value, label=None):
        if 0 <= idx < len(self.tracks):
            v = float(value)
            self.tracks[idx]["volume"] = v
            if label is not None:
                try:
                    label.config(text=f"{v:+.1f} dB")
                except Exception:
                    pass

    def _toggle_mute_track(self, idx):
        if 0 <= idx < len(self.tracks):
            self.tracks[idx]["muted"] = not self.tracks[idx]["muted"]
            self._rebuild_tracks()

    def _remove_track(self, idx):
        if 0 <= idx < len(self.tracks):
            self.tracks.pop(idx)
            self.active_track = min(self.active_track, max(0, len(self.tracks) - 1))
            self._rebuild_tracks()

    def _x_to_time(self, x, width):
        return max(0.0, self.view_start + (x / max(1, width)) * self.view_duration)

    def _clip_duration(self, clip):
        speed = max(0.05, float(clip.get("speed", 1.0)))
        return (clip["out_point"] - clip["in_point"]) / speed

    def _hit_clip(self, idx, t):
        """Return the clip under time t on track idx, or None."""
        if idx < 0 or idx >= len(self.tracks):
            return None
        for clip in self.tracks[idx]["clips"]:
            c0 = clip["start"]
            c1 = c0 + self._clip_duration(clip)
            if c0 <= t <= c1:
                return clip
        return None

    def _track_index_at_root_y(self, root_y):
        """Which track row is under a root Y coordinate?"""
        for i, canvas in enumerate(self.row_canvases):
            try:
                top = canvas.winfo_rooty()
                bot = top + canvas.winfo_height()
                if top <= root_y < bot:
                    return i
            except Exception:
                continue
        return None

    def _begin_clip_drag(self, idx, clip, event):
        if self.is_playing:
            self.status_line.set("Pause playback before moving clips")
            return
        self.clip_dragging = True
        self.clip_drag_track = idx
        self.clip_drag_target_track = idx
        self.clip_drag_clip = clip
        self.clip_drag_start_x = event.x_root
        self.clip_drag_orig_start = float(clip.get("start", 0.0))
        self._drag_at, self._drop_new = None, False
        self._drag_canvas = self.row_canvases[idx]
        self._drop_zone = theme.Canvas(self.tracks_inner, height=34, bg=theme.BG, highlightthickness=1,
                                    highlightbackground=theme.BORDER_LIGHT)
        self._drop_zone.pack(fill="x", padx=(HEADER_W, 0), pady=2)
        self._drop_zone.create_text(10, 17, anchor="w", text="Drop here for a new track",
                                    fill=theme.FG_MUTED, font=(theme.FONT_FAMILY, 8))
        self._selecting = False
        self.sel_a = self.sel_b = None
        self.active_track = idx
        self.status_line.set(f"Moving “{clip.get('name', 'clip')}”…")

    def _set_tool(self, mode: str):
        self.tool_mode = mode
        self.clip_dragging = False
        self._selecting = False
        self._update_tool_buttons()
        labels = {"pointer": "Move: drag clips around", "ibeam": "Select: drag to pick a time range", "razor": "Split: click a clip to cut it"}
        self.status_line.set(labels.get(mode, mode))

    def _update_tool_buttons(self):
        for mode, btn in self._tool_btns.items():
            try:
                active = mode == self.tool_mode
                btn._persistent_active = active
                if active:
                    btn.configure(bg=theme.ACCENT, fg=theme.FG_ON_ACCENT)
                else:
                    btn.configure(bg=theme.BG_RAISED, fg=theme.FG)
            except Exception:
                pass

    def _track_click(self, idx, event):
        self.active_track = idx
        width = max(1, self.row_canvases[idx].winfo_width())
        t = self._x_to_time(event.x, width)
        hit = self._hit_clip(idx, t)

        if self.tool_mode == "pointer":
            if hit is not None:
                self.sel_clip = hit
                if self.fx_clip is not None and hit is not self.fx_clip and hit.get("kind") == "video":
                    self.fx_clip = hit
                    self._fx_build()
                self._redraw_all()
                self._begin_clip_drag(idx, hit, event)
            else:
                self.sel_clip = None
                # Click empty space with pointer: select the track, but
                # don't move the playhead or seek the preview. Only the
                # ruler (timeline) seeks.
                self._redraw_all()
            return

        # I-beam: time selection (works on top of clips). Selection is
        # tracked independently of the playhead — clicking/dragging on a
        # track must not move cursor_time or seek the preview.
        self.clip_dragging = False
        self.clip_drag_clip = None
        self.sel_a = self.sel_b = t
        self._selecting = True
        self._redraw_all()

    def _track_drag(self, idx, event):
        if self.clip_dragging:
            return  # handled by global motion
        if not self._selecting:
            return
        width = max(1, self.row_canvases[idx].winfo_width())
        t = self._x_to_time(event.x, width)
        self.sel_b = t
        self._redraw_all()

    def _track_release(self, idx, event):
        if self.clip_dragging:
            return  # handled by global release
        if not self._selecting:
            return
        width = max(1, self.row_canvases[idx].winfo_width())
        t = self._x_to_time(event.x, width)
        self.sel_b = t
        self._selecting = False
        if self.sel_a is not None and self.sel_b is not None and abs(self.sel_a - self.sel_b) < 0.05:
            self.sel_a = self.sel_b = None
        self._redraw_all()


    def _snap_clip_start(self, proposed_start: float, clip, source_index: int, target_index: int) -> float:
        """Snap proposed start time to nearby clip edges (like the audio editor)."""
        self.clip_snap_time = None
        width = 400
        if self.row_canvases:
            try:
                width = max(1, self.row_canvases[0].winfo_width())
            except Exception:
                pass
        threshold = (self.clip_snap_threshold_px / max(1, width)) * self.view_duration
        dur = self._clip_duration(clip)
        candidates = [0.0]
        for i, tr in enumerate(self.tracks):
            for c in tr["clips"]:
                if c is clip:
                    continue
                c0 = float(c.get("start", 0.0))
                c1 = c0 + self._clip_duration(c)
                candidates.extend((c0, c1))
        best = proposed_start
        best_dist = threshold + 1.0
        for edge in candidates:
            for cand in (edge, edge - dur):
                if cand < 0:
                    continue
                dist = abs(cand - proposed_start)
                if dist <= threshold and dist < best_dist:
                    best = cand
                    best_dist = dist
                    self.clip_snap_time = edge
        return best

    def _global_mouse_drag(self, event):
        if not self.clip_dragging or self.clip_drag_clip is None:
            return
        first = self._drag_at is None
        self._drag_at = (event.x_root, event.y_root)
        if first:  # mice report far faster than the screen, so draw at most ~60 times a second
            self.root.after(16, self._apply_drag)

    def _apply_drag(self):
        if self._drag_at is None or not self.clip_dragging:
            return
        (x_root, y_root), self._drag_at = self._drag_at, None
        clip, source = self.clip_drag_clip, self.clip_drag_track
        width = max(1, self.row_canvases[0].winfo_width())
        dt = (x_root - self.clip_drag_start_x) / width * self.view_duration

        target = self._track_index_at_root_y(y_root)
        last = self.row_canvases[-1]
        new_track = target is None and y_root >= last.winfo_rooty() + last.winfo_height()
        kind = self.tracks[source]["kind"]
        if target is None or self.tracks[target]["kind"] != kind:
            target = source
        start = self._snap_clip_start(max(0.0, self.clip_drag_orig_start + dt), clip, source, target)
        clip["start"] = start

        old = self._drag_canvas
        canvas = self._drop_zone if new_track else self.row_canvases[target]
        tag = f"clip{id(clip)}"
        if canvas is not old:  # carry the clip to the row under the mouse
            old.delete(tag)
            h = max(canvas.winfo_height(), int(canvas["height"]))
            self._draw_clip(canvas, self.tracks[source], clip,
                            theme.ACCENT if kind == "video" else theme.INFO, 5, h - 5, width)
            self._drag_canvas = canvas
        else:
            x = self._time_to_x(start, canvas)
            canvas.move(tag, x - canvas.coords(canvas.find_withtag(tag)[0])[0], 0)
        self._drop_new = new_track
        if not new_track and target != source:
            self.tracks[source]["clips"].remove(clip)
            self.tracks[target]["clips"].append(clip)
            # keep the sound when a video clip changes track
            self.tracks[target]["has_audio"] |= self.tracks[source]["has_audio"]
            self.clip_drag_track = self.active_track = target

        for c in self.row_canvases:
            line = c.find_withtag("guide")
            if self.clip_snap_time is None:
                c.delete("guide")
                continue
            sx = self._time_to_x(self.clip_snap_time, c)
            if line:
                c.coords(line[0], sx, 0, sx, c.winfo_height())
            else:
                c.create_line(sx, 0, sx, c.winfo_height(), fill=theme.WARNING, width=2, tags="guide")

    def _global_mouse_up(self, event):
        if not self.clip_dragging:
            return
        self._apply_drag()  # catch the last mouse position
        if self._drop_new:
            clip, source = self.clip_drag_clip, self.tracks[self.clip_drag_track]
            source["clips"].remove(clip)
            index = self._new_track(source["kind"])
            self.tracks[index]["clips"].append(clip)
            self.tracks[index]["has_audio"] |= source["has_audio"]
            self.active_track = index
        self.status_line.set("Moved clip")

        self.clip_dragging = False
        self.clip_drag_track = None
        self.clip_drag_clip = None
        self.clip_drag_target_track = None
        self.clip_snap_time = None
        self._prune_empty_tracks()
        self._rebuild_tracks()
        self._render_preview()

    # ------------------------------------------------------- timeline draw
    def _redraw_all(self):
        self._draw_timeline()
        for i, c in enumerate(self.row_canvases):
            self._draw_track(c, i)

    def _move_playheads(self):
        """Cheaply move just the red playhead line in every canvas via
        canvas.coords(), instead of a full delete+redraw. Used during normal
        playback ticking (~30x/sec) so continuous playback doesn't lag."""
        tw = max(1, self.timeline.winfo_width())
        tx = ((self.cursor_time - self.view_start) / max(0.001, self.view_duration)) * tw
        ids = self.timeline.find_withtag("playhead")
        if ids:
            self.timeline.coords(ids[0], tx, 0, tx, TIMELINE_H)
        else:
            self._draw_timeline()
        for c in self.row_canvases:
            w = max(1, c.winfo_width())
            h = max(1, c.winfo_height())
            x = ((self.cursor_time - self.view_start) / max(0.001, self.view_duration)) * w
            ids = c.find_withtag("playhead")
            if ids:
                c.coords(ids[0], x, 0, x, h)
            else:
                self._draw_track(c, self.row_canvases.index(c))

    def _draw_timeline(self):
        c = self.timeline
        c.delete("all")
        w = max(1, c.winfo_width())
        dur = max(0.001, self.view_duration)
        # ticks
        step = 1.0
        for s in [0.25, 0.5, 1, 2, 5, 10, 15, 30, 60]:
            if w * s / dur >= 80:
                step = s
                break
        t = 0.0
        while t <= dur + 1e-9:
            x = (t / dur) * w
            c.create_line(x, 16, x, 30, fill="#777")
            c.create_text(x + 3, 8, text=_fmt_time(self.view_start + t)[:-3],
                          anchor="w", fill=theme.FG_MUTED, font=(theme.FONT_FAMILY, 8))
            t += step
        # playhead
        x = ((self.cursor_time - self.view_start) / dur) * w
        c.create_line(x, 0, x, TIMELINE_H, fill=theme.DANGER, width=2, tags="playhead")

    def _draw_clip(self, canvas, track, clip, color, y0, y1, w):
        x0 = (clip["start"] - self.view_start) / max(0.001, self.view_duration) * w
        x1 = x0 + self._clip_duration(clip) / max(0.001, self.view_duration) * w
        tag = f"clip{id(clip)}"
        picked = clip is self.sel_clip or clip is self.fx_clip
        canvas.create_rectangle(x0, y0, x1, y1, fill=color, width=3, tags=tag,
                                outline="#ffffff" if picked else theme.BG)
        label = clip["name"]
        if clip.get("speed", 1.0) != 1.0:
            label += f" ×{clip['speed']:.2g}"
        if clip.get("reverse"):
            label += " ⟵"
        font = self._clip_font = getattr(self, "_clip_font", None) or tkfont.Font(
            family=theme.FONT_FAMILY, size=8, weight="bold")
        room = x1 - x0 - 12
        if font.measure(label) > room:
            while label and font.measure(label + "…") > room:
                label = label[:-1]
            label = label + "…" if label else ""
        effects = clip.get("effects") or []
        canvas.create_text(x0 + 6, (y0 + 12) if effects else (y0 + y1) / 2, text=label, anchor="w", tags=tag,
                           fill=(theme.FG if track.get("muted") else theme.FG_ON_ACCENT),
                           font=font)
        span = max(0.001, self.view_duration)
        for n, effect in enumerate(effects[:3]):  # yellow bars show where each effect applies
            if effect.get("from") is None:
                bx0, bx1 = x0, x1
            else:
                ta, tb = sorted((self._src_to_tl(clip, effect["from"]), self._src_to_tl(clip, effect["to"])))
                bx0 = min(x1, max(x0, (ta - self.view_start) / span * w))
                bx1 = min(x1, max(x0, (tb - self.view_start) / span * w))
            by = y1 - 6 - n * 4
            canvas.create_rectangle(bx0, by, max(bx0 + 2, bx1), by + 3, fill=theme.WARNING, outline="", tags=tag)

    def _draw_track(self, canvas: tk.Canvas, index: int):
        canvas.delete("all")
        w = max(1, canvas.winfo_width())
        h = max(1, canvas.winfo_height())
        if index >= len(self.tracks):
            return
        track = self.tracks[index]
        # Always draw clips in a clear blue/green — visible without clicking
        if track.get("muted"):
            color = theme.BORDER_LIGHT
        elif track["kind"] == "video":
            color = theme.ACCENT   # video clips, always on
        else:
            color = theme.INFO       # audio clips
        bar_h = min(TRACK_H, max(10, h - 8))
        bar_y0 = (h - bar_h) / 2
        bar_y1 = bar_y0 + bar_h
        for clip in track["clips"]:
            self._draw_clip(canvas, track, clip, color, bar_y0, bar_y1, w)
        # Selection highlight
        if index == self.active_track and self.sel_a is not None and self.sel_b is not None:
            a, b = sorted((self.sel_a, self.sel_b))
            if b - a > 0.02:
                sx0 = ((a - self.view_start) / max(0.001, self.view_duration)) * w
                sx1 = ((b - self.view_start) / max(0.001, self.view_duration)) * w
                canvas.create_rectangle(sx0, 4, sx1, h - 4, fill=theme.ACCENT,
                                        stipple="gray50", outline=theme.ACCENT_HOVER, width=1)
        # Snap guide (yellow) while dragging near another clip edge
        if self.clip_dragging and self.clip_snap_time is not None:
            sx = ((self.clip_snap_time - self.view_start) / max(0.001, self.view_duration)) * w
            canvas.create_line(sx, 0, sx, h, fill=theme.WARNING, width=2, tags="snap_guide")
        # playhead
        x = ((self.cursor_time - self.view_start) / max(0.001, self.view_duration)) * w
        canvas.create_line(x, 0, x, h, fill=theme.DANGER, width=2, tags="playhead")
        if index == self.active_track:
            canvas.create_rectangle(1, 1, w - 2, h - 2, outline=theme.INFO, width=1)

    def _timeline_seek(self, event):
        """Mouse-down on ruler: jump playhead (and live-seek if playing)."""
        w = max(1, self.timeline.winfo_width())
        t = max(0.0, self.view_start + (event.x / w) * self.view_duration)
        self.cursor_time = t
        self.sel_a = self.sel_b = None
        self.time_var.set(_fmt_time(self.cursor_time))
        self._scrubbing = True
        if self.is_playing:
            self._seek_to = t
        # Full preview only on press, not every drag pixel
        self._render_preview()
        self._redraw_all()

    def _timeline_drag(self, event):
        """Drag on ruler: move playhead only (no full preview composite)."""
        w = max(1, self.timeline.winfo_width())
        t = max(0.0, self.view_start + (event.x / w) * self.view_duration)
        self.cursor_time = t
        self.time_var.set(_fmt_time(self.cursor_time))
        self._scrubbing = True
        if self.is_playing:
            self._seek_to = t
        # Cheap: only redraw timeline + track playheads, skip frame composite
        self._draw_timeline()
        for i, c in enumerate(self.row_canvases):
            self._draw_track(c, i)

    def _timeline_release(self, event):
        """Mouse-up: commit final position and refresh preview once."""
        w = max(1, self.timeline.winfo_width())
        t = max(0.0, self.view_start + (event.x / w) * self.view_duration)
        self.cursor_time = t
        self.time_var.set(_fmt_time(self.cursor_time))
        self._scrubbing = False
        if self.is_playing:
            self._seek_to = t
        self._render_preview()
        self._redraw_all()

    # ------------------------------------------------------- preview
    def _render_preview(self):
        """Composite the frame at cursor_time (at reduced resolution) and show it."""
        pw = max(1, self.preview_host.winfo_width() or 640)
        ph = max(1, self.preview_host.winfo_height() or 360)
        # Never compose more pixels than are shown, and never more than PREVIEW_MAX_W wide.
        fit_w = min(pw, ph * self.width / max(1, self.height))
        max_w = max(160, int(min(PREVIEW_MAX_W, fit_w)))
        frame = self._compose_frame(self.cursor_time, max_w)
        if frame is None:
            self.preview_label.config(image="", text="No video at playhead")
            self.preview_photo = None
            return
        try:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            fh, fw = rgb.shape[:2]
            if fw < self.width:  # composed small on purpose: stretch to fill the preview area
                k = min(pw / fw, ph / fh, self.width / fw)
                if k > 1.01:
                    rgb = cv2.resize(rgb, (max(1, int(fw * k)), max(1, int(fh * k))), interpolation=cv2.INTER_LINEAR)
                img = Image.fromarray(rgb)
            else:
                img = Image.fromarray(rgb)
                img.thumbnail((pw, ph), Image.Resampling.BILINEAR)
            photo = ImageTk.PhotoImage(img)
            self.preview_photo = photo
            self.preview_label.config(image=photo, text="")
        except Exception:
            pass

    def _compose_frame(self, t: float, max_w: Optional[int] = None) -> Optional[np.ndarray]:
        """Return a BGR frame for project time t, or None. With max_w the frame is composed that wide
        (a fast low-resolution preview); without it, at the full project size (used by export)."""
        s = 1.0
        if max_w and max_w < self.width:
            s = max_w / float(self.width)
        cw, ch = max(2, int(round(self.width * s))), max(2, int(round(self.height * s)))
        canvas = np.zeros((ch, cw, 3), dtype=np.uint8)
        canvas[:, :] = self.bg_color[::-1]  # RGB → BGR-ish, close enough
        any_video = False
        for track in self.tracks:
            if track["kind"] != "video" or track.get("muted"):
                continue
            for clip in track["clips"]:
                if clip.get("muted"):
                    continue
                speed = max(0.05, float(clip.get("speed", 1.0)))
                local = (t - clip["start"]) * speed
                if clip.get("reverse"):
                    src_dur = clip["out_point"] - clip["in_point"]
                    local = src_dur - local
                src_t = clip["in_point"] + local
                if src_t < clip["in_point"] or src_t > clip["out_point"]:
                    continue
                frame = self._read_video_frame(clip["path"], src_t)
                if frame is None:
                    continue
                info: Dict[str, float] = {}
                frame = self._apply_clip_transforms(frame, clip, s, info)
                alpha = None
                if clip.get("remove_bg"):
                    try:
                        alpha = self._clip_alpha(frame, clip, src_t, clip["remove_bg"], preview=bool(max_w))
                    except Exception:
                        if not max_w:
                            raise  # an export must not quietly leave the background in
                frame = self._apply_clip_effects(frame, clip, src_t, info.get("px", 1.0))
                # Fit into project canvas (letterbox)
                fh, fw = frame.shape[:2]
                scale = min(cw / fw, ch / fh)
                nw, nh = max(1, int(fw * scale)), max(1, int(fh * scale))
                if (nw, nh) != (fw, fh):
                    frame = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
                    if alpha is not None:
                        alpha = cv2.resize(alpha, (nw, nh), interpolation=cv2.INTER_AREA)
                x0 = (cw - nw) // 2
                y0 = (ch - nh) // 2
                if alpha is not None and alpha.shape[:2] == frame.shape[:2]:
                    bgr.paste_with_alpha(canvas, frame, alpha, x0, y0)
                else:
                    canvas[y0:y0 + nh, x0:x0 + nw] = frame
                any_video = True
        return canvas if any_video else None

    def _get_capture(self, path: str):
        """Return a cached, already-open VideoCapture for path (opening it once)."""
        cap = self._cap_cache.get(path)
        if cap is None or not cap.isOpened():
            cap = cv2.VideoCapture(path)
            self._cap_cache[path] = cap
        return cap

    def _release_captures(self):
        for cap in self._cap_cache.values():
            try:
                cap.release()
            except Exception:
                pass
        self._cap_cache.clear()
        self._frame_cache.clear()

    def _read_video_frame(self, path: str, t: float) -> Optional[np.ndarray]:
        try:
            cap = self._get_capture(path)
            if not cap.isOpened():
                return None
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            frame_no = int(t * fps)
            # Same frame as last time (preview ticks are faster than the video's frame rate): reuse it.
            cached = self._frame_cache.get(path)
            if cached is not None and cached[0] == frame_no:
                return cached[1]
            # Reuse one open capture. Moving forward by a few frames is far cheaper by reading through
            # them than by seeking, which has to restart decoding from a keyframe.
            cur = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
            if frame_no != cur:
                if 0 < frame_no - cur <= 6:
                    for _ in range(frame_no - cur):
                        cap.grab()
                else:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, frame_no)
            ok, frame = cap.read()
            if not ok:
                return None
            self._frame_cache[path] = (frame_no, frame)
            return frame
        except Exception:
            return None

    def _apply_clip_transforms(self, frame: np.ndarray, clip: Dict, preview_scale: float = 1.0,
                               info: Optional[Dict[str, float]] = None) -> np.ndarray:
        # Crop
        crop = clip.get("crop")
        if crop:
            x, y, w, h = crop
            fh, fw = frame.shape[:2]
            x, y = max(0, x), max(0, y)
            w, h = min(w, fw - x), min(h, fh - y)
            if w > 0 and h > 0:
                frame = frame[y:y + h, x:x + w]
        rot = int(clip.get("rotate", 0)) % 360
        # Low-res preview: shrink right after the crop (crop uses the original's pixel positions) so the
        # rotate, flip and effects below work on a small frame.
        if preview_scale < 1.0:
            fh, fw = frame.shape[:2]
            rw, rh = (fh, fw) if rot in (90, 270) else (fw, fh)
            d = min(self.width / max(1, rw), self.height / max(1, rh)) * preview_scale
            if d < 1.0:
                frame = cv2.resize(frame, (max(1, int(fw * d)), max(1, int(fh * d))), interpolation=cv2.INTER_AREA)
                if info is not None:
                    info["px"] = frame.shape[1] / float(fw)
        # Rotate
        if rot == 90:
            frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
        elif rot == 180:
            frame = cv2.rotate(frame, cv2.ROTATE_180)
        elif rot == 270:
            frame = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
        # Flip
        if clip.get("flip_h"):
            frame = cv2.flip(frame, 1)
        if clip.get("flip_v"):
            frame = cv2.flip(frame, 0)
        return frame

    # ------------------------------------------------------- playback
    def _play(self):
        if not self.tracks:
            return
        if self.is_playing:
            return
        self.play_stop.set()
        self.is_playing = True
        self.play_btn.configure(text="⏸ Pause")
        self.play_stop = threading.Event()
        self._seek_to = None
        self._tick_pending = False
        self.status_line.set("Playing…")

        state = {
            "origin_t": self.cursor_time,
            "origin_wall": time.monotonic(),
        }

        def worker():
            while not self.play_stop.is_set():
                seek = self._seek_to
                if seek is not None:
                    self._seek_to = None
                    state["origin_t"] = seek
                    state["origin_wall"] = time.monotonic()
                    self.cursor_time = seek

                elapsed = time.monotonic() - state["origin_wall"]
                t = state["origin_t"] + elapsed

                max_end = 0.0
                for tr in self.tracks:
                    for c in tr["clips"]:
                        dur = (c["out_point"] - c["in_point"]) / max(0.01, c.get("speed", 1.0))
                        max_end = max(max_end, c["start"] + dur)
                if t >= max_end and max_end > 0:
                    self.cursor_time = max_end
                    self.root.after(0, self._pause)
                    break

                if not self._scrubbing:
                    self.cursor_time = t

                if not self._tick_pending:  # skip frames rather than pile redraws up behind a slow one
                    self._tick_pending = True
                    self.root.after(0, self._play_tick_ui)
                time.sleep(1.0 / max(self.fps, 12.0))

        self.play_thread = threading.Thread(target=worker, daemon=True)
        self.play_thread.start()

    def _pause(self):
        """Pause at the current playhead (does not jump to start)."""
        self.play_btn.configure(text="▶ Play")
        self.play_stop.set()
        self.is_playing = False
        self._seek_to = None
        self._scrubbing = False
        self.status_line.set("Paused")
        self._render_preview()
        self._redraw_all()

    def _play_tick_ui(self):
        try:
            if not self.is_playing:
                return
            self.time_var.set(_fmt_time(self.cursor_time))
            if not self._scrubbing:
                self._render_preview()
                self._move_playheads()
            else:
                self._move_playheads()
        finally:
            self._tick_pending = False

    def _stop(self):
        """Stop playback and jump playhead to the start of the project."""
        self.play_btn.configure(text="▶ Play")
        self.play_stop.set()
        self.is_playing = False
        self._seek_to = None
        self._scrubbing = False
        self.cursor_time = 0.0
        self.time_var.set("00:00.000")
        self.status_line.set("Stopped")
        self._render_preview()
        self._redraw_all()

    # ------------------------------------------------------- new project / edit ops
    def _new_project(self):
        """Clear the current project and open settings for a fresh one."""
        if any(t["clips"] for t in self.tracks):
            from tkinter import messagebox
            if not messagebox.askyesno("New project", "Start a new project? The current one is cleared and Undo cannot bring it back. Your last auto-saved draft stays until you make a new edit.", parent=self.frame):
                return
        self._pause()
        self._release_captures()
        self.tracks.clear()
        self.active_track = 0
        self.cursor_time = 0.0
        self.sel_a = self.sel_b = None
        self.clipboard = None
        self.settings_locked = False
        self.view_start = 0.0
        self.view_duration = 30.0
        self.project_title = "Project 1"
        self.width = 1920
        self.height = 1080
        self.fps = 29.97
        self.time_var.set("00:00.000")
        self._rebuild_tracks()
        self._history.clear()
        self._future.clear()
        self.preview_label.config(image="", text="Drop videos or music here, or press + Add media")
        self.preview_photo = None
        self.status_line.set("New project. Add media to start.")

    def _has_selection(self):
        return self.sel_a is not None and self.sel_b is not None and abs(self.sel_a - self.sel_b) > 0.05

    def _selection_range(self):
        if not self._has_selection():
            return None
        return sorted((self.sel_a, self.sel_b))

    def _show_track_context_menu(self, index, event):
        previous, self.active_track = self.active_track, index
        if index != previous:
            self.sel_a = self.sel_b = None  # a highlight belongs to the track it was dragged on
        has_sel = self._has_selection()
        menu = tk.Menu(self.root, tearoff=False,
                       bg=theme.BG_PANEL, fg=theme.FG,
                       activebackground=theme.ACCENT, activeforeground=theme.FG)
        canvas = self.row_canvases[index]
        at = self._x_to_time(event.x, max(1, canvas.winfo_width()))
        clicked = self._hit_clip(index, at)
        if clicked is not None:
            self.sel_clip = clicked
            if self.fx_clip is not None and clicked.get("kind") == "video":
                self.fx_clip = clicked
                self._fx_build()
        if clicked is not None and clicked.get("kind") == "video":
            sub = tk.Menu(menu, tearoff=False, bg=theme.BG_PANEL, fg=theme.FG,
                          activebackground=theme.ACCENT, activeforeground=theme.FG_ON_ACCENT)
            for title, keys in FX_GROUPS:
                group = tk.Menu(sub, tearoff=False, bg=theme.BG_PANEL, fg=theme.FG,
                                activebackground=theme.ACCENT, activeforeground=theme.FG_ON_ACCENT)
                for key in keys:
                    group.add_command(label=FX[key][0], command=lambda k=key, c=clicked: self._add_effect(c, k))
                sub.add_cascade(label=title, menu=group)
            menu.add_cascade(label="Add effect", menu=sub)
            count = len(clicked.get("effects") or [])
            menu.add_command(label=f"Edit effects…" + (f" ({count})" if count else ""),
                             command=lambda c=clicked: self._fx_open(c))
            cut_menu = tk.Menu(menu, tearoff=False, bg=theme.BG_PANEL, fg=theme.FG,
                               activebackground=theme.ACCENT, activeforeground=theme.FG_ON_ACCENT)
            current = clicked.get("remove_bg")
            cut_menu.add_command(label=("● " if not current else "   ") + "Keep the background",
                                 command=lambda c=clicked: self._set_remove_bg(c, None))
            for label in bgr.MODEL_LABELS:
                key = bgr.MODEL_KEYS[label]
                cut_menu.add_command(label=("● " if current == key else "   ") + label,
                                     command=lambda c=clicked, k=key: self._set_remove_bg(c, k))
            menu.add_cascade(label="Remove background" + (" ✓" if current else ""), menu=cut_menu)
        else:
            menu.add_command(label="Add effect (right-click a video clip)", state="disabled")
        menu.add_separator()
        # Cut, Copy and Delete act on the highlighted range if you right-click inside it,
        # otherwise on the whole clip you right-clicked.
        in_range = has_sel and min(self.sel_a, self.sel_b) <= at <= max(self.sel_a, self.sel_b)
        target = None if in_range else clicked
        usable = "normal" if target is not None or has_sel else "disabled"
        menu.add_command(label="Cut", command=lambda: self._edit_cut(target), state=usable)
        menu.add_command(label="Copy", command=lambda: self._edit_copy(target), state=usable)
        menu.add_command(label="Paste", command=lambda: self._edit_paste(index, at),
                         state="normal" if self.clipboard else "disabled")
        menu.add_command(label="Delete", command=lambda: self._delete_target(target), state=usable)
        menu.add_separator()
        menu.add_command(label="Silence Selection", command=self._edit_silence,
                         state="normal" if has_sel else "disabled")
        menu.add_separator()
        menu.add_command(label="Split at Playhead", command=lambda: self._edit_split(index))
        menu.add_separator()
        menu.add_command(label="Delete Track", command=lambda: self._remove_track(index))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        self._redraw_all()

    def _key_target(self):
        """What Ctrl+X / Ctrl+C act on: a highlighted range first, else the clicked clip."""
        return None if self._has_selection() else self.sel_clip

    def _delete_target(self, clip):
        self._delete_clip(clip) if clip is not None else self._edit_delete()

    def _edit_copy(self, clip=None):
        """Copy one clip, or the highlighted range on the active track. True if it copied."""
        pieces, track = [], None
        where = self._clip_location(clip)
        rng = self._selection_range()
        if where:
            track = self.tracks[where[0]]
            pieces.append(self._copy_clip(clip))
        elif clip is None and rng and self.active_track < len(self.tracks):
            a, b = rng
            track = self.tracks[self.active_track]
            for c in sorted(track["clips"], key=lambda c: c["start"]):
                speed = max(0.05, float(c.get("speed", 1.0)))
                o0, o1 = max(a, c["start"]), min(b, c["start"] + self._clip_duration(c))
                if o1 <= o0:
                    continue
                piece = self._copy_clip(c)  # keeps effects, remove background and so on
                lo, hi = (o0 - c["start"]) * speed, (o1 - c["start"]) * speed
                if c.get("reverse"):
                    piece["in_point"], piece["out_point"] = c["out_point"] - hi, c["out_point"] - lo
                else:
                    piece["in_point"], piece["out_point"] = c["in_point"] + lo, c["in_point"] + hi
                piece["duration"] = piece["out_point"] - piece["in_point"]
                pieces.append(piece)
        if not pieces:
            self.status_line.set("Click a clip or highlight a range first")
            return False
        self.clipboard = {"pieces": pieces, "kind": track["kind"], "has_audio": track["has_audio"]}
        self.status_line.set("Copied")
        return True

    def _edit_cut(self, clip=None):
        if self._edit_copy(clip):
            self._delete_target(clip)
            self.status_line.set("Cut")

    def _edit_delete(self):
        """Remove the selected time range from clips on the active track (ripple left)."""
        rng = self._selection_range()
        if not rng or self.active_track >= len(self.tracks):
            return
        a, b = rng
        track = self.tracks[self.active_track]
        new_clips = []
        for clip in track["clips"]:
            speed = max(0.05, float(clip.get("speed", 1.0)))
            c0 = clip["start"]
            c1 = c0 + (clip["out_point"] - clip["in_point"]) / speed
            # no overlap
            if c1 <= a or c0 >= b:
                # shift left if entirely after the deleted range
                if c0 >= b:
                    nc = dict(clip)
                    nc["start"] = c0 - (b - a)
                    new_clips.append(nc)
                else:
                    new_clips.append(clip)
                continue
            # left remaining part
            if c0 < a:
                left = dict(clip)
                left["out_point"] = clip["in_point"] + (a - c0) * speed
                new_clips.append(left)
            # right remaining part
            if c1 > b:
                right = dict(clip)
                right["in_point"] = clip["in_point"] + (b - c0) * speed
                right["start"] = a
                new_clips.append(right)
        track["clips"] = new_clips
        self.sel_a = self.sel_b = None
        self.cursor_time = a
        self.time_var.set(_fmt_time(self.cursor_time))
        self.status_line.set("Deleted selection")
        self._prune_empty_tracks()
        self._rebuild_tracks()
        self._render_preview()

    def _edit_silence(self):
        """Silence selection: mute overlapping clip regions (mark as muted sub-clips)."""
        rng = self._selection_range()
        if not rng or self.active_track >= len(self.tracks):
            return
        a, b = rng
        track = self.tracks[self.active_track]
        new_clips = []
        for clip in track["clips"]:
            speed = max(0.05, float(clip.get("speed", 1.0)))
            c0 = clip["start"]
            c1 = c0 + (clip["out_point"] - clip["in_point"]) / speed
            if c1 <= a or c0 >= b:
                new_clips.append(clip)
                continue
            # left part (keeps original mute state)
            if c0 < a:
                left = dict(clip)
                left["out_point"] = clip["in_point"] + (a - c0) * speed
                new_clips.append(left)
            # middle = silenced
            mid = dict(clip)
            mid["in_point"] = clip["in_point"] + (max(a, c0) - c0) * speed
            mid["out_point"] = clip["in_point"] + (min(b, c1) - c0) * speed
            mid["start"] = max(a, c0)
            mid["muted"] = True
            mid["name"] = (clip.get("name", "Clip") + " (silence)")[:40]
            new_clips.append(mid)
            # right part
            if c1 > b:
                right = dict(clip)
                right["in_point"] = clip["in_point"] + (b - c0) * speed
                right["start"] = b
                new_clips.append(right)
        track["clips"] = new_clips
        self.sel_a = self.sel_b = None
        self.status_line.set("Silenced selection")
        self._rebuild_tracks()
        self._render_preview()

    def _edit_paste(self, index=None, t=None):
        """Paste at the given time (else the red line), sliding right past any clip in the way."""
        if not self.clipboard:
            self.status_line.set("Nothing to paste")
            return
        kind = self.clipboard["kind"]
        index = self.active_track if index is None else index
        if not (0 <= index < len(self.tracks)) or self.tracks[index]["kind"] != kind:
            index = self._new_track(kind)
        track = self.tracks[index]
        track["has_audio"] = track["has_audio"] or self.clipboard["has_audio"]
        pieces = [self._copy_clip(p) for p in self.clipboard["pieces"]]
        length = sum(self._clip_duration(p) for p in pieces)
        start = self.cursor_time if t is None else t
        for other in sorted(track["clips"], key=lambda c: c["start"]):
            end = other["start"] + self._clip_duration(other)
            if start < end and other["start"] < start + length:
                start = end
        for piece in pieces:
            piece["start"] = start
            start += self._clip_duration(piece)
            track["clips"].append(piece)
        self.sel_a = self.sel_b = None
        self.sel_clip = pieces[0]
        self.active_track = index
        self.view_duration = max(self.view_duration, start - self.view_start + 2)
        self.status_line.set("Pasted")
        self._rebuild_tracks()
        self._render_preview()

    def _show_paste_menu(self, event):
        """Right-click below the tracks, so there is a way to paste after cutting the last clip."""
        menu = tk.Menu(self.root, tearoff=False, bg=theme.BG_PANEL, fg=theme.FG,
                       activebackground=theme.ACCENT, activeforeground=theme.FG_ON_ACCENT)
        menu.add_command(label="Paste", command=lambda: self._edit_paste(len(self.tracks)),
                         state="normal" if self.clipboard else "disabled")
        menu.tk_popup(event.x_root, event.y_root)

    def _edit_split(self, index, t=None):
        if index >= len(self.tracks):
            return
        track = self.tracks[index]
        if t is None:
            t = self.cursor_time
        new_clips = []
        changed = False
        for clip in track["clips"]:
            speed = max(0.05, float(clip.get("speed", 1.0)))
            c0 = float(clip["start"])
            src_span = float(clip["out_point"] - clip["in_point"])
            c1 = c0 + src_span / speed
            if t <= c0 + 0.02 or t >= c1 - 0.02:
                new_clips.append(clip)
                continue
            # Exact abut: left ends at t, right starts at t (no gap/overlap)
            left = dict(clip)
            left["out_point"] = float(clip["in_point"]) + (t - c0) * speed
            right = dict(clip)
            right["in_point"] = float(left["out_point"])
            right["start"] = float(t)
            # Ensure no tiny floating gap between the two halves
            left_end = float(left["start"]) + (left["out_point"] - left["in_point"]) / speed
            right["start"] = left_end
            if clip.get("reverse"):  # plays backwards, so the first half is the end of the source
                edge = float(clip["out_point"]) - (t - c0) * speed
                left.update(in_point=edge, out_point=clip["out_point"])
                right.update(in_point=clip["in_point"], out_point=edge)
            new_clips.extend([left, right])
            changed = True
        if changed:
            track["clips"] = new_clips
            self.status_line.set(f"Split at {_fmt_time(t)}")
            self._rebuild_tracks()
            self._render_preview()
        else:
            self.status_line.set("Playhead is not inside a clip")

    def _edit_delete_clip_at_playhead(self, index):
        if index >= len(self.tracks):
            return
        track = self.tracks[index]
        t = self.cursor_time
        kept = []
        removed = False
        for clip in track["clips"]:
            speed = max(0.05, float(clip.get("speed", 1.0)))
            c0 = clip["start"]
            c1 = c0 + (clip["out_point"] - clip["in_point"]) / speed
            if c0 <= t <= c1 and not removed:
                removed = True
                continue
            kept.append(clip)
        track["clips"] = kept
        self.status_line.set("Deleted clip" if removed else "No clip under playhead")
        self._prune_empty_tracks()
        self._rebuild_tracks()
        self._render_preview()

    # ------------------------------------------------------- tools (sliders)
    def _active_clip(self) -> Optional[Tuple[int, int, Dict]]:
        """Return (track_idx, clip_idx, clip) for the active track’s first clip, or None."""
        where = self._clip_location(self.sel_clip)
        if where:
            return where[0], where[1], self.sel_clip
        if not self.tracks or self.active_track >= len(self.tracks):
            return None
        clips = self.tracks[self.active_track]["clips"]
        if not clips:
            self.status_line.warning("Select a track that has a clip.")
            return None
        # Prefer clip under playhead
        for i, c in enumerate(clips):
            dur = (c["out_point"] - c["in_point"]) / max(0.01, c.get("speed", 1.0))
            if c["start"] <= self.cursor_time <= c["start"] + dur:
                return self.active_track, i, c
        return self.active_track, 0, clips[0]

    def _single_slider(self, title, label, minimum, maximum, initial, suffix="", resolution=1):
        dialog = Sheet(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.configure(bg=theme.BG_PANEL)
        dialog.resizable(False, False)
        dialog.geometry("520x200")
        dialog.grab_set()

        card = theme.Frame(dialog)
        card.pack(fill="both", expand=True, padx=18, pady=16)
        theme.Title(card, title, 13).pack(anchor="w", pady=(0, 4))

        row = theme.Frame(card)
        row.pack(fill="x", pady=18)
        theme.Label(row, text=label, width=16).pack(side="left")
        value = tk.DoubleVar(value=initial)
        value_label = theme.Label(row, text="", muted=True, width=10, anchor="e")
        value_label.pack(side="right")
        scale = theme.Scale(row, from_=minimum, to=maximum, resolution=resolution,
                            orient="horizontal", variable=value, showvalue=0, length=300)
        scale.pack(side="left", fill="x", expand=True, padx=8)

        def update(_=None):
            cur = value.get()
            if resolution >= 1:
                value_label.config(text=f"{int(round(cur))}{suffix}")
            else:
                value_label.config(text=f"{cur:.2f}{suffix}")
        scale.configure(command=update)
        update()

        result = [None]

        def accept():
            result[0] = int(round(value.get())) if resolution >= 1 else value.get()
            dialog.destroy()

        btns = theme.Frame(card)
        btns.pack(fill="x", pady=(8, 0))
        theme.Button(btns, "Cancel", dialog.destroy).pack(side="right", padx=3)
        theme.Button(btns, "Apply", accept, kind="primary").pack(side="right", padx=3)
        dialog.bind("<Escape>", lambda e: dialog.destroy())
        self.root.wait_window(dialog)
        return result[0]

    def _tool_mute(self):
        info = self._active_clip()
        if not info:
            return
        _, _, clip = info
        clip["muted"] = not clip.get("muted", False)
        self.status_line.set("Muted" if clip["muted"] else "Unmuted")
        self._rebuild_tracks()
        self._render_preview()

    def _tool_reverse(self):
        info = self._active_clip()
        if not info:
            return
        _, _, clip = info
        clip["reverse"] = not clip.get("reverse", False)
        self.status_line.set("Reversed" if clip["reverse"] else "Forward")
        self._rebuild_tracks()
        self._render_preview()

    def _tool_rotate(self):
        info = self._active_clip()
        if not info:
            return
        _, _, clip = info
        if clip.get("kind") != "video":
            self.status_line.warning("Rotate works on video clips.")
            return
        angle = self._single_slider("Rotate", "Angle", 0, 270, int(clip.get("rotate", 0)), suffix="°", resolution=90)
        if angle is None:
            return
        # Snap to 0/90/180/270
        angle = int(round(angle / 90.0) * 90) % 360
        clip["rotate"] = angle
        self.status_line.set(f"Rotated {angle}°")
        self._render_preview()
        self._redraw_all()

    def _tool_flip(self, axis: str):
        info = self._active_clip()
        if not info:
            return
        _, _, clip = info
        if clip.get("kind") != "video":
            self.status_line.warning("Flip works on video clips.")
            return
        key = "flip_h" if axis == "h" else "flip_v"
        clip[key] = not clip.get(key, False)
        self.status_line.set(f"{'Flipped' if clip[key] else 'Un-flipped'} {'horizontal' if axis == 'h' else 'vertical'}")
        self._render_preview()

    def _tool_speed(self):
        info = self._active_clip()
        if not info:
            return
        _, _, clip = info
        speed = self._single_slider("Speed", "Speed", 0.25, 4.0, float(clip.get("speed", 1.0)), suffix="×", resolution=0.05)
        if speed is None:
            return
        clip["speed"] = max(0.05, float(speed))
        self.status_line.set(f"Speed ×{clip['speed']:.2g}")
        self._rebuild_tracks()
        self._render_preview()

    def _tool_crop(self):
        info = self._active_clip()
        if not info:
            return
        ti, ci, clip = info
        if clip.get("kind") != "video":
            self.status_line.warning("Crop works on video clips.")
            return
        # Load one frame to know source size
        frame = self._read_video_frame(clip["path"], clip["in_point"])
        if frame is None:
            self.status_line.error("Could not read a frame for cropping.")
            return
        fh, fw = frame.shape[:2]
        # Slider dialog for left/top/right/bottom margins (easier than free rect)
        dialog = Sheet(self.root)
        dialog.title("Crop Video")
        dialog.transient(self.root)
        dialog.configure(bg=theme.BG_PANEL)
        dialog.resizable(False, False)
        dialog.geometry("560x340")
        dialog.grab_set()

        card = theme.Frame(dialog)
        card.pack(fill="both", expand=True, padx=18, pady=14)
        theme.Title(card, "Crop Video", 13).pack(anchor="w", pady=(0, 8))
        theme.Label(card, text=f"Source size: {fw} × {fh} px", muted=True).pack(anchor="w")

        vars_ = {}
        for key, label, maximum, init in [
            ("left", "Left", fw - 1, 0),
            ("top", "Top", fh - 1, 0),
            ("right", "Right", fw - 1, 0),
            ("bottom", "Bottom", fh - 1, 0),
        ]:
            row = theme.Frame(card)
            row.pack(fill="x", pady=6)
            theme.Label(row, text=label, width=10).pack(side="left")
            v = tk.IntVar(value=init)
            vars_[key] = v
            val_lbl = theme.Label(row, text="0 px", muted=True, width=8, anchor="e")
            val_lbl.pack(side="right")
            sc = theme.Scale(row, from_=0, to=maximum, resolution=1, orient="horizontal",
                             variable=v, showvalue=0, length=320)
            sc.pack(side="left", fill="x", expand=True, padx=6)

            def make_upd(lbl, var):
                def upd(_=None):
                    lbl.config(text=f"{int(var.get())} px")
                return upd
            sc.configure(command=make_upd(val_lbl, v))
            make_upd(val_lbl, v)()

        result = [None]

        def accept():
            left = int(vars_["left"].get())
            top = int(vars_["top"].get())
            right = int(vars_["right"].get())
            bottom = int(vars_["bottom"].get())
            w = max(1, fw - left - right)
            h = max(1, fh - top - bottom)
            result[0] = (left, top, w, h)
            dialog.destroy()

        def reset():
            result[0] = None
            clip["crop"] = None
            dialog.destroy()
            self._render_preview()
            self.status_line.set("Crop cleared")

        btns = theme.Frame(card)
        btns.pack(fill="x", pady=(14, 0))
        theme.Button(btns, "Clear Crop", reset).pack(side="left", padx=3)
        theme.Button(btns, "Cancel", dialog.destroy).pack(side="right", padx=3)
        theme.Button(btns, "Apply", accept, kind="primary").pack(side="right", padx=3)
        self.root.wait_window(dialog)

        if result[0] is not None:
            clip["crop"] = result[0]
            self.status_line.set(f"Crop set to {result[0][2]}×{result[0][3]}")
            self._render_preview()

    # ------------------------------------------------------- export (in-window)
    def _export_dialog(self):
        if not self.tracks or not any(t["clips"] for t in self.tracks):
            self.status_line.warning("Add at least one clip before saving.")
            return

        # Remove any existing overlay
        if getattr(self, "_settings_overlay", None) is not None:
            try:
                self._settings_overlay.destroy()
            except Exception:
                pass
            self._settings_overlay = None

        overlay = theme.Frame(self.frame, bg="#000000")
        overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._settings_overlay = overlay

        card = theme.Frame(overlay, bg=theme.BG_PANEL, highlightthickness=1,
                        highlightbackground=theme.BORDER)
        card.place(relx=0.5, rely=0.5, anchor="center", width=560, height=420)

        inner = theme.Frame(card, bg=theme.BG_PANEL)
        inner.pack(fill="both", expand=True, padx=22, pady=18)

        title_lbl = theme.Title(inner, "Save Video", 14)
        title_lbl.pack(anchor="w", pady=(0, 14))

        # -------------------------------------------------- settings form
        form = theme.Frame(inner, bg=theme.BG_PANEL)
        form.pack(fill="both", expand=True)

        # File name
        row = theme.Frame(form, bg=theme.BG_PANEL)
        row.pack(fill="x", pady=4)
        theme.Label(row, text="File name", width=12).pack(side="left")
        name_var = tk.StringVar(value=self.project_title.replace(" ", "_") or "export")
        theme.Entry(row, textvariable=name_var).pack(side="left", fill="x", expand=True, padx=4)

        # Save folder
        row = theme.Frame(form, bg=theme.BG_PANEL)
        row.pack(fill="x", pady=4)
        theme.Label(row, text="Save to", width=12).pack(side="left")
        folder_var = tk.StringVar(value=remembered(EXPORT_DIR))
        theme.Entry(row, textvariable=folder_var).pack(side="left", fill="x", expand=True, padx=4)

        def browse_folder():
            d = filedialog.askdirectory(initialdir=folder_var.get() or EXPORT_DIR)
            if d:
                folder_var.set(d)

        theme.Button(row, "Browse…", browse_folder, size=9).pack(side="left", padx=2)

        # Format
        row = theme.Frame(form, bg=theme.BG_PANEL)
        row.pack(fill="x", pady=6)
        theme.Label(row, text="Format", width=12).pack(side="left")
        fmt_var = tk.StringVar(value="mp4")
        for f in ("mp4", "mkv", "mov", "webm"):
            theme.Radiobutton(
                row, text=f, variable=fmt_var, value=f,
                bg=theme.BG_PANEL, fg=theme.FG, selectcolor=theme.BG_HOVER,
                activebackground=theme.BG_PANEL, activeforeground=theme.FG,
                highlightthickness=0,
            ).pack(side="left", padx=6)

        # Quality 1 (low) → 100 (high); mapped to ffmpeg CRF internally
        row = theme.Frame(form, bg=theme.BG_PANEL)
        row.pack(fill="x", pady=8)
        theme.Label(row, text="Quality", width=12).pack(side="left")
        qual_var = tk.IntVar(value=90)  # default: very high, much smaller than 100
        qual_lbl = theme.Label(row, text="90 (high)", muted=True, width=12)
        qual_lbl.pack(side="right")
        sc = theme.Scale(
            row, from_=1, to=100, resolution=1, orient="horizontal",
            variable=qual_var, showvalue=0, length=260,
        )
        sc.pack(side="left", fill="x", expand=True, padx=6)

        def upd_q(_=None):
            v = int(qual_var.get())
            if v >= 75:
                label = "high"
            elif v >= 40:
                label = "medium"
            else:
                label = "low"
            qual_lbl.config(text=f"{v} ({label})")
        sc.configure(command=upd_q)
        upd_q()

        # Speed preset
        row = theme.Frame(form, bg=theme.BG_PANEL)
        row.pack(fill="x", pady=4)
        theme.Label(row, text="Encode speed", width=12).pack(side="left")
        preset_var = tk.StringVar(value="slower")
        preset_menu = ttk.Combobox(
            row, textvariable=preset_var, state="readonly", width=12,
            values=["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower"],
        )
        preset_menu.pack(side="left", padx=4)

        # Include audio
        audio_var = tk.BooleanVar(value=True)
        theme.Checkbutton(
            form, text="Include audio", variable=audio_var,
            bg=theme.BG_PANEL, fg=theme.FG, selectcolor=theme.BG_HOVER,
            activebackground=theme.BG_PANEL, activeforeground=theme.FG,
            highlightthickness=0,
        ).pack(anchor="w", pady=8)

        btns = theme.Frame(form, bg=theme.BG_PANEL)
        btns.pack(fill="x", pady=(16, 0))

        # -------------------------------------------------- progress view
        # Hidden until Save is clicked. While visible there is no Cancel/Close
        # button until the export finishes, so the window can't be left mid-save.
        progress = theme.Frame(inner, bg=theme.BG_PANEL)

        status_lbl = theme.Label(progress, text="Preparing…", size=11)
        status_lbl.pack(anchor="w", pady=(24, 10))

        prog_row = theme.Frame(progress, bg=theme.BG_PANEL)
        prog_row.pack(fill="x")
        bar = theme.Progressbar(prog_row, length=100, maximum=100, value=0)
        bar.pack(side="left", fill="x", expand=True)
        pct_var = tk.StringVar(value="0%")
        theme.Label(prog_row, textvariable=pct_var, bold=True, width=5).pack(side="left", padx=(10, 0))

        theme.Label(
            progress, muted=True, size=9,
            text="Keep this window open — it will unlock automatically when saving finishes.",
        ).pack(anchor="w", pady=(12, 0))

        done_btns = theme.Frame(progress, bg=theme.BG_PANEL)
        done_btns.pack(fill="x", pady=(20, 0))

        stop_btn = theme.Button(done_btns, "Stop", self.stop_export, kind="danger")
        stop_btn.pack(side="right")

        def close_overlay():
            try:
                overlay.destroy()
            except Exception:
                pass
            self._settings_overlay = None

        def on_progress(fraction: float, message: str):
            pct = max(0, min(100, int(round(fraction * 100))))
            try:
                bar["value"] = pct
                pct_var.set(f"{pct}%")
                status_lbl.config(text=message)
            except Exception:
                pass

        def on_done(ok: bool, message: str):
            if stop_btn.winfo_exists():
                stop_btn.pack_forget()
            if ok:
                bar["value"] = 100
                pct_var.set("100%")
            status_lbl.config(text=message)
            close_btn = theme.Button(done_btns, "Close", close_overlay, kind="primary")
            close_btn.pack(side="right")
            if ok:
                _send_button(
                    done_btns, lambda: getattr(self, "last_export", None),
                    text="Send to…").pack(side="right", padx=(0, 8))

        def do_export():
            folder = folder_var.get().strip() or EXPORT_DIR
            remember(EXPORT_DIR, folder)
            base = name_var.get().strip() or "export"
            # strip extension if user typed one
            base = os.path.splitext(base)[0]
            container = fmt_var.get()
            out_path = _unique_path(os.path.join(folder, f"{base}.{container}"))
            # Map 1–100 (low→high) quality to ffmpeg CRF 51→0
            q = max(1, min(100, int(qual_var.get())))
            crf = int(round((100 - q) / 99.0 * 51))

            # Swap the form out for the progress view and lock the window
            # (no Cancel/Close available) until the export finishes.
            title_lbl.config(text="Saving Video…")
            form.pack_forget()
            progress.pack(fill="both", expand=True)

            self._run_export(
                container,
                crf,
                preset_var.get(),
                audio_var.get(),
                out_path=out_path,
                progress_cb=on_progress,
                done_cb=on_done,
            )

        theme.Button(btns, "Cancel", close_overlay).pack(side="right", padx=3)
        theme.Button(btns, "Save", do_export, kind="primary").pack(side="right", padx=3)

    def _run_export(self, container: str, crf: int, preset: str, include_audio: bool,
                     out_path: str = None, progress_cb=None, done_cb=None):
        def report(fraction, message):
            def apply():
                self.status_line.set(message)
                if progress_cb is not None:
                    progress_cb(fraction, message)
            self.root.after(0, apply)

        def finish(ok, message):
            def apply():
                self.status_line.set(message)
                if done_cb is not None:
                    done_cb(ok, message)
            self.root.after(0, apply)

        cancel = self._export_cancel = threading.Event()
        report(0.0, "Preparing…")
        self.root.update_idletasks()

        def worker():
            try:
                if out_path:
                    final_path = out_path
                    os.makedirs(os.path.dirname(final_path) or ".", exist_ok=True)
                else:
                    os.makedirs(EXPORT_DIR, exist_ok=True)
                    out_name = f"{self.project_title}.{container}".replace(" ", "_")
                    final_path = _unique_path(os.path.join(EXPORT_DIR, out_name))
                out_path_local = final_path
                # Compute total duration
                max_end = 0.0
                for tr in self.tracks:
                    for c in tr["clips"]:
                        dur = (c["out_point"] - c["in_point"]) / max(0.01, c.get("speed", 1.0))
                        max_end = max(max_end, c["start"] + dur)
                if max_end <= 0:
                    raise RuntimeError("Project has zero duration")
                cut_models = {c["remove_bg"] for tr in self.tracks for c in tr["clips"] if c.get("remove_bg")}
                if cut_models:
                    if not bgr.available():
                        raise RuntimeError(bgr.MISSING_MESSAGE)
                    report(0.0, "Loading the AI model (the first time it is downloaded)…")
                    for model in cut_models:
                        bgr.sessions.get(model)

                # Render frame-by-frame to a temporary image sequence, then encode.
                # For a more production-ready version this would use a pipe, but
                # writing a short sequence is reliable and simple.
                os.makedirs(EXPORT_DIR, exist_ok=True)
                tmp_dir = tempfile.mkdtemp(prefix="._frames_", dir=EXPORT_DIR)  # one folder per job
                os.makedirs(tmp_dir, exist_ok=True)
                for f in os.listdir(tmp_dir):
                    try:
                        os.remove(os.path.join(tmp_dir, f))
                    except Exception:
                        pass

                total_frames = int(max_end * self.fps) + 1

                # Phase 1 (0% - 65%): compose + write each frame to disk.
                for i in range(total_frames):
                    if cancel.is_set():
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                        raise RuntimeError("Stopped")
                    t = i / self.fps
                    frame = self._compose_frame(t)
                    if frame is None:
                        frame = np.zeros((self.height, self.width, 3), dtype=np.uint8)
                        frame[:, :] = self.bg_color[::-1]
                    fp = os.path.join(tmp_dir, f"frame_{i:06d}.png")
                    cv2.imwrite(fp, frame)
                    if i % 5 == 0 or i == total_frames - 1:
                        frac = 0.65 * ((i + 1) / total_frames)
                        report(frac, f"Rendering frame {i + 1}/{total_frames}…")

                ffmpeg = _ffmpeg()
                pattern = os.path.join(tmp_dir, "frame_%06d.png")

                used_gpu = False
                device_args = []
                gpu_vf_parts = []
                # webm requires a VP8/VP9 (or AV1) video codec — libx264 cannot
                # mux into a webm container and ffmpeg will refuse the file.
                # (No AMD hardware VP9 encoder exists on AMF or VAAPI, so
                # webm exports always stay on the CPU encoder.)
                if container == "webm":
                    vcodec = "libvpx-vp9"
                    vcodec_extra = ["-b:v", "0", "-crf", str(crf)]
                else:
                    encode_args, used_gpu = gpu_video.video_encode_args(ffmpeg, crf, preset=preset, want="h264")
                    vcodec = encode_args[1]  # "-c:v", <codec> is encode_args[0:2]
                    if used_gpu:
                        device_args = gpu_video.hw_device_args(ffmpeg, want="h264")
                        gpu_vf_parts = gpu_video.upload_filter_parts(ffmpeg, want="h264")

                # Build input list first, THEN codec/map/output options.
                # (Putting -c:v/-crf/-pix_fmt before a later -i makes ffmpeg
                # treat them as options for that next input, which breaks
                # decoding of the audio file and made every export with
                # audio fail immediately.)
                cmd = [ffmpeg, "-y"] + device_args + ["-progress", "pipe:1", "-nostats", "-framerate", str(self.fps), "-i", pattern]

                # Attach first non-muted clip that has audio (video or audio track)
                audio_added = False
                if include_audio:
                    for tr in self.tracks:
                        if tr.get("muted"):
                            continue
                        for c in tr["clips"]:
                            if c.get("muted"):
                                continue
                            cmd += ["-i", c["path"]]
                            audio_added = True
                            break
                        if audio_added:
                            break

                cmd += ["-map", "0:v:0"]
                if audio_added:
                    cmd += ["-map", "1:a:0?"]

                def _finish_cmd(force_cpu):
                    full = list(cmd)
                    if container != "webm" and force_cpu:
                        # Forced CPU retry: the exact libx264 flags this app
                        # always used, bypassing the GPU encoder entirely.
                        args = ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p"]
                    elif container == "webm":
                        args = ["-c:v", vcodec, *vcodec_extra, "-pix_fmt", "yuv420p"]
                    else:
                        args = list(encode_args)
                    if not force_cpu and gpu_vf_parts:
                        full += ["-vf", ",".join(gpu_vf_parts)]
                    full += args
                    if audio_added:
                        full += ["-c:a", "aac" if container != "webm" else "libopus", "-b:a", "192k", "-shortest"]
                    full.append(out_path_local)
                    return full

                # Phase 2 (65% - 100%): run ffmpeg and parse its own progress
                # output (frame=N lines) to track encode progress precisely.
                report(0.65, "Encoding video…")

                def _run_export(export_cmd):
                    proc = subprocess.Popen(
                        export_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, bufsize=1, creationflags=_no_window(),
                    )
                    self._export_proc = proc
                    if cancel.is_set():
                        proc.kill()
                    tail_lines = []
                    encoded_frame = 0
                    for line in proc.stdout:
                        tail_lines.append(line)
                        if len(tail_lines) > 40:
                            tail_lines.pop(0)
                        line = line.strip()
                        if line.startswith("frame="):
                            try:
                                encoded_frame = int(line.split("=", 1)[1].strip())
                                frac = 0.65 + 0.35 * min(1.0, encoded_frame / max(1, total_frames))
                                report(frac, f"Encoding frame {encoded_frame}/{total_frames}…")
                            except ValueError:
                                pass
                    proc.wait()
                    return proc.returncode, "".join(tail_lines)[-600:]

                returncode, tail = _run_export(_finish_cmd(False))
                if returncode != 0 and used_gpu and not cancel.is_set():
                    # AMF can be compiled into ffmpeg but still get rejected
                    # at run time (driver issue, wrong adapter, etc). Retry
                    # once with the CPU encoder before giving up.
                    report(0.65, "GPU encode failed, retrying on CPU…")
                    returncode, tail = _run_export(_finish_cmd(True))

                # Cleanup frames
                for f in os.listdir(tmp_dir):
                    try:
                        os.remove(os.path.join(tmp_dir, f))
                    except Exception:
                        pass
                try:
                    os.rmdir(tmp_dir)
                except Exception:
                    pass

                if cancel.is_set():
                    if os.path.exists(out_path_local):
                        os.remove(out_path_local)  # half-written new file
                    raise RuntimeError("Stopped")
                if returncode != 0:
                    raise RuntimeError(tail or "ffmpeg failed")

                self.last_export = out_path_local
                finish(True, f"Saved → {out_path_local}")
            except Exception as e:
                finish(False, "Export stopped." if cancel.is_set() else f"Export failed: {e}")

        self._export_thread = threading.Thread(target=worker, daemon=True)
        self._export_thread.start()

    # ------------------------------------------------------- cleanup
    def cleanup(self):
        self._unbind_own()
        if self._draft_after:  # an edit is still waiting to be saved
            self.root.after_cancel(self._draft_after)
            self._save_draft()
        # Stop the export first and wait for it: it reads the same video files as the preview,
        # so nothing else may touch them (not even a preview redraw) until it has finished.
        self.stop_export()
        worker = getattr(self, "_export_thread", None)
        if worker is not None and worker.is_alive():
            # Keep the screen running while waiting: the worker hands its updates to the
            # screen's thread, so a plain wait here would block both.
            end = time.time() + 15
            while worker.is_alive() and time.time() < end:
                try:
                    self.root.update()
                except Exception:
                    pass
                worker.join(timeout=0.02)
        self._stop()
        self._release_captures()

    def _bind_own(self, seq, func):
        # The root is this editor's toplevel, not the application-wide "all" tag.
        # Keep each ID so cleanup cannot remove any Hub or other app binding.
        fid = self.root.bind(seq, func, add="+")
        self._own_binds.append((seq, fid))
        return fid

    def stop_export(self):
        cancel = getattr(self, "_export_cancel", None)
        if cancel:
            cancel.set()
        proc = getattr(self, "_export_proc", None)
        if proc and proc.poll() is None:
            proc.kill()

    def _unbind_own(self, event=None):
        """Remove only this editor's root bindings, even after repeated cleanup."""
        if event is not None and event.widget is not self.frame:
            return
        for seq, fid in self._own_binds:
            try:
                self.root.unbind(seq, fid)
            except tk.TclError:
                pass
        self._own_binds.clear()



def _send_list(value):
    if not value:
        return []
    if isinstance(value, str):
        value = [value]
    return [p for p in value if os.path.isfile(p)]


def _send_button(parent, get_paths, text="Send to…"):
    button = aio_djinn.send_button(parent, lambda: _send_list(get_paths()))
    button.config(text=text)
    return button


def build(parent, root):
    editor = VideoEditor(parent, root)
    editor.frame.receive_paths = lambda paths: root.after(500, lambda: [editor._import_media(p) for p in paths])
    return editor.frame, editor.cleanup


def receive(page, paths):
    accepted = ('.mp4', '.avi', '.mov', '.mkv', '.webm', '.flv', '.wmv', '.m4v', '.ts', '.mts', '.mpg', '.mpeg', '.wav', '.mp3', '.flac', '.ogg', '.m4a', '.aac', '.wma')
    good = [p for p in paths if os.path.isfile(p) and p.lower().endswith(accepted)]
    if len(good) < len(paths):
        from tkinter import messagebox
        messagebox.showinfo("Not added", "Some files are not a type this app opens.", parent=page)
    if good:
        page.receive_paths(good)
