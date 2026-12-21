"""Speech to Text: transcribe audio or video and make subtitles, all offline.

Uses the 'faster-whisper' package. Djinn Bin downloads it (and imageio-ffmpeg, which brings
FFmpeg) into this app's own folder when the app is added. The first time a model size is used
the app ASKS, then downloads it once into Files/Speech to Text/Models; after that no internet
is used.

For each file you get any of: .srt subtitles, .vtt subtitles and a plain .txt transcript, saved
in Files/Speech to Text/Transcripts (or a folder you choose, or next to the original file).
Video files can also get the subtitles put inside a NEW copy of the video. Originals are never
changed and no file is ever overwritten.

How the work runs (rule 13): a helper process (this same file started with --djinn-worker)
loads the model once and transcribes the files one by one, so the screen never freezes and Stop
can end everything at once, including FFmpeg. Every file gets its own hidden, uniquely named
folder; it is moved into place by the screen's thread, and only if that file is still current.
"""
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

import aio_djinn
import aio_paths
import theme
from aio_filedialog import folder_var

NAME = "Speech to Text"          # same as "name" in info.json
APP_FILE = globals().get("__file__")
AUDIO = (".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus")
VIDEO = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".flv", ".wmv", ".ts", ".mpg", ".mpeg")
MEDIA_EXTS = AUDIO + VIDEO
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MODEL_SIZES = ["tiny", "base", "small", "medium"]
MODEL_MB = {"tiny": 75, "base": 140, "small": 460, "medium": 1500}
LANGUAGES = [("Auto-detect", None), ("English", "en"), ("Spanish", "es"), ("French", "fr"),
             ("German", "de"), ("Italian", "it"), ("Portuguese", "pt"), ("Dutch", "nl"),
             ("Russian", "ru"), ("Japanese", "ja"), ("Korean", "ko"), ("Chinese", "zh"),
             ("Arabic", "ar"), ("Hindi", "hi"), ("Turkish", "tr"), ("Polish", "pl")]
EMBED_MODES = ["Selectable track (fast)", "Burned into the picture"]
_SOFT_CODEC = {".mp4": "mov_text", ".m4v": "mov_text", ".mov": "mov_text",
               ".mkv": "srt", ".webm": "webvtt"}
TEXT_OUTPUTS = (".srt", ".vtt", ".txt")


# ----------------------------------------------------------------------------
# Pure helpers
# ----------------------------------------------------------------------------
def _ts(seconds, sep=","):
    ms = int(round(max(0.0, seconds) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_srt(segments):
    return "\n".join(f"{i}\n{_ts(a)} --> {_ts(b)}\n{text.strip()}\n"
                     for i, (a, b, text) in enumerate(segments, 1))


def to_vtt(segments):
    out = ["WEBVTT\n"]
    for a, b, text in segments:
        out.append(f"{_ts(a, '.')} --> {_ts(b, '.')}\n{text.strip()}\n")
    return "\n".join(out)


def to_txt(segments):
    return "\n".join(t.strip() for _a, _b, t in segments if t.strip()) + "\n"


def short(exc):
    text = str(exc).strip().splitlines()
    return (text[-1] if text else repr(exc))[:300]


def unique_base(folder, stem):
    """folder/stem, or folder/stem (2) ..., so none of .srt .vtt .txt exists yet."""
    base = os.path.join(folder, stem)
    cand, n = base, 2
    while any(os.path.exists(cand + e) for e in TEXT_OUTPUTS):
        cand = f"{base} ({n})"
        n += 1
    return cand


def unique_file(folder, stem, ext):
    cand, n = os.path.join(folder, stem + ext), 2
    while os.path.exists(cand):
        cand = os.path.join(folder, f"{stem} ({n}){ext}")
        n += 1
    return cand


def models_dir():
    return str(aio_paths.tool_dir(NAME, "Models"))


def model_present(size):
    """True if this model size is already on this computer (then no internet is used at all)."""
    base = Path(models_dir())
    return any(base.glob(f"models--*faster-whisper-{size}/snapshots/*/model.bin"))


def unsafe_folder(folder):
    """Folders the app must not save into: Djinn Bin's own code, packages and system files."""
    try:
        target = Path(folder).resolve()
        root = aio_paths.AIO_ROOT.resolve()
    except OSError:
        return False
    bad_places = [root / "apps", root / "venv", root / "venvs", root / "Files" / "AIO",
                  root / "Files" / NAME / "work"]
    return any(target == bad or bad in target.parents for bad in bad_places)


def check_media(path):
    """THE one check every way a file gets in uses (Add Files, Add Folder, drop, Send to).
    Returns None if the file is fine, else a plain-words reason."""
    name = os.path.basename(path)
    if not os.path.isfile(path):
        return f"{name} is not a file I can read."
    if os.path.splitext(path)[1].lower() not in MEDIA_EXTS:
        return f"{name} is not an audio or video file I can read (its ending is not one of them)."
    try:
        if os.path.getsize(path) == 0:
            return f"{name} is empty."
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError as exc:
        return f"{name} could not be read ({exc.strerror or exc})."
    if b"\x00" not in head:  # real audio and video nearly always has zero bytes up front; text never does
        try:
            text = head.decode("utf-8")
            if text and sum(c.isprintable() or c in "\r\n\t" for c in text) / len(text) > 0.97:
                return f"{name} is really a text file, not audio or video."
        except UnicodeDecodeError:
            pass
    return None


# ----------------------------------------------------------------------------
# The helper process
# ----------------------------------------------------------------------------
def emit(kind, text=""):
    print(f"{kind} {text}".rstrip(), flush=True)


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def extract_audio(src, dst_wav):
    """Decode any audio/video to 16 kHz mono WAV, which is what Whisper wants."""
    cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", "-i", src, "-vn", "-ac", "1", "-ar", "16000",
           "-c:a", "pcm_s16le", dst_wav]
    proc = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)
    if proc.returncode != 0 or not os.path.isfile(dst_wav):
        err = proc.stderr.decode("utf-8", "replace").strip()
        tail = err.splitlines()[-1:] or ["unknown error"]
        if "does not contain any stream" in err or "Invalid argument" in err:
            raise RuntimeError("That file has no audio track to transcribe.")
        raise RuntimeError(f"FFmpeg couldn't read that file ({tail[0]}).")


