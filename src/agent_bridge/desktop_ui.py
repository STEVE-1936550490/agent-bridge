"""Shared Tk presentation for the two desktop panels."""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk
from typing import Any

FONT = {"darwin": "PingFang SC", "win32": "Microsoft YaHei UI"}.get(
    sys.platform, "Noto Sans CJK SC"
)
INK = "#142c3a"
MUTED = "#596f80"
TEAL = "#006e65"
MINT = "#e4f6f1"
PAPER = "#f1f5f7"
LINE = "#d5e0e5"
WHITE = "#ffffff"
ERROR = "#ab343d"


def label(
    parent: tk.Misc,
    text: str = "",
    size: int = 14,
    color: str = INK,
    bold: bool = False,
    **options: Any,
) -> tk.Label:
    return tk.Label(
        parent,
        text=text,
        fg=color,
        bg=parent.cget("background"),
        anchor="w",
        padx=0,
        pady=0,
        font=(FONT, -size, "bold" if bold else "normal"),
        **options,
    )


def _rounded(canvas: tk.Canvas, width: int, height: int, radius: int, color: str) -> None:
    x, y, r = width - 1, height - 1, radius
    canvas.create_polygon(
        r,
        0,
        x - r,
        0,
        x,
        0,
        x,
        r,
        x,
        y - r,
        x,
        y,
        x - r,
        y,
        r,
        y,
        0,
        y,
        0,
        y - r,
        0,
        r,
        0,
        0,
        fill=color,
        outline="",
        smooth=True,
        splinesteps=18,
    )


def card(parent: tk.Frame, column: int) -> tk.Frame:
    canvas = tk.Canvas(parent, bg=PAPER, highlightthickness=0, width=1, height=1)
    canvas.grid(row=1, column=column, sticky="nsew", padx=(0, 9) if column == 0 else (9, 0))

    def paint(event: tk.Event[tk.Canvas]) -> None:
        canvas.delete("all")
        _rounded(canvas, event.width, event.height, 18, WHITE)

    canvas.bind("<Configure>", paint)
    inside = tk.Frame(canvas, bg=WHITE)
    inside.pack(expand=True, fill="both", padx=24, pady=22)
    inside.columnconfigure(0, weight=1)
    return inside


def heading(panel: tk.Frame) -> tk.Label:
    header = tk.Frame(panel, bg=PAPER)
    header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 18))
    logo = tk.Canvas(header, width=42, height=42, bg=PAPER, highlightthickness=0)
    logo.pack(side="left", padx=(0, 12))
    _rounded(logo, 42, 42, 12, TEAL)
    logo.create_arc(8, 10, 33, 36, start=0, extent=180, style="arc", width=2, outline=WHITE)
    for x, top in ((14, 13), (21, 11), (28, 13)):
        logo.create_line(x, top, x, 24, fill=WHITE, width=2)
    logo.create_line(6, 24, 36, 24, fill=WHITE, width=3)
    logo.create_line(12, 30, 30, 30, fill="#88dfc7", width=2)
    label(header, "AgentBridge", 25, bold=True).pack(side="left")
    tk.Frame(header, width=1, height=18, bg="#c1d0d6").pack(side="left", padx=14)
    label(header, "本地模型网关", 14, MUTED).pack(side="left")
    badge = label(header, "●   待启动", 14, MUTED, True)
    badge.pack(side="right", padx=(0, 4))
    return badge


def step(parent: tk.Frame, row: int, number: int, text: str) -> None:
    title = tk.Frame(parent, bg=WHITE)
    title.grid(row=row, column=0, sticky="ew", pady=(17, 5))
    circle = tk.Canvas(title, width=24, height=24, highlightthickness=0, bg=WHITE)
    circle.pack(side="left", padx=(0, 9))
    circle.create_oval(0, 0, 23, 23, fill=MINT, outline="")
    circle.create_text(12, 11, text=str(number), fill=TEAL, font=(FONT, -13, "bold"))
    label(title, text, 15, INK, True).pack(side="left")


def _button_surface(root: tk.Tk, color: str) -> str:
    """A stretchable button background. Tk keeps the image for the window's lifetime."""
    name = "agentbridge_" + color[1:]
    if name not in root.tk.call("image", "names"):
        root.tk.call("image", "create", "photo", name, "-width", 15, "-height", 15)
        for row, inset in enumerate((5, 3, 2, 1, 1, 0)):
            root.tk.call(name, "put", color, "-to", inset, row, 15 - inset, 15 - row)
    return name


def configure_styles(root: tk.Tk) -> None:
    style = ttk.Style(root)
    # Use the same field, disabled and focus colours in light and dark OS themes.
    style.theme_use("clam")
    root.option_add("*TCombobox*Listbox.font", (FONT, -14))
    root.option_add("*TCombobox*Listbox.selectBackground", TEAL)
    root.option_add("*TCombobox*Listbox.selectForeground", WHITE)
    for kind in ("TEntry", "TCombobox"):
        style.configure(
            kind,
            padding=(9, 6),
            bordercolor=LINE,
            lightcolor=WHITE,
            darkcolor=WHITE,
            fieldbackground=WHITE,
            foreground=INK,
            insertcolor=INK,
            background=PAPER,
            selectbackground=TEAL,
            selectforeground=WHITE,
            arrowcolor=TEAL,
            arrowsize=15,
        )
        style.map(
            kind,
            bordercolor=[("focus", TEAL), ("!focus", LINE)],
            foreground=[("disabled", MUTED), ("readonly", MUTED)],
            fieldbackground=[("disabled", PAPER), ("readonly", PAPER)],
            background=[("active", MINT), ("!active", PAPER)],
        )
    for name, fg, bg, active in [
        ("Start", WHITE, TEAL, "#005b54"),
        ("Stop", ERROR, "#ffedef", "#ffe1e3"),
        ("Secondary", TEAL, MINT, "#cfede6"),
        ("Segment", MUTED, PAPER, "#e5edef"),
        ("Selected", WHITE, TEAL, "#005b54"),
    ]:
        key = f"{name}.TButton"
        surface = f"{name}.surface"
        if surface not in style.element_names():
            style.element_create(
                surface,
                "image",
                _button_surface(root, bg),
                ("active", "!disabled", _button_surface(root, active)),
                border=7,
                padding=0,
                sticky="nsew",
            )
            layout = style.layout("TButton")[0][1]
            assert layout is not None
            style.layout(key, [(surface, {"sticky": "nsew", "children": layout["children"]})])
        large = name in ("Start", "Stop")
        style.configure(
            key,
            font=(FONT, -15 if large else -13, "bold"),
            padding=(10, 9 if large else 6),
            anchor="center",
            relief="flat",
            borderwidth=0,
            focusthickness=1,
            focuscolor=fg,
            background=WHITE,
            foreground=fg,
        )
        style.map(
            key,
            background=[("active", WHITE), ("!active", WHITE)],
            foreground=[("disabled", fg), ("!disabled", fg)],
        )
    style.configure(
        "TCheckbutton",
        font=(FONT, -13),
        background=WHITE,
        foreground=MUTED,
        indicatorbackground=WHITE,
        indicatorforeground=WHITE,
    )
    style.map(
        "TCheckbutton", background=[("active", WHITE)], indicatorbackground=[("selected", TEAL)]
    )
