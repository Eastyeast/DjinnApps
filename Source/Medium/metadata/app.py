"""Metadata: see what's hidden inside your photos and videos, and remove it.

Photos and videos quietly carry extra information: where it was taken (GPS),
when, the camera or phone model and serial number, the editing software, and
sometimes the owner's name. Add files (or drop them here), click one to see
everything it contains, then press Clean to save a copy without it.

  * Your original is never changed. Clean copies are named "<name> (clean)".
  * Photos: JPEGs are cleaned losslessly (the picture data isn't touched).
    PNG, WebP, TIFF and BMP are re-saved without the extra data.
  * Videos: the audio and video are copied as-is (no quality loss and no
    re-encoding). Location, dates, device info and phone/camera telemetry
    tracks (such as GoPro GPS) are removed.
  * Rotation is always kept, so portrait photos and videos stay upright.
"""

import json
import os
import queue
import re
import struct
import subprocess
import sys
import threading
import tkinter as tk
import uuid
from tkinter import filedialog, ttk

import aio_djinn
import aio_paths
import theme
from aio_filedialog import folder_var

TOOL = "Metadata"

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp")
VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi")
MEDIA_EXTS = IMAGE_EXTS + VIDEO_EXTS
_NO_WINDOW = 0x08000000 if sys.platform.startswith("win") else 0

# Words that mark a tag as privacy-sensitive (matched against the lowercase tag name).
SENSITIVE = ("gps", "location", "latitude", "longitude", "date", "time", "make", "model", "serial",
             "owner", "artist", "author", "copyright", "software", "host", "comment", "unique",
             "creator", "xmp", "city", "country", "apple", "encoder", "title", "description")


def is_sensitive(tag):
    t = tag.lower()
    if t in ("compatible_brands", "major_brand", "minor_version", "timescale", "duration"):
        return False
    return any(w in t for w in SENSITIVE)


def ffmpeg_exe():
    import imageio_ffmpeg  # in this app's own packages folder
    return imageio_ffmpeg.get_ffmpeg_exe()


class Stopped(Exception):
    pass


class Job:
    """One background run, so Stop only ever touches its own processes and files."""

    def __init__(self):
        self.stop = threading.Event()
        self.proc = None

    def run(self, cmd):
        if self.stop.is_set():
            raise Stopped
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                     errors="replace", creationflags=_NO_WINDOW)
        if self.stop.is_set():
            self.proc.kill()
        out, err = self.proc.communicate()
        if self.stop.is_set():
            raise Stopped
        return self.proc.returncode, out, err

    def kill(self):
        self.stop.set()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()


def check_file(path):
    """None if this really is a photo or video the app takes, else why not.
    Every way a file gets in (Add Files, Add Folder, drop, Send to) goes through here."""
    name, ext = os.path.basename(path), os.path.splitext(path)[1].lower()
    if ext not in MEDIA_EXTS:
        return f"{name} is not a photo or video this app takes."
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return f"{name} could not be opened."
    riff = head[:4] == b"RIFF"
    if ext in (".jpg", ".jpeg"):
        good = head.startswith(b"\xff\xd8\xff")
    elif ext == ".png":
        good = head.startswith(b"\x89PNG\r\n\x1a\n")
    elif ext == ".webp":
        good = riff and head[8:12] == b"WEBP"
    elif ext in (".tif", ".tiff"):
        good = head[:4] in (b"II*\x00", b"MM\x00*")
    elif ext == ".bmp":
        good = head[:2] == b"BM"
    elif ext in (".mp4", ".mov", ".m4v"):
        good = head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")
    elif ext == ".avi":
        good = riff and head[8:12] == b"AVI "
    else:  # mkv, webm
        good = head[:4] == b"\x1aE\xdf\xa3"
    return None if good else f"{name} is not really a {ext[1:]} file."


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def unique_path(folder, stem, ext):
    cand = os.path.join(folder, stem + ext)
    n = 2
    while os.path.exists(cand):
        cand = os.path.join(folder, f"{stem} ({n}){ext}")
        n += 1
    return cand


