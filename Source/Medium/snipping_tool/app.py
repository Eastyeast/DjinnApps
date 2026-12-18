"""Snipping Tool: freeze the screen, drag over an area, then copy, save, read its text or send it on."""
import io
import json
import os
import shutil
import subprocess
import sys
import tkinter as tk
import uuid
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

from PIL import Image, ImageGrab, ImageTk

import aio_djinn
import aio_paths
import theme

NAME = "Snipping Tool"

# Runs in its own process, so Stop can end it at once.
OCR = r'''
import json, sys
from rapidocr_onnxruntime import RapidOCR
result, _ = RapidOCR()(sys.argv[1])
with open(sys.argv[2], "w", encoding="utf-8") as f:
    json.dump("\n".join(line[1] for line in result or []), f)
'''


HELPERS = []  # Linux clipboard helpers that are still running


def drop_helpers():
    while HELPERS:
        process = HELPERS.pop()
        if process.poll() is None:
            process.kill()
            process.wait()


def copy_image(picture):
    """Put a picture on the clipboard. True if it worked."""
    try:
        if sys.platform.startswith("win"):
            import ctypes
            from ctypes import wintypes
            buffer = io.BytesIO()
            picture.convert("RGB").save(buffer, "BMP")
            data = buffer.getvalue()[14:]  # CF_DIB has no file header
            kernel, user = ctypes.windll.kernel32, ctypes.windll.user32
            kernel.GlobalAlloc.restype = kernel.GlobalLock.restype = ctypes.c_void_p
            kernel.GlobalLock.argtypes = kernel.GlobalUnlock.argtypes = [ctypes.c_void_p]
            user.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
            handle = kernel.GlobalAlloc(0x0002, len(data))
            ctypes.memmove(kernel.GlobalLock(handle), data, len(data))
            kernel.GlobalUnlock(handle)
            if not user.OpenClipboard(None):
                return False
            try:
                user.EmptyClipboard()
                return bool(user.SetClipboardData(8, handle))
            finally:
                user.CloseClipboard()
        buffer = io.BytesIO()
        picture.convert("RGB").save(buffer, "PNG")
        drop_helpers()
        # Both stay in the foreground, so the app can end them when you leave.
        for command in (["wl-copy", "--foreground", "--type", "image/png"],
                        ["xclip", "-quiet", "-selection", "clipboard", "-t", "image/png"]):
            if not shutil.which(command[0]):
                continue
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
            HELPERS.append(process)
            process.stdin.write(buffer.getvalue())
            process.stdin.close()
            try:
                if process.wait(timeout=0.3) == 0:
                    return True
            except subprocess.TimeoutExpired:
                return True
    except Exception:  # noqa: BLE001 - the clipboard is a bonus, never a crash
        pass
    return False


def write_picture(picture, path):
    """Write to a temporary name first, so a failure never leaves half a file."""
    path = Path(path)
    kind = "PNG" if path.suffix.lower() == ".png" else "JPEG"
    temp = path.with_name(f".{uuid.uuid4().hex}.part")
    try:
        (picture if kind == "PNG" else picture.convert("RGB")).save(temp, kind, quality=95)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def screen_origin():
    if sys.platform.startswith("win"):
        import ctypes
        metric = ctypes.windll.user32.GetSystemMetrics
        return metric(76), metric(77)  # left/top of all monitors together
    return 0, 0


