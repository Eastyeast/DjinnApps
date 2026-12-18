"""Image Editor - one toolbar, a big picture, nothing else in the way.

Layers are listed down the right side, top layer first. Layer images are never edited in place (every
change makes a new image), so undo snapshots are cheap.
"""

from __future__ import annotations

import importlib.util
import io
import json
import math
import os
import tempfile
import threading
import time
import uuid
import weakref
import zipfile
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageGrab, ImageOps, ImageTk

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


_aio_bgremove = _bundled('aio_bgremove', '"""Shared background removal for the Background Remover, GIF Maker, Video Trimmer and Video Editor.\n\nOne place that knows how to load the AI model once, cut the background out of a\nsingle frame, and turn a whole video or GIF into a result with no background.\n\nBackgrounds: "Transparent" keeps see-through pixels (GIF for GIFs, WebM for\nvideos, since MP4 can\'t be see-through); the colours fill the gap instead.\n"""\nimport os\nimport subprocess\nimport tempfile\nimport threading\n\nfrom aio_paths import FILES_ROOT\n\nBG_REMOVER_ROOT = os.path.join(str(FILES_ROOT), "Background_remover")\nMODEL_CACHE_DIR = os.path.join(BG_REMOVER_ROOT, "rembg")\n\nMODEL_LABELS = ["General (u2net)", "General - Fast (u2netp)", "People (u2net_human_seg)"]\nMODEL_KEYS = {\n    "General (u2net)": "u2net",\n    "General - Fast (u2netp)": "u2netp",\n    "People (u2net_human_seg)": "u2net_human_seg",\n}\n# Colours are RGB. None means see-through.\nBACKGROUNDS = {\n    "Transparent": None,\n    "Black": (0, 0, 0),\n    "White": (255, 255, 255),\n    "Green screen": (0, 177, 64),\n}\nBACKGROUND_LABELS = list(BACKGROUNDS)\n\n_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)\n\n\ndef available():\n    """True when the rembg package is installed."""\n    import importlib.util\n    return importlib.util.find_spec("rembg") is not None\n\n\nMISSING_MESSAGE = "Background removal needs the rembg package. Install it with: pip install rembg"\n\n\n# ---------------------------------------------------------------------------\n# The AI model: one session per model, kept for the life of the program.\n# ---------------------------------------------------------------------------\nclass _SessionCache:\n    """Creates and caches one rembg session per model, so hundreds of frames don\'t\n    reload the model each time. Prefers a GPU provider when one is installed\n    (DirectML on Windows, ROCm / MIGraphX on Linux) and falls back to the CPU."""\n\n    def __init__(self):\n        self._cache = {}\n        self._lock = threading.Lock()\n\n    @staticmethod\n    def _providers():\n        try:\n            import onnxruntime as ort\n            available_ = ort.get_available_providers()\n        except Exception:\n            return None\n        for name in ("DmlExecutionProvider", "MIGraphXExecutionProvider", "ROCMExecutionProvider"):\n            if name in available_:\n                return [name, "CPUExecutionProvider"]\n        return None\n\n    def ready(self, model_key):\n        return model_key in self._cache\n\n    def get(self, model_key):\n        with self._lock:\n            if model_key in self._cache:\n                return self._cache[model_key]\n            os.makedirs(MODEL_CACHE_DIR, exist_ok=True)\n            os.environ["U2NET_HOME"] = MODEL_CACHE_DIR\n            try:\n                from rembg import new_session\n            except SystemExit:  # rembg quits, instead of raising, when onnxruntime is missing\n                raise RuntimeError("Background removal needs onnxruntime. "\n                                   "Install it with: pip install onnxruntime") from None\n            providers = self._providers()\n            try:\n                session = new_session(model_key, providers=providers) if providers else new_session(model_key)\n            except Exception:\n                session = new_session(model_key, providers=["CPUExecutionProvider"])\n            self._cache[model_key] = session\n            return session\n\n\nsessions = _SessionCache()\n\n\ndef is_loaded(model_key):\n    return sessions.ready(model_key)\n\n\ndef warm_up(model_key, done=None):\n    """Load (and, the first time, download) the model on a background thread, so a\n    window doesn\'t freeze while that happens. done(error_or_None) runs on that thread."""\n    def work():\n        error = None\n        try:\n            sessions.get(model_key)\n        except Exception as exc:  # noqa: BLE001\n            error = exc\n        if done:\n            done(error)\n    threading.Thread(target=work, daemon=True).start()\n\n\n# ---------------------------------------------------------------------------\n# One frame\n# ---------------------------------------------------------------------------\ndef alpha_of(rgb_image, model_key):\n    """The cut-out mask of a PIL image: an \'L\' image, 255 = keep, 0 = background."""\n    from rembg import remove\n    return remove(rgb_image.convert("RGB"), session=sessions.get(model_key), only_mask=True)\n\n\ndef remove_pil(image, model_key, background=None):\n    """A PIL image with the background gone: RGBA when background is None, else RGB\n    filled with that colour."""\n    from PIL import Image\n    rgb = image.convert("RGB")\n    mask = alpha_of(rgb, model_key)\n    if background is None:\n        out = rgb.convert("RGBA")\n        out.putalpha(mask)\n        return out\n    fill = Image.new("RGB", rgb.size, tuple(background))\n    return Image.composite(rgb, fill, mask)\n\n\ndef alpha_of_bgr(frame_bgr, model_key):\n    """The mask of an OpenCV (BGR) frame as a uint8 array (H x W), 255 = keep."""\n    import cv2\n    import numpy as np\n    from PIL import Image\n    mask = alpha_of(Image.fromarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)), model_key)\n    return np.asarray(mask, dtype=np.uint8)\n\n\ndef paste_with_alpha(canvas_bgr, frame_bgr, alpha, x0, y0):\n    """Blend frame_bgr onto canvas_bgr at (x0, y0), more of the frame where alpha is high."""\n    import numpy as np\n    h, w = frame_bgr.shape[:2]\n    region = canvas_bgr[y0:y0 + h, x0:x0 + w]\n    a = (alpha.astype(np.float32) / 255.0)[:, :, None]\n    region[:] = (frame_bgr * a + region * (1.0 - a)).astype(np.uint8)\n\n\n# ---------------------------------------------------------------------------\n# A whole video\n# ---------------------------------------------------------------------------\ndef video_extension(background):\n    return ".webm" if background is None else ".mp4"\n\n\ndef _ffmpeg():\n    pass\n    return ffmpeg_locate.get_ffmpeg()\n\n\ndef remove_video(src, out, model_key, background, progress=None, cancel=None,\n                 start=0.0, end=None, keep_audio=True):\n    """Remove the background from src (from `start` to `end` seconds) and save it to out.\n\n    The extension of `out` should come from video_extension(background): MP4 with the\n    colour filled in, or a WebM with see-through pixels. Frames are cut out one at a\n    time and streamed to FFmpeg, and the original audio is attached. Returns out, or\n    None if cancel() said to stop (the half-made file is deleted)."""\n    import cv2\n    import numpy as np\n\n    cap = cv2.VideoCapture(src)\n    if not cap.isOpened():\n        raise RuntimeError("Could not open the video.")\n    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0\n    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))\n    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))\n    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))\n    first = max(0, int(round(start * fps)))\n    last = total if end is None else min(total, int(round(end * fps)))\n    count = max(1, last - first)\n    if first:\n        cap.set(cv2.CAP_PROP_POS_FRAMES, first)\n    even_w, even_h = width // 2 * 2, height // 2 * 2  # the encoders want even sizes\n\n    ffmpeg = _ffmpeg()\n    cmd = [ffmpeg, "-y", "-f", "rawvideo", "-pix_fmt", "rgba" if background is None else "bgr24",\n           "-s", f"{even_w}x{even_h}", "-r", f"{fps:.6f}", "-i", "-"]\n    with_audio = keep_audio\n    if with_audio:\n        cmd += ["-ss", f"{start:.3f}"]\n        if end is not None:\n            cmd += ["-t", f"{max(0.0, end - start):.3f}"]\n        cmd += ["-i", src]\n    cmd += ["-map", "0:v:0"] + (["-map", "1:a:0?"] if with_audio else [])\n    if background is None:\n        cmd += ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "30",\n                "-auto-alt-ref", "0"]\n        audio_codec = "libopus"\n    else:\n        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]\n        audio_codec = "aac"\n    if with_audio:\n        cmd += ["-c:a", audio_codec, "-b:a", "192k", "-shortest"]\n    cmd.append(out)\n\n    log = tempfile.TemporaryFile()\n    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,\n                            creationflags=_NO_WINDOW)\n    stopped = False\n    failed = None\n    done = 0\n    try:\n        for _ in range(count):\n            if cancel and cancel():\n                stopped = True\n                break\n            ok, frame = cap.read()\n            if not ok:\n                break\n            frame = frame[:even_h, :even_w]\n            alpha = alpha_of_bgr(frame, model_key)\n            if background is None:\n                rgba = cv2.cvtColor(frame, cv2.COLOR_BGR2RGBA)\n                rgba[:, :, 3] = alpha\n                data = rgba\n            else:\n                bgr_fill = np.array(background[::-1], dtype=np.float32)\n                a = (alpha.astype(np.float32) / 255.0)[:, :, None]\n                data = (frame * a + bgr_fill * (1.0 - a)).astype(np.uint8)\n            try:\n                proc.stdin.write(np.ascontiguousarray(data).tobytes())\n            except (BrokenPipeError, OSError):\n                failed = True  # FFmpeg quit early; its log says why\n                break\n            done += 1\n            if progress:\n                progress(done, count)\n    finally:\n        cap.release()\n        try:\n            proc.stdin.close()\n        except OSError:\n            pass\n        if stopped:\n            proc.kill()\n        proc.wait()\n    if stopped:\n        log.close()\n        if os.path.exists(out):\n            os.remove(out)\n        return None\n    if proc.returncode or failed:\n        log.seek(0)\n        tail = log.read().decode("utf-8", "ignore").strip().splitlines()[-3:]\n        log.close()\n        raise RuntimeError(" ".join(tail) or "FFmpeg could not save the video.")\n    log.close()\n    return out\n\n\n# ---------------------------------------------------------------------------\n# A GIF\n# ---------------------------------------------------------------------------\ndef rgba_to_gif_frame(rgba, colors=255):\n    """An RGBA frame as a palette image whose see-through pixels use palette slot 255."""\n    from PIL import Image\n    alpha = rgba.getchannel("A")\n    frame = rgba.convert("RGB").quantize(colors=max(2, min(255, colors)), method=Image.Quantize.FASTOCTREE)\n    frame.paste(255, alpha.point(lambda a: 255 if a < 128 else 0))\n    frame.info["transparency"] = 255\n    return frame\n\n\ndef save_gif(frames, out, durations, loop=0, colors=256):\n    """Save PIL frames as a GIF. Frames may be RGBA (see-through) or RGB. `colors` caps the\n    palette (fewer colours: a smaller, rougher GIF)."""\n    if frames[0].mode == "RGBA":\n        frames = [rgba_to_gif_frame(f, min(colors, 255)) for f in frames]\n        frames[0].save(out, save_all=True, append_images=frames[1:], duration=durations,\n                       loop=loop, transparency=255, disposal=2)\n        return\n    if colors < 256:\n        frames = [f.quantize(colors=colors) for f in frames]\n    frames[0].save(out, save_all=True, append_images=frames[1:], duration=durations,\n                   loop=loop, disposal=2)\n\n\ndef remove_gif(src, out, model_key, background, progress=None, cancel=None):\n    """Remove the background from every frame of a GIF and save the result to out (a .gif).\n    Returns out, or None if cancel() said to stop."""\n    from PIL import Image, ImageSequence\n    gif = Image.open(src)\n    n = getattr(gif, "n_frames", 1)\n    frames, durations = [], []\n    for i, frame in enumerate(ImageSequence.Iterator(gif), 1):\n        if cancel and cancel():\n            return None\n        durations.append(frame.info.get("duration", gif.info.get("duration", 100)) or 100)\n        frames.append(remove_pil(_flatten(frame), model_key, background))\n        if progress:\n            progress(i, n)\n    save_gif(frames, out, durations, loop=gif.info.get("loop", 0))\n    return out\n\n\ndef _flatten(frame):\n    """A GIF frame with its own see-through bits put on white, since the AI model reads RGB."""\n    from PIL import Image\n    rgba = frame.convert("RGBA")\n    base = Image.new("RGBA", rgba.size, (255, 255, 255, 255))\n    return Image.alpha_composite(base, rgba).convert("RGB")\n')

