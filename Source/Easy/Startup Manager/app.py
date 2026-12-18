"""Startup Manager: XDG autostart entries on Linux, the Startup switches on Windows.

Linux:   reads ~/.config/autostart and /etc/xdg/autostart. A change is written as a copy
         in ~/.config/autostart (the system copy is never edited).
Windows: lists the per-user Run key and flips the same On/Off flag that Task Manager's
         Startup tab uses (Explorer\\StartupApproved\\Run). Nothing is moved or deleted.

Every change is one Undo step. Undo and Redo are forgotten when the person leaves.
The app keeps no files of its own, so there is nothing to clean up.
"""
import os
import struct
import time
from pathlib import Path

import theme

WINDOWS = os.name == "nt"
USER_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart"
SYSTEM_DIR = Path("/etc/xdg/autostart")
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
FLAGS = ("Hidden", "X-GNOME-Autostart-enabled")


# ----------------------------------------------------------------------------
# Linux
# ----------------------------------------------------------------------------
def _text(path):
    """(text, newline) of a file, keeping bytes we can't decode so they are written back unchanged."""
    raw = path.read_bytes().decode("utf-8", errors="surrogateescape")
    return raw, ("\r\n" if "\r\n" in raw else "\n")


def _shown(text):
    """Text that is safe to put on screen (bytes that aren't valid text become a replacement mark)."""
    return text.encode("utf-8", errors="surrogateescape").decode("utf-8", errors="replace")


def _read(path):
    values, inside = {}, False
    for line in _text(path)[0].splitlines():
        if line.startswith("["):
            inside = line.strip() == "[Desktop Entry]"
        elif inside and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def _list_linux():
    """[(key, name, on, command)] - the key is the .desktop file name."""
    paths = {}
    for folder in (SYSTEM_DIR, USER_DIR):  # user files override system ones
        try:
            paths.update({p.name: p for p in folder.glob("*.desktop")})
        except OSError:
            pass
    items = []
    for key, path in paths.items():
        try:
            v = _read(path)
        except OSError:
            continue
        on = (v.get("Hidden", "").lower() != "true"
              and v.get("X-GNOME-Autostart-enabled", "").lower() != "false")
        items.append((key, _shown(v.get("Name", path.stem)), on, _shown(v.get("Exec", ""))))
    return items


def _snapshot_linux(key):
    """What the user's own copy looks like now: its bytes, or None if there is no copy yet."""
    try:
        return (USER_DIR / key).read_bytes()
    except FileNotFoundError:
        return None


def _restore_linux(key, snap):
    target = USER_DIR / key
    if snap is None:
        target.unlink(missing_ok=True)  # only ever a copy this app made
    else:
        USER_DIR.mkdir(parents=True, exist_ok=True)
        target.write_bytes(snap)


def _set_linux(key, on):
    source = USER_DIR / key
    if not source.is_file():
        source = SYSTEM_DIR / key
    text, newline = _text(source)
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("["):
            inside = line.strip() == "[Desktop Entry]"
            out.append(line)
            if inside:
                out += [f"Hidden={str(not on).lower()}",
                        f"X-GNOME-Autostart-enabled={str(on).lower()}"]
        elif not (inside and line.split("=")[0].strip() in FLAGS):
            out.append(line)
    USER_DIR.mkdir(parents=True, exist_ok=True)  # never edit the system copy
    (USER_DIR / key).write_bytes((newline.join(out) + newline).encode("utf-8", errors="surrogateescape"))


# ----------------------------------------------------------------------------
# Windows
# ----------------------------------------------------------------------------
def _approved_on(data):
    """Windows treats an even first byte (2, 6) as on and an odd one (3, 7) as off. No value = on."""
    return not (isinstance(data, (bytes, bytearray)) and data and data[0] & 1)


def _list_windows():
    """[(key, name, on, command)] - the key is the value's name in the Run key."""
    import winreg
    approved = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED) as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                name, data, _kind = winreg.EnumValue(key, i)
                approved[name.lower()] = data
    except FileNotFoundError:
        pass
    items = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                name, value, _kind = winreg.EnumValue(key, i)
                items.append((name, name, _approved_on(approved.get(name.lower())), str(value)))
    except FileNotFoundError:
        pass
    return items


