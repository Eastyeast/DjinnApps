"""
Duplicate Media Finder: find duplicate/near-duplicate images and videos and
help delete the redundant copies.

Two kinds of matches:
  - Exact duplicates: byte-identical files (found via a content hash), no
    matter what they're named or where they sit.
  - Similar copies: the same picture/clip saved more than once at different
    quality (re-compressed, resized, re-encoded) -- found via a perceptual
    hash so a resized JPEG still matches its original.

Every group picks a suggested "keeper" (the highest-resolution / largest
/ least-compressed copy) and pre-checks every other file in the group for
deletion. Nothing is ever touched until the user reviews the checkboxes and
confirms.
"""

import os
import json
import hashlib
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image, ImageTk

import aio_paths
import theme
from aio_paths import AIO_ROOT, FILES_ROOT, tool_dir

SAVED = FILES_ROOT / "Duplicate Finder" / "folders.json"

try:
    import cv2
    HAVE_CV2 = True
except Exception:
    HAVE_CV2 = False

APP_ROOT = str(AIO_ROOT)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tiff", ".tif"}
LOSSLESS_IMAGE_EXTS = {".png", ".bmp", ".tiff", ".tif"}
VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv", ".wmv", ".m4v", ".ts", ".mts", ".mpg", ".mpeg"}
ALL_EXTS = IMAGE_EXTS | VIDEO_EXTS

THUMB_SIZE = (96, 96)


# ---------------------------------------------------------------------------
# Hashing helpers
# ---------------------------------------------------------------------------

def _format_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


class _Stop(Exception):
    """The person pressed Stop (or left the app)."""


def _file_sha256(path, block_size=1 << 20, cancelled=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            if cancelled and cancelled():
                raise _Stop()
            chunk = f.read(block_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _dhash_image(pil_img, hash_size=8):
    """Difference hash -- robust to re-compression/resizing, sensitive to
    actual content changes. Returns an int with hash_size*hash_size bits."""
    img = pil_img.convert("L").resize((hash_size + 1, hash_size), Image.LANCZOS)
    pixels = list(img.getdata())
    bits = 0
    w = hash_size + 1
    for row in range(hash_size):
        base = row * w
        for col in range(hash_size):
            bits <<= 1
            if pixels[base + col] > pixels[base + col + 1]:
                bits |= 1
    return bits


def _hamming(a, b):
    return bin(a ^ b).count("1")


def _video_frames(path, count=5):
    """Grab `count` evenly spaced frames as PIL Images. Returns (frames,
    duration_seconds, width, height, frame_count, fps)."""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        cap.release()
        return [], 0.0, 0, 0, 0, 0.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    duration = (total / fps) if fps else 0.0

    frames = []
    if total > 0:
        positions = [int(total * (i + 1) / (count + 1)) for i in range(count)]
        for pos in positions:
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, min(pos, total - 1)))
            ok, frame = cap.read()
            if ok:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                frames.append(Image.fromarray(rgb))
    else:
        # Frame count unknown (some containers) -- just grab a handful by
        # reading sequentially and sampling.
        ok, frame = cap.read()
        while ok and len(frames) < count:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            frames.append(Image.fromarray(rgb))
            for _ in range(30):
                ok, frame = cap.read()
                if not ok:
                    break
    cap.release()
    return frames, duration, width, height, total, fps


