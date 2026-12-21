"""Password manager: an encrypted vault for logins, a password generator and encrypted backups."""
import base64
import copy
import json
import os
import secrets
import string
import tkinter as tk
from datetime import datetime
from tkinter import filedialog

import aio_paths
import theme

NAME = "Password manager"  # same as "name" in info.json (also the folder of the existing vault)
BACKUP_EXT = ".aiobackup"
CLEAR_AFTER_MS = 20_000  # copied passwords are wiped from the clipboard after this long
DEFAULT_LENGTH, MIN_LENGTH, MAX_LENGTH = 16, 4, 128
MAX_UNDO = 50


def _dir(*sub):
    return aio_paths.tool_dir(NAME, *sub)


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def vault_path():
    return _dir("Logs") / "vault.dat"


def _opened_list():
    try:
        data = json.loads((_dir("Logs") / "opened.json").read_text(encoding="utf-8"))
        return [str(p) for p in data] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _remember_opened(path):
    """Backups that were opened stay protected from Save as, even after leaving the app."""
    items = [p for p in _opened_list() if p != _norm(path)] + [_norm(path)]
    try:
        (_dir("Logs") / "opened.json").write_text(json.dumps(items[-50:]), encoding="utf-8")
    except OSError:
        pass


def _protected(path):
    norm = _norm(path)
    return norm in _opened_list() or norm == _norm(vault_path())


# ---------------------------------------------------------------- encryption
def _derive_key(master_password, salt):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=200_000)
    return base64.urlsafe_b64encode(kdf.derive(master_password.encode("utf-8")))


