"""
Torrent Client: qBittorrent-style torrent manager, running natively inside
the hub (converted from a standalone PyQt5 app to tkinter + libtorrent).

The libtorrent session is a module-level singleton so downloads/seeding
keep running in the background even if you switch to a different tool --
it only stops if the whole hub app is closed.

No popup windows anywhere in this tool: the "Add Torrents" review and the
"Remove torrent(s)" confirmation are both inline panels within the same
view, not separate Toplevel windows.
"""

import os
import json
import shutil
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, ttk

import libtorrent as lt

from aio_filedialog import folder_var
import theme
import aio_djinn
from aio_paths import FILES_ROOT

HOME = FILES_ROOT / "Torrent Client"
LOG_DIR = str(HOME / "Logs")
OLD_STATE = str(FILES_ROOT / "Torrent_app" / "Logs" / "torrents_state.json")
OPENED = os.path.join(LOG_DIR, "opened.json")
# Send to offers only these, matching "makes" in info.json
SEND_TYPES = tuple(".torrent .mp4 .mkv .avi .mov .webm .mp3 .flac .wav .jpg .png .gif .webp .pdf .txt .zip".split())
STATE_FILE = os.path.join(LOG_DIR, "torrents_state.json")
DEFAULT_SAVE_PATH = str(HOME / "Downloads")

CHECKED = "\u2611"
UNCHECKED = "\u2610"
FOLDER_ICON = "\U0001f4c1"
FILE_ICON = "\U0001f4c4"

# ---------------------------------------------------------------------------
# Module-level singleton: the libtorrent session and torrent handles persist
# for as long as the hub app is running, independent of whether this tool's
# UI is currently on screen.
# ---------------------------------------------------------------------------
_APP_STATE = {"ses": None, "handles": [], "loaded": False}


def _opened():
    try:
        with open(OPENED, encoding="utf-8") as f:
            return set(json.load(f))
    except (OSError, ValueError):
        return set()


def _key(path):
    return os.path.normcase(os.path.realpath(path))


def _check_torrent(path):
    """None if this really is a .torrent file, else why not in plain words."""
    name = os.path.basename(path)
    if not path.lower().endswith(".torrent"):
        return f"{name} is not a .torrent file."
    try:
        lt.torrent_info(path)
    except Exception:
        return f"{name} could not be read as a torrent."
    return None


def _watch_removed(root):
    """Stop all transfers if the app is deleted."""
    if os.path.exists(__file__):
        root.after(2000, _watch_removed, root)
    elif _APP_STATE["ses"] is not None:
        _APP_STATE["ses"].pause()
        _APP_STATE.update(ses=None, handles=[], loaded=False)


def _pause(handle):
    """A pause that stays: otherwise libtorrent's queue starts it again by itself."""
    handle.unset_flags(lt.torrent_flags.auto_managed)
    handle.pause()


def _get_session():
    if _APP_STATE["ses"] is None:
        os.makedirs(LOG_DIR, exist_ok=True)
        ses = lt.session()
        settings = ses.get_settings()
        settings["listen_interfaces"] = "0.0.0.0:6881"
        ses.apply_settings(settings)
        _APP_STATE["ses"] = ses
    return _APP_STATE["ses"]


def _save_state():
    handles = _APP_STATE["handles"]
    state_data = []
    for handle in handles:
        if not handle.is_valid():
            continue
        status = handle.status()
        torrent_info_path = ""
        magnet = "" if status.has_metadata else lt.make_magnet_uri(handle)
        if status.has_metadata:
            try:
                ti = handle.torrent_file()
                gen = lt.create_torrent(ti)
                entry = gen.generate()
                torrent_filename = f"{str(handle.info_hash())}.torrent"
                torrent_info_path = os.path.join(LOG_DIR, torrent_filename)
                with open(torrent_info_path, "wb") as f:
                    f.write(lt.bencode(entry))
            except Exception:
                pass
        state_data.append({
            "save_path": handle.save_path(),
            "torrent_file": torrent_info_path,
            "magnet": magnet,
            "paused": status.paused,
        })
    state_data += _APP_STATE.get("kept", [])
    if not state_data and not os.path.exists(STATE_FILE):
        return   # never used: write nothing
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(STATE_FILE, "w") as f:
            json.dump(state_data, f, indent=4)
    except Exception:
        pass


def _load_state():
    if _APP_STATE["loaded"]:
        return
    _APP_STATE["loaded"] = True
    source = STATE_FILE if os.path.exists(STATE_FILE) else OLD_STATE   # old one is only read
    if not os.path.exists(source):
        return
    try:
        with open(source, "r") as f:
            state_data = json.load(f)
    except Exception:
        return

    ses = _get_session()
    for item in state_data:
        save_path = item.get("save_path")
        torrent_file_path = item.get("torrent_file")
        is_paused = item.get("paused", False)
        if item.get("magnet"):
            try:
                at = lt.parse_magnet_uri(item["magnet"])
                at.save_path = save_path
                handle = ses.add_torrent(at)
                if is_paused:
                    _pause(handle)
                _APP_STATE["handles"].append(handle)
            except Exception:
                pass
        elif torrent_file_path and os.path.exists(torrent_file_path):
            try:
                info = lt.torrent_info(torrent_file_path)
                at = lt.add_torrent_params()
                at.ti = info
                at.save_path = save_path
                handle = ses.add_torrent(at)
                if is_paused:
                    _pause(handle)
                else:
                    handle.resume()
                _APP_STATE["handles"].append(handle)
            except Exception:
                _APP_STATE.setdefault("kept", []).append(item)


