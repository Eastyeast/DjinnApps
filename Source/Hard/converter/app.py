"""
Converter: Shutter Encoder-style batch media converter.

Queue up one or more video/audio files, pick an output format + quality
settings, and convert them all with ffmpeg. Mirrors Shutter Encoder's core
workflow: add files -> pick a preset -> hit Convert -> everything lands in
one output folder.
"""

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

_aio_undo = _bundled('aio_undo', '"""Undo / Redo buttons for any editable text box."""\nimport tkinter as tk\n\nimport theme\n\n\ndef undo_bar(widget):\n    """Turn on undo for a Text widget and put Undo / Redo buttons just above it."""\n    widget.configure(undo=True)\n    delete = widget.delete\n\n    def replace_aware_delete(start, end=None):\n        delete(start, end)\n        if str(start) == "1.0" and str(end).startswith("end"):\n            # the app loaded something else: undo must not bring the old text into it\n            widget.after_idle(widget.edit_reset)\n\n    widget.delete = replace_aware_delete\n\n    def step(action):\n        try:\n            action()\n        except tk.TclError:\n            pass  # nothing left to undo or redo\n\n    def attach():\n        if not widget.winfo_exists():\n            return\n        bar = theme.Frame(widget.master)\n        theme.Button(bar, "Undo", lambda: step(widget.edit_undo), size=9, padx=8, pady=1).pack(side="left")\n        theme.Button(bar, "Redo", lambda: step(widget.edit_redo), size=9, padx=8, pady=1).pack(side="left", padx=(4, 0))\n        if widget.winfo_manager() == "pack":\n            bar.pack(side="top", anchor="e", pady=(0, 2), before=widget)\n        else:\n            bar.place(in_=widget, relx=1.0, rely=0.0, anchor="ne")\n            bar.lift()\n        widget.edit_reset()\n\n    widget.after_idle(attach)\n\n\ndef history(parent, get, put, key=None, **pack):\n    """Undo / Redo buttons for anything that isn\'t typing.\n\n    get() returns a copy of the current state and put(state) applies one. The state is\n    checked a few times a second, so every way of changing it is picked up.\n    key() names what the state belongs to; history starts again when it changes."""\n    key = key or (lambda: None)\n    past, future = [], []\n    mem = {"now": get(), "seen": get(), "key": key()}\n\n    def commit():\n        state = get()\n        if key() != mem["key"]:\n            past.clear()\n            future.clear()\n            mem.update(now=state, key=key())\n        elif state != mem["now"]:\n            past.append(mem["now"])\n            del past[:-50]\n            future.clear()\n            mem["now"] = state\n\n    def watch():\n        if not parent.winfo_exists():\n            return\n        state = get()\n        if state == mem["seen"]:  # settled, so one drag is one step\n            commit()\n        mem["seen"] = state\n        parent.after(300, watch)\n\n    def move(source, other):\n        commit()\n        if source:\n            other.append(mem["now"])\n            put(source.pop())\n            mem["now"] = mem["seen"] = get()\n\n    bar = theme.Frame(parent)\n    theme.Button(bar, "Undo", lambda: move(past, future), size=9).pack(side="left")\n    theme.Button(bar, "Redo", lambda: move(future, past), size=9).pack(side="left", padx=(4, 0))\n    bar.pack(**(pack or {"side": "left", "padx": 3}))\n    parent.after(300, watch)\n')
_aio_pick = _bundled('aio_pick', '"""Shared "pick a folder" helper for tools that take input files.\n\nEvery tool that already had an "Add Files…" button (one or many files) now also\ngets an "Add Folder…" button built on this module, so the user can give a tool\none file, several files, or a whole folder.\n\n    paths = aio_pick.pick_folder(root, exts=IMAGE_EXTS, what="images")\n    aio_pick.folder_button(parent, root, exts, on_paths, what="images")\n\nFolder rules:\n  * the files directly inside the folder are always taken;\n  * if the folder also has sub-folders holding matching files, the user is asked\n    once whether to include those too (no question when it makes no difference).\n"""\n\nimport os\nimport re\nimport tkinter as tk\nfrom tkinter import filedialog, messagebox\n\nimport theme\n\n\ndef _natural(name):\n    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\\d+)", name)]\n\n\ndef _count(folder, exts, skip_dirs):\n    top, deep = [], []\n    skip = {s.lower() for s in skip_dirs}\n    for r, dirs, names in os.walk(folder):\n        dirs[:] = sorted(d for d in dirs if d.lower() not in skip)\n        for n in sorted(names, key=_natural):\n            if n.lower().endswith(exts):\n                (top if r == folder else deep).append(os.path.join(r, n))\n    return top, deep\n\n\ndef pick_folder(root, exts, what="files", title=None, skip_dirs=(), initialdir=None):\n    """Ask for a folder and return the matching files in it ([] when cancelled/none)."""\n    exts = tuple(e.lower() for e in exts)\n    folder = filedialog.askdirectory(\n        parent=root, title=title or f"Choose a folder of {what}", initialdir=initialdir)\n    if not folder:\n        return []\n    folder = os.path.normpath(folder)\n    top, deep = _count(folder, exts, skip_dirs)\n    if not top and not deep:\n        messagebox.showinfo("Nothing to add", f"No {what} found in that folder.", parent=root)\n        return []\n    if top and deep:\n        n = len(deep)\n        if messagebox.askyesno(\n                "Include sub-folders?",\n                f"Found {len(top)} {what} in this folder and {n} more in its sub-folders.\\n\\n"\n                "Include the ones in the sub-folders too?", parent=root):\n            return top + deep\n        return top\n    return top or deep\n\n\ndef folder_button(parent, root, exts, on_paths, what="files", text="Add Folder…",\n                  skip_dirs=(), **pack):\n    """A button that picks a folder and hands the files in it to on_paths(list)."""\n\n    def go():\n        paths = pick_folder(root, exts, what=what, skip_dirs=skip_dirs)\n        if paths:\n            on_paths(paths)\n\n    btn = theme.Button(parent, text, command=go)\n    btn.pack(**(pack or {"side": "left", "padx": 3}))\n    return btn\n\n\ndef popup(root, entries):\n    """Pop a small menu at the mouse pointer. entries = [(label, command), ...]"""\n    menu = tk.Menu(root, tearoff=0, bg=theme.BG_RAISED, fg=theme.FG,\n                   activebackground=theme.SELECT_BG, activeforeground=theme.SELECT_FG,\n                   bd=0, relief="flat")\n    for label, command in entries:\n        menu.add_command(label=label, command=command)\n    x, y = root.winfo_pointerxy()\n    try:\n        menu.tk_popup(x, y)\n    finally:\n        menu.grab_release()\n\n\ndef confirm_many(root, n, what="files"):\n    """Ask before importing a very large number of files at once."""\n    if n <= 20:\n        return True\n    return messagebox.askyesno("Add many files?", f"This will add {n} {what}. Continue?", parent=root)\n')