def _encrypt_payload(master_password, data, salt=None):
    from cryptography.fernet import Fernet
    salt = salt or os.urandom(16)
    token = Fernet(_derive_key(master_password, salt)).encrypt(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    return b"AIOV1" + salt + token  # file format: b"AIOV1" + salt(16) + ciphertext


def _decrypt_payload(master_password, blob):
    from cryptography.fernet import Fernet, InvalidToken
    if not isinstance(blob, (bytes, bytearray)) or not blob.startswith(b"AIOV1") or len(blob) < 22:
        raise ValueError("That file is not recognized or is damaged.")
    salt = bytes(blob[5:21])
    try:
        plain = Fernet(_derive_key(master_password, salt)).decrypt(bytes(blob[21:]))
    except InvalidToken as exc:
        raise ValueError("Wrong password.") from exc
    return json.loads(plain.decode("utf-8")), salt


def make_backup_blob(backup_password, entries):
    return _encrypt_payload(backup_password, {"kind": "backup", "entries": entries,
                                              "exported": datetime.now().isoformat(timespec="seconds")})


def read_backup_blob(backup_password, blob):
    data, _salt = _decrypt_payload(backup_password, blob)
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError("That file isn't a Password manager backup.")
    return data["entries"]


def merge_entries(existing, incoming):
    """Merge by id; on a clash the newer 'updated' wins. Returns (merged, added, updated)."""
    by_id = {e.get("id"): e for e in existing}
    added = updated = 0
    for e in incoming:
        if not isinstance(e, dict) or not e.get("id"):
            continue
        cur = by_id.get(e["id"])
        if cur is None:
            existing.append(e)
            by_id[e["id"]] = e
            added += 1
        elif str(e.get("updated", "")) > str(cur.get("updated", "")):
            cur.update(e)
            updated += 1
    return existing, added, updated


def check_backup_file(path):
    """(bytes, None) if this is a backup file, otherwise (None, reason in plain words).
    Import, drag and drop and Send to all go through here."""
    path = str(path)
    if not os.path.isfile(path):
        return None, "that file does not exist"
    if os.path.splitext(path)[1].lower() != BACKUP_EXT:
        return None, f"that is not a {BACKUP_EXT} backup file"
    try:
        if os.path.getsize(path) > 50 * 1024 * 1024:
            return None, "that file is too big to be a backup"
        with open(path, "rb") as fh:
            blob = fh.read()
    except OSError as exc:
        return None, f"it could not be read ({exc})"
    if not blob.startswith(b"AIOV1") or len(blob) < 22:
        return None, "it is not a Password manager backup"
    return blob, None


def generate_password(length, upper, lower, digits, symbols):
    pools = [p for on, p in ((upper, string.ascii_uppercase), (lower, string.ascii_lowercase),
                             (digits, string.digits), (symbols, "!@#$%^&*()-_=+[]{};:,.?/")) if on]
    if not pools:
        raise ValueError("Pick at least one character type.")
    length = max(MIN_LENGTH, min(MAX_LENGTH, int(length)))
    chars = [secrets.choice(p) for p in pools]
    everything = "".join(pools)
    while len(chars) < length:
        chars.append(secrets.choice(everything))
    for i in range(len(chars) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]
    return "".join(chars[:length])


def build(parent, root):
    container = theme.Frame(parent)
    state = {"unlocked": False, "master": None, "salt": None, "entries": [], "selected_id": None,
             "show_password": False, "visible": [], "pending_backup": None}
    hist = {"undo": [], "redo": []}

    theme.Title(container, "Password manager", size=13).pack(anchor="w", padx=12, pady=(8, 2))
    theme.Label(container, text="Encrypted vault for logins. Locked until you enter your master password.",
                muted=True, wraplength=760, justify="left").pack(anchor="w", padx=12, pady=(0, 4))
    status = theme.StatusLine(container)
    status.pack(fill="x", padx=12, pady=(0, 4))
    confirm = theme.ConfirmBar(container)
    input_bar = theme.InputBar(container)
    bar_at = dict(fill="x", padx=12, pady=(0, 6), after=status.label)

    gen_frame = theme.Frame(container)
    lock_frame = theme.Frame(container)
    lock_frame.pack(fill="x", padx=12, pady=(4, 8))
    theme.Label(lock_frame, text="Master password", bold=True).pack(anchor="w")
    lock_row = theme.Frame(lock_frame)
    lock_row.pack(fill="x", pady=(4, 0))
    master_var = tk.StringVar()
    master_entry = theme.Entry(lock_row, textvariable=master_var, show="*")
    master_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

    main_frame = theme.Frame(container)
    top = theme.Frame(main_frame)
    top.pack(fill="x", padx=12, pady=(0, 4))
    search_var = tk.StringVar()
    theme.Label(top, text="Search").pack(side="left")
    theme.Entry(top, textvariable=search_var, width=28).pack(side="left", padx=(6, 12))

    body = theme.Frame(main_frame)
    body.pack(fill="both", expand=True, padx=12)
    left = theme.Frame(body)
    left.pack(side="left", fill="both", expand=True, padx=(0, 10))
    theme.Label(left, text="Saved logins", bold=True).pack(anchor="w", pady=(0, 2))
    list_btns = theme.Frame(left)
    list_btns.pack(side="bottom", fill="x", pady=(4, 0))
    list_frame = theme.Frame(left)
    list_frame.pack(fill="both", expand=True)
    listbox = theme.Listbox(list_frame, font=(theme.FONT_FAMILY, 10))
    list_scroll = tk.Scrollbar(list_frame, orient="vertical", command=listbox.yview)
    listbox.configure(yscrollcommand=list_scroll.set)
    listbox.pack(side="left", fill="both", expand=True)
    list_scroll.pack(side="right", fill="y")

    right = theme.Frame(body)
    right.pack(side="left", fill="both", expand=True)
    editor_btns = theme.Frame(right)
    editor_btns.pack(side="bottom", fill="x", pady=(4, 0))
    theme.Label(right, text="Entry", bold=True).pack(anchor="w", pady=(0, 2))

    form_wrap = theme.Frame(right)
    form_wrap.pack(fill="both", expand=True)
    form_canvas = theme.Canvas(form_wrap, bg=theme.BG, highlightthickness=0)
    form_scroll = tk.Scrollbar(form_wrap, orient="vertical", command=form_canvas.yview)
    form = theme.Frame(form_canvas)
    form_win = form_canvas.create_window((0, 0), window=form, anchor="nw")
    form_canvas.configure(yscrollcommand=form_scroll.set)

    def sync_form(_e=None):
        form_canvas.update_idletasks()
        form_canvas.itemconfig(form_win, width=max(form_canvas.winfo_width(), 1),
                               height=max(form.winfo_reqheight(), form_canvas.winfo_height(), 1))
        form_canvas.configure(scrollregion=form_canvas.bbox("all"))

    form.bind("<Configure>", sync_form)
    form_canvas.bind("<Configure>", sync_form)
    form_canvas.pack(side="left", fill="both", expand=True)
    form_scroll.pack(side="right", fill="y")

    def wheel(event):
        bbox = form_canvas.bbox("all")
        if bbox and bbox[3] > form_canvas.winfo_height():
            down = event.num == 5 or getattr(event, "delta", 0) < 0
            form_canvas.yview_scroll(1 if down else -1, "units")

    wheel_keys = ("<MouseWheel>", "<Button-4>", "<Button-5>")
    def scoped_wheel(event):
        widget = root.winfo_containing(event.x_root, event.y_root)
        while widget is not None:
            if widget is form_canvas:
                return wheel(event)
            widget = getattr(widget, "master", None)
    wheel_ids = [(k, root.bind(k, scoped_wheel, add="+")) for k in wheel_keys]

    def labeled_entry(label, show=None):
        theme.Label(form, text=label, muted=True).pack(anchor="w", pady=(2, 0))
        var = tk.StringVar()
        ent = theme.Entry(form, textvariable=var, show=show or "")
        ent.pack(fill="x")
        return var, ent

    title_var, _ = labeled_entry("Title / site")
    user_var, _ = labeled_entry("Username / email")
    pass_var, pass_entry = labeled_entry("Password", show="*")
    url_var, _ = labeled_entry("URL (optional)")
    theme.Label(form, text="Notes", muted=True).pack(anchor="w", pady=(2, 0))
    notes_text = theme.Text(form, height=3, wrap="word", font=(theme.FONT_FAMILY, 10), undo=True)
    notes_text.pack(fill="x")

    # ---- generator
    theme.Label(gen_frame, text="Password generator", bold=True).pack(anchor="w", pady=(0, 4))
    gen_opts = theme.Frame(gen_frame)
    gen_opts.pack(fill="x")
    length_var = tk.IntVar(value=DEFAULT_LENGTH)
    theme.Label(gen_opts, text="Length").pack(side="left")
    theme.Scale(gen_opts, from_=MIN_LENGTH, to=MAX_LENGTH, orient="horizontal", length=180,
                variable=length_var).pack(side="left", padx=(6, 14))
    upper_var, lower_var = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
    digits_var, symbols_var = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
    for label, var in (("A–Z", upper_var), ("a–z", lower_var), ("0–9", digits_var), ("Symbols", symbols_var)):
        theme.Checkbutton(gen_opts, text=label, variable=var).pack(side="left", padx=(0, 10))
    gen_row = theme.Frame(gen_frame)
    gen_row.pack(fill="x", pady=(6, 0))
    gen_var = tk.StringVar()
    theme.Entry(gen_row, textvariable=gen_var).pack(side="left", fill="x", expand=True, padx=(0, 8))

    # ---- helpers
    def index():
        return {e["id"]: e for e in state["entries"]}

    def refresh_list(select_id=None):
        q = search_var.get().strip().lower()
        rows = [e for e in state["entries"]
                if not q or q in f"{e.get('title','')} {e.get('username','')} {e.get('url','')} {e.get('notes','')}".lower()]
        rows.sort(key=lambda e: ((e.get("title") or "").strip().lower(), (e.get("username") or "").strip().lower()))
        state["visible"] = [e["id"] for e in rows]
        listbox.delete(0, "end")
        for e in rows:
            title, user = e.get("title") or "(untitled)", e.get("username") or ""
            listbox.insert("end", f"{title}  —  {user}" if user else title)
        want = select_id or state["selected_id"]
        if want in state["visible"]:
            i = state["visible"].index(want)
            listbox.selection_clear(0, "end")
            listbox.selection_set(i)
            listbox.see(i)
            state["selected_id"] = want

    def form_values():
        return (title_var.get().strip(), user_var.get().strip(), pass_var.get(), url_var.get().strip(),
                notes_text.get("1.0", "end-1c").strip())

    def saved_values():
        e = index().get(state["selected_id"])
        if not e:
            return ("", "", "", "", "")
        return (e.get("title", ""), e.get("username", ""), e.get("password", ""), e.get("url", ""),
                (e.get("notes", "") or "").strip())

    def clear_form():
        state["selected_id"] = None
        for v in (title_var, user_var, pass_var, url_var):
            v.set("")
        notes_text.delete("1.0", "end")
        notes_text.edit_reset()
        listbox.selection_clear(0, "end")

    def load_entry(eid):
        e = index().get(eid)
        if not e:
            clear_form()
            return
        state["selected_id"] = eid
        title_var.set(e.get("title", ""))
        user_var.set(e.get("username", ""))
        pass_var.set(e.get("password", ""))
        url_var.set(e.get("url", ""))
        notes_text.delete("1.0", "end")
        notes_text.insert("1.0", e.get("notes", ""))
        notes_text.edit_reset()
        pass_entry.config(show="" if state["show_password"] else "*")

    def remember_typing():
        confirm.hide()
        if state["unlocked"] and form_values() != saved_values():
            # One in-memory form, never saved to disk or carried across locks.
            state["previous_form"] = form_values()
            restore_btn.pack(side="left", padx=4)

    def restore_typing():
        previous = state.pop("previous_form", None)
        if previous is None or not state["unlocked"]:
            return
        restore_btn.pack_forget()
        remember_typing()
        clear_form()
        for var, value in zip((title_var, user_var, pass_var, url_var), previous):
            var.set(value)
        notes_text.insert("1.0", previous[-1])
        notes_text.edit_reset()
        status.info("Typing restored as a new entry. Save to keep it.")

    def on_select(_e=None):
        sel = listbox.curselection()
        if sel and sel[0] < len(state["visible"]):
            target = state["visible"][sel[0]]
            if target == state["selected_id"]:
                return

            remember_typing()
            load_entry(target)

    listbox.bind("<<ListboxSelect>>", on_select)

    def persist():
        if state["master"] is None:
            return
        blob = _encrypt_payload(state["master"], {"entries": state["entries"]}, salt=state["salt"])
        state["salt"] = blob[5:21]
        path = vault_path()
        tmp = path.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, path)

    def commit(change):
        """Run change(), save the vault, and record ONE Undo step. If saving fails, nothing changes."""
        before = copy.deepcopy(state["entries"])
        change()
        try:
            persist()
        except Exception as exc:  # noqa: BLE001
            state["entries"] = before
            status.error(f"Could not write the vault: {exc}")
            return False
        hist["undo"] = (hist["undo"] + [before])[-MAX_UNDO:]
        hist["redo"].clear()
        return True

    def swap_history(src, dst):
        if not src:
            status.info("Nothing to " + ("undo." if src is hist["undo"] else "redo."))
            return
        dst.append(copy.deepcopy(state["entries"]))
        prev = state["entries"]
        state["entries"] = src.pop()
        try:
            persist()
        except Exception as exc:  # noqa: BLE001
            state["entries"] = prev
            src.append(dst.pop())
            status.error(f"Could not write the vault: {exc}")
            return
        if state["selected_id"] in index():
            load_entry(state["selected_id"])
        else:
            clear_form()
        refresh_list()
        status.success("Done.")

    # ---- clipboard
    auto_clear = tk.BooleanVar(value=True)
    clip = {"id": None, "text": None}

    def wipe_clipboard():
        if clip["id"] is not None:
            try:
                root.after_cancel(clip["id"])
            except Exception:  # noqa: BLE001
                pass
            clip["id"] = None
        if clip["text"]:
            try:
                if root.clipboard_get() == clip["text"]:  # only if it still holds what we put there
                    root.clipboard_clear()
                    root.clipboard_append("")
                    root.update()
            except Exception:  # noqa: BLE001
                pass
            clip["text"] = None

    def copy_text(value, what):
        if not value:
            status.warning(f"Nothing to copy — {what.lower()} is empty.")
            return
        try:
            wipe_clipboard()
            root.clipboard_clear()
            root.clipboard_append(value)
            root.update()
        except Exception as exc:  # noqa: BLE001
            status.error(f"Could not copy: {exc}")
            return
        if auto_clear.get():
            clip["text"] = value

            def fire():
                clip["id"] = None
                wipe_clipboard()
                try:
                    status.set("Clipboard cleared.", "muted")
                except Exception:  # noqa: BLE001
                    pass

            clip["id"] = root.after(CLEAR_AFTER_MS, fire)
            status.success(f"{what} copied — the clipboard will be cleared in {CLEAR_AFTER_MS // 1000}s.")
        else:
            status.success(f"{what} copied.")

    # ---- entries
    def toggle_show():
        state["show_password"] = not state["show_password"]
        pass_entry.config(show="" if state["show_password"] else "*")
        show_btn.config(text="Hide" if state["show_password"] else "Show")

    def new_entry():
        remember_typing()
        clear_form()
        status.set("New entry — fill the fields and click Save.", "muted")

    def clear_clicked():
        remember_typing()
        clear_form()
        status.set("Form cleared. Saved entries are untouched.", "muted")

    def save_entry():
        if not state["unlocked"]:
            return
        title, username, password, url, notes = form_values()
        if not (title or username or password):
            status.warning("Enter at least a title, username, or password.")
            return
        now = datetime.now().isoformat(timespec="seconds")
        eid = state["selected_id"] if state["selected_id"] in index() else secrets.token_hex(8)
        new = state["selected_id"] not in index()

        def change():
            if new:
                state["entries"].append({"id": eid})
            e = {x["id"]: x for x in state["entries"]}[eid]
            e.update({"title": title, "username": username, "password": password, "url": url, "notes": notes,
                      "updated": now})

        if commit(change):
            state["selected_id"] = eid
            refresh_list(eid)
            status.success("Entry saved.")

    def delete_entry():
        eid = state["selected_id"]
        if eid not in index():
            status.warning("Select an entry to delete.")
            return
        label = index()[eid].get("title") or "this entry"

        def go():
            if commit(lambda: state.__setitem__("entries", [x for x in state["entries"] if x["id"] != eid])):
                clear_form()
                refresh_list()
                status.success(f"Deleted “{label}”. Undo brings it back until you leave the app.")

        confirm.ask(f"Delete “{label}”?", on_yes=go, confirm_text="Delete", pack_kw=bar_at)

    def do_generate():
        try:
            gen_var.set(generate_password(length_var.get(), upper_var.get(), lower_var.get(), digits_var.get(),
                                          symbols_var.get()))
            status.success("Password generated.")
        except ValueError as exc:
            status.warning(str(exc))

    def use_generated():
        if not gen_var.get():
            status.warning("Generate a password first.")
            return
        pass_var.set(gen_var.get())
        status.info("Generated password placed in the entry field. Press Save to keep it.")

    # ---- lock / unlock
    def lock_vault():
        wipe_clipboard()
        state.update(unlocked=False, master=None, salt=None, entries=[], selected_id=None, pending_backup=None)
        state.pop("previous_form", None)
        restore_btn.pack_forget()
        hist["undo"].clear()
        hist["redo"].clear()
        clear_form()
        listbox.delete(0, "end")
        gen_var.set("")
        master_var.set("")
        main_frame.pack_forget()
        gen_frame.pack_forget()
        lock_frame.pack(fill="x", padx=12, pady=(4, 8))
        status.set("Locked.", "muted")

    def unlock():
        password = master_var.get().strip()
        if not password:
            status.warning("Enter a master password.")
            return
        try:
            import cryptography  # noqa: F401
        except ImportError:
            status.error("The encryption software is missing. Remove the app and add it again.")
            return
        path = vault_path()
        try:
            blob = path.read_bytes() if path.is_file() else b""
            if not blob:
                state.update(master=password, salt=None, entries=[])
                persist()
                data, salt = _decrypt_payload(password, path.read_bytes())
                msg = "New vault created. Remember this master password."
            else:
                data, salt = _decrypt_payload(password, blob)
                state["master"] = password
                n = len(data.get("entries", []))
                msg = f"Unlocked — {n} entr{'y' if n == 1 else 'ies'}."
        except ValueError as exc:
            state["master"] = None
            status.error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            state["master"] = None
            status.error(f"Could not open the vault: {exc}")
            return
        state.update(entries=data.get("entries", []), salt=salt, unlocked=True)
        lock_frame.pack_forget()
        gen_frame.pack(side="bottom", fill="x", padx=12, pady=(6, 8))
        main_frame.pack(fill="both", expand=True)
        refresh_list()
        clear_form()
        status.success(msg)
        if state["pending_backup"]:
            path_, blob_ = state["pending_backup"]
            state["pending_backup"] = None
            ask_import(path_, blob_)

    # ---- backups
    def export_backup():
        if not state["entries"]:
            status.warning("There's nothing to back up yet.")
            return

        def got_pw(pw1):
            pw1 = (pw1 or "").strip()
            if len(pw1) < 8:
                status.warning("Use at least 8 characters for a backup password.")
                return

            def got_confirm(pw2):
                if (pw2 or "").strip() != pw1:
                    status.error("Backup passwords did not match.")
                    return
                path = filedialog.asksaveasfilename(
                    title="Save encrypted backup", initialdir=str(_dir("Backups")), defaultextension=BACKUP_EXT,
                    initialfile=datetime.now().strftime("vault_backup_%Y-%m-%d_%H%M") + BACKUP_EXT,
                    filetypes=[("Password manager backup", "*" + BACKUP_EXT)])
                if not path:
                    return
                if not os.path.splitext(path)[1]:
                    path += BACKUP_EXT
                if os.path.splitext(path)[1].lower() != BACKUP_EXT:
                    status.warning(f"Backups must end in {BACKUP_EXT}. Choose another name.")
                    return
                if _protected(path):
                    status.warning("That would write over the vault or a backup you opened. Choose another name.")
                    return
                try:
                    with open(path, "wb") as fh:
                        fh.write(make_backup_blob(pw1, state["entries"]))
                    status.success(f"Backup saved ({len(state['entries'])} entries): {path}")
                except Exception as exc:  # noqa: BLE001
                    status.error(f"Could not write the backup: {exc}")

            input_bar.ask("Confirm backup password:", on_submit=got_confirm, show="•", pack_kw=bar_at)

        input_bar.ask("Backup password (can differ from your master):", on_submit=got_pw, show="•", pack_kw=bar_at)

    def ask_import(path, blob):
        _remember_opened(path)

        def got_pw(pw):
            try:
                incoming = read_backup_blob((pw or "").strip(), blob)
            except ValueError as exc:
                status.error(str(exc))
                return
            except Exception as exc:  # noqa: BLE001
                status.error(f"Could not open the backup: {exc}")
                return
            counts = {}

            def change():
                _m, counts["added"], counts["updated"] = merge_entries(state["entries"], incoming)

            if commit(change):
                refresh_list()
                status.success(f"Restored: {counts['added']} new, {counts['updated']} updated. "
                               "Existing entries were kept.")

        input_bar.ask("Backup password:", on_submit=got_pw, show="•", pack_kw=bar_at)

    def import_file(path):
        """Import button, drag and drop and Send to all come here."""
        blob, why = check_backup_file(path)
        if why:
            status.warning(f"Could not use {os.path.basename(str(path))}: {why}.")
            return
        if not state["unlocked"]:
            state["pending_backup"] = (path, blob)
            status.info("Unlock the vault first. The backup will be read after you unlock.")
            return
        ask_import(path, blob)

    def import_clicked():
        if not state["unlocked"]:
            status.info("Unlock the vault first.")
            return
        path = filedialog.askopenfilename(title="Choose a backup to restore", initialdir=str(_dir("Backups")),
                                          filetypes=[("Password manager backup", "*" + BACKUP_EXT)])
        if path:
            import_file(path)

    def change_master():
        def ask_new(new_pw):
            new_pw = (new_pw or "").strip()
            if len(new_pw) < 4:
                status.warning("The new master password should be at least 4 characters.")
                return

            def ask_confirm(again):
                if (again or "").strip() != new_pw:
                    status.error("Passwords did not match.")
                    return
                old_master, old_salt = state["master"], state["salt"]
                state["master"], state["salt"] = new_pw, None
                try:
                    persist()
                except Exception as exc:  # noqa: BLE001
                    state["master"], state["salt"] = old_master, old_salt
                    status.error(f"Could not change the master password: {exc}")
                    return
                status.success("Master password changed.")

            input_bar.ask("Confirm new master password:", on_submit=ask_confirm, show="•", pack_kw=bar_at)

        input_bar.ask("New master password:", on_submit=ask_new, show="•", pack_kw=bar_at)

    def need_unlocked(fn):
        return lambda: fn() if state["unlocked"] else None

    # ---- buttons
    theme.Button(lock_row, "Unlock", kind="primary", command=unlock).pack(side="left", padx=(0, 6))
    master_entry.bind("<Return>", lambda _e: unlock())
    theme.Button(list_btns, "New", command=need_unlocked(new_entry)).pack(side="left", padx=(0, 4))
    theme.Button(list_btns, "Delete", kind="danger", command=delete_entry).pack(side="left", padx=(0, 4))
    theme.Button(list_btns, "Undo", command=lambda: swap_history(hist["undo"], hist["redo"])).pack(side="left", padx=(0, 4))
    theme.Button(list_btns, "Redo", command=lambda: swap_history(hist["redo"], hist["undo"])).pack(side="left", padx=(0, 4))
    theme.Button(list_btns, "Lock", command=lock_vault).pack(side="right")

    theme.Button(editor_btns, "Save", kind="primary", command=save_entry).pack(side="left", padx=(0, 4))
    theme.Button(editor_btns, "Clear", command=clear_clicked).pack(side="left", padx=(0, 4))
    theme.Button(editor_btns, "Copy password", command=lambda: copy_text(pass_var.get(), "Password")).pack(side="left", padx=(0, 4))
    theme.Button(editor_btns, "Copy username", command=lambda: copy_text(user_var.get(), "Username")).pack(side="left", padx=(0, 4))
    show_btn = theme.Button(editor_btns, "Show", command=toggle_show)
    show_btn.pack(side="left", padx=(0, 4))
    restore_btn = theme.Button(editor_btns, "Restore typing", command=restore_typing)
    row2 = theme.Frame(right)
    row2.pack(side="bottom", fill="x", pady=(4, 0), before=editor_btns)
    theme.Checkbutton(row2, text="Auto-clear clipboard", variable=auto_clear).pack(side="left", padx=(0, 8))
    theme.Button(row2, "Change master…", command=need_unlocked(change_master)).pack(side="right")
    theme.Button(row2, "Import backup…", command=import_clicked).pack(side="right", padx=(0, 4))
    theme.Button(row2, "Export backup…", command=need_unlocked(export_backup)).pack(side="right", padx=(0, 4))

    theme.Button(gen_row, "Generate", kind="primary", command=do_generate).pack(side="left", padx=(0, 4))
    theme.Button(gen_row, "Copy", command=lambda: copy_text(gen_var.get(), "Password")).pack(side="left", padx=(0, 4))
    theme.Button(gen_row, "Use in entry", command=use_generated).pack(side="left")

    search_var.trace_add("write", lambda *_: refresh_list())
    status.set("Enter your master password to unlock." if vault_path().is_file()
               else "No vault yet — enter a new master password to create one.", "muted")
    master_entry.focus_set()

    theme.enable_drop(root, [container], lambda paths: import_file(paths[0]) if paths else None)
    container.import_file = import_file

    def leave():  # wipe secrets and the clipboard, and leave no timers running
        for seq, fid in wheel_ids:
            root.unbind(seq, fid)
        wipe_clipboard()
        state.update(master=None, entries=[], unlocked=False, pending_backup=None)
        state.pop("previous_form", None)
        restore_btn.pack_forget()
        hist["undo"].clear()
        hist["redo"].clear()

    return container, leave


def receive(page, paths):
    page.import_file(paths[0])