import theme
import aio_djinn
import aio_paths
from aio_filedialog import Sheet

bgr = _aio_bgremove
tool_dir = aio_paths.tool_dir

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff")
PROJECT_EXT = ".aioimage"
PROJECT_DIR = str(tool_dir("Image Editor", "Image Projects"))
EXPORT_DIR = str(tool_dir("Image Editor", "Exports"))
STATE_DIR = str(tool_dir("Image Editor", "State"))   # which files were opened
DRAFT_DIR = str(tool_dir("Image Editor", "Draft"))   # the unsaved work, kept after a real edit
SEND_DIR = str(tool_dir("Image Editor", "send"))     # three copies, used again and again
SAVE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff", ".bmp")
MAX_PIXELS = 80_000_000
SWATCHES = ("#000000", "#ffffff", "#ff3b30", "#ffcc00", "#34c759", "#0a84ff")
TOOLS = (("move", "Move", "Drag to move a picture around"),
         ("crop", "Crop", "Drag over the part to keep"),
         ("select", "Select", "Drag over an area, then right-click to copy or delete it"),
         ("draw", "Brush", "Drag to paint with the color below"),
         ("erase", "Erase", "Drag to erase"),
         ("text", "Text", "Click where the text should go (Size sets how big)"),
         ("arrow", "Arrow", "Drag from the tail to the tip"),
         ("box", "Box", "Drag to outline something"),
         ("blur", "Blur", "Brush over something to blur it (Size sets the brush)"))