def _snapshot_windows(key):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED) as handle:
            return bytes(winreg.QueryValueEx(handle, key)[0])
    except FileNotFoundError:
        return None


def _restore_windows(key, snap):
    import winreg
    if snap is None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED, 0, winreg.KEY_SET_VALUE) as handle:
                winreg.DeleteValue(handle, key)
        except FileNotFoundError:
            pass
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, APPROVED) as handle:
        winreg.SetValueEx(handle, key, 0, winreg.REG_BINARY, snap)


def _set_windows(key, on):
    if on:
        data = b"\x02" + bytes(11)
    else:  # 03 00 00 00 + the time it was turned off (a Windows FILETIME)
        data = b"\x03\x00\x00\x00" + struct.pack("<Q", int((time.time() + 11644473600) * 10_000_000))
    _restore_windows(key, data)


BACKEND = {
    False: (_list_linux, _set_linux, _snapshot_linux, _restore_linux),
    True: (_list_windows, _set_windows, _snapshot_windows, _restore_windows),
}


# ----------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------
def build(parent, root):
    list_items, set_state, snapshot, restore = BACKEND[WINDOWS]
    frame = theme.Frame(parent)
    theme.Label(frame, "Programs that start when you log in.", muted=True).pack(
        anchor="w", padx=14, pady=(14, 8))
    box = theme.Listbox(frame, height=16)
    box.pack(fill="both", expand=True, padx=14)
    bar = theme.Frame(frame)
    bar.pack(fill="x", padx=14, pady=10)
    status = theme.StatusLine(frame)
    status.pack(anchor="w", padx=14, pady=(0, 8))

    items = []          # [(key, name, on, command)] as shown
    undo_steps = []     # each: dict(key, name, before, after, on)
    redo_steps = []

    def refresh(keep=None):
        items[:] = sorted(list_items(), key=lambda i: i[1].lower())
        box.delete(0, "end")
        for _key, name, on, command in items:
            box.insert("end", f"  {'On ' if on else 'Off'}    {name}    ({command})")
        for index, item in enumerate(items):
            if item[0] == keep:
                box.selection_set(index)
                box.see(index)
        undo_btn.config(state="normal" if undo_steps else "disabled")
        redo_btn.config(state="normal" if redo_steps else "disabled")

    def switch(on):
        chosen = box.curselection()
        if not chosen:
            status.warning("Select a program first.")
            return
        key, name, was_on, _ = items[chosen[0]]
        if was_on == on:
            status.info(f"{name} is already {'on' if on else 'off'}.")
            return
        try:
            before = snapshot(key)
            set_state(key, on)
            after = snapshot(key)
        except OSError as exc:
            status.error(f"Could not change {name}: {exc}")
            refresh(key)
            return
        undo_steps.append({"key": key, "name": name, "before": before, "after": after, "on": on})
        redo_steps.clear()          # a new change ends the old Redo line
        status.success(f"{name} is now {'on' if on else 'off'}. Undo takes it back.")
        refresh(key)

    def move(source, target, undoing):
        """One Undo (or Redo) press = exactly one step."""
        if not source:
            return
        step = source[-1]
        try:
            restore(step["key"], step["before"] if undoing else step["after"])
        except OSError as exc:
            status.error(f"Could not {'undo' if undoing else 'redo'} {step['name']}: {exc}")
            return
        target.append(source.pop())
        now_on = (not step["on"]) if undoing else step["on"]
        status.success(f"{'Undone' if undoing else 'Redone'}: {step['name']} is {'on' if now_on else 'off'} again.")
        refresh(step["key"])

    undo_btn = theme.Button(bar, "Undo", command=lambda: move(undo_steps, redo_steps, True))
    redo_btn = theme.Button(bar, "Redo", command=lambda: move(redo_steps, undo_steps, False))
    undo_btn.pack(side="left", padx=(0, 8))
    redo_btn.pack(side="left", padx=(0, 16))
    theme.Button(bar, "Turn Off", command=lambda: switch(False)).pack(side="left", padx=(0, 8))
    theme.Button(bar, "Turn On", command=lambda: switch(True)).pack(side="left", padx=(0, 8))
    theme.Button(bar, "Refresh", command=lambda: refresh(
        items[box.curselection()[0]][0] if box.curselection() else None)).pack(side="left")
    refresh()
    return frame
