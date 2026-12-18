"""OCR: read the text out of pictures, edit it, save it as .txt (RapidOCR, English models)."""
import json
import os
import sys
import threading
import tkinter as tk
from tkinter import filedialog

from PIL import Image, ImageTk

import aio_djinn
import aio_paths
import theme

NAME = "OCR"  # same as "name" in info.json
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif")
PREVIEW = 200
_NO_EDIT_KEYS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock", "Left", "Right",
                 "Up", "Down", "Home", "End", "Prior", "Next", "Escape", "Tab"}
_engine = {"ocr": None}


def _dir(*sub):
    return aio_paths.tool_dir(NAME, *sub)


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


# ---------------------------------------------------------------- the OCR engine
def _get_engine():
    """Load RapidOCR once, with English models stored in this app's own folder."""
    if _engine["ocr"] is not None:
        return _engine["ocr"]
    try:
        from rapidocr import RapidOCR
    except ImportError as exc:
        raise RuntimeError("The OCR software is missing. Remove the app and add it again.") from exc
    models = str(_dir("Models"))
    os.environ.setdefault("RAPIDOCR_MODEL_DIR", models)
    gpu = {"EngineConfig.onnxruntime.use_dml": True} if sys.platform.startswith("win") else {}
    new = {"Global.lang_det": "en_mobile", "Global.lang_rec": "en_mobile", "Global.model_root_dir": models}
    old = {"Det.lang_type": "en", "Rec.lang_type": "en"}
    # try the graphics card on Windows first, then plain CPU, for both setting styles
    attempts = [dict(new, **gpu), new, dict(old, **gpu), old] if gpu else [new, old]
    last = None
    for params in attempts:
        try:
            _engine["ocr"] = RapidOCR(params=params)
            return _engine["ocr"]
        except Exception as exc:  # noqa: BLE001 - other versions use other setting names
            last = exc
    raise RuntimeError(f"Could not start the OCR engine: {last}")


def _empty(value):
    if value is None:
        return True
    try:
        return len(value) == 0
    except Exception:  # noqa: BLE001
        return False


def _points(box):
    try:
        pts = [(float(p[0]), float(p[1])) for p in box]
        return pts or None
    except Exception:  # noqa: BLE001
        return None


def _items(result):
    """(box, text) pairs from either RapidOCR result shape."""
    items = []
    if result is None:
        return items
    if hasattr(result, "txts"):
        txts, boxes = getattr(result, "txts", None), getattr(result, "boxes", None)
        if not _empty(txts):
            for i, text in enumerate(txts):
                text = str(text or "").strip()
                if text:
                    items.append((_points(boxes[i]) if boxes is not None else None, text))
            return items
    rows = result[0] if isinstance(result, tuple) and result else result
    if _empty(rows):
        return items
    for item in list(rows):
        if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[1] or "").strip():
            items.append((_points(item[0]), str(item[1]).strip()))
        elif isinstance(item, str) and item.strip():
            items.append((None, item.strip()))
    return items


def _join(items):
    """Join detections into lines, top to bottom, left to right."""
    def key(it):
        return (min(p[1] for p in it[0]), min(p[0] for p in it[0])) if it[0] else (0.0, 0.0)
    lines, current, cur_y = [], [], None
    for box, text in sorted(items, key=key):
        if box is None:
            if current:
                lines.append(" ".join(current))
                current, cur_y = [], None
            lines.append(text)
            continue
        ys = [p[1] for p in box]
        mid, height = (min(ys) + max(ys)) / 2, max(max(ys) - min(ys), 1.0)
        if cur_y is None or abs(mid - cur_y) <= height * 0.7:
            current.append(text)
            cur_y = mid if cur_y is None else (cur_y + mid) / 2
        else:
            lines.append(" ".join(current))
            current, cur_y = [text], mid
    if current:
        lines.append(" ".join(current))
    return "\n".join(lines).strip()


def _read_picture(path):
    raw = _get_engine()(path)
    result = raw[0] if isinstance(raw, tuple) and raw and not hasattr(raw, "txts") else raw
    return _join(_items(result))