import os
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from aio_filedialog import folder_var
history = _aio_undo.history
import aio_paths
import theme
import aio_djinn
aio_pick = _aio_pick
from aio_paths import AIO_ROOT, FILES_ROOT

MEDIA_EXTS = {
    ".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv", ".wmv", ".m4v", ".ts", ".mts",
    ".mp3", ".wav", ".aac", ".m4a", ".flac", ".ogg", ".wma", ".gif",
}
EBOOK_EXTS = {
    ".epub", ".mobi", ".azw", ".azw3", ".pdf", ".fb2", ".docx", ".odt", ".rtf", ".txt",
    ".html", ".htm", ".lit", ".pdb", ".cbz", ".cbr",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".ico"}
ALL_EXTS = MEDIA_EXTS | EBOOK_EXTS | IMAGE_EXTS
CONVERT_DIR = str(FILES_ROOT / "Converter" / "Converted")

# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------
# kind: "video" | "audio" | "gif" | "ebook" | "image"
PRESETS = {
    "MP4 (H.264)": {"kind": "video", "ext": "mp4", "vcodec": "libx264", "acodec": "aac"},
    "MP4 (H.265/HEVC)": {"kind": "video", "ext": "mp4", "vcodec": "libx265", "acodec": "aac"},
    "WebM (VP9)": {"kind": "video", "ext": "webm", "vcodec": "libvpx-vp9", "acodec": "libopus"},
    "MKV (H.264)": {"kind": "video", "ext": "mkv", "vcodec": "libx264", "acodec": "aac"},
    "Shrink to a target size (MP4)": {"kind": "video", "ext": "mp4", "vcodec": "libx264", "acodec": "aac",
                                      "target": True, "no_quality": True},
    "Discord — under 25 MB (MP4)": {"kind": "video", "ext": "mp4", "vcodec": "libx264", "acodec": "aac",
                                    "target_mb": 25.0, "no_quality": True},
    "GIF": {"kind": "gif", "ext": "gif"},
    "PNG (image)": {"kind": "image", "ext": "png", "no_quality": True},
    "JPG (image)": {"kind": "image", "ext": "jpg"},
    "WebP (image)": {"kind": "image", "ext": "webp"},
    "BMP (image)": {"kind": "image", "ext": "bmp", "no_quality": True},
    "TIFF (image)": {"kind": "image", "ext": "tiff", "no_quality": True},
    "ICO (icon)": {"kind": "image", "ext": "ico", "no_quality": True},
    "PDF": {"kind": "pdf", "ext": "pdf", "no_quality": True},  # any picture or document
    "MP3": {"kind": "audio", "ext": "mp3", "acodec": "libmp3lame"},
    "AAC / M4A": {"kind": "audio", "ext": "m4a", "acodec": "aac"},
    "WAV": {"kind": "audio", "ext": "wav", "acodec": "pcm_s16le", "lossless": True},
    "FLAC": {"kind": "audio", "ext": "flac", "acodec": "flac", "lossless": True},
    "EPUB (ebook)": {"kind": "ebook", "ext": "epub", "no_quality": True},
    "AZW3 (Kindle)": {"kind": "ebook", "ext": "azw3", "no_quality": True},
    "MOBI (older Kindles)": {"kind": "ebook", "ext": "mobi", "no_quality": True},
    "TXT (plain text)": {"kind": "ebook", "ext": "txt", "no_quality": True},
}
PRESET_ORDER = list(PRESETS.keys())

RESOLUTIONS = {"": None, "Original": None, "1080p": 1080, "720p": 720, "480p": 480, "360p": 360}
RESOLUTION_ORDER = ["Original", "1080p", "720p", "480p", "360p"]

FPS_OPTIONS = {"": None, "Original": None, "10": 10, "12": 12, "15": 15, "24": 24, "30": 30, "60": 60}
FPS_ORDER = ["Original", "10", "12", "15", "24", "30", "60"]

