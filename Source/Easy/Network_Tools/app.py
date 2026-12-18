"""Network Tools: IP addresses, ping and a speed test (standard library only)."""
import os
import re
import socket
import subprocess
import time
import threading
import urllib.request
import tkinter as tk

import theme

NAME = "Network Tools"  # same as "name" in info.json
AGENT = {"User-Agent": "Mozilla/5.0 DjinnBin"}
SPEED = "https://speed.cloudflare.com/"
HOST_OK = re.compile(r"[A-Za-z0-9._:%\[\]-]+")  # host names, IPv4 and IPv6 only


class Stopped(Exception):
    """The person pressed Stop."""


def _open(url, data=None):
    return urllib.request.urlopen(urllib.request.Request(url, data=data, headers=AGENT), timeout=20)


def _ips(cancelled, hold):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))  # sends nothing; just picks the interface
            local = s.getsockname()[0]
    except OSError:
        local = "not connected"
    try:
        public = _open("https://api.ipify.org").read().decode()
    except OSError:
        public = "unavailable"
    if cancelled():
        raise Stopped()
    return f"Local IP:   {local}\nPublic IP:  {public}"


def _ping(host, cancelled, hold):
    if not host or host.startswith("-") or not HOST_OK.fullmatch(host):
        return "Enter a host name or IP address."
    count = "-n" if os.name == "nt" else "-c"
    proc = subprocess.Popen(["ping", count, "4", host], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    hold(proc)
    started = time.time()
    while True:
        try:
            out, _ = proc.communicate(timeout=0.2)
            return (out or "").strip()
        except subprocess.TimeoutExpired:
            if cancelled():
                proc.kill()
                proc.communicate()
                raise Stopped()
            if time.time() - started > 30:
                proc.kill()
                proc.communicate()
                return "The ping took too long and was stopped."


def _speed(cancelled, hold):
    start, got = time.time(), 0
    with _open(SPEED + "__down?bytes=25000000") as r:
        while chunk := r.read(65536):
            got += len(chunk)
            if cancelled():
                raise Stopped()
    down = got * 8 / (time.time() - start) / 1e6
    payload = bytes(5_000_000)
    start = time.time()
    _open(SPEED + "__up", payload).read()
    if cancelled():
        raise Stopped()
    up = len(payload) * 8 / (time.time() - start) / 1e6
    return f"Download:  {down:.1f} Mbps\nUpload:    {up:.1f} Mbps"


def build(parent, root):
    frame = theme.Frame(parent)
    bar = theme.Frame(frame)
    bar.pack(fill="x", padx=14, pady=14)
    host = tk.StringVar(value="google.com")
    confirm = theme.ConfirmBar(frame, confirm_text="Clear", cancel_text="Keep")
    out = theme.Text(frame, height=18, wrap="word", state="disabled")
    status = theme.StatusLine(frame)
    buttons = []
    job = {"id": 0, "proc": None, "running": False}

    def set_busy(busy):
        job["running"] = busy
        for b in buttons:
            b.config(state="disabled" if busy else "normal")
        stop_btn.config(state="normal" if busy else "disabled")

    def write(text):
        out.config(state="normal")
        out.insert("end", text + "\n\n")
        out.see("end")
        out.config(state="disabled")

    def has_results():
        return bool(out.get("1.0", "end-1c").strip())

    def really_clear():
        out.config(state="normal")
        out.delete("1.0", "end")
        out.config(state="disabled")
        status.clear()

    def clear():  # results can't be brought back, so ask first
        if has_results():
            confirm.ask("Clear all results? They can't be brought back.", on_yes=really_clear,
                        pack_kw=dict(fill="x", padx=14, pady=(0, 6), before=out))
        else:
            really_clear()

    def kill_proc():
        proc, job["proc"] = job["proc"], None
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def stop():
        job["id"] += 1  # anything still running is now out of date and its answer is ignored
        kill_proc()
        if job["running"]:
            set_busy(False)
            status.info("Stopped.")

    def finish(mine, text):
        if mine != job["id"] or not frame.winfo_exists():
            return  # stopped, or the app was left
        job["proc"] = None
        set_busy(False)
        status.clear()
        if text:
            write(text)

    def run(label, task):
        if job["running"]:
            return
        job["id"] += 1
        mine = job["id"]
        set_busy(True)
        status.info(label)

        def work():
            try:
                result = task(lambda: mine != job["id"], lambda p: job.__setitem__("proc", p))
            except Stopped:
                return
            except Exception as exc:
                result = f"Failed: {exc}"
            try:
                root.after(0, finish, mine, result)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    for label, command in (
            ("Speed Test", lambda: run("Testing speed…", _speed)),
            ("Show IP", lambda: run("Looking up IP…", _ips)),
            ("Ping", lambda: run("Pinging…", lambda c, h, t=host.get().strip(): _ping(t, c, h)))):
        buttons.append(theme.Button(bar, label, command=command))
        buttons[-1].pack(side="left", padx=(0, 8))
    stop_btn = theme.Button(bar, "Stop", command=stop, kind="danger", state="disabled")
    stop_btn.pack(side="left", padx=(0, 8))
    theme.Entry(bar, textvariable=host, width=22).pack(side="left")
    theme.Button(bar, "Clear", command=clear).pack(side="right")
    out.pack(fill="both", expand=True, padx=14)
    status.pack(anchor="w", padx=14, pady=8)

    def leave():  # nothing keeps running after the person leaves
        job["id"] += 1
        kill_proc()

    return frame, leave