# ----------------------------------------------------------------------------
# Reading
# ----------------------------------------------------------------------------
def _fmt_value(v):
    if isinstance(v, bytes):
        try:
            txt = v.decode("utf-8")
            if txt.isprintable():
                return txt[:300]
        except UnicodeDecodeError:
            pass
        return f"<{len(v)} bytes of data>"
    if isinstance(v, (tuple, list)):
        return ", ".join(_fmt_value(x) for x in v)
    try:
        if hasattr(v, "numerator") and not isinstance(v, int):
            return f"{float(v):.6g}"
    except Exception:  # noqa: BLE001
        pass
    return str(v)[:300]


def _dms(vals, ref):
    try:
        d, m, s = (float(x) for x in vals)
        dec = d + m / 60 + s / 3600
        return -dec if ref in ("S", "W") else dec
    except Exception:  # noqa: BLE001
        return None


def read_image(path):
    """Returns (rows, has_gps). rows are (group, tag, value)."""
    from PIL import ExifTags, Image
    rows, gps_found = [], False
    with Image.open(path) as im:
        rows.append(("File", "Format", f"{im.format}, {im.width}×{im.height} px"))
        exif = im.getexif()
        for tag_id, val in exif.items():
            rows.append(("Camera & image", ExifTags.TAGS.get(tag_id, f"Tag {tag_id}"), _fmt_value(val)))
        for ifd_id, group in ((0x8769, "Camera settings"),):
            try:
                for tag_id, val in exif.get_ifd(ifd_id).items():
                    rows.append((group, ExifTags.TAGS.get(tag_id, f"Tag {tag_id}"), _fmt_value(val)))
            except Exception:  # noqa: BLE001
                pass
        try:
            gps = exif.get_ifd(0x8825)
        except Exception:  # noqa: BLE001
            gps = {}
        if gps:
            gps_found = True
            for tag_id, val in gps.items():
                rows.append(("GPS location", ExifTags.GPSTAGS.get(tag_id, f"GPS {tag_id}"), _fmt_value(val)))
            lat = _dms(gps.get(2), gps.get(1)) if gps.get(2) else None
            lon = _dms(gps.get(4), gps.get(3)) if gps.get(4) else None
            if lat is not None and lon is not None:
                rows.insert(1, ("GPS location", "Position (decimal)", f"{lat:.6f}, {lon:.6f}"))
        for key, val in im.info.items():
            if key in ("exif", "icc_profile", "dpi", "transparency", "gamma", "progressive",
                       "progression", "jfif", "jfif_version", "jfif_unit", "jfif_density", "adobe",
                       "adobe_transform", "interlace", "duration", "loop", "background", "srgb", "chromaticity"):
                continue
            if key in ("xmp", "XML:com.adobe.xmp") and isinstance(val, (bytes, str)):
                rows.append(("Embedded XMP", "XMP data", f"{len(val)} bytes (may hold dates, software, edit history)"))
            else:
                rows.append(("Other data", str(key), _fmt_value(val)))
    return rows, gps_found


def parse_probe(text):
    """Turn what "ffmpeg -i" prints into (rows, has_gps)."""
    rows, gps_found, label, key = [], False, None, None
    in_tags = False
    for line in text.splitlines():
        m = re.match(r"Input #0, (.+?), from ", line)
        if m:
            label = "Video info"
            rows.append(("File", "Format", m.group(1)))
            continue
        if label is None:
            continue
        m = re.match(r"\s*Stream #0:(\d+)[^:]*(?::\s)?.*?(Video|Audio|Subtitle|Data|Attachment): (.*)", line)
        if m:
            index, kind, detail = m.group(1), m.group(2).lower(), m.group(3)
            label = f"Stream {index} ({kind}, {re.split('[ ,]', detail)[0]})"
            in_tags, key = False, None
            tag = re.search(r"\((gpmd|camm|mebx) /", detail)
            if kind == "data" or tag:
                rows.append((label, "Telemetry track", "may contain GPS or sensor data"))
                gps_found = gps_found or bool(tag and tag.group(1) != "mebx")
            continue
        if line.strip() == "Metadata:":
            in_tags, key = True, None
            continue
        if re.match(r"\s*(Duration|Chapters|Chapter #|Side data)", line):
            in_tags = False
            continue
        m = re.match(r"\s{4,}(.*?)\s*: (.*)$", line)
        if in_tags and m:
            if m.group(1):
                key = m.group(1)
                rows.append((label, key, m.group(2)[:300]))
                if "location" in key.lower() or "gps" in key.lower():
                    gps_found = True
    return rows, gps_found