QUALITY_ORDER = ["High", "Medium", "Low"]
CRF_TABLE = {
    "libx264": {"High": 18, "Medium": 23, "Low": 28},
    "libx265": {"High": 20, "Medium": 26, "Low": 30},
    "libvpx-vp9": {"High": 24, "Medium": 32, "Low": 40},
}
AUDIO_BITRATE = {"High": "320k", "Medium": "192k", "Low": "128k"}
GIF_COLORS = {"High": 256, "Medium": 128, "Low": 64}

TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")
DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)")


def plan_target_size(duration, target_mb, res_h=None):
    """Work out bitrates (and a sensible height) to land under target_mb.

    Returns (video_kbps, audio_kbps, scale_height_or_None). Raises ValueError
    when the clip is too long to fit at any watchable quality.
    """
    if not duration or duration <= 0:
        raise ValueError("Couldn't read the video's length, so a target size can't be planned.")
    budget_kbits = float(target_mb) * 8 * 1024 * 0.92        # keep ~8% spare for container overhead
    audio = 96 if duration < 1800 else 64
    video = budget_kbits / duration - audio
    if video < 60:
        raise ValueError(
            f"A {duration / 60:.0f}-minute video can't fit in {target_mb:g} MB at watchable quality — "
            "trim it first (Video Trimmer) or raise the size.")
    height = res_h
    if not height:
        height = 360 if video < 120 else 480 if video < 300 else 720 if video < 800 else None
    return int(video), audio, height


def _null_sink():
    return "NUL" if os.name == "nt" else "/dev/null"


def _ffmpeg_path():
    return ffmpeg_locate.get_ffmpeg()


EBOOK_PCT_RE = re.compile(r"^\s*(\d{1,3})%")
NO_CALIBRE = ("Ebooks need Calibre's ebook-convert. Install Calibre "
              "(sudo apt install calibre, or into the hub's calibre folder) and restart Djinn Bin.")


def _ebook_convert_path():
    """Calibre's command-line converter, wherever Calibre put it."""
    found = shutil.which("ebook-convert")
    if found:
        return found
    for path in (str(FILES_ROOT / "AIO" / "calibre" / "ebook-convert"),  # Files/AIO install
                 str(FILES_ROOT / "AIO" / "ebook-convert"),
                 str(AIO_ROOT / "calibre" / "ebook-convert"),  # installed next to the hub
                 str(AIO_ROOT / "calibre" / "calibre" / "ebook-convert"),
                 "/opt/calibre/ebook-convert",
                 "/Applications/calibre.app/Contents/MacOS/ebook-convert",
                 os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                              "Calibre2", "ebook-convert.exe")):
        if os.path.isfile(path):
            return path
    return None


def _convert_image(src, out_path, ext, res_h, quality):
    from PIL import Image, ImageOps

    with Image.open(src) as source:
        if ext in ("gif", "webp") and getattr(source, "n_frames", 1) > 1:
            source.save(out_path, save_all=True)  # keep the animation
            return
        image = ImageOps.exif_transpose(source).convert("RGBA")
    if res_h and image.height > res_h:
        image = image.resize((max(1, round(image.width * res_h / image.height)), res_h),
                             Image.Resampling.LANCZOS)
    if ext in ("jpg", "bmp", "pdf"):  # no transparency: put it on white
        flat = Image.new("RGB", image.size, "white")
        flat.paste(image, mask=image.getchannel("A"))
        image = flat
    options = {}
    if ext in ("jpg", "webp"):
        options["quality"] = {"High": 95, "Medium": 85, "Low": 65}.get(quality, 95)
    image.save(out_path, **options)


def _is_ebook(path):
    return os.path.splitext(path)[1].lower() in EBOOK_EXTS


