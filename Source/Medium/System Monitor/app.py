"""System Monitor: live CPU, memory, GPU, disk, network and temperature readings.

Needs the 'psutil' package. Djinn Bin downloads it into this app's own folder
(apps/system_monitor/packages) when the app is added, and deletes it with the app.

Readings are collected on a background thread once a second, so the window never
stutters, and drawn as live 60-second graphs. A second tab lists running programs.

  * GPU readings come from NVIDIA's nvidia-smi (installed with NVIDIA drivers).
    AMD and Intel GPUs are not covered.
  * CPU temperature is only shown where the system exposes it. Windows normally
    does not, and the app says so instead of showing a made-up number.

This app only looks. It never changes or stops anything, and it saves nothing,
so it has no Undo, no Clear and no Send to.
"""
import collections
import queue
import shutil
import subprocess
import sys
import threading
import time
from tkinter import ttk

import theme

try:
    import psutil
except Exception as _exc:  # noqa: BLE001
    psutil = None
    _PSUTIL_ERR = _exc

HISTORY = 60            # seconds of graph history
PROCESS_ROWS = 1000
_NO_WINDOW = 0x08000000 if sys.platform.startswith("win") else 0


# ----------------------------------------------------------------------------
# Pure helpers
# ----------------------------------------------------------------------------
def human_bytes(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def human_rate(n):
    return human_bytes(n) + "/s"


def blend(hex_a, hex_b, t):
    """Mix two #rrggbb colours: t=0 gives a, t=1 gives b."""
    a = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


def parse_nvidia_smi(text):
    """Parse the CSV that nvidia-smi prints for our query. Returns a list of GPUs."""
    gpus = []
    for line in (text or "").strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 5:
            continue

        def num(s):
            try:
                return float(s)
            except ValueError:
                return None   # "[N/A]" and similar

        gpus.append({
            "name": parts[0],
            "util": num(parts[1]),
            "mem_used": num(parts[2]),    # MiB
            "mem_total": num(parts[3]),   # MiB
            "temp": num(parts[4]),
        })
    return gpus


def pick_cpu_temp(sensors):
    """Choose the most useful CPU temperature from psutil's sensor dict, or None."""
    if not sensors:
        return None
    for key in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu-thermal", "acpitz", "soc_thermal"):
        entries = sensors.get(key)
        if not entries:
            continue
        pkg = [e.current for e in entries
               if e.current and (("package" in (e.label or "").lower()) or ("tctl" in (e.label or "").lower()))]
        if pkg:
            return max(pkg)
        vals = [e.current for e in entries if e.current]
        if vals:
            return max(vals)
    return None   # don't guess: other sensors (SSD, motherboard...) aren't the CPU


# ----------------------------------------------------------------------------
# Sampler
# ----------------------------------------------------------------------------
class Sampler:
    """Collects one snapshot (a plain dict) per call to sample()."""

    def __init__(self):
        self._last_t = None
        self._last_disk = None
        self._last_net = None
        self._nvsmi = shutil.which("nvidia-smi")
        self.cpu_name = self._cpu_name()
        psutil.cpu_percent(percpu=True)   # prime: the first reading is always 0

    def reset(self):
        """Forget the last reading, so the first rates after a pause aren't averaged over it."""
        self._last_t = self._last_disk = self._last_net = None
        psutil.cpu_percent(percpu=True)

    @staticmethod
    def _cpu_name():
        try:
            if sys.platform.startswith("win"):
                import platform
                return platform.processor() or "CPU"
            with open("/proc/cpuinfo", encoding="utf-8") as fh:
                for line in fh:
                    if line.lower().startswith("model name"):
                        return line.split(":", 1)[1].strip()
        except Exception:  # noqa: BLE001
            pass
        return "CPU"

    def _gpu(self):
        if not self._nvsmi:
            return None
        try:
            out = subprocess.run(
                [self._nvsmi, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4, creationflags=_NO_WINDOW,
            )
            if out.returncode == 0:
                return parse_nvidia_smi(out.stdout) or None
        except Exception:  # noqa: BLE001
            pass
        return None

    def sample(self):
        now = time.time()
        dt = (now - self._last_t) if self._last_t else None
        self._last_t = now

        per_core = psutil.cpu_percent(percpu=True)
        cpu = sum(per_core) / len(per_core) if per_core else 0.0
        try:
            freq = psutil.cpu_freq()
            freq_mhz = freq.current if freq else None
        except Exception:  # noqa: BLE001
            freq_mhz = None
        temp = None
        if hasattr(psutil, "sensors_temperatures"):
            try:
                temp = pick_cpu_temp(psutil.sensors_temperatures())
            except Exception:  # noqa: BLE001
                temp = None

        vm = psutil.virtual_memory()
        try:
            sw = psutil.swap_memory()
        except Exception:  # noqa: BLE001
            sw = None

        disk_r = disk_w = net_up = net_down = None
        try:
            d = psutil.disk_io_counters()
            n = psutil.net_io_counters()
            if dt and self._last_disk is not None and d is not None:
                disk_r = max(0.0, (d.read_bytes - self._last_disk.read_bytes) / dt)
                disk_w = max(0.0, (d.write_bytes - self._last_disk.write_bytes) / dt)
            if dt and self._last_net is not None and n is not None:
                net_up = max(0.0, (n.bytes_sent - self._last_net.bytes_sent) / dt)
                net_down = max(0.0, (n.bytes_recv - self._last_net.bytes_recv) / dt)
            self._last_disk, self._last_net = d, n
        except Exception:  # noqa: BLE001
            pass

        partitions = []
        try:
            seen = set()
            for p in psutil.disk_partitions(all=False):
                if p.mountpoint in seen or "cdrom" in (p.opts or "") or p.fstype == "":
                    continue
                seen.add(p.mountpoint)
                try:
                    u = psutil.disk_usage(p.mountpoint)
                except Exception:  # noqa: BLE001
                    continue
                partitions.append((p.mountpoint, u.used, u.total, u.percent))
        except Exception:  # noqa: BLE001
            pass

        battery = None
        try:
            b = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
            if b is not None:
                battery = (b.percent, b.power_plugged)
        except Exception:  # noqa: BLE001
            pass

        return {
            "t": now, "cpu": cpu, "per_core": per_core, "freq": freq_mhz, "temp": temp,
            "mem_pct": vm.percent, "mem_used": vm.total - vm.available, "mem_total": vm.total,
            "swap": (sw.used, sw.total, sw.percent) if sw and sw.total else None,
            "disk_r": disk_r, "disk_w": disk_w, "net_up": net_up, "net_down": net_down,
            "partitions": partitions, "gpus": self._gpu(), "battery": battery,
            "uptime": now - psutil.boot_time(),
        }

    @staticmethod
    def processes():
        """All running programs as (name, pid, cpu%, rss) rows."""
        ncpu = psutil.cpu_count() or 1
        rows = []
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
            try:
                info = p.info
                mem = info["memory_info"].rss if info.get("memory_info") else 0
                rows.append((info.get("name") or "?", info["pid"], (info.get("cpu_percent") or 0.0) / ncpu, mem))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return rows


# ----------------------------------------------------------------------------
# Graph widget
# ----------------------------------------------------------------------------
class Graph:
    """A small filled line graph on a Canvas. Values are 0..100 unless ymax is given."""

    def __init__(self, parent, color, height=70, ymax=100.0):
        self.canvas = theme.Canvas(parent, height=height)
        self.color = color
        self.ymax = ymax
        self.data = collections.deque([0.0] * HISTORY, maxlen=HISTORY)
        self.canvas.bind("<Configure>", lambda _e: self.draw())

    def push(self, value, ymax=None):
        self.data.append(max(0.0, float(value or 0.0)))
        if ymax is not None:
            self.ymax = ymax
        self.draw()

    def draw(self):
        c = self.canvas
        c.delete("all")
        w, h = max(c.winfo_width(), 2), max(c.winfo_height(), 2)
        for frac in (0.25, 0.5, 0.75):
            y = h - frac * (h - 2)
            c.create_line(0, y, w, y, fill=theme.BORDER)
        top = max(self.ymax, 1e-9)
        n = len(self.data)
        pts = []
        for i, v in enumerate(self.data):
            x = (i / (n - 1)) * (w - 1)
            y = h - 1 - min(v / top, 1.0) * (h - 3)
            pts.append((x, y))
        poly = [(0, h)] + pts + [(w, h)]
        c.create_polygon([coord for pt in poly for coord in pt],
                         fill=blend(self.color, theme.BG_CANVAS, 0.75), outline="")
        c.create_line([coord for pt in pts for coord in pt], fill=self.color, width=2)


# ----------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------
def build(parent, root):
    container = theme.Frame(parent)
    if psutil is None:
        theme.Label(
            container,
            text=("System Monitor could not load its 'psutil' package.\n"
                  f"Reason: {_PSUTIL_ERR}\n\n"
                  "Fix: remove this app and add it again. Djinn Bin downloads psutil into the app's own "
                  "folder (apps/system_monitor/packages) when you press Add app."),
            muted=True, wraplength=640, justify="left",
        ).pack(padx=24, pady=24, anchor="w")
        return container, None

    state = {"alive": True, "after": None, "procs": []}
    events = queue.Queue()
    stop = threading.Event()
    running = threading.Event()   # set = sampling, cleared = paused
    running.set()

    status = theme.StatusLine(container)
    status.pack(side="bottom", anchor="w", padx=12, pady=(0, 6))

    top_bar = theme.Frame(container)
    top_bar.pack(fill="x", padx=12, pady=(10, 0))
    pause_btn = theme.Button(top_bar, "Pause")
    pause_btn.pack(side="right")
    theme.Label(top_bar, text="Live readings. This app only looks; it never changes anything.",
                muted=True, size=9).pack(side="left")

    nb = theme.notebook(container)
    nb.pack(fill="both", expand=True, padx=12, pady=(6, 4))
    page_over = theme.Frame(nb)
    page_proc = theme.Frame(nb)
    nb.add(page_over, text="  Overview  ")
    nb.add(page_proc, text="  Programs  ")

    # ---- overview: 2x2 grid of cards ---------------------------------------------------
    page_over.columnconfigure(0, weight=1, uniform="c")
    page_over.columnconfigure(1, weight=1, uniform="c")
    page_over.rowconfigure(0, weight=1)
    page_over.rowconfigure(1, weight=1)

    def card(row, col, title, color):
        f = theme.Card(page_over)
        f.grid(row=row, column=col, sticky="nsew", padx=4, pady=4)
        head = theme.Frame(f, bg=theme.BG_CARD)
        head.pack(fill="x", padx=10, pady=(8, 0))
        theme.Label(head, title.upper(), size=8, bold=True, bg=theme.BG_CARD, fg=color).pack(side="left")
        big = theme.Label(head, "–", size=16, bold=True, bg=theme.BG_CARD)
        big.pack(side="right")
        sub = theme.Label(f, "", size=9, bg=theme.BG_CARD, fg=theme.FG_MUTED, anchor="w",
                          justify="left", wraplength=380)
        sub.pack(fill="x", padx=10, pady=(2, 4))
        return f, big, sub

    cpu_f, cpu_big, cpu_sub = card(0, 0, "CPU", theme.ACCENT)
    cpu_graph = Graph(cpu_f, theme.ACCENT)
    cpu_graph.canvas.pack(fill="both", expand=True, padx=10, pady=(0, 4))
    cores_canvas = theme.Canvas(cpu_f, height=34)
    cores_canvas.pack(fill="x", padx=10, pady=(0, 8))

    mem_f, mem_big, mem_sub = card(0, 1, "Memory", theme.INFO)
    mem_graph = Graph(mem_f, theme.INFO)
    mem_graph.canvas.pack(fill="both", expand=True, padx=10, pady=(0, 8))

    gpu_f, gpu_big, gpu_sub = card(1, 0, "GPU", theme.WARNING)
    gpu_graph = Graph(gpu_f, theme.WARNING)
    gpu_graph.canvas.pack(fill="both", expand=True, padx=10, pady=(0, 8))

    io_f, io_big, io_sub = card(1, 1, "Disk & network", theme.DANGER)
    io_graph_d = Graph(io_f, theme.DANGER, ymax=1.0)
    io_graph_d.canvas.pack(fill="both", expand=True, padx=10, pady=(0, 2))
    io_graph_n = Graph(io_f, theme.ACCENT, ymax=1.0)
    io_graph_n.canvas.pack(fill="both", expand=True, padx=10, pady=(0, 4))
    parts_lbl = theme.Label(io_f, "", size=8, bg=theme.BG_CARD, fg=theme.FG_MUTED, anchor="w",
                            justify="left", font=(theme.FONT_MONO, 8))
    parts_lbl.pack(fill="x", padx=10, pady=(0, 8))

    # ---- programs tab ------------------------------------------------------------------
    top = theme.Frame(page_proc)
    top.pack(fill="x", pady=(6, 4))
    theme.Label(top, text="All running programs. Click a column heading to sort by it; click again to reverse.",
                muted=True, size=9).pack(side="left", padx=4)
    wrap = theme.Frame(page_proc)
    wrap.pack(fill="both", expand=True)
    cols = ("Name", "CPU", "Memory")
    heads = {"Name": "Name", "CPU": "CPU %", "Memory": "Memory"}
    keys = {  # each row is (name, pid, cpu, mem)
        "Name": lambda r: r[0].lower(),
        "CPU": lambda r: (r[2], r[3]),
        "Memory": lambda r: r[3],
    }
    default_desc = {"Name": False, "CPU": True, "Memory": True}
    tv = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse")
    for col, w, anchor in (("Name", 400, "w"), ("CPU", 90, "e"), ("Memory", 120, "e")):
        tv.column(col, width=w, anchor=anchor, stretch=(col == "Name"))
    sb = ttk.Scrollbar(wrap, orient="vertical", command=tv.yview)
    tv.configure(yscrollcommand=sb.set)
    tv.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")
    sort_state = {"col": "CPU", "desc": True}

    def update_headings():
        for col in cols:
            arrow = ""
            if col == sort_state["col"]:
                arrow = "  ▼" if sort_state["desc"] else "  ▲"
            tv.heading(col, text=heads[col] + arrow, command=lambda c=col: sort_by(c))

    def sort_by(col):
        if sort_state["col"] == col:
            sort_state["desc"] = not sort_state["desc"]
        else:
            sort_state["col"], sort_state["desc"] = col, default_desc[col]
        update_headings()
        render_procs()

    def render_procs():
        rows = sorted(state["procs"], key=keys[sort_state["col"]], reverse=sort_state["desc"])
        selected = tv.selection()
        first = tv.yview()[0]
        tv.delete(*tv.get_children())
        for name, pid, cpu, mem in rows[:PROCESS_ROWS]:
            tv.insert("", "end", iid=str(pid), values=(name, f"{cpu:.1f}", human_bytes(mem)))
        if selected and tv.exists(selected[0]):
            tv.selection_set(selected[0])
        tv.yview_moveto(first)          # keep your scroll position across refreshes

    update_headings()

    # ---- sampler thread ---------------------------------------------------------------------
    try:
        sampler = Sampler()
    except Exception as exc:  # noqa: BLE001
        theme.Label(container, text=f"Couldn't start the monitor: {exc}", muted=True).pack(padx=24, pady=24)
        return container, None

    def worker():
        tick = 0
        while not stop.is_set():
            if not running.wait(0.25):      # paused: wake up often so leaving the app is instant
                continue
            try:
                events.put(("snap", sampler.sample()))
                if tick % 2 == 0:
                    events.put(("procs", sampler.processes()))
            except Exception as exc:  # noqa: BLE001
                events.put(("error", f"{type(exc).__name__}: {exc}"))
            tick += 1
            stop.wait(1.0)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    def toggle_pause():
        if running.is_set():
            running.clear()
            pause_btn.config(text="Resume")
            status.warning("Paused. The numbers on screen are frozen.")
        else:
            sampler.reset()
            while True:          # drop readings that were queued before the pause
                try:
                    events.get_nowait()
                except queue.Empty:
                    break
            running.set()
            pause_btn.config(text="Pause")
            status.clear()

    pause_btn.config(command=toggle_pause)

    def draw_cores(per_core):
        c = cores_canvas
        c.delete("all")
        w, h = max(c.winfo_width(), 2), max(c.winfo_height(), 2)
        n = max(len(per_core), 1)
        gap = 2
        bw = max((w - gap * (n - 1)) / n, 1)
        for i, v in enumerate(per_core):
            x0 = i * (bw + gap)
            c.create_rectangle(x0, 0, x0 + bw, h, fill=theme.BG_RAISED, outline="")
            bh = h * min(v, 100.0) / 100.0
            c.create_rectangle(x0, h - bh, x0 + bw, h, fill=theme.ACCENT, outline="")

    def apply_snap(s):
        # CPU
        cpu_big.config(text=f"{s['cpu']:.0f}%")
        bits = [sampler.cpu_name, f"{len(s['per_core'])} thread" + ("" if len(s['per_core']) == 1 else "s")]
        if s["freq"]:
            bits.append(f"{s['freq'] / 1000:.2f} GHz")
        bits.append(f"{s['temp']:.0f} °C" if s["temp"] is not None else "temperature not available on this system")
        cpu_sub.config(text="  ·  ".join(bits))
        cpu_graph.push(s["cpu"])
        draw_cores(s["per_core"])
        # Memory
        mem_big.config(text=f"{s['mem_pct']:.0f}%")
        txt = f"{human_bytes(s['mem_used'])} used of {human_bytes(s['mem_total'])}"
        if s["swap"]:
            txt += f"   ·   swap {human_bytes(s['swap'][0])} of {human_bytes(s['swap'][1])}"
        mem_sub.config(text=txt)
        mem_graph.push(s["mem_pct"])
        # GPU
        gpus = s["gpus"]
        if gpus:
            g = gpus[0]
            gpu_big.config(text=f"{g['util']:.0f}%" if g["util"] is not None else "–")
            parts = [g["name"]]
            if g["mem_used"] is not None and g["mem_total"]:
                parts.append(f"VRAM {g['mem_used'] / 1024:.1f} of {g['mem_total'] / 1024:.1f} GB")
            if g["temp"] is not None:
                parts.append(f"{g['temp']:.0f} °C")
            if len(gpus) > 1:
                parts.append(f"(+{len(gpus) - 1} more GPU)")
            gpu_sub.config(text="  ·  ".join(parts))
            gpu_graph.push(g["util"] or 0)
        else:
            gpu_big.config(text="–")
            gpu_sub.config(text="No NVIDIA GPU found (needs nvidia-smi). AMD and Intel GPUs aren't supported.")
            gpu_graph.push(0)
        # Disk & network
        dr, dw, nu, nd = s["disk_r"] or 0, s["disk_w"] or 0, s["net_up"] or 0, s["net_down"] or 0
        io_big.config(text="")
        io_sub.config(text=f"Disk  read {human_rate(dr)}  write {human_rate(dw)}      "
                           f"Network  ▼ {human_rate(nd)}  ▲ {human_rate(nu)}")
        # keep the scale from jittering: follow the recent peak, minimum 1 MB/s
        io_graph_d.push(dr + dw, ymax=max(1_000_000, max(io_graph_d.data) * 1.2))
        io_graph_n.push(nd + nu, ymax=max(1_000_000, max(io_graph_n.data) * 1.2))
        lines = [f"{m[:14]:<14} {human_bytes(u):>9} / {human_bytes(t):<9} {pct:>4.0f}%"
                 for m, u, t, pct in s["partitions"][:4]]
        parts_lbl.config(text="\n".join(lines))
        up = int(s["uptime"])
        d, rem = divmod(up, 86400)
        h, rem = divmod(rem, 3600)
        extra = f"Up {d}d {h}h {rem // 60}m" if d else f"Up {h}h {rem // 60}m"
        if s["battery"]:
            extra += f"   ·   Battery {s['battery'][0]:.0f}%" + (" (charging)" if s["battery"][1] else "")
        status.set(extra, "muted")

    def poll():
        state["after"] = None
        if not state["alive"] or not container.winfo_exists():
            return
        try:
            while True:
                kind, p = events.get_nowait()
                if not running.is_set() and kind != "error":
                    continue        # a reading that arrived after Pause was pressed
                if kind == "snap":
                    apply_snap(p)
                elif kind == "procs":
                    state["procs"] = p
                    if nb.index(nb.select()) == 1:
                        render_procs()
                elif kind == "error":
                    status.error(p)
        except queue.Empty:
            pass
        state["after"] = root.after(250, poll)

    nb.bind("<<NotebookTabChanged>>", lambda _e: render_procs() if nb.index(nb.select()) == 1 else None)
    state["after"] = root.after(250, poll)

    def cleanup():
        """Called when the person leaves: stop the timer and the sampling thread."""
        state["alive"] = False
        stop.set()
        running.set()
        if state["after"] is not None:
            try:
                root.after_cancel(state["after"])
            except Exception:  # noqa: BLE001
                pass
        thread.join(timeout=0.5)

    return container, cleanup