def read_video(path, job=None):
    _code, _out, err = (job or Job()).run([ffmpeg_exe(), "-hide_banner", "-i", path])
    rows, gps_found = parse_probe(err)
    if not rows:
        raise RuntimeError("Couldn't read that video.")
    return rows, gps_found


def read_metadata(path, job=None):
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXTS:
        return read_image(path)
    return read_video(path, job)


# ----------------------------------------------------------------------------
# Cleaning
# ----------------------------------------------------------------------------
def _orientation_exif(value):
    """A tiny EXIF block holding only the Orientation tag (so rotation survives)."""
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8)
    ifd = struct.pack(">H", 1) + struct.pack(">HHI", 0x0112, 3, 1) + struct.pack(">HH", value, 0) + struct.pack(">I", 0)
    body = b"Exif\x00\x00" + tiff + ifd
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def clean_jpeg_bytes(data):
    """Return (clean_bytes, orientation) -- removes EXIF/XMP/IPTC/comments without touching pixels."""
    if data[:2] != b"\xff\xd8":
        raise RuntimeError("Not a valid JPEG.")
    out = bytearray(b"\xff\xd8")
    pos, orientation = 2, 1
    while pos < len(data):
        if data[pos] != 0xFF:
            raise RuntimeError("Damaged JPEG.")
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        marker = data[pos]
        pos += 1
        if marker == 0xDA:                       # start of scan: the rest is picture data
            out += b"\xff\xda" + data[pos:]
            break
        if marker == 0xD9 or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            out += bytes([0xFF, marker])
            continue
        length = struct.unpack(">H", data[pos:pos + 2])[0]
        seg = data[pos:pos + length]
        pos += length
        if marker == 0xE1 and seg[2:8] == b"Exif\x00\x00":
            orientation = _read_orientation(seg[8:]) or orientation
            continue                              # drop EXIF
        if marker == 0xE1 or marker == 0xED or marker == 0xFE:
            continue                              # drop XMP, IPTC/Photoshop, comments
        if marker == 0xEE:                         # Adobe APP14: colour transform, keep
            out += bytes([0xFF, marker]) + seg
            continue
        if 0xE3 <= marker <= 0xEF:                 # other app segments (maker data etc.)
            continue
        out += bytes([0xFF, marker]) + seg         # JFIF, ICC profile (APP2), tables, frame...
    if orientation != 1:
        # Re-insert just the orientation, right after the JFIF/SOI header segments.
        idx = 2
        if out[2:4] == b"\xff\xe0":
            idx = 4 + struct.unpack(">H", bytes(out[4:6]))[0]
        out[idx:idx] = _orientation_exif(orientation)
    return bytes(out), orientation


def _read_orientation(tiff):
    try:
        endian = "<" if tiff[:2] == b"II" else ">"
        off = struct.unpack(endian + "I", tiff[4:8])[0]
        n = struct.unpack(endian + "H", tiff[off:off + 2])[0]
        for i in range(n):
            e = off + 2 + i * 12
            tag, typ, _cnt = struct.unpack(endian + "HHI", tiff[e:e + 8])
            if tag == 0x0112:
                return struct.unpack(endian + "H", tiff[e + 8:e + 10])[0]
    except Exception:  # noqa: BLE001
        pass
    return None


def clean_image(src, out):
    ext = os.path.splitext(src)[1].lower()
    if ext in (".jpg", ".jpeg"):
        with open(src, "rb") as fh:
            clean, _ = clean_jpeg_bytes(fh.read())
        with open(out, "wb") as fh:
            fh.write(clean)
        return
    from PIL import Image, ImageOps
    with Image.open(src) as im:
        im.load()
        im = ImageOps.exif_transpose(im)          # bake any rotation into the pixels
        icc = im.info.get("icc_profile")
        fresh = im.copy()                          # a plain image: no tags carried over
        fresh.info.clear()
        kw = {}
        if icc:
            kw["icc_profile"] = icc
        if ext == ".webp":
            kw.update(lossless=True)
        fresh.save(out, **kw)