def _no_window_flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def _probe_duration(ffmpeg, src):
    try:
        result = subprocess.run(
            [ffmpeg, "-i", src],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=_no_window_flags(),
        )
        text = result.stderr.decode("utf-8", "ignore")
        m = DURATION_RE.search(text)
        if m:
            h, mnt, s = m.groups()
            return int(h) * 3600 + int(mnt) * 60 + float(s)
    except Exception:
        pass
    return None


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
    container = theme.Frame(parent)

    state = {
        "queue": [],  # list of dicts: path, status, pct, error
        "running": False, "cancel": False, "current_proc": None,
        "alive": True,
    }

    theme.Title(container, "Converter", size=13).pack(anchor="w", padx=12, pady=(10, 2))
    theme.Label(
        container,
        text="Add videos, audio, images or ebooks, pick a format, and convert.",
        muted=True,
    ).pack(anchor="w", padx=12, pady=(0, 8))

    queue_row = theme.Frame(container)
    queue_row.pack(fill="both", expand=True, padx=12)

    list_frame = theme.Frame(queue_row)
    list_frame.pack(side="left", fill="both", expand=True)
    scroll = tk.Scrollbar(list_frame, orient="vertical")
    queue_list = theme.Listbox(list_frame, height=8, selectmode="extended", yscrollcommand=scroll.set)
    scroll.config(command=queue_list.yview)
    queue_list.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    queue_btns = theme.Frame(container)
    queue_btns.pack(fill="x", padx=12, pady=(4, 0))

    # ------------------------------------------------------------------
    # Queue management
    # ------------------------------------------------------------------
    def refresh_queue_list():
        queue_list.delete(0, tk.END)
        for item in state["queue"]:
            name = os.path.basename(item["path"])
            status = item["status"]
            if status == "Converting":
                label = f"{name}   [Converting {item['pct']}%]"
            elif status == "Failed":
                label = f"{name}   [Failed]"
            elif status == "Done":
                label = f"{name}   [Done]"
            elif status == "Canceled":
                label = f"{name}   [Canceled]"
            else:
                label = f"{name}   [Queued]"
            queue_list.insert(tk.END, label)

    def add_paths(paths):
        for p in paths:
            ok = os.path.isfile(p) and p.lower().endswith(('.aac', '.avi', '.azw', '.azw3', '.bmp', '.cbr', '.cbz', '.docx', '.epub', '.fb2', '.flac', '.flv', '.gif', '.htm', '.html', '.ico', '.jpeg', '.jpg', '.lit', '.m4a', '.m4v', '.mkv', '.mobi', '.mov', '.mp3', '.mp4', '.mts', '.odt', '.ogg', '.pdb', '.pdf', '.png', '.rtf', '.tif', '.tiff', '.ts', '.txt', '.wav', '.webm', '.webp', '.wma', '.wmv'))
            if ok and p.lower().endswith((".txt", ".htm", ".html")):
                with open(p, "rb") as f:
                    head = f.read(65536)
                ok = head.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\0" not in head
            if not ok:
                from tkinter import messagebox
                messagebox.showinfo("Not added", os.path.basename(p) + " can't be opened here.", parent=container)
            if ok:
                state["queue"].append({"path": p, "status": "Queued", "pct": 0, "error": ""})
        refresh_queue_list()
        # Only pictures queued but a video format picked: switch to an image one.
        if (state["queue"] and not state["running"] and PRESETS[format_var.get()]["kind"] not in ("image", "gif", "pdf")
                and all(os.path.splitext(q["path"])[1].lower() in IMAGE_EXTS for q in state["queue"])):
            format_var.set("PNG (image)")
            on_format_change()

    def add_files():
        paths = filedialog.askopenfilenames(
            title="Add files",
            filetypes=[
                ("Images, media and ebooks", " ".join(f"*{e}" for e in sorted(ALL_EXTS))),
                ("Images", " ".join(f"*{e}" for e in sorted(IMAGE_EXTS))),
                ("Ebooks", " ".join(f"*{e}" for e in sorted(EBOOK_EXTS))),
            ],
        )
        add_paths(paths)

    def remove_selected():
        if state["running"]:
            return
        sel = list(queue_list.curselection())
        for idx in reversed(sel):
            del state["queue"][idx]
        refresh_queue_list()

    def clear_queue():
        if state["running"]:
            return
        state["queue"] = []
        refresh_queue_list()

    theme.Button(queue_btns, "Add Files…", command=add_files).pack(side="left", padx=3)
    aio_pick.folder_button(queue_btns, root, tuple(sorted(ALL_EXTS)), add_paths, what="image, media or ebook files")
    theme.Button(queue_btns, "Remove Selected", command=remove_selected).pack(side="left", padx=3)
    theme.Button(queue_btns, "Clear", command=clear_queue).pack(side="left", padx=3)

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    settings_row1 = theme.Frame(container)
    settings_row1.pack(fill="x", padx=12, pady=(10, 4))
    settings_row2 = theme.Frame(container)
    settings_row2.pack(fill="x", padx=12, pady=(0, 4))

    format_var = tk.StringVar(value=PRESET_ORDER[0])
    resolution_var = tk.StringVar(value="Original")
    fps_var = tk.StringVar(value="Original")
    quality_var = tk.StringVar(value="High")

    theme.Label(settings_row1, text="Format:").pack(side="left", padx=(0, 4))
    format_combo = ttk.Combobox(
        settings_row1, textvariable=format_var, values=PRESET_ORDER,
        state="readonly", width=16,
    )
    format_combo.pack(side="left", padx=(0, 16))

    theme.Label(settings_row1, text="Quality:").pack(side="left", padx=(0, 4))
    quality_combo = ttk.Combobox(
        settings_row1, textvariable=quality_var, values=QUALITY_ORDER,
        state="readonly", width=10,
    )
    quality_combo.pack(side="left", padx=(0, 16))

    target_var = tk.StringVar(value="25")
    theme.Label(settings_row1, text="Target size (MB):").pack(side="left", padx=(0, 4))
    target_combo = ttk.Combobox(
        settings_row1, textvariable=target_var, values=["8", "10", "25", "50", "100", "500"], width=6,
    )
    target_combo.pack(side="left", padx=(0, 16))

    theme.Label(settings_row2, text="Resolution:").pack(side="left", padx=(0, 4))
    resolution_combo = ttk.Combobox(
        settings_row2, textvariable=resolution_var, values=RESOLUTION_ORDER,
        state="readonly", width=10,
    )
    resolution_combo.pack(side="left", padx=(0, 16))

    theme.Label(settings_row2, text="Frame rate:").pack(side="left", padx=(0, 4))
    fps_combo = ttk.Combobox(
        settings_row2, textvariable=fps_var, values=FPS_ORDER,
        state="readonly", width=10,
    )
    fps_combo.pack(side="left", padx=(0, 16))

    # Output folder: defaults to the standard Converted folder, but can be changed.
    settings_row3 = theme.Frame(container)
    settings_row3.pack(fill="x", padx=12, pady=(0, 4))
    out_dir_var = folder_var(CONVERT_DIR)
    theme.Label(settings_row3, text="Save to:").pack(side="left", padx=(0, 4))
    out_entry = theme.Entry(settings_row3, textvariable=out_dir_var)
    out_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

    def browse_out_dir():
        start = out_dir_var.get().strip()
        if not os.path.isdir(start):
            start = CONVERT_DIR if os.path.isdir(CONVERT_DIR) else os.path.expanduser("~")
        chosen = filedialog.askdirectory(title="Choose where to save converted files", initialdir=start)
        if chosen:
            out_dir_var.set(chosen)

    def open_out_dir():
        d = out_dir_var.get().strip() or CONVERT_DIR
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

    theme.Button(settings_row3, "Browse…", command=browse_out_dir).pack(side="left", padx=2)
    theme.Button(settings_row3, "Open Folder", command=open_out_dir).pack(side="left", padx=2)

    def on_format_change(_event=None):
        preset = PRESETS[format_var.get()]
        kind = preset["kind"]
        # Resolution / fps only make sense for video and gif output.
        if kind in ("video", "gif", "image", "pdf"):
            resolution_combo.config(state="readonly")
            fps_combo.config(state="readonly")
            if not resolution_var.get():
                resolution_var.set(state.get("last_resolution", "Original"))
            if not fps_var.get():
                fps_var.set(state.get("last_fps", "Original"))
        else:
            # Remember what was selected so it comes back when switching
            # back to a video/gif format, then actually blank the fields
            # instead of just greying out a stale value.
            if resolution_var.get():
                state["last_resolution"] = resolution_var.get()
            if fps_var.get():
                state["last_fps"] = fps_var.get()
            resolution_var.set("")
            fps_var.set("")
            resolution_combo.config(state="disabled")
            fps_combo.config(state="disabled")
        # The target-size box only matters for the "Shrink to a target size" preset.
        target_combo.config(state="normal" if preset.get("target") else "disabled")
        # Quality is meaningless for lossless audio formats and size-targeted video.
        if preset.get("lossless") or preset.get("no_quality"):
            if quality_var.get():
                state["last_quality"] = quality_var.get()
            quality_var.set("")
            quality_combo.config(state="disabled")
        else:
            quality_combo.config(state="readonly")
            if not quality_var.get():
                quality_var.set(state.get("last_quality", "High"))

    format_combo.bind("<<ComboboxSelected>>", on_format_change)
    on_format_change()

    # Actions pinned to bottom so Convert stays visible on short windows
    action_row = theme.Frame(container)
    action_row.pack(side="bottom", fill="x", padx=12, pady=(2, 6))

    status = theme.Label(container, text="Queue is empty.", anchor="w", muted=True)
    status.pack(side="bottom", fill="x", padx=12, pady=(0, 4))

    progress_row = theme.Frame(container)
    progress_row.pack(side="bottom", fill="x", padx=12, pady=(6, 2))
    progress_bar = ttk.Progressbar(progress_row, mode="determinate", maximum=100)
    progress_bar.pack(fill="x", side="left", expand=True)

    # ------------------------------------------------------------------
    # Conversion
    # ------------------------------------------------------------------
    def build_video_cmd(ffmpeg, src, out_path, preset, res_h, quality, fps, force_cpu=False):
        vf_parts = []
        if fps:
            vf_parts.append(f"fps={fps}")
        if res_h:
            vf_parts.append(f"scale=-2:{res_h}")
        vcodec = preset["vcodec"]
        crf = CRF_TABLE[vcodec][quality]
        want = "h265" if vcodec == "libx265" else "h264"

        used_gpu = False
        device_args = []
        if vcodec == "libx264":
            if force_cpu:
                encode_args = ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p"]
            else:
                encode_args, used_gpu = gpu_video.video_encode_args(ffmpeg, crf, preset="medium", want=want)
        elif vcodec == "libx265":
            if force_cpu:
                encode_args = ["-c:v", "libx265", "-preset", "medium", "-crf", str(crf),
                               "-pix_fmt", "yuv420p", "-tag:v", "hvc1"]
            else:
                encode_args, used_gpu = gpu_video.video_encode_args(ffmpeg, crf, preset="medium", want=want)
        elif vcodec == "libvpx-vp9":
            # No AMD hardware VP9 encoder exists (neither AMF nor VAAPI expose
            # one), so this one always stays on the CPU encoder.
            encode_args = ["-c:v", vcodec, "-b:v", "0", "-crf", str(crf), "-row-mt", "1"]
        else:
            encode_args = ["-c:v", vcodec]

        if used_gpu and not force_cpu:
            device_args = gpu_video.hw_device_args(ffmpeg, want=want)
            vf_parts += gpu_video.upload_filter_parts(ffmpeg, want=want)

        cmd = [ffmpeg, "-y"] + device_args + ["-i", src]
        if vf_parts:
            cmd += ["-vf", ",".join(vf_parts)]
        cmd += encode_args
        cmd += ["-c:a", preset["acodec"], "-b:a", "192k", out_path]
        return cmd, used_gpu

    def build_audio_cmd(ffmpeg, src, out_path, preset, quality):
        cmd = [ffmpeg, "-y", "-i", src, "-vn", "-c:a", preset["acodec"]]
        if not preset.get("lossless"):
            cmd += ["-b:a", AUDIO_BITRATE[quality]]
        cmd += [out_path]
        return cmd

    def run_with_progress(cmd, duration, on_pct):
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=_no_window_flags(), universal_newlines=True,
            bufsize=1,
        )
        state["current_proc"] = proc
        tail = []
        for line in proc.stderr:
            tail.append(line)
            if len(tail) > 60:
                tail.pop(0)
            if duration and duration > 0:
                m = TIME_RE.search(line)
                if m:
                    h, mnt, s = m.groups()
                    elapsed = int(h) * 3600 + int(mnt) * 60 + float(s)
                    pct = max(0, min(99, int(elapsed / duration * 100)))
                    on_pct(pct)
        proc.wait()
        state["current_proc"] = None
        if state["cancel"]:
            raise RuntimeError("Canceled")
        if proc.returncode != 0:
            raise RuntimeError("".join(tail)[-800:])

    def run_ebook_convert(src, out_path, on_pct):
        tool = _ebook_convert_path()
        if not tool:
            raise RuntimeError(NO_CALIBRE)
        proc = subprocess.Popen(
            [tool, src, out_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=_no_window_flags(), universal_newlines=True, bufsize=1,
            errors="replace",
        )
        state["current_proc"] = proc
        tail = []
        for line in proc.stdout:  # Calibre prints lines like "34% Converting input to HTML..."
            tail = (tail + [line])[-40:]
            m = EBOOK_PCT_RE.match(line)
            if m:
                on_pct(max(0, min(99, int(m.group(1)))))
        proc.wait()
        state["current_proc"] = None
        if state["cancel"]:
            raise RuntimeError("Canceled")
        if proc.returncode != 0 or not os.path.exists(out_path):
            text = "".join(tail)
            if "DRM" in text:
                raise RuntimeError("This book is DRM-protected, so Calibre can't convert it.")
            lines = [l.strip() for l in tail if l.strip()]
            raise RuntimeError(lines[-1][:200] if lines else "ebook-convert failed")

    def convert_one(ffmpeg, item, preset, res_h, quality, fps):
        src = item["path"]
        base = os.path.splitext(os.path.basename(src))[0]
        ext = preset["ext"]
        out_dir = state["out_dir"]
        out_path = _unique_path(os.path.join(out_dir, f"{base}_converted.{ext}"))
        kind = preset["kind"]

        def set_pct(p):
            item["pct"] = p
            root.after(0, refresh_queue_list)

        src_ext = os.path.splitext(src)[1].lower()
        if kind == "pdf":  # pick the right engine from the file itself
            kind = "ebook" if _is_ebook(src) else "image"
        as_image = (kind == "image" and src_ext in IMAGE_EXTS | {".gif"}) or (kind == "gif" and src_ext in IMAGE_EXTS)

        try:
            if src_ext in IMAGE_EXTS and not as_image:
                raise RuntimeError("This is an image; pick an image format (PNG, JPG, WebP, GIF, PDF...).")
            if kind == "image" and not as_image:
                raise RuntimeError("This isn't an image; pick a video, audio or ebook format for it.")
            if (kind == "ebook") != _is_ebook(src):
                raise RuntimeError(
                    "This is an ebook; pick an ebook format (EPUB, AZW3, MOBI, PDF or TXT)."
                    if _is_ebook(src) else
                    "This isn't an ebook; pick a video or audio format for it.")
            if as_image:
                _convert_image(src, out_path, ext, res_h, quality)
            elif kind == "ebook":
                run_ebook_convert(src, out_path, set_pct)
            elif kind == "gif":
                duration = _probe_duration(ffmpeg, src)
                colors = GIF_COLORS[quality]
                vf_scale = f"scale=-2:{res_h}" if res_h else "scale=iw:ih"
                vf_fps = f"fps={fps}" if fps else "fps=12"
                palette_path = os.path.join(out_dir, f"._palette_{base}.png")
                palette_cmd = [
                    ffmpeg, "-y", "-i", src,
                    "-vf", f"{vf_fps},{vf_scale},palettegen=max_colors={colors}",
                    palette_path,
                ]
                run_with_progress(palette_cmd, None, lambda p: None)
                set_pct(10)
                gif_cmd = [
                    ffmpeg, "-y", "-i", src, "-i", palette_path,
                    "-filter_complex", f"{vf_fps},{vf_scale}[x];[x][1:v]paletteuse",
                    out_path,
                ]
                run_with_progress(gif_cmd, duration, lambda p: set_pct(10 + int(p * 0.9)))
                try:
                    os.remove(palette_path)
                except OSError:
                    pass
            elif kind == "video" and (preset.get("target") or preset.get("target_mb")):
                duration = _probe_duration(ffmpeg, src)
                target_mb = preset.get("target_mb") or state["target_mb"]
                v_kbps, a_kbps, scale_h = plan_target_size(duration, target_mb, res_h)
                limit_bytes = target_mb * 1024 * 1024
                plog = os.path.join(out_dir, f"._pass_{base}")
                try:
                    for attempt in range(2):
                        vf = []
                        if fps:
                            vf.append(f"fps={fps}")
                        if scale_h:
                            vf.append(f"scale=-2:min(ih\\,{scale_h})")
                        vf_args = ["-vf", ",".join(vf)] if vf else []
                        common = ["-c:v", "libx264", "-preset", "medium", "-b:v", f"{v_kbps}k",
                                  "-pix_fmt", "yuv420p", "-passlogfile", plog]
                        pass1 = [ffmpeg, "-y", "-i", src] + vf_args + common + ["-pass", "1", "-an", "-f", "null", _null_sink()]
                        pass2 = [ffmpeg, "-y", "-i", src] + vf_args + common + [
                            "-pass", "2", "-c:a", "aac", "-b:a", f"{a_kbps}k", "-movflags", "+faststart", out_path]
                        run_with_progress(pass1, duration, lambda p: set_pct(int(p * 0.5)))
                        run_with_progress(pass2, duration, lambda p: set_pct(50 + int(p * 0.5)))
                        size = os.path.getsize(out_path)
                        if size <= limit_bytes or attempt == 1:
                            break
                        # Came out a touch too big: shave the bitrate and go again.
                        v_kbps = max(40, int(v_kbps * (limit_bytes / size) * 0.94))
                finally:
                    for name in os.listdir(out_dir):
                        if name.startswith(f"._pass_{base}"):
                            try:
                                os.remove(os.path.join(out_dir, name))
                            except OSError:
                                pass
                if os.path.getsize(out_path) > limit_bytes:
                    item["note"] = f"ended up {os.path.getsize(out_path) / 1048576:.1f} MB — slightly over {target_mb:g} MB"
            elif kind == "audio":
                duration = _probe_duration(ffmpeg, src)
                cmd = build_audio_cmd(ffmpeg, src, out_path, preset, quality)
                run_with_progress(cmd, duration, set_pct)
            else:
                duration = _probe_duration(ffmpeg, src)
                cmd, used_gpu = build_video_cmd(ffmpeg, src, out_path, preset, res_h, quality, fps)
                try:
                    run_with_progress(cmd, duration, set_pct)
                except Exception:
                    # The GPU (AMF) encoder can be compiled into ffmpeg but
                    # still get rejected at run time (driver issue, wrong
                    # adapter, etc). Fall back to the CPU encoder once.
                    if not used_gpu:
                        raise
                    cpu_cmd, _ = build_video_cmd(
                        ffmpeg, src, out_path, preset, res_h, quality, fps, force_cpu=True,
                    )
                    run_with_progress(cpu_cmd, duration, set_pct)
        except Exception:
            # Canceled or failed mid-encode: don't leave a broken partial
            # file sitting in the output folder.
            try:
                if os.path.exists(out_path):
                    os.remove(out_path)
            except OSError:
                pass
            raise
        item["pct"] = 100
        state["last_out"] = out_path

    def queue_worker(preset_name, resolution_label, fps_label, quality):
        ffmpeg = _ffmpeg_path()
        preset = PRESETS[preset_name]
        res_h = RESOLUTIONS[resolution_label]
        fps = FPS_OPTIONS[fps_label]
        try:
            os.makedirs(state["out_dir"], exist_ok=True)
        except Exception as e:
            root.after(0, conversion_finished, str(e))
            return

        items = [it for it in state["queue"]]
        total = len(items)
        for i, item in enumerate(items):
            if state["cancel"]:
                item["status"] = "Canceled"
                continue
            item["status"] = "Converting"
            item["pct"] = 0
            root.after(0, refresh_queue_list)
            root.after(0, status.config, {"text": f"Converting {i + 1} of {total}: {os.path.basename(item['path'])}", "fg": theme.FG_MUTED})
            try:
                convert_one(ffmpeg, item, preset, res_h, quality, fps)
                item["status"] = "Canceled" if state["cancel"] else "Done"
            except Exception as e:
                item["status"] = "Canceled" if state["cancel"] else "Failed"
                item["error"] = str(e)
            root.after(0, refresh_queue_list)
        root.after(0, conversion_finished, None)

    def conversion_finished(fatal_error):
        state["running"] = False
        state["cancel"] = False
        convert_btn.config(state="normal")
        cancel_btn.config(state="disabled")
        progress_bar.config(value=0)
        if fatal_error:
            status.config(text=f"Conversion failed to start: {fatal_error}", fg=theme.DANGER)
            return
        done = sum(1 for it in state["queue"] if it["status"] == "Done")
        failed = sum(1 for it in state["queue"] if it["status"] == "Failed")
        canceled = sum(1 for it in state["queue"] if it["status"] == "Canceled")
        parts = [f"{done} done"]
        if failed:
            parts.append(f"{failed} failed")
        if canceled:
            parts.append(f"{canceled} canceled")
        message = f"Finished — {', '.join(parts)}. Saved to {state.get('out_dir', CONVERT_DIR)}"
        if failed:
            first = next(it for it in state["queue"] if it["status"] == "Failed")
            reason = [l.strip() for l in (first.get("error") or "").splitlines() if l.strip()]
            if reason:
                message = (f"Finished — {', '.join(parts)}. "
                           f"{os.path.basename(first['path'])}: {reason[-1][:160]}")
        status.config(text=message, fg=theme.DANGER if failed else theme.ACCENT)

    def poll_progress():
        # Drives the single progress bar off whichever item is currently
        # converting, without blocking the UI thread.
        if state["alive"] and state["running"]:
            current = next((it for it in state["queue"] if it["status"] == "Converting"), None)
            progress_bar.config(value=current["pct"] if current else 0)
            root.after(200, poll_progress)

    def convert_all():
        if state["running"]:
            return
        if not state["queue"]:
            status.config(text="Add at least one file to the queue first.", fg=theme.DANGER)
            return
        if PRESETS[format_var.get()].get("target"):
            try:
                mb = float(target_var.get().strip().lower().replace("mb", "").strip())
                if mb < 0.5:
                    raise ValueError
            except ValueError:
                status.config(text="Enter the target size as a number of MB, e.g. 25.", fg=theme.DANGER)
                return
            state["target_mb"] = mb
        out_dir = out_dir_var.get().strip() or CONVERT_DIR
        try:
            os.makedirs(out_dir, exist_ok=True)
        except Exception as e:
            status.config(text=f"Can't use that save folder: {e}", fg=theme.DANGER)
            return
        out_dir_var.set(out_dir)
        state["out_dir"] = out_dir
        for item in state["queue"]:
            item["status"] = "Queued"
            item["pct"] = 0
        refresh_queue_list()
        state["running"] = True
        state["cancel"] = False
        convert_btn.config(state="disabled")
        cancel_btn.config(state="normal")
        status.config(text="Starting conversion...", fg=theme.FG_MUTED)
        threading.Thread(
            target=queue_worker,
            args=(format_var.get(), resolution_var.get(), fps_var.get(), quality_var.get()),
            daemon=True,
        ).start()
        poll_progress()

    def cancel_all():
        if not state["running"]:
            return
        state["cancel"] = True
        proc = state["current_proc"]
        if proc is not None:
            try:
                proc.kill()  # stop now; the half-made file is deleted below
            except Exception:
                pass
        status.config(text="Canceling...", fg=theme.FG_MUTED)

    convert_btn = theme.Button(action_row, "Convert All", command=convert_all, kind="primary")
    convert_btn.pack(side="right", padx=3)
    _send_button(action_row, lambda: state.get("last_out"), text="Send to…").pack(side="right", padx=4)
    cancel_btn = theme.Button(action_row, "Cancel", command=cancel_all, kind="danger")
    cancel_btn.pack(side="right", padx=3)
    cancel_btn.config(state="disabled")

    # ------------------------------------------------------------------
    # Drag & drop, via the tkinterdnd2 package. See ai_upscaler.py for the
    # rationale -- this is a well-tested Tk extension, so a bad drop can't
    # take the app down; worst case, drag & drop just doesn't work and
    # "Add Files…" still does.
    # ------------------------------------------------------------------
    def _parse_dropped(data):
        try:
            return list(root.tk.splitlist(data))
        except Exception:
            return [p.strip("{}") for p in data.split()]

    def _on_drop_paths(paths):
        try:
            # Folders are searched; unsupported files and duplicates are skipped.
            media, _ = theme.expand_drop(paths, exts=tuple(ALL_EXTS))
            have = {os.path.normcase(q["path"]) for q in state["queue"]}
            fresh = [p for p in media if os.path.normcase(p) not in have]
            add_paths(fresh)
            unsupported = [p for p in paths if os.path.isfile(p) and not p.lower().endswith(tuple(ALL_EXTS))]
            if not media:
                status.config(text="Nothing dropped was a supported image, audio, video or ebook file.", fg=theme.DANGER)
            elif unsupported:
                status.config(text=f"Added {len(fresh)}; skipped {len(unsupported)} unsupported file(s).", fg=theme.FG_MUTED)
        except Exception as e:
            status.config(text=f"Drop failed: {e}", fg=theme.DANGER)

    def _enable_file_drop():
        if not container.winfo_exists():
            return
        if theme.enable_drop(root, [container], _on_drop_paths, highlight=container) is None:
            status.config(text="Drag & drop is not available right now. \u201cAdd Files…\u201d still works.", fg=theme.DANGER)

    root.after(200, _enable_file_drop)

    def cleanup():
        state["alive"] = False
        if state["running"]:
            state["cancel"] = True
            proc = state["current_proc"]
            if proc is not None:
                try:
                    proc.kill()  # stop now; the half-made file is deleted below
                except Exception:
                    pass

    # Files sent here from other tools ("Send to...").
    container.receive_paths = lambda paths: root.after(350, lambda: _on_drop_paths(paths))
    def put_list(items):
        state["queue"][:] = items
        refresh_queue_list()

    history(queue_btns, lambda: list(state["queue"]), put_list)

    stop_page = aio_paths.watch_inputs("Converter", container,
                                       lambda: [i["path"] for i in state["queue"]],
                                       add_paths, cleanup)
    return container, stop_page


def receive(page, paths):
    accepted = ('.aac', '.avi', '.azw', '.azw3', '.bmp', '.cbr', '.cbz', '.docx', '.epub', '.fb2', '.flac', '.flv', '.gif', '.htm', '.html', '.ico', '.jpeg', '.jpg', '.lit', '.m4a', '.m4v', '.mkv', '.mobi', '.mov', '.mp3', '.mp4', '.mts', '.odt', '.ogg', '.pdb', '.pdf', '.png', '.rtf', '.tif', '.tiff', '.ts', '.txt', '.wav', '.webm', '.webp', '.wma', '.wmv')
    good = [p for p in paths if os.path.isfile(p) and p.lower().endswith(accepted)]
    if len(good) < len(paths):
        from tkinter import messagebox
        messagebox.showinfo("Not added", "Some files are not a type this app opens.", parent=page)
    if good:
        page.receive_paths(good)