class ImageEditor:
    def __init__(self, parent, root):
        self.root = root
        self.frame = theme.Frame(parent)
        self.layers = []
        self.active = 0
        self.history, self.future = [], []
        self.tool = "move"
        self.color = "#ff3b30"
        self.project_path = self.source_path = self.last_saved = None
        self.dirty = False
        self.zoom, self.offset, self.fit = 1.0, (0, 0), True
        self.drag = self.pan = self.photo = self.preview = None
        self.adjust_panel = self.adjust_job = self.resize = None
        self.keep_ratio = tk.BooleanVar(value=True)
        self.fading = False  # one undo step per drag of the opacity slider
        self.selection = self.right = None
        self.chosen = []  # the layers picked together in the list (Ctrl or Shift click)
        self.clip = self.clip_sent = None  # last copy, and what went to the system clipboard
        self.redraw_job = self.refine_job = None   # redraws waiting their turn (see _soon)
        self.bg_busy, self.bg_cache = False, None   # background removal in progress / loaded AI models
        self.bounds = {}   # id(image) -> (weakref, where the image has anything in it)
        self.checker = (None, None)  # (size, image) of the last transparency pattern
        self.originals = self._load_originals()
        self.edit_pending, self.draft_job, self.draft_token = False, None, None
        self.bg_cancel, self.send_n = threading.Event(), 0
        self._build_ui()
        self._set_tool("move")
        self._restore_draft()

    # ---------------------------------------------------------------- layout
    def _build_ui(self):
        bar = theme.Panel(self.frame)
        bar.pack(fill="x", padx=6, pady=(6, 2))

        # One compact row, small enough to fit the Hub's narrowest window.
        def add(text, cmd, side="left", gap=0, **kw):
            btn = theme.Button(bar, text, cmd, size=9, padx=6, pady=5, **kw)
            btn.pack(side=side, padx=(1 + gap, 1), pady=3)
            return btn

        # Right side first: it keeps its full width.
        add("Export", self.export, side="right", kind="primary")
        send = aio_djinn.send_button(bar, lambda: [p] if (p := self._send_source()) else [])
        send.pack(side="right", padx=1)
        self.tool_buttons = {key: add(label, lambda k=key: self._set_tool(k), tip=tip)
                             for i, (key, label, tip) in enumerate(TOOLS)}
        add("Undo", self.undo, gap=8, tip="Ctrl+Z")
        add("Redo", self.redo, tip="Ctrl+Y")
        self.adjust_btn = add("Adjust", self.open_adjust)
        self.resize_btn = add("Resize", self.open_resize)

        # Bottom rows are packed before the canvas so they never get squeezed out.
        options = theme.Frame(self.frame)
        options.pack(side="bottom", fill="x", padx=8, pady=(2, 6))
        theme.Label(options, text="Size", muted=True).pack(side="left")
        self.size_var = tk.IntVar(value=12)
        theme.Scale(options, from_=1, to=150, orient="horizontal", length=160,
                    variable=self.size_var).pack(side="left", padx=(6, 14))
        for color in SWATCHES:
            chip = theme.Label(options, text="", bg=color, width=2, cursor="hand2", highlightthickness=1,
                               highlightbackground=theme.BORDER_LIGHT, font="TkDefaultFont")
            chip.pack(side="left", padx=2)
            chip.bind("<Button-1>", lambda _e, c=color: self._set_color(c))
        self.color_btn = theme.Label(options, text="", bg=self.color, width=4, relief="ridge", bd=3,
                                     cursor="hand2", font="TkDefaultFont")
        self.color_btn.bind("<Button-1>", lambda _e: self._custom_color())
        self.color_btn.pack(side="left", padx=(8, 0))
        theme.Tooltip(self.color_btn, "Current color (click for more)")
        self.info = theme.Label(options, text="", muted=True, size=9)
        self.info.pack(side="right")
        self.status = theme.StatusLine(options)
        self.status.pack(side="right", padx=14)

        self.body = theme.Frame(self.frame)
        self.body.pack(fill="both", expand=True, padx=6, pady=4)
        self._build_layers()
        self._build_side()
        c = self.canvas = theme.Canvas(self.body, bg=theme.BG_CANVAS, highlightthickness=0, cursor="crosshair")
        c.pack(side="left", fill="both", expand=True)
        c.bind("<ButtonPress-1>", self._press)
        c.bind("<B1-Motion>", self._motion)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<ButtonPress-2>", lambda e: setattr(self, "pan", (e.x, e.y)))
        c.bind("<B2-Motion>", self._pan)
        c.bind("<ButtonPress-3>", self._right_press)
        c.bind("<B3-Motion>", self._right_motion)
        c.bind("<ButtonRelease-3>", self._right_release)
        c.bind("<MouseWheel>", lambda e: self._zoom_at(1.15 if e.delta > 0 else 1 / 1.15, e.x, e.y))
        c.bind("<Button-4>", lambda e: self._zoom_at(1.15, e.x, e.y))
        c.bind("<Button-5>", lambda e: self._zoom_at(1 / 1.15, e.x, e.y))
        c.bind("<Configure>", lambda _e: self._fit() if self.fit else self.redraw())
        c.bind("<Enter>", lambda _e: c.focus_set())
        for key, action in (("<Control-z>", self.undo), ("<Control-y>", self.redo),
                            ("<Control-s>", self.save), ("<Control-o>", self.pick_images),
                            ("<Key-0>", self._fit), ("<Return>", lambda: self._close_adjust(True)),
                            ("<Escape>", self._escape),
                            ("<Control-c>", self.copy), ("<Control-v>", self.paste), ("<Delete>", self.delete)):
            c.bind(key, lambda _e, a=action: a())

    def _menu(self, items):
        menu = tk.Menu(self.root, tearoff=False, bg=theme.BG_PANEL, fg=theme.FG,
                       activebackground=theme.ACCENT, activeforeground=theme.FG_ON_ACCENT)
        for label, cmd in items:
            menu.add_command(label=label, command=cmd)
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _set_tool(self, tool):
        self._close_adjust(True)
        self.tool = tool
        if tool != "select" and self.selection:
            self.selection = None
            self.redraw()
        self._highlight(self.tool_buttons[tool])
        self.status.set(next(tip for key, _label, tip in TOOLS if key == tool))

    def _highlight(self, active):
        """Light up the one button for what a drag on the picture is doing now."""
        for btn in (*self.tool_buttons.values(), self.adjust_btn, self.resize_btn):
            on = btn is active
            btn._persistent_active = on
            btn.configure(bg=theme.ACCENT if on else theme.BG_RAISED,
                          fg=theme.FG_ON_ACCENT if on else theme.FG)

    def _set_color(self, color):
        self.color = color
        self.color_btn.configure(bg=color)
        if self.tool not in ("draw", "text", "arrow", "box"):
            self._set_tool("draw")  # picking a color means you want to paint

    def _custom_color(self):
        picked = colorchooser.askcolor(color=self.color, parent=self.root)[1]
        if picked:
            self._set_color(picked)

    # ------------------------------------------------------- document, undo
    @property
    def size(self):
        return self.layers[0]["image"].size

    def _state(self):
        return [dict(layer) for layer in self.layers], self.active

    def _record(self, edit=True):
        self.history = self.history[-29:] + [self._state()]
        self.future.clear()
        self.dirty = True
        if edit:  # New and Open pass edit=False: they never write the draft by themselves
            self._draft_soon()

    # ----------------------------------------------------- draft and originals
    def _load_originals(self):
        try:
            with open(os.path.join(STATE_DIR, "originals.json"), encoding="utf-8") as f:
                return set(json.load(f))
        except (OSError, ValueError):
            return set()

    def _remember(self, path):
        """Keep the path of every file opened, even after leaving, so it can never be written over."""
        self.originals.add(os.path.normcase(os.path.realpath(path)))
        try:
            with open(os.path.join(STATE_DIR, "originals.json"), "w", encoding="utf-8") as f:
                json.dump(sorted(self.originals), f)
        except OSError:
            pass

    def _protected(self, path):
        real = os.path.normcase(os.path.realpath(path))
        if real in self.originals:
            return "That would write over a picture you opened. Pick a new name."
        for folder in (DRAFT_DIR, SEND_DIR):
            if real.startswith(os.path.normcase(os.path.realpath(folder)) + os.sep):
                return "That folder belongs to the app itself. Pick another place."
        return None

    def _draft_soon(self):
        self.edit_pending = True
        if self.draft_job:
            self.root.after_cancel(self.draft_job)
        self.draft_job = self.root.after(1500, self._write_draft)

    def _write_draft(self):
        self.draft_job = None
        if not (self.edit_pending and self.layers):
            return  # nothing the person really edited is waiting
        self.edit_pending = False
        layers, active = [dict(layer) for layer in self.layers], self.active
        token = self.draft_token = object()
        temp = os.path.join(DRAFT_DIR, f"draft_{uuid.uuid4().hex[:8]}.tmp")

        def work():
            error = None
            try:
                self._write_project_file(temp, layers, active)
            except Exception as exc:
                error = exc
            try:
                self.root.after(0, finish, error)
            except Exception:
                pass

        def finish(error):  # the final rename happens here, only for the newest draft
            try:
                if error is None and self.draft_token is token:
                    os.replace(temp, os.path.join(DRAFT_DIR, "draft.aioimage"))
            except OSError:
                pass
            if os.path.exists(temp):
                try:
                    os.remove(temp)
                except OSError:
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _restore_draft(self):
        path = os.path.join(DRAFT_DIR, "draft.aioimage")
        if not os.path.isfile(path):
            return
        try:
            layers, active = self._read_project_file(path)
        except Exception:
            return  # damaged: leave it alone and start blank
        self.layers, self.active = layers, active
        self.project_path = self.source_path = None
        self.dirty = True
        self._refresh(refit=True)
        self.status.info("Your unsaved work from last time is back.")

    @staticmethod
    def _write_project_file(path, layers, active):
        size = layers[0]["image"].size
        manifest = {"format": "aio-image-project", "version": 1, "width": size[0],
                    "height": size[1], "active": active, "layers": []}
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for i, layer in enumerate(layers):
                filename, data = f"layers/layer_{i:03d}.png", io.BytesIO()
                layer["image"].save(data, "PNG")
                archive.writestr(filename, data.getvalue())
                manifest["layers"].append({"name": layer["name"], "visible": layer["visible"],
                                           "opacity": layer["opacity"], "file": filename})
            archive.writestr("project.json", json.dumps(manifest))

    @staticmethod
    def _read_project_file(path):
        with zipfile.ZipFile(path) as archive:
            manifest = json.loads(archive.read("project.json"))
            layers = []
            for spec in manifest["layers"]:
                image = Image.open(io.BytesIO(archive.read(spec["file"]))).convert("RGBA")
                layers.append({"name": spec["name"], "image": image, "visible": spec.get("visible", True),
                               "opacity": spec.get("opacity", 100)})
        return layers, min(manifest.get("active", 0), len(layers) - 1)

    def _problem(self, path):
        """Why this file can't be opened, or None. Open, drop, paste and Send to all use this."""
        name = os.path.basename(path)
        if not os.path.isfile(path):
            return f"{name} is not a file."
        low = path.lower()
        if low.endswith(PROJECT_EXT):
            return None if zipfile.is_zipfile(path) else f"{name} is not a real Image Editor project."
        if not low.endswith(IMAGE_EXTS):
            return f"{name} is not a picture or project this app opens."
        try:
            with Image.open(path):
                pass
        except Exception:
            return f"{name} is not a real picture, even though its name says so."
        return None

    def _travel(self, source, target):
        self._close_adjust(False)
        if not source:
            return
        target.append(self._state())
        old_size = self.size if self.layers else None
        self.layers, self.active = source.pop()
        self.dirty = True
        self._refresh(refit=not self.layers or self.size != old_size)

    def undo(self):
        self._travel(self.history, self.future)

    def redo(self):
        self._travel(self.future, self.history)

    def _set_image(self, image):
        self.layers[self.active]["image"] = image

    def clear_layer(self):
        """Wipe the picked layer(s) to see-through. One Undo brings them back; nothing is saved."""
        self._close_adjust(True)
        if not self.layers:
            return
        self._record(edit=False)  # Clear never writes the draft by itself
        for i in self._targets():
            self.layers[i]["image"] = Image.new("RGBA", self.layers[i]["image"].size)
        self._refresh()
        self.status.success("Cleared. Undo brings it back.")

    def _targets(self):
        """The layers an edit applies to: everything picked in the list, or just the active one."""
        picked = [i for i, layer in enumerate(self.layers) if any(layer is c for c in self.chosen)]
        return picked if self.active in picked else [self.active]

    def _piece(self, layer):
        """A layer's picture and where it sits, including any part hanging off the canvas."""
        full = layer.get("full")
        if full and full[0] is layer["image"]:  # still the same picture it was placed from
            return full[1], full[2]
        box = layer["image"].getchannel("A").getbbox()
        return (layer["image"].crop(box), box) if box else (None, None)

    def _put(self, layer, piece, rect):
        """Place a picture on a layer. What hangs off the canvas is remembered, not thrown away."""
        sheet = Image.new("RGBA", self.size)
        sheet.paste(piece, rect[:2])
        layer["image"] = sheet
        x0, y0, x1, y1 = rect
        if x0 < 0 or y0 < 0 or x1 > sheet.width or y1 > sheet.height:
            layer["full"] = (sheet, piece, rect)
        else:
            layer.pop("full", None)

    @staticmethod
    def _union(rects):
        return (min(r[0] for r in rects), min(r[1] for r in rects),
                max(r[2] for r in rects), max(r[3] for r in rects))

    def _layer(self, name, image):
        return {"name": name, "image": image, "visible": True, "opacity": 100}

    def _composite(self, box):
        result = Image.new("RGBA", (box[2] - box[0], box[3] - box[1]))
        for i, layer in enumerate(self.layers):
            if not layer["visible"]:
                continue
            image = layer["image"]
            dx = dy = 0
            if self.preview is not None:
                image = self.preview.get(i, image)
            if self.drag and i in self.drag.get("movers", ()):
                dx, dy = self.drag["end"][0] - self.drag["start"][0], self.drag["end"][1] - self.drag["start"][1]
            part = image.crop((box[0] - dx, box[1] - dy, box[2] - dx, box[3] - dy))
            if layer["opacity"] < 100:
                part.putalpha(part.getchannel("A").point(lambda a, o=layer["opacity"]: a * o // 100))
            result.alpha_composite(part)
        if self.drag and self.tool in ("arrow", "box") and self.drag["start"] != self.drag["end"]:
            self._shape(result, *[(x - box[0], y - box[1]) for x, y in (self.drag["start"], self.drag["end"])])
        return result

    def _view(self, box, out, resample):
        """What _composite(box) looks like shrunk or stretched to `out`, but cheap.

        Each layer is scaled straight from its own pixels (only the visible part is read),
        so zoomed-out views of a big photo don't have to build a full-size picture first.
        """
        result = Image.new("RGBA", out)
        sx, sy = out[0] / (box[2] - box[0]), out[1] / (box[3] - box[1])
        for i, layer in enumerate(self.layers):
            if not layer["visible"]:
                continue
            image = layer["image"]
            dx = dy = 0
            if self.preview is not None:
                image = self.preview.get(i, image)
            if self.drag and i in self.drag.get("movers", ()):
                dx, dy = self.drag["end"][0] - self.drag["start"][0], self.drag["end"][1] - self.drag["start"][1]
            x0, y0 = max(box[0] - dx, 0), max(box[1] - dy, 0)
            x1, y1 = min(box[2] - dx, image.width), min(box[3] - dy, image.height)
            if resample != Image.Resampling.NEAREST:  # skip the empty margins of a mostly empty layer
                used = self._used(i, image)
                if not used:
                    continue
                x0, y0, x1, y1 = max(x0, used[0]), max(y0, used[1]), min(x1, used[2]), min(y1, used[3])
            if x1 <= x0 or y1 <= y0:
                continue
            left, top = round((x0 + dx - box[0]) * sx), round((y0 + dy - box[1]) * sy)
            right, bottom = round((x1 + dx - box[0]) * sx), round((y1 + dy - box[1]) * sy)
            size = (max(1, min(out[0] - left, right - left)), max(1, min(out[1] - top, bottom - top)))
            if size[0] < 1 or size[1] < 1 or left >= out[0] or top >= out[1]:
                continue
            region = (x0, y0, x1, y1)
            if resample == Image.Resampling.NEAREST:
                part = image.resize(size, resample, box=region)
            else:
                # Pillow converts the WHOLE layer before scaling, however little of it shows, so
                # take the visible part first (and shrink it in whole-number steps when zoomed out).
                step = int(min(1 / sx, 1 / sy))
                small = image.reduce(step, box=region) if step >= 2 else image.crop(region)
                part = small.resize(size, resample)
            if layer["opacity"] < 100:
                part.putalpha(part.getchannel("A").point(lambda a, o=layer["opacity"]: a * o // 100))
            result.alpha_composite(part, (left, top))
        return result

    def _used(self, index, image):
        """The part of a layer that has anything in it. Remembered for layers that aren't being painted on."""
        if index == self.active:  # may be edited in place, so never trust an old answer
            self.bounds.pop(id(image), None)
            return image.getchannel("A").getbbox()
        found = self.bounds.get(id(image))
        if found is None or found[0]() is not image:
            found = self.bounds[id(image)] = (weakref.ref(image), image.getchannel("A").getbbox())
        return found[1]

    def _checkerboard(self, size):
        """The grey squares behind transparent parts. Built once per size, not per redraw."""
        if self.checker[0] != size:
            yy, xx = np.indices((size[1], size[0]))
            grey = np.where(((xx // 12) + (yy // 12)) % 2 == 0, 160, 190).astype(np.uint8)
            self.checker = (size, Image.fromarray(grey, "L").convert("RGBA"))
        return self.checker[1]

    def _soon(self):
        """Redraw once the mouse events already waiting have been handled.

        A fast drag sends far more motion events than the screen can show; drawing for every one
        of them made the editor fall behind and lag.
        """
        if self.redraw_job is None:
            self.redraw_job = self.root.after(12, self._flush)

    def _flush(self):
        self.redraw_job = None
        self.redraw(rough=True)  # quick and a little jagged while things are moving...
        self.refine_job = self.root.after(220, self.redraw)  # ...then one sharp one when they stop

    def _flat(self):
        return self._composite((0, 0) + self.size)

    # ------------------------------------------------------------- the view
    def _refresh(self, refit=False):
        if refit:  # the picture changed shape, so an old selection no longer fits it
            self.selection = None
        self._refresh_layers()
        self._fit() if refit else self.redraw()

    def _fit(self):
        self.fit = True
        if self.layers:
            cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
            w, h = self.size
            self.zoom = max(0.02, min((cw - 30) / w, (ch - 30) / h, 4.0))
            self.offset = ((cw - w * self.zoom) / 2, (ch - h * self.zoom) / 2)
        self.redraw()

    def _zoom_at(self, factor, x, y):
        if not self.layers:
            return
        new = max(0.02, min(16.0, self.zoom * factor))
        ratio = new / self.zoom
        self.offset = (x - (x - self.offset[0]) * ratio, y - (y - self.offset[1]) * ratio)
        self.zoom, self.fit = new, False
        self._soon()

    def _pan(self, event):
        self.offset = (self.offset[0] + event.x - self.pan[0], self.offset[1] + event.y - self.pan[1])
        self.pan, self.fit = (event.x, event.y), False
        self._soon()

    def _keep_in_view(self, cw, ch):
        """A picture that fits can sit anywhere inside the viewer; a bigger one never leaves a gap."""
        x0, y0, x1, y1 = (0, 0) + self.size
        if self.resize:
            rect = self.resize["rect"]
            x0, y0, x1, y1 = self._union([rect, (x0, y0, x1, y1)]) if self.resize["box"] else rect
        offset = []
        for view, start, end, value in zip((cw, ch), (x0, y0), (x1, y1), self.offset):
            lead, room = start * self.zoom, view - (end - start) * self.zoom
            offset.append(max(min(0, room), min(max(0, room), value + lead)) - lead)
        self.offset = tuple(offset)

    def _show_handles(self):
        """Zoom out, if needed, until all four resize handles are inside the viewer."""
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        corners = self._corners()
        if all(6 <= x <= cw - 6 and 6 <= y <= ch - 6 for x, y, _i, _j in corners):
            return
        x0, y0, x1, y1 = self._union([self.resize["rect"]] + ([(0, 0) + self.size] if self.resize["box"] else []))
        self.zoom = max(0.02, min(self.zoom, (cw - 40) / (x1 - x0), (ch - 40) / (y1 - y0)))
        self.offset = ((cw - (x0 + x1) * self.zoom) / 2, (ch - (y0 + y1) * self.zoom) / 2)
        self.fit = False

    def redraw(self, rough=False):
        for job in (self.redraw_job, self.refine_job):
            if job is not None:
                self.root.after_cancel(job)
        self.redraw_job = self.refine_job = None
        c = self.canvas
        c.delete("all")
        cw, ch = c.winfo_width(), c.winfo_height()
        if self.layers and not (self.resize and self.resize["grip"]):
            self._keep_in_view(cw, ch)
        if not self.layers:
            c.create_text(cw / 2, ch / 2, fill=theme.FG_MUTED, font=(theme.FONT_FAMILY, 12),
                          text="Drop pictures here, or press + Add image")
            self.info.configure(text="")
            return
        (w, h), z, (ox, oy) = self.size, self.zoom, self.offset
        if self.resize and not self.resize["box"]:  # show the whole picture stretched to the handles
            x0, y0, x1, y1 = self.resize["rect"]
            out = (max(1, round((x1 - x0) * z)), max(1, round((y1 - y0) * z)))
            self.photo = ImageTk.PhotoImage(self.resize["flat"].resize(out, Image.Resampling.BILINEAR))
            c.create_image(ox + x0 * z, oy + y0 * z, image=self.photo, anchor="nw")
            self._draw_handles()
            return
        left, top = max(0, int(-ox / z)), max(0, int(-oy / z))
        right, bottom = min(w, math.ceil((cw - ox) / z)), min(h, math.ceil((ch - oy) / z))
        if right > left and bottom > top:
            out = (max(1, round((right - left) * z)), max(1, round((bottom - top) * z)))
            fast = Image.Resampling.NEAREST if self.drag or rough or z > 1 else Image.Resampling.BILINEAR
            if self.drag and self.tool in ("arrow", "box"):  # the live shape is drawn at full size
                view = self._composite((left, top, right, bottom)).resize(out, fast)
            else:
                view = self._view((left, top, right, bottom), out, fast)
            back = Image.alpha_composite(self._checkerboard(out), view).convert("RGB")
            self.photo = ImageTk.PhotoImage(back)
            c.create_image(ox + left * z, oy + top * z, image=self.photo, anchor="nw")
        area = (self.drag["start"], self.drag["end"]) if self.drag and self.tool in ("crop", "select") else None
        if not area and self.selection:
            area = (self.selection[:2], self.selection[2:])
        if area:
            x0, y0, x1, y1 = [v for p in area for v in (ox + p[0] * z, oy + p[1] * z)]
            c.create_rectangle(x0, y0, x1, y1, outline=theme.WARNING, width=2, dash=(6, 4))
        if self.resize:
            self._draw_handles()
        self.info.configure(text=f"{w} × {h}   {z * 100:.0f}%")

    def _draw_handles(self):
        corners = self._corners()
        self.canvas.create_rectangle(*corners[0][:2], *corners[3][:2], outline=theme.WARNING, width=2)
        for x, y, _i, _j in corners:
            self.canvas.create_rectangle(x - 6, y - 6, x + 6, y + 6, fill=theme.WARNING, outline="#000000")

    # --------------------------------------------------------------- mouse
    def _point(self, event):
        return (round((event.x - self.offset[0]) / self.zoom), round((event.y - self.offset[1]) / self.zoom))

    def _press(self, event):
        self.canvas.focus_set()
        if self.resize:
            for x, y, i, j in self._corners():
                if abs(event.x - x) <= 14 and abs(event.y - y) <= 14:
                    self.resize["grip"] = (i, j)
                    return
            (left, top, *_), (right, bottom, *_) = self._corners()[0], self._corners()[3]
            if left <= event.x <= right and top <= event.y <= bottom:
                self.resize["grip"] = "move"
                self.resize["from"] = (event.x, event.y, self.resize["rect"], self.offset)
            return
        if not self.layers or self.adjust_panel:
            return
        layer = self.layers[self.active]
        if self.tool not in ("crop", "select") and not layer["visible"]:
            self.status.warning("That layer is hidden. Show it first")
            return
        if self.tool == "blur" and not layer["image"].getchannel("A").getbbox():
            self.status.warning("This layer is empty. Pick the picture's layer to blur it")
            return
        point = self._point(event)
        movers, limits = (), None
        if self.tool == "move":
            targets = self._targets()
            rects = {i: self._piece(self.layers[i])[1] for i in targets}
            w, h = self.size
            if len(targets) > 1:  # a background that exactly fills the picture stays where it is
                rects = {i: r for i, r in rects.items() if r != (0, 0, w, h)}
            rects = {i: r for i, r in rects.items() if r}
            if rects:
                # A picture stays inside the canvas; one bigger than it can slide across it.
                x0, y0, x1, y1 = self._union(list(rects.values()))
                limits = (min(-x0, w - x1, 0), min(-y0, h - y1, 0), max(-x0, w - x1, 0), max(-y0, h - y1, 0))
            if not limits or not any(limits):  # fills the whole picture: drag the view instead
                self.pan = (event.x, event.y)
                return
            movers = tuple(rects)
        if self.tool == "text":
            self._add_text(point)
            return
        if self.tool in ("crop", "arrow", "box"):
            point = self._inside(point)
        if self.tool == "select":
            point, self.selection = self._on_picture(point), None
        self.drag = {"start": point, "end": point, "before": None, "limits": limits, "movers": movers}
        if self.tool in ("draw", "erase", "blur"):
            self.drag["before"] = self._state()
            image = self.layers[self.active]["image"]
            if self.tool == "blur":  # blur only what the brush touches, always from the original
                self.drag["orig"] = image
                self.drag["radius"] = max(10, min(image.size) // 35)
            self._set_image(image.copy())
            self._stroke(point, point)
            self.redraw()

    def _motion(self, event):
        if self.resize:
            if self.resize["grip"] == "move":
                self._drag_box(event)
            elif self.resize["grip"]:
                self._drag_corner(event)
            return
        if not self.drag:
            if self.pan and self.tool == "move":
                self._pan(event)
            return
        point = self._point(event)
        if self.drag["limits"]:
            (x, y), (low_x, low_y, high_x, high_y) = self.drag["start"], self.drag["limits"]
            point = (x + max(low_x, min(high_x, point[0] - x)), y + max(low_y, min(high_y, point[1] - y)))
        if self.tool in ("crop", "arrow", "box"):
            point = self._inside(point)
        if self.tool == "select":
            point = self._on_picture(point)
        if self.tool in ("draw", "erase", "blur"):
            self._stroke(self.drag["end"], point)
        self.drag["end"] = point
        self._soon()

    def _release(self, _event):
        self.pan = None
        if self.resize:
            if self.resize["grip"]:
                self.resize["grip"] = None
                self._show_handles()
                self.redraw()
            return
        drag, self.drag = self.drag, None
        if not drag:
            return
        (x0, y0), (x1, y1) = drag["start"], drag["end"]
        w, h = self.size
        box = (max(0, min(x0, x1)), max(0, min(y0, y1)), min(w, max(x0, x1)), min(h, max(y0, y1)))
        area = box[2] - box[0] > 2 and box[3] - box[1] > 2
        if self.tool in ("draw", "erase", "blur"):
            self.history = self.history[-29:] + [drag["before"]]
            self.future.clear()
            self.dirty = True
        elif self.tool == "move" and (x0, y0) != (x1, y1):
            self._record()
            dx, dy = x1 - x0, y1 - y0
            for i in drag["movers"]:
                piece, rect = self._piece(self.layers[i])
                self._put(self.layers[i], piece, (rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy))
        elif self.tool == "select":
            self.selection = box if area else None
        elif self.tool == "crop" and area:
            self._reshape(lambda im: im.crop(box), lambda r: (r[0] - box[0], r[1] - box[1],
                                                             r[2] - box[0], r[3] - box[1]))
        elif self.tool in ("arrow", "box") and (x0, y0) != (x1, y1):
            self._record()
            image = self.layers[self.active]["image"].copy()
            self._shape(image, (x0, y0), (x1, y1))
            self._set_image(image)
        self.redraw()

    def _shape(self, image, start, end):
        (x0, y0), (x1, y1) = start, end
        pen, width = ImageDraw.Draw(image), self.size_var.get()
        if self.tool == "box":
            pen.rectangle((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), outline=self.color, width=width)
            return
        angle = math.atan2(y1 - y0, x1 - x0)
        head = max(14, width * 3.5)
        base = (x1 - head * math.cos(angle), y1 - head * math.sin(angle))
        sx, sy = math.sin(angle) * head / 2, math.cos(angle) * head / 2
        pen.line((x0, y0) + base, fill=self.color, width=width)
        pen.polygon([(x1, y1), (base[0] - sx, base[1] + sy), (base[0] + sx, base[1] - sy)], fill=self.color)

    def _inside(self, point):
        return tuple(max(0, min(limit - 1, value)) for value, limit in zip(point, self.size))

    def _stroke(self, a, b):
        if self.tool == "blur":
            self._blur_stroke(a, b)
            return
        pen = ImageDraw.Draw(self.layers[self.active]["image"])
        color = (0, 0, 0, 0) if self.tool == "erase" else self.color
        width = self.size_var.get()
        pen.line(a + b, fill=color, width=width)
        r = width / 2
        for x, y in (a, b):
            pen.ellipse((x - r, y - r, x + r, y + r), fill=color)

    def _blur_stroke(self, a, b):
        width = self.size_var.get() * 3  # blurring wants a fatter brush than drawing
        r, (w, h) = width // 2 + 1, self.size
        left, top = max(0, min(a[0], b[0]) - r), max(0, min(a[1], b[1]) - r)
        right, bottom = min(w, max(a[0], b[0]) + r), min(h, max(a[1], b[1]) + r)
        if right <= left or bottom <= top:
            return
        mask = Image.new("L", (right - left, bottom - top), 0)
        pen = ImageDraw.Draw(mask)
        points = [(x - left, y - top) for x, y in (a, b)]
        pen.line(points[0] + points[1], fill=255, width=width)
        for x, y in points:
            pen.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=255)
        box = (left, top, right, bottom)
        # Blur a little more than the brush covers so the edges of the patch aren't off.
        pad = self.drag["radius"] * 3
        wide = (max(0, left - pad), max(0, top - pad), min(w, right + pad), min(h, bottom + pad))
        soft = self.drag["orig"].crop(wide).filter(ImageFilter.GaussianBlur(self.drag["radius"]))
        soft = soft.crop((left - wide[0], top - wide[1], right - wide[0], bottom - wide[1]))
        self.layers[self.active]["image"].paste(soft, box[:2], mask)

    def _on_picture(self, point):
        return tuple(max(0, min(limit, value)) for value, limit in zip(point, self.size))

    def _escape(self):
        if self.adjust_panel:
            self._close_adjust(False)
        else:
            self.selection = None
            self.redraw()

    # -------------------------------------------- right click, copy and paste
    def _right_press(self, event):
        self.canvas.focus_set()
        self.pan = (event.x, event.y)
        self.right = (event.x, event.y)

    def _right_motion(self, event):
        if self.right and abs(event.x - self.right[0]) + abs(event.y - self.right[1]) < 5:
            return  # a shaky click is still a click
        self.right = None
        if self.pan:
            self._pan(event)

    def _right_release(self, event):
        clicked, self.right, self.pan = self.right, None, None
        if not clicked:
            return
        self._close_adjust(True)
        point = None
        if self.layers:
            point = self._point(event)
            if not self.selection:  # act on the picture under the pointer
                self._pick(point)
        items = [("Paste", lambda: self.paste(point))]
        if self.layers:
            items = [("Copy", self.copy)] + items + [("Delete", self.delete)]
        self._menu(items)

    def _pick(self, point):
        x, y = point
        if not (0 <= x < self.size[0] and 0 <= y < self.size[1]):
            return
        for i in range(len(self.layers) - 1, -1, -1):
            layer = self.layers[i]
            if layer["visible"] and layer["image"].getpixel((x, y))[3]:
                if len(self._targets()) == 1 or i not in self._targets():
                    self._select(i)
                return

    def copy(self):
        self._close_adjust(True)
        if not self.layers:
            return
        image = self.layers[self.active]["image"]
        box = self.selection or image.getchannel("A").getbbox()
        if not box or not image.crop(box).getchannel("A").getbbox():
            self.status.warning("Nothing to copy on this layer there")
            return
        self.clip = image.crop(box)
        flat = Image.new("RGB", self.clip.size, "white")
        flat.paste(self.clip, mask=self.clip.getchannel("A"))
        self.clip_sent = None  # only this editor's own copy is kept
        self.status.success("Copied")

    def _clipboard(self):
        """The newest thing to paste: our own copy (keeps transparency) or another program's."""
        if self.clip is not None and self.clip_sent is None:
            return self.clip
        try:
            found = ImageGrab.grabclipboard()
        except Exception:
            found = None
        if isinstance(found, Image.Image):
            ours = (self.clip_sent is not None and found.size == self.clip_sent.size
                    and found.convert("RGB").tobytes() == self.clip_sent.tobytes())
            return self.clip if ours else found.convert("RGBA")
        return found or self.clip

    def paste(self, point=None):
        self._close_adjust(True)
        found = self._clipboard()
        if isinstance(found, list):  # files copied in the file manager
            self.open_paths([p for p in found if p.lower().endswith(IMAGE_EXTS)])
            return
        if found is None:
            self.status.warning("Nothing to paste")
            return
        if found.width * found.height > MAX_PIXELS:
            self.status.error("That picture is over 80 megapixels")
            return
        image = found.copy()
        self._record()
        if not self.layers:
            self.layers, self.active = [self._layer("Pasted", image)], 0
            self.project_path = self.source_path = None
            self._refresh(refit=True)
            return
        w, h = self.size
        if image.width > w or image.height > h:
            image.thumbnail((max(1, w * 7 // 10), max(1, h * 7 // 10)), Image.Resampling.LANCZOS)
        cx, cy = point or (w // 2, h // 2)
        sheet = Image.new("RGBA", self.size)
        sheet.paste(image, (max(0, min(w - image.width, cx - image.width // 2)),
                            max(0, min(h - image.height, cy - image.height // 2))))
        self.active += 1
        self.layers.insert(self.active, self._layer("Pasted", sheet))
        self._set_tool("move")
        self._refresh()

    def delete(self):
        """Clear the selected area, or remove the whole picture if nothing is selected."""
        self._close_adjust(True)
        if not self.layers:
            return
        if not self.selection:
            self._change_layer("delete")
            return
        targets = self._targets()
        self._record()
        for i in targets:
            image = self.layers[i]["image"].copy()
            image.paste((0, 0, 0, 0), self.selection)
            self.layers[i]["image"] = image
        self.redraw()

    # ---------------------------------------------------------------- edits
    def _transform(self, operation):
        """Flip or rotate. With one layer that is the whole picture (and the canvas follows a
        rotation). With several, only the selected ones change: each picture is turned around
        its own centre and the other layers stay as they are."""
        self._close_adjust(True)
        if not self.layers:
            return
        targets = self._targets()
        self._record()
        if len(self.layers) == 1:
            self.layers[0]["image"] = operation(self.layers[0]["image"])
            self._refresh(refit=True)
            return
        for i in targets:
            piece, box = self._piece(self.layers[i])
            if piece is None:
                continue
            piece = operation(piece)
            x = round((box[0] + box[2] - piece.width) / 2)
            y = round((box[1] + box[3] - piece.height) / 2)
            self._put(self.layers[i], piece, (x, y, x + piece.width, y + piece.height))
        self._refresh()

    def _reshape(self, operation, move):
        """Crop or resize the canvas: every layer goes with it. `move` says where a rectangle
        ends up, for pictures that hang off the canvas."""
        self._close_adjust(True)
        self._record()
        hanging = []
        for layer in self.layers:
            full = layer.get("full")
            hanging.append(self._piece(layer) if full and full[0] is layer["image"] else None)
            layer["image"] = operation(layer["image"])
        for layer, found in zip(self.layers, hanging):
            if found:
                piece, rect = found
                new = tuple(round(v) for v in move(rect))
                scale = ((new[2] - new[0]) / (rect[2] - rect[0]), (new[3] - new[1]) / (rect[3] - rect[1]))
                if abs(scale[0] - 1) > 0.001 or abs(scale[1] - 1) > 0.001:
                    piece = piece.resize((max(1, new[2] - new[0]), max(1, new[3] - new[1])),
                                         Image.Resampling.LANCZOS)
                self._put(layer, piece, new)
        self._refresh(refit=True)

    def _ask(self, title, label, initial):
        sheet = Sheet(self.root)
        value, result = tk.StringVar(value=initial), []
        theme.Title(sheet, title, 13).pack(anchor="w", padx=18, pady=(14, 4))
        theme.Label(sheet, text=label, muted=True).pack(anchor="w", padx=18)
        entry = theme.Entry(sheet, textvariable=value, width=34)
        entry.pack(fill="x", padx=18, pady=8)
        row = theme.Frame(sheet)
        row.pack(fill="x", padx=14, pady=(0, 14))

        def done(ok):
            if ok:
                result.append(value.get().strip())
            sheet.destroy()

        theme.Button(row, "OK", lambda: done(True), kind="primary").pack(side="right", padx=4)
        theme.Button(row, "Cancel", lambda: done(False)).pack(side="right", padx=4)
        entry.bind("<Return>", lambda _e: done(True))
        entry.bind("<Escape>", lambda _e: done(False))
        entry.focus_set()
        self.root.wait_window(sheet)
        return result[0] if result else None

    def _add_text(self, point):
        text = self._ask("Add text", "Text", "")
        if not text:
            return
        size = max(12, self.size_var.get() * 4)
        for name in ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
            try:
                font = ImageFont.truetype(name, size)
                break
            except OSError:
                font = ImageFont.load_default(size=size)
        self._record()
        image = self.layers[self.active]["image"].copy()
        ImageDraw.Draw(image).text(point, text, fill=self.color, font=font)
        self._set_image(image)
        self.redraw()

    # --------------------------------------------------------------- adjust
    def _build_side(self):
        """The left column never changes width, so the viewer never gets squeezed."""
        self.side = theme.Panel(self.body, width=200)
        self.side.pack(side="left", fill="y", padx=(0, 6))
        self.side.pack_propagate(False)
        home = self.side_home = theme.Frame(self.side, bg=theme.BG_PANEL)
        home.pack(fill="both", expand=True)
        theme.Title(home, "Image", 12, bg=theme.BG_PANEL).pack(anchor="w", padx=10, pady=(8, 4))
        for text, cmd in (
                ("Rotate left", lambda: self._transform(lambda im: im.rotate(90, expand=True))),
                ("Rotate right", lambda: self._transform(lambda im: im.rotate(-90, expand=True))),
                ("Flip horizontal", lambda: self._transform(ImageOps.mirror)),
                ("Flip vertical", lambda: self._transform(ImageOps.flip)),
                ("Fit to window", self._fit),
                ("Remove background", self.open_bgremove),
                ("Clear layer", self.clear_layer),
                ("New blank image", self.new_blank),
                ("Load project…", self.load_project),
                ("Save project…", lambda: self.save_project(None))):
            theme.Button(home, text, cmd, size=9).pack(fill="x", padx=8, pady=2)

    def _open_panel(self, title, preview, commit):
        self._close_adjust(True)
        self.side_home.pack_forget()
        panel = self.adjust_panel = theme.Frame(self.side, bg=theme.BG_PANEL)
        panel.pack(fill="both", expand=True)
        theme.Title(panel, title, 13, bg=theme.BG_PANEL).pack(anchor="w", padx=12, pady=(10, 4))
        self.panel_preview, self.panel_commit = preview, commit
        return panel

    def _panel_buttons(self, panel):
        row = theme.Frame(panel, bg=theme.BG_PANEL)
        row.pack(side="bottom", fill="x", padx=8, pady=8)
        theme.Button(row, "Apply", lambda: self._close_adjust(True), kind="primary").pack(side="left", padx=4)
        theme.Button(row, "Cancel", lambda: self._close_adjust(False)).pack(side="left", padx=4)

    def open_resize(self):
        """Put handles on the corners. Added pictures resize on their own (several picked ones
        together); with only the bottom picture selected, the whole image does."""
        if not self.layers:
            return
        self._close_adjust(True)
        targets = self._targets()
        pieces, box = {}, None
        if targets != [0]:
            for i in targets:
                piece, rect = self._piece(self.layers[i])
                if piece is not None and self.layers[i]["visible"]:
                    pieces[i] = (piece, rect)
            if not pieces:
                self.status.warning("Pick a visible layer with a picture on it")
                return
            box = self._union([rect for _piece, rect in pieces.values()])
        rect = box or (0, 0) + self.size
        panel = self._open_panel("Resize layer" if box else "Resize image", None, self._commit_resize)
        self._panel_buttons(panel)
        hint = "Drag a corner to resize, or the middle to move it. Corners can go past the edges."
        theme.Label(panel, text=hint, muted=True, size=9, wraplength=175, justify="left",
                    bg=theme.BG_PANEL).pack(anchor="w", padx=12)
        theme.Checkbutton(panel, text="Keep proportions", variable=self.keep_ratio,
                          bg=theme.BG_PANEL).pack(anchor="w", padx=10, pady=8)
        label = theme.Label(panel, text="", muted=True, bg=theme.BG_PANEL)
        label.pack(anchor="w", padx=12)
        self.resize = {"box": box, "pieces": pieces, "start": rect, "rect": rect, "grip": None,
                       "label": label, "flat": None if box else self._flat()}
        self._highlight(self.resize_btn)
        self._size_label()
        self.canvas.focus_set()
        self.root.update_idletasks()
        self._show_handles()
        self.redraw()

    def _size_label(self):
        x0, y0, x1, y1 = self.resize["rect"]
        self.resize["label"].configure(text=f"{x1 - x0} × {y1 - y0} px")

    def _corners(self):
        """Where the four handles are on screen, with which side of each axis they're on."""
        x0, y0, x1, y1 = self.resize["rect"]
        (ox, oy), z = self.offset, self.zoom
        return [(ox + x * z, oy + y * z, i, j) for i, x in enumerate((x0, x1)) for j, y in enumerate((y0, y1))]

    def _drag_corner(self, event):
        sides, rect, start = self.resize["grip"], self.resize["rect"], self.resize["start"]
        (ox, oy), z = self.offset, self.zoom
        point = ((event.x - ox) / z, (event.y - oy) / z)
        anchor, length, room = [], [], []
        for axis, side in enumerate(sides):
            fixed = rect[axis] if side else rect[axis + 2]  # the opposite corner stays put
            direction = 1 if side else -1
            space = 12000
            anchor.append(fixed)
            room.append(space)
            length.append(max(8, min(space, (point[axis] - fixed) * direction)))
        if self.keep_ratio.get():
            base = (start[2] - start[0], start[3] - start[1])
            scale = min(max(length[0] / base[0], length[1] / base[1]), room[0] / base[0], room[1] / base[1])
            length = [base[0] * scale, base[1] * scale]
        shrink = min(1, 12000 / max(length), math.sqrt(MAX_PIXELS / (length[0] * length[1])))
        width, height = (max(1, int(v * shrink + 1e-6)) for v in length)
        x = anchor[0] if sides[0] else anchor[0] - width
        y = anchor[1] if sides[1] else anchor[1] - height
        self.resize["rect"] = (round(x), round(y), round(x) + width, round(y) + height)
        self._size_label()
        if self.resize["box"]:
            self._preview_layer(Image.Resampling.BILINEAR)
        self._soon()

    def _drag_box(self, event):
        """Added pictures move over the main one (they may hang off it); the whole image moves
        inside the viewer."""
        x, y, (x0, y0, x1, y1), (ox, oy) = self.resize["from"]
        if self.resize["box"]:
            w, h = self.size
            dx = max(8 - x1, min(w - 8 - x0, round((event.x - x) / self.zoom)))  # never lose it
            dy = max(8 - y1, min(h - 8 - y0, round((event.y - y) / self.zoom)))
            self.resize["rect"] = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
            self._preview_layer(Image.Resampling.BILINEAR)
        else:
            self.offset, self.fit = (ox + event.x - x, oy + event.y - y), False
        self._soon()

    def _resized(self, quality):
        """Each picked picture scaled and placed to match the handles: {index: (piece, rect)}."""
        (sx0, sy0, sx1, sy1), (x0, y0, x1, y1) = self.resize["box"], self.resize["rect"]
        fx, fy = (x1 - x0) / (sx1 - sx0), (y1 - y0) / (sy1 - sy0)
        found = {}
        for i, (piece, r) in self.resize["pieces"].items():
            left, top = round(x0 + (r[0] - sx0) * fx), round(y0 + (r[1] - sy0) * fy)
            size = (max(1, round((r[2] - r[0]) * fx)), max(1, round((r[3] - r[1]) * fy)))
            found[i] = (piece.resize(size, quality), (left, top, left + size[0], top + size[1]))
        return found

    def _preview_layer(self, quality):
        self.preview = {}
        for i, (piece, rect) in self._resized(quality).items():
            sheet = self.preview[i] = Image.new("RGBA", self.size)
            sheet.paste(piece, rect[:2])

    def _commit_resize(self):
        state = self.resize
        if state["rect"] == state["start"]:
            return
        x0, y0, x1, y1 = state["rect"]
        if state["box"]:
            placed = self._resized(Image.Resampling.LANCZOS)
            self._record()
            for i, (piece, rect) in placed.items():
                self._put(self.layers[i], piece, rect)
        else:
            fx, fy = (x1 - x0) / self.size[0], (y1 - y0) / self.size[1]
            self.resize = None
            self._reshape(lambda im: im.resize((x1 - x0, y1 - y0), Image.Resampling.LANCZOS),
                          lambda r: (r[0] * fx, r[1] * fy, r[2] * fx, r[3] * fy))

    def open_bgremove(self):
        """Cut the subject out of the selected layer, with the same AI models as the Background Remover."""
        if not self.layers:
            return
        if not bgr.available():
            self.status.error(bgr.MISSING_MESSAGE)
            return
        panel = self._open_panel("Remove background", None, lambda: None)
        theme.Label(panel, text="Makes the background of the selected layer transparent. "
                                "The first run downloads the AI model.", muted=True, size=9,
                    wraplength=175, justify="left", bg=theme.BG_PANEL).pack(anchor="w", padx=12)
        self.bg_model = tk.StringVar(value=bgr.MODEL_LABELS[0])
        for label in bgr.MODEL_LABELS:
            theme.Radiobutton(panel, text=label, value=label, variable=self.bg_model, bg=theme.BG_PANEL,
                              pady=0).pack(anchor="w", padx=12, pady=1)
        self.bg_label = theme.Label(panel, text="", muted=True, size=9, wraplength=175, justify="left",
                                    bg=theme.BG_PANEL)
        self.bg_label.pack(anchor="w", padx=12, pady=8)
        row = theme.Frame(panel, bg=theme.BG_PANEL)
        row.pack(side="bottom", fill="x", padx=8, pady=8)
        self.bg_go = theme.Button(row, "Remove", self._run_bgremove, kind="primary")
        self.bg_go.pack(side="left", padx=4)
        self.bg_stop = theme.Button(row, "Stop", self._stop_bgremove, kind="danger")
        self.bg_stop.pack(side="left", padx=4)
        self.bg_stop.configure(state="disabled")
        theme.Button(row, "Close", lambda: self._close_adjust(False)).pack(side="left", padx=4)

    def _stop_bgremove(self):
        if self.bg_busy:
            self.bg_cancel.set()

    def _run_bgremove(self):
        if self.bg_busy or not self.layers:
            return
        sources = [self.layers[i]["image"] for i in self._targets()
                   if self.layers[i]["visible"] and self.layers[i]["image"].getchannel("A").getbbox()]
        if not sources:
            self.bg_label.configure(text="Pick a visible layer with a picture on it.")
            return
        panel, key = self.adjust_panel, self.bg_model.get()
        self.bg_busy = True
        cancel = self.bg_cancel = threading.Event()
        self.bg_go.configure(state="disabled")
        self.bg_stop.configure(state="normal")
        self.bg_label.configure(text="Working… the first run downloads the AI model, so it can take a while.")

        def work():
            results, error = [], None
            try:
                for source in sources:
                    if cancel.is_set():
                        break
                    cut = bgr.remove_pil(source, bgr.MODEL_KEYS[key]).convert("RGBA")
                    # keep anything the layer had already made transparent
                    cut.putalpha(ImageChops.multiply(cut.getchannel("A"), source.getchannel("A")))
                    results.append((source, cut))
            except (Exception, SystemExit) as exc:
                error = str(exc) or exc.__class__.__name__
            try:
                self.root.after(0, done, results, error)
            except Exception:
                pass

        def done(results, error):
            self.bg_busy = False
            if not self.frame.winfo_exists():
                return
            if self.adjust_panel is panel:  # the panel may have been closed while this ran
                self.bg_go.configure(state="normal")
                self.bg_stop.configure(state="disabled")
                self.bg_label.configure(text="")
            if cancel.is_set():
                self.status.info("Stopped. Nothing changed.")
                return
            if error:
                self.status.error(f"Couldn't remove the background: {error}")
                return
            # A layer may have been edited, deleted or replaced by an undo in the meantime.
            found = [(layer, cut) for source, cut in results for layer in self.layers
                     if layer["image"] is source]
            if not found:
                self.status.warning("That layer changed while working, so nothing was applied")
                return
            self._record()
            for layer, cut in found:
                layer["image"] = cut
            self._refresh()
            self.status.success("Background removed")

        threading.Thread(target=work, daemon=True).start()

    def open_adjust(self):
        if not self.layers:
            return
        panel = self._open_panel("Adjust", self._make_preview, self._commit_adjust)
        self._panel_buttons(panel)
        self._highlight(self.adjust_btn)
        self.sliders, self.look = {}, tk.StringVar(value="none")
        for name in ("Brightness", "Contrast", "Color", "Sharpness"):
            theme.Label(panel, text=name, muted=True, size=9, bg=theme.BG_PANEL).pack(anchor="w", padx=12)
            var = self.sliders[name] = tk.IntVar(value=0)
            theme.Scale(panel, from_=-100, to=100, orient="horizontal", variable=var, length=170, width=9,
                        bg=theme.BG_PANEL, command=lambda _v: self._queue_preview()).pack(padx=12)
        for value, text in (("none", "Original"), ("auto", "Auto fix"), ("bw", "Black & white"),
                            ("sepia", "Sepia"), ("invert", "Invert")):
            theme.Radiobutton(panel, text=text, value=value, variable=self.look, bg=theme.BG_PANEL,
                              command=self._queue_preview, pady=0).pack(anchor="w", padx=12)

    def _commit_adjust(self):
        if self.preview:
            self._record()
            for i, image in self.preview.items():
                self.layers[i]["image"] = image

    def _queue_preview(self):
        if self.adjust_job:
            self.root.after_cancel(self.adjust_job)
        self.adjust_job = self.root.after(70, self._run_preview)

    def _run_preview(self):
        self.adjust_job = None
        self.panel_preview()

    def _make_preview(self):
        self.preview = {i: self._adjusted(self.layers[i]["image"]) for i in self._targets()}
        self.redraw()

    def _adjusted(self, source):
        image, look = source.convert("RGB"), self.look.get()
        if look == "auto":
            image = ImageOps.autocontrast(image, cutoff=1)
        elif look == "bw":
            image = ImageOps.grayscale(image).convert("RGB")
        elif look == "sepia":
            image = ImageOps.colorize(ImageOps.grayscale(image), "#302018", "#f3d8a5")
        elif look == "invert":
            image = ImageOps.invert(image)
        for name, enhancer in (("Brightness", ImageEnhance.Brightness), ("Contrast", ImageEnhance.Contrast),
                               ("Color", ImageEnhance.Color), ("Sharpness", ImageEnhance.Sharpness)):
            amount = self.sliders[name].get()
            if amount:
                image = enhancer(image).enhance(1 + amount / 100)
        image.putalpha(source.getchannel("A"))
        return image

    def _close_adjust(self, apply):
        if not self.adjust_panel:
            return
        if self.adjust_job:
            self.root.after_cancel(self.adjust_job)
            self._run_preview()
        panel, self.adjust_panel = self.adjust_panel, None  # commit may come back through here
        if apply:
            self.panel_commit()
        state, self.resize = self.resize, None
        self.preview = None
        panel.destroy()
        self.side_home.pack(fill="both", expand=True)
        self._highlight(self.tool_buttons[self.tool])
        self.redraw()

    # --------------------------------------------------------------- layers
    def _build_layers(self):
        panel = theme.Panel(self.body, width=170)
        panel.pack(side="right", fill="y", padx=(6, 0))
        panel.pack_propagate(False)
        theme.Title(panel, "Layers", 12, bg=theme.BG_PANEL).pack(anchor="w", padx=10, pady=(8, 4))
        theme.Button(panel, "+ Add image", self.pick_images, kind="primary", size=9).pack(fill="x", padx=8, pady=2)
        theme.Button(panel, "+ Blank layer", self._add_blank, size=9).pack(fill="x", padx=8, pady=2)

        def pair(left, right):
            row = theme.Frame(panel, bg=theme.BG_PANEL)
            buttons = []
            for column, (text, cmd) in enumerate((left, right)):
                row.columnconfigure(column, weight=1, uniform="pair")
                button = theme.Button(row, text, cmd, size=9, padx=4, pady=4)
                button.grid(row=0, column=column, sticky="ew", padx=2)
                buttons.append(button)
            return row, buttons

        # Controls are packed from the bottom so a short window squeezes only the list.
        row, (self.show_btn, _delete) = pair(("Hide", lambda: self._change_layer("show")),
                                             ("Delete", lambda: self._change_layer("delete")))
        row.pack(side="bottom", fill="x", padx=6, pady=(2, 8))
        row, _buttons = pair(("Up", lambda: self._change_layer(1)), ("Down", lambda: self._change_layer(-1)))
        row.pack(side="bottom", fill="x", padx=6, pady=2)
        self.opacity_var = tk.IntVar(value=100)
        fade = theme.Scale(panel, from_=0, to=100, orient="horizontal", variable=self.opacity_var,
                           label="Opacity", bg=theme.BG_PANEL, command=lambda _v: self._set_opacity())
        fade.pack(side="bottom", fill="x", padx=8)
        for event in ("<ButtonPress-1>", "<KeyPress>"):
            fade.bind(event, lambda _e: setattr(self, "fading", False), add="+")

        box = self.layer_list = theme.Listbox(
            panel, height=3, bg=theme.BG_RAISED, fg=theme.FG, selectbackground=theme.ACCENT,
            selectforeground=theme.FG_ON_ACCENT, relief="flat", bd=0, highlightthickness=0,
            activestyle="none", exportselection=False, font=(theme.FONT_FAMILY, 10),
            selectmode="extended")
        box.pack(fill="both", expand=True, padx=8, pady=6)
        box.bind("<<ListboxSelect>>", lambda _e: self._list_picked())
        box.bind("<Double-Button-1>", lambda _e: self._change_layer("show"))
        box.bind("<Button-3>", self._layer_menu)

    def _refresh_layers(self):
        box = self.layer_list
        top = box.yview()[0]
        anchor = box.index("anchor") if box.size() else -1  # where a Shift click counts from
        box.delete(0, "end")
        for layer in reversed(self.layers):  # top layer first, as it looks in the picture
            box.insert("end", " " + layer["name"] + ("" if layer["visible"] else " (hidden)"))
        if not self.layers:
            return
        last = len(self.layers) - 1
        for i in self._targets():
            box.selection_set(last - i)
        box.activate(last - self.active)
        box.selection_anchor(anchor if anchor >= 0 and box.selection_includes(anchor) else last - self.active)
        box.yview_moveto(top)
        box.see(last - self.active)
        layer = self.layers[self.active]
        self.opacity_var.set(layer["opacity"])
        self.show_btn.configure(text="Hide" if layer["visible"] else "Show")

    def _list_picked(self):
        rows = self.layer_list.curselection()
        if not rows:
            return
        last = len(self.layers) - 1
        picked = [last - row for row in rows]
        clicked = last - self.layer_list.index("active")
        active = clicked if clicked in picked else self.active if self.active in picked else picked[0]
        if active == self.active and sorted(picked) == self._targets():
            return
        self._close_adjust(True)
        self.active, self.chosen = active, [self.layers[i] for i in picked]
        self._refresh()

    def _select(self, index):
        self._close_adjust(True)
        self.active, self.chosen = index, []
        self._refresh()

    def _add_blank(self):
        self._close_adjust(True)
        if not self.layers:
            self.new_blank()
            return
        self._record()
        names = {layer["name"] for layer in self.layers}
        number = 2
        while f"Layer {number}" in names:
            number += 1
        self.active += 1
        self.layers.insert(self.active, self._layer(f"Layer {number}", Image.new("RGBA", self.size)))
        self._refresh()

    def _set_opacity(self):
        value = self.opacity_var.get()
        if not self.layers or value == self.layers[self.active]["opacity"]:
            return
        self._close_adjust(True)
        targets = self._targets()
        if not self.fading:
            self._record()
            self.fading = True
        for i in targets:
            self.layers[i]["opacity"] = value
        self._soon()

    def _change_layer(self, action):
        """Show/hide, delete, or move the selected layers (1 is up, -1 is down)."""
        self._close_adjust(True)
        if not self.layers:
            return
        targets = self._targets()
        picked = [self.layers[i] for i in targets]
        layer = self.layers[self.active]
        if action in (1, -1) and not 0 <= (targets[-1] if action == 1 else targets[0]) + action < len(self.layers):
            return
        self._record()
        if action == "show":
            visible = not layer["visible"]
            for item in picked:
                item["visible"] = visible
        elif action == "delete":
            for i in reversed(targets):
                self.layers.pop(i)
            self.chosen = []
            self.active = max(0, min(targets[0] - 1, len(self.layers) - 1))
            if not self.layers:
                self.project_path = self.source_path = None  # never save the next picture over these
                self._refresh(refit=True)
                return
        else:
            for i in (reversed(targets) if action == 1 else targets):
                self.layers[i], self.layers[i + action] = self.layers[i + action], self.layers[i]
            self.active = next(i for i, item in enumerate(self.layers) if item is layer)
            self.chosen = picked
        self._refresh()

    def _layer_menu(self, event):
        if not self.layers:
            return
        index = len(self.layers) - 1 - self.layer_list.nearest(event.y)
        if index not in self._targets():
            self._select(index)
        self._menu([("Show / hide", lambda: self._change_layer("show")),
                    ("Move up", lambda: self._change_layer(1)), ("Move down", lambda: self._change_layer(-1)),
                    ("Delete layer", lambda: self._change_layer("delete"))])

    # ---------------------------------------------------------------- files
    def pick_images(self):
        paths = filedialog.askopenfilenames(parent=self.root, filetypes=[
            ("Images and projects", " ".join("*" + e for e in IMAGE_EXTS + (PROJECT_EXT,)))])
        if paths:
            self.open_paths(paths)

    def open_paths(self, paths):
        """The first picture becomes the document; later ones are added as layers."""
        self._close_adjust(True)
        good = []
        for path in paths:
            why = self._problem(path)
            if why:
                self.status.warning(why)
            else:
                good.append(path)
        for path in good:
            try:
                if path.lower().endswith(PROJECT_EXT):
                    self._open_project(path)
                    continue
                with Image.open(path) as source:
                    if source.width * source.height > MAX_PIXELS:
                        raise ValueError("over 80 megapixels")
                    image = ImageOps.exif_transpose(source).convert("RGBA")
                self._remember(path)
                name = os.path.splitext(os.path.basename(path))[0]
                if not self.layers:
                    self.layers, self.active = [self._layer(name, image)], 0
                    self.project_path, self.source_path, self.dirty = None, path, False
                    self._refresh(refit=True)
                else:
                    self._record(edit=False)
                    # smaller than the main picture, so there's room to drag it around
                    image.thumbnail((max(1, self.size[0] * 7 // 10), max(1, self.size[1] * 7 // 10)),
                                    Image.Resampling.LANCZOS)
                    sheet = Image.new("RGBA", self.size)
                    sheet.paste(image, ((sheet.width - image.width) // 2, (sheet.height - image.height) // 2))
                    self.layers.append(self._layer(name, sheet))
                    self.active = len(self.layers) - 1
                    self._refresh()
            except Exception as exc:
                self.status.error(f"Could not open {os.path.basename(path)}: {exc}")

    def new_blank(self):
        self._close_adjust(False)
        if self.dirty and not messagebox.askyesno("Start over?", "Discard unsaved changes?", parent=self.root):
            return
        self._record(edit=False)
        self.layers, self.active = [self._layer("Background", Image.new("RGBA", (1280, 720), "white"))], 0
        self.project_path = self.source_path = None
        self._refresh(refit=True)

    def _open_project(self, path):
        if self.dirty and not messagebox.askyesno("Open project?", "Discard unsaved changes?", parent=self.root):
            return
        layers, active = self._read_project_file(path)
        if self.layers:
            self._record(edit=False)  # one Undo brings the earlier work back
        self.layers, self.active = layers, active
        self.project_path, self.source_path, self.dirty = path, None, False
        self._refresh(refit=True)

    def load_project(self):
        path = filedialog.askopenfilename(
            parent=self.root, initialdir=PROJECT_DIR,
            filetypes=[("AIO Image Project", "*" + PROJECT_EXT)])
        if path:
            self.open_paths([path])

    def save(self):
        self.save_project(self.project_path) if self.project_path else self.export()

    def save_project(self, path):
        self._close_adjust(True)
        if not self.layers:
            return
        if not path:
            try:
                os.makedirs(PROJECT_DIR, exist_ok=True)
            except OSError:
                pass  # the dialog still opens, just somewhere else
            path = filedialog.asksaveasfilename(parent=self.root, initialdir=PROJECT_DIR,
                                                defaultextension=PROJECT_EXT,
                                                filetypes=[("AIO Image Project", "*" + PROJECT_EXT)])
        if not path:
            return
        if not path.lower().endswith(PROJECT_EXT):
            self.status.warning(f"A project must be saved with a name ending in {PROJECT_EXT}.")
            return
        why = self._protected(path)
        if why:
            self.status.warning(why)
            return
        try:
            temp = f"{path}.{uuid.uuid4().hex[:8]}.part"
            self._write_project_file(temp, self.layers, self.active)
            os.replace(temp, path)
            self.project_path, self.dirty = path, False
            self.status.success("Saved")
        except Exception as exc:
            self.status.error(f"Could not save: {exc}")

    def export(self):
        self._close_adjust(True)
        if not self.layers:
            return
        path = filedialog.asksaveasfilename(parent=self.root, initialdir=EXPORT_DIR, defaultextension=".png", filetypes=[
            ("PNG", "*.png"), ("JPEG", "*.jpg"), ("WebP", "*.webp"), ("GIF", "*.gif"),
            ("TIFF", "*.tif"), ("BMP", "*.bmp")])
        if not path:
            return
        if not path.lower().endswith(SAVE_EXTS):
            self.status.warning("Save it with a name ending in .png, .jpg, .webp, .gif, .tif or .bmp.")
            return
        why = self._protected(path)
        if why:
            self.status.warning(why)
            return
        try:
            image = self._flat()
            if path.lower().endswith((".jpg", ".jpeg", ".bmp")):
                white = Image.new("RGB", image.size, "white")
                white.paste(image, mask=image.getchannel("A"))
                image = white
            image.save(path, quality=95)
            self.last_saved, self.dirty = path, False
            self.status.success("Exported")
        except Exception as exc:
            self.status.error(f"Could not export: {exc}")

    def _send_source(self):
        if not self.layers:
            return None
        saved = self.last_saved or self.source_path
        if saved and not self.dirty and os.path.isfile(saved):
            return saved
        self.send_n = self.send_n % 3 + 1  # three copies in turn, so they never pile up
        path = os.path.join(SEND_DIR, f"image_{self.send_n}.png")
        self._flat().save(path)
        return path

    def enable_drop(self):
        def handle(paths):
            files, _ = theme.expand_drop(paths, recursive=False)
            if files:
                self.open_paths(files)  # refuses wrong files in plain words
            else:
                self.status.warning("Drop an image or project file")

        if self.frame.winfo_exists():
            theme.enable_drop(self.root, [self.frame], handle, highlight=self.frame)

    def cleanup(self):
        for name in ("adjust_job", "redraw_job", "refine_job", "draft_job"):
            handle = getattr(self, name, None)
            if handle:
                try:
                    self.root.after_cancel(handle)
                except Exception:
                    pass
                setattr(self, name, None)
        self.bg_cancel.set()
        if self.edit_pending:
            self._write_draft()  # only if a real edit is still waiting; it runs in the background


def build(parent, root):
    editor = ImageEditor(parent, root)
    editor.frame.receive_paths = editor.open_paths
    root.after(300, editor.enable_drop)
    return editor.frame, editor.cleanup


def receive(page, paths):
    page.receive_paths(paths)