# ---------------------------------------------------------------- the one file check
def check_image(path):
    """None if this is a picture OCR takes, otherwise the reason, in plain words."""
    path = str(path)
    if not os.path.isfile(path):
        return "that file does not exist"
    if os.path.splitext(path)[1].lower() not in IMAGE_EXTS:
        return "that is not a picture type OCR reads"
    try:
        with Image.open(path) as pic:
            pic.verify()
    except Exception:  # noqa: BLE001
        return "that file is not a readable picture"
    return None


def gather(paths):
    """(good pictures, plain-words problems). Folders give the pictures directly inside them.
    Open, drag and drop and Send to all go through here."""
    good, bad = [], []
    for p in paths:
        if os.path.isdir(p):
            found, _ = theme.expand_drop([p], exts=IMAGE_EXTS, recursive=False)
            if not found:
                bad.append(f"{os.path.basename(p)}: no pictures in that folder")
            candidates = found
        else:
            candidates = [p]
        for c in candidates:
            why = check_image(c)
            if why:
                bad.append(f"{os.path.basename(c)}: {why}")
            elif c not in good:
                good.append(c)
    return good, bad


def build(parent, root):
    page = theme.Frame(parent)
    state = {"paths": [], "thumb": None, "alive": True, "pending": False, "after": None}
    job = {"id": 0, "running": False}

    draft = _dir() / "draft.json"
    send_dir = _dir("send")

    theme.Title(page, "OCR", size=13).pack(anchor="w", padx=12, pady=(8, 2))
    intro = theme.Label(page, text="Open or drop pictures (or a folder) to read their text. Edit it, then save "
                        "it as .txt.", muted=True, justify="left", anchor="w")
    intro.pack(fill="x", padx=12, pady=(0, 6))
    intro.bind("<Configure>", lambda e: intro.config(wraplength=max(e.width - 8, 100)))

    action_row = theme.Frame(page)
    action_row.pack(side="bottom", fill="x", padx=12, pady=(0, 8))
    status = theme.StatusLine(page)
    status.pack(side="bottom", fill="x", padx=12, pady=(4, 4))
    status.set("Open pictures or a folder to begin.", "muted")
    confirm = theme.ConfirmBar(page, confirm_text="Clear", cancel_text="Keep")

    body = theme.Frame(page)
    body.pack(fill="both", expand=True, padx=12, pady=(0, 4))
    left = theme.Frame(body)
    left.pack(side="left", fill="y", padx=(0, 12))
    preview = theme.Canvas(left, width=PREVIEW, height=PREVIEW, highlightthickness=1)
    preview.configure(highlightbackground=theme.BORDER, bg=theme.BG_PANEL)
    preview.pack()
    drop_hint = theme.Label(left, text="Drop pictures or a folder here", muted=True, bg=theme.BG_PANEL,
                            wraplength=PREVIEW - 20, justify="center")
    drop_hint.place(in_=preview, relx=0.5, rely=0.5, anchor="center")
    btn_col = theme.Frame(left)
    btn_col.pack(fill="x", pady=(8, 0))

    right = theme.Frame(body)
    right.pack(side="left", fill="both", expand=True)
    theme.Label(right, text="Extracted text", bold=True).pack(anchor="w", pady=(0, 4))
    # autoseparators=False: we mark each Undo step ourselves so Open, Extract and Clear are ONE press
    text = theme.Text(right, wrap="word", font=(theme.FONT_FAMILY, 11), undo=True, autoseparators=False)
    text.pack(fill="both", expand=True)

    def current():
        return text.get("1.0", "end-1c")

    def flush():  # a real edit still waiting for its timer is saved BEFORE anything else changes the text
        if state["pending"]:
            write_draft()

    def replace_text(new):  # one Undo step, never a blank in between
        flush()
        text.edit_separator()
        text.delete("1.0", "end")
        text.insert("1.0", new)
        text.edit_separator()

    # ---- saved draft: only a real edit (key, paste, cut) writes it
    def write_draft():
        state["after"] = None
        if not state["pending"]:
            return
        state["pending"] = False
        try:
            tmp = draft.with_suffix(".tmp")
            tmp.write_text(json.dumps({"text": current(), "sources": state["paths"]}), encoding="utf-8")
            os.replace(tmp, draft)
        except OSError:
            pass

    def real_edit(_event=None):
        state["pending"] = True
        if state["after"] is None:
            state["after"] = root.after(600, write_draft)

    def typed(event):
        ctrl = bool(event.state & 0x4)
        if event.keysym in _NO_EDIT_KEYS or (ctrl and event.keysym.lower() not in ("v", "x")):
            return
        if event.keysym in ("space", "Return"):
            text.edit_separator()
        real_edit()

    text.bind("<KeyRelease>", typed)
    text.bind("<<Paste>>", lambda e: root.after(1, real_edit), add="+")
    text.bind("<<Cut>>", lambda e: root.after(1, real_edit), add="+")

    def show_preview(path):
        try:
            with Image.open(path) as pic:
                pic.thumbnail((PREVIEW, PREVIEW))
                state["thumb"] = ImageTk.PhotoImage(pic.copy())
            preview.delete("all")
            preview.create_image(PREVIEW // 2, PREVIEW // 2, image=state["thumb"], anchor="center")
            drop_hint.place_forget()
        except Exception:  # noqa: BLE001
            reset_preview()

    def reset_preview():
        state["thumb"] = None
        preview.delete("all")
        drop_hint.place(in_=preview, relx=0.5, rely=0.5, anchor="center")

    # restore the last real work
    if draft.is_file():
        try:
            saved = json.loads(draft.read_text(encoding="utf-8"))
            text.insert("1.0", str(saved.get("text", "")))
            text.edit_reset()
            state["paths"] = [p for p in saved.get("sources", []) if os.path.isfile(p)]
            if state["paths"]:
                show_preview(state["paths"][0])
            status.set("Your last text is back.", "muted")
        except (OSError, ValueError):
            pass

    # ---- reading pictures (background, with Stop)
    def set_busy(busy):
        job["running"] = busy
        for b in (open_btn, folder_btn, again_btn, clear_btn, save_btn):
            b.config(state="disabled" if busy else "normal")
        stop_btn.config(state="normal" if busy else "disabled")

    def done(mine, ok, result, problems):
        if mine != job["id"] or not state["alive"]:
            return  # stopped or left
        set_busy(False)
        if not ok:
            status.error(result or "OCR failed.")
            return
        replace_text(result)  # not a typed edit, so nothing is written to disk
        if problems:
            status.warning("Done, but some pictures failed: " + "; ".join(problems))
        elif result.strip():
            status.success("Text extracted. Right-click it to copy or paste.")
        else:
            status.warning("No text found.")

    def start(paths):
        if job["running"] or not paths:
            return
        job["id"] += 1
        mine = job["id"]
        set_busy(True)
        status.info("Reading…")
        many = len(paths) > 1

        def progress(n, name):
            if mine == job["id"] and state["alive"]:
                status.info(f"Reading {n} of {len(paths)}: {name}…")

        def work():
            parts, failed = [], []
            try:
                for n, path in enumerate(paths, 1):
                    if mine != job["id"]:
                        return
                    name = os.path.basename(path)
                    if many:
                        root.after(0, progress, n, name)
                    try:
                        out = _read_picture(path)
                    except Exception as exc:  # noqa: BLE001 - one bad picture must not stop the rest
                        if not many:
                            raise
                        failed.append(f"{name}: {exc}")
                        out = ""
                    parts.append(f"===== {name} =====\n{out}" if many else out)
                root.after(0, done, mine, True, "\n\n".join(parts), failed)
            except Exception as exc:  # noqa: BLE001
                root.after(0, done, mine, False, str(exc), [])

        threading.Thread(target=work, daemon=True).start()

    def stop():
        job["id"] += 1
        if job["running"]:
            set_busy(False)
            status.info("Stopped.")

    def load_images(paths):
        """Every way a picture arrives (Open, drop, Send to) uses this one check."""
        if job["running"]:
            status.warning("Press Stop first, or wait for the reading to finish.")
            return
        good, bad = gather(list(paths))
        if not good:
            status.warning("Could not use it: " + "; ".join(bad or ["nothing to open"]))
            return  # what is on screen stays
        state["paths"] = good
        show_preview(good[0])
        start(good)
        if bad:
            status.warning("Skipped: " + "; ".join(bad))

    def open_images():
        paths = filedialog.askopenfilenames(
            title="Open pictures for OCR",
            filetypes=[("Pictures", " ".join(f"*{e}" for e in IMAGE_EXTS))])
        if paths:
            load_images(paths)

    def open_folder():
        folder = filedialog.askdirectory(title="Open a folder of pictures")
        if folder:
            load_images([folder])

    def really_clear():
        stop()
        flush()
        state["paths"] = []
        reset_preview()
        text.edit_separator()
        text.delete("1.0", "end")  # Undo brings the text back; nothing is written to disk
        text.edit_separator()
        status.set("Cleared. Open pictures or a folder to begin.", "muted")

    def clear():
        if current().strip() or state["paths"]:
            confirm.ask("Clear the pictures and the text? Undo brings the text back, not the pictures.",
                        on_yes=really_clear, pack_kw=dict(fill="x", padx=12, pady=(0, 4), before=body))
        else:
            really_clear()

    def undo_step(action):  # Undo and Redo never write the draft
        flush()
        try:
            action()
        except tk.TclError:
            pass

    def protected(path):
        norm = _norm(path)
        mine = {_norm(p) for p in state["paths"]} | {_norm(draft)}
        return norm in mine or os.path.dirname(norm) == _norm(send_dir)

    def save_text():
        body_text = current()
        if not body_text.strip():
            status.warning("Nothing to save yet.")
            return
        base = (os.path.splitext(os.path.basename(state["paths"][0]))[0]
                if len(state["paths"]) == 1 else "extracted")
        path = filedialog.asksaveasfilename(
            title="Save extracted text", initialdir=str(_dir("Extracted text")), initialfile=f"{base}.txt",
            defaultextension=".txt", filetypes=[("Text files", "*.txt")])
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".txt"
        if os.path.splitext(path)[1].lower() != ".txt":
            status.warning("OCR only saves .txt files. Use a name ending in .txt.")
            return
        if protected(path):
            status.warning("That would write over a picture or file OCR is using. Choose another name.")
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body_text)
            status.success(f"Saved {os.path.basename(path)}")
        except OSError as exc:
            status.error(f"Could not save: {exc}")

    def text_to_send():  # a copy of what is on screen; no Save needed
        if not current().strip():
            status.warning("Nothing to send yet.")
            return []
        base = (os.path.splitext(os.path.basename(state["paths"][0]))[0]
                if len(state["paths"]) == 1 else "OCR text")
        path = send_dir / f"{base}.txt"
        try:
            path.write_text(current(), encoding="utf-8")
        except OSError as exc:
            status.error(f"Could not get it ready to send: {exc}")
            return []
        return [str(path)]

    open_btn = theme.Button(btn_col, "Open Pictures…", command=open_images, kind="info")
    open_btn.pack(fill="x", pady=2)
    folder_btn = theme.Button(btn_col, "Open Folder…", command=open_folder, kind="info")
    folder_btn.pack(fill="x", pady=2)
    row = theme.Frame(btn_col)
    row.pack(fill="x", pady=2)
    again_btn = theme.Button(row, "Read Again", command=lambda: start(list(state["paths"])) if state["paths"]
                             else status.warning("Open a picture first."), kind="primary")
    again_btn.pack(side="left", fill="x", expand=True, padx=(0, 4))
    clear_btn = theme.Button(row, "Clear", command=clear)
    clear_btn.pack(side="left")
    stop_btn = theme.Button(btn_col, "Stop", command=stop, kind="danger", state="disabled")
    stop_btn.pack(fill="x", pady=2)
    row2 = theme.Frame(btn_col)
    row2.pack(fill="x", pady=2)
    theme.Button(row2, "Undo", command=lambda: undo_step(text.edit_undo)).pack(side="left", padx=(0, 4))
    theme.Button(row2, "Redo", command=lambda: undo_step(text.edit_redo)).pack(side="left")

    save_btn = theme.Button(action_row, "Save as .txt", command=save_text, kind="primary")
    save_btn.pack(side="right", padx=3)
    aio_djinn.send_button(action_row, text_to_send, text="Send to…").pack(side="right", padx=3)

    theme.enable_drop(root, [page], lambda paths: load_images(paths))
    page.load_images = load_images

    def leave():
        state["alive"] = False
        job["id"] += 1
        if state["after"] is not None:
            try:
                root.after_cancel(state["after"])
            except Exception:  # noqa: BLE001
                pass
        write_draft()  # only writes if a real edit is still waiting
        for f in send_dir.glob("*"):  # the Send copies are temporary
            try:
                f.unlink()
            except OSError:
                pass

    return page, leave


def receive(page, paths):
    page.load_images(paths)
