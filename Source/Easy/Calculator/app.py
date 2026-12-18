"""Phone-style calculator — dark pad, orange operators, clean display."""

import tkinter as tk

import json
import re

import aio_paths
import theme

# Palette comes from the shared theme so the calculator follows any theme change.
_NUM_BG = theme.BG_RAISED
_NUM_FG = theme.FG
_NUM_ACTIVE = theme.BG_HOVER
_OP_BG = theme.INFO               # operators
_OP_FG = theme.FG_ON_ACCENT
_OP_ACTIVE = theme.INFO_HOVER
_UTIL_BG = theme.BORDER
_UTIL_FG = theme.FG
_UTIL_ACTIVE = theme.BORDER_LIGHT
_PAD_BG = theme.BG
_EQ_BG = theme.ACCENT             # equals
_EQ_ACTIVE = theme.ACCENT_HOVER
_BTN = 72
_GAP = 10


def build(parent, root):
    container = theme.Frame(parent)
    container.configure(bg=theme.BG)

    # Phone-like card in the center
    shell = theme.Frame(container, bg=_PAD_BG, highlightthickness=0)
    shell.place(relx=0.5, rely=0.5, anchor="center")

    state = {
        "current": "0",
        "expression": "",
        "just_evaluated": False,
        "fresh": False,  # True right after an operator, until a number is typed
    }

    expr_var = tk.StringVar(value="")
    value_var = tk.StringVar(value="0")

    expr_lbl = theme.Label(
        shell,
        textvariable=expr_var,
        bg=_PAD_BG,
        fg=theme.FG_MUTED,
        font=(theme.FONT_FAMILY, 14),
        anchor="e",
    )
    expr_lbl.pack(fill="x", padx=18, pady=(22, 0))

    value_lbl = theme.Label(
        shell,
        textvariable=value_var,
        bg=_PAD_BG,
        fg=theme.FG,
        font=(theme.FONT_FAMILY, 42, "bold"),
        anchor="e",
    )
    value_lbl.pack(fill="x", padx=18, pady=(0, 18))

    def sync():
        value_var.set(state["current"] if state["current"] else "0")
        # Show multiply as × (the math still uses * internally).
        expr_var.set(state["expression"].replace("*", "×"))

    def set_current(value):
        state["current"] = value
        state["fresh"] = False
        sync()

    def _fmt(n):
        if isinstance(n, float) and n.is_integer():
            return str(int(n))
        return f"{n:.10g}"

    def clear_all():
        state["current"] = "0"
        state["expression"] = ""
        state["just_evaluated"] = False
        state["fresh"] = False
        sync()

    def toggle_sign():
        cur = state["current"]
        if cur in ("0", "Error", ""):
            return
        if cur.startswith("-"):
            set_current(cur[1:])
        else:
            set_current("-" + cur)

    def input_digit(d):
        if state["just_evaluated"]:
            state["expression"] = ""
            state["current"] = "0"
            state["just_evaluated"] = False
        cur = state["current"]
        if cur in ("0", "Error") and d != ".":
            cur = d
        else:
            if d == "." and "." in cur:
                return
            if cur == "Error":
                cur = "0"
            cur = cur + d
        set_current(cur)

    def input_op(op):
        if state["current"] == "Error":
            state["current"] = "0"
        if state["just_evaluated"]:
            # Continue from the previous result: "1+1=" then "+" -> "2+"
            state["expression"] = state["current"] + op
            state["just_evaluated"] = False
        else:
            if state["expression"] and state["fresh"]:  # two operators in a row: swap, don't drop a number
                state["expression"] = state["expression"][:-1] + op
            else:
                base = state["expression"] + state["current"] if state["expression"] else state["current"]
                state["expression"] = base + op
        state["current"] = "0"
        state["fresh"] = True
        sync()

    def percent():
        try:
            val = float(state["current"].replace(",", ""))
            set_current(_fmt(val / 100.0))
        except Exception:
            set_current("0")

    def backspace():
        if state["just_evaluated"]:
            clear_all()
            return
        cur = state["current"]
        if cur == "Error" or len(cur) <= 1 or (len(cur) == 2 and cur.startswith("-")):
            set_current("0")
        else:
            set_current(cur[:-1])

    def calculate():
        expr = state["expression"]
        if not expr:
            return
        if expr[-1] in "/-*+":
            full = expr + state["current"]
        else:
            full = expr
        shown = full
        try:
            text = full.replace(",", "")
            if not safe_math.fullmatch(text):
                raise ValueError("not plain arithmetic")
            result = eval(text, {"__builtins__": {}}, {})
            state["expression"] = shown
            state["current"] = _fmt(result)
            state["just_evaluated"] = True
            state["fresh"] = False
            sync()
        except Exception:
            state["expression"] = ""
            state["current"] = "Error"
            state["just_evaluated"] = True
            sync()

    # remembered between visits; only real edits are written
    draft = aio_paths.FILES_ROOT / "Calculator" / "draft.json"
    # Only digits, the four operators, a point and an exponent letter are ever worked out.
    safe_math = re.compile(r"[0-9eE+\-*/.]*")

    def load_draft():
        try:
            saved = json.loads(draft.read_text(encoding="utf-8"))
            current, expression = saved["current"], saved["expression"]
            if not (isinstance(current, str) and isinstance(expression, str)
                    and (current == "Error" or safe_math.fullmatch(current))
                    and safe_math.fullmatch(expression)):
                return  # not something this app wrote: ignore it
            state.update(current=current, expression=expression,
                         just_evaluated=bool(saved.get("just_evaluated")),
                         fresh=bool(expression and expression[-1] in "/-*+" and current == "0"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    load_draft()

    def write(data):
        try:
            aio_paths.tool_dir("Calculator")
            draft.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass

    def edit(action, *args):
        before = dict(state)
        wipes = action is clear_all or (action is backspace and before["just_evaluated"])
        if wipes:
            if before["expression"] or before["current"] != "0":
                confirm.ask("Clear the current calculation?", clear_all,
                            pack_kw=dict(fill="x", padx=10, pady=4, before=pad))
            else:
                clear_all()
            return
        confirm.hide()
        action(*args)
        if state != before:
            write(state)

    def make_button(parent, text, role, command):
        if role == "eq":
            bg, fg, active = _EQ_BG, theme.FG_ON_ACCENT, _EQ_ACTIVE
        elif role == "op":
            bg, fg, active = _OP_BG, _OP_FG, _OP_ACTIVE
        elif role == "util":
            bg, fg, active = _UTIL_BG, _UTIL_FG, _UTIL_ACTIVE
        else:
            bg, fg, active = _NUM_BG, _NUM_FG, _NUM_ACTIVE

        btn = theme.Button(parent, text, command, kind={"eq": "primary", "op": "info"}.get(role, "default"))
        btn.configure(font=(theme.FONT_FAMILY, 20))
        return btn

    # Full phone pad layout:
    #   [⌫]  [AC] [%]  [/]
    #   [7]  [8]  [9]  [*]
    #   [4]  [5]  [6]  [-]
    #   [1]  [2]  [3]  [+]
    #   [+/-][0]  [.]  [=]
    # Use plain ASCII for operators so fonts never swap glyphs.
    rows = [
        [
            ("⌫", "util", lambda: edit(backspace)),
            ("AC", "util", lambda: edit(clear_all)),
            ("%", "util", lambda: edit(percent)),
            ("/", "op", lambda: edit(input_op, "/")),
        ],
        [
            ("7", "num", lambda: edit(input_digit, "7")),
            ("8", "num", lambda: edit(input_digit, "8")),
            ("9", "num", lambda: edit(input_digit, "9")),
            ("×", "op", lambda: edit(input_op, "*")),
        ],
        [
            ("4", "num", lambda: edit(input_digit, "4")),
            ("5", "num", lambda: edit(input_digit, "5")),
            ("6", "num", lambda: edit(input_digit, "6")),
            ("-", "op", lambda: edit(input_op, "-")),
        ],
        [
            ("1", "num", lambda: edit(input_digit, "1")),
            ("2", "num", lambda: edit(input_digit, "2")),
            ("3", "num", lambda: edit(input_digit, "3")),
            ("+", "op", lambda: edit(input_op, "+")),
        ],
        [
            ("+/-", "num", lambda: edit(toggle_sign)),
            ("0", "num", lambda: edit(input_digit, "0")),
            (".", "num", lambda: edit(input_digit, ".")),
            ("=", "eq", lambda: edit(calculate)),
        ],
    ]

    confirm = theme.ConfirmBar(shell, confirm_text="Yes, clear")

    pad = theme.Frame(shell, bg=_PAD_BG)
    pad.pack(padx=14, pady=(0, 18))

    holders = []
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            holder = theme.Frame(pad, bg=_PAD_BG, width=_BTN, height=_BTN)
            holder.grid(row=r, column=c, padx=_GAP // 2, pady=_GAP // 2)
            holder.grid_propagate(False)
            label, role, cmd = cell
            btn = make_button(holder, label, role, cmd)
            btn.place(relx=0, rely=0, relwidth=1, relheight=1)
            holders.append((holder, btn))

    def fit_calculator(_event=None):
        """Scale the pad so the whole calculator stays visible when the window shrinks."""
        try:
            cw = max(container.winfo_width(), 1)
            ch = max(container.winfo_height(), 1)
        except Exception:
            return
        # Reserve space for display labels roughly 120px; 5 rows of buttons
        avail_w = max(cw - 40, 160)
        avail_h = max(ch - 190, 160)
        btn = int(min(_BTN, avail_w / 4 - _GAP, avail_h / 5 - _GAP))
        btn = max(36, btn)
        gap = max(4, _GAP if btn >= 56 else 4)
        font_size = max(12, min(20, btn // 3))
        for holder, b in holders:
            holder.configure(width=btn, height=btn)
            holder.grid_configure(padx=gap // 2, pady=gap // 2)
            try:
                b.configure(font=(theme.FONT_FAMILY, font_size))
            except Exception:
                pass
        try:
            value_lbl.configure(font=(theme.FONT_FAMILY, max(18, min(42, btn // 2)), "bold"))
            expr_lbl.configure(font=(theme.FONT_FAMILY, max(10, min(14, btn // 5))))
        except Exception:
            pass

    container.bind("<Configure>", fit_calculator)
    container.after(50, fit_calculator)

    def on_key(event):
        ch = event.char
        if not ch:
            # Shift/Ctrl/arrow keys have an empty char, and "" in "+-*/" is True
            if event.keysym in ("Return", "KP_Enter", "equal"):
                edit(calculate)
            elif event.keysym == "BackSpace":
                edit(backspace)
            elif event.keysym == "Escape":
                edit(clear_all)
            return
        if ch.isdigit() or ch == ".":
            edit(input_digit, ch)
        elif ch in "+-*/":
            edit(input_op, ch)
        elif ch == "%":
            edit(percent)
        elif event.keysym in ("Return", "KP_Enter", "equal"):
            edit(calculate)
        elif event.keysym == "BackSpace":
            edit(backspace)
        elif event.keysym == "Escape":
            edit(clear_all)

    key_id = root.bind("<Key>", on_key, add="+")  # beside, not instead of, Djinn Bin's own

    def cleanup():
        try:
            root.unbind("<Key>", key_id)
        except Exception:
            pass
        try:
            container.unbind("<Configure>")
        except Exception:
            pass

    sync()
    return container, cleanup
