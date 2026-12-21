"""
Notes tool: a simple notepad-style note manager. Write a note, give it a
name, pick a color for it, and search saved notes by name or date. Also
includes a cork board: drag a note out of the list to pin a sticky-note
copy of it on the board (the original stays in the list). Right-click a
pinned note to edit or unpin it. Board layout persists between launches.

Notes are stored as plain .txt files (one file per note, contents = exactly
what you typed, nothing else) in NOTES_DIR. A small sidecar file,
_notes_meta.json, lives in the same folder and remembers each note's color
and created/modified timestamps -- that way the .txt files themselves stay
pure plain text and can be opened directly in Notepad.

Cork board pin positions are stored separately as JSON in BOARD_LAYOUT_PATH
so they survive restarts and don't clutter the notes themselves.
"""

import datetime
import json
import os
import tkinter as tk
from tkinter import colorchooser, filedialog, ttk

import aio_djinn
import aio_paths
import theme

NAME = "Notes"  # same as "name" in info.json
FILES_ROOT = aio_paths.FILES_ROOT

NOTES_DIR = str(FILES_ROOT / "Notes" / "Notes")
META_PATH = os.path.join(NOTES_DIR, "_notes_meta.json")

BOARD_LOG_DIR = str(FILES_ROOT / "Notes" / "Logs")
BOARD_LAYOUT_PATH = os.path.join(BOARD_LOG_DIR, "corkboard_layout.json")
DRAFT_DIR = str(FILES_ROOT / "Notes" / "Draft")
DRAFT_PATH = os.path.join(DRAFT_DIR, "draft.json")
SEND_DIR = str(FILES_ROOT / "Notes" / "send")
MAX_IMPORT_BYTES = 5 * 1024 * 1024
_NO_EDIT_KEYS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock", "Left", "Right",
                 "Up", "Down", "Home", "End", "Prior", "Next", "Escape", "Tab"}

STICKY_W, STICKY_H = 160, 130
CORK_BASE = "#C2996B"

INVALID_FILENAME_CHARS = '<>:"/\\|?*'

# (label, hex) -- pastel swatches that read clearly as "note colors" while
# still fitting the app's dark theme in the sidebar list.
PALETTE = [
    ("Default", "#252525"),
    ("Yellow", "#FFD54F"),
    ("Orange", "#FFB74D"),
    ("Red", "#EF9A9A"),
    ("Pink", "#F48FB1"),
    ("Purple", "#CE93D8"),
    ("Blue", "#90CAF9"),
    ("Teal", "#80CBC4"),
    ("Green", "#A5D6A7"),
]
DEFAULT_COLOR = PALETTE[0][1]


# ---------------------------------------------------------------------------
# Storage helpers
# ---------------------------------------------------------------------------
def _ensure_dir():
    os.makedirs(NOTES_DIR, exist_ok=True)