def clean_video(src, out, job):
    ext = os.path.splitext(src)[1].lower()
    _code, _out, probe = job.run([ffmpeg_exe(), "-hide_banner", "-i", src])
    cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", "-i", src,
           "-map", "0:V", "-map", "0:a?", "-map", "0:s?",
           "-map_metadata", "-1", "-map_chapters", "-1",
           "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact", "-c", "copy"]
    rot = re.search(r"^\s+rotate\s*: (-?\d+)", probe, re.M)  # old-style tag stripping would delete
    if rot:
        cmd += ["-metadata:s:v:0", f"rotate={rot.group(1)}"]
    if ext in (".mp4", ".mov", ".m4v"):
        cmd += ["-movflags", "+faststart"]
    code, _out, err = job.run(cmd + [out])
    if code != 0 or not os.path.isfile(out):
        tail = (err or "unknown error").strip().splitlines()[-1:] or ["unknown error"]
        raise RuntimeError(f"FFmpeg couldn't clean that video ({tail[0]}).")


def clean_file(src, out, job):
    if os.path.splitext(src)[1].lower() in IMAGE_EXTS:
        clean_image(src, out)
    else:
        clean_video(src, out, job)


def remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ----------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------
def build(parent, root):
    container = theme.Frame(parent)
    state = {"alive": True, "files": [], "info": {}, "job": None, "cleaned": [], "last_clean": None,
             "temps": set()}
    events = queue.Queue()
    reading = queue.Queue()
    readers = Job()
    past, future = [], []
    clean_dir = str(aio_paths.tool_dir(TOOL, "Cleaned"))

    theme.Label(
        container,
        text="Add photos or videos (or drop them here) and click one to see what it reveals. "
             "Clean saves a copy with the hidden data removed. Originals are never changed.",
        muted=True, wraplength=900, justify="left",
    ).pack(anchor="w", padx=12, pady=(10, 4))

    status_row = theme.Frame(container)
    status_row.pack(side="bottom", fill="x", padx=12, pady=(0, 6))
    status = theme.StatusLine(status_row)

    bar = theme.Frame(container)
    bar.pack(side="bottom", fill="x", padx=12, pady=(4, 2))

    out_row = theme.Frame(container)
    out_row.pack(side="bottom", fill="x", padx=12, pady=(2, 2))
    out_var = folder_var(clean_dir)
    theme.Label(out_row, text="Save to:").pack(side="left", padx=(0, 4))
    theme.Entry(out_row, textvariable=out_var).pack(side="left", fill="x", expand=True, padx=(0, 6))

    def browse_out():
        start = out_var.get().strip()
        if not os.path.isdir(start):
            start = clean_dir
        chosen = filedialog.askdirectory(title="Choose where to save cleaned copies", initialdir=start)
        if chosen:
            out_var.set(chosen)

    theme.Button(out_row, "Browse…", command=browse_out).pack(side="left", padx=2)
    theme.Button(out_row, "Open Folder", command=lambda: open_folder()).pack(side="left", padx=2)

    body = theme.Frame(container)
    body.pack(fill="both", expand=True, padx=12, pady=(0, 2))
    left = theme.Frame(body)
    left.pack(side="left", fill="y")
    theme.Label(left, text="Files  (⚠ = has location)", muted=True, size=9).pack(anchor="w")
    lb = theme.Listbox(left, selectmode="extended", activestyle="none", width=34)
    lb.pack(side="left", fill="y", expand=True)
    sbl = tk.Scrollbar(left, orient="vertical", command=lb.yview)
    sbl.pack(side="right", fill="y")
    lb.config(yscrollcommand=sbl.set)

    right = theme.Frame(body)
    right.pack(side="left", fill="both", expand=True, padx=(8, 0))
    summary = theme.Label(right, text="", muted=True, size=9, anchor="w", justify="left", wraplength=620)
    summary.pack(fill="x")
    wrap = theme.Frame(right)
    wrap.pack(fill="both", expand=True)
    cols = ("Group", "Tag", "Value")
    tv = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse")
    for col, w, stretch in (("Group", 130, False), ("Tag", 170, False), ("Value", 380, True)):
        tv.heading(col, text=col)
        tv.column(col, width=w, anchor="w", stretch=stretch)
    tv.tag_configure("sensitive", foreground=theme.WARNING)
    sb = ttk.Scrollbar(wrap, orient="vertical", command=tv.yview)
    tv.configure(yscrollcommand=sb.set)
    tv.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")

    def redraw_list():
        sel = lb.curselection()
        lb.delete(0, "end")
        for p in state["files"]:
            flag = "⚠ " if state["info"].get(p, (None, False))[1] else "   "
            lb.insert("end", f"{flag}{os.path.basename(p)}")
        for i in sel:
            lb.selection_set(i)

    def show(path):
        tv.delete(*tv.get_children())
        info = state["info"].get(path)
        if info is None:
            word = "Not read (stopped): " if readers.stop.is_set() else "Reading "
            summary.config(text=word + os.path.basename(path), fg=theme.FG_MUTED)
            return
        rows, gps = info
        if rows is None:
            summary.config(text=f"Couldn't read this file: {gps}", fg=theme.DANGER)
            return
        sens = sum(1 for _g, t, _v in rows if is_sensitive(t) or _g == "GPS location")
        msg = f"{os.path.basename(path)} — {human(os.path.getsize(path)) if os.path.isfile(path) else 'missing'}.  {len(rows)} entries, " \
              f"{sens} look personal (amber)."
        if gps:
            msg += "  ⚠ Contains a GPS location."
        summary.config(text=msg, fg=theme.WARNING if gps else theme.FG_MUTED)
        for g, t, v in rows:
            tags = ("sensitive",) if (is_sensitive(t) or g == "GPS location") else ()
            tv.insert("", "end", values=(g, t, v), tags=tags)

    def snapshot():
        return list(state["files"]), list(state["cleaned"]), state["last_clean"]

    list_file = str(aio_paths.tool_dir(TOOL) / "list.json")

    def save_list():
        """Called only after a real edit. An emptied list never replaces the saved one."""
        if not state["files"]:
            return
        temp = f"{list_file}.{uuid.uuid4().hex}.tmp"
        try:
            with open(temp, "w", encoding="utf-8") as fh:
                json.dump({"files": state["files"], "cleaned": state["cleaned"]}, fh)
            os.replace(temp, list_file)
        except OSError:
            remove_quietly(temp)

    def load_list():
        try:
            with open(list_file, encoding="utf-8") as fh:
                data = json.load(fh)
            state["files"] = [p for p in data["files"] if os.path.isfile(p) and not check_file(p)]
            state["cleaned"] = [p for p in data["cleaned"] if os.path.isfile(p)]
            state["last_clean"] = state["cleaned"][0] if state["cleaned"] else None
        except (OSError, ValueError, KeyError, TypeError):
            return
        redraw_list()
        read_missing()

    def remember_step():  # one action is one Undo press
        past.append(snapshot())
        del past[:-100]
        future.clear()

    def show_selected():
        sel = lb.curselection()
        if len(sel) == 1:
            show(state["files"][sel[0]])
        else:
            tv.delete(*tv.get_children())
            summary.config(text="", fg=theme.FG_MUTED)

    def restore(snap):
        files, cleaned, last_clean = snap
        state["files"][:] = files
        state["cleaned"], state["last_clean"] = list(cleaned), last_clean
        lb.selection_clear(0, "end")
        redraw_list()
        if files:
            lb.selection_set(0)
        read_missing()
        show_selected()

    def undo():
        if past:
            future.append(snapshot())
            restore(past.pop())

    def redo():
        if future:
            past.append(snapshot())
            restore(future.pop())

    def read_missing():
        for p in state["files"]:
            if p not in state["info"]:
                reading.put(p)

    def reader():  # off the screen's thread, one file at a time
        while True:
            path = reading.get()
            if path is None:
                return
            if path in state["info"] or readers.stop.is_set():
                continue
            try:
                info = read_metadata(path, readers)
            except Stopped:
                continue
            except Exception as exc:  # noqa: BLE001
                info = (None, f"{type(exc).__name__}: {exc}")
            events.put(("read", (path, info)))

    def add(paths):
        """Every way in ends here. Returns (how many were added, why the first one was refused)."""
        readers.stop.clear()
        found = []
        for p in paths:
            p = os.path.abspath(p)
            if os.path.isdir(p):
                found += theme.expand_drop([p], exts=MEDIA_EXTS, recursive=False)[0]
            else:
                found.append(p)
        new, why = [], None
        for p in found:
            problem = check_file(p)
            if problem:
                why = why or problem
            elif p not in state["files"] and p not in new:
                new.append(p)
        if new:
            insert = bool(state["files"])  # filling an empty list is not an edit
            remember_step()
            state["files"] += new
            read_missing()
            redraw_list()
            if not lb.curselection():
                lb.selection_set(len(state["files"]) - len(new))
                show_selected()
            if insert:
                save_list()
        return len(new), why

    def added(paths, verb="Added"):
        n, why = add(paths)
        if not n and not why:
            status.info("No new photos or videos there.")
        if why:
            status.warning(f"{verb} {n} file(s). {why}")
        elif n:
            status.info(f"{verb} {n} file(s).")

    def browse():
        kinds = [("Photos and videos", " ".join("*" + e for e in MEDIA_EXTS))]
        paths = filedialog.askopenfilenames(title="Choose photos or videos", filetypes=kinds)
        if paths:
            added(paths)

    def add_folder():
        chosen = filedialog.askdirectory(title="Choose a folder of photos or videos")
        if chosen:
            added([chosen])

    def remove():
        if state["job"] or not lb.curselection():
            return
        remember_step()
        for i in reversed(lb.curselection()):
            del state["files"][i]
        lb.selection_clear(0, "end")
        redraw_list()
        show_selected()
        save_list()

    def clear_all():
        if state["job"]:
            status.warning("Wait for cleaning to finish first.")
            return
        if not state["files"]:
            status.set("Nothing to clear.", "muted")
            return
        remember_step()
        state["files"].clear()
        state["cleaned"], state["last_clean"] = [], None
        redraw_list()
        show_selected()
        status.set("Cleared. Add files to begin.", "muted")

    def on_select(_e=None):
        sel = lb.curselection()
        if len(sel) == 1:
            show(state["files"][sel[0]])

    lb.bind("<<ListboxSelect>>", on_select)

    def work(job, files, folder):
        for src in files:
            if job.stop.is_set():
                break
            temp = os.path.join(folder, f".cleaning-{uuid.uuid4().hex}{os.path.splitext(src)[1]}")
            state["temps"].add(temp)
            err = None
            try:
                problem = check_file(src)
                if problem:
                    raise RuntimeError(problem)
                clean_file(src, temp, job)
            except Stopped:
                pass
            except Exception as exc:  # noqa: BLE001
                err = str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {exc}"
            if job.stop.is_set() or err:
                remove_quietly(temp)
            events.put(("one", (job, src, temp, err)))
        events.put(("done", job))

    def busy_buttons(busy):
        clean_sel_btn.config(state="disabled" if busy else "normal")
        clean_all_btn.config(state="disabled" if busy else "normal")
        stop_btn.config(state="normal" if busy else "disabled")

    def start(only_selected):
        if state["job"]:
            return
        if only_selected:
            files = [state["files"][i] for i in lb.curselection()]
        else:
            files = list(state["files"])
        if not files:
            status.warning("Add files first" + (" and select the ones to clean." if only_selected else "."))
            return
        folder = out_var.get().strip().strip('"')
        if not folder:
            status.warning("Choose a folder to save to.")
            return
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            status.error(f"Can't use that folder: {exc}")
            return
        job = state["job"] = Job()
        job.folder, job.ok, job.bad = folder, [], []
        busy_buttons(True)
        status.set(f"Cleaning {len(files)} file(s)…", "muted")
        threading.Thread(target=work, args=(job, files, folder), daemon=True).start()

    def stop():
        job = state["job"]
        if job:
            job.kill()
            state["job"] = None
            state["cleaned"] = list(job.ok)
            state["last_clean"] = job.ok[0] if job.ok else None
            busy_buttons(False)
            status.set(f"Stopped. {len(job.ok)} file(s) were cleaned before that.", "muted")
        else:
            status.set("Stopped.", "muted")
        readers.kill()

    def finish_one(job, src, temp, err):
        state["temps"].discard(temp)
        if job is not state["job"] or job.stop.is_set():
            remove_quietly(temp)
            return
        if not err:
            stem, ext = os.path.splitext(os.path.basename(src))
            out = unique_path(job.folder, stem + " (clean)", ext)  # never an existing file
            try:
                os.replace(temp, out)
            except OSError as exc:
                err = str(exc)
                remove_quietly(temp)
        if err:
            job.bad.append((src, err))
            status.set(f"Failed: {os.path.basename(src)}", "muted")
        else:
            job.ok.append(out)
            status.set(f"Cleaned {os.path.basename(src)}…", "muted")

    def poll():
        if not state["alive"]:
            return
        try:
            while True:
                kind, p = events.get_nowait()
                if kind == "read":
                    path, info = p
                    state["info"][path] = info
                    redraw_list()
                    sel = lb.curselection()
                    if len(sel) == 1 and state["files"][sel[0]] == path:
                        show(path)
                elif kind == "one":
                    finish_one(*p)
                elif p is state["job"]:  # done
                    state["job"] = None
                    busy_buttons(False)
                    if p.bad:
                        status.error(f"{len(p.ok)} cleaned, {len(p.bad)} failed — "
                                     f"{os.path.basename(p.bad[0][0])}: {p.bad[0][1]}")
                    else:
                        status.success(f"Cleaned {len(p.ok)} file(s) into {p.folder}")
                    state["last_clean"] = p.ok[0] if p.ok else None
                    state["cleaned"] = list(p.ok)
        except queue.Empty:
            pass
        unread = not readers.stop.is_set() and any(p not in state["info"] for p in state["files"])
        stop_btn.config(state="normal" if state["job"] or unread else "disabled")
        root.after(120, poll)

    def check_last():
        out = state["last_clean"]
        if not out or not os.path.isfile(out):
            status.warning("Clean a file first, then check the result.")
            return
        add([out])
        if out in state["files"]:
            lb.selection_clear(0, "end")
            lb.selection_set(state["files"].index(out))
            show(out)

    def open_folder():
        folder = out_var.get().strip() or clean_dir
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

    theme.Button(bar, "Add Files…", command=browse).pack(side="left", padx=3)
    theme.Button(bar, "Add Folder…", command=add_folder).pack(side="left", padx=3)
    theme.Button(bar, "Remove Selected", command=remove).pack(side="left", padx=3)
    theme.Button(bar, "Clear", command=clear_all).pack(side="left", padx=3)
    clean_all_btn = theme.Button(bar, "Clean all", kind="primary", command=lambda: start(False))
    clean_all_btn.pack(side="right", padx=3)
    clean_sel_btn = theme.Button(bar, "Clean selected", kind="primary", command=lambda: start(True))
    clean_sel_btn.pack(side="right", padx=3)
    stop_btn = theme.Button(bar, "Stop", command=stop)
    stop_btn.pack(side="right", padx=3)
    stop_btn.config(state="disabled")
    theme.Button(bar, "Check last result", command=check_last).pack(side="right", padx=3)
    aio_djinn.send_button(
        bar, lambda: [p for p in state["cleaned"] if os.path.isfile(p)],
        text="Send to…").pack(side="right", padx=3)

    def on_drop(paths):
        added(paths)

    theme.Button(status_row, "Redo", size=9, command=redo).pack(side="right", padx=3)
    theme.Button(status_row, "Undo", size=9, command=undo).pack(side="right", padx=3)
    status.pack(side="left")
    theme.enable_drop(root, [container], on_drop, highlight=container)
    status.set("Add files to begin.", "muted")
    load_list()
    threading.Thread(target=reader, daemon=True).start()
    root.after(120, poll)

    def cleanup():
        state["alive"] = False
        if state["job"]:
            state["job"].kill()
        readers.kill()
        reading.put(None)
        for temp in list(state["temps"]):
            remove_quietly(temp)

    def receive_files(paths):
        readers.stop.clear()
        added(paths, "Received")

    container.receive_files = receive_files
    return container, cleanup


def receive(page, paths):
    page.receive_files(paths)
