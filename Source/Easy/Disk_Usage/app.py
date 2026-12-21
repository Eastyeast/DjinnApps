"""Disk Usage: see what's eating your space.

Pick a folder (or drop one in), and the tool scans it in the background and
shows each item inside it sized and sorted, with a bar for its share of the
total. Double-click a folder to dive into it. Also lists the biggest files
found anywhere under the folder, and can open an item in your file manager.
Nothing is ever deleted from here -- it's a viewer.
"""

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk

import aio_djinn
import aio_paths
import theme
from aio_paths import FILES_ROOT, tool_dir

TOOL = "Disk Usage"
LAST = FILES_ROOT / TOOL / "last_folder.txt"
TOP_FILES = 100


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def _scan(root_path, cancel, progress):
    """Walk root_path. Returns (children, biggest_files, total).

    children: {name: [size, is_dir]} for the direct contents of root_path.
    """
    children = {}
    biggest = []          # (size, path), kept small
    total = 0
    files_seen = 0
    stack = []

    try:
        with os.scandir(root_path) as it:
            top = list(it)
    except OSError as exc:
        return children, biggest, total, str(exc)

    for entry in top:
        if cancel.is_set():
            break
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
        except OSError:
            continue
        if is_dir:
            children[entry.name] = [0, True]
            stack.append((entry.name, entry.path))
        else:
            try:
                size = entry.stat(follow_symlinks=False).st_size
            except OSError:
                size = 0
            children[entry.name] = [size, False]
            total += size
            files_seen += 1
            biggest.append((size, entry.path))

    for top_name, top_path in stack:
        sub_total = 0
        for dirpath, dirnames, filenames in os.walk(top_path, onerror=lambda e: None):
            if cancel.is_set():
                break
            # Don't follow symlinked folders (loops, and double counting).
            dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
            for fn in filenames:
                if cancel.is_set():
                    break
                fp = os.path.join(dirpath, fn)
                try:
                    size = os.lstat(fp).st_size
                except OSError:
                    continue
                sub_total += size
                files_seen += 1
                if len(biggest) < TOP_FILES * 4 or size > biggest[-1][0]:
                    biggest.append((size, fp))
                    if len(biggest) > TOP_FILES * 8:
                        biggest.sort(reverse=True)
                        del biggest[TOP_FILES * 2:]
            progress(files_seen, top_name)
        children[top_name][0] = sub_total
        total += sub_total

    biggest.sort(reverse=True)
    return children, biggest[:TOP_FILES], total, None