def _configure_treeview_style():
    style = ttk.Style()
    style.configure(
        "Torrent.Treeview",
        background=theme.BG_PANEL, fieldbackground=theme.BG_PANEL, foreground=theme.FG,
        rowheight=24, borderwidth=0,
    )
    style.map("Torrent.Treeview", background=[("selected", theme.SELECT_BG)])
    style.configure(
        "Torrent.Treeview.Heading",
        background=theme.BG_RAISED, foreground=theme.FG, relief="flat",
    )
    style.configure(
        "Group.TLabelframe",
        background=theme.BG, bordercolor=theme.BORDER, relief="solid",
    )
    style.configure(
        "Group.TLabelframe.Label",
        background=theme.BG, foreground=theme.FG, font=(theme.FONT_FAMILY, 10, "bold"),
    )


def _fmt_size(num_bytes):
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024 * 1024):.2f} GiB"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MiB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.2f} KiB"
    return f"{num_bytes} B"


def build(parent, root):
    old = getattr(root, "_torrent_app", None)
    if old is not None and old is not _APP_STATE and old["ses"] is not None:
        old["ses"].pause()
        old.update(ses=None, handles=[])
    root._torrent_app = _APP_STATE
    _configure_treeview_style()
    ses = _get_session()
    _load_state()

    container = theme.Frame(parent)
    state = {
        "alive": True,
        "pending_by_id": {},     # pid -> entry dict
        "pending_order": [],     # ordered list of pids
        "pending_seq": 0,
        "viewing_pid": None,     # which pending entry's files are shown on the right
        "pending_remove_rows": [],  # rows queued for the inline remove-confirm bar
        "categories": ["", "Movies", "TV", "Music", "Software", "Games", "Other"],
        "main_drag_anchor": None,
        "pending_drag_anchor": None,
    }

    def _enable_drag_select(tv, anchor_key):
        """Click-and-drag rubber-band-style multi-select for a Treeview.

        ttk.Treeview's built-in 'extended' selectmode only gives you
        Ctrl/Shift+Click -- plain click-drag (like Explorer) does nothing.
        This adds that, while leaving Ctrl/Shift+Click behavior untouched.
        """

        def on_press(event):
            row = tv.identify_row(event.y)
            if not row:
                state[anchor_key] = None
                return
            # Shift or Control held -> let the native binding handle it.
            if event.state & 0x0005:
                state[anchor_key] = None
                return
            tv.selection_set(row)
            tv.focus(row)
            state[anchor_key] = row

        def on_drag(event):
            anchor = state.get(anchor_key)
            if not anchor or not tv.exists(anchor):
                return
            row = tv.identify_row(event.y)
            if not row:
                return
            children = tv.get_children()
            try:
                i1 = children.index(anchor)
                i2 = children.index(row)
            except ValueError:
                return
            lo, hi = sorted((i1, i2))
            tv.selection_set(children[lo:hi + 1])
            tv.focus(row)
            return "break"

        def on_release(_event):
            state[anchor_key] = None

        tv.bind("<ButtonPress-1>", on_press, add="+")
        tv.bind("<B1-Motion>", on_drag, add="+")
        tv.bind("<ButtonRelease-1>", on_release, add="+")

    # ==================================================================
    # VIEW 1: Main torrent list
    # ==================================================================
    main_view = theme.Frame(container)

    theme.Title(main_view, "Torrent Client", size=13).pack(anchor="w", padx=12, pady=(10, 2))
    theme.Label(
        main_view,
        text="Paste magnet link(s) or open .torrent files to start downloading.",
        muted=True,
    ).pack(anchor="w", padx=12, pady=(0, 8))

    toolbar = theme.Frame(main_view)
    toolbar.pack(fill="x", padx=12, pady=(0, 4))

    theme.Button(toolbar, "\u25b6 Start", command=lambda: start_selected()).pack(side="left", padx=(0, 4))
    theme.Button(toolbar, "\u23f8 Pause", command=lambda: pause_selected()).pack(side="left", padx=(0, 4))
    theme.Button(toolbar, "Stop", command=lambda: stop_all(), kind="danger").pack(side="left", padx=(0, 10))

    magnet_var = tk.StringVar()
    magnet_entry = theme.Entry(toolbar, textvariable=magnet_var)
    magnet_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

    theme.Button(toolbar, "Add Magnet(s)", command=lambda: add_magnet_input(), kind="info").pack(side="left", padx=2)
    theme.Button(toolbar, "Open", command=lambda: open_torrent_files()).pack(side="left", padx=2)
    theme.Button(toolbar, "Open folder", command=lambda: open_torrent_folder()).pack(side="left", padx=2)
    theme.Button(toolbar, "Clear finished", command=lambda: clear_finished()).pack(side="left", padx=2)
    aio_djinn.send_button(toolbar, lambda: finished_files()).pack(side="left", padx=2)

    table_frame = theme.Frame(main_view)
    table_frame.pack(fill="both", expand=True, padx=12, pady=(4, 4))

    columns = ("name", "size", "progress", "status", "speed")
    tree = ttk.Treeview(
        table_frame, columns=columns, show="headings", selectmode="extended", style="Torrent.Treeview",
    )
    tree.heading("name", text="Name")
    tree.heading("size", text="Size")
    tree.heading("progress", text="Progress")
    tree.heading("status", text="Status")
    tree.heading("speed", text="Download Speed")
    tree.column("name", width=320, anchor="w")
    tree.column("size", width=90, anchor="center")
    tree.column("progress", width=80, anchor="center")
    tree.column("status", width=120, anchor="center")
    tree.column("speed", width=120, anchor="center")

    tree.tag_configure("done", foreground=theme.ACCENT)
    tree.tag_configure("paused", foreground=theme.DANGER)
    tree.tag_configure("normal", foreground=theme.FG)

    vscroll = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=vscroll.set)
    tree.pack(side="left", fill="both", expand=True)
    vscroll.pack(side="right", fill="y")
    _enable_drag_select(tree, "main_drag_anchor")

    theme.Label(
        main_view, text="Tip: click + Ctrl/Shift-click to select multiple torrents for Start/Pause/Remove.",
        muted=True, size=9,
    ).pack(anchor="w", padx=12, pady=(0, 2))

    # ---- Inline remove-confirmation bar (replaces the old popup dialog) ----
    remove_bar = theme.Panel(main_view)
    remove_msg_var = tk.StringVar()
    remove_row = theme.Frame(remove_bar, bg=theme.BG_PANEL)
    remove_row.pack(fill="x", padx=12, pady=(10, 4))
    theme.Label(remove_row, text="\u26a0\ufe0f", size=14, bg=theme.BG_PANEL).pack(side="left", padx=(0, 8))
    theme.Label(remove_row, textvariable=remove_msg_var, bg=theme.BG_PANEL, wraplength=520, justify="left").pack(
        side="left", fill="x", expand=True,
    )
    delete_files_var = tk.BooleanVar(value=False)
    theme.Checkbutton(
        remove_bar, text="Also remove the content files", variable=delete_files_var, bg=theme.BG_PANEL,
    ).pack(anchor="w", padx=42, pady=(0, 6))
    remove_btn_row = theme.Frame(remove_bar, bg=theme.BG_PANEL)
    remove_btn_row.pack(fill="x", padx=12, pady=(0, 10))
    theme.Button(remove_btn_row, "Cancel", command=lambda: _hide_remove_bar()).pack(side="right", padx=(6, 0))
    theme.Button(remove_btn_row, "Remove", command=lambda: _confirm_remove(), kind="danger").pack(side="right")

    status_label = theme.Label(main_view, text="", anchor="w", muted=True)
    status_label.pack(fill="x", padx=12, pady=(0, 2))
    notice = theme.StatusLine(main_view)
    notice.pack(fill="x", padx=12, pady=(0, 10))

    def _show_remove_bar(rows, message):
        state["pending_remove_rows"] = rows
        remove_msg_var.set(message)
        delete_files_var.set(False)
        remove_bar.pack(fill="x", padx=12, pady=(0, 8), before=status_label)

    def _hide_remove_bar():
        state["pending_remove_rows"] = []
        remove_bar.pack_forget()

    def _confirm_remove():
        rows = sorted(state["pending_remove_rows"], reverse=True)
        delete_files = delete_files_var.get()
        _hide_remove_bar()
        if not rows:
            return
        handles = _APP_STATE["handles"]
        for r in rows:
            if not (0 <= r < len(handles)):
                continue
            handle = handles[r]
            status = handle.status()
            save_path = handle.save_path()

            if status.has_metadata:
                try:
                    torrent_path = os.path.join(LOG_DIR, f"{str(handle.info_hash())}.torrent")
                    if os.path.exists(torrent_path):
                        os.remove(torrent_path)
                except Exception:
                    pass

            ses.remove_torrent(handle, lt.options_t.delete_files if delete_files else 0)
            handles.pop(r)

        refresh_table()
        _save_state()

    clear_bar = theme.ConfirmBar(main_view, confirm_text="Clear")

    def clear_finished():
        done = [h for h in _APP_STATE["handles"] if h.status().progress >= 1.0]
        if not done:
            notice.warning("Nothing finished to clear.")
            return

        def go():
            _hide_remove_bar()
            for h in done:
                if h in _APP_STATE["handles"]:
                    _APP_STATE["handles"].remove(h)
                    ses.remove_torrent(h)
            refresh_table()
            _save_state()

        clear_bar.ask("Clear finished torrents from the list? Files are kept.", on_yes=go,
                      pack_kw=dict(fill="x", padx=12, pady=(0, 6), before=status_label))

    # Drag & drop onto the main view (magnet text or .torrent file paths)
    def _register_dnd():
        # Whole view (table included) accepts .torrent files and magnet text.
        theme.enable_drop(root, [main_view], _on_drop, highlight=main_view, text=True)

    def _on_drop(paths):
        added_any = False
        for p in paths:
            if os.path.isfile(p):
                _queue_torrent_file(p)
                added_any = True
            elif p.startswith("magnet:"):
                _queue_magnet(p)
                added_any = True
        if added_any:
            _show_add_view()
            _refresh_pending_list()

    _register_dnd()

    # ==================================================================
    # VIEW 2: "Add Torrents" review -- batch, multi-select, no popups
    # ==================================================================
    add_view = theme.Frame(container)

    theme.Title(add_view, "Add Torrents", size=13).pack(anchor="w", padx=12, pady=(10, 2))
    theme.Label(
        add_view,
        text="Ctrl/Shift-click to highlight several, then Add Selected / Remove Selected.",
        muted=True,
    ).pack(anchor="w", padx=12, pady=(0, 6))
    add_notice = theme.StatusLine(add_view)
    add_notice.pack(fill="x", padx=12, pady=(0, 6))

    add_body = theme.Frame(add_view)
    add_body.pack(fill="both", expand=True, padx=12, pady=(0, 10))

    # ---- Top: pending list (multi-select) ----
    pending_frame = theme.Frame(add_body)
    pending_frame.pack(fill="x", pady=(0, 8))

    pending_tree = ttk.Treeview(
        pending_frame, columns=("type", "status"), show="tree headings",
        selectmode="extended", style="Torrent.Treeview", height=6,
    )
    pending_tree.heading("#0", text="Name")
    pending_tree.heading("type", text="Type")
    pending_tree.heading("status", text="Status")
    pending_tree.column("#0", width=380, anchor="w")
    pending_tree.column("type", width=80, anchor="center")
    pending_tree.column("status", width=160, anchor="center")
    pending_vscroll = ttk.Scrollbar(pending_frame, orient="vertical", command=pending_tree.yview)
    pending_tree.configure(yscrollcommand=pending_vscroll.set)
    pending_tree.pack(side="left", fill="x", expand=True)
    pending_vscroll.pack(side="right", fill="y")
    _enable_drag_select(pending_tree, "pending_drag_anchor")

    pending_btn_row = theme.Frame(add_body)
    pending_btn_row.pack(fill="x", pady=(0, 10))
    theme.Button(pending_btn_row, "Remove Selected", command=lambda: remove_selected_pending(), kind="danger").pack(
        side="left", padx=(0, 6),
    )
    theme.Button(pending_btn_row, "Cancel All", command=lambda: cancel_all_pending()).pack(side="left")
    theme.Button(pending_btn_row, "Stop", command=lambda: stop_all(), kind="danger").pack(side="left", padx=6)
    theme.Button(pending_btn_row, "Add All", command=lambda: add_all_pending(), kind="info").pack(side="right")
    theme.Button(pending_btn_row, "Add Selected", command=lambda: add_selected_pending(), kind="primary").pack(
        side="right", padx=(0, 6),
    )

    # ---- Bottom: shared settings (left) + per-item file tree (right) ----
    add_lower = theme.Frame(add_body)
    add_lower.pack(fill="both", expand=True)

    left_panel = theme.Frame(add_lower, width=300)
    left_panel.pack(side="left", fill="y", padx=(0, 10))
    left_panel.pack_propagate(False)

    save_group = theme.Card(left_panel)
    theme.SectionLabel(save_group, "Save at (applies to added torrents)", bg=theme.BG_CARD).pack(anchor="w", padx=8, pady=(6, 0))
    save_group.pack(fill="x", pady=(0, 10))
    save_path_row = theme.Frame(save_group, bg=theme.BG)
    save_path_row.pack(fill="x", padx=8, pady=8)
    add_save_path_var = folder_var(DEFAULT_SAVE_PATH)
    theme.Entry(save_path_row, textvariable=add_save_path_var).pack(side="left", fill="x", expand=True, padx=(0, 6))

    def browse_add_save_path():
        d = filedialog.askdirectory(title="Select save directory", initialdir=add_save_path_var.get())
        if d:
            add_save_path_var.set(d)

    theme.Button(save_path_row, "Browse…", command=browse_add_save_path).pack(side="left")

    settings_group = theme.Card(left_panel)
    theme.SectionLabel(settings_group, "Torrent settings", bg=theme.BG_CARD).pack(anchor="w", padx=8, pady=(6, 0))
    settings_group.pack(fill="x", pady=(0, 10))

    cat_row = theme.Frame(settings_group, bg=theme.BG)
    cat_row.pack(fill="x", padx=8, pady=(8, 4))
    theme.Label(cat_row, text="Category:").pack(side="left", padx=(0, 6))
    category_var = tk.StringVar(value="")
    ttk.Combobox(cat_row, textvariable=category_var, values=state["categories"], style="TCombobox").pack(
        side="left", fill="x", expand=True,
    )

    start_var = tk.BooleanVar(value=True)
    theme.Checkbutton(settings_group, text="Start torrent(s) immediately", variable=start_var, bg=theme.BG).pack(
        anchor="w", padx=8, pady=2,
    )
    sequential_var = tk.BooleanVar(value=False)
    theme.Checkbutton(settings_group, text="Download in sequential order", variable=sequential_var, bg=theme.BG).pack(
        anchor="w", padx=8, pady=(2, 8),
    )

    info_group = theme.Card(left_panel)
    theme.SectionLabel(info_group, "Torrent information", bg=theme.BG_CARD).pack(anchor="w", padx=8, pady=(6, 0))
    info_group.pack(fill="x")
    info_size_lbl = theme.Label(info_group, text="Size: --", muted=True, size=9, bg=theme.BG)
    info_size_lbl.pack(anchor="w", padx=8, pady=(8, 2))
    info_hash_lbl = theme.Label(info_group, text="Info hash: --", muted=True, size=9, bg=theme.BG)
    info_hash_lbl.pack(anchor="w", padx=8, pady=2)
    info_comment_lbl = theme.Label(
        info_group, text="Comment: --", muted=True, size=9, bg=theme.BG, wraplength=270, justify="left",
    )
    info_comment_lbl.pack(anchor="w", padx=8, pady=(2, 8))

    right_panel = theme.Frame(add_lower)
    right_panel.pack(side="left", fill="both", expand=True)

    filter_row = theme.Frame(right_panel)
    filter_row.pack(fill="x", pady=(0, 6))
    theme.Button(filter_row, "Select All", command=lambda: toggle_all_files(True)).pack(side="left", padx=(0, 4))
    theme.Button(filter_row, "Select None", command=lambda: toggle_all_files(False)).pack(side="left", padx=(0, 10))
    theme.Label(filter_row, text="Files for the highlighted torrent above:", muted=True, size=9).pack(side="left")

    file_tree_frame = theme.Frame(right_panel)
    file_tree_frame.pack(fill="both", expand=True)

    file_tree = ttk.Treeview(
        file_tree_frame, columns=("size",), show="tree headings", style="Torrent.Treeview", selectmode="none",
    )
    file_tree.heading("#0", text="Name")
    file_tree.heading("size", text="Size")
    file_tree.column("#0", width=380, anchor="w")
    file_tree.column("size", width=100, anchor="e")
    file_tree_vscroll = ttk.Scrollbar(file_tree_frame, orient="vertical", command=file_tree.yview)
    file_tree.configure(yscrollcommand=file_tree_vscroll.set)
    file_tree.pack(side="left", fill="both", expand=True)
    file_tree_vscroll.pack(side="right", fill="y")

    main_view.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # Pending-list (batch add) logic
    # ------------------------------------------------------------------
    def _show_add_view():
        main_view.pack_forget()
        add_view.pack(fill="both", expand=True)

    def _show_main_view():
        add_view.pack_forget()
        main_view.pack(fill="both", expand=True)

    def _new_pid():
        state["pending_seq"] += 1
        return f"p{state['pending_seq']}"

    def _already(info_hash):
        if not ses.find_torrent(info_hash).is_valid():
            return False
        add_notice.warning("That torrent is already listed.")
        notice.warning("That torrent is already listed.")
        return True

    def _queue_magnet(magnet):
        try:
            at = lt.parse_magnet_uri(magnet)
        except Exception:
            add_notice.error("That magnet link is not valid.")
            notice.error("That magnet link is not valid.")
            return
        at.save_path = add_save_path_var.get() or DEFAULT_SAVE_PATH
        at.flags &= ~(lt.torrent_flags.auto_managed | lt.torrent_flags.paused)
        at.flags |= lt.torrent_flags.stop_when_ready
        if _already(at.info_hashes.get_best()):
            return
        at.storage_mode = lt.storage_mode_t.storage_mode_sparse
        try:
            handle = ses.add_torrent(at)
        except Exception as e:
            add_notice.error(f"Failed to add magnet: {e}")
            notice.error(f"Failed to add magnet: {e}")
            return
        pid = _new_pid()
        state["pending_by_id"][pid] = {
            "pid": pid, "type": "magnet", "handle": handle, "info": None, "file_checked": {},
        }
        state["pending_order"].append(pid)

    def _queue_torrent_file(path):
        problem = _check_torrent(path)
        if problem:
            add_notice.error(problem)
            notice.error(problem)
            return
        os.makedirs(LOG_DIR, exist_ok=True)
        opened = _opened() | {_key(path)}
        with open(OPENED, "w", encoding="utf-8") as f:
            json.dump(sorted(opened), f)
        try:
            info = lt.torrent_info(path)
            at = lt.add_torrent_params()
            at.ti = info
            at.flags &= ~lt.torrent_flags.auto_managed
            at.flags |= lt.torrent_flags.paused
            if _already(info.info_hashes().get_best()):
                return
            at.save_path = add_save_path_var.get() or DEFAULT_SAVE_PATH
            handle = ses.add_torrent(at)
        except Exception as e:
            add_notice.error(f"Could not read .torrent file: {e}")
            notice.error(f"Could not read .torrent file: {e}")
            return
        pid = _new_pid()
        state["pending_by_id"][pid] = {
            "pid": pid, "type": "file", "handle": handle, "info": info, "file_checked": {},
        }
        state["pending_order"].append(pid)

    def add_magnet_input():
        text = magnet_var.get().strip()
        if not text:
            return
        magnet_var.set("")
        lines = [ln.strip() for ln in text.replace(",", " ").split() if ln.strip()]
        added = False
        for line in lines:
            if line.startswith("magnet:"):
                _queue_magnet(line)
                added = True
        if added:
            _show_add_view()
            _refresh_pending_list()

    def open_torrent_folder():
        folder = filedialog.askdirectory(title="Folder of .torrent files")
        if folder:
            found = sorted(os.path.join(folder, n) for n in os.listdir(folder) if n.lower().endswith(".torrent"))
            if found:
                open_torrent_files(found)
            else:
                notice.warning("No .torrent files in that folder.")

    def open_torrent_files(filepaths=None):
        if filepaths is None:
            filepaths = filedialog.askopenfilenames(
                title="Open Torrent Files", filetypes=[("Torrent Files", "*.torrent")],
            )
        if not filepaths:
            return
        for path in filepaths:
            _queue_torrent_file(path)
        _show_add_view()
        _refresh_pending_list()

    def _pending_name(entry):
        if entry["info"] is not None:
            return entry["info"].name()
        status = entry["handle"].status()
        return status.name if status.has_metadata else "(fetching metadata...)"

    def _pending_status(entry):
        status = entry["handle"].status()
        return "Ready" if status.has_metadata else "Fetching metadata..."

    def _refresh_pending_list():
        selected = set(pending_tree.selection())
        pending_tree.delete(*pending_tree.get_children())
        for pid in state["pending_order"]:
            entry = state["pending_by_id"][pid]
            pending_tree.insert(
                "", "end", iid=pid,
                text=_pending_name(entry),
                values=("Magnet" if entry["type"] == "magnet" else "File", _pending_status(entry)),
            )
        for pid in selected:
            if pending_tree.exists(pid):
                pending_tree.selection_add(pid)
        if not state["pending_order"]:
            _show_main_view()

    def _clear_file_panel():
        file_tree.delete(*file_tree.get_children())
        info_size_lbl.config(text="Size: --")
        info_hash_lbl.config(text="Info hash: --")
        info_comment_lbl.config(text="Comment: --")

    def _build_file_tree_for_entry(entry):
        file_tree.delete(*file_tree.get_children())
        info = entry["info"]
        if info is None and entry["handle"].status().has_metadata:
            try:
                info = entry["handle"].torrent_file()
            except Exception:
                info = None

        info_hash_lbl.config(text=f"Info hash: {str(entry['handle'].info_hash())}")

        if info is None:
            info_size_lbl.config(text="Size: fetching metadata from swarm...")
            info_comment_lbl.config(text="Comment: --")
            file_tree.insert("", "end", text="Waiting for metadata...", values=("",))
            entry["iid_to_findex"] = {}
            entry["iid_to_folder_children"] = {}
            return

        info_size_lbl.config(text=f"Size: {_fmt_size(info.total_size())}")
        info_comment_lbl.config(text=f"Comment: {info.comment() or 'N/A'}")

        storage = info.files()
        for i in range(storage.num_files()):
            entry["file_checked"].setdefault(i, True)

        iid_to_findex = {}
        iid_to_folder_children = {}
        folder_iid_by_path = {}

        def _folder_findices(path_key):
            return iid_to_folder_children.setdefault(folder_iid_by_path[path_key], [])

        for i in range(storage.num_files()):
            full_path = storage.file_path(i)
            size_bytes = storage.file_size(i)
            parts = full_path.replace("\\", "/").split("/")

            parent_iid = ""
            path_key = ""
            chain_keys = []
            for part in parts[:-1]:
                path_key = f"{path_key}/{part}" if path_key else part
                chain_keys.append(path_key)
                if path_key not in folder_iid_by_path:
                    fiid = f"{entry['pid']}_f{len(folder_iid_by_path)}"
                    folder_iid_by_path[path_key] = fiid
                    file_tree.insert(parent_iid, "end", iid=fiid, text=f"{CHECKED} {FOLDER_ICON} {part}", values=("",), open=True)
                parent_iid = folder_iid_by_path[path_key]

            file_iid = f"{entry['pid']}_i{i}"
            box = CHECKED if entry["file_checked"][i] else UNCHECKED
            file_tree.insert(
                parent_iid, "end", iid=file_iid, text=f"{box} {FILE_ICON} {parts[-1]}",
                values=(_fmt_size(size_bytes),),
            )
            iid_to_findex[file_iid] = i
            for key in chain_keys:
                _folder_findices(key).append(i)

        # Repaint folder checkbox glyphs based on their children's checked state.
        for path_key, fiid in folder_iid_by_path.items():
            findices = iid_to_folder_children.get(fiid, [])
            all_checked = all(entry["file_checked"][i] for i in findices) if findices else True
            box = CHECKED if all_checked else UNCHECKED
            folder_name = path_key.split("/")[-1]
            file_tree.item(fiid, text=f"{box} {FOLDER_ICON} {folder_name}")

        entry["iid_to_findex"] = iid_to_findex
        entry["iid_to_folder_children"] = iid_to_folder_children

    def _on_pending_selection_changed(_event=None):
        selected = pending_tree.selection()
        if len(selected) == 1:
            pid = selected[0]
            state["viewing_pid"] = pid
            _build_file_tree_for_entry(state["pending_by_id"][pid])
        else:
            state["viewing_pid"] = None
            _clear_file_panel()
            if len(selected) > 1:
                info_size_lbl.config(text=f"{len(selected)} torrents selected")
                info_comment_lbl.config(text="File selection applies to one torrent at a time -- highlight a single row to pick files.")

    pending_tree.bind("<<TreeviewSelect>>", _on_pending_selection_changed)

    def _on_file_tree_click(event):
        pid = state["viewing_pid"]
        if pid is None:
            return
        entry = state["pending_by_id"].get(pid)
        if entry is None:
            return
        row_iid = file_tree.identify_row(event.y)
        if not row_iid:
            return
        if row_iid in entry.get("iid_to_findex", {}):
            idx = entry["iid_to_findex"][row_iid]
            entry["file_checked"][idx] = not entry["file_checked"][idx]
            _build_file_tree_for_entry(entry)
        elif row_iid in entry.get("iid_to_folder_children", {}):
            findices = entry["iid_to_folder_children"][row_iid]
            all_checked = all(entry["file_checked"][i] for i in findices) if findices else True
            new_state = not all_checked
            for i in findices:
                entry["file_checked"][i] = new_state
            _build_file_tree_for_entry(entry)

    file_tree.bind("<Button-1>", _on_file_tree_click)

    def toggle_all_files(checked):
        pid = state["viewing_pid"]
        if pid is None:
            return
        entry = state["pending_by_id"][pid]
        for idx in entry["file_checked"]:
            entry["file_checked"][idx] = checked
        _build_file_tree_for_entry(entry)

    def _finalize_entry(entry):
        handle = entry["handle"]
        try:
            has_meta = handle.status().has_metadata
        except Exception:
            has_meta = False

        if has_meta and entry["file_checked"]:
            try:
                max_index = max(entry["file_checked"].keys())
                priorities = [4] * (max_index + 1)
                for idx, checked in entry["file_checked"].items():
                    priorities[idx] = 4 if checked else 0
                handle.prioritize_files(priorities)
            except Exception:
                pass

        try:
            handle.set_sequential_download(bool(sequential_var.get()))
        except Exception:
            pass

        new_save_path = add_save_path_var.get() or DEFAULT_SAVE_PATH
        try:
            if new_save_path != handle.save_path():
                handle.move_storage(new_save_path)
        except Exception:
            pass

        handle.unset_flags(lt.torrent_flags.stop_when_ready)
        if start_var.get():
            handle.resume()
        else:
            _pause(handle)
        _APP_STATE["handles"].append(handle)

    def _remove_pending_pids(pids, finalize):
        for pid in pids:
            entry = state["pending_by_id"].pop(pid, None)
            if entry is None:
                continue
            if pid in state["pending_order"]:
                state["pending_order"].remove(pid)
            if finalize:
                _finalize_entry(entry)
            else:
                try:
                    ses.remove_torrent(entry["handle"])
                except Exception:
                    pass
            if pending_tree.exists(pid):
                pending_tree.delete(pid)
        if state["viewing_pid"] not in state["pending_by_id"]:
            state["viewing_pid"] = None
            _clear_file_panel()

    def add_selected_pending():
        pids = list(pending_tree.selection()) or list(state["pending_order"])
        _remove_pending_pids(pids, finalize=True)
        refresh_table()
        _save_state()
        _refresh_pending_list()

    def add_all_pending():
        _remove_pending_pids(list(state["pending_order"]), finalize=True)
        refresh_table()
        _save_state()
        _refresh_pending_list()

    def remove_selected_pending():
        pids = list(pending_tree.selection())
        if not pids:
            return
        _remove_pending_pids(pids, finalize=False)
        _refresh_pending_list()

    def cancel_all_pending():
        _remove_pending_pids(list(state["pending_order"]), finalize=False)
        _refresh_pending_list()

    # ------------------------------------------------------------------
    # Main-list helpers (Start/Pause/Force Start/Remove/Export/Open folder)
    # ------------------------------------------------------------------
    def selected_indices():
        return [int(iid) for iid in tree.selection()]

    def finished_files():
        """Fully downloaded files of the selected torrents (or of all torrents if none is selected)."""
        handles = _APP_STATE["handles"]
        rows = [r for r in selected_indices() if 0 <= r < len(handles)]
        found = []
        for h in ([handles[r] for r in rows] or handles):
            try:
                if not h.status().has_metadata:
                    continue
                storage, done = h.torrent_file().files(), h.file_progress()
                for i in range(storage.num_files()):
                    path = os.path.join(h.save_path(), storage.file_path(i))
                    if done[i] >= storage.file_size(i) and path.lower().endswith(SEND_TYPES) and os.path.isfile(path):
                        found.append(path)
            except Exception:
                continue
        return found

    def start_selected():
        rows = selected_indices()
        targets = [_APP_STATE["handles"][r] for r in rows if 0 <= r < len(_APP_STATE["handles"])] or _APP_STATE["handles"]
        for h in targets:
            h.resume()
        refresh_table()

    def pause_selected():
        rows = selected_indices()
        targets = [_APP_STATE["handles"][r] for r in rows if 0 <= r < len(_APP_STATE["handles"])] or _APP_STATE["handles"]
        for h in targets:
            _pause(h)
        refresh_table()

    def stop_all():
        """Stop every transfer at once. Downloaded files are kept."""
        cancel_all_pending()
        for h in _APP_STATE["handles"]:
            _pause(h)
        refresh_table()
        _save_state()
        _show_main_view()
        notice.success("Everything is stopped. Press Start to carry on.")

    def force_start_selected():
        rows = selected_indices()
        targets = [_APP_STATE["handles"][r] for r in rows if 0 <= r < len(_APP_STATE["handles"])]
        for h in targets:
            h.set_sequential_download(False)
            h.force_recheck()
            h.resume()
        refresh_table()

    def remove_selected():
        rows = selected_indices()
        if not rows:
            return
        handles = _APP_STATE["handles"]
        valid_rows = [r for r in rows if 0 <= r < len(handles)]
        if not valid_rows:
            return
        first_handle = handles[sorted(valid_rows)[0]]
        first_status = first_handle.status()
        display_name = first_status.name if first_status.has_metadata else "Torrent"
        if len(valid_rows) > 1:
            display_name = f"{display_name} and {len(valid_rows) - 1} other(s)"
        _show_remove_bar(valid_rows, f"Remove '{display_name}'? Deleted files can't be undone.")

    def export_selected(row):
        handles = _APP_STATE["handles"]
        if not (0 <= row < len(handles)):
            return
        handle = handles[row]
        if not handle.status().has_metadata:
            notice.warning("Metadata not yet available to export .torrent file.")
            return
        path = filedialog.asksaveasfilename(title="Export .torrent", defaultextension=".torrent",
                                             filetypes=[("Torrent Files", "*.torrent")])
        if not path:
            return
        if not path.lower().endswith(".torrent"):
            notice.error("The name must end in .torrent.")
            return
        if _key(path) in _opened() or _key(path).startswith(_key(LOG_DIR) + os.sep):
            notice.error("That would write over an original or the app's own file. Pick another name.")
            return
        try:
            ti = handle.torrent_file()
            generator = lt.create_torrent(ti)
            entry = generator.generate()
            with open(path, "wb") as f:
                f.write(lt.bencode(entry))
            notice.success("Torrent exported successfully.")
        except Exception as e:
            notice.error(f"Failed to export torrent: {e}")

    def open_destination_folder(row):
        handles = _APP_STATE["handles"]
        if not (0 <= row < len(handles)):
            return
        save_path = handles[row].save_path()
        try:
            if os.path.exists(save_path):
                if os.name == "nt":
                    os.startfile(save_path)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", save_path])
                else:
                    subprocess.Popen(["xdg-open", save_path])
            elif not os.path.exists(save_path):
                notice.warning("Destination folder does not exist.")
        except Exception as e:
            notice.error(str(e))

    def show_context_menu(event):
        row_iid = tree.identify_row(event.y)
        if not row_iid:
            return
        if row_iid not in tree.selection():
            tree.selection_set(row_iid)
        row = int(row_iid)

        menu = tk.Menu(
            container, tearoff=0, bg=theme.BG_RAISED, fg=theme.FG,
            activebackground=theme.INFO, activeforeground=theme.FG_ON_ACCENT,
        )
        menu.add_command(label="\u23e9 Force Start", command=force_start_selected)
        menu.add_separator()
        menu.add_command(label="\U0001f5d1 Remove...", command=remove_selected)
        menu.add_separator()
        menu.add_command(label="\U0001f4e6 Export .torrent...", command=lambda: export_selected(row))
        menu.add_command(label="\U0001f4c1 Open destination folder", command=lambda: open_destination_folder(row))
        menu.tk_popup(event.x_root, event.y_root)

    tree.bind("<Button-3>", show_context_menu)

    # ------------------------------------------------------------------
    # Table refresh / periodic update loop
    # ------------------------------------------------------------------
    def refresh_table():
        selected = set(tree.selection())
        tree.delete(*tree.get_children())
        handles = _APP_STATE["handles"]
        for i, handle in enumerate(handles):
            status = handle.status()
            name = status.name if status.has_metadata else "Downloading metadata..."
            size_mb = f"{status.total_wanted / (1024 * 1024):.1f} MB" if status.has_metadata else "Unknown"
            progress = f"{status.progress * 100:.1f}%"
            dl_speed = f"{status.download_rate / 1000:.1f} KB/s"

            if status.progress >= 1.0:
                state_str = "Completed" if status.paused else "Seeding"
                tag = "done"
            elif status.paused:
                state_str = "Paused"
                tag = "paused"
            elif not status.has_metadata:
                state_str = "Fetching Metadata..."
                tag = "normal"
            else:
                state_str = "Downloading"
                tag = "normal"

            iid = str(i)
            tree.insert("", "end", iid=iid, values=(name, size_mb, progress, state_str, dl_speed), tags=(tag,))
        for iid in selected:
            if tree.exists(iid):
                tree.selection_add(iid)
        status_label.config(text=f"{len(handles)} torrent(s).")

    def update_loop():
        if not state["alive"]:
            return
        refresh_table()

        # Refresh pending-list status text as magnet metadata arrives, and
        # repaint the file tree if it's currently showing the item that just
        # got its metadata in.
        if state["pending_order"]:
            need_pending_refresh = False
            for pid in state["pending_order"]:
                entry = state["pending_by_id"][pid]
                if entry["type"] == "magnet" and entry["handle"].status().has_metadata and not entry["file_checked"]:
                    need_pending_refresh = True
                    if state["viewing_pid"] == pid:
                        _build_file_tree_for_entry(entry)
            if need_pending_refresh:
                _refresh_pending_list()

        root.after(1000, update_loop)

    refresh_table()
    root.after(1000, update_loop)
    if not _APP_STATE.get("watching"):
        _APP_STATE["watching"] = True
        _watch_removed(root)

    def receive_files(paths):
        open_torrent_files(list(paths))

    container.load = receive_files

    def cleanup():
        state["alive"] = False
        cancel_all_pending()      # unreviewed items must not keep running
        _save_state()

    return container, cleanup


def receive(page, paths):
    page.load(paths)