class MediaItem:
    __slots__ = (
        "path", "kind", "size", "mtime", "exact_hash", "phash", "phashes",
        "width", "height", "duration", "thumb_source", "error",
    )

    def __init__(self, path, kind):
        self.path = path
        self.kind = kind  # "image" or "video"
        self.size = 0
        self.mtime = 0.0
        self.exact_hash = None
        self.phash = None       # for images: single int
        self.phashes = None     # for videos: list of ints (sampled frames)
        self.width = 0
        self.height = 0
        self.duration = 0.0
        self.thumb_source = None  # PIL Image, small, kept for thumbnail rendering
        self.error = None

    @property
    def quality_key(self):
        # Bigger tuple is "better". Resolution first (catches
        # upscale/downscale re-saves). Then, for images, a lossless format
        # (PNG/BMP/TIFF) always beats a lossy one (JPG/WEBP) at the same
        # resolution -- a lossless file can be smaller than a heavily
        # JPEG-artifacted one and still be the higher-quality copy, so raw
        # byte size alone would pick the wrong keeper. File size is only
        # the final tiebreaker within the same losslessness class (catches
        # re-compression at the same resolution and format).
        is_lossless = 1 if os.path.splitext(self.path)[1].lower() in LOSSLESS_IMAGE_EXTS else 0
        return (self.width * self.height, is_lossless, self.size)


def _iter_media_files(folders, recursive):
    seen = set()
    for folder in folders:
        if recursive:
            walker = os.walk(folder)
        else:
            try:
                walker = [(folder, [], os.listdir(folder))]
            except OSError:
                continue
        for dirpath, _dirs, files in walker:
            for name in files:
                ext = os.path.splitext(name)[1].lower()
                if ext not in ALL_EXTS:
                    continue
                path = os.path.normcase(os.path.realpath(os.path.join(dirpath, name)))
                if path in seen:
                    continue
                seen.add(path)
                yield os.path.join(dirpath, name), ("image" if ext in IMAGE_EXTS else "video")


def _union_find_groups(n, pairs):
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for a, b in pairs:
        union(a, b)

    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [members for members in groups.values() if len(members) > 1]


def _cluster_indices(idx_list, items, is_video, threshold, cancelled=None):
    """Union-find over one media kind. Two items are linked either by an
    identical content hash (true byte-for-byte duplicate) or by perceptual
    similarity within `threshold`. Linking both ways in the same pass means
    a file that has both an exact clone AND a re-compressed/resized cousin
    ends up in one merged group instead of two separate ones."""
    m = len(idx_list)
    pairs = []
    for a in range(m):
        if cancelled and cancelled():
            raise _Stop()
        ia = idx_list[a]
        item_a = items[ia]
        for b in range(a + 1, m):
            ib = idx_list[b]
            item_b = items[ib]
            if item_a.exact_hash and item_a.exact_hash == item_b.exact_hash:
                pairs.append((a, b))
                continue
            if is_video:
                pa, pb = item_a.phashes, item_b.phashes
                k = min(len(pa), len(pb))
                if k == 0:
                    continue
                avg = sum(_hamming(pa[x], pb[x]) for x in range(k)) / k
                if avg <= threshold:
                    pairs.append((a, b))
            else:
                if _hamming(item_a.phash, item_b.phash) <= threshold:
                    pairs.append((a, b))
    local_groups = _union_find_groups(m, pairs)
    return [[idx_list[x] for x in group] for group in local_groups]


def _build_groups(items, threshold, cancelled=None):
    images_idx = [i for i, it in enumerate(items) if it.kind == "image" and not it.error and it.phash is not None]
    videos_idx = [i for i, it in enumerate(items) if it.kind == "video" and not it.error and it.phashes]

    raw_groups = []
    raw_groups += _cluster_indices(images_idx, items, False, threshold, cancelled)
    raw_groups += _cluster_indices(videos_idx, items, True, threshold, cancelled)

    final = []
    for members in raw_groups:
        member_items = [items[i] for i in members]
        hashes = {it.exact_hash for it in member_items if it.exact_hash}
        # Every member shares the exact same content hash -> true byte
        # duplicates. Otherwise at least one member only matches by look
        # (different compression/resolution), so call it "similar".
        reason = "exact" if len(hashes) == 1 else "similar"
        best = max(range(len(member_items)), key=lambda i: member_items[i].quality_key)
        final.append({
            "kind": member_items[0].kind,
            "reason": reason,
            "items": member_items,
            "keep_idx": best,
        })
    # Biggest potential savings first.
    final.sort(key=lambda g: sum(it.size for it in g["items"]) - g["items"][g["keep_idx"]].size, reverse=True)
    return final