def build(parent, root):
    container = theme.Frame(parent)
    state = {
        "alive": True, "path": None, "scanning": False,
        "cancel": threading.Event(), "children": {}, "total": 0,
        "history": [], "biggest": [],
    }
    events = queue.Queue()

    theme.Label(
        container,
        text="Pick a folder to see what's using your space. Double-click a folder to dive in. "
             "Nothing here deletes anything.",
        muted=True, wraplength=900, justify="left",
    ).pack(anchor="w", padx=12, pady=(10, 4))

    top_row = theme.Frame(container)
    top_row.pack(fill="x", padx=12, pady=(0, 4))
    path_var = tk.StringVar()
    theme.Entry(top_row, textvariable=path_var).pack(side="left", fill="x", expand=True, padx=(0, 8))

    status = theme.StatusLine(container)
    status.pack(side="bottom", anchor="w", padx=12, pady=(0, 6))

    nb = theme.notebook(container)
    nb.pack(fill="both", expand=True, padx=12, pady=(4, 4))

    def make_tree(page, columns, widths):
        wrap = theme.Frame(page)
        wrap.pack(fill="both", expand=True)
        tv = ttk.Treeview(wrap, columns=columns, show="headings", selectmode="browse")
        for col, w in zip(columns, widths):
            tv.heading(col, text=col)
            tv.column(col, width=w, anchor="w" if col in ("Name", "Path") else "e", stretch=(col in ("Name", "Path")))
        sb = ttk.Scrollbar(wrap, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return tv

    page_items = theme.Frame(nb)
    page_files = theme.Frame(nb)
    nb.add(page_items, text="  Contents  ")
    nb.add(page_files, text="  Biggest files  ")
    items_tv = make_tree(page_items, ("Name", "Size", "Share", "Bar"), (380, 90, 70, 200))
    files_tv = make_tree(page_files, ("Path", "Size"), (700, 100))

    BAR_W = 20

    def bar(frac):
        n = int(round(frac * BAR_W))
        return "█" * n + "·" * (BAR_W - n)

    def render():
        items_tv.delete(*items_tv.get_children())
        total = state["total"] or 1
        rows = sorted(state["children"].items(), key=lambda kv: kv[1][0], reverse=True)
        for name, (size, is_dir) in rows:
            frac = size / total
            label = ("📁 " if is_dir else "   ") + name
            items_tv.insert("", "end", iid=name, values=(label, human(size), f"{frac * 100:.1f}%", bar(frac)))
        files_tv.delete(*files_tv.get_children())
        for i, (size, p) in enumerate(state["biggest"]):
            files_tv.insert("", "end", iid=str(i), values=(p, human(size)))

    def poll():
        if not state["alive"]:
            return
        try:
            while True:
                kind, payload = events.get_nowait()
                if kind == "progress":
                    n, where = payload
                    status.set(f"Scanning… {n:,} files so far (in {where})", "muted")
                elif kind == "done":
                    children, biggest, total, err = payload
                    state["scanning"] = False
                    state["children"], state["biggest"], state["total"] = children, biggest, total
                    scan_btn.config(state="normal")
                    cancel_btn.config(state="disabled")
                    render()
                    if not err and not state["cancel"].is_set():
                        aio_paths.checkpoint(TOOL, [state["path"], children, biggest, total])
                    if err:
                        status.error(f"Couldn't read that folder: {err}")
                    elif state["cancel"].is_set():
                        status.warning("Scan cancelled — figures below are partial.")
                    else:
                        status.success(f"{state['path']} — {human(total)} in total.")
        except queue.Empty:
            pass
        root.after(120, poll)

    def start_scan(path=None, push_history=True):
        if state["scanning"]:
            return
        path = (path or path_var.get()).strip().strip('"')
        if not path or not os.path.isdir(path):
            status.warning("Choose a folder that exists.")
            return
        path = os.path.normpath(path)
        if push_history and state["path"] and state["path"] != path:
            state["history"].append(state["path"])
        state["path"] = path
        path_var.set(path)
        try:
            tool_dir(TOOL)
            LAST.write_text(path, encoding="utf-8")
        except OSError:
            pass
        state["scanning"] = True
        state["cancel"].clear()
        scan_btn.config(state="disabled")
        cancel_btn.config(state="normal")
        status.set("Scanning…", "muted")
        last = [0.0]

        def progress(n, where):
            import time
            now = time.time()
            if now - last[0] > 0.2:
                last[0] = now
                events.put(("progress", (n, where)))

        def work():
            result = _scan(path, state["cancel"], progress)
            events.put(("done", result))

        threading.Thread(target=work, daemon=True).start()

    def browse():
        d = filedialog.askdirectory(title="Choose a folder to analyze", initialdir=state["path"] or os.path.expanduser("~"))
        if d:
            start_scan(d)

    def go_up():
        if state["path"]:
            parent_dir = os.path.dirname(state["path"])
            if parent_dir and parent_dir != state["path"]:
                start_scan(parent_dir, push_history=False)

    def go_back():
        if state["history"]:
            start_scan(state["history"].pop(), push_history=False)

    def dive(_event=None):
        sel = items_tv.selection()
        if not sel or state["scanning"]:
            return
        name = sel[0]
        if state["children"].get(name, [0, False])[1]:
            start_scan(os.path.join(state["path"], name))

    def selected_path():
        if nb.index(nb.select()) == 0:
            sel = items_tv.selection()
            return os.path.join(state["path"], sel[0]) if sel and state["path"] else None
        sel = files_tv.selection()
        return files_tv.item(sel[0], "values")[0] if sel else None

    def reveal():
        p = selected_path()
        if not p or not os.path.exists(p):
            status.warning("Select an item first.")
            return
        try:
            if sys.platform.startswith("win"):
                if os.path.isdir(p):
                    os.startfile(p)
                else:
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", p])
            else:
                subprocess.Popen(["xdg-open", p if os.path.isdir(p) else os.path.dirname(p)])
        except Exception as exc:
            status.error(f"Couldn't open it: {exc}")

    def export_report():
        if not state["path"]:
            status.warning("Scan a folder first.")
            return
        import time
        name = os.path.basename(state["path"].rstrip("\\/")) or "drive"
        out = filedialog.asksaveasfilename(
            title="Save report",
            initialdir=str(tool_dir(TOOL, "Reports")),
            initialfile=f"{name}_{time.strftime('%Y%m%d_%H%M%S')}.csv",
            defaultextension=".csv",
            filetypes=[("CSV file", "*.csv")],
        )
        if not out:
            return
        if not out.lower().endswith(".csv"):
            status.error("The name must end in .csv.")
            return
        try:
            write_report(out)
            status.success(f"Report saved: {out}")
        except OSError as exc:
            status.error(f"Couldn't save the report: {exc}")

    def write_report(out):
        import csv
        with open(out, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["name", "type", "bytes", "size"])
            for n, (size, is_dir) in sorted(state["children"].items(), key=lambda kv: kv[1][0], reverse=True):
                w.writerow([n, "folder" if is_dir else "file", size, human(size)])

    def report_to_send():  # a copy of what is on screen; no Save needed. One fixed name, reused.
        if not state["path"] or state["scanning"]:
            return []
        out = str(tool_dir(TOOL, "send") / "disk_usage.csv")
        try:
            write_report(out)
        except OSError as exc:
            status.error(f"Couldn't get it ready to send: {exc}")
            return []
        return [out]


    def do_clear():
        aio_paths.checkpoint(TOOL, None)
        LAST.unlink(missing_ok=True)
        state.update(path=None, children={}, biggest=[], total=0, history=[])
        path_var.set("")
        render()
        status.set("Cleared. Nothing was deleted.", "muted")

    def clear():  # only the results on screen go; nothing on disk is touched or deleted
        if state["scanning"]:
            status.warning("Press Stop first.")
            return
        do_clear()

    scan_btn = theme.Button(top_row, "Scan", kind="primary", command=lambda: start_scan())
    scan_btn.pack(side="left", padx=2)
    cancel_btn = theme.Button(top_row, "Stop", kind="danger", command=state["cancel"].set)
    cancel_btn.pack(side="left", padx=2)
    cancel_btn.config(state="disabled")
    theme.Button(top_row, "Browse…", command=browse).pack(side="left", padx=2)

    nav_row = theme.Frame(container)
    nav_row.pack(fill="x", padx=12, pady=(0, 2))
    theme.Button(nav_row, "◀ Back", command=go_back, size=9).pack(side="left", padx=2)
    theme.Button(nav_row, "▲ Up", command=go_up, size=9).pack(side="left", padx=2)
    theme.Button(nav_row, "Show in file manager", command=reveal, size=9).pack(side="left", padx=2)
    theme.Button(nav_row, "Export report (CSV)", command=export_report, size=9).pack(side="left", padx=2)

    theme.Button(nav_row, "Clear", command=clear, size=9).pack(side="left", padx=2)
    aio_djinn.send_button(nav_row, report_to_send).pack(side="left", padx=2)

    items_tv.bind("<Double-1>", dive)
    items_tv.bind("<Return>", dive)

    def on_drop(paths):
        for p in paths:
            if os.path.isdir(p):
                start_scan(p)
                return
            if os.path.isfile(p):
                start_scan(os.path.dirname(p))
                return

    theme.enable_drop(root, [container], on_drop, highlight=container)

    try:
        start = LAST.read_text(encoding="utf-8")
    except OSError:
        start = os.path.expanduser("~")
    path_var.set(start)
    status.set("Press Scan, or drop a folder here.", "muted")
    saved = aio_paths.recover(TOOL)
    if isinstance(saved, list) and len(saved) == 4:
        try:
            path, children, biggest, total = saved
            state.update(path=path, children=children, biggest=biggest, total=total)
            path_var.set(path)
            render()
            status.set("Previous scan. Scan again to refresh.", "muted")
        except Exception:
            do_clear()
    root.after(120, poll)

    def cleanup():
        state["alive"] = False
        state["cancel"].set()

    return container, cleanup
