"""Audacity-style multi-track audio editor for the All-In-One Hub.

The editor intentionally stays dependency-light: NumPy/SoundFile handle the
editable audio buffers and SoundCard handles preview playback.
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

import os
import subprocess
import json
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog

import numpy as np
import soundfile as sf

import theme
from aio_filedialog import Sheet
from aio_paths import tool_dir
import aio_djinn
aio_pick = _aio_pick

# Import soundcard once, up front, on the main thread. Its internal COM
# setup (soundcard._COMLibrary) runs a single time at import and is tied to
# whichever thread imports it first. Doing that here (main thread) instead
# of inside a playback worker thread avoids a collision where a worker
# thread's own CoInitializeEx call (see AudioEditor.play -> worker()) and
# soundcard's first-ever internal CoInitializeEx call land on the same
# thread back-to-back; the second call then returns S_FALSE (already
# initialized), which soundcard mis-reports as a fatal "Error 0x100000001".
try:
    import soundcard as _sc_preload  # noqa: F401
except Exception:
    pass

try:
    from tkinterdnd2 import DND_FILES
except Exception:
    DND_FILES = None

MAX_HISTORY = 30
TRACK_H = 168
HEADER_W = 215
TIMELINE_H = 34


def _duration(samples: int, sr: int) -> float:
    return samples / max(1, sr)


def _fmt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    m = int(seconds // 60)
    s = seconds - m * 60
    return f"{m:02d}:{s:06.3f}"


def _read_audio(path: str):
    """Read normal formats with SoundFile, then fall back to bundled FFmpeg.

    The FFmpeg fallback makes common MP3/M4A files usable even on libsndfile
    builds that do not include those decoders.
    """
    try:
        return sf.read(path, dtype="float32", always_2d=False)
    except Exception as first_error:
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            raise first_error
        # Decode to signed 16-bit stereo PCM. The project keeps float32 audio
        # internally, so this is only an interchange format for the decoder.
        cmd = [
            ffmpeg, "-v", "error", "-i", path,
            "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "2", "-ar", "44100", "-",
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"SoundFile failed: {first_error}\nFFmpeg failed: {err or 'unknown decoder error'}")
        raw = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        return raw.reshape(-1, 2), 44100


def _as_float_audio(data) -> np.ndarray:
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 1:
        return arr
    if arr.ndim == 2:
        return arr
    raise ValueError("Unsupported audio channel layout")


def _resample(data: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(data) == 0:
        return data.astype(np.float32, copy=False)
    new_len = max(1, int(round(len(data) * dst_sr / src_sr)))
    old_x = np.linspace(0.0, 1.0, len(data), endpoint=False)
    new_x = np.linspace(0.0, 1.0, new_len, endpoint=False)
    if data.ndim == 1:
        return np.interp(new_x, old_x, data).astype(np.float32)
    out = np.empty((new_len, data.shape[1]), dtype=np.float32)
    for c in range(data.shape[1]):
        out[:, c] = np.interp(new_x, old_x, data[:, c])
    return out


def _mono(data: np.ndarray) -> np.ndarray:
    if data.ndim == 1:
        return data
    return np.mean(data, axis=1)


def _stereo(data: np.ndarray) -> np.ndarray:
    if data.ndim == 1:
        return np.column_stack((data, data)).astype(np.float32, copy=False)
    if data.shape[1] == 1:
        return np.repeat(data, 2, axis=1).astype(np.float32, copy=False)
    return data[:, :2].astype(np.float32, copy=False)


def _attach_tooltip(widget, text):
    """Minimal hover tooltip, used to show a track's full name when it has
    been truncated in the header to keep the delete/× button on-screen."""
    state = {"tip": None}

    def show(_event=None):
        if state["tip"] is not None:
            return
        try:
            x = widget.winfo_rootx() + 12
            y = widget.winfo_rooty() + widget.winfo_height() + 6
        except tk.TclError:
            return
        tip = tk.Toplevel(widget)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x}+{y}")
        theme.Label(
            tip, text=text, bg=theme.BG_RAISED, fg=theme.FG, font=(theme.FONT_FAMILY, 8),
            padx=6, pady=3, relief="solid", borderwidth=1,
        ).pack()
        state["tip"] = tip

    def hide(_event=None):
        if state["tip"] is not None:
            try:
                state["tip"].destroy()
            except tk.TclError:
                pass
            state["tip"] = None

    widget.bind("<Enter>", show, add="+")
    widget.bind("<Leave>", hide, add="+")
    widget.bind("<Destroy>", hide, add="+")


class _ClipSlot:
    """Read/write handle to one clip on a track.

    A track keeps its first clip in track["audio"] (the "primary" clip) and any
    clips moved onto it in track["clips"]. Edit tools use this handle so they
    work on either kind without caring which it is.
    """

    def __init__(self, track, clip=None):
        self.track = track
        self.clip = clip

    @property
    def _d(self):
        return self.track if self.clip is None else self.clip

    @property
    def audio(self):
        return self._d["audio"]

    @audio.setter
    def audio(self, value):
        self._d["audio"] = value

    @property
    def start(self):
        return int(self._d.get("start_sample", 0))

    @start.setter
    def start(self, value):
        self._d["start_sample"] = max(0, int(value))

    @property
    def name(self):
        return self._d.get("name", self.track.get("name", "Audio"))


# ---- draft: written only after a real edit by the person
def _draft_write(path, data):
    arrays = []
    def pack(o):
        if isinstance(o, np.ndarray):
            arrays.append(o)
            return {"__a": len(arrays) - 1}
        return o.item()
    meta = json.dumps(data, default=pack)
    tmp = "%s.%d.tmp" % (path, time.time_ns())
    with open(tmp, "wb") as fh:
        np.savez(fh, meta=np.array(meta), **{"a%d" % i: a for i, a in enumerate(arrays)})
    os.replace(tmp, path)


def _draft_read(path):
    with np.load(path, allow_pickle=False) as z:
        return json.loads(str(z["meta"]), object_hook=lambda d: z["a%d" % d["__a"]] if "__a" in d else d)


class AudioEditor:
    _draft_after = None

    def _draft_path(self):
        return str(tool_dir("Audio Editor", "Draft") / "draft.npz")

    def _touch(self):
        if self._draft_after:
            self.root.after_cancel(self._draft_after)
        self._draft_after = self.root.after(1500, self._save_draft)

    def _save_draft(self):
        self._draft_after = None
        if not self.tracks:
            return  # never replace saved work with an empty project
        data = {"sr": self.project_sr, "tracks": self._capture_state(),
                "opened": sorted(getattr(self, "opened_files", set()))}
        try:
            _draft_write(self._draft_path(), data)
        except Exception as e:
            self.set_status(f"Could not save your draft: {e}", "error")

    def _load_draft(self):
        path = self._draft_path()
        if not os.path.exists(path):
            return
        try:
            data = _draft_read(path)
            self.project_sr = data["sr"]
            self.opened_files = set(data["opened"])
            self.view_samples = max(t["start_sample"] + len(t["audio"]) for t in data["tracks"]) or 1
            self.view_start_sample = 0
            self.active_track = 0
            self._restore_snapshot(data["tracks"])
        except Exception as e:
            os.replace(path, path + ".bad")  # keep it, don't write over it
            self.set_status(f"Could not restore your draft: {e}", "error")

    def __init__(self, parent, root):
        self.root = root
        self._own_binds = []
        self.frame = theme.Frame(parent)
        self.tracks: list[dict] = []
        self.active_track = 0
        self.selected_tracks = set()
        self.sel_a = None
        self.sel_b = None
        self.cursor_sample = 0
        self.dragging = False
        self.drag_track = None
        self.clip_dragging = False
        self.clip_drag_track = None
        self.clip_drag_start_x = 0
        self.clip_drag_start_offset = 0
        self.clip_drag_original_order = None
        self.clip_drag_target_track = None
        self.clip_drag_source_object = None
        self.clip_drag_source_clip = None
        self.clip_snap_threshold_px = 14
        self.clip_snap_sample = None
        self.clip_snap_track = None
        self.clipboard = None
        self.clipboard_channels = 1
        # Tool modes: "pointer" (move), "ibeam" (select), "razor" (split)
        self.tool_mode = "pointer"
        self._tool_btns = {}
        self.history = []
        self.redo_stack = []
        self.play_stop = threading.Event()
        self.play_thread = None
        self.play_started_at = 0.0
        self.play_start_sample = 0
        self.play_end_sample = 0
        self.is_playing = False
        self.play_cursor_seconds = 0.0
        self._scrubbing = False
        self._timeline_playhead_id = None   # canvas item id of the red line on the ruler
        self._wave_playhead_ids = {}       # track_index -> canvas item id
        self.row_canvases = []
        self.row_frames = []
        self.row_headers = []
        self.status_var = tk.StringVar(value="Drag an audio file here, or click Open.")
        self.time_var = tk.StringVar(value="00:00.000")
        self.selection_var = tk.StringVar(value="Selection: —")
        self.project_sr = 44100
        self.timeline_width = 1000
        # Keep the timeline scale stable while clips are moved.  The old
        # implementation used total_samples() for the display scale, so
        # moving a clip to the right increased the denominator and made the
        # waveform appear to shrink as it was dragged.
        self.view_samples = 0
        self.view_start_sample = 0

        self._history_lock = False
        self._drag_snapshot = None
        # (track, sample) of the last click on a clip. Paste goes into that clip;
        # with no such click, paste creates a new track instead.
        self.paste_point = None
        self._dnd_bound = False
        self._build()
        self._enable_drop()
        self._load_draft()
        self.frame.bind("<Destroy>", self._unbind_own, add="+")
        # Root-scoped bindings keep dragging across waveform rows.
        self._bind_own("<B1-Motion>", self._global_mouse_drag)
        self._bind_own("<ButtonRelease-1>", self._global_mouse_up)
        self._bind_shortcuts()

    def set_status(self, text, kind="muted"):
        colors = {
            "muted": theme.FG_MUTED, "info": theme.INFO,
            "success": theme.ACCENT, "warning": theme.DANGER, "error": theme.DANGER,
        }
        self.status_var.set(text)
        if getattr(self, "status_label", None) is not None:
            self.status_label.config(fg=colors.get(kind, theme.FG_MUTED))

    # ------------------------------------------------------------------ UI
    def _menu(self, items):
        menu = tk.Menu(self.root, tearoff=False, bg=theme.BG_PANEL, fg=theme.FG,
                       activebackground=theme.ACCENT, activeforeground=theme.FG_ON_ACCENT)
        for label, cmd in items:
            menu.add_command(label=label, command=cmd)
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _button_group(self, row, specs):
        """A cluster of same-sized buttons, packed left on `row`, no caption."""
        wrap = theme.Frame(row)
        wrap.pack(side="left")
        buttons = {}
        for text, cmd, *rest in specs:
            kind = rest[0] if rest else "default"
            btn = theme.Button(wrap, text, command=cmd, kind=kind, size=9, padx=7, pady=4)
            btn.pack(side="left", padx=(0, 2))
            buttons[text] = btn
        return buttons

    def _separator(self, row):
        line = theme.Frame(row, width=1, bg=theme.BORDER)
        line.pack(side="left", fill="y", padx=(4, 6), pady=2)

    def _build(self):
        toolbar = theme.Panel(self.frame)
        toolbar.pack(fill="x", padx=8, pady=(8, 5))

        # One row: file and playback, tools, history, menus; saving on the right
        row = theme.Frame(toolbar)
        row.pack(fill="x", padx=6, pady=6)
        save_wrap = theme.Frame(row)
        save_wrap.pack(side="right")
        _send_button(save_wrap, lambda: getattr(self, "last_saved", None),
                               text="Send to…").pack(side="left", padx=(0, 4))
        self._save_button = theme.Button(save_wrap, "Save…", command=self.save_mix, kind="primary", size=9,
                                         padx=7, pady=4)
        self._save_button.pack(side="left")

        self._button_group(row, [("Open", self.open_menu, "primary"), ("Clear", self.clear_project),
                                 ("⏯ Play", lambda: self._shortcut_space(None))])
        self._separator(row)
        self._tool_btns = {}
        for mode, label in (("pointer", "Move"), ("ibeam", "Select")):
            btn = theme.Button(row, label, command=lambda m=mode: self._set_tool(m), size=9, padx=7, pady=4)
            btn.pack(side="left", padx=(0, 2))
            btn.bind("<Enter>", lambda e, m=mode: self._tool_btn_hover(m, True))
            btn.bind("<Leave>", lambda e, m=mode: self._tool_btn_hover(m, False))
            self._tool_btns[mode] = btn
        self._update_tool_buttons()
        self._button_group(row, [("Split", self.split_track)])
        self._separator(row)
        self._button_group(row, [("Undo", self.undo), ("Redo", self.redo)])
        self._separator(row)
        self._button_group(row, [
            ("Edit ▾", lambda: self._menu([
                ("Cut", self.cut), ("Copy", self.copy), ("Paste", self.paste),
                ("Delete selection", self.delete_selection), ("Trim to selection", self.trim_to_selection),
                ("Silence selection", self.silence_selection), ("Add silence…", self.add_silence),
                ("Duplicate track", self.duplicate_track), ("Add track…", self.add_track_dialog),
                ("Select all", lambda: self._shortcut_select_all(None)),
                ("Clear selection", self.clear_selection)])),
            ("Effects ▾", lambda: self._menu([
                ("Amplify…", self.amplify), ("Normalize", self.normalize),
                ("Denoise…", self.denoise)])),
        ])

        # Timeline header, roughly matching the compact Audacity layout.
        timeline_wrap = theme.Panel(self.frame)
        timeline_wrap.pack(fill="x", padx=8, pady=(0, 3))
        self.timeline = theme.Canvas(
            timeline_wrap, height=TIMELINE_H, bg=theme.BG, highlightthickness=1,
            highlightbackground=theme.BORDER
        )
        self.timeline.pack(fill="x", padx=(HEADER_W, 0))
        self.timeline.bind("<Configure>", lambda e: self._redraw_all())
        self.timeline.bind("<Button-1>", self._timeline_seek)
        self.timeline.bind("<B1-Motion>", self._timeline_drag)
        self.timeline.bind("<ButtonRelease-1>", self._timeline_release)

        info = theme.Panel(self.frame)
        info.pack(fill="x", padx=8, pady=(0, 5))
        theme.Label(info, textvariable=self.time_var, size=11, bold=True).pack(side="left", padx=10, pady=5)
        theme.Label(info, textvariable=self.selection_var, muted=True).pack(side="left", padx=10)
        self.status_label = theme.Label(info, textvariable=self.status_var, muted=True)
        self.status_label.pack(side="right", padx=10)

        # Scrollable track area.
        outer = theme.Frame(self.frame)
        outer.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.track_scroll = tk.Scrollbar(outer, orient="vertical", command=self._yview)
        self.track_scroll.pack(side="right", fill="y")
        self.track_canvas = theme.Canvas(
            outer, bg=theme.BG_CANVAS, highlightthickness=1,
            highlightbackground=theme.BORDER, yscrollcommand=self.track_scroll.set
        )
        self.track_canvas.pack(side="left", fill="both", expand=True)
        self.track_inner = theme.Frame(self.track_canvas, bg=theme.BG_CANVAS)
        self.track_window = self.track_canvas.create_window((0, 0), window=self.track_inner, anchor="nw")
        self.track_inner.bind("<Configure>", self._inner_configure)
        self.track_canvas.bind("<Configure>", self._track_canvas_configure)

        hint = theme.Label(
            self.track_inner,
            text="No tracks yet — drop audio files here or click Open.",
            muted=True,
        )
        hint.pack(fill="x", pady=30)
        self.empty_hint = hint

        status = theme.Panel(self.frame)
        status.pack(fill="x", padx=8, pady=(0, 8))
        theme.Label(status, text="Esc: cancel selection   Ctrl+X/C/V: cut/copy/paste   Ctrl+Z/Y: undo/redo   Space: play/stop", muted=True).pack(side="left", padx=10, pady=6)

    def _inner_configure(self, _event=None):
        self.track_canvas.configure(scrollregion=self.track_canvas.bbox("all"))

    def _track_canvas_configure(self, event):
        self.track_canvas.itemconfigure(self.track_window, width=max(1, event.width))
        self._redraw_all()

    def _yview(self, *args):
        self.track_canvas.yview(*args)
        for c in self.row_canvases:
            c.yview_moveto(self.track_canvas.yview()[0])

    # ------------------------------------------------------------- drag/drop
    def _enable_drop(self):
        # every widget in the editor takes drops, including tracks added later
        self._rescan_drop = theme.enable_drop(self.root, [self.frame], self._on_drop)

    def _on_drop(self, paths):
        # Dropped folders are searched for audio files too.
        audio_paths, _ = theme.expand_drop(
            [p for p in paths if os.path.exists(p)], exts=AUDIO_OPEN_EXTS)
        if not audio_paths:
            self.set_status("Dropped item is not a supported audio file.", "warning")
            return
        if not self.tracks:
            self._load_path(audio_paths[0], replace=True)
            audio_paths = audio_paths[1:]
        for p in audio_paths:
            self._load_path(p, replace=False)

    @staticmethod
    def _looks_audio(path):
        return os.path.splitext(path)[1].lower() in AUDIO_OPEN_EXTS

    # ------------------------------------------------------------- shortcuts
    def _bind_shortcuts(self):
        bindings = [
            ("<Control-x>", self._shortcut_cut),
            ("<Control-c>", self._shortcut_copy),
            ("<Control-v>", self._shortcut_paste),
            ("<Control-z>", self._shortcut_undo),
            ("<Control-y>", self._shortcut_redo),
            ("<Delete>", self._shortcut_delete),
            ("<Escape>", self._shortcut_escape),
            ("<space>", self._shortcut_space),
            ("<Control-a>", self._shortcut_select_all),
        ]
        for seq, func in bindings:
            try:
                self._bind_own(seq, func)
            except Exception:
                pass

    def _shortcut_cut(self, _e): self.cut(); return "break"
    def _shortcut_copy(self, _e): self.copy(); return "break"
    def _shortcut_paste(self, _e): self.paste(); return "break"
    def _shortcut_undo(self, _e): self.undo(); return "break"
    def _shortcut_redo(self, _e): self.redo(); return "break"
    def _shortcut_delete(self, _e): self.delete_selection(); return "break"
    def _shortcut_escape(self, _e): self.clear_selection(); return "break"
    def _shortcut_space(self, _e):
        self.play() if not self.is_playing else self.stop()
        return "break"
    def _shortcut_select_all(self, _e):
        if self.active_data() is not None:
            self.selected_tracks = set(range(len(self.tracks)))
            self.sel_a, self.sel_b = 0, self.total_samples()
            self._update_info(); self._redraw_all()
        return "break"

    # ----------------------------------------------------------- track utils
    def active_data(self):
        if not self.tracks:
            return None
        self.active_track = max(0, min(self.active_track, len(self.tracks) - 1))
        return self.tracks[self.active_track]["audio"]

    def _track_clips(self, track):
        """Return all independent clips currently contained in a track."""
        clips = [{"audio": track.get("audio", np.array([], dtype=np.float32)),
                  "start_sample": int(track.get("start_sample", 0)),
                  "name": track.get("name", "Audio"),
                  "primary": True}]
        for c in track.get("clips", []):
            clips.append(c)
        return [c for c in clips if len(c.get("audio", [])) > 0]

    def _clip_start(self, clip):
        return int(clip.get("start_sample", 0))

    def _set_clip_start(self, track, clip, value):
        value = max(0, int(value))
        if clip.get("primary"):
            track["start_sample"] = value
        else:
            clip["start_sample"] = value

    def _clip_track_index(self, clip):
        for i, t in enumerate(self.tracks):
            if clip.get("primary") and clip.get("track_id") is t:
                return i
            if not clip.get("primary"):
                for c in t.get("clips", []):
                    if c is clip:
                        return i
        return None

    def total_samples(self):
        if not self.tracks:
            return 0
        ends = []
        for t in self.tracks:
            for c in self._track_clips(t):
                ends.append(self._clip_start(c) + len(c["audio"]))
        return max(ends, default=0)

    def _capture_state(self):
        """Full copy of everything an edit can change (audio, clips, mixer settings)."""
        snap = []
        for t in self.tracks:
            snap.append({
                "audio": t["audio"].copy(),
                "name": t["name"],
                "path": t.get("path"),
                "start_sample": int(t.get("start_sample", 0)),
                "volume": t.get("volume", 0.0),
                "mute": t.get("mute", False),
                "solo": t.get("solo", False),
                "pan": t.get("pan", 0.0),
                "clips": [
                    {"audio": c["audio"].copy(),
                     "start_sample": int(c.get("start_sample", 0)),
                     "name": c.get("name", "Audio")}
                    for c in t.get("clips", [])
                ],
            })
        return snap

    def _push_history(self, snap):
        """Record a previously captured state as an undo step."""
        if self._history_lock or snap is None:
            return
        self._touch()
        self.history.append(snap)
        if len(self.history) > MAX_HISTORY:
            self.history.pop(0)
        self.redo_stack.clear()

    def _snapshot(self):
        """Capture the current state and record it as an undo step."""
        if self._history_lock:
            return
        self._push_history(self._capture_state())

    def _restore_snapshot(self, snap):
        self.tracks = []
        for s in snap:
            self.tracks.append({
                "audio": s["audio"].copy(),
                "name": s["name"],
                "path": s.get("path"),
                "start_sample": int(s.get("start_sample", 0)),
                "volume": s.get("volume", 0.0),
                "mute": s.get("mute", False),
                "solo": s.get("solo", False),
                "pan": s.get("pan", 0.0),
                "clips": [
                    {"audio": c["audio"].copy(),
                     "start_sample": int(c.get("start_sample", 0)),
                     "name": c.get("name", "Audio")}
                    for c in s.get("clips", [])
                ],
            })
        last = max(0, len(self.tracks) - 1)
        self.active_track = min(self.active_track, last)
        # Selection and drag state refer to the old layout; drop them.
        self.selected_tracks = {i for i in self.selected_tracks if i < len(self.tracks)}
        self.sel_a = self.sel_b = None
        self.paste_point = None
        self.clip_dragging = False
        self.clip_drag_source_clip = None
        self.clip_drag_source_object = None
        self.clip_snap_sample = None
        self.clip_snap_track = None
        self.cursor_sample = int(min(self.cursor_sample, self.total_samples()))
        self._rebuild_tracks()

    def _load_path(self, path, replace=False):
        opening = not self.tracks
        self._load_file(path, replace)
        if opening and self._draft_after:  # opening a file is not an edit
            self.root.after_cancel(self._draft_after)
            self._draft_after = None

    def _load_file(self, path, replace):
        if not path.lower().endswith(AUDIO_OPEN_EXTS):
            from tkinter import messagebox
            messagebox.showinfo("Not added", os.path.basename(path) + " is not a type this app opens.", parent=self.frame)
            return
        self.__dict__.setdefault("opened_files", set()).add(os.path.normcase(os.path.realpath(path)))
        try:
            data, sr = _read_audio(path)
            data = _as_float_audio(data)
            if replace or not self.tracks:
                self.project_sr = sr
            elif sr != self.project_sr:
                data = _resample(data, sr, self.project_sr)
                sr = self.project_sr
            track = {
                "audio": data,
                "name": os.path.basename(path),
                "path": path,
                "start_sample": 0,
                "volume": 0.0,
                "mute": False,
                "solo": False, "pan": 0.0,
            }
            if replace:
                self._snapshot() if self.tracks else None
                self.view_samples = len(data)
                self.view_start_sample = 0
                self.tracks = [track]
                self.active_track = 0
                self.history.clear()
                self.redo_stack.clear()
            else:
                self._snapshot()
                self.tracks.append(track)
                self.view_samples = max(1, int(self.view_samples) or self.total_samples())
                self.active_track = len(self.tracks) - 1
            self.sel_a = self.sel_b = None
            self.cursor_sample = min(self.cursor_sample, self.total_samples())
            self._rebuild_tracks()
            self.set_status(f"Loaded {os.path.basename(path)}", "success")
        except Exception as e:
            self.set_status(f"Could not open this file: {e}", "error")

    def open_menu(self):
        """Open one file, several files, or every audio file in a folder."""
        aio_pick.popup(self.root, [("Files…", self.open_file), ("Folder…", self.open_folder)])

    def open_folder(self):
        paths = aio_pick.pick_folder(self.root, AUDIO_OPEN_EXTS, what="audio files")
        if paths and aio_pick.confirm_many(self.root, len(paths), "audio files"):
            self._open_paths(paths)

    def open_file(self):
        paths = filedialog.askopenfilenames(
            filetypes=[("Audio files", "*.wav *.flac *.ogg *.aiff *.aif *.au *.mp3 *.m4a"),]
        )
        if paths:
            self._open_paths(paths)

    def _open_paths(self, paths):
        # Only replace the whole project when there was nothing loaded yet.
        # Previously this always replaced on the first picked file, which
        # silently wiped out any tracks you'd already added.
        first_replace = not bool(self.tracks)
        self._load_path(paths[0], replace=first_replace)
        for p in paths[1:]:
            self._load_path(p, replace=False)

    def add_track_dialog(self):
        path = filedialog.askopenfilename(
            filetypes=[("Audio files", "*.wav *.flac *.ogg *.aiff *.aif *.au *.mp3 *.m4a"),]
        )
        if path:
            self._load_path(path, replace=not bool(self.tracks))

    # ------------------------------------------------------------ track UI
    def _rebuild_tracks(self):
        if getattr(self, "_rescan_drop", None):
            self.root.after_idle(self._rescan_drop)
        for w in self.row_frames:
            w.destroy()
        self.row_frames.clear()
        self.row_headers.clear()
        self.row_canvases.clear()
        if getattr(self, "empty_hint", None) is not None:
            try:
                self.empty_hint.destroy()
            except tk.TclError:
                pass
            self.empty_hint = None
        if not self.tracks:
            self.empty_hint = theme.Label(self.track_inner, text="No tracks yet — drop audio files here or click Open.", muted=True)
            self.empty_hint.pack(fill="x", pady=30)
            self._redraw_all()
            return

        for i, track in enumerate(self.tracks):
            row = theme.Frame(self.track_inner, bg=theme.BG_CANVAS, height=TRACK_H)
            row.pack(fill="x", pady=(0, 2))
            row.pack_propagate(False)
            header = theme.Panel(row, width=HEADER_W)
            header.pack(side="left", fill="y")
            header.pack_propagate(False)
            wave = theme.Canvas(row, height=TRACK_H, bg=theme.BG_CARD, highlightthickness=1, highlightbackground=theme.BORDER)
            wave.pack(side="left", fill="both", expand=True)
            title_row = theme.Frame(header)
            title_row.pack(fill="x", padx=6, pady=(6, 3))
            del_btn = theme.Button(title_row, "×", command=lambda idx=i: self.remove_track(idx), kind="danger", size=10, padx=9, pady=4)
            del_btn.pack(side="left")
            btn = theme.Button(title_row, f"#{i+1}", command=lambda idx=i: self.set_active(idx))
            btn.pack(side="left", padx=(4, 0))
            track_name = track["name"]
            display_name = track_name if len(track_name) <= 16 else track_name[:14] + "…"
            name_label = theme.Label(title_row, text=display_name, size=9, bold=True, anchor="w")
            name_label.pack(side="left", fill="x", expand=True, padx=6)
            if display_name != track_name:
                _attach_tooltip(name_label, track_name)

            reorder_row = theme.Frame(header)
            reorder_row.pack(fill="x", padx=6, pady=(0, 2))
            theme.Button(
                reorder_row, "▲ Up", command=lambda idx=i: self.move_track_up(idx), size=8, padx=6, pady=2,
                state=("normal" if i > 0 else "disabled"),
            ).pack(side="left", padx=(0, 4))
            theme.Button(
                reorder_row, "▼ Down", command=lambda idx=i: self.move_track_down(idx), size=8, padx=6, pady=2,
                state=("normal" if i < len(self.tracks) - 1 else "disabled"),
            ).pack(side="left")

            controls = theme.Frame(header)
            controls.pack(fill="x", padx=6, pady=2)
            mute = theme.Button(controls, "Mute", command=lambda idx=i: self.toggle_mute(idx), kind="danger" if track["mute"] else "default", size=9, padx=8, pady=4)
            mute.pack(side="left", padx=(0, 4))
            solo = theme.Button(controls, "Solo", command=lambda idx=i: self.toggle_solo(idx), kind="info" if track["solo"] else "default", size=9, padx=8, pady=4)
            solo.pack(side="left")

            db_var = tk.DoubleVar(value=track.get("volume", 0.0))
            track["db_var"] = db_var
            db_label = theme.Label(controls, text=f"{db_var.get():+.1f} dB", muted=True, size=9)
            db_label.pack(side="right")
            db_scale = theme.Scale(
                header, from_=-24, to=24, resolution=0.5, orient="horizontal",
                length=190, variable=db_var, showvalue=False,
                command=lambda value, idx=i, lab=db_label: self._set_track_db(idx, value, lab),
            )
            db_scale.pack(anchor="center", pady=(0, 1))

            pan_var = tk.DoubleVar(value=track.get("pan", 0.0))
            track["pan_var"] = pan_var
            pan_label = theme.Label(controls, text="C", muted=True, size=8)
            pan_label.pack(side="right", padx=(4, 0))
            pan_scale = theme.Scale(
                header, from_=-1, to=1, resolution=0.01, orient="horizontal",
                length=190, variable=pan_var, showvalue=False,
                command=lambda value, idx=i, lab=pan_label: self._set_track_pan(idx, value, lab),
            )
            pan_scale.pack(anchor="center", pady=(0, 4))

            status = theme.Label(header, text=f"{len(track['audio']) / self.project_sr:.2f}s", muted=True, size=8)
            status.pack(anchor="w", padx=8, pady=(0, 4))

            wave.bind("<Button-1>", lambda e, idx=i, cv=wave: self._mouse_down(idx, cv, e))
            wave.bind("<B1-Motion>", self._global_mouse_drag, add="+")
            wave.bind("<ButtonRelease-1>", self._global_mouse_up, add="+")
            # Give the whole row a motion/release path. This is important when
            # the pointer leaves the waveform and crosses the track header.
            row.bind("<B1-Motion>", self._global_mouse_drag, add="+")
            row.bind("<ButtonRelease-1>", self._global_mouse_up, add="+")
            header.bind("<B1-Motion>", self._global_mouse_drag, add="+")
            header.bind("<ButtonRelease-1>", self._global_mouse_up, add="+")
            wave.bind("<Control-MouseWheel>", lambda e, cv=wave: self._zoom_at(cv, e))
            wave.bind("<Control-Button-4>", lambda e, cv=wave: self._zoom_at(cv, type("E", (), {"x": e.x, "delta": 120})()))
            wave.bind("<Control-Button-5>", lambda e, cv=wave: self._zoom_at(cv, type("E", (), {"x": e.x, "delta": -120})()))
            # The canvas that received the mouse-down normally keeps receiving
            # B1-Motion events, so a drag cannot naturally cross into another
            # canvas.  Global drag handling below follows the pointer instead.
            wave.bind("<Double-Button-1>", lambda e, idx=i: self.set_active(idx))
            wave.bind("<Button-3>", lambda e, idx=i: self._show_track_context_menu(idx, e))

            self.row_frames.append(row)
            self.row_headers.append(header)
            self.row_canvases.append(wave)

        self._redraw_all()
        self.root.after(20, self._redraw_all)

    def _show_track_context_menu(self, index, event):
        """Show editing commands for the highlighted track/selection."""
        if not self.tracks:
            return

        # Right-clicking a highlighted track keeps the current multi-track
        # selection.  If it is not highlighted, make that track the active
        # selection so the context menu behaves naturally.
        if index not in self.selected_tracks:
            self.active_track = index
            self.selected_tracks = {index}

        try:
            cv = self.row_canvases[index]
            click_s = self._x_to_sample(event.x, max(1, cv.winfo_width()))
            self.paste_point = (self.tracks[index], click_s) if self._slot_at(index, click_s) else None
        except Exception:
            self.paste_point = None

        menu = tk.Menu(self.root, tearoff=False)
        has_sel = self.has_selection()
        menu.add_command(label="Copy", command=lambda idx=index: self._context_copy(idx), state="normal" if has_sel else "disabled")
        menu.add_command(label="Cut", command=lambda: self.cut(), state="normal" if has_sel else "disabled")
        menu.add_command(label="Silence", command=lambda: self.silence_selection(), state="normal" if has_sel else "disabled")
        menu.add_separator()
        menu.add_command(label="Paste", command=lambda idx=index: self._context_paste(idx), state="normal" if self.clipboard is not None else "disabled")
        menu.add_separator()
        menu.add_command(label="Delete Selection", command=lambda: self.delete_selection(), state="normal" if has_sel else "disabled")
        menu.add_separator()
        menu.add_command(label="Move Track Up", command=lambda idx=index: self.move_track_up(idx), state="normal" if index > 0 else "disabled")
        menu.add_command(label="Move Track Down", command=lambda idx=index: self.move_track_down(idx), state="normal" if index < len(self.tracks) - 1 else "disabled")
        menu.add_command(label="Delete Track", command=lambda idx=index: self.remove_track(idx))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _context_copy(self, index):
        """Copy the selected time range from the track that was right-clicked."""
        old = self.active_track
        self.active_track = index
        try:
            self.copy()
        finally:
            self.active_track = old
            self._redraw_all()

    def _context_paste(self, index):
        """Paste into the track that was right-clicked."""
        old = self.active_track
        self.active_track = index
        try:
            self.paste()
        finally:
            self.active_track = index
            self._redraw_all()

    def set_active(self, index):
        if not self.tracks:
            return
        self.active_track = max(0, min(index, len(self.tracks) - 1))
        self._redraw_all()
        self.set_status(f"Active track: {self.tracks[self.active_track]['name']}")

    def remove_track(self, index):
        if not self.tracks:
            return
        self.stop()
        self._snapshot()
        self.tracks.pop(index)
        self.active_track = min(self.active_track, max(0, len(self.tracks) - 1))
        self.selected_tracks = {i for i in self.selected_tracks if i != index}
        self.selected_tracks = {
            (i - 1 if i > index else i)
            for i in self.selected_tracks
            if i < len(self.tracks)
        }
        self.sel_a = self.sel_b = None
        self._rebuild_tracks()
        self.set_status("Track removed")

    def _swap_track_refs(self, i, j):
        """Update active/selected track bookkeeping after two track slots swap."""
        def remap(idx):
            if idx == i: return j
            if idx == j: return i
            return idx
        self.active_track = remap(self.active_track)
        self.selected_tracks = {remap(x) for x in self.selected_tracks}

    def move_track_up(self, index):
        """Move a whole track (and its clips) one slot up in the track order."""
        if not self.tracks or not (0 < index < len(self.tracks)):
            return
        self.stop()
        self._snapshot()
        self.tracks[index - 1], self.tracks[index] = self.tracks[index], self.tracks[index - 1]
        self._swap_track_refs(index - 1, index)
        self._rebuild_tracks()
        self.set_status(f"Moved track to position {index}")

    def move_track_down(self, index):
        """Move a whole track (and its clips) one slot down in the track order."""
        if not self.tracks or not (0 <= index < len(self.tracks) - 1):
            return
        self.stop()
        self._snapshot()
        self.tracks[index + 1], self.tracks[index] = self.tracks[index], self.tracks[index + 1]
        self._swap_track_refs(index, index + 1)
        self._rebuild_tracks()
        self.set_status(f"Moved track to position {index + 2}")

    def duplicate_track(self, index=None):
        if not self.tracks:
            return
        idx = self.active_track if index is None else index
        snap = self._capture_state()
        src = self.tracks[idx]
        dup = {
            "audio": src["audio"].copy(), "name": src["name"] + " copy",
            "path": None, "start_sample": int(src.get("start_sample", 0)),
            "volume": src.get("volume", 0.0), "mute": src.get("mute", False), "solo": False, "pan": src.get("pan", 0.0),
            "clips": [
                {"audio": c["audio"].copy(), "start_sample": int(c.get("start_sample", 0)), "name": c.get("name", "Audio")}
                for c in src.get("clips", [])
            ],
        }
        self.tracks.insert(idx + 1, dup)
        self.active_track = idx + 1
        self._push_history(snap)
        self._rebuild_tracks()
        self.set_status("Track duplicated")

    def _set_track_db(self, index, value, label):
        if not self.tracks:
            return
        db = float(value)
        value = db
        if self.tracks[index].get("volume") != value:
            self._touch()
        self.tracks[index]["volume"] = value
        label.config(text=f"{db:+.1f} dB")

    def _set_track_pan(self, index, value, label):
        pan = float(value)
        value = pan
        if self.tracks[index].get("pan") != value:
            self._touch()
        self.tracks[index]["pan"] = value
        if abs(pan) < 0.005:
            label.config(text="C")
        elif pan < 0:
            label.config(text=f"L {abs(pan):.2f}")
        else:
            label.config(text=f"R {pan:.2f}")

    def toggle_mute(self, index):
        value = not self.tracks[index].get("mute", False)
        if self.tracks[index].get("mute") != value:
            self._touch()
        self.tracks[index]["mute"] = value
        self._rebuild_tracks()

    def toggle_solo(self, index):
        value = not self.tracks[index].get("solo", False)
        if self.tracks[index].get("solo") != value:
            self._touch()
        self.tracks[index]["solo"] = value
        self._rebuild_tracks()

    # --------------------------------------------------------- waveform draw
    def _timeline_duration(self):
        return _duration(self.total_samples(), self.project_sr)

    def _display_samples(self):
        # Number of samples visible in the horizontal viewport.
        return max(1, int(self.view_samples) or self.total_samples() or 1)

    def _x_to_sample(self, x, width=None):
        visible = self._display_samples()
        width = width or self.timeline_width
        sample = self.view_start_sample + (x / max(1, width)) * visible
        return int(np.clip(sample, 0, self.total_samples()))

    def _sample_to_x(self, sample, width):
        visible = self._display_samples()
        return ((sample - self.view_start_sample) / max(1, visible)) * max(1, width)

    def _zoom_at(self, canvas, event):
        total = max(1, self.total_samples())
        width = max(1, canvas.winfo_width())
        old_visible = max(1, self._display_samples())
        anchor = self.view_start_sample + (event.x / width) * old_visible
        factor = 0.82 if event.delta > 0 else (1.0 / 0.82)
        new_visible = int(old_visible * factor)
        new_visible = max(1, min(total, new_visible))
        if new_visible == old_visible:
            return
        frac = event.x / width
        new_start = int(round(anchor - frac * new_visible))
        new_start = max(0, min(max(0, total - new_visible), new_start))
        self.view_samples = new_visible
        self.view_start_sample = new_start
        self._redraw_all()

    def _timeline_seek(self, event, restart_playback=True):
        """Click on the timeline ruler → move playhead (and seek audio if playing)."""
        if not self.tracks:
            return
        width = max(1, self.timeline.winfo_width())
        sample = self._x_to_sample(event.x, width)
        self.cursor_sample = int(np.clip(sample, 0, self.total_samples()))
        self.sel_a = self.sel_b = None
        self.time_var.set(_fmt_time(self.cursor_sample / max(1, self.project_sr)))
        self._scrubbing = False
        if self.is_playing and restart_playback:
            self.play()
        else:
            self._move_playheads()

    def _timeline_drag(self, event):
        """Drag on the ruler → only move the red playhead (no re-mix, no full redraw)."""
        if not self.tracks:
            return
        width = max(1, self.timeline.winfo_width())
        sample = self._x_to_sample(event.x, width)
        self.cursor_sample = int(np.clip(sample, 0, self.total_samples()))
        self.sel_a = self.sel_b = None
        self.time_var.set(_fmt_time(self.cursor_sample / max(1, self.project_sr)))
        self._scrubbing = True
        self._move_playheads()

    def _timeline_release(self, event):
        """Mouse-up → commit final position and restart audio if it was playing."""
        if not self.tracks:
            self._scrubbing = False
            return
        width = max(1, self.timeline.winfo_width())
        sample = self._x_to_sample(event.x, width)
        self.cursor_sample = int(np.clip(sample, 0, self.total_samples()))
        self.sel_a = self.sel_b = None
        self.time_var.set(_fmt_time(self.cursor_sample / max(1, self.project_sr)))
        was_playing = self.is_playing
        self._scrubbing = False
        if was_playing:
            self.play()
        else:
            self._move_playheads()

    def _draw_timeline(self):
        c = self.timeline
        c.delete("all")
        self._timeline_playhead_id = None
        w = max(1, c.winfo_width())
        self.timeline_width = w
        display_total = self._display_samples()
        dur = _duration(display_total, self.project_sr)
        if dur <= 0:
            return
        # Aim for ~90–140 px between major ticks.
        step_candidates = [0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300]
        step = step_candidates[-1]
        for s in step_candidates:
            if w * s / dur >= 90:
                step = s
                break
        t = 0.0
        start_time = _duration(self.view_start_sample, self.project_sr)
        while t <= dur + 1e-9:
            x = (t / dur) * w
            c.create_line(x, 16, x, 30, fill=theme.FG_DISABLED)
            c.create_text(x + 3, 8, text=_fmt_time(start_time + t)[:-3], anchor="w", fill=theme.FG_MUTED, font=(theme.FONT_FAMILY, 8))
            t += step
        if self.tracks:
            # Prefer the live scrub position when the user is dragging the ruler
            # (even if audio is still playing from the previous location).
            if getattr(self, "_scrubbing", False) or not self.is_playing:
                playhead_seconds = self.cursor_sample / self.project_sr if self.project_sr else 0.0
            else:
                playhead_seconds = self.play_cursor_seconds
            x = ((playhead_seconds - start_time) / max(dur, 1e-9)) * w
            self._timeline_playhead_id = c.create_line(
                x, 0, x, TIMELINE_H, fill=theme.DANGER, width=2, tags="playhead"
            )

    def _draw_wave(self, canvas, track_index):
        canvas.delete("all")
        self._wave_playhead_ids.pop(track_index, None)
        w = max(1, canvas.winfo_width()); h = max(1, canvas.winfo_height())
        if not self.tracks: return
        track = self.tracks[track_index]
        canvas.create_line(0, h / 2, w, h / 2, fill=theme.BORDER)
        clips = self._track_clips(track)
        for clip in clips:
            data = clip["audio"]; start_s = self._clip_start(clip); end_s = start_s + len(data)
            x0 = self._sample_to_x(start_s, w); x1 = self._sample_to_x(end_s, w)
            clip_w = max(1.0, x1 - x0)
            mono = _mono(data)
            if len(mono):
                pix = max(2, int(clip_w // 2)); idx = np.linspace(0, len(mono), pix + 1, dtype=np.int64)
                pts=[]; mid=h/2; amp=h*.37
                for j in range(len(idx)-1):
                    chunk=mono[idx[j]:idx[j+1]]
                    if chunk.size:
                        lo=float(np.min(chunk)); hi=float(np.max(chunk)); px=x0+(j/max(1,len(idx)-2))*clip_w
                        pts.extend((px,mid-hi*amp,px,mid-lo*amp))
                if pts: canvas.create_line(*pts, fill=theme.ACCENT, width=1)
            canvas.create_rectangle(x0,1,x1,24,fill=theme.BG_RAISED,outline=theme.BORDER_LIGHT)
            canvas.create_text(x0+7,12,text=clip.get("name",track.get("name","Audio")),anchor="w",fill=theme.FG,font=(theme.FONT_FAMILY,8,"bold"))
            canvas.create_line(x0,24,x1,24,fill=theme.BORDER_LIGHT)
            if track_index in self.selected_tracks and self.sel_a is not None and self.sel_b is not None:
                a,b=sorted((self.sel_a,self.sel_b)); oa=max(a,start_s); ob=min(b,end_s)
                if ob>oa:
                    canvas.create_rectangle(self._sample_to_x(oa,w),24,self._sample_to_x(ob,w),h,fill=theme.ACCENT,stipple="gray50",outline=theme.ACCENT_HOVER)
        if self.clip_dragging and self.clip_snap_sample is not None and self.clip_snap_track == track_index:
            sx=self._sample_to_x(self.clip_snap_sample,w)
            if 0<=sx<=w:
                canvas.create_line(sx,0,sx,h,fill=theme.WARNING,width=3,tags="snap_guide")
                canvas.create_line(sx-5,5,sx,0,sx+5,5,fill=theme.WARNING,width=2,tags="snap_guide")
        if self.clip_dragging and self.clip_drag_target_track == track_index and track_index != self.clip_drag_track:
            canvas.create_rectangle(1,1,w-2,h-2,outline=theme.WARNING,width=2,tags="drop_target")
        if track_index == self.active_track: canvas.create_rectangle(0,0,w-1,h-1,outline=theme.INFO,width=1)
        if getattr(self, "_scrubbing", False) or not self.is_playing:
            ph_sample = self.cursor_sample
        else:
            ph_sample = int(self.play_cursor_seconds * self.project_sr)
        x = self._sample_to_x(ph_sample, w)
        pid = canvas.create_line(x, 0, x, h, fill=theme.DANGER, width=2, tags="playhead")
        self._wave_playhead_ids[track_index] = pid

    def _redraw_all(self):
        self._draw_timeline()
        for i, c in enumerate(self.row_canvases):
            self._draw_wave(c, i)
        self._update_info()

    def _move_playheads(self):
        """Move existing playhead lines in-place (coords). Never delete/recreate.

        This is the standard high-performance way to animate a playhead on a
        Tkinter Canvas — deleting + recreating items on every mouse move is
        what causes lag and can make seeking appear broken.
        """
        # --- timeline ruler ---
        c = self.timeline
        w = max(1, c.winfo_width())
        display_total = self._display_samples()
        dur = _duration(display_total, self.project_sr)
        if dur > 0 and self.tracks:
            start_time = _duration(self.view_start_sample, self.project_sr)
            if getattr(self, "_scrubbing", False) or not self.is_playing:
                playhead_seconds = self.cursor_sample / self.project_sr if self.project_sr else 0.0
            else:
                playhead_seconds = self.play_cursor_seconds
            x = ((playhead_seconds - start_time) / max(dur, 1e-9)) * w
            if self._timeline_playhead_id is not None:
                try:
                    c.coords(self._timeline_playhead_id, x, 0, x, TIMELINE_H)
                except tk.TclError:
                    self._timeline_playhead_id = None
            if self._timeline_playhead_id is None:
                self._timeline_playhead_id = c.create_line(
                    x, 0, x, TIMELINE_H, fill=theme.DANGER, width=2, tags="playhead"
                )

        # --- each track waveform ---
        for i, canvas in enumerate(self.row_canvases):
            w = max(1, canvas.winfo_width())
            h = max(1, canvas.winfo_height())
            if getattr(self, "_scrubbing", False) or not self.is_playing:
                ph_sample = self.cursor_sample
            else:
                ph_sample = int(self.play_cursor_seconds * self.project_sr)
            x = self._sample_to_x(ph_sample, w)
            pid = self._wave_playhead_ids.get(i)
            if pid is not None:
                try:
                    canvas.coords(pid, x, 0, x, h)
                    continue
                except tk.TclError:
                    pass
            # create if missing
            pid = canvas.create_line(x, 0, x, h, fill=theme.DANGER, width=2, tags="playhead")
            self._wave_playhead_ids[i] = pid

    # --------------------------------------------------------- selection/edit
    def _begin_clip_drag(self, index, canvas, event, clip):
        if not self.tracks or not (0 <= index < len(self.tracks)) or clip is None:
            return
        if self.is_playing:
            self.set_status("Pause playback before moving clips", "warning")
            return
        self.set_active(index)
        self.clip_dragging = True
        self.clip_drag_track = index
        self.clip_drag_target_track = index
        self.clip_drag_source_object = self.tracks[index]
        self.clip_drag_source_clip = clip
        self.clip_drag_start_x = event.x_root
        self.clip_drag_start_offset = self._clip_start(clip)
        self.clip_drag_project_span = max(1, self._display_samples())
        # Remember the layout from before the drag. It only becomes an undo
        # step on release, and only if the clip really moved - a plain click
        # used to push an empty step, so Undo seemed to do nothing.
        self._drag_snapshot = self._capture_state()
        self.selected_tracks = {index}; self.sel_a = self.sel_b = None
        self.set_status(f"Dragging {clip.get('name', self.tracks[index].get('name','Audio'))}")
        self._redraw_all()

    def _set_tool(self, mode):
        self.tool_mode = mode
        self.clip_dragging = False
        self.dragging = False
        self._update_tool_buttons()
        labels = {"pointer": "Pointer (move clips)", "ibeam": "Select (I-beam)", "razor": "Razor (slice)"}
        self.set_status(labels.get(mode, mode))

    def _tool_btn_hover(self, mode, entering):
        btn = self._tool_btns.get(mode)
        if btn is None:
            return
        active = mode == self.tool_mode
        if entering:
            btn.configure(bg=theme.INFO_HOVER if active else theme.BG_HOVER)
        else:
            btn.configure(bg=theme.INFO if active else theme.BG_RAISED)

    def _update_tool_buttons(self):
        for mode, btn in getattr(self, "_tool_btns", {}).items():
            try:
                if mode == self.tool_mode:
                    btn.configure(bg=theme.INFO, fg=theme.FG_ON_ACCENT)
                else:
                    btn.configure(bg=theme.BG_RAISED, fg=theme.FG)
            except Exception:
                pass

    def _mouse_down(self, index, canvas, event):
        if not self.tracks: return
        track = self.tracks[index]
        click_s = self._x_to_sample(event.x, max(1, canvas.winfo_width()))
        hit_clip = None
        for clip in reversed(self._track_clips(track)):
            a = self._clip_start(clip); b = a + len(clip.get('audio', []))
            if a <= click_s <= b:
                hit_clip = clip; break

        # Razor: split at click. This is a structural edit, not a seek, so
        # it's allowed to act at the click position — but it must not move
        # the playhead itself; only the ruler does that.
        if self.tool_mode == "razor":
            self.set_active(index)
            self.sel_a = self.sel_b = None
            self.split_track(at_sample=click_s)
            return

        # Remember where the user clicked on audio: Paste inserts there.
        # Clicking empty space forgets it, so Paste makes a new track.
        self.paste_point = (track, click_s) if hit_clip is not None else None

        # Pointer: move clips
        if self.tool_mode == "pointer":
            if hit_clip is not None:
                self._begin_clip_drag(index, canvas, event, hit_clip)
            else:
                # Click empty space with pointer: select the track, but
                # don't move the playhead or seek playback. Only the ruler
                # (timeline) seeks.
                self.set_active(index)
                self._redraw_all()
            return

        # I-beam: select / highlight. Selection is tracked independently of
        # the playhead — clicking/dragging on a track must not move
        # cursor_sample or seek playback.
        self.set_active(index)
        ctrl = bool(event.state & 0x0004)
        if ctrl and self.has_selection():
            if index in self.selected_tracks: self.selected_tracks.remove(index)
            else: self.selected_tracks.add(index)
            self.dragging=False; self.drag_track=None; self._redraw_all(); return
        self.selected_tracks.add(index) if ctrl else None
        if not ctrl: self.selected_tracks={index}
        self.dragging=True; self.drag_track=index
        self.sel_a=self.sel_b=click_s
        self._redraw_all()

    def _track_at_pointer(self, root_x, root_y):
        # Hit-test the entire row, including its controls/header, so a clip
        # can be dragged onto any part of another track.
        for i, row in enumerate(self.row_frames):
            try:
                left = row.winfo_rootx()
                top = row.winfo_rooty()
                right = left + row.winfo_width()
                bottom = top + row.winfo_height()
                if left <= root_x < right and top <= root_y < bottom:
                    canvas = self.row_canvases[i]
                    return i, canvas, root_x - canvas.winfo_rootx(), root_y - canvas.winfo_rooty()
            except tk.TclError:
                pass
        return None

    def _snap_clip_start(self, source_index, proposed_start, target_track=None):
        self.clip_snap_sample=None; self.clip_snap_track=None
        clip=self.clip_drag_source_clip
        if clip is None: return proposed_start
        src_len=len(clip.get('audio', []))
        if src_len<=0: return proposed_start
        visible=max(1,self._display_samples()); width=max(1,self.timeline_width)
        threshold=max(1,int(round(self.clip_snap_threshold_px/width*visible)))
        candidates=[(0,target_track if target_track is not None else source_index)]
        for i,t in enumerate(self.tracks):
            for c in self._track_clips(t):
                if c is clip: continue
                a=self._clip_start(c); b=a+len(c.get('audio',[]))
                candidates.extend(((a,i),(b,i)))
        best=proposed_start; best_dist=threshold+1; best_edge=None; best_track=None
        for edge,ti in candidates:
            for candidate in (edge,edge-src_len):
                dist=abs(candidate-proposed_start)
                if dist<=threshold and dist<best_dist:
                    best=max(0,candidate); best_dist=dist; best_edge=edge; best_track=ti
        if best_edge is not None:
            self.clip_snap_sample=best_edge; self.clip_snap_track=best_track
        return best

    def _global_mouse_drag(self, event):
        if self.clip_dragging:
            source=self.clip_drag_track; clip=self.clip_drag_source_clip
            if clip is None or source is None or source>=len(self.tracks): return
            hit=self._track_at_pointer(event.x_root,event.y_root)
            target=hit[0] if hit else source
            self.clip_drag_target_track=target
            canvas=self.row_canvases[source]
            width=max(1,canvas.winfo_width())
            delta=int(round((event.x_root-self.clip_drag_start_x)/width*max(1,int(self.clip_drag_project_span))))
            new_offset=max(0,self.clip_drag_start_offset+delta)
            new_offset=self._snap_clip_start(source,new_offset,target)
            # Move the actual clip position while dragging, but DO NOT swap rows.
            self._set_clip_start(self.tracks[source],clip,new_offset)
            self.active_track=target; self.selected_tracks={target}
            self._redraw_all(); return
        if not self.dragging: return
        hit=self._track_at_pointer(event.x_root,event.y_root)
        if hit is None: return
        index,canvas,local_x,_=hit; self.selected_tracks.add(index)
        self.sel_b=self._x_to_sample(local_x,canvas.winfo_width()); self._redraw_all()

    def _global_mouse_up(self, event):
        if self.clip_dragging:
            source = self.clip_drag_track; target = self.clip_drag_target_track; clip = self.clip_drag_source_clip
            snap = getattr(self, "_drag_snapshot", None)
            self._drag_snapshot = None
            changed = False
            if clip is not None and source is not None and 0 <= source < len(self.tracks):
                src_track = self.tracks[source]
                # The primary clip is represented by a throwaway dict, so read its
                # live position from the track rather than from that dict.
                live_start = int(src_track.get("start_sample", 0)) if clip.get("primary") else self._clip_start(clip)
                if target is not None and 0 <= target < len(self.tracks) and target != source:
                    dst_track = self.tracks[target]
                    moved = {"audio": clip["audio"], "start_sample": live_start,
                             "name": clip.get("name", src_track.get("name", "Audio"))}
                    dst_track.setdefault("clips", []).append(moved)
                    if clip.get("primary"):
                        src_track["audio"] = np.array([], dtype=np.float32); src_track["start_sample"] = 0
                    else:
                        src_track["clips"] = [c for c in src_track.get("clips", []) if c is not clip]
                    self.active_track = target; self.selected_tracks = {target}
                    self.set_status(f"Moved clip to Track {target+1}")
                    changed = True
                elif live_start != self.clip_drag_start_offset:
                    self.set_status("Clip moved")
                    changed = True
            if changed:
                self._push_history(snap)
            self.clip_dragging = False; self.clip_drag_track = None; self.clip_drag_target_track = None
            self.clip_drag_source_object = None; self.clip_drag_source_clip = None; self.clip_snap_sample = None; self.clip_snap_track = None
            self._rebuild_tracks(); return
        if not self.dragging: return
        self.dragging = False; self.drag_track = None
        if self.sel_a is not None and self.sel_b is not None and self.sel_a == self.sel_b: self.sel_a = self.sel_b = None
        self._redraw_all()

    def _mouse_drag(self, index, canvas, event):
        self._global_mouse_drag(event)

    def _mouse_up(self, index, canvas, event):
        self._global_mouse_up(event)

    def has_selection(self):
        return self.sel_a is not None and self.sel_b is not None and abs(self.sel_a - self.sel_b) > 1

    def selected_track_indices(self):
        if not self.tracks:
            return []
        valid = [i for i in sorted(self.selected_tracks) if 0 <= i < len(self.tracks)]
        return valid if valid else ([self.active_track] if 0 <= self.active_track < len(self.tracks) else [])

    def selection_indices(self):
        if not self.has_selection():
            return None
        return tuple(sorted((self.sel_a, self.sel_b)))

    def clear_selection(self):
        self.sel_a = self.sel_b = None
        self.selected_tracks.clear()
        self._update_info(); self._redraw_all()
        self.set_status("Selection cleared")

    def _require_selection(self):
        s = self.selection_indices()
        if not self.tracks or not s:
            self.set_status("Select part of a track first.", "warning")
            return None
        return s

    def _edit_range(self):
        s = self.selection_indices()
        if s:
            return s
        pos = int(np.clip(self.cursor_sample, 0, self.total_samples()))
        return pos, pos

    def _slots(self, index, include_empty_primary=False):
        """Handles for every non-empty clip on a track."""
        t = self.tracks[index]
        out = []
        if include_empty_primary or len(t["audio"]) > 0:
            out.append(_ClipSlot(t))
        for c in t.get("clips", []):
            if len(c["audio"]) > 0:
                out.append(_ClipSlot(t, c))
        return out

    @staticmethod
    def _slot_range(slot, a, b):
        """Global [a, b) -> the slice of this clip's own samples it covers, or None."""
        off, n = slot.start, len(slot.audio)
        lo = max(0, min(n, max(a, off) - off))
        hi = max(0, min(n, min(b, off + n) - off))
        return (lo, hi) if hi > lo else None

    def _slot_at(self, index, sample):
        for slot in reversed(self._slots(index)):
            if slot.start <= sample <= slot.start + len(slot.audio):
                return slot
        return None

    def _selection_work(self, indices):
        """(slot, (lo, hi)) for every clip on the given tracks inside the selection."""
        s = self.selection_indices()
        if not s:
            return []
        a, b = s
        work = []
        for idx in indices:
            for slot in self._slots(idx):
                rng = self._slot_range(slot, a, b)
                if rng:
                    work.append((slot, rng))
        return work

    def _local_selection(self, index, a, b):
        """Map a global timeline selection to a clip's local sample range."""
        if not (0 <= index < len(self.tracks)):
            return None
        t = self.tracks[index]
        off = int(t.get("start_sample", 0))
        lo = max(a, off) - off
        hi = min(b, off + len(t["audio"])) - off
        lo = max(0, min(len(t["audio"]), int(lo)))
        hi = max(0, min(len(t["audio"]), int(hi)))
        return (lo, hi) if hi > lo else None

    def copy(self):
        s = self._require_selection()
        if not s:
            return
        a, b = s
        idx = self.active_track
        work = self._selection_work([idx])
        if not work:
            self.set_status("Nothing from the active clip is inside the selection", "warning")
            return
        slot, (la, lb) = work[0]
        data = slot.audio[la:lb]
        self.clipboard = data.copy()
        self.clipboard_channels = 1 if data.ndim == 1 else data.shape[1]
        # Forget the earlier click: to paste into a clip, click it after copying.
        self.paste_point = None
        self.set_status(f"Copied {_fmt_time((lb-la)/self.project_sr)}")
        # Explicitly restore focus after clipboard access so Windows does not
        # leave the editor visually unfocused until the user clicks it again.
        try:
            self.root.focus_force()
        except Exception:
            pass
        self.root.after_idle(self._redraw_all)

    def cut(self):
        s = self._require_selection()
        if not s:
            return
        work = self._selection_work(self.selected_track_indices())
        if not work:
            self.set_status("Nothing from the selected clips is inside the selection", "warning")
            return
        self.copy()
        snap = self._capture_state()
        for slot, (la, lb) in work:
            d = slot.audio
            slot.audio = np.concatenate((d[:la], d[lb:]), axis=0).astype(np.float32)
        self._push_history(snap)
        self.cursor_sample = s[0]
        self.clear_selection()
        self.set_status("Cut selection from selected clips")
        self._rebuild_tracks()

    def delete_selection(self):
        s = self._require_selection()
        if not s:
            return
        work = self._selection_work(self.selected_track_indices())
        if not work:
            self.set_status("Nothing from the selected clips is inside the selection", "warning")
            return
        snap = self._capture_state()
        for slot, (la, lb) in work:
            d = slot.audio
            slot.audio = np.concatenate((d[:la], d[lb:]), axis=0).astype(np.float32)
        self._push_history(snap)
        self.cursor_sample = s[0]
        self.clear_selection()
        self.set_status("Deleted exactly the highlighted region")
        self._rebuild_tracks()

    def _paste_target(self):
        """(track_index, slot, sample) to paste into, or None to paste on a new track."""
        pt = self.paste_point
        if not pt:
            return None
        track, sample = pt
        for i, t in enumerate(self.tracks):
            if t is track:
                candidates = []
                if self.has_selection() and i in self.selected_tracks:
                    candidates.append(self.selection_indices()[0])
                candidates.append(sample)
                for smp in candidates:
                    slot = self._slot_at(i, int(smp))
                    if slot is not None:
                        return i, slot, int(smp)
                return None
        return None

    def paste(self):
        if self.clipboard is None or not self.tracks:
            self.set_status("Clipboard is empty", "warning")
            return
        target = self._paste_target()
        snap = self._capture_state()
        clip = self.clipboard

        if target is None:
            # No click on existing audio: put the paste on its own new track,
            # starting at the playhead.
            start = int(max(0, self.cursor_sample or 0))
            new = {
                "audio": np.asarray(clip, dtype=np.float32).copy(),
                "name": "Pasted",
                "path": None,
                "start_sample": start,
                "volume": 0.0, "mute": False, "solo": False, "pan": 0.0,
                "clips": [],
            }
            self.tracks.append(new)
            idx = len(self.tracks) - 1
            self.active_track = idx
            self._push_history(snap)
            self.paste_point = None
            self.sel_a, self.sel_b = start, start + len(clip)
            self.selected_tracks = {idx}
            self.cursor_sample = start + len(clip)
            self.set_status("Pasted onto a new track")
            self._rebuild_tracks()
            return

        # Clicked on audio: insert into that clip at the clicked point.
        idx, slot, at = target
        self.active_track = idx
        off = slot.start
        d = slot.audio
        pos_global = int(np.clip(at, 0, max(off, self.total_samples())))
        pos_local = pos_global - off
        if d.ndim == 1 and clip.ndim == 2:
            clip = np.mean(clip, axis=1)
        elif d.ndim == 2 and clip.ndim == 1:
            clip = np.repeat(clip[:, None], d.shape[1], axis=1)
        elif d.ndim == 2 and clip.ndim == 2 and clip.shape[1] != d.shape[1]:
            clip = np.resize(clip, (len(clip), d.shape[1]))
        slot.audio = np.concatenate((d[:pos_local], clip, d[pos_local:]), axis=0).astype(np.float32)
        self._push_history(snap)
        self.paste_point = None
        self.sel_a, self.sel_b = pos_global, pos_global + len(clip)
        self.selected_tracks = {idx}
        self.cursor_sample = pos_global + len(clip)
        self.set_status("Pasted into clip")
        self._rebuild_tracks()

    def silence_selection(self):
        s = self._require_selection()
        if not s:
            return
        work = self._selection_work(self.selected_track_indices())
        if not work:
            self.set_status("No clip overlapped the highlighted region", "warning")
            return
        snap = self._capture_state()
        for slot, (la, lb) in work:
            slot.audio[la:lb] = 0
        self._push_history(snap)
        self.set_status("Silenced exactly the highlighted region")
        self._redraw_all()

    def trim_to_selection(self):
        s = self._require_selection()
        if not s:
            return
        a, b = s
        work = self._selection_work([self.active_track])
        if not work:
            self.set_status("Nothing from the active clip is inside the selection", "warning")
            return
        slot, (la, lb) = work[0]
        snap = self._capture_state()
        new_start = slot.start + la
        slot.audio = slot.audio[la:lb].copy()
        slot.start = new_start
        self._push_history(snap)
        self.sel_a = self.sel_b = None
        self.cursor_sample = new_start
        self.set_status("Trimmed clip to selection")
        self._rebuild_tracks()

    def split_track(self, at_sample=None):
        if not self.tracks:
            return
        explicit = at_sample is not None
        if explicit:
            global_pos = at_sample
        else:
            global_pos = self.cursor_sample
            if self.has_selection():
                global_pos = self.selection_indices()[0]
        src = self.tracks[self.active_track]
        slot = self._slot_at(self.active_track, int(global_pos))
        if slot is None or len(slot.audio) < 2:
            self.set_status("Put the cursor on a clip to split it", "warning")
            return
        pos = int(np.clip(global_pos - slot.start, 1, len(slot.audio) - 1))
        global_pos = slot.start + pos
        snap = self._capture_state()
        left = slot.audio[:pos].copy()
        right = slot.audio[pos:].copy()
        slot.audio = left
        new = {
            "audio": right,
            "name": slot.name + " (split)",
            "path": None,
            "start_sample": global_pos,
            "volume": src.get("volume", 0.0),
            "mute": src.get("mute", False),
            "solo": False, "pan": src.get("pan", 0.0),
            "clips": [],
        }
        self.tracks.insert(self.active_track + 1, new)
        self.active_track += 1
        self._push_history(snap)
        self.sel_a = self.sel_b = None
        # A click-driven split (razor tool) shouldn't move the playhead -
        # only the ruler does that.
        if not explicit:
            self.cursor_sample = global_pos
        self.set_status("Split clip")
        self._rebuild_tracks()

    def _dialog_inside_app(self, dialog, width=520, height=230):
        """Size/position a modal dialog so it stays inside the main app window."""
        self.root.update_idletasks()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
        width = min(width, max(320, rw - 30))
        height = min(height, max(200, rh - 30))
        x = rx + max(15, (rw - width) // 2)
        y = ry + max(15, (rh - height) // 2)
        dialog.geometry(f"{width}x{height}+{x}+{y}")
        dialog.minsize(min(320, width), min(200, height))

    def _slider_value_dialog(self, title, label, minimum, maximum, initial, suffix="", resolution=0.1):
        """A single-slider modal dialog, matching the image editor's style,
        used instead of a plain type-in-a-number prompt."""
        dialog = Sheet(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.configure(bg=theme.BG_PANEL)
        dialog.resizable(False, False)
        self._dialog_inside_app(dialog, 560, 230)
        dialog.grab_set()
        dialog.focus_force()

        card = theme.Frame(dialog)
        card.pack(fill="both", expand=True, padx=18, pady=16)
        theme.Title(card, title, 13).pack(anchor="w", pady=(0, 4))

        row = theme.Frame(card)
        row.pack(fill="x", pady=18)
        theme.Label(row, text=label, width=18).pack(side="left")
        value = tk.DoubleVar(value=initial)
        value_label = theme.Label(row, text="", muted=True, width=9, anchor="e")
        value_label.pack(side="right")
        scale = theme.Scale(
            row, from_=minimum, to=maximum, resolution=resolution, orient="horizontal",
            variable=value, showvalue=0, length=330,
        )
        scale.pack(side="left", fill="x", expand=True, padx=8)

        def update(_=None):
            current = value.get()
            if resolution == int(resolution) and float(resolution).is_integer():
                text = f"{current:+.0f}{suffix}" if minimum < 0 else f"{current:.0f}{suffix}"
            else:
                text = f"{current:+.2f}{suffix}" if minimum < 0 else f"{current:.2f}{suffix}"
            value_label.config(text=text)

        scale.configure(command=update)
        update()

        result = [None]

        def accept():
            result[0] = value.get()
            dialog.destroy()

        buttons = theme.Frame(card)
        buttons.pack(fill="x", pady=(8, 0))
        theme.Button(buttons, "Cancel", dialog.destroy).pack(side="right", padx=3)
        theme.Button(buttons, "Apply", accept, kind="primary").pack(side="right", padx=3)
        dialog.bind("<Escape>", lambda e: dialog.destroy())
        dialog.bind("<Return>", lambda e: accept())
        self.root.wait_window(dialog)
        return result[0]

    def add_silence(self):
        if not self.tracks:
            return
        seconds = self._slider_value_dialog(
            "Add Silence", "Seconds to insert", 0.05, 10.0, 1.0, suffix="s", resolution=0.05
        )
        if seconds is None:
            return
        snap = self._capture_state()
        n = int(round(seconds * self.project_sr))
        t = self.tracks[self.active_track]
        cursor = int(self.cursor_sample or 0)
        slot = self._slot_at(self.active_track, cursor) or _ClipSlot(t)
        d = slot.audio
        if len(d) == 0:
            slot.start = cursor
        off = slot.start
        pos = int(np.clip(cursor - off, 0, len(d)))
        shape = (n,) if d.ndim == 1 else (n, d.shape[1])
        silence = np.zeros(shape, dtype=np.float32)
        slot.audio = np.concatenate((d[:pos], silence, d[pos:]), axis=0).astype(np.float32)
        self._push_history(snap)
        self.cursor_sample = off + pos + n
        self.set_status(f"Inserted {_fmt_time(seconds)} silence")
        self._rebuild_tracks()

    def amplify(self):
        if not self.tracks:
            return
        db = self._slider_value_dialog(
            "Amplify", "Gain (dB)", -24.0, 24.0, 3.0, suffix=" dB", resolution=0.5
        )
        if db is None:
            return
        gain = 10 ** (db / 20)
        targets = self._effect_targets()
        if not targets:
            self.set_status("Nothing to amplify in the current selection", "warning")
            return
        snap = self._capture_state()
        for slot, (lo, hi) in targets:
            seg = slot.audio[lo:hi]
            seg *= gain
            np.clip(seg, -1.0, 1.0, out=seg)
        self._push_history(snap)
        self.set_status(f"Amplified {db:+g} dB on selected clips")
        self._redraw_all()

    def normalize(self):
        if not self.tracks:
            return
        targets = self._effect_targets()
        if not targets:
            self.set_status("Nothing to normalize in the current selection", "warning")
            return
        snap = self._capture_state()
        for slot, (lo, hi) in targets:
            seg = slot.audio[lo:hi]
            peak = float(np.max(np.abs(seg))) if seg.size else 0.0
            if peak > 0:
                seg /= peak
        self._push_history(snap)
        self.set_status("Normalized selected clips")
        self._redraw_all()

    def denoise(self):
        """Remove background noise from speech with DeepFilterNet (deep-filter).

        Uses the same helper program as the Audio Denoiser tool, downloading it
        the first time (about 36 MB). Works on the selection if there is one,
        otherwise on the selected tracks' clips. The work runs in the background
        so the editor stays usable, then lands as a single undo step.
        """
        if not self.tracks:
            return
        if getattr(self, "_denoising", False):
            self.set_status("Already denoising…", "warning")
            return
        targets = self._effect_targets()
        if not targets:
            self.set_status("Nothing to denoise in the current selection", "warning")
            return
        atten = self._slider_value_dialog(
            "Denoise", "Max reduction (dB)", 10, 100, 100, suffix=" dB", resolution=1
        )
        if atten is None:
            return
        atten = int(atten)
        self.stop()
        # Work on copies so edits made while this runs can't be half-overwritten.
        jobs = [(slot, lo, hi, np.array(slot.audio[lo:hi], dtype=np.float32))
                for slot, (lo, hi) in targets]
        rate = int(self.project_sr)
        self._denoising = True
        self.set_status("Denoising… (the first run downloads a 36 MB helper)")

        def finish(results, error):
            self._denoising = False
            if error:
                self.set_status(f"Denoise failed: {error}", "error")
                return
            snap = self._capture_state()
            applied = 0
            for slot, lo, hi, clean in results:
                # Skip a clip that was removed or shortened while we worked.
                if len(slot.audio) < hi or clean.shape != slot.audio[lo:hi].shape:
                    continue
                slot.audio[lo:hi] = clean
                applied += 1
            if not applied:
                self.set_status("The audio changed while denoising; nothing applied", "warning")
                return
            self._push_history(snap)
            self.set_status(f"Denoised {applied} clip{'s' if applied != 1 else ''}")
            self._redraw_all()

        def work():
            results, error = [], None
            try:
                import tempfile
                dn = _denoiser_engine()
                binary = dn.binary_path()
                if not (binary and os.path.isfile(binary)):
                    binary = dn.ensure_binary()
                cancel = threading.Event()
                with tempfile.TemporaryDirectory() as tmp:
                    for slot, lo, hi, audio in jobs:
                        chans = [audio] if audio.ndim == 1 else [audio[:, c] for c in range(audio.shape[1])]
                        cleaned = []
                        for ch in chans:
                            pcm = (np.clip(ch, -1.0, 1.0) * 32767.0).astype(np.int16)
                            out = dn.denoise_samples(binary, pcm, rate, atten, False, 1,
                                                     tmp, [None], cancel)
                            cleaned.append(out.astype(np.float32) / 32767.0)
                        clean = cleaned[0] if audio.ndim == 1 else np.column_stack(cleaned)
                        results.append((slot, lo, hi, clean.astype(np.float32)))
            except Exception as exc:  # download, missing helper, or deep-filter failure
                error = str(exc) or exc.__class__.__name__
            try:
                self.root.after(0, finish, results, error)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _effect_targets(self):
        """(slot, (lo, hi)) for effects: the selection if there is one, else whole clips."""
        indices = self.selected_track_indices()
        if self.has_selection():
            return self._selection_work(indices)
        return [(slot, (0, len(slot.audio))) for idx in indices for slot in self._slots(idx)]

    # --------------------------------------------------------------- undo
    def undo(self):
        if self.clip_dragging:
            return
        if not self.history:
            self.set_status("Nothing to undo", "warning")
            return
        self.stop()
        self.redo_stack.append(self._capture_state())
        self._restore_snapshot(self.history.pop())
        self.set_status(f"Undo ({len(self.history)} more step{'s' if len(self.history) != 1 else ''} available)")

    def redo(self):
        if self.clip_dragging:
            return
        if not self.redo_stack:
            self.set_status("Nothing to redo", "warning")
            return
        self.stop()
        self.history.append(self._capture_state())
        self._restore_snapshot(self.redo_stack.pop())
        self.set_status(f"Redo ({len(self.redo_stack)} more available)")

    # -------------------------------------------------------------- playback
    def clear_project(self):  # one Undo brings everything back
        if not self.tracks:
            return
        self.stop()
        self.history.append(self._capture_state())  # not an edit, so no draft is written
        del self.history[:-MAX_HISTORY]
        self.redo_stack.clear()
        self.tracks = []
        self.active_track = 0
        self.selected_tracks = set()
        self.sel_a = self.sel_b = None
        self.cursor_sample = 0
        self._rebuild_tracks()
        self.set_status("Cleared. Undo brings it back.")

    def stop_save(self):
        job = getattr(self, "_save_job", None)
        if job:
            job.set()
            self._save_button.config(text="Stopping…", state="disabled")
            self.set_status("Stopping the save…")

    def _mix(self, tracks=None, total=None):
        tracks = self.tracks if tracks is None else tracks
        if not tracks: return None
        total=self.total_samples() if total is None else total; mix=np.zeros((total,2),dtype=np.float32)
        any_solo=any(t.get('solo',False) for t in tracks)
        for t in tracks:
            if t.get('mute',False) or (any_solo and not t.get('solo',False)): continue
            gain=10**(float(t.get('volume',0.0))/20); pan=float(t.get('pan',0.0))
            left=np.cos((pan+1.0)*np.pi/4.0); right=np.sin((pan+1.0)*np.pi/4.0)
            for clip in self._track_clips(t):
                stereo=_stereo(clip['audio'])*gain; center=np.mean(stereo,axis=1)
                stereo=np.column_stack((center*left*np.sqrt(2),center*right*np.sqrt(2)))
                start=max(0,self._clip_start(clip)); end=min(total,start+len(stereo))
                if end>start: mix[start:end]+=stereo[:end-start]
        peak=float(np.max(np.abs(mix))) if mix.size else 0.0
        if peak>0.98: mix/=peak/0.98
        return mix

    def play(self):
        if not self.tracks:
            return
        # Don't let stop() overwrite the cursor we just set for a seek.
        self.stop(update_cursor=False)
        mix = self._mix()
        if mix is None:
            return
        s = self.selection_indices()
        if s:
            start, end = s
        else:
            # No dragged range selected: play from wherever the playhead
            # currently is (e.g. wherever the user last clicked on a track)
            # through to the end, instead of always restarting at 0.
            start, end = int(np.clip(self.cursor_sample, 0, len(mix))), len(mix)
        start = max(0, min(start, len(mix)))
        end = max(start, min(end, len(mix)))
        segment = mix[start:end]
        if len(segment) == 0:
            return
        self.play_stop.clear()
        self.play_started_at = time.monotonic()
        self.play_start_sample = start
        self.play_end_sample = end
        self.play_cursor_seconds = start / self.project_sr
        self.is_playing = True
        self.set_status("Playing…")
        self._redraw_all()

        def worker():
            com_initialized = False
            if os.name == "nt":
                try:
                    import ctypes
                    # COINIT_MULTITHREADED = 0x0
                    hr = ctypes.windll.ole32.CoInitializeEx(None, 0)
                    # S_OK (0) or S_FALSE (1) both mean COM is usable on this thread.
                    com_initialized = hr in (0, 1)
                except Exception:
                    com_initialized = False
            try:
                import soundcard as sc
                speaker = sc.default_speaker()
                if speaker is None:
                    raise RuntimeError("No output device found")
                with speaker.player(samplerate=self.project_sr, channels=2) as player:
                    block = max(1024, int(self.project_sr * 0.04))
                    sent = 0
                    began = time.monotonic()
                    # The sound card accepts audio far faster than it plays it, so writing
                    # everything at once left a second or more queued up, and Stop had to
                    # wait for it all to play out. Stay just a little ahead of real time so
                    # only a fraction of a second is ever waiting.
                    lead = 0.15
                    while sent < len(segment) and not self.play_stop.is_set():
                        ahead = sent / self.project_sr - (time.monotonic() - began)
                        if ahead > lead:
                            self.play_stop.wait(ahead - lead)
                            continue
                        chunk = segment[sent:sent + block]
                        player.play(chunk)
                        sent += len(chunk)
                if not self.play_stop.is_set():
                    self.frame.after(0, self._playback_finished)
            except Exception as e:
                self.frame.after(0, lambda err=e: self._playback_error(err))
            finally:
                if com_initialized:
                    try:
                        import ctypes
                        ctypes.windll.ole32.CoUninitialize()
                    except Exception:
                        pass

        self.play_thread = threading.Thread(target=worker, daemon=True)
        self.play_thread.start()
        self._play_tick()

    def _play_tick(self):
        if not self.is_playing:
            return
        elapsed = time.monotonic() - self.play_started_at
        self.play_cursor_seconds = min(self.play_end_sample / self.project_sr, self.play_start_sample / self.project_sr + elapsed)
        self.time_var.set(_fmt_time(self.play_cursor_seconds))
        # Only move the red playhead; waveforms don't change during playback.
        self._move_playheads()
        self.frame.after(40, self._play_tick)

    def _playback_finished(self):
        self.is_playing = False
        self.cursor_sample = self.play_end_sample
        self.play_cursor_seconds = self.play_end_sample / self.project_sr
        self.set_status("Playback finished")
        self._redraw_all()

    def _playback_error(self, err):
        self.is_playing = False
        self.set_status(f"Could not play audio: {err}", "error")
        self._redraw_all()

    def pause(self):
        """Pause playback at the current position (does not jump to start
        or the beginning of the segment — resuming Play picks up right
        where you paused)."""
        if not self.is_playing:
            return
        self.stop(update_cursor=True)
        self.set_status("Paused")

    def stop(self, update_cursor=True):
        """Stop playback.

        update_cursor=True  → normal Stop button / end of track (snap playhead
                              to where audio actually stopped).
        update_cursor=False → internal stop used by play() when seeking;
                              leave cursor_sample alone so the new seek
                              position is preserved.
        """
        self.play_stop.set()
        if self.is_playing:
            self.is_playing = False
            if update_cursor:
                self.cursor_sample = int(np.clip(self.play_cursor_seconds * self.project_sr, 0, self.total_samples()))
            self.set_status("Stopped")
            self._redraw_all()

    def to_start(self):
        self.stop()
        self.cursor_sample = 0
        self.sel_a = self.sel_b = None
        self.time_var.set("00:00.000")
        self._redraw_all()

    # -------------------------------------------------------------- output
    def save_mix(self):
        if getattr(self, "_save_job", None):
            self.stop_save()
            return
        if not self.tracks:
            return
        path = filedialog.asksaveasfilename(
            initialdir=str(tool_dir("Audio Editor", "Exports")), defaultextension=".wav", filetypes=[("WAV", "*.wav"), ("FLAC", "*.flac"), ("OGG", "*.ogg")]
        )
        if not path:
            return
        opened = {os.path.normcase(os.path.realpath(t["path"])) for t in self.tracks if t.get("path")} | getattr(self, "opened_files", set())
        if not path.lower().endswith((".wav", ".flac", ".ogg")):
            self.set_status("Save as .wav, .flac or .ogg.", "error")
            return
        if os.path.normcase(os.path.realpath(path)) in opened:
            self.set_status("That is a file you opened. Choose a different name.", "error")
            return
        tracks, total = self._capture_state(), self.total_samples()
        rate = self.project_sr
        job = self._save_job = threading.Event()
        result = {}
        ext = os.path.splitext(path)[1].lower()
        fd, temp = tempfile.mkstemp(suffix=ext, dir=os.path.dirname(path) or ".")
        os.close(fd)
        lock = threading.Lock()

        def remove_temp():
            try:
                os.unlink(temp)
            except FileNotFoundError:
                pass

        def abandon():
            # Leaving the editor cancels its own export and its Tk poll.
            # The worker removes the temporary output once it has closed it.
            with lock:
                job.set()
                if result.get("done"):
                    remove_temp()
            after = getattr(self, "_save_after", None)
            if after is not None:
                self.root.after_cancel(after)
                self._save_after = None
            self._save_job = None
            self._save_abandon = None

        self._save_abandon = abandon

        def work():
            try:
                mix = np.clip(self._mix(tracks, total), -1, 1)
                with sf.SoundFile(temp, "w", rate, 2) as out:
                    for i in range(0, len(mix), 65536):
                        if job.is_set():
                            break
                        out.write(mix[i:i + 65536])
            except Exception as e:
                result["error"] = e
            finally:
                with lock:
                    try:
                        if job.is_set():
                            remove_temp()
                    finally:
                        result["done"] = True

        def check():
            self._save_after = None
            if not result.get("done"):
                self._save_after = self.root.after(100, check)
                return
            self._save_job = None
            self._save_abandon = None
            self._save_button.config(text="Save…", state="normal")
            try:
                if job.is_set() or "error" in result:
                    remove_temp()
                    self.set_status(f"Could not save mix: {result['error']}" if "error" in result else "Save stopped.", "error")
                    return
                os.replace(temp, path)
                self.last_saved = path
                self.set_status(f"Saved mix: {os.path.basename(path)}", "success")
            except Exception as e:
                self.set_status(f"Could not save mix: {e}", "error")

        self._save_button.config(text="Stop")
        self.set_status("Saving…")
        threading.Thread(target=work, daemon=True).start()
        self._save_after = self.root.after(100, check)

    # --------------------------------------------------------------- info
    def _update_info(self):
        if not self.tracks:
            self.time_var.set("00:00.000")
            self.selection_var.set("Selection: —")
            return
        if not self.is_playing:
            self.time_var.set(_fmt_time(self.cursor_sample / self.project_sr))
        s = self.selection_indices()
        if s:
            a, b = s
            self.selection_var.set(f"Selection: {_fmt_time(a/self.project_sr)} → {_fmt_time(b/self.project_sr)}  ({(b-a)/self.project_sr:.3f}s)")
        else:
            self.selection_var.set("Selection: —")

    # -------------------------------------------------------------- cleanup
    def cleanup(self):
        self._unbind_own()
        if self._draft_after:  # an edit is still waiting to be saved
            self.root.after_cancel(self._draft_after)
            self._save_draft()
        self.stop()
        if self._dnd_bound:
            try:
                self.root.drop_target_unregister()
            except Exception:
                pass
            self._dnd_bound = False
        abandon = getattr(self, "_save_abandon", None)
        if abandon:
            abandon()

    def _bind_own(self, seq, func):
        # The root is this editor's toplevel, not the application-wide "all" tag.
        # Keep each ID so cleanup cannot remove any Hub or other app binding.
        fid = self.root.bind(seq, func, add="+")
        self._own_binds.append((seq, fid))
        return fid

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



AUDIO_OPEN_EXTS = (".wav", ".flac", ".ogg", ".aiff", ".aif", ".au", ".mp3", ".m4a")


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


def _denoiser_engine():
    """The Audio Denoiser's engine, carried inside this app."""
    import platform, shutil, subprocess, tempfile, threading, urllib.request, wave
    import numpy as np
    from types import SimpleNamespace
    from aio_paths import AIO_ROOT

    APP_ROOT = str(AIO_ROOT)
    TOOL_DIR = os.path.join(APP_ROOT, "Files", "Audio Editor")  # everything this app stores lives here
    DF_DIR = os.path.join(TOOL_DIR, "DeepFilter")
    OUT_DIR = os.path.join(TOOL_DIR, "Denoised Audio")  # default output folder
    _OLD_DF_DIR = os.path.join(APP_ROOT, "Files", "DeepFilter")  # earlier location
    FFMPEG_DIRS = [
        os.path.join(APP_ROOT, "Files", "FFmpeg"),
        os.path.join(APP_ROOT, "Files", "FFmpeg", "bin"),
    ]

    _REL = "https://github.com/Rikorose/DeepFilterNet/releases/download/v0.5.6/"
    _BINARIES = {
        ("linux", "x86_64"): ("deep-filter", "deep-filter-0.5.6-x86_64-unknown-linux-musl"),
        ("linux", "amd64"): ("deep-filter", "deep-filter-0.5.6-x86_64-unknown-linux-musl"),
        ("windows", "amd64"): ("deep-filter.exe", "deep-filter-0.5.6-x86_64-pc-windows-msvc.exe"),
        ("windows", "x86_64"): ("deep-filter.exe", "deep-filter-0.5.6-x86_64-pc-windows-msvc.exe"),
        ("darwin", "arm64"): ("deep-filter", "deep-filter-0.5.6-aarch64-apple-darwin"),
        ("darwin", "x86_64"): ("deep-filter", "deep-filter-0.5.6-x86_64-apple-darwin"),
    }

    AUDIO_EXTS = (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wma")
    TAIL_PAD_S = 0.4  # silence appended while processing (model lags a little), trimmed afterwards
    NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


    # ---------------------------------------------------------------------------
    # Audio helpers
    # ---------------------------------------------------------------------------
    def _find_ffmpeg():
        exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
        for d in FFMPEG_DIRS:
            p = os.path.join(d, exe)
            if os.path.isfile(p):
                return p
        return shutil.which("ffmpeg")


    def read_wav(path):
        """Read a 16-bit PCM wav as mono int16. Raises wave.Error / ValueError otherwise."""
        with wave.open(path, "rb") as w:
            if w.getsampwidth() != 2:
                raise ValueError("not 16-bit PCM")
            rate, ch = w.getframerate(), w.getnchannels()
            data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").copy()
        if ch > 1:
            data = data.reshape(-1, ch).astype(np.float32).mean(axis=1).astype(np.int16)
        return data, rate


    def write_wav(path, data, rate):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(data.astype("<i2").tobytes())


    def load_audio(path, tmp):
        """Return (mono int16 samples, rate) for any supported file."""
        if path.lower().endswith(".wav"):
            try:
                return read_wav(path)
            except Exception:
                pass  # 24-bit / float / odd wav -> fall through to ffmpeg
        ff = _find_ffmpeg()
        if not ff:
            raise RuntimeError("Needs ffmpeg to read this file (only 16-bit .wav works without it)")
        conv = os.path.join(tmp, "converted.wav")
        r = subprocess.run(
            [ff, "-y", "-i", path, "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", conv],
            capture_output=True, text=True, creationflags=NO_WINDOW,
        )
        if r.returncode != 0 or not os.path.exists(conv):
            raise RuntimeError("ffmpeg could not read this file")
        return read_wav(conv)


    # ---------------------------------------------------------------------------
    # deep-filter binary
    # ---------------------------------------------------------------------------
    def _binary_spec():
        return _BINARIES.get((platform.system().lower(), platform.machine().lower()))


    def binary_path():
        _migrate_old_dirs()
        spec = _binary_spec()
        return os.path.join(DF_DIR, spec[0]) if spec else None


    def _migrate_old_dirs():
        """Move the old Files/DeepFilter and Files/Denoised Audio folders into the new layout."""
        return  # never move another app's folders


    def ensure_binary(progress=None):
        _migrate_old_dirs()
        spec = _binary_spec()
        if not spec:
            raise RuntimeError(
                f"No automatic deep-filter build for {platform.system()} {platform.machine()}. "
                f"Download one from github.com/Rikorose/DeepFilterNet/releases/tag/v0.5.6 "
                f"and save it in {DF_DIR}"
            )
        dest = os.path.join(DF_DIR, spec[0])
        if os.path.isfile(dest):
            return dest
        os.makedirs(DF_DIR, exist_ok=True)
        tmp_dest = dest + ".part"
        req = urllib.request.Request(_REL + spec[1], headers={"User-Agent": "AIO-Hub"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp_dest, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                out.write(chunk)
                got += len(chunk)
                if progress and total:
                    progress(got / total)
        os.replace(tmp_dest, dest)
        if os.name != "nt":
            os.chmod(dest, 0o755)
        return dest


    class Cancelled(Exception):
        pass


    def denoise_samples(binary, data, rate, atten, post_filter, passes, tmp, proc_holder, cancel):
        pad = np.zeros(int(rate * TAIL_PAD_S), dtype=np.int16)
        cur = np.concatenate([data, pad])
        for k in range(passes):
            if cancel.is_set():
                raise Cancelled()
            inp = os.path.join(tmp, f"in{k}.wav")
            outdir = os.path.join(tmp, f"out{k}")
            write_wav(inp, cur, rate)
            cmd = [binary, "-D", "-a", str(atten), "-o", outdir, inp]
            if post_filter:
                cmd.insert(1, "--pf")
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                creationflags=NO_WINDOW,
            )
            proc_holder[0] = proc
            _, err = proc.communicate()
            proc_holder[0] = None
            if cancel.is_set():
                raise Cancelled()
            res = os.path.join(outdir, f"in{k}.wav")
            if proc.returncode != 0 or not os.path.exists(res):
                raise RuntimeError((err or "").strip()[-300:] or "deep-filter failed")
            cur, _ = read_wav(res)
        out = cur[: len(data)]
        if len(out) < len(data):
            out = np.concatenate([out, np.zeros(len(data) - len(out), dtype=np.int16)])
        return out

    return SimpleNamespace(binary_path=binary_path, ensure_binary=ensure_binary,
                           denoise_samples=denoise_samples)


def build(parent, root):
    editor = AudioEditor(parent, root)
    editor.frame.receive_paths = lambda paths: root.after(500, lambda: [editor._load_path(p, replace=False) for p in paths])
    return editor.frame, editor.cleanup


def receive(page, paths):
    accepted = ('.wav', '.flac', '.ogg', '.aiff', '.aif', '.au', '.mp3', '.m4a')
    good = [p for p in paths if os.path.isfile(p) and p.lower().endswith(accepted)]
    if len(good) < len(paths):
        from tkinter import messagebox
        messagebox.showinfo("Not added", "Some files are not a type this app opens.", parent=page)
    if good:
        page.receive_paths(good)