def build(parent, root):
    container = theme.Frame(parent)
    state = {
        "alive": True,
        "busy": False,
        "cancel": False,
        "sources": [],
        "has_scanned": False,
        "groups": [],       # list of dict: {"kind", "reason", "items": [MediaItem], "keep_idx": int}
        "checks": {},        # (group_idx, item_idx) -> tk.BooleanVar
        "thumb_cache": {},   # path -> ImageTk.PhotoImage
    }

    theme.Title(container, "Duplicate Image/Video Finder", size=13).pack(anchor="w", padx=12, pady=(10, 2))
    theme.Label(
        container,
        text="Scans your folders for duplicate photos and videos -- exact byte-for-byte copies, "
             "and the same picture/clip saved again at a different quality. Each group suggests "
             "keeping the best copy and deleting the rest, but nothing is removed until you review "
             "and confirm.",
        muted=True, wraplength=760, justify="left",
    ).pack(anchor="w", padx=12, pady=(0, 8))

    if not HAVE_CV2:
        theme.Label(
            container,
            text="OpenCV isn't installed, so videos will be skipped -- only images will be scanned. "
                 "Add this app again to download it.",
            muted=True, wraplength=760, justify="left",
        ).pack(anchor="w", padx=12, pady=(0, 8))

    # ---- sources -------------------------------------------------------
    src_header = theme.Frame(container)
    src_header.pack(fill="x", padx=12)
    theme.Label(src_header, text="Folders to scan", bold=True).pack(side="left")
    clear_btn = theme.Button(src_header, "Clear", command=lambda: clear_all())
    clear_btn.pack(side="right", padx=3)
    theme.Button(src_header, "Add Folder…", command=lambda: add_source()).pack(side="right", padx=3)

    src_wrap = theme.Frame(container)
    src_wrap.pack(fill="x", padx=12, pady=(4, 6))

    src_canvas = theme.Canvas(src_wrap, bg=theme.BG, highlightthickness=0, height=90)
    src_scroll = ttk.Scrollbar(
        src_wrap, orient="vertical", command=src_canvas.yview,
    )
    src_list_frame = theme.Frame(src_canvas)
    src_list_frame.bind("<Configure>", lambda e: src_canvas.configure(scrollregion=src_canvas.bbox("all")))
    src_win_id = src_canvas.create_window((0, 0), window=src_list_frame, anchor="nw")
    src_canvas.configure(yscrollcommand=src_scroll.set)
    src_canvas.bind("<Configure>", lambda e: src_canvas.itemconfig(src_win_id, width=e.width))
    src_canvas.pack(side="left", fill="both", expand=True)
    src_scroll.pack(side="right", fill="y")

    def refresh_sources():
        for w in src_list_frame.winfo_children():
            w.destroy()
        if not state["sources"]:
            theme.Label(src_list_frame, text="No folders added yet.", muted=True, size=9).pack(anchor="w", pady=6)
            return
        for path in state["sources"]:
            row = theme.Frame(src_list_frame)
            row.pack(fill="x", pady=2)
            theme.Label(row, text=path, size=9).pack(side="left", anchor="w", padx=(0, 8))
            theme.Button(row, "Remove", size=8, command=lambda p=path: remove_source(p)).pack(side="right")

    def remember():
        try:
            tool_dir("Duplicate Finder")
            SAVED.write_text(json.dumps(state["sources"]), encoding="utf-8")
        except OSError:
            pass

    def add_source():
        d = filedialog.askdirectory(title="Select a folder to scan", initialdir=APP_ROOT)
        if not d:
            return
        d = os.path.normpath(d)
        if d in state["sources"]:
            return
        state["sources"].append(d)
        remember()
        refresh_sources()

    def remove_source(path):
        state["sources"] = [p for p in state["sources"] if p != path]
        remember()
        refresh_sources()

    # ---- options -----------------------------------------------------
    opts_row = theme.Frame(container)
    opts_row.pack(fill="x", padx=12, pady=(0, 4))

    recursive_var = tk.BooleanVar(value=True)
    theme.Checkbutton(opts_row, text="Include subfolders", variable=recursive_var).pack(side="left", padx=(0, 16))

    scan_images_var = tk.BooleanVar(value=True)
    theme.Checkbutton(opts_row, text="Images", variable=scan_images_var).pack(side="left", padx=(0, 16))

    scan_videos_var = tk.BooleanVar(value=True)
    theme.Checkbutton(opts_row, text="Videos", variable=scan_videos_var).pack(side="left")

    sens_row = theme.Frame(container)
    sens_row.pack(fill="x", padx=12, pady=(0, 8))
    theme.Label(sens_row, text="Similarity sensitivity:", bold=True).pack(side="left", padx=(0, 8))
    sensitivity_var = tk.StringVar(value="normal")
    for val, label in (
        ("strict", "Strict (near-identical only)"),
        ("normal", "Normal"),
        ("loose", "Loose (catches heavier edits/re-encodes)"),
    ):
        theme.Radiobutton(sens_row, text=label, variable=sensitivity_var, value=val).pack(side="left", padx=(0, 10))

    # thresholds: max hamming distance out of 64 bits for images, and for
    # the averaged per-frame distance for videos.
    THRESHOLDS = {"strict": 4, "normal": 10, "loose": 16}

    # ---- progress -----------------------------------------------------
    progress_row = theme.Frame(container)
    progress_row.pack(fill="x", padx=12, pady=(2, 2))
    progress_bar = theme.Progressbar(progress_row, mode="determinate", maximum=100, value=0)
    progress_bar.pack(fill="x", side="left", expand=True)
    progress_label = theme.Label(progress_row, text="", size=9, muted=True)
    progress_label.pack(side="left", padx=(8, 0))

    status_label = theme.Label(container, text="", size=9, muted=True)
    status_label.pack(anchor="w", padx=12, pady=(0, 4))

    def set_status(text, kind="muted"):
        color = {"muted": theme.FG_MUTED, "warning": theme.DANGER, "info": theme.ACCENT}.get(kind, theme.FG_MUTED)
        status_label.config(text=text, fg=color)

    # Pin action buttons at the bottom so they never get cut off
    action_row = theme.Frame(container)
    action_row.pack(side="bottom", fill="x", padx=12, pady=(2, 10))
    action_placeholder_anchor = action_row

    # ---- results -----------------------------------------------------
    summary_row = theme.Frame(container)
    summary_row.pack(fill="x", padx=12, pady=(2, 2))
    summary_label = theme.Label(summary_row, text="Scan a folder to look for duplicates.", bold=True)
    summary_label.pack(side="left")

    results_wrap = theme.Frame(container)
    results_wrap.pack(fill="both", expand=True, padx=12, pady=(2, 4))

    results_canvas = theme.Canvas(results_wrap, bg=theme.BG, highlightthickness=0)
    results_scroll = ttk.Scrollbar(
        results_wrap, orient="vertical", command=results_canvas.yview,
    )
    results_frame = theme.Frame(results_canvas)
    results_frame.bind("<Configure>", lambda e: results_canvas.configure(scrollregion=results_canvas.bbox("all")))
    results_win_id = results_canvas.create_window((0, 0), window=results_frame, anchor="nw")
    results_canvas.configure(yscrollcommand=results_scroll.set)
    results_canvas.bind("<Configure>", lambda e: results_canvas.itemconfig(results_win_id, width=e.width))
    results_canvas.pack(side="left", fill="both", expand=True)
    results_scroll.pack(side="right", fill="y")

    def _results_wheel(event):
        delta = -1 if event.num == 5 or event.delta < 0 else 1
        results_canvas.yview_scroll(-delta, "units")
        return "break"

    def bind_wheel(widget):  # only this list's own widgets, so nothing else in Djinn Bin is touched
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(seq, _results_wheel)
        for child in widget.winfo_children():
            bind_wheel(child)

    bind_wheel(results_canvas)
    bind_wheel(results_frame)

    theme.Label(results_frame, text="Nothing scanned yet.", muted=True, size=9).pack(anchor="w", pady=6)

    # ---- inline confirm bar (used instead of popup confirm dialogs) ----
    confirm_row = theme.Frame(container)
    confirm_label = theme.Label(confirm_row, text="", size=9, bold=True, fg=theme.DANGER)
    confirm_label.pack(side="left", padx=(0, 10))
    confirm_action = {"fn": None}

    def _confirm_yes():
        confirm_row.pack_forget()
        fn = confirm_action["fn"]
        confirm_action["fn"] = None
        if fn:
            fn()

    def _confirm_no():
        confirm_row.pack_forget()
        confirm_action["fn"] = None

    confirm_yes_btn = theme.Button(confirm_row, "Yes, delete", kind="danger", size=9, command=_confirm_yes)
    confirm_yes_btn.pack(side="left", padx=3)
    confirm_no_btn = theme.Button(confirm_row, "Cancel", size=9, command=_confirm_no)
    confirm_no_btn.pack(side="left", padx=3)

    def ask_confirm(message, on_yes):
        confirm_label.config(text=message)
        confirm_yes_btn.config(text="Yes, delete")
        confirm_action["fn"] = on_yes
        confirm_row.pack(fill="x", padx=12, pady=(0, 6), before=action_placeholder_anchor)

    def set_busy(busy):
        state["busy"] = busy
        scan_btn.config(state="disabled" if busy else "normal")
        cancel_btn.config(state="normal" if busy else "disabled")
        delete_btn.config(state="disabled" if busy or not state["groups"] else "normal")
        clear_btn.config(state="disabled" if busy else "normal")

    def _update_progress(i, total, msg=None):
        pct = (i / total) * 100 if total else 0
        progress_bar.config(value=pct)
        progress_label.config(text=f"{i}/{total}")
        if msg:
            status_label.config(text=msg)

    # ------------------------------------------------------------------
    # Scan
    # ------------------------------------------------------------------
    def ui(fn, *args):  # hand work to the screen's thread, unless the person has left
        def run():
            if state["alive"]:
                fn(*args)
        try:
            root.after(0, run)
        except Exception:
            pass

    def cancelled():
        return state["cancel"] or not state["alive"]

    def scan_worker(folders, recursive, want_images, want_videos, threshold):
        try:
            candidates = [
                (p, k) for p, k in _iter_media_files(folders, recursive)
                if (k == "image" and want_images) or (k == "video" and want_videos and HAVE_CV2)
            ]
            total = len(candidates)
            ui(status_label.config, {"text": f"Found {total} media file(s). Reading..."})
            if total == 0:
                ui(scan_done, [])
                return

            items = []
            for i, (path, kind) in enumerate(candidates, start=1):
                if cancelled():
                    ui(scan_stopped)
                    return
                item = MediaItem(path, kind)
                try:
                    st = os.stat(path)
                    item.size = st.st_size
                    item.mtime = st.st_mtime
                    item.exact_hash = _file_sha256(path, cancelled=cancelled)
                    if kind == "image":
                        with Image.open(path) as im:
                            item.width, item.height = im.size
                            item.phash = _dhash_image(im)
                            small = im.convert("RGB").copy()
                            small.thumbnail(THUMB_SIZE)
                            item.thumb_source = small
                    else:
                        frames, duration, w, h, _cnt, _fps = _video_frames(path, count=5)
                        item.width, item.height = w, h
                        item.duration = duration
                        if frames:
                            item.phashes = [_dhash_image(f) for f in frames]
                            mid = frames[len(frames) // 2].copy()
                            mid.thumbnail(THUMB_SIZE)
                            item.thumb_source = mid
                        else:
                            item.error = "Couldn't read frames"
                except _Stop:
                    ui(scan_stopped)
                    return
                except Exception as e:
                    item.error = str(e)
                items.append(item)
                if i % 3 == 0 or i == total:
                    ui(_update_progress, i, total, f"Reading {i}/{total}: {os.path.basename(path)}")

            if cancelled():
                ui(scan_stopped)
                return

            ui(status_label.config, {"text": "Comparing files..."})
            groups = _build_groups(items, threshold, cancelled)
            if cancelled():
                ui(scan_stopped)
                return
            ui(scan_done, groups)
        except _Stop:
            ui(scan_stopped)
        except Exception as e:
            ui(scan_failed, str(e))

    def scan_stopped():
        if state["alive"]:
            state["cancel"] = False
            set_busy(False)
            render_groups()
            set_status("Stopped.")

    def scan_failed(msg):
        set_busy(False)
        set_status(f"Scan failed: {msg}", "warning")

    def save_groups():
        # Recovered results are for review. Never restore delete selections.
        aio_paths.checkpoint("Duplicate Finder", [
            [g["kind"], g["reason"], g["keep_idx"],
             [[i.path, i.size, i.mtime, i.width, i.height, i.duration] for i in g["items"]]]
            for g in state["groups"]])

    def scan_done(groups):
        state["cancel"] = False
        state["groups"] = groups
        save_groups()
        state["has_scanned"] = True
        state["checks"] = {}
        state["thumb_cache"] = {}
        set_busy(False)
        progress_bar.config(value=100 if groups else 0)
        set_status("Scan complete.")
        render_groups()

    def start_scan():
        if state["busy"]:
            return
        if not state["sources"]:
            set_status("Add at least one folder to scan first.", "warning")
            return
        if not scan_images_var.get() and not scan_videos_var.get():
            set_status("Select at least Images or Videos to scan.", "warning")
            return
        threshold = THRESHOLDS[sensitivity_var.get()]
        progress_bar.config(value=0)
        progress_label.config(text="")
        set_status("Scanning folders...")
        set_busy(True)
        state["cancel"] = False
        state["groups"] = []
        save_groups()
        render_groups()
        threading.Thread(
            target=scan_worker,
            args=(list(state["sources"]), recursive_var.get(), scan_images_var.get(), scan_videos_var.get(), threshold),
            daemon=True,
        ).start()

    def cancel_scan():
        state["cancel"] = True

    # ------------------------------------------------------------------
    # Results rendering
    # ------------------------------------------------------------------
    def _get_thumb(item):
        cached = state["thumb_cache"].get(item.path)
        if cached is not None:
            return cached
        if item.thumb_source is None:
            return None
        try:
            photo = ImageTk.PhotoImage(item.thumb_source)
        except Exception:
            return None
        state["thumb_cache"][item.path] = photo
        return photo

    def render_groups():
        for w in results_frame.winfo_children():
            w.destroy()

        groups = state["groups"]
        if not groups:
            if state["busy"]:
                msg = "Scanning..."
            elif state["has_scanned"]:
                msg = "No duplicates found."
            else:
                msg = "Nothing scanned yet."
            theme.Label(results_frame, text=msg, muted=True, size=9).pack(anchor="w", pady=6)
            summary_label.config(text=msg if state["has_scanned"] or state["busy"] else "Scan a folder to look for duplicates.")
            delete_btn.config(state="disabled")
            return

        total_reclaim = sum(
            sum(it.size for it in g["items"]) - g["items"][g["keep_idx"]].size for g in groups
        )
        n_extra = sum(len(g["items"]) - 1 for g in groups)
        summary_label.config(
            text=f"{len(groups)} group(s) found -- {n_extra} redundant file(s), "
                 f"up to {_format_size(total_reclaim)} reclaimable."
        )

        for gi, g in enumerate(groups):
            theme.Frame(results_frame, bg=theme.BORDER, height=1).pack(fill="x", pady=(4, 4))
            card = theme.Frame(results_frame)
            card.pack(fill="x", pady=(0, 4))

            header = theme.Frame(card)
            header.pack(fill="x", padx=8, pady=(6, 2))
            reason_txt = "Exact duplicate" if g["reason"] == "exact" else "Similar / different quality"
            kind_txt = "Video" if g["kind"] == "video" else "Image"
            theme.Label(header, text=f"{kind_txt} group -- {reason_txt} ({len(g['items'])} files)", bold=True).pack(side="left")

            for ii, item in enumerate(g["items"]):
                row = theme.Frame(card)
                row.pack(fill="x", padx=8, pady=3)

                key = (gi, ii)
                is_keeper = ii == g["keep_idx"]
                var = state["checks"].get(key)
                if var is None:
                    var = tk.BooleanVar(value=not is_keeper)
                    state["checks"][key] = var
                cb = theme.Checkbutton(row, variable=var)
                cb.pack(side="left", padx=(0, 6))

                thumb = _get_thumb(item)
                thumb_label = theme.Label(row, text="" if thumb else "[no preview]")
                if thumb:
                    thumb_label.configure(image=thumb)
                    thumb_label.image = thumb
                thumb_label.pack(side="left", padx=(0, 8))

                info_col = theme.Frame(row)
                info_col.pack(side="left", fill="x", expand=True)

                name_line = os.path.basename(item.path)
                if is_keeper:
                    name_line += "   ★ suggested keeper"
                theme.Label(info_col, text=name_line, bold=is_keeper).pack(anchor="w")

                detail_bits = [item.path]
                if item.width and item.height:
                    detail_bits.append(f"{item.width}x{item.height}")
                if item.kind == "video" and item.duration:
                    detail_bits.append(f"{item.duration:.1f}s")
                detail_bits.append(_format_size(item.size))
                theme.Label(info_col, text="  •  ".join(detail_bits), muted=True, size=8, wraplength=620, justify="left").pack(anchor="w")
        bind_wheel(results_frame)

    def select_recommended():
        for gi, g in enumerate(state["groups"]):
            for ii in range(len(g["items"])):
                var = state["checks"].get((gi, ii))
                if var is not None:
                    var.set(ii != g["keep_idx"])

    def select_none():
        for var in state["checks"].values():
            var.set(False)

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------
    def delete_worker(to_delete):
        deleted = 0
        freed = 0
        errors = 0
        deleted_paths = set()
        for path, size in to_delete:
            if cancelled():
                break
            try:
                os.remove(path)
                deleted += 1
                freed += size
                deleted_paths.add(path)
            except Exception:
                errors += 1
        ui(delete_done, deleted, freed, errors, deleted_paths)

    def delete_done(deleted, freed, errors, deleted_paths):
        # Drop deleted files out of the results instead of forcing a
        # rescan, and update state BEFORE set_busy() -- it reads
        # state["groups"] to decide whether Delete Selected should be
        # re-enabled, so it must see the post-delete group list.
        new_groups = []
        for g in state["groups"]:
            kept_items = [it for it in g["items"] if it.path not in deleted_paths]
            if len(kept_items) > 1:
                best = max(range(len(kept_items)), key=lambda i: kept_items[i].quality_key)
                new_groups.append({"kind": g["kind"], "reason": g["reason"], "items": kept_items, "keep_idx": best})
        state["groups"] = new_groups
        save_groups()
        state["checks"] = {}
        set_busy(False)
        set_status(
            f"Deleted {deleted} file(s), freed {_format_size(freed)}"
            + (f", {errors} error(s)." if errors else "."),
            "warning" if errors else "info",
        )
        render_groups()

    def start_delete():
        if state["busy"]:
            return
        to_delete = []
        for gi, g in enumerate(state["groups"]):
            for ii, item in enumerate(g["items"]):
                var = state["checks"].get((gi, ii))
                if var is not None and var.get():
                    to_delete.append((item.path, item.size))
        if not to_delete:
            set_status("Nothing is selected for deletion.", "warning")
            return
        if any(all(state["checks"][(gi, ii)].get() for ii in range(len(g["items"])))
               for gi, g in enumerate(state["groups"])):
            set_status("Leave at least one file unticked in every group.", "warning")
            return
        freed = sum(s for _p, s in to_delete)

        def do_delete():
            state["cancel"] = False
            set_busy(True)
            set_status("Deleting...")
            threading.Thread(target=delete_worker, args=(to_delete,), daemon=True).start()

        ask_confirm(
            f"Permanently delete {len(to_delete)} file(s) and free {_format_size(freed)}? This cannot be undone.",
            do_delete,
        )

    scan_btn = theme.Button(action_row, "Scan for Duplicates", kind="info", command=start_scan)
    scan_btn.pack(side="left", padx=3)
    cancel_btn = theme.Button(action_row, "Stop", kind="danger", command=cancel_scan)
    cancel_btn.pack(side="left", padx=3)
    cancel_btn.config(state="disabled")
    delete_btn = theme.Button(action_row, "Delete Selected", kind="danger", command=start_delete)
    delete_btn.pack(side="left", padx=3)
    delete_btn.config(state="disabled")

    def clear_all():
        _confirm_no()
        do_clear()

    def do_clear():
        """Reset the tool: forget the folders and the scan results. Never
        touches any files on disk."""
        if state["busy"]:
            set_status("Cancel the scan first, then clear.", "warning")
            return
        state["sources"] = []
        state["groups"] = []
        save_groups()
        state["checks"] = {}
        state["thumb_cache"] = {}
        state["has_scanned"] = False
        refresh_sources()
        progress_bar.config(value=0)
        progress_label.config(text="")
        render_groups()
        set_status("Cleared.")

    theme.Button(action_row, "Select Recommended", command=select_recommended).pack(side="right", padx=3)
    theme.Button(action_row, "Select None", command=select_none).pack(side="right", padx=3)

    try:
        state["sources"] = [p for p in json.loads(SAVED.read_text(encoding="utf-8")) if os.path.isdir(p)]
    except (OSError, ValueError):
        pass
    refresh_sources()
    try:
        for kind, reason, keep, rows in aio_paths.recover("Duplicate Finder") or []:
            items = []
            for path, size, mtime, width, height, duration in rows:
                if not os.path.isfile(path) or os.path.getsize(path) != size or os.path.getmtime(path) != mtime:
                    break
                item = MediaItem(path, kind)
                item.size, item.mtime, item.width, item.height, item.duration = size, mtime, width, height, duration
                items.append(item)
            if len(items) == len(rows) and len(items) > 1 and 0 <= keep < len(items):
                state["groups"].append(dict(kind=kind, reason=reason, keep_idx=keep, items=items))
    except (OSError, TypeError, ValueError):
        pass
    if state["groups"]:
        state["has_scanned"] = True
        render_groups()
        select_none()
        set_status("Previous scan. Check files before deleting.")

    def on_drop(paths):
        _, dirs = theme.expand_drop(paths, folders="keep")
        if not dirs:
            # A dropped file: scan the folder it lives in.
            dirs = sorted({os.path.dirname(os.path.normpath(p)) for p in paths if os.path.isfile(p)})
        added = 0
        for d in dirs:
            if d and d not in state["sources"]:
                state["sources"].append(d)
                added += 1
        refresh_sources()
        if added:
            remember()
            set_status(f"Added {added} folder{'s' if added != 1 else ''} from drop.", "info")
        else:
            set_status("Drop a folder to scan it.", "warning")

    rescan_drop = theme.enable_drop(root, [container], on_drop, highlight=container)
    _orig_refresh_sources = refresh_sources

    def refresh_sources():  # new rows need to accept drops too
        _orig_refresh_sources()
        if rescan_drop:
            rescan_drop()

    def cleanup():
        state["alive"] = False

    return container, cleanup