def build(parent, root):
    page = theme.Frame(parent)
    folder = aio_paths.tool_dir(NAME)
    draft = folder / "draft" / "last_snip.png"
    notes = folder / "draft" / "last_snip.json"
    state = {"image": None, "photo": None, "saved": True, "overlay": None,
             "job": None, "after": None, "grab_after": None, "job_files": ()}

    theme.Title(page, NAME, size=14).pack(anchor="w", padx=16, pady=(10, 4))
    status = theme.Label(page, "Press New snip, then drag over an area. Esc cancels.",
                         muted=True, wraplength=760, justify="left")
    status.pack(side="bottom", anchor="w", padx=16, pady=(0, 8))
    bar = theme.Frame(page)
    bar.pack(side="bottom", fill="x", padx=16, pady=8)
    text_box = theme.Text(page, wrap="word", height=6)
    text_box.config(state="disabled")
    area = theme.Frame(page)
    area.pack(fill="both", expand=True, padx=16, pady=4)
    area.pack_propagate(False)  # a big picture must not push the buttons off screen
    preview = theme.Label(area, "No snip yet.", muted=True)
    preview.pack(fill="both", expand=True)

    def say(text, color=None):
        status.config(text=text, fg=color or theme.FG_MUTED)

    def render(_event=None):
        picture = state["image"]
        if picture is None:
            state["photo"] = None
            preview.config(image="", text="No snip yet.")
            return
        small = picture.copy()
        small.thumbnail((max(area.winfo_width() - 12, 100), max(area.winfo_height() - 12, 100)))
        state["photo"] = ImageTk.PhotoImage(small, master=page)
        preview.config(image=state["photo"], text="")

    area.bind("<Configure>", render)

    def buttons_state():
        has = state["image"] is not None
        busy = state["job"] is not None
        for button in (save_button, copy_button, clear_button):
            button.config(state="normal" if has else "disabled")
        ocr_button.config(state="normal" if has and not busy else "disabled")
        stop_button.config(state="normal" if busy else "disabled")

    def hide_text():
        text_box.pack_forget()

    def note_saved():
        try:
            notes.write_text(json.dumps({"saved": state["saved"]}), encoding="utf-8")
        except OSError:
            pass

    def new_picture(picture):
        """A snip the person made: the only thing that writes the draft."""
        stop_ocr()
        hide_text()
        state.update(image=picture, saved=False)
        render()
        buttons_state()
        try:
            draft.parent.mkdir(exist_ok=True)
            write_picture(picture, draft)
            note_saved()
        except OSError as exc:
            say(f"Could not keep a copy of the snip: {exc}", theme.DANGER)
            return
        copied = " It is on the clipboard." if copy_image(picture) else ""
        say(f"Snip ready: {picture.width} × {picture.height}.{copied}", theme.ACCENT)

    def close_overlay():
        if state["grab_after"]:
            root.after_cancel(state["grab_after"])
            state["grab_after"] = None
        overlay, state["overlay"] = state["overlay"], None
        if overlay is not None:
            try:
                overlay.destroy()
            except tk.TclError:
                pass
        if root.state() == "withdrawn":
            root.deiconify()
            root.lift()

    def select_on(frozen):
        overlay = tk.Toplevel(root)  # Djinn Bin has no full-screen widget of its own
        state["overlay"] = overlay
        width, height = frozen.size
        left, top = screen_origin()
        overlay.overrideredirect(True)
        overlay.attributes("-topmost", True)
        overlay.geometry(f"{width}x{height}+{left}+{top}")
        canvas = theme.Canvas(overlay, width=width, height=height, cursor="crosshair")
        canvas.pack(fill="both", expand=True)
        overlay.photo = ImageTk.PhotoImage(frozen, master=overlay)
        canvas.create_image(0, 0, image=overlay.photo, anchor="nw")
        shades = [canvas.create_rectangle(0, 0, 0, 0, fill="black", stipple="gray50", outline="")
                  for _ in range(4)]
        canvas.coords(shades[0], 0, 0, width, height)
        box = canvas.create_rectangle(0, 0, 0, 0, outline="white", width=2)
        start = []

        def area_to(event):
            x0, x1 = sorted((start[0], max(0, min(width, event.x))))
            y0, y1 = sorted((start[1], max(0, min(height, event.y))))
            return x0, y0, x1, y1

        def press(event):
            start[:] = [max(0, min(width, event.x)), max(0, min(height, event.y))]

        def drag(event):
            if not start:
                return
            x0, y0, x1, y1 = area_to(event)
            for shade, where in zip(shades, ((0, 0, width, y0), (0, y1, width, height),
                                             (0, y0, x0, y1), (x1, y0, width, y1))):
                canvas.coords(shade, *where)
            canvas.coords(box, x0, y0, x1, y1)

        def release(event):
            if not start:
                return
            x0, y0, x1, y1 = area_to(event)
            close_overlay()
            if x1 - x0 >= 3 and y1 - y0 >= 3:
                new_picture(frozen.crop((x0, y0, x1, y1)))

        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", release)
        overlay.bind("<Escape>", lambda _e: close_overlay())
        overlay.focus_force()
        canvas.focus_set()

    def grab():
        state["grab_after"] = None
        try:
            select_on(ImageGrab.grab(all_screens=True))
        except Exception as exc:  # noqa: BLE001
            close_overlay()
            say(f"Could not freeze the screen: {exc}", theme.DANGER)

    def new_snip():
        if state["overlay"] or state["grab_after"]:
            return
        if state["image"] is not None and not state["saved"] and not messagebox.askyesno(
                "Replace this snip?", "This snip is not saved. A new one replaces it.", parent=root):
            return
        root.withdraw()  # keep Djinn Bin out of its own picture
        state["grab_after"] = root.after(250, grab)

    def clear():
        if state["image"] is None:
            return
        if not state["saved"] and not messagebox.askyesno(
                "Clear this snip?", "This snip is not saved. Clear it from the screen?", parent=root):
            return
        stop_ocr()
        hide_text()
        state.update(image=None, saved=True)
        render()
        buttons_state()
        say("Cleared. No files were deleted.")

    def own_file(path):
        real = os.path.normcase(os.path.realpath(path))
        return any(real.startswith(os.path.normcase(os.path.realpath(folder / sub)) + os.sep)
                   for sub in ("draft", "send", "ocr"))

    def save_as():
        if state["image"] is None:
            return
        target = folder / "Screenshots"
        target.mkdir(exist_ok=True)
        path = filedialog.asksaveasfilename(
            parent=root, title="Save snip", initialdir=str(target), defaultextension=".png",
            initialfile=datetime.now().strftime("Screenshot_%Y-%m-%d_%H-%M-%S.png"),
            filetypes=[("PNG image", "*.png"), ("JPEG image", "*.jpg *.jpeg")])
        if not path:
            return
        if not path.lower().endswith((".png", ".jpg", ".jpeg")):
            say("Not saved. The name must end in .png or .jpg.", theme.DANGER)
        elif own_file(path):
            say("Not saved. That folder holds the app's own working files.", theme.DANGER)
        else:
            try:
                write_picture(state["image"], path)
            except OSError as exc:
                say(f"Could not save: {exc}", theme.DANGER)
                return
            state["saved"] = True
            note_saved()
            say(f"Saved {os.path.basename(path)}", theme.ACCENT)

    def copy():
        if copy_image(state["image"]):
            say("Picture copied.", theme.ACCENT)
        else:
            say("Could not copy. On Linux, install wl-clipboard or xclip.", theme.WARNING)

    def stop_ocr():
        job, state["job"] = state["job"], None
        if state["after"]:
            root.after_cancel(state["after"])
            state["after"] = None
        if job:
            if job.poll() is None:
                job.kill()
            job.communicate()
        for path in state["job_files"]:
            path.unlink(missing_ok=True)
        state["job_files"] = ()

    def stop():
        stop_ocr()
        buttons_state()
        say("Stopped.")

    def read_text():
        if state["image"] is None or state["job"]:
            return
        work = aio_paths.tool_dir(NAME, "ocr")
        name = uuid.uuid4().hex
        source, result = work / f"{name}.png", work / f"{name}.json"
        state["job_files"] = (source, result)
        try:
            write_picture(state["image"], source)
            env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
            job = subprocess.Popen(
                [sys.executable, "-c", OCR, str(source), str(result)], env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            say(f"Could not read the text: {exc}", theme.DANGER)
            return
        state["job"] = job
        buttons_state()
        say("Reading the text...")
        errors = []

        def check():
            if state["job"] is not job:
                return
            try:  # communicate drains the error pipe, so a chatty job cannot hang
                _out, err = job.communicate(timeout=0.01)
            except subprocess.TimeoutExpired:
                state["after"] = root.after(150, check)
                return
            errors.append(err or "")
            try:
                text = json.loads(result.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                text = None
            stop_ocr()
            buttons_state()
            if text is None:
                why = (errors[0].strip().splitlines() or ["unknown error"])[-1]
                say(f"Could not read the text: {why}", theme.DANGER)
            elif not text.strip():
                say("No text found in that snip.", theme.WARNING)
            else:
                text_box.config(state="normal")
                text_box.delete("1.0", "end")
                text_box.insert("1.0", text)
                text_box.config(state="disabled")
                text_box.pack(side="bottom", fill="x", padx=16, pady=(0, 4), before=area)
                root.clipboard_clear()
                root.clipboard_append(text)
                say("Text copied to the clipboard.", theme.ACCENT)

        state["after"] = root.after(150, check)

    def to_send():
        if state["image"] is None:
            return []
        path = aio_paths.tool_dir(NAME, "send") / "snip.png"  # one name, reused
        try:
            write_picture(state["image"], path)
        except OSError as exc:
            say(f"Could not get it ready to send: {exc}", theme.DANGER)
            return []
        return [str(path)]

    theme.Button(bar, "New snip", new_snip, kind="primary").pack(side="left", padx=(0, 6))
    save_button = theme.Button(bar, "Save as", save_as)
    copy_button = theme.Button(bar, "Copy picture", copy)
    ocr_button = theme.Button(bar, "Copy text (OCR)", read_text)
    stop_button = theme.Button(bar, "Stop", stop, kind="danger")
    clear_button = theme.Button(bar, "Clear", clear)
    for button in (save_button, copy_button, ocr_button, stop_button, clear_button):
        button.pack(side="left", padx=(0, 6))
    aio_djinn.send_button(bar, to_send).pack(side="left")

    if draft.is_file():  # bring back the last snip
        try:
            with Image.open(draft) as picture:
                state["image"] = picture.copy()
            state["saved"] = bool(json.loads(notes.read_text(encoding="utf-8")).get("saved"))
        except (OSError, ValueError):
            state["saved"] = False
        render()
    buttons_state()

    def leave():
        close_overlay()
        stop_ocr()
        drop_helpers()

    return page, leave
