"""Slimeberg for Djinn Bin."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from tkinter import filedialog
import aio_djinn
import aio_paths
import theme

import time
from copy import deepcopy
from tkinter import colorchooser, IntVar
from PIL import ImageTk, ImageColor
from .world import (
    DEFAULT,
    COLORS,
    PIECES,
    LINES,
    SKIES,
    FLOORS,
    LIMIT,
    Pool,
    bounds,
    clamp,
    hit,
    piece,
    transform,
    validate,
)
from .paint import PAINT, scene, gel, draw_piece

NAME = "Slimeberg"


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".draft-", delete=False
        ) as f:
            temp = Path(f.name)
            f.write(content)
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


TYPES = [("Slimeberg builds", "*.json")]
HINTS = dict(
    Grab="Drag slime to stretch it or move a piece.",
    Poke="Hold to push slime away.",
    Pour="Hold to pour slime.",
    Resize="Drag away from a piece’s center to enlarge it.",
    Erase="Drag across pieces to erase them.",
)
INK = "#231934"
LILAC = "#c9b1ff"


class Game:
    def __init__(self, parent, root):
        self.root = root
        self.page = theme.Frame(parent)
        self.page.game = self
        self.folder = aio_paths.tool_dir(NAME)
        self.draft = self.folder / "draft.json"
        self.send = self.folder / "send" / "Slimeberg.json"
        self.past, self.future = [], []
        self.original = None
        self.protected = set()
        self.pending = None
        self.data = deepcopy(DEFAULT)
        self.pool = Pool()
        self.tool = "Grab"
        self.menu = None
        self.flip = self.paused = self.down = False
        self.drag = self.pan = self.before = self.slider_start = None
        self.mouse = self.start = 0j
        self.timer = None
        self.closed = False
        self.w, self.h = 900, 540
        self.zoom = 1
        self.center = 110 + 50j
        self.back_key = None
        self.geometry = None
        self.surface_key = self.static_key = self.motion_key = None
        self.last_thickness = None
        self.last_hint = None
        self.buttons = []
        self.notice = ""
        self.until = 0
        foot = theme.Frame(self.page)
        foot.pack(side="bottom", fill="x", padx=8, pady=6)
        save_button = theme.Button(foot, "Save", self.save, tip="Save a build. Right-click to send a copy.")
        load_button = theme.Button(foot, "Load", self.open, tip="Load a build. Right-click to restore the last draft.")
        load_button.pack(side="right", padx=2)
        save_button.pack(side="right", padx=2)
        # Keep the host's file routing available without a separate toolbar.
        self.send_action = aio_djinn.send_button(foot, self.share)
        save_button.bind("<Button-3>", lambda event: self.send_action.invoke(), add="+")
        load_button.bind("<Button-3>", lambda event: self.resume(), add="+")
        theme.Button(foot, "Drop slime", self.drop, kind="primary", padx=9).pack(
            side="left", padx=2
        )
        theme.Button(foot, "Reset slime", self.reset, padx=8).pack(side="left", padx=2)
        theme.Button(foot, "Reset build", self.clear, padx=8,
                     tip="Remove all pieces. Ctrl+Z restores them.").pack(side="left", padx=2)
        theme.Label(foot, "Thick", size=9).pack(side="left", padx=(10, 3))
        self.th = IntVar(master=self.page, value=50)
        scale = theme.Scale(
            foot,
            orient="horizontal",
            from_=0,
            to=100,
            variable=self.th,
            length=100,
            showvalue=False,
        )
        scale.pack(side="left")
        scale.bind("<ButtonPress-1>", self.begin_scale, add="+")
        scale.bind("<ButtonRelease-1>", self.end_scale, add="+")
        scale.bind("<KeyPress>", self.begin_scale, add="+")
        scale.bind("<KeyRelease>", self.end_scale, add="+")
        self.status = theme.Label(foot, "", size=9, anchor="w", muted=True)
        self.status.pack(side="left", fill="x", expand=True, padx=10)
        self.c = c = theme.Canvas(self.page, width=300, height=240, bg=INK)
        c.pack(fill="both", expand=True)
        for event, fn in [
            ("<Configure>", self.configure),
            ("<ButtonPress-1>", self.press),
            ("<B1-Motion>", self.move),
            ("<ButtonRelease-1>", self.release),
            ("<ButtonPress-3>", self.pan_start),
            ("<B3-Motion>", self.pan_move),
            ("<MouseWheel>", self.wheel),
            ("<Button-4>", self.wheel),
            ("<Button-5>", self.wheel),
            ("<Control-l>", lambda e: self.resume()),
            ("<Control-s>", lambda e: self.save()),
            ("<Control-o>", lambda e: self.open()),
            ("<space>", lambda e: self.toggle_pause()),
            ("<Key-f>", lambda e: self.fit()),
            ("<Key-0>", lambda e: self.normal_view()),
            ("<F1>", lambda e: self.switch("Help")),
            ("<Control-z>", lambda e: self.undo()),
            ("<Control-y>", lambda e: self.redo()),
            ("<Escape>", lambda e: self.choose("Grab")),
        ]:
            c.bind(event, fn, add="+")
        # The theme schedules two follow-up scans. Give those timers the
        # same lifetime as this page without changing the host's scheduler.
        self.drop_timers = []
        def schedule_scan(delay, callback):
            timer = root.after(delay, callback)
            self.drop_timers.append(timer)
            return timer
        drop_host = SimpleNamespace(tk=root.tk, after=schedule_scan)
        theme.enable_drop(drop_host, [self.page], self.drop_files)
        self.last_draft = None
        if self.draft.is_file():
            try:
                saved = json.loads(self.draft.read_bytes())
                restored = validate(saved["build"])
                source = saved.get("original")
                if source is not None and (not isinstance(source, str) or "\0" in source):
                    raise ValueError
                if source:
                    self.protected.add(Path(source))
                self.last_draft = (restored, source)
            except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError):
                self.say("Could not read the last draft.")
        self.fit()
        self.last = time.perf_counter()
        self.debt = 0
        self.timer = c.after(20, self.frame)
        c.focus_set()

    def resume(self):
        if self.down or not self.flush():
            return
        if self.last_draft is None:
            return self.say("No draft yet.")
        old = self.state()
        self.data, self.original = deepcopy(self.last_draft)
        self.commit(old, False)
        self.pool = Pool()
        self.fit()
        self.choose("Grab")
        self.say("Draft loaded.")

    @property
    def items(self):
        return self.data["items"]

    def say(self, msg):
        self.notice = msg
        self.until = time.monotonic() + 4

    def state(self):
        return deepcopy(self.data), self.original

    def flush(self):
        if self.pending:
            try:
                atomic_write(
                    self.draft,
                    self.pending,
                )
                saved = json.loads(self.pending)
                self.last_draft = (saved["build"], saved["original"])
                self.pending = None
            except OSError:
                self.say("Could not keep the draft. Check folder access.")
        return not self.pending

    def commit(self, old, edit=True):
        if old == self.state():
            return
        self.past.append(old)
        del self.past[:-80]
        self.future.clear()
        if edit:
            self.pending = json.dumps(
                dict(build=self.data, original=self.original)
            ).encode()
            self.flush()

    def history(self, src, dst):
        if src and not self.down and self.flush():
            dst.append(self.state())
            self.data, self.original = src.pop()
            self.th.set(round(100 * self.data["slime"]["th"]))
            self.menu = None
            self.until = 0

    def undo(self):
        self.history(self.past, self.future)

    def redo(self):
        self.history(self.future, self.past)

    def clear(self):
        if self.items and not self.down and self.flush():
            old = self.state()
            self.items.clear()
            self.commit(old, False)
            self.choose("Grab")
            self.c.focus_set()
            self.say("Build reset. Ctrl+Z to undo.")

    def begin_scale(self, event):
        if self.slider_start is None:
            self.slider_start = self.state()

    def end_scale(self, event):
        if self.slider_start is not None:
            self.data["slime"]["th"] = self.th.get() / 100
            self.commit(self.slider_start)
            self.slider_start = None

    def setting(self, key, value):
        old = self.state()
        self.data["look" if key in ("bg", "fl") else "slime"][key] = value
        self.commit(old)

    def open(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=TYPES)
        if path:
            self.load([path])

    def drop_files(self, paths):
        # Some Linux drag sources send a single unquoted absolute path.
        # The host splits it on whitespace. Never merge multiple full paths.
        if len(paths) > 1 and Path(paths[0]).is_absolute():
            if any(Path(part).is_absolute() for part in paths[1:]):
                return
            candidate = Path(" ".join(paths))
            try:
                if not candidate.is_file() or Path(paths[0]).is_file():
                    return
            except (ValueError, OSError):
                return
            paths = [candidate]
        self.load(paths)

    def load(self, paths):
        if len(paths) != 1 or self.down or not self.flush():
            return
        try:
            incoming = Path(paths[0])
            if incoming.suffix.lower() != ".json":
                return self.say("Choose a Slimeberg .json build.")
            path = incoming.resolve(strict=True)
            if path == self.draft.resolve():
                return self.say("Choose a build outside the draft file.")
            if (
                not path.is_file()
                or path.suffix.lower() != ".json"
                or path.stat().st_size > 3000000
            ):
                return self.say("Choose a Slimeberg .json build under 3 MB.")
            raw = path.read_bytes()
            if b"\0" in raw:
                return self.say("Binary data. Choose a Slimeberg JSON build.")
            data = validate(json.loads(raw.decode("utf-8-sig")))
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            RecursionError,
            OSError,
            OverflowError,
            RuntimeError,
        ):
            return self.say("Could not read this as a Slimeberg build.")
        old = self.state()
        self.original = str(path)
        self.protected.add(path)
        self.data = data
        self.commit(old, False)
        self.pool = Pool()
        self.fit()
        self.choose("Grab")
        self.say("Opened " + path.name)

    def export(self):
        return json.dumps(validate(self.data), allow_nan=False).encode()

    def save(self):
        path = filedialog.asksaveasfilename(
            parent=self.root, filetypes=TYPES, defaultextension=".json"
        )
        if path:
            self.write(Path(path))

    def write(self, path):
        try:
            if path.suffix.lower() != ".json":
                return self.say("Save as a .json file.")
            path = path.resolve()
            if path.suffix.lower() != ".json":
                return self.say("Save as a .json file.")
            if (
                path == self.draft.resolve()
                or self.send.parent.resolve() in path.parents
            ):
                return self.say("Choose a location outside the draft and send files.")
            for p in self.protected | {self.draft, self.send}:
                if p == path or (p.exists() and path.exists() and p.samefile(path)):
                    return self.say("Choose another name to protect the original.")
            atomic_write(path, self.export())
            self.say("Saved " + path.name)
        except (OSError, ValueError, RuntimeError):
            self.say("Could not save this build.")

    def share(self):
        try:
            if self.send.parent.resolve() != self.folder / "send":
                self.say("Choose a local send folder inside Slimeberg.")
                return []
            if self.send.resolve() in self.protected:
                self.say("Open a copy before sending this build.")
                return []
            atomic_write(self.send, self.export())
            return [str(self.send)]
        except (OSError, ValueError):
            self.say("Could not prepare the build.")
            return []

    def configure(self, e):
        self.w, self.h = max(1, e.width), max(1, e.height)

    @property
    def s(self):
        return max(0.02, min(self.w / 220, self.h / 136) * self.zoom)

    def screen(self, p):
        v = (p - self.center) * self.s
        return (self.w / 2 + v.real, self.h / 2 - v.imag)

    def world(self, x, y):
        return self.center + complex(x - self.w / 2, self.h / 2 - y) / self.s

    def fit(self):
        self.th.set(round(self.data["slime"]["th"] * 100))
        lo, hi = bounds(self.items) if self.items else (0j, 220 + 104j)
        for d in self.pool.drops:
            lo = complex(min(lo.real, d.p.real), min(lo.imag, d.p.imag))
            hi = complex(max(hi.real, d.p.real), max(hi.imag, d.p.imag))
        mid = (lo.real + hi.real) / 2
        self.center = complex(mid, max(50, hi.imag / 2))
        self.zoom = min(1, 196 / (hi.real - lo.real + 1), 99 / max(1, hi.imag))
        if not self.items and not self.pool.drops:
            self.center, self.zoom = 110 + 50j, 1
        self.pool.left = min(mid - 110, lo.real - 12)
        self.pool.right = max(mid + 110, hi.real + 12)
        self.pool.top = max(115, hi.imag + 15)
        self.menu = None

    def normal_view(self):
        self.fit()
        self.zoom = 1
        self.center = complex(self.center.real, 50)

    def pan_start(self, e):
        self.pan = self.world(e.x, e.y)

    def pan_move(self, e):
        if self.pan is not None:
            self.center += self.pan - self.world(e.x, e.y)

    def wheel(self, e):
        p = self.world(e.x, e.y)
        self.zoom = clamp(
            self.zoom * (1.17 if e.num == 4 or e.delta > 0 else 1 / 1.17), 0.18, 5
        )
        self.center += p - self.world(e.x, e.y)

    def drop(self):
        if len(self.pool.drops) >= LIMIT:
            return self.say("Slime is full. Reset slime to pour more.")
        p = self.world(self.w / 2, max(60, self.h * 0.17))
        self.pool.spawn(complex(p.real, max(12, p.imag)), 250)
        self.menu = None

    def reset(self):
        if self.pool.drops:
            self.pool.nozzle = self.pool.spout = None
            self.pool.drops.clear()
            self.pool.bonds.clear()
            self.pool.wake()
            self.pool.revision += 1

    def toggle_pause(self):
        self.paused = not self.paused
        self.until = 0

    def choose(self, k):
        self.tool = k
        self.menu = None
        self.until = 0

    def press(self, e):
        self.c.focus_set()
        for x, y, w, h, fn in reversed(self.buttons):
            if x <= e.x <= x + w and y <= e.y <= y + h:
                fn()
                return
        if self.menu:
            self.menu = None
            return
        self.down = True
        self.start = self.mouse = self.world(e.x, e.y)
        self.before = self.state()
        o = hit(self.items, self.mouse, self.pool.time)
        if o and self.tool in ("Grab", "Resize"):
            group = [obj for obj in self.items if obj["g"] == o["g"]]
            self.drag = group, deepcopy(group), sum(bounds(group)) / 2
        elif self.tool == "Grab":
            self.pool.grab(self.mouse)
        elif self.tool == "Erase":
            self.move(e)
        elif self.tool == "Pour" and not self.paused:
            self.pool.pour(self.mouse, first=True)

    def move(self, e):
        if not self.down:
            return
        self.mouse = self.world(e.x, e.y)
        if self.drag:
            group, base, center = self.drag
            for dest, src in zip(group, base):
                dest.update(src)
            if self.tool == "Resize":
                transform(
                    group,
                    center,
                    0j,
                    clamp(
                        abs(self.mouse - center) / max(3, abs(self.start - center)),
                        0.3,
                        4,
                    ),
                )
            else:
                transform(group, center, self.mouse - self.start, 1)
        elif self.tool == "Erase":
            o = hit(self.items, self.mouse, self.pool.time)
            if o:
                self.items.remove(o)

    def preview(self):
        return piece(self.items, self.tool, self.start, self.mouse, self.flip)

    def release(self, e):
        if not self.down:
            return
        self.move(e)
        # A fast drag and release can arrive between two animation frames.
        if self.tool == "Grab" and not self.paused:
            grabbed = next((d for d in self.pool.drops if d.grab is not None), None)
            if grabbed is not None and abs(self.mouse + grabbed.grab - grabbed.p) > 2.4:
                self.pool.tick(self.items, self.th.get() / 100, self.mouse, "Grab")
        if self.tool in PIECES:
            rows = self.preview()
            if len(self.items) + len(rows) <= 400:
                self.items.extend(rows)
            else:
                self.say("Build limit reached. Erase a piece first.")
        try:
            validate(self.data)
        except ValueError:
            self.data, self.original = self.before
            self.say("Keep the pieces closer to the course.")
        self.commit(self.before)
        self.pool.grip = None
        self.pool.nozzle = self.pool.spout = None
        for d in self.pool.drops:
            d.grab = None
        self.down = False
        self.drag = self.before = None

    def switch(self, key):
        self.menu = None if self.menu == key else key

    def custom(self):
        col = colorchooser.askcolor(
            color="#%02x%02x%02x" % tuple(self.data["slime"]["col"]), parent=self.root
        )[1]
        if col:
            self.setting("col", list(ImageColor.getrgb(col)))

    def chip(self, x, y, w, h, label, fn, on=False, swatch=None):
        c = self.c
        fill = LILAC if on else "#382950"
        c.create_line(
            x + h / 2,
            y + h / 2,
            x + w - h / 2,
            y + h / 2,
            width=h,
            capstyle="round",
            fill=fill,
            tags="hud",
        )
        if swatch:
            c.create_oval(
                x + 6, y + 6, x + h - 6, y + h - 6, fill=swatch, outline="", tags="hud"
            )
        c.create_text(
            x + w / 2 + (8 if swatch else 0),
            y + h / 2,
            text=label,
            font=("TkDefaultFont", -12, "bold"),
            fill=INK if on else "#faf5ff",
            tags="hud",
        )
        self.buttons.append((x, y, w, h, fn))

    def hud(self):
        c, w, h = self.c, self.w, self.h
        self.buttons = []
        sl = self.data["slime"]
        width = min(81, (w - 18) / 7)
        x = (w - width * 7) / 2
        for name in [
            "Grab",
            "Poke",
            "Pour",
            "Build",
            "Resize",
            "Erase",
            "Look",
        ]:
            fn = {
                "Build": lambda: self.switch("Build"),
                "Look": lambda: self.switch("Look"),
            }.get(name, lambda k=name: self.choose(k))
            on = name in (self.tool, self.menu) or (
                name == "Build" and self.tool in PIECES
            )
            self.chip(x, 11, width - 4, 32, name, fn, on)
            x += width
        unit = min(1, (w - 18) / 630)
        x = (w - unit * 630) / 2
        for color in COLORS:
            rgb = list(ImageColor.getrgb(color))
            c.create_oval(
                x,
                h - 39,
                x + 24,
                h - 15,
                fill=color,
                outline="white" if sl["col"] == rgb else INK,
                width=3,
                tags="hud",
            )
            self.buttons.append(
                (x, h - 40, 26, 28, lambda v=rgb: self.setting("col", v))
            )
            x += 33 * unit
        for name, key in [
            ("Clear", "type"),
            ("Glossy", "type"),
            ("Matte", "type"),
            ("Glitter", "glit"),
            ("Beads", "beads"),
        ]:
            val = name if key == "type" else not sl[key]
            self.chip(
                x,
                h - 42,
                85 * unit - 5,
                30,
                name,
                lambda k=key, v=val: self.setting(k, v),
                sl[key] == name if key == "type" else sl[key],
            )
            x += 85 * unit
        if not self.menu:
            return
        mw = min(660, w - 20)
        x = (w - mw) / 2
        y = 54
        row = min(42, (h - 104) / 9)
        mh = row * ({"Build": 6, "Look": 9, "Help": 7}[self.menu])
        c.create_rectangle(
            x, y, x + mw, y + mh, fill=INK, outline="#8166a5", width=2, tags="hud"
        )
        self.buttons.append((x, y, mw, mh, lambda: None))

        def label(y, text):
            c.create_text(
                x + 16,
                y,
                text=text,
                anchor="w",
                fill="#f7eeff",
                font=("TkDefaultFont", -13, "bold"),
                tags="hud",
            )

        self.chip(
            x + mw - 64, y + 5, 57, row - 9, "Close", lambda: self.switch(self.menu)
        )
        if self.menu == "Help":
            for i, msg in enumerate(
                [
                    "How to play",
                    "Drop slime, then drag with Grab to stretch it or lift a strand.",
                    "Hold Pour to add slime. Poke pushes it away. Try filling a goal cup.",
                    "Choose Build. Drag boards and fans, click for shapes, click twice for portals.",
                    "Grab moves pieces. Resize from the center outward. Erase removes parts.",
                    "Scroll to zoom. Right-drag to pan. F fits the build. Space pauses play.",
                    "Ctrl+Z undoes. Ctrl+Y redoes. Right-click Load to restore the last draft.",
                ]
            ):
                label(y + (i + 0.5) * row, msg)
        elif self.menu == "Build":
            label(y + row / 2, "Build   /   Drag boards and fans. Click for shapes.")
            self.chip(
                x + mw - 176,
                y + 5,
                102,
                row - 9,
                "Flip " + ("on" if self.flip else "off"),
                lambda: setattr(self, "flip", not self.flip),
                self.flip,
            )
            for i, (key, name) in enumerate(PIECES.items()):
                self.chip(
                    x + 7 + i % 4 * mw / 4,
                    y + row * (1 + i // 4),
                    mw / 4 - 14,
                    row - 6,
                    name,
                    lambda k=key: self.choose(k),
                    key == self.tool,
                    PAINT[key],
                )
        else:
            label(y + row / 2, "Look   /   Background")
            self.chip(
                x + mw - 230,
                y + 5,
                150,
                row - 9,
                "Custom slime",
                self.custom,
                False,
                "#%02x%02x%02x" % tuple(sl["col"]),
            )
            label(y + 5.36 * row, "Floor")
            for key, options, offset in [("bg", SKIES, 1), ("fl", FLOORS, 5.9)]:
                cols = 4 if key == "bg" else 5
                for i, (n, (name, _, color)) in enumerate(options.items()):
                    self.chip(
                        x + 5 + i % cols * mw / cols,
                        y + row * (offset + i // cols),
                        mw / cols - 10,
                        row - 6,
                        name,
                        lambda k=key, v=n: self.setting(k, v),
                        self.data["look"][key] == n,
                        color,
                    )

    def frame(self):
        if self.closed:
            return
        now = time.perf_counter()
        self.debt = min(3, self.debt + (now - self.last) * 75)
        self.last = now
        c = self.c
        if c.winfo_ismapped():
            lo, hi = self.world(0, self.h), self.world(self.w, 0)
            pool = self.pool
            pool.set_beads(self.data["slime"]["beads"])
            pool.left = min(pool.left, lo.real)
            pool.right = max(pool.right, hi.real)
            pool.top = max(pool.top, hi.imag)
            thickness = self.th.get() / 100
            if self.geometry != self.items:
                self.geometry = deepcopy(self.items)
                self.fixed = []
                self.animated = []
                for o in self.items:
                    if o["k"] in ("slider","swinger","windmill","fan","conveyor","portal","goal"):
                        self.animated.append(o)
                    else:
                        self.fixed.append(o)
                self.static_key = self.motion_key = None
                pool.wake()
            if thickness != self.last_thickness:
                self.last_thickness = thickness
                pool.wake()
            while self.debt >= 1:
                if not self.paused:
                    pool.tick(
                        self.items,
                        thickness,
                        self.mouse,
                        self.tool if self.down else None,
                    )
                self.debt -= 1
                if time.perf_counter() - now > 0.014:
                    self.debt = 0
                    break
            key = (
                self.w,
                self.h,
                round(self.screen(0j)[1]),
                self.data["look"]["bg"],
                self.data["look"]["fl"],
            )
            if self.back_key != key:
                self.background = ImageTk.PhotoImage(scene(*key), master=c)
                c.delete("bg")
                c.create_image(0, 0, anchor="nw", image=self.background, tags="bg")
                c.tag_lower("bg")
                self.back_key = key
            view = self.w, self.h, self.center, self.s
            if self.static_key != view:
                c.delete("fixed")
                for o in self.fixed:
                    draw_piece(c, o, pool.time, self.screen, self.s, pool.drops, "fixed")
                self.static_key = view
            motion = view, pool.time if self.animated else None, pool if self.animated else None
            if self.motion_key != motion:
                c.delete("moving")
                for o in self.animated:
                    draw_piece(c, o, pool.time, self.screen, self.s, pool.drops, "moving")
                self.motion_key = motion
            # Display intermediate positions when the 75 Hz simulation
            # advances twice in one frame during a drag or pour.
            smoothing = pool.grip is not None or pool.nozzle is not None
            blend = self.debt if smoothing and not self.paused else 1
            surface = view, pool, pool.revision, pool.spout, str(self.data["slime"]), blend
            if self.surface_key != surface:
                c.delete("gel")
                self.photo = gel(
                    c, pool, self.screen, self.s, self.data["slime"], self.w, self.h, blend
                )
                self.surface_key = surface
            c.tag_raise("gel")
            c.delete("preview")
            if self.down and self.tool in PIECES:
                for o in self.preview():
                    draw_piece(c, o, pool.time, self.screen, self.s, [], "preview")
            hud_key = (
                self.w,
                self.h,
                self.menu,
                self.tool,
                self.flip,
                str(self.data["slime"]),
                str(self.data["look"]),
            )
            if getattr(self, "hud_key", None) != hud_key:
                self.hud_key = hud_key
                c.delete("hud")
                self.hud()
            c.tag_raise("hud")
            hint = HINTS.get(self.tool)
            if not hint:
                verb = (
                    "Drag to place"
                    if self.tool in LINES | {"fan"}
                    else "Click to place"
                )
                hint = (
                    verb
                    + " "
                    + PIECES[self.tool]
                    + (" (flipped)" if self.flip else "")
                    + "."
                )
            if self.paused:
                hint = "Paused. Press Space to play."
            elif not self.items and not pool.drops and self.tool == "Grab":
                hint = "Right-click Load for your draft." if self.last_draft else "Drop slime or build a course."
            text = self.notice if now < self.until else hint
            if text != self.last_hint:
                self.status.config(text=text)
                self.last_hint = text
        self.timer = c.after(
            max(2, round(16 - (time.perf_counter() - now) * 1000)), self.frame
        )

    def stop(self):
        self.closed = True
        for timer in self.drop_timers:
            self.root.after_cancel(timer)
        self.drop_timers.clear()
        if self.timer:
            self.c.after_cancel(self.timer)
            self.timer = None
        self.flush()
        self.past.clear()
        self.future.clear()
        self.photo = self.background = None


def build(parent, root):
    game = Game(parent, root)
    return game.page, game.stop


def receive(page, paths):
    page.game.load(paths)