def load_wav_samples(path):
    """Read our 16 kHz mono 16-bit WAV into a float32 array in [-1, 1]."""
    import wave
    import numpy as np
    with wave.open(path, "rb") as wf:
        if wf.getsampwidth() != 2 or wf.getnchannels() != 1:
            raise RuntimeError("Unexpected audio format after conversion.")
        raw = wf.readframes(wf.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def pick_device():
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16"
    except Exception:  # noqa: BLE001
        pass
    return "cpu", "int8"


def load_model(size, folder, local_only):
    from faster_whisper import WhisperModel
    device, ctype = pick_device()
    args = dict(download_root=folder, local_files_only=local_only)
    try:
        return WhisperModel(size, device=device, compute_type=ctype, **args)
    except Exception:
        if device == "cuda":     # GPU libraries missing/broken -> fall back to CPU
            return WhisperModel(size, device="cpu", compute_type="int8", **args)
        raise


def embed_command(src, srt_name, out, burn, ext):
    """FFmpeg arguments (after the ffmpeg binary) to add subtitles to a video. The subtitle file is
    given by bare name because the command runs from its folder (avoids path escaping problems)."""
    if burn:
        return ["-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats", "-i", src,
                "-vf", f"subtitles={srt_name}:force_style='Outline=2,Shadow=0'",
                "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
    codec = _SOFT_CODEC.get(ext, "srt")
    return ["-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats", "-i", src, "-i", srt_name,
            "-map", "0:v", "-map", "0:a?", "-map", "1:0", "-c", "copy", "-c:s", codec, out]


def embed_subtitles(src, segs, burn, folder, work, duration=0.0):
    """Write a NEW copy of `src` with `segs` embedded, into folder. Returns its path."""
    src_ext = os.path.splitext(src)[1].lower()
    if burn:
        out_ext = ".mp4"
    elif src_ext in _SOFT_CODEC:
        out_ext = src_ext
    else:
        out_ext = ".mkv"    # avi/flv/wmv/ts can't hold a text subtitle track; mkv can
    out = unique_file(folder, os.path.splitext(os.path.basename(src))[0] + " (subtitled)", out_ext)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        with open(os.path.join(tmp, "subs.srt"), "w", encoding="utf-8") as fh:
            fh.write(to_srt(segs))
        cmd = [ffmpeg_exe()] + embed_command(os.path.abspath(src), "subs.srt", out, burn, out_ext)
        proc = subprocess.Popen(cmd, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        err_lines = []
        t_err = threading.Thread(target=lambda: err_lines.extend(proc.stderr.read().splitlines()), daemon=True)
        t_err.start()
        for line in proc.stdout:
            if duration and line.startswith("out_time_us="):
                try:
                    emit("PCT", f"{min(1.0, int(line.split('=', 1)[1]) / 1_000_000 / duration) * 100:.1f}")
                except ValueError:
                    pass
        proc.wait()
        t_err.join(timeout=2)
    if proc.returncode != 0 or not os.path.isfile(out):
        try:
            os.remove(out)
        except OSError:
            pass
        err = " ".join(err_lines)
        if "No such filter" in err and "subtitles" in err:
            raise RuntimeError("This FFmpeg build can't burn subtitles into the picture (it lacks libass). "
                               "Choose \"Selectable track\" instead.")
        raise RuntimeError(f"FFmpeg couldn't embed the subtitles ({err_lines[-1] if err_lines else 'unknown error'}).")
    return out


def process(whisper, job):
    """One file, inside the helper. Everything it makes goes into job['staging']."""
    src, staging = job["src"], job["staging"]
    name = os.path.basename(src)
    stem = os.path.splitext(name)[0]
    with tempfile.TemporaryDirectory(dir=job["work"]) as tmp:
        wav = os.path.join(tmp, "audio.wav")
        emit("STATUS", f"Reading audio from {name}…")
        extract_audio(src, wav)
        samples = load_wav_samples(wav)
    emit("PCT", "0")
    emit("STATUS", "Transcribing…")
    seg_iter, meta = whisper.transcribe(samples, language=job["lang"], vad_filter=True, beam_size=5)
    info = f"{getattr(meta, 'language', '?')}"
    total = float(getattr(meta, "duration", 0) or 0)
    segs = []
    for s in seg_iter:
        segs.append((s.start, s.end, s.text))
        emit("SEG", f"{s.start:.3f} {s.end:.3f} {' '.join(s.text.split())}")
        if total:
            emit("PCT", f"{min(1.0, s.end / total) * 100:.1f}")
    for ext, fn in ((".srt", to_srt), (".vtt", to_vtt), (".txt", to_txt)):
        if ext in job["want"]:
            path = os.path.join(staging, stem + ext)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(fn(segs))
            emit("SAVED", path)
    if job["embed"] is not None:
        if os.path.splitext(src)[1].lower() not in VIDEO:
            info += f"; not embedded, since {name} isn't a video"
        elif not segs:
            info += "; no speech found, so nothing to embed"
        else:
            emit("STATUS", "Embedding subtitles…" + (" (this re-encodes the video, so it takes a while)"
                                                     if job["embed"] else ""))
            dur = max([b for _a, b, _t in segs] + [0.0])
            try:
                emit("SAVED", embed_subtitles(src, segs, job["embed"], staging, job["work"], dur))
            except RuntimeError as exc:
                info += f"; subtitles NOT embedded: {exc}"
    emit("NOTE", info)


def worker_main(setup):
    """Helper process: load the model once, then do one file for every line on stdin."""
    try:
        emit("STATUS", ("Loading the model…" if setup["local_only"]
                        else f"Downloading the “{setup['model']}” model (once)…"))
        whisper = load_model(setup["model"], setup["models_dir"], setup["local_only"])
    except Exception as exc:  # noqa: BLE001
        emit("ERR", f"The “{setup['model']}” model could not be loaded: {short(exc)}")
        sys.exit(1)
    emit("READY")
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            process(whisper, json.loads(line))
            emit("ITEMDONE")
        except Exception as exc:  # noqa: BLE001
            emit("ITEMERR", short(exc))


# ----------------------------------------------------------------------------
# Stopping things (rule 13)
# ----------------------------------------------------------------------------
def kill_tree(proc):
    """End the helper and every program it started (FFmpeg...), at once."""
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=NO_WINDOW, timeout=10)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def child_env():
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)   # includes this app's packages folder
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    # Anything the model download keeps stays in this app's own Models folder.
    env["HF_HOME"] = os.path.join(models_dir(), ".hf")
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    return env


# ----------------------------------------------------------------------------
# Screen
# ----------------------------------------------------------------------------
class Item:
    def __init__(self, number, path):
        self.id, self.path = number, path
        self.opts = None            # the settings it will use, fixed when it starts
        self.segs, self.files, self.saved = [], [], []
        self.state = "waiting"      # waiting, running, done, failed, stopped
        self.note, self.pct, self.base = "", 0.0, None
        self.stage = self.work = None


class Worker:
    """One helper process: one model, one file at a time."""
    def __init__(self, number, model):
        self.id, self.model = number, model
        self.proc, self.item, self.tail = None, None, []
        self.error = ""


def build(parent, root):
    container = theme.Frame(parent)
    import importlib.util
    if importlib.util.find_spec("faster_whisper") is None:
        theme.Label(container, text=("Speech to Text could not find its 'faster-whisper' package.\n\n"
                                     "Fix: remove this app and add it again. Djinn Bin downloads the package "
                                     "into the app's own folder (apps/speech_to_text/packages) when you "
                                     "press Add app."),
                    muted=True, wraplength=640, justify="left").pack(padx=24, pady=24, anchor="w")
        return container, None

    transcripts = str(aio_paths.tool_dir(NAME, "Transcripts"))
    workroot = aio_paths.temp_dir(NAME)
    v_model = tk.StringVar(value="base")
    v_lang = tk.StringVar(value="Auto-detect")
    v_srt, v_vtt, v_txt = tk.BooleanVar(value=True), tk.BooleanVar(value=False), tk.BooleanVar(value=True)
    out_var = folder_var(transcripts)
    v_next = tk.BooleanVar(value=False)      # save next to each original file instead
    v_embed = tk.BooleanVar(value=False)
    v_embed_mode = tk.StringVar(value=EMBED_MODES[0])

    items, undo_stack, redo_stack, events = [], [], [], queue.Queue()
    workers = {}
    st = {"worker": None, "running": False, "cleaning": 0, "counter": 0, "wcounter": 0,
          "after": None, "alive": True, "allowed": set(), "view": None, "shown": 0}

    theme.Label(container, text="Add audio or video files (or drop them here), pick a model and language, and "
                                "Transcribe. Bigger models are more accurate but slower. You can keep adding "
                                "files while it works.", muted=True, wraplength=900,
                justify="left").pack(anchor="w", padx=12, pady=(10, 4))

    status = theme.StatusLine(container)
    status.pack(side="bottom", anchor="w", padx=12, pady=(0, 6))
    bar = theme.Frame(container)
    bar.pack(side="bottom", fill="x", padx=12, pady=(4, 2))
    out_row = theme.Frame(container)
    out_row.pack(side="bottom", fill="x", padx=12, pady=(2, 2))
    confirm = theme.ConfirmBar(container)

    theme.Label(out_row, text="Save to:").pack(side="left", padx=(0, 4))
    out_entry = theme.Entry(out_row, textvariable=out_var)
    out_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

    def browse_out():
        start = out_var.get().strip()
        chosen = filedialog.askdirectory(title="Choose where to save transcripts",
                                         initialdir=start if os.path.isdir(start) else transcripts)
        if chosen:
            out_var.set(chosen)

    out_btn = theme.Button(out_row, "Browse…", command=browse_out)
    out_btn.pack(side="left", padx=2)

    def open_folder():
        folder = current_dest() or transcripts
        if not os.path.isdir(folder):
            status.warning("That folder doesn't exist yet.")
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(folder)  # noqa: S606
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except OSError as exc:
            status.error(f"Couldn't open the folder: {exc}")

    theme.Button(out_row, "Open Folder", command=open_folder).pack(side="left", padx=2)

    def on_next_toggle():
        state = "disabled" if v_next.get() else "normal"
        out_entry.config(state=state)
        out_btn.config(state=state)

    theme.Checkbutton(out_row, text="Next to the original", variable=v_next,
                      command=on_next_toggle).pack(side="left", padx=(8, 0))

    opts = theme.Frame(container)
    opts.pack(fill="x", padx=12, pady=(0, 4))
    theme.Label(opts, text="Model:").pack(side="left", padx=(0, 4))
    ttk.Combobox(opts, textvariable=v_model, values=MODEL_SIZES, width=8,
                 state="readonly").pack(side="left", padx=(0, 12))
    theme.Label(opts, text="Language:").pack(side="left", padx=(0, 4))
    ttk.Combobox(opts, textvariable=v_lang, values=[n for n, _ in LANGUAGES], width=12,
                 state="readonly").pack(side="left", padx=(0, 12))
    theme.Label(opts, text="Save:").pack(side="left", padx=(0, 4))
    theme.Checkbutton(opts, text=".srt", variable=v_srt).pack(side="left")
    theme.Checkbutton(opts, text=".vtt", variable=v_vtt).pack(side="left")
    theme.Checkbutton(opts, text=".txt", variable=v_txt).pack(side="left", padx=(0, 12))
    opts2 = theme.Frame(container)
    opts2.pack(fill="x", padx=12, pady=(0, 4))
    theme.Checkbutton(opts2, text="Embed subtitles into the video", variable=v_embed).pack(side="left")
    ttk.Combobox(opts2, textvariable=v_embed_mode, values=EMBED_MODES, width=22,
                 state="readonly").pack(side="left", padx=(8, 8))
    theme.Label(opts2, text="Makes a new copy, “… (subtitled)”. Video files only.", muted=True,
                size=9).pack(side="left")

    body = theme.Frame(container)
    body.pack(fill="both", expand=True, padx=12, pady=(0, 2))
    left = theme.Frame(body)
    left.pack(side="left", fill="both", expand=True)
    theme.Label(left, text="Files", muted=True, size=9).pack(anchor="w")
    lb = theme.Listbox(left, selectmode="extended", activestyle="none", height=8)
    lb.pack(side="left", fill="both", expand=True)
    sbl = tk.Scrollbar(left, orient="vertical", command=lb.yview)
    sbl.pack(side="right", fill="y")
    lb.config(yscrollcommand=sbl.set)
    right = theme.Frame(body)
    right.pack(side="left", fill="both", expand=True, padx=(8, 0))
    theme.Label(right, text="Transcript (of the selected file, or the one being done)", muted=True,
                size=9).pack(anchor="w")
    txt = theme.Text(right, wrap="word", height=8)
    aio_paths.remember_text("Speech to Text", "txt", txt)
    txt.pack(fill="both", expand=True)
    txt.config(state="disabled")

    # ---- helpers ---------------------------------------------------------------------------------
    def current_dest():
        """None = save next to each original; otherwise the folder to save into."""
        if v_next.get():
            return None
        return out_var.get().strip().strip('"') or transcripts

    def settings():
        want = [e for e, v in ((".srt", v_srt), (".vtt", v_vtt), (".txt", v_txt)) if v.get()]
        embed = (v_embed_mode.get() == EMBED_MODES[1]) if v_embed.get() else None   # None = off, True = burn in
        return {"model": v_model.get(), "lang": dict(LANGUAGES).get(v_lang.get()),
                "want": want, "embed": embed, "dest": current_dest()}

    def dest_of(item):
        return os.path.dirname(item.path) if item.opts["dest"] is None else item.opts["dest"]

    def busy():
        return st["running"] or st["cleaning"] > 0

    def label(item):
        name = os.path.basename(item.path)
        head = {"waiting": "…   ", "running": f"▶ {item.pct:.0f}%  ", "done": "✓   ",
                "failed": "✗   ", "stopped": "■   "}[item.state]
        return f"  {head} {name}" + (f"   —   {item.note}" if item.note else "")

    def redraw(keep=None):
        picked = {items[i].id for i in lb.curselection() if i < len(items)} if keep is None else keep
        lb.delete(0, "end")
        for index, item in enumerate(items):
            lb.insert("end", label(item))
            if item.id in picked:
                lb.selection_set(index)
        running = busy()
        go_btn.config(state="disabled" if st["running"] else "normal")
        stop_btn.config(state="normal" if running else "disabled")
        undo_btn.config(state="normal" if undo_stack and not running else "disabled")
        redo_btn.config(state="normal" if redo_stack and not running else "disabled")
        item = running_item()
        pbar.config(value=item.pct if item else 0)
        sync_view()

    def running_item():
        w = st["worker"]
        return w.item if w is not None else None

    # ---- the transcript pane shows what belongs to the selected file ---------------------------
    def view_target():
        picked = [items[i] for i in lb.curselection() if i < len(items)]
        return picked[0] if picked else (running_item() or next((i for i in reversed(items) if i.segs), None))

    def sync_view():
        target = view_target()
        if target is not st["view"]:
            st["view"], st["shown"] = target, 0
            txt.config(state="normal")
            txt.delete("1.0", "end")
            txt.config(state="disabled")
        if target is not None and len(target.segs) > st["shown"]:
            txt.config(state="normal")
            for a, _b, t in target.segs[st["shown"]:]:
                txt.insert("end", f"[{_ts(a, '.')[:-4]}] {t.strip()}\n")
            txt.see("end")
            txt.config(state="disabled")
            st["shown"] = len(target.segs)

    lb.bind("<<ListboxSelect>>", lambda _e: sync_view())

    # ---- the list, with Undo and Redo (one action = one press) ------------------------------------
    def commit(new_items):
        undo_stack.append(list(items))
        redo_stack.clear()
        items[:] = new_items

    def need_idle():
        if busy():
            status.warning("Press Stop first.")
            return False
        return True

    def undo():
        if need_idle() and undo_stack:
            redo_stack.append(list(items))
            items[:] = undo_stack.pop()
            status.set("Undone.", "muted")
            redraw()

    def redo():
        if need_idle() and redo_stack:
            undo_stack.append(list(items))
            items[:] = redo_stack.pop()
            status.set("Redone.", "muted")
            redraw()

    def remove():
        picked = [i for i in lb.curselection() if i < len(items)]
        if not picked:
            status.warning("Select a file in the list first.")
            return
        if any(items[i].state == "running" for i in picked):
            status.warning("That file is being done right now. Press Stop first.")
            return
        keep = [it for i, it in enumerate(items) if i not in picked]
        commit(keep)
        redraw(keep=set())
        status.set(f"Removed {len(picked)} from the list. Undo brings it back. Your files were not touched.", "muted")

    def clear_all():
        if not need_idle():
            return
        if not items:
            status.set("Nothing to clear.", "muted")
            return
        commit([])
        redraw(keep=set())
        status.set("Cleared the list. Undo brings it back. Saved files were not touched.", "muted")

    # ---- every way a file gets in goes through here (Add Files, Add Folder, drop, Send to) ---------
    def accept_files(paths, how="Added"):
        found, _ = theme.expand_drop(paths, exts=MEDIA_EXTS, recursive=False)
        loose = [p for p in paths if os.path.isfile(p) and p not in found]   # wrong endings get explained below
        have = {os.path.normcase(i.path) for i in items}
        fresh, problems = [], []
        for path in found + loose:
            if os.path.normcase(path) in have or any(os.path.normcase(path) == os.path.normcase(f.path) for f in fresh):
                continue
            why = check_media(path)
            if why:
                problems.append(why)
                continue
            st["counter"] += 1
            item = Item(st["counter"], path)
            if st["running"]:
                item.opts = settings()     # added during a run: uses the settings as they are right now
            fresh.append(item)
        if fresh:
            commit(items + fresh)
            redraw()
        text = f"{how} {len(fresh)} file(s)." if fresh else "Nothing was added."
        if fresh and st["running"]:
            text += " They will be done in turn."
        if problems:
            text += " " + " ".join(problems[:2]) + (f" (+{len(problems) - 2} more were refused.)" if len(problems) > 2 else "")
        (status.warning if problems and not fresh else status.info)(text)
        return len(fresh)

    def browse():
        kinds = [("Audio and video", " ".join("*" + e for e in MEDIA_EXTS))]
        chosen = filedialog.askopenfilenames(title="Choose audio or video files", filetypes=kinds)
        if chosen:
            accept_files(list(chosen))

    def browse_folder():
        chosen = filedialog.askdirectory(title="Choose a folder with audio or video files")
        if chosen:
            accept_files([chosen])

    # ---- running ------------------------------------------------------------------------------------
    def start():
        if st["running"]:
            return
        todo = [i for i in items if i.state in ("waiting", "failed", "stopped")]
        if not todo:
            status.warning("Add at least one audio or video file." if not items
                           else "Everything in the list is already done.")
            return
        now = settings()
        if not now["want"] and now["embed"] is None:
            status.warning("Tick at least one output format, or embed the subtitles.")
            return
        if not ffmpeg_exe():
            status.error("FFmpeg was not found. Remove this app and add it again.")
            return
        for item in todo:
            if item.state != "waiting" or item.opts is None:
                item.state, item.note, item.segs = "waiting", "", []
                item.opts = now
        missing = sorted({i.opts["model"] for i in todo if not model_present(i.opts["model"])} - st["allowed"],
                         key=MODEL_SIZES.index)
        if missing:
            sizes = ", ".join(f"“{m}” (about {MODEL_MB[m]} MB)" for m in missing)
            confirm.ask(f"The {sizes} model isn't on this computer yet. Download it now? It is saved once in "
                        f"Files/{NAME}/Models, and after that no internet is used.",
                        on_yes=lambda: (st["allowed"].update(missing), begin()),
                        on_no=lambda: status.set("Not started. Pick a model you already have, or say yes to download.",
                                                 "muted"),
                        confirm_text="Download", cancel_text="Cancel",
                        pack_kw=dict(side="bottom", fill="x", padx=12, pady=(0, 4)))
            return
        begin()

    def begin():
        st["running"] = True
        redraw()
        status.info("Working…")
        dispatch()
        schedule()

    def spawn(model):
        st["wcounter"] += 1
        w = Worker(st["wcounter"], model)
        setup = {"model": model, "models_dir": models_dir(), "local_only": model_present(model)}
        kw = {"start_new_session": True} if os.name != "nt" else {}
        w.proc = subprocess.Popen([sys.executable, APP_FILE, "--djinn-worker", json.dumps(setup)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf-8", errors="replace", env=child_env(),
                                  creationflags=NO_WINDOW, **kw)
        workers[w.id] = w
        threading.Thread(target=reader, args=(w,), daemon=True).start()
        return w

    def reader(w):   # background thread: only reads output, never touches the screen
        for line in w.proc.stdout:
            events.put((w.id, "line", line.rstrip("\r\n")))
        events.put((w.id, "end", w.proc.wait()))

    def retire(w):
        """No more work for this helper: close its input so it exits by itself."""
        try:
            w.proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        if st["worker"] is w:
            st["worker"] = None

    def dispatch():
        """Give the next waiting file to the helper (starting one if needed). Screen's thread only."""
        if not st["running"] or st["cleaning"]:
            return
        w = st["worker"]
        if w is not None and w.item is not None:
            return                                    # busy with a file
        waiting = [i for i in items if i.state == "waiting"]
        if not waiting:
            if w is not None:
                retire(w)
            st["running"] = False
            done = sum(1 for i in items if i.state == "done")
            bad = sum(1 for i in items if i.state == "failed")
            (status.warning if bad else status.success)(
                f"Finished. {done} done" + (f", {bad} failed." if bad else "."))
            redraw()
            return
        nxt = next((i for i in waiting if w is not None and i.opts["model"] == w.model), None)
        if nxt is None:
            if w is not None:
                retire(w)
            nxt = waiting[0]
            model = nxt.opts["model"]
            if not model_present(model) and model not in st["allowed"]:
                fail(nxt, f"the “{model}” model isn't downloaded. Press Stop, then Transcribe to be asked.")
                dispatch()
                return
            try:
                w = spawn(model)
            except (OSError, TypeError) as exc:
                fail(nxt, f"could not start the helper: {short(exc)}")
                dispatch()
                return
            st["worker"] = w
            status.info(f"Loading the “{model}” model…" if model_present(model)
                        else f"Downloading the “{model}” model (once)…")
        send(w, nxt)

    def send(w, item):
        folder = dest_of(item)
        try:
            if unsafe_folder(folder):
                raise OSError("Pick a folder outside Djinn Bin's own folders.")
            os.makedirs(folder, exist_ok=True)
            tag = f"{item.id}-{secrets.token_hex(4)}"
            item.stage = os.path.join(folder, f".djinn-stt-{tag}")    # next to where it will end up
            item.work = str(workroot / f"job-{tag}")
            os.makedirs(item.stage)
            os.makedirs(item.work)
            job = {"src": item.path, "lang": item.opts["lang"], "want": item.opts["want"],
                   "embed": item.opts["embed"], "staging": item.stage, "work": item.work}
            w.proc.stdin.write(json.dumps(job) + "\n")
            w.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            drop_dirs(item)
            fail(item, short(exc))
            dispatch()
            return
        item.state, item.pct, item.segs, item.files, item.note = "running", 0.0, [], [], ""
        w.item = item
        redraw()

    def drop_dirs(item):
        for folder in (item.stage, item.work):
            if folder:
                shutil.rmtree(folder, ignore_errors=True)    # only this file's own folders
        item.stage = item.work = None

    def fail(item, why):
        item.state, item.note = "failed", why

    def schedule():
        if st["after"] is None and st["alive"]:
            st["after"] = root.after(150, poll)

    def poll():
        st["after"] = None
        if not st["alive"] or not container.winfo_exists():
            return
        try:
            while True:
                number, kind, data = events.get_nowait()
                if kind == "cleaned":
                    st["cleaning"] -= 1
                    redraw()
                    dispatch()
                    continue
                w = workers.get(number)
                if w is None:
                    continue                       # a helper that was stopped: ignore it
                if kind == "line":
                    on_line(w, data)
                else:
                    on_end(w, data)
        except queue.Empty:
            pass
        item = running_item()
        if item is not None:
            pbar.config(value=item.pct)
            sync_view()
            refresh_row(item)
        if st["running"] or st["cleaning"]:
            schedule()

    def refresh_row(item):
        if item in items:
            index = items.index(item)
            selected = lb.selection_includes(index)
            lb.delete(index)
            lb.insert(index, label(item))
            if selected:
                lb.selection_set(index)

    def on_line(w, line):
        word, _, rest = line.partition(" ")
        item = w.item
        if word == "STATUS":
            status.info(rest)
        elif word == "ERR":
            w.error = rest
        elif item is None:
            if line.strip():
                w.tail = (w.tail + [line.strip()])[-6:]
        elif word == "PCT":
            try:
                item.pct = float(rest)
            except ValueError:
                pass
        elif word == "SEG":
            parts = rest.split(" ", 2)
            try:
                item.segs.append((float(parts[0]), float(parts[1]), parts[2] if len(parts) > 2 else ""))
            except (ValueError, IndexError):
                pass
        elif word == "SAVED":
            item.files.append(rest)
        elif word == "NOTE":
            item.note = rest
        elif word == "ITEMDONE":
            finish_item(w, item)
        elif word == "ITEMERR":
            drop_dirs(item)
            fail(item, rest)
            w.item = None
            redraw()
            dispatch()
        elif line.strip():
            w.tail = (w.tail + [line.strip()])[-6:]

    def on_end(w, code):
        """The helper exited. If it was in the middle of a file, that file failed."""
        workers.pop(w.id, None)
        if st["worker"] is w:
            st["worker"] = None
        item = w.item
        if item is not None:
            drop_dirs(item)
            fail(item, w.error or (w.tail[-1][:200] if w.tail else "the helper stopped unexpectedly"))
            w.item = None
            redraw()
        elif w.error and st["running"]:
            status.error(w.error[:200])
        dispatch()

    def finish_item(w, item):
        """On the screen's thread, and only for the file this helper is currently doing."""
        w.item = None
        try:
            folder = dest_of(item)
            if unsafe_folder(folder):
                raise OSError("Pick a folder outside Djinn Bin's own folders.")
            os.makedirs(folder, exist_ok=True)
            stage = os.path.normcase(os.path.abspath(item.stage))
            placed = []
            for staged in item.files:
                if os.path.normcase(os.path.abspath(os.path.dirname(staged))) != stage or not os.path.isfile(staged):
                    continue
                ext = os.path.splitext(staged)[1].lower()
                if ext in TEXT_OUTPUTS:
                    if item.base is None:   # one shared name for the subtitle files of this file
                        item.base = unique_base(folder, os.path.splitext(os.path.basename(item.path))[0])
                    dest = item.base + ext
                else:
                    dest = unique_file(folder, os.path.splitext(os.path.basename(staged))[0], ext)
                os.replace(staged, dest)    # same folder tree: instant, and never overwrites
                placed.append(dest)
            item.saved = placed
            item.state = "done"
            item.note = f"{item.note}; saved {len(placed)} file(s)" if item.note else f"saved {len(placed)} file(s)"
        except OSError as exc:
            fail(item, short(exc))
        drop_dirs(item)
        redraw()
        dispatch()

    def tidy_models():
        """After a Stop in the middle of a model download: delete the half-downloaded files."""
        for folder, _dirs, names in os.walk(models_dir()):
            for name in names:
                if name.endswith(".incomplete"):
                    try:
                        os.remove(os.path.join(folder, name))
                    except OSError:
                        pass

    def stop():
        if not busy():
            status.set("Nothing is running.", "muted")
            return
        st["running"] = False
        stopping = [(w, w.item) for w in workers.values()]
        st["worker"] = None
        for w, item in stopping:
            kill_tree(w.proc)
            if item is not None:
                item.state, item.note = "stopped", "stopped, nothing half-made was kept"
                w.item = None
        workers.clear()
        st["cleaning"] += 1

        def worker():  # background thread: wait for the helpers to be gone, then remove only their folders
            for w, item in stopping:
                try:
                    w.proc.wait(timeout=15)
                except Exception:  # noqa: BLE001
                    kill_tree(w.proc)
                if item is not None:
                    drop_dirs(item)
            tidy_models()
            events.put((0, "cleaned", None))

        threading.Thread(target=worker, daemon=True).start()
        status.warning("Stopped. The unfinished subtitles were deleted.")
        redraw()
        schedule()

    def sendable():
        picked = [items[i] for i in lb.curselection() if i < len(items)]
        chosen = picked or [i for i in items if i.state == "done"]
        return [p for i in chosen if i.state == "done" for p in i.saved if os.path.isfile(p)]

    # ---- buttons --------------------------------------------------------------------------------------
    for text, command in (("Add Files…", browse), ("Add Folder…", browse_folder),
                          ("Remove Selected", remove), ("Clear", clear_all)):
        theme.Button(bar, text, command=command).pack(side="left", padx=3)
    undo_btn = theme.Button(bar, "Undo", command=undo, state="disabled")
    redo_btn = theme.Button(bar, "Redo", command=redo, state="disabled")
    undo_btn.pack(side="left", padx=(12, 3))
    redo_btn.pack(side="left", padx=3)
    go_btn = theme.Button(bar, "Transcribe", kind="primary", command=start)
    go_btn.pack(side="right", padx=3)
    aio_djinn.send_button(bar, sendable).pack(side="right", padx=3)
    stop_btn = theme.Button(bar, "Stop", kind="danger", command=stop, state="disabled")
    stop_btn.pack(side="right", padx=3)
    pbar = theme.Progressbar(bar, maximum=100, length=160)
    pbar.pack(side="right", padx=8)

    theme.enable_drop(root, [container], lambda paths: accept_files(paths, "Dropped"), highlight=container)

    def stop_function():
        """Called when the person leaves: end everything and remove only our own temporary folders."""
        st["alive"] = False
        if st["after"] is not None:
            try:
                root.after_cancel(st["after"])
            except Exception:  # noqa: BLE001
                pass
        for w in list(workers.values()):
            kill_tree(w.proc)
            try:
                w.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
            if w.item is not None:
                drop_dirs(w.item)
        tidy_models()

    container.receive_files = lambda paths: accept_files(paths, "Received")
    status.set("Add files to begin.", "muted")
    redraw()
    return container, stop_function


def receive(page, paths):
    """Files chosen in the Incoming tray. They go through the very same checks as Add Files."""
    page.receive_files(paths)


if __name__ == "__main__" and len(sys.argv) > 2 and sys.argv[1] == "--djinn-worker":
    worker_main(json.loads(sys.argv[2]))