def _load_meta():
    if os.path.isfile(META_PATH):
        try:
            with open(META_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_meta(meta):
    try:
        with open(META_PATH, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)
    except Exception:
        pass


def _sanitize_filename(name):
    name = (name or "").strip()
    for ch in INVALID_FILENAME_CHARS:
        name = name.replace(ch, "_")
    name = name.rstrip(". ")
    return name or "Untitled"


def _unique_filename(base_name, meta, skip=None):
    """Filename for base_name that won't collide with a different existing
    note. `skip` is the filename currently being saved (renaming into
    itself is fine)."""
    filename = base_name + ".txt"
    if filename == skip or (
        filename not in meta and not os.path.isfile(os.path.join(NOTES_DIR, filename))
    ):
        return filename
    n = 2
    while True:
        candidate = f"{base_name} ({n}).txt"
        if candidate == skip or (
            candidate not in meta and not os.path.isfile(os.path.join(NOTES_DIR, candidate))
        ):
            return candidate
        n += 1


def _fmt(ts):
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def _contrast_fg(hex_color):
    try:
        h = hex_color.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255
        return theme.BG if luminance > 0.55 else theme.FG
    except Exception:
        return theme.FG


def _shade_color(hex_color, factor):
    """Lighten (factor > 1) or darken (factor < 1) a hex color."""
    try:
        h = hex_color.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        r = max(0, min(255, int(r * factor)))
        g = max(0, min(255, int(g * factor)))
        b = max(0, min(255, int(b * factor)))
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return hex_color


def _preview_text(content, limit=160):
    content = (content or "").strip()
    if not content:
        return "(empty note)"
    if len(content) > limit:
        return content[:limit].rstrip() + "\u2026"
    return content


# ---------------------------------------------------------------------------
# Cork board layout persistence
# ---------------------------------------------------------------------------


def _ensure_board_dir():
    os.makedirs(BOARD_LOG_DIR, exist_ok=True)


def _load_board_layout():
    if os.path.isfile(BOARD_LAYOUT_PATH):
        try:
            with open(BOARD_LAYOUT_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def _save_board_layout(data):
    try:
        _ensure_board_dir()
        with open(BOARD_LAYOUT_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def _configure_treeview_style():
    """Same table look as the torrent list: dark rows, flat headings --
    just taller rows and a bigger font so note titles read easily."""
    style = ttk.Style()
    style.configure(
        "Notes.Treeview",
        background=theme.BG_HOVER, fieldbackground=theme.BG_HOVER, foreground=theme.FG,
        rowheight=44, font=(theme.FONT_FAMILY, 12), borderwidth=0,
    )
    # ttk's Treeview has a long-standing quirk: a row's tag background gets
    # ignored specifically while it's selected, no matter what the style
    # map says for the "selected" state -- including mapping it to "" to
    # mean "no override" (that still renders as a flat default, not the
    # tag's actual color). The only reliable fix is to stop fighting it:
    # _apply_selected_color() below repoints the "selected" state color to
    # match whichever row is currently selected, every time selection
    # changes, so there's nothing left to clash with.
    style.map("Notes.Treeview", background=[("selected", theme.BG_HOVER)], foreground=[])
    style.configure(
        "Notes.Treeview.Heading",
        background=theme.BG_RAISED, foreground=theme.FG, relief="flat",
        font=(theme.FONT_FAMILY, 10, "bold"),
    )


def _apply_selected_color(hexval):
    """Point the 'selected' state style at this exact note color (and its
    contrast-computed text color), so the native selection highlight
    becomes indistinguishable from the row's own always-on color instead
    of clashing with it. Called every time selection changes."""
    style = ttk.Style()
    if hexval:
        style.map(
            "Notes.Treeview",
            background=[("selected", hexval)],
            foreground=[("selected", _contrast_fg(hexval))],
        )
    else:
        style.map("Notes.Treeview", background=[("selected", theme.BG_HOVER)], foreground=[])


def _mark_selected_row(tree, item_id, color=None):
    """Show which row is selected: bold text, plus repointing the native
    selection highlight (see _apply_selected_color) to that row's own
    color so selecting it never changes its appearance."""
    for iid in tree.get_children():
        tags = list(tree.item(iid, "tags"))
        if "selrow" in tags:
            tags.remove("selrow")
            tree.item(iid, tags=tags)
    if item_id and tree.exists(item_id):
        tags = list(tree.item(item_id, "tags"))
        if "selrow" not in tags:
            tags.append("selrow")
            tree.item(item_id, tags=tags)
    _apply_selected_color(color)


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
def build(parent, root):
    _configure_treeview_style()
    _ensure_dir()
    meta = _load_meta()
    board_layout = _load_board_layout()  # list of {"id","filename","x","y"}
    board_items = {}   # sticky_id -> {"item_id","frame","title_lbl","body_lbl","filename"}
    drag_state = {}     # in-progress list->board drag

    state = {
        "current_file": None,  # filename of the loaded note, or None = new/unsaved
        "current_color": DEFAULT_COLOR,
        "dirty": False,
        "loading": False,      # True while we're populating fields programmatically
        "items": [],            # notes currently shown in the listbox, in order
        "view": "list",         # "list" (browsing) or "editor" (creating/editing)
        "sort_key": "date",      # "name" or "date" -- which column header is active
        "sort_reverse": True,   # newest-first by default, matching the old behavior
        "name_ratio": 0.5,       # Name/Date column split; updated when the user drags
        "dragging_col": False,   # True while a column-border drag is in progress
    }

    container = theme.Frame(parent)

    # ---- left: search + list ------------------------------------------------
    # Packed dynamically by show_list()/show_editor() below: full width when
    # you're just browsing, a fixed 280px rail once a note is open.
    left = theme.Panel(container, width=280)
    left.pack_propagate(False)

    theme.Label(left, text="Notes", bold=True, size=12).pack(anchor="w", padx=12, pady=(12, 6))

    search_var = tk.StringVar()
    theme.Entry(left, textvariable=search_var).pack(fill="x", padx=12, pady=(0, 4))
    theme.Label(left, text="Search names, dates (e.g. 2026-09) and note text", muted=True, size=8).pack(
        anchor="w", padx=12, pady=(0, 8)
    )

    theme.Button(left, "+ New Note", kind="primary", command=lambda: new_note()).pack(
        fill="x", padx=12, pady=(0, 8)
    )
    theme.Button(left, "\U0001F4CC Cork Board", command=lambda: goto_board()).pack(
        fill="x", padx=12, pady=(0, 8)
    )

    theme.Button(left, "Import .txt…", command=lambda: import_clicked()).pack(fill="x", padx=12, pady=(0, 8))
    left_status = theme.StatusLine(left)
    list_frame = theme.Frame(left)
    left_status.pack(fill="x", padx=12, pady=(0, 6))
    list_confirm = theme.ConfirmBar(left, confirm_text="Delete", cancel_text="Keep")
    list_frame.pack(fill="both", expand=True, padx=12, pady=(0, 6))
    send_row = theme.Frame(left)
    send_row.pack(fill="x", padx=12, pady=(0, 12))
    scrollbar = tk.Scrollbar(list_frame)
    scrollbar.pack(side="right", fill="y")
    tree = ttk.Treeview(
        list_frame, columns=("name", "date"), show="headings",
        selectmode="browse", style="Notes.Treeview",
    )
    MIN_NAME_W, MIN_DATE_W = 60, 80
    tree.column("name", width=150, minwidth=MIN_NAME_W, anchor="w", stretch=False)
    tree.column("date", width=150, minwidth=MIN_DATE_W, anchor="w", stretch=False)
    tree.pack(side="left", fill="both", expand=True)
    tree.config(yscrollcommand=scrollbar.set)
    scrollbar.config(command=tree.yview)

    # Name/Date always fill whatever width is available, split according to
    # state["name_ratio"] (0.5 = half and half). Dragging the column border
    # still works -- ttk's native drag runs as normal -- but on release we
    # snap the pair back to exactly fill the available width at whatever
    # ratio the user dragged to, so "Date" can never get pushed off-screen.
    # The same ratio re-applies automatically whenever the view resizes
    # (window resize, or switching between the full-width list and the
    # narrower 280px editor rail), so the split always looks the same.
    def _avail_width():
        w = tree.winfo_width()
        if w <= 1:
            w = left.winfo_width() or 280
        return max(w, MIN_NAME_W + MIN_DATE_W)

    def _apply_ratio(ratio=None):
        if ratio is None:
            ratio = state["name_ratio"]
        avail = _avail_width()
        name_w = int(avail * ratio)
        name_w = max(MIN_NAME_W, min(name_w, avail - MIN_DATE_W))
        date_w = avail - name_w
        tree.column("name", width=name_w)
        tree.column("date", width=date_w)

    def _on_tree_configure(_event=None):
        if not state.get("dragging_col"):
            _apply_ratio()

    def _on_tree_press(event):
        state["dragging_col"] = tree.identify_region(event.x, event.y) == "separator"

    def _on_tree_release(_event=None):
        if state.get("dragging_col"):
            avail = _avail_width()
            ratio = tree.column("name", "width") / avail if avail else 0.5
            state["name_ratio"] = ratio
            state["dragging_col"] = False
            _apply_ratio(ratio)

    tree.bind("<Configure>", _on_tree_configure)
    tree.bind("<Button-1>", _on_tree_press, add="+")
    tree.bind("<ButtonRelease-1>", _on_tree_release, add="+")

    # ---- drag a row out of the list onto the cork board --------------------
    # Only active while the board is showing (that's the only place with a
    # drop target). A small floating "ghost" label follows the cursor so it
    # reads as picking the note up and carrying it, then dropping it creates
    # a pinned copy on the board -- the original stays in the list untouched.
    DRAG_THRESHOLD = 6

    def row_drag_start(event):
        drag_state.clear()
        if state["view"] != "board":
            return
        region = tree.identify_region(event.x, event.y)
        if region not in ("cell", "tree"):
            return
        row_id = tree.identify_row(event.y)
        if not row_id:
            return
        drag_state["filename"] = row_id
        drag_state["start_x"] = event.x_root
        drag_state["start_y"] = event.y_root
        drag_state["dragging"] = False

    def row_drag_motion(event):
        if state["view"] != "board" or not drag_state.get("filename"):
            return
        if not drag_state["dragging"]:
            dx = abs(event.x_root - drag_state["start_x"])
            dy = abs(event.y_root - drag_state["start_y"])
            if dx < DRAG_THRESHOLD and dy < DRAG_THRESHOLD:
                return
            entry = next(
                (e for e in state["items"] if e["filename"] == drag_state["filename"]), None
            )
            if entry is None:
                drag_state.clear()
                return
            drag_state["dragging"] = True
            drag_state["entry"] = entry
            ghost = tk.Toplevel(root)
            ghost.overrideredirect(True)
            try:
                ghost.attributes("-topmost", True)
                ghost.attributes("-alpha", 0.85)
            except Exception:
                pass
            tk.Label(
                ghost, text=entry["name"], bg=entry["color"], fg=_contrast_fg(entry["color"]),
                font=(theme.FONT_FAMILY, 10, "bold"), padx=10, pady=8,
            ).pack()
            drag_state["ghost"] = ghost
        ghost = drag_state.get("ghost")
        if ghost is not None:
            ghost.geometry(f"+{event.x_root + 12}+{event.y_root + 12}")

    def row_drag_end(event):
        was_dragging = drag_state.get("dragging")
        ghost = drag_state.pop("ghost", None)
        if ghost is not None:
            ghost.destroy()
        entry = drag_state.get("entry")
        drag_state.clear()
        if not was_dragging or not entry:
            return
        target = root.winfo_containing(event.x_root, event.y_root)
        w = target
        over_board = False
        while w is not None:
            if w is board_canvas:
                over_board = True
                break
            w = getattr(w, "master", None)
        if not over_board:
            return
        cx = event.x_root - board_canvas.winfo_rootx()
        cy = event.y_root - board_canvas.winfo_rooty()
        add_sticky(entry["filename"], entry["name"], entry["color"], cx, cy)

    tree.bind("<ButtonPress-1>", row_drag_start, add="+")
    tree.bind("<B1-Motion>", row_drag_motion, add="+")
    tree.bind("<ButtonRelease-1>", row_drag_end, add="+")

    def sort_by(col):
        if state["sort_key"] == col:
            state["sort_reverse"] = not state["sort_reverse"]
        else:
            state["sort_key"] = col
            state["sort_reverse"] = False
        refresh_list(state["current_file"])

    def _update_headings():
        arrow = " \u25bc" if state["sort_reverse"] else " \u25b2"
        tree.heading(
            "name", text="Name" + (arrow if state["sort_key"] == "name" else ""),
            command=lambda: sort_by("name"),
        )
        tree.heading(
            "date", text="Date" + (arrow if state["sort_key"] == "date" else ""),
            command=lambda: sort_by("date"),
        )

    _update_headings()

    # ---- right: editor (only visible while creating/editing a note) -----
    right = theme.Frame(container)

    top_bar = theme.Frame(right)
    top_bar.pack(fill="x", pady=(0, 10))
    theme.Button(top_bar, "\u2190 Back to notes", command=lambda: go_back()).pack(side="left")

    parked = []
    recent = theme.Button(left, "Resume draft", command=lambda: resume_draft())

    name_row = theme.Frame(right)
    name_row.pack(fill="x")
    theme.Label(name_row, text="Name:", bold=True).pack(side="left")
    name_var = tk.StringVar()
    name_entry = theme.Entry(name_row, textvariable=name_var, font=(theme.FONT_FAMILY, 11))
    name_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))

    color_row = theme.Frame(right)
    color_row.pack(fill="x", pady=(10, 4))
    theme.Label(color_row, text="Color:", bold=True).pack(side="left")

    swatch_buttons = {}

    def set_color(hexval, mark_dirty=True):
        state["current_color"] = hexval
        for c, btn in swatch_buttons.items():
            selected = c.lower() == hexval.lower()
            btn.config(highlightbackground=theme.INFO if selected else theme.BORDER)
        text_widget.config(bg=hexval, fg=_contrast_fg(hexval), insertbackground=_contrast_fg(hexval))
        if mark_dirty and not state["loading"]:
            flag_dirty()
            real_edit()

    def pick_custom_color():
        _rgb, hexval = colorchooser.askcolor(color=state["current_color"], title="Pick note color")
        if hexval:
            set_color(hexval)

    for _label, hexval in PALETTE:
        b = tk.Button(
            color_row, bg=hexval, activebackground=hexval, width=2, height=1,
            bd=0, relief="flat", highlightthickness=2, highlightbackground=theme.BORDER,
            cursor="hand2", command=lambda h=hexval: set_color(h),
        )
        b.pack(side="left", padx=3)
        swatch_buttons[hexval] = b
    theme.Button(color_row, "Custom…", command=pick_custom_color).pack(side="left", padx=(8, 0))

    text_widget = theme.Text(right, wrap="word", font=(theme.FONT_FAMILY, 11), undo=True, autoseparators=False)
    text_widget.pack(fill="both", expand=True, pady=(10, 8))

    def _notes_text_context_menu(event):
        def _selected_or_all():
            try:
                return text_widget.get("sel.first", "sel.last")
            except tk.TclError:
                return text_widget.get("1.0", "end-1c")

        def do_copy():
            content = _selected_or_all()
            if not content:
                return
            text_widget.clipboard_clear()
            text_widget.clipboard_append(content)
            try:
                text_widget.update()
            except Exception:
                pass

        def do_paste():
            try:
                clip = text_widget.clipboard_get()
            except tk.TclError:
                return
            try:
                text_widget.delete("sel.first", "sel.last")
            except tk.TclError:
                pass
            text_widget.insert("insert", clip)
            real_edit()

        def do_delete():
            try:
                text_widget.delete("sel.first", "sel.last")
            except tk.TclError:
                text_widget.delete("1.0", "end")
            real_edit()

        menu = tk.Menu(
            text_widget, tearoff=0,
            bg=theme.BG_RAISED, fg=theme.FG,
            activebackground=theme.SELECT_BG, activeforeground=theme.FG,
        )
        menu.add_command(label="Copy", command=do_copy)
        menu.add_command(label="Paste", command=do_paste)
        menu.add_command(label="Delete", command=do_delete)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    text_widget.bind("<Button-3>", _notes_text_context_menu)

    status_var = tk.StringVar(value="")
    bottom_row = theme.Frame(right)
    # Packed from the bottom and ahead of the text box, so when the window gets
    # smaller the text box shrinks and Save / Delete stay visible.
    bottom_row.pack(side="bottom", fill="x", before=text_widget)

    def save_and_close():
        if save_note():
            show_list()
            refresh_list(state["current_file"])

    theme.Button(bottom_row, "Save", kind="primary", command=lambda: save_and_close()).pack(side="left")
    theme.Button(bottom_row, "Delete", kind="danger", command=lambda: delete_note()).pack(
        side="left", padx=(8, 0)
    )

    def step(event_name):
        flush_draft()
        try:
            text_widget.event_generate(event_name)
        except tk.TclError:
            pass  # nothing left to undo or redo

    def clear_text():  # one Undo step; nothing on disk changes until you Save
        flush_draft()
        text_widget.edit_separator()
        text_widget.delete("1.0", "end")
        text_widget.edit_separator()

    theme.Button(bottom_row, "Clear", command=clear_text).pack(side="left", padx=(8, 0))
    for label, name in (("Undo", "<<Undo>>"), ("Redo", "<<Redo>>")):
        theme.Button(bottom_row, label, command=lambda e=name: step(e)).pack(side="left", padx=(8, 0))
    status_label = theme.Label(bottom_row, textvariable=status_var, muted=True)
    status_label.pack(side="left", padx=(12, 0))
    theme.Label(bottom_row, text=NOTES_DIR, muted=True, size=8).pack(side="right")

    def set_status(text, kind="muted"):
        colors = {
            "muted": theme.FG_MUTED, "info": theme.INFO,
            "success": theme.ACCENT, "warning": theme.DANGER, "error": theme.DANGER,
        }
        status_var.set(text)
        status_label.config(fg=colors.get(kind, theme.FG_MUTED))

    # ---- cork board (only visible in board view) ---------------------------
    board_frame = theme.Frame(container)

    board_top = theme.Frame(board_frame)
    board_top.pack(fill="x", pady=(0, 10))
    theme.Button(board_top, "\u2190 Back to notes", command=lambda: go_back_from_board()).pack(
        side="left"
    )
    theme.Label(
        board_top,
        text="Drag a note from the list onto the board to pin it. Right-click a pin to edit or remove it.",
        muted=True, size=9,
    ).pack(side="left", padx=(12, 0))
    board_status = theme.StatusLine(board_top)
    board_status.pack(side="left", padx=(12, 0))

    board_canvas = tk.Canvas(board_frame, bg=CORK_BASE, highlightthickness=0, bd=0)
    board_canvas.pack(fill="both", expand=True)

    def draw_cork_texture():
        board_canvas.delete("texture")
        w, h = board_canvas.winfo_width(), board_canvas.winfo_height()
        if w < 2 or h < 2:
            return
        step = 34
        for gx in range(0, w, step):
            for gy in range(0, h, step):
                seed = (gx * 928371 + gy * 12923 + 7) & 0xFF
                jx = (seed % 9) - 4
                jy = ((seed // 9) % 9) - 4
                shade = 0.82 + ((seed % 6) * 0.025)
                color = _shade_color(CORK_BASE, shade)
                r = 1 + (seed % 2)
                board_canvas.create_oval(
                    gx + jx - r, gy + jy - r, gx + jx + r, gy + jy + r,
                    fill=color, outline="", tags=("texture",),
                )
        board_canvas.tag_lower("texture")

    board_canvas.bind("<Configure>", lambda _e: draw_cork_texture())

    def update_sticky_pos(sticky_id, x, y):
        for rec in board_layout:
            if rec["id"] == sticky_id:
                rec["x"], rec["y"] = x, y
                break
        _save_board_layout(board_layout)

    def remove_sticky(sticky_id):
        info = board_items.pop(sticky_id, None)
        if info is not None:
            board_canvas.delete(info["item_id"])
        board_layout[:] = [rec for rec in board_layout if rec["id"] != sticky_id]
        _save_board_layout(board_layout)

    def edit_from_sticky(filename):
        entries = gather_notes()
        entry = next((e for e in entries if e["filename"] == filename), None)
        if entry is None:
            board_status.warning("That note no longer exists.")
            return
        def _open():
            load_note_into_editor(entry)
            show_editor()
        switch_note(_open)

    def make_sticky_widget(filename, name, color, x, y, sticky_id, content=""):
        frame = tk.Frame(
            board_canvas, bg=color, bd=0, highlightthickness=1,
            highlightbackground=_shade_color(color, 0.7),
            width=STICKY_W, height=STICKY_H,
        )
        frame.pack_propagate(False)
        fg = _contrast_fg(color)
        title_lbl = tk.Label(
            frame, text=name, bg=color, fg=fg, font=(theme.FONT_FAMILY, 10, "bold"),
            anchor="nw", justify="left", wraplength=STICKY_W - 16,
        )
        title_lbl.pack(fill="x", padx=8, pady=(8, 2))
        body_lbl = tk.Label(
            frame, text=_preview_text(content), bg=color, fg=fg,
            font=(theme.FONT_FAMILY, 9), anchor="nw", justify="left",
            wraplength=STICKY_W - 16,
        )
        body_lbl.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        item_id = board_canvas.create_window(x, y, window=frame, anchor="nw", tags=("sticky",))
        board_items[sticky_id] = {
            "item_id": item_id, "frame": frame, "title_lbl": title_lbl,
            "body_lbl": body_lbl, "filename": filename,
        }

        drag = {}

        def on_press(event):
            drag["x"], drag["y"] = event.x_root, event.y_root
            board_canvas.tag_raise(item_id)

        def on_motion(event):
            dx, dy = event.x_root - drag["x"], event.y_root - drag["y"]
            drag["x"], drag["y"] = event.x_root, event.y_root
            cx, cy = board_canvas.coords(item_id)
            board_canvas.coords(item_id, cx + dx, cy + dy)

        def on_release(_event):
            cx, cy = board_canvas.coords(item_id)
            update_sticky_pos(sticky_id, cx, cy)

        def show_context_menu(event):
            menu = tk.Menu(
                board_canvas, tearoff=0, bg=theme.BG_RAISED, fg=theme.FG,
                activebackground=theme.SELECT_BG, activeforeground=theme.FG,
            )
            menu.add_command(
                label="Edit", command=lambda: edit_from_sticky(board_items[sticky_id]["filename"])
            )
            menu.add_command(label="Remove from board", command=lambda: remove_sticky(sticky_id))
            menu.tk_popup(event.x_root, event.y_root)

        for w in (frame, title_lbl, body_lbl):
            w.bind("<ButtonPress-1>", on_press)
            w.bind("<B1-Motion>", on_motion)
            w.bind("<ButtonRelease-1>", on_release)
            w.bind("<Button-3>", show_context_menu)

        return item_id

    def add_sticky(filename, name, color, x, y):
        sticky_id = f"s{int(datetime.datetime.now().timestamp() * 1000)}"
        x = max(4, int(x - STICKY_W / 2))
        y = max(4, int(y - 20))
        try:
            with open(os.path.join(NOTES_DIR, filename), "r", encoding="utf-8") as f:
                content = f.read()
        except Exception:
            content = ""
        board_layout.append({"id": sticky_id, "filename": filename, "x": x, "y": y})
        make_sticky_widget(filename, name, color, x, y, sticky_id, content)
        _save_board_layout(board_layout)

    def rename_stickies(old_filename, new_filename, new_name):
        changed = False
        for rec in board_layout:
            if rec["filename"] == old_filename:
                rec["filename"] = new_filename
                changed = True
        for info in board_items.values():
            if info["filename"] == old_filename:
                info["filename"] = new_filename
                info["title_lbl"].config(text=new_name)
        if changed:
            _save_board_layout(board_layout)

    def refresh_sticky_content(filename, content):
        preview = _preview_text(content)
        for info in board_items.values():
            if info["filename"] == filename:
                info["body_lbl"].config(text=preview)

    def refresh_sticky_style(filename, color):
        fg = _contrast_fg(color)
        for info in board_items.values():
            if info["filename"] == filename:
                info["frame"].config(bg=color, highlightbackground=_shade_color(color, 0.7))
                info["title_lbl"].config(bg=color, fg=fg)
                info["body_lbl"].config(bg=color, fg=fg)

    def prune_stickies_for(filename):
        to_remove = [rec["id"] for rec in board_layout if rec["filename"] == filename]
        if not to_remove:
            return
        for sticky_id in to_remove:
            info = board_items.pop(sticky_id, None)
            if info is not None:
                board_canvas.delete(info["item_id"])
        board_layout[:] = [rec for rec in board_layout if rec["id"] not in to_remove]
        _save_board_layout(board_layout)

    def render_board_stickies():
        _ensure_dir()
        valid = []
        for rec in list(board_layout):
            filename = rec["filename"]
            path = os.path.join(NOTES_DIR, filename)
            if not os.path.isfile(path):
                continue
            info = meta.get(filename, {})
            color = info.get("color", DEFAULT_COLOR)
            name = filename[:-4] if filename.lower().endswith(".txt") else filename
            try:
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
            except Exception:
                content = ""
            make_sticky_widget(filename, name, color, rec["x"], rec["y"], rec["id"], content)
            valid.append(rec)
        if len(valid) != len(board_layout):
            board_layout[:] = valid
            _save_board_layout(board_layout)

    # ---- dirty tracking -------------------------------------------------
    def flag_dirty(*_):
        if not state["loading"]:
            state["dirty"] = True
            set_status("Unsaved changes", "warning")

    def on_text_modified(_event=None):
        if text_widget.edit_modified():
            flag_dirty()
            text_widget.edit_modified(False)

    text_widget.bind("<<Modified>>", on_text_modified)
    name_var.trace_add("write", lambda *_: flag_dirty())

    # ---- draft: an unsaved note comes back next time. Only a real edit (key, paste, cut,
    # color click) writes it; Undo, Redo, Open, New and Clear never do.
    draft_state = {"pending": False, "after": None}

    def write_draft():
        draft_state["after"] = None
        if not draft_state["pending"]:
            return
        draft_state["pending"] = False
        try:
            os.makedirs(DRAFT_DIR, exist_ok=True)
            tmp = DRAFT_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"parked": parked, "file": state["current_file"], "name": name_var.get(),
                           "color": state["current_color"], "text": text_widget.get("1.0", "end-1c")}, fh)
            os.replace(tmp, DRAFT_PATH)
        except OSError as exc:
            draft_state["pending"] = True
            set_status(f"Could not keep the draft: {exc}", "error")

    def real_edit(_event=None):
        draft_state["pending"] = True
        if draft_state["after"] is None:
            draft_state["after"] = root.after(600, write_draft)

    def flush_draft():  # save a real edit that is still waiting BEFORE Clear/Undo/Redo changes the text
        if draft_state["pending"]:
            if draft_state["after"] is not None:
                root.after_cancel(draft_state["after"])
            write_draft()

    def drop_draft():
        draft_state["pending"] = False
        try:
            if parked:
                filename, name, color, text = parked[-1]
                tmp = DRAFT_PATH + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(dict(file=filename, name=name, color=color, text=text, parked=parked[:-1]), fh)
                os.replace(tmp, DRAFT_PATH)
            else:
                os.remove(DRAFT_PATH)
        except OSError:
            pass

    def typed(event):
        ctrl = bool(event.state & 0x4)
        if event.keysym in _NO_EDIT_KEYS or (ctrl and event.keysym.lower() not in ("v", "x")):
            return
        if event.keysym in ("space", "Return") and event.widget is text_widget:
            text_widget.edit_separator()
        real_edit()

    text_widget.bind("<KeyRelease>", typed, add="+")
    name_entry.bind("<KeyRelease>", typed, add="+")
    text_widget.bind("<<Paste>>", lambda e: root.after(1, real_edit), add="+")
    text_widget.bind("<<Cut>>", lambda e: root.after(1, real_edit), add="+")

    # ---- listing / search -------------------------------------------------
    def gather_notes():
        _ensure_dir()
        try:
            files = [f for f in os.listdir(NOTES_DIR) if f.lower().endswith(".txt")]
        except Exception:
            files = []
        changed = False
        entries = []
        for fname in files:
            path = os.path.join(NOTES_DIR, fname)
            info = meta.get(fname)
            if info is None:
                # A .txt file that showed up without going through this tool
                # (e.g. added by hand) -- register it with sensible defaults.
                try:
                    created = os.path.getctime(path)
                    modified = os.path.getmtime(path)
                except Exception:
                    created = modified = datetime.datetime.now().timestamp()
                info = {"color": DEFAULT_COLOR, "created": created, "modified": modified}
                meta[fname] = info
                changed = True
            entries.append(
                {
                    "filename": fname,
                    "name": fname[:-4],
                    "color": info.get("color", DEFAULT_COLOR),
                    "created": info.get("created", 0),
                    "modified": info.get("modified", 0),
                }
            )
        for fname in list(meta.keys()):
            if fname not in files:
                del meta[fname]
                changed = True
        if changed:
            _save_meta(meta)
        entries.sort(key=lambda e: e["modified"], reverse=True)
        return entries

    text_cache = {}   # filename -> (mtime, lowercased text) so searching doesn't re-read every note

    pending_bind = None

    def bind_selection():
        nonlocal pending_bind
        pending_bind = None
        if tree.winfo_exists():
            tree.bind("<<TreeviewSelect>>", on_select)

    def refresh_list(select_filename=None):
        nonlocal pending_bind
        query = search_var.get().strip().lower()
        entries = gather_notes()
        if query:
            def _body(e):
                path = os.path.join(NOTES_DIR, e["filename"])
                try:
                    mt = os.path.getmtime(path)
                    hit = text_cache.get(e["filename"])
                    if hit and hit[0] == mt:
                        return hit[1]
                    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                        body = fh.read(300_000).lower()
                    text_cache[e["filename"]] = (mt, body)
                    return body
                except OSError:
                    return ""

            entries = [
                e
                for e in entries
                if query in " ".join(
                    [e["name"].lower(), _fmt(e["created"]).lower(), _fmt(e["modified"]).lower()]
                ) or query in _body(e)
            ]
        key_fn = (
            (lambda e: e["name"].lower())
            if state["sort_key"] == "name"
            else (lambda e: e["modified"])
        )
        entries.sort(key=key_fn, reverse=state["sort_reverse"])
        state["items"] = entries
        _update_headings()
        # Rebuilding the rows (and re-selecting one of them) can queue extra
        # <<TreeviewSelect>> events of its own -- e.g. deleting a selected
        # row queues one, then re-selecting queues another. Unbind while we
        # rebuild and only reattach once the event queue is fully drained,
        # so none of that spuriously re-triggers on_select and reopens the
        # editor. A real click, which happens later, is unaffected.
        tree.unbind("<<TreeviewSelect>>")
        tree.delete(*tree.get_children())
        tree.tag_configure("selrow", font=(theme.FONT_FAMILY, 12, "bold"))
        for e in entries:
            tag = "c" + e["color"].lstrip("#").lower()
            tree.tag_configure(tag, background=e["color"], foreground=_contrast_fg(e["color"]))
            tree.insert(
                "", "end", iid=e["filename"],
                values=(e["name"], _fmt(e["modified"])), tags=(tag,),
            )
        if select_filename and tree.exists(select_filename):
            tree.selection_set(select_filename)
            tree.see(select_filename)
            sel_entry = next((e for e in entries if e["filename"] == select_filename), None)
            _mark_selected_row(tree, select_filename, sel_entry["color"] if sel_entry else None)
        else:
            _mark_selected_row(tree, None)
        if pending_bind is not None:
            root.after_cancel(pending_bind)
        pending_bind = root.after_idle(bind_selection)

    search_var.trace_add("write", lambda *_: refresh_list(state["current_file"]))

    # ---- editor state transitions -----------------------------------------
    def clear_editor(new_color=DEFAULT_COLOR):
        state["loading"] = True
        state["current_file"] = None
        name_var.set("")
        text_widget.delete("1.0", "end")
        text_widget.edit_reset()
        set_color(new_color, mark_dirty=False)
        text_widget.edit_modified(False)
        state["dirty"] = False
        set_status("")
        state["loading"] = False

    def load_note_into_editor(entry):
        for i, draft in enumerate(parked):
            if draft[0] == entry["filename"]:
                parked.append(parked.pop(i))
                resume_draft()
                return
        path = os.path.join(NOTES_DIR, entry["filename"])
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            set_status(f"Couldn't open note: {e}", "error")
            return
        state["loading"] = True
        state["current_file"] = entry["filename"]
        name_var.set(entry["name"])
        text_widget.delete("1.0", "end")
        text_widget.insert("1.0", content)
        text_widget.edit_reset()  # undo must not empty a just-opened note
        set_color(entry["color"], mark_dirty=False)
        text_widget.edit_modified(False)
        state["dirty"] = False
        set_status(f"Created {_fmt(entry['created'])}   ·   Edited {_fmt(entry['modified'])}", "muted")
        state["loading"] = False

    def switch_note(on_ok, on_cancel=None):
        # Keep unsaved notes available in this session without overwriting a saved note.
        if state["dirty"]:
            flush_draft()
            if draft_state["pending"]:
                if on_cancel:
                    on_cancel()
                return
            parked.append((state["current_file"], name_var.get(), state["current_color"],
                           text_widget.get("1.0", "end-1c")))
            state["dirty"] = False
            recent.config(text=f"Resume draft ({len(parked)})")
            recent.pack(fill="x", padx=12, pady=(0, 6), before=list_frame)
        on_ok()

    def resume_draft():
        if not parked:
            return
        if state["dirty"]:
            switch_note(lambda: None)
            if state["dirty"]:
                return
            filename, name, color, text = parked.pop(-2)
        else:
            filename, name, color, text = parked.pop()
        if not parked:
            recent.pack_forget()
        else:
            recent.config(text=f"Resume draft ({len(parked)})")
        clear_editor(color)
        state["loading"] = True
        state["current_file"] = filename if filename in meta else None
        name_var.set(name)
        text_widget.insert("1.0", text)
        text_widget.edit_reset()
        text_widget.edit_modified(False)
        state.update(loading=False, dirty=True)
        show_editor()
        refresh_list(state["current_file"])
        set_status("Draft restored. Save to keep it.", "info")

    # ---- view switching (list <-> editor) ----------------------------------
    def show_list():
        state["view"] = "list"
        right.pack_forget()
        board_frame.pack_forget()
        left.pack_forget()
        left.pack(side="left", fill="both", expand=True)

    def show_editor():
        state["view"] = "editor"
        right.pack_forget()
        board_frame.pack_forget()
        left.pack_forget()
        left.pack(side="left", fill="y")
        right.pack(side="left", fill="both", expand=True, padx=16, pady=12)

    def show_board():
        state["view"] = "board"
        right.pack_forget()
        board_frame.pack_forget()
        left.pack_forget()
        left.pack(side="left", fill="y")
        board_frame.pack(side="left", fill="both", expand=True, padx=16, pady=12)
        refresh_list(state["current_file"])

    def go_back():
        switch_note(
            lambda: (show_list(), refresh_list(state["current_file"])),
        )

    def go_back_from_board():
        show_list()
        refresh_list(state["current_file"])

    def goto_board():
        if state["view"] == "editor":
            switch_note(
                show_board,
                on_cancel=lambda: refresh_list(state["current_file"]),
            )
            return
        show_board()

    def new_note():
        def proceed():
            clear_editor()
            show_editor()
            refresh_list(None)
            name_entry.focus_set()
        switch_note(
            proceed,
            on_cancel=lambda: refresh_list(state["current_file"]),
        )

    def on_select(_event=None):
        sel = tree.selection()
        sel_filename = sel[0] if sel else None
        sel_entry = next((e for e in state["items"] if e["filename"] == sel_filename), None)
        _mark_selected_row(tree, sel_filename, sel_entry["color"] if sel_entry else None)
        if state["view"] == "board":
            # On the board, a click on the list just highlights the row so
            # you know what you're about to drag -- it doesn't jump you into
            # the editor and away from the board.
            return
        if not sel:
            return
        filename = sel[0]
        entry = next((e for e in state["items"] if e["filename"] == filename), None)
        if entry is None:
            return
        if entry["filename"] == state["current_file"] and state["view"] == "editor":
            return
        switch_note(
            lambda: (load_note_into_editor(entry), show_editor()),
            on_cancel=lambda: refresh_list(state["current_file"]),
        )

    tree.bind("<<TreeviewSelect>>", on_select)

    def save_note():
        raw_name = name_var.get().strip()
        if not raw_name:
            set_status("Please give the note a name before saving.", "warning")
            return False
        base_name = _sanitize_filename(raw_name)
        content = text_widget.get("1.0", "end-1c")
        old_filename = state["current_file"]
        new_filename = _unique_filename(base_name, meta, skip=old_filename)

        now = datetime.datetime.now().timestamp()
        created = now
        if old_filename and old_filename in meta:
            created = meta[old_filename].get("created", now)

        try:
            _ensure_dir()
            with open(os.path.join(NOTES_DIR, new_filename), "w", encoding="utf-8") as f:
                f.write(content)
            if old_filename and old_filename != new_filename:
                old_path = os.path.join(NOTES_DIR, old_filename)
                if os.path.isfile(old_path):
                    os.remove(old_path)
                meta.pop(old_filename, None)
        except Exception as e:
            set_status(f"Couldn't save note: {e}", "error")
            return False

        meta[new_filename] = {"color": state["current_color"], "created": created, "modified": now}
        _save_meta(meta)

        if old_filename and old_filename != new_filename:
            rename_stickies(old_filename, new_filename, raw_name)
        refresh_sticky_content(new_filename, content)
        refresh_sticky_style(new_filename, state["current_color"])

        state["current_file"] = new_filename
        state["dirty"] = False
        drop_draft()
        text_widget.edit_modified(False)
        set_status(f"Saved   ·   {_fmt(now)}", "success")
        refresh_list(new_filename)
        return True

    def delete_note_row(filename, return_to_list=False):
        """Deleting can't be undone, so ask first."""
        list_confirm.ask(
            f"Delete \u201c{os.path.splitext(filename)[0]}\u201d? This can't be undone.",
            on_yes=lambda: _do_delete_note_row(filename, return_to_list),
            confirm_text="Delete", cancel_text="Keep",
            pack_kw=dict(fill="x", padx=12, pady=(0, 8), before=list_frame),
        )

    def _do_delete_note_row(filename, return_to_list=False):
        """Delete a note by filename -- used by the editor's Delete button
        (return_to_list=True, always lands back on the list) and by the
        right-click 'Delete' menu on any row (only leaves the current view
        if that row happened to be the note currently open in the editor)."""
        path = os.path.join(NOTES_DIR, filename)
        try:
            if os.path.isfile(path):
                os.remove(path)
        except Exception as e:
            set_status(f"Couldn't delete note: {e}", "error")
            return
        meta.pop(filename, None)
        _save_meta(meta)
        prune_stickies_for(filename)
        was_current = state["current_file"] == filename
        if was_current:
            clear_editor()
            drop_draft()
        if return_to_list or (was_current and state["view"] == "editor"):
            show_list()
        refresh_list(state["current_file"])

    def delete_note():
        if not state["current_file"]:
            def discard():
                clear_editor()
                drop_draft()
                show_list()
                refresh_list(None)

            if state["dirty"]:
                list_confirm.ask("Throw away this unsaved note? This can't be undone.", on_yes=discard,
                                 confirm_text="Throw away", cancel_text="Keep",
                                 pack_kw=dict(fill="x", padx=12, pady=(0, 8), before=list_frame))
            else:
                discard()
            return
        delete_note_row(state["current_file"], return_to_list=True)

    # ---- right-click a row in the list for Edit / Delete, from either the
    # full list view or the cork board's rail -------------------------------
    def show_row_context_menu(event):
        row_id = tree.identify_row(event.y)
        if not row_id:
            return
        menu = tk.Menu(
            tree, tearoff=0, bg=theme.BG_RAISED, fg=theme.FG,
            activebackground=theme.SELECT_BG, activeforeground=theme.FG,
        )
        menu.add_command(label="Edit", command=lambda: edit_from_sticky(row_id))
        menu.add_command(label="Delete", command=lambda: delete_note_row(row_id))
        menu.tk_popup(event.x_root, event.y_root)

    tree.bind("<Button-3>", show_row_context_menu)

    def notify(text, kind="info"):
        getattr(left_status, kind)(text)

    def read_text_file(path):
        """(text, None), or (None, reason). Import, drag and drop and Send to all use this check."""
        if not os.path.isfile(path):
            return None, "that file does not exist"
        if os.path.splitext(path)[1].lower() != ".txt":
            return None, "only .txt files can become notes"
        try:
            if os.path.getsize(path) > MAX_IMPORT_BYTES:
                return None, "that file is too big for a note"
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError as exc:
            return None, f"it could not be read ({exc})"
        if b"\x00" in raw:
            return None, "it is not plain text"
        try:
            return raw.decode("utf-8-sig"), None
        except UnicodeDecodeError:
            return None, "it is not readable text (not UTF-8)"

    def import_text_files(paths):
        """Each .txt file becomes a new note named after the file. The original is never touched."""
        made, problems = [], []
        for path in paths:
            content, why = read_text_file(path)
            if why:
                problems.append(f"{os.path.basename(path)}: {why}")
                continue
            try:
                _ensure_dir()
                name = _unique_filename(_sanitize_filename(os.path.splitext(os.path.basename(path))[0]), meta)
                with open(os.path.join(NOTES_DIR, name), "w", encoding="utf-8") as fh:
                    fh.write(content)
                now = datetime.datetime.now().timestamp()
                meta[name] = {"color": DEFAULT_COLOR, "created": now, "modified": now}
                made.append(name)
            except OSError as e:
                problems.append(f"{os.path.basename(path)}: {e}")
        if made:
            _save_meta(meta)
            refresh_list(state["current_file"])
            msg = f"Made {len(made)} new note(s): " + ", ".join(os.path.splitext(n)[0] for n in made)
            notify(msg + (" Skipped: " + "; ".join(problems) if problems else ""), "warning" if problems else "success")
        elif problems:
            notify("Could not use: " + "; ".join(problems), "warning")

    def import_clicked():
        paths = filedialog.askopenfilenames(title="Import text files as notes",
                                            filetypes=[("Text files", "*.txt")])
        if paths:
            import_text_files(list(paths))

    def notes_to_send():
        """A copy of what you are looking at; no need to Save first."""
        if state["view"] == "editor":
            name, content = name_var.get().strip() or "Untitled", text_widget.get("1.0", "end-1c")
        else:
            sel = tree.selection()
            if not sel:
                notify("Select a note first, or open one.", "warning")
                return []
            content, why = read_text_file(os.path.join(NOTES_DIR, sel[0]))
            if why:
                notify(f"Could not send it: {why}.", "warning")
                return []
            name = os.path.splitext(sel[0])[0]
        safe = _sanitize_filename(name)
        if not safe.lower().endswith(".txt"):
            safe += ".txt"
        try:
            os.makedirs(SEND_DIR, exist_ok=True)
            path = os.path.join(SEND_DIR, safe)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
        except OSError as exc:
            notify(f"Could not get it ready to send: {exc}", "error")
            return []
        return [path]

    aio_djinn.send_button(send_row, notes_to_send, text="Send to…").pack(fill="x")

    def dropped(paths):
        found, _ = theme.expand_drop(list(paths), exts=(".txt",), recursive=False)
        wrong = [p for p in paths if not os.path.isdir(p) and os.path.splitext(p)[1].lower() != ".txt"]
        import_text_files(found + wrong)  # wrong ones are refused with a reason

    theme.enable_drop(root, [container], dropped)
    container.import_text_files = import_text_files

    clear_editor()
    show_list()
    refresh_list()
    render_board_stickies()

    # bring back an unsaved note from last time
    try:
        with open(DRAFT_PATH, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        state["loading"] = True
        for item in saved.get("parked", []):
            if (isinstance(item, list) and len(item) == 4 and
                    (item[0] is None or isinstance(item[0], str)) and all(isinstance(x, str) for x in item[1:])):
                parked.append(tuple(item))
        if parked:
            recent.config(text=f"Resume draft ({len(parked)})")
            recent.pack(fill="x", padx=12, pady=(0, 6), before=list_frame)
        fname = saved.get("file")
        state["current_file"] = fname if fname in meta and os.path.isfile(os.path.join(NOTES_DIR, fname)) else None
        name_var.set(str(saved.get("name", "")))
        text_widget.insert("1.0", str(saved.get("text", "")))
        text_widget.edit_reset()
        set_color(str(saved.get("color", DEFAULT_COLOR)), mark_dirty=False)
        text_widget.edit_modified(False)
        state["loading"] = False
        state["dirty"] = True
        set_status("Your unsaved note is back", "warning")
        show_editor()
        refresh_list(state["current_file"])
    except (OSError, ValueError):
        state["loading"] = False

    def stop():  # leaving the app: keep a pending edit, remove the temporary Send copies
        if pending_bind is not None:
            root.after_cancel(pending_bind)
        if draft_state["after"] is not None:
            try:
                root.after_cancel(draft_state["after"])
            except Exception:
                pass
        write_draft()
        try:
            for f in os.listdir(SEND_DIR):
                os.remove(os.path.join(SEND_DIR, f))
        except OSError:
            pass

    return container, stop


def receive(page, paths):
    page.import_text_files(paths)
